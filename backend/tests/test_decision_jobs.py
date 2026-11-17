"""DecisionJobRunner: claim, evaluate, propose and commit together."""
from datetime import datetime, timezone

import pytest

from app.application.decision_jobs import DecisionJobRunner
from app.application.decision_service import DecisionService
from app.domain.decisions import ActionProposal, ActionType, DecisionContext
from app.domain.strategies import RuleDecisionStrategy
from app.ports.jobs import ClaimedJob, StaleClaimError


class FakeTransaction:
    def __init__(self):
        self.exited = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_value, traceback):
        self.exited = True
        return False


class FakeSessions:
    def __init__(self):
        self.transactions = []

    def begin(self):
        transaction = FakeTransaction()
        self.transactions.append(transaction)
        return transaction


class FakeContextReader:
    def __init__(self, contexts, fail=False):
        self.contexts = contexts
        self.fail = fail
        self.loaded = []

    async def load(self, run_id, agent_id):
        self.loaded.append((run_id, agent_id))
        if self.fail:
            raise ConnectionError("context unavailable")
        return self.contexts[(run_id, agent_id)]


class FakeWriter:
    def __init__(self, store, command_id="cmd-1"):
        self.store = store
        self.command_id = command_id

    async def append(self, envelope, correlation_id, causation_id):
        self.store.append_records.append({
            "session": self.store.current_session, "envelope": envelope,
            "correlation_id": correlation_id, "causation_id": causation_id,
        })
        from app.domain.commands import CommandReceipt, CommandStatus
        return CommandReceipt(command_id=self.command_id, status=CommandStatus.ACCEPTED)


class FakeJobStore:
    def __init__(self):
        self.claim_args = []
        self.to_claim = ()
        self.rows: dict[str, dict] = {}
        self.locked = []
        self.completed = []
        self.retried = []
        self.failed = []
        self.append_records = []
        self.current_session = None

    async def claim(self, limit, *, lease_seconds, now):
        self.claim_args.append((limit, lease_seconds, now))
        self.rows = {job.job_id: {"status": "running", "claimed_by": job.claim_token,
                                  "attempts": job.attempts} for job in self.to_claim}
        return self.to_claim

    async def lock(self, job_id, claim_token, attempts, *, session):
        row = self.rows.get(job_id)
        if row is None or row["claimed_by"] != claim_token or row["attempts"] != attempts:
            raise StaleClaimError(job_id)
        self.locked.append((job_id, session))

    async def complete(self, job_id, claim_token, attempts, result, *, session):
        self.current_session = session
        row = self.rows.get(job_id)
        if row is None or row["claimed_by"] != claim_token or row["attempts"] != attempts:
            raise StaleClaimError(job_id)
        self.completed.append({"job_id": job_id, "attempts": attempts, "result": result, "session": session})

    async def retry(self, job_id, claim_token, attempts, *, delay_seconds, error_code):
        self.retried.append((job_id, attempts, delay_seconds, error_code))

    async def fail(self, job_id, claim_token, attempts, error_code):
        self.failed.append((job_id, attempts, error_code))

    async def create_wake(self, target, task_key, *, now):
        raise NotImplementedError


def context(**changes) -> DecisionContext:
    return DecisionContext.model_validate({
        "run_id": "run-1", "agent_id": "agent-chen", "run_epoch": 0,
        "agent_plan_version": 3, "visible_facts": [], "model_allowed": False,
        "sim_time_ms": 5000, "context_event_seq": 4, "location_id": "teaching-building",
        "schedule": [{"schedule_id": "s-1", "at_sim_time_ms": 5000, "target_location_id": "activity-room"}],
        "known_locations": [{"location_id": "activity-room", "name": "活动室", "position": {"x": 600, "y": 100}}],
        "resource_revisions": [("activity-room", 2)],
        **changes,
    })


def claimed(**changes) -> ClaimedJob:
    values = {
        "job_id": "job-a1b2c3", "task_key": "event:deadbeef", "run_id": "run-1",
        "agent_id": "agent-chen", "source_event_id": "evt-runstart",
        "source_correlation_id": "req-start", "run_epoch": 0, "agent_plan_version": 3,
        "context_event_seq": 4, "input_context": {"rejection_count": 0},
        "needs_reevaluation": False, "attempts": 1, "claim_token": "token-1",
    }
    return ClaimedJob(**{**values, **changes})


def runner(store, reader, writer_factory=None, sessions=None):
    writer_factory = writer_factory or (lambda session: FakeWriter(store))
    return DecisionJobRunner(
        store, reader, DecisionService(RuleDecisionStrategy(), RuleDecisionStrategy()),
        writer_factory, sessions or FakeSessions(),
        lease_seconds=15.0, max_attempts=3, backoff_seconds=(1.0, 2.0),
    )


async def test_claim_evaluates_and_commits_result_with_command():
    store = FakeJobStore()
    store.to_claim = (claimed(),)
    sessions = FakeSessions()
    service = runner(store, FakeContextReader({("run-1", "agent-chen"): context()}), sessions=sessions)
    assert await service.process_once() == 1
    assert store.claim_args[0][0] == 10 and store.claim_args[0][1] == 15.0
    assert store.claim_args[0][2].tzinfo is not None
    record = store.append_records[0]
    envelope = record["envelope"]
    assert envelope.request_id == "proposal:job-a1b2c3"
    assert envelope.type.value == "ProposeAction"
    assert record["correlation_id"] == "req-start"
    assert record["causation_id"] == "evt-runstart"
    payload = envelope.payload
    assert payload["run_epoch"] == 0 and payload["agent_plan_version"] == 3
    assert [tuple(pair) for pair in payload["resource_revisions"]] == [("activity-room", 2)]
    assert payload["expires_at_sim_time_ms"] == 5000 + 60000
    assert payload["schedule_id"] == "s-1"
    assert payload["proposal"]["action"] == "MOVE"
    assert payload["proposal"]["target"] == "activity-room"
    assert payload["proposal"]["source"] == "rule"
    (completed,) = store.completed
    assert completed["result"]["proposal_command_id"] == "cmd-1"
    assert completed["result"]["next_evaluation_at_sim_time_ms"] == 5000
    assert completed["result"]["error_code"] is None
    assert completed["session"] is sessions.transactions[0]
    assert sessions.transactions[0].exited


async def test_wait_result_enters_the_same_command_chain():
    store = FakeJobStore()
    store.to_claim = (claimed(),)
    service = runner(store, FakeContextReader({("run-1", "agent-chen"): context(sim_time_ms=1000)}))
    await service.process_once()
    payload = store.append_records[0]["envelope"].payload
    assert payload["proposal"]["action"] == "WAIT" and payload["proposal"]["target"] is None
    assert store.completed[0]["result"]["next_evaluation_at_sim_time_ms"] == 5000


async def test_transient_failure_retries_with_contract_backoff_then_fails():
    store = FakeJobStore()
    reader = FakeContextReader({}, fail=True)
    service = runner(store, reader)
    store.to_claim = (claimed(attempts=1, claim_token="t1"),)
    await service.process_once()
    assert store.retried == [("job-a1b2c3", 1, 1.0, None)]
    store.to_claim = (claimed(attempts=2, claim_token="t2"),)
    await service.process_once()
    assert store.retried == [("job-a1b2c3", 1, 1.0, None), ("job-a1b2c3", 2, 2.0, None)]
    store.to_claim = (claimed(attempts=3, claim_token="t3"),)
    await service.process_once()
    assert store.failed == [("job-a1b2c3", 3, "execution_failed")]
    assert store.completed == []


async def test_stale_claim_commit_is_dropped_without_retry_or_failure():
    class StaleStore(FakeJobStore):
        # claim() must not refresh rows: they already reflect a sibling claim.
        async def claim(self, limit, *, lease_seconds, now):
            return self.to_claim

    store = StaleStore()
    store.to_claim = (claimed(),)
    store.rows["job-a1b2c3"] = {"status": "running", "claimed_by": "newer-token", "attempts": 2}
    service = runner(store, FakeContextReader({("run-1", "agent-chen"): context()}))
    assert await service.process_once() == 0
    assert store.retried == [] and store.failed == [] and store.completed == []


async def test_model_allowed_false_uses_rule_without_calling_model():
    class RecordingStrategy:
        def __init__(self, outcome):
            self.outcome = outcome
            self.calls = 0

        async def decide(self, ctx):
            self.calls += 1
            return self.outcome

    model = RecordingStrategy(ActionProposal(
        agent_id="agent-chen", action=ActionType.MOVE, target="library",
        source="model", summary="模型决策",
    ))
    rule = RecordingStrategy(ActionProposal(
        agent_id="agent-chen", action=ActionType.WAIT, target=None,
        source="rule", summary="规则降级",
    ))
    service = DecisionService(model, rule)
    result = await service.decide(context())
    assert result.source == "rule" and model.calls == 0 and rule.calls == 1


async def test_preferred_failure_falls_back_to_rule_with_source_rule():
    class Failing:
        async def decide(self, ctx):
            raise ConnectionError("provider down")

    rule = RuleDecisionStrategy()
    result = await DecisionService(Failing(), rule).decide(context(model_allowed=True))
    assert result.source == "rule" and result.action is ActionType.MOVE
