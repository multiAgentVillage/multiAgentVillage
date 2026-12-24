"""Durable rule & hybrid decision jobs, guarded by the same run lock as authoritative World writes."""
from collections.abc import Sequence
from datetime import datetime, timedelta
import hashlib
import json
import logging
from uuid import uuid4

from sqlalchemy import BigInteger, cast, exists, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from app.domain.player import player_id
from app.application.rule_jobs import JobClaim
from app.cognition.observers import RuleDecisionObserver
from app.cognition.perception import MEMORY_EVENTS
from app.domain.campus_clock import clock_for, sleeping
from app.domain.campus_world import apply_schedule_updates_to_items
from app.domain.commands import CommandEnvelope, CommandKind, PROPOSAL_VALIDITY_MS
from app.domain.decisions import ActionProposal, ActionType, DecisionContext, RuleScheduleItem
from app.domain.events import DomainEvent, EventType
from app.domain.world_objects import settings_for
from app.infrastructure.postgres.budget import PostgresBudgetCoordinator
from app.infrastructure.postgres.cognitive import Entry, latest
from app.infrastructure.postgres.models import (
    AgentState, CommandRecord, ConsumerReceipt, DecisionJob, EventRecord, Run,
)
from app.infrastructure.postgres.observations import ensure_event_memories
from app.infrastructure.postgres.repositories import PostgresTransactionalCommandWriter, event_from_record
from app.infrastructure.postgres.rule_context import is_broadcast_notice

logger = logging.getLogger(__name__)
WAKE_INTERRUPTS = ("conversation_partner_left", "conversation_timeout", "conversation_failed", "host_left")
DECISION_EVENTS = (
    EventType.RUN_STARTED, EventType.RUN_RESUMED, EventType.AGENT_ARRIVED,
    EventType.ACTION_COMPLETED, EventType.ACTION_INTERRUPTED, EventType.ACTION_REJECTED,
    EventType.RUN_STOPPED, EventType.NOTICE_PUBLISHED, EventType.MESSAGE_DELIVERED,
    EventType.AGENT_OBSERVED, EventType.OBJECT_OBSERVED, EventType.OBJECT_MOVED,
    EventType.ACTION_STARTED,
)
RULE_EVENTS = DECISION_EVENTS
ACTIVE = ("pending", "running")
TERMINAL = ("FINISHED", "FAILED")
RETRYABLE_REJECTIONS = {"stale_plan", "stale_resource", "proposal_expired", "stale_object", "object_out_of_reach"}
MAX_ATTEMPTS = 3
DEFAULT_LEASE_SECONDS = 60
LEASE = timedelta(seconds=DEFAULT_LEASE_SECONDS)
DEFAULT_ACTION_TAIL_GUARD_MS = 2000
OVERHEARD_WAKE_COOLDOWN_MINUTES = 5


def task_key(prefix: str, *parts: str | int) -> str:
    data = json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return f"{prefix}:{hashlib.sha256(data).hexdigest()}"


def _result(proposal=None, command_id=None, due=None, error_code=None) -> dict:
    return {
        "proposal": proposal, "proposal_command_id": command_id,
        "next_evaluation_at_sim_time_ms": due, "error_code": error_code,
    }


async def _share_run(session: AsyncSession, run_id: str) -> Run | None:
    return await session.scalar(select(Run).where(Run.run_id == run_id).with_for_update(read=True))


def _rule_run(run: Run) -> bool:
    return run.config_snapshot.get("schema_version") in (2, 3) and run.status not in TERMINAL


def _is_hybrid_v3(run: Run) -> bool:
    return (
        run.config_snapshot.get("schema_version") == 3
        and run.config_snapshot.get("simulation_mode") == "hybrid"
    )


def _pending_proposal(run_id, agent_id):
    return exists(select(CommandRecord.command_id).where(
        CommandRecord.run_id == run_id, CommandRecord.status == "pending",
        CommandRecord.type == CommandKind.PROPOSE_ACTION.value,
        CommandRecord.payload["proposal"]["agent_id"].astext == agent_id,
    ))


def _actor_talking(run_id, agent_id):
    actor = aliased(AgentState)
    return exists(select(actor.agent_id).where(
        actor.run_id == run_id,
        actor.agent_id == agent_id,
        actor.action_type == "TALK",
    ))


def _partner_speaking_to(run_id, agent_id):
    partner = aliased(AgentState)
    return exists(select(partner.agent_id).where(
        partner.run_id == run_id,
        partner.agent_id != agent_id,
        partner.action_type == "TALK",
        partner.action_payload["target_agent_id"].astext == agent_id,
    ))


def _in_active_conversation(actor: AgentState, sim_time_ms: int) -> bool:
    active_conv = actor.state.get("active_conversation") if isinstance(actor.state, dict) else None
    return (
        isinstance(active_conv, dict)
        and not active_conv.get("ended", False)
        and sim_time_ms < int(active_conv.get("locked_until_ms", 0))
    )


def _action_ending_soon(
    actor: AgentState | None,
    run: Run,
    guard_ms: int,
    *,
    wake_reasons: Sequence[str] = (),
    source_type: str | None = None,
) -> bool:
    """Defer mid-action wakes/claims when a timed hybrid campus_clock action is about to complete."""
    if guard_ms <= 0 or actor is None or not actor.action_id or actor.action_ends_at_ms is None:
        return False
    if actor.action_type == "TALK":
        return False
    if not (_is_hybrid_v3(run) and run.config_snapshot.get("campus_clock")):
        return False
    if source_type == EventType.MESSAGE_DELIVERED.value:
        return False
    if any(reason.startswith("speech:") for reason in wake_reasons):
        return False
    return actor.action_ends_at_ms - run.sim_time_ms <= guard_ms


class PostgresRuleJobStore:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
        budget: PostgresBudgetCoordinator | None = None,
        action_tail_guard_ms: int = DEFAULT_ACTION_TAIL_GUARD_MS,
    ) -> None:
        if action_tail_guard_ms < 0:
            raise ValueError("action_tail_guard_ms must be non-negative")
        self.sessions = sessions
        self.lease = timedelta(seconds=lease_seconds)
        self.budget = budget
        self.action_tail_guard_ms = action_tail_guard_ms

    async def observe(self, event: DomainEvent) -> bool:
        if event.type not in DECISION_EVENTS:
            return False
        reclaim_run_id: str | None = None
        async with self.sessions.begin() as session:
            run = await _share_run(session, event.run_id)
            record = await session.get(EventRecord, event.event_id)
            if run is None and record is None:
                logger.info(
                    "Skipping rule job observation for deleted run_id=%s event_id=%s",
                    event.run_id,
                    event.event_id,
                )
                return False
            if run is None or record is None or event_from_record(record) != event:
                raise ValueError("rule observation must match a committed event")
            receipt = await session.scalar(insert(ConsumerReceipt).values(
                consumer_name=RuleDecisionObserver.observer_id, event_id=event.event_id, run_id=event.run_id,
            ).on_conflict_do_nothing().returning(ConsumerReceipt.event_id))
            if receipt is None:
                return False

            # Guarantee baseline memories exist even if PG reconciliation visits rule observer first.
            if event.type in MEMORY_EVENTS:
                await ensure_event_memories(session, run, event)

            if event.type is EventType.RUN_STOPPED:
                await session.execute(update(DecisionJob).where(
                    DecisionJob.run_id == run.run_id, DecisionJob.status.in_(ACTIVE),
                    DecisionJob.run_epoch < event.payload["run_epoch"],
                ).values(status="cancelled", claimed_by=None, lease_expires_at=None,
                         error_code="run_terminal", completed_at=func.now(),
                         result=_result(error_code="run_terminal")))
                reclaim_run_id = run.run_id
            elif _rule_run(run):
                actors = await self._target_actors(session, run, event)
                for actor in actors:
                    await self._event_task(session, run, actor, event)

        if reclaim_run_id is not None and self.budget is not None:
            await self.budget.reclaim_orphans(run_id=reclaim_run_id)
        return True

    async def _target_actors(
        self, session: AsyncSession, run: Run, event: DomainEvent,
    ) -> list[AgentState]:
        base = select(AgentState).where(AgentState.run_id == run.run_id)
        if event.type == EventType.ACTION_STARTED:
            ids = event.payload.get("perceived_agent_ids", ())
            if not ids or not event.payload.get("activity_transition"):
                return []
            return list((await session.scalars(base.where(AgentState.agent_id.in_(ids))
                                               .order_by(AgentState.agent_id))).all())
        if event.type in (EventType.RUN_STARTED, EventType.RUN_RESUMED):
            return list((await session.scalars(base.order_by(AgentState.agent_id))).all())
        if event.type in (EventType.AGENT_ARRIVED, EventType.ACTION_REJECTED):
            aid = event.payload.get("agent_id")
            if not isinstance(aid, str) or not aid:
                return []
            return list((await session.scalars(base.where(AgentState.agent_id == aid))).all())
        if event.type is EventType.ACTION_COMPLETED:
            target_ids: list[str] = []
            aid = event.payload.get("agent_id")
            if isinstance(aid, str) and aid:
                target_ids.append(aid)
            if event.payload.get("type") == "TALK" and event.payload.get("conversation_ended") is True:
                pid = event.payload.get("partner_agent_id")
                if isinstance(pid, str) and pid and pid not in target_ids:
                    target_ids.append(pid)
            if not target_ids:
                return []
            return list((await session.scalars(
                base.where(AgentState.agent_id.in_(target_ids)).order_by(AgentState.agent_id)
            )).all())
        if event.type is EventType.ACTION_INTERRUPTED:
            reason = event.payload.get("reason")
            if reason not in WAKE_INTERRUPTS:
                return []
            target_ids = []
            aid = event.payload.get("agent_id")
            if isinstance(aid, str) and aid:
                target_ids.append(aid)
            if reason in ("conversation_timeout", "conversation_failed"):
                pid = event.payload.get("partner_agent_id")
                if isinstance(pid, str) and pid and pid not in target_ids:
                    target_ids.append(pid)
            if not target_ids:
                return []
            return list((await session.scalars(
                base.where(AgentState.agent_id.in_(target_ids)).order_by(AgentState.agent_id)
            )).all())
        if event.type is EventType.NOTICE_PUBLISHED:
            if not _is_hybrid_v3(run):
                return []
            recipients = event.payload.get("perceived_agent_ids", event.payload.get("recipient_agent_ids")) or ()
            valid = [aid for aid in recipients if isinstance(aid, str) and aid]
            if not valid:
                return []
            profiles = {
                item["agent_id"]: item
                for item in run.config_snapshot.get("agents", [])
                if isinstance(item, dict) and isinstance(item.get("agent_id"), str)
            }
            if is_broadcast_notice(event.payload, tuple(profiles)):
                # Broadcast notices persist memories for all agents, but only wake core agents
                # to avoid spawning redundant background jobs or LLM budget avalanches.
                valid = [
                    aid for aid in valid
                    if profiles.get(aid, {}).get("tier", "core") != "background"
                ]
                if not valid:
                    return []
            return list((await session.scalars(
                base.where(AgentState.agent_id.in_(valid)).order_by(AgentState.agent_id)
            )).all())
        if event.type is EventType.MESSAGE_DELIVERED:
            target_ids: list[str] = []
            dialogue = run.config_snapshot.get("dialogue") or {}
            max_turns = int(dialogue.get("max_turns", 4))
            turn = int(event.payload.get("turn", 0))
            to_id = event.payload.get("to_agent_id")
            if (
                not event.payload.get("end_conversation", False)
                and turn < max_turns
                and isinstance(to_id, str)
                and to_id
            ):
                target_ids.append(to_id)
            if event.payload.get("aloud") is True and _is_hybrid_v3(run):
                profiles = {
                    item["agent_id"]: item
                    for item in run.config_snapshot.get("agents", [])
                    if isinstance(item, dict) and isinstance(item.get("agent_id"), str)
                }
                for aid in event.payload.get("overheard_agent_ids") or ():
                    if (
                        isinstance(aid, str)
                        and aid
                        and aid not in target_ids
                        and profiles.get(aid, {}).get("tier", "core") != "background"
                    ):
                        target_ids.append(aid)
            if not target_ids:
                return []
            return list((await session.scalars(
                base.where(AgentState.agent_id.in_(target_ids)).order_by(AgentState.agent_id)
            )).all())
        if event.type in (EventType.AGENT_OBSERVED, EventType.OBJECT_OBSERVED):
            if event.type == EventType.OBJECT_OBSERVED and not settings_for(run.config_snapshot).reacts:
                return []
            if (event.type == EventType.AGENT_OBSERVED and not _is_hybrid_v3(run)
                    and not player_id(run.config_snapshot)):
                return []
            aid = event.payload.get("agent_id")
            if not isinstance(aid, str) or not aid:
                return []
            return list((await session.scalars(base.where(AgentState.agent_id == aid))).all())
        return []

    async def _event_task(
        self, session: AsyncSession, run: Run, actor: AgentState, event: DomainEvent, *,
        activity_stimuli: dict[str, int] | None = None,
    ) -> bool:
        if actor.agent_id == player_id(run.config_snapshot):
            return False
        if sleeping(actor) or event.seq <= actor.plan.get("sleep_through_seq", -1):
            logger.info("sleep_suppressed agent=%s event=%s", actor.agent_id, event.type)
            return False
        if event.type is EventType.RUN_RESUMED and actor.action_id:
            if actor.action_type != ActionType.MOVE or actor.plan.get("next_evaluation_at_sim_time_ms") is not None:
                return False
            profile = next((item for item in run.config_snapshot.get("agents", [])
                            if item["agent_id"] == actor.agent_id), {})
            handled = {*actor.plan.get("completed_schedule_ids", []),
                       *actor.plan.get("superseded_schedule_ids", []), actor.action_payload.get("schedule_id")}
            schedule_source = (
                actor.plan["dynamic_schedule"]
                if isinstance(actor.plan.get("dynamic_schedule"), list)
                else profile.get("schedule", [])
            )
            if not any(item["schedule_id"] not in handled for item in schedule_source):
                return False

        if event.type == EventType.ACTION_STARTED and (
            actor.action_type == "TALK" or _in_active_conversation(actor, run.sim_time_ms)
        ):
            return False
        # Ignore stale AgentObserved stimuli if the actor is already busy or conversing.
        if event.type in (EventType.AGENT_OBSERVED, EventType.OBJECT_OBSERVED):
            if actor.action_id is not None or _in_active_conversation(actor, run.sim_time_ms):
                return False

        is_overheard = (
            event.type is EventType.MESSAGE_DELIVERED
            and actor.agent_id != event.payload.get("to_agent_id")
        )
        if is_overheard:
            if (
                actor.action_type in ("MOVE", "TALK")
                or actor.action_payload.get("activity_role") == "host"
                or _in_active_conversation(actor, run.sim_time_ms)
            ):
                return False
            if await session.scalar(select(exists().where(
                DecisionJob.run_id == run.run_id,
                DecisionJob.agent_id == actor.agent_id,
                DecisionJob.status.in_(ACTIVE),
            ))):
                return False
            clock = clock_for(run.config_snapshot)
            cooldown_ms = clock.duration(OVERHEARD_WAKE_COOLDOWN_MINUTES) if clock else 5000
            last_overheard_ms = await session.scalar(select(
                cast(DecisionJob.input_context["overheard_sim_time_ms"].astext, BigInteger)
            ).where(
                DecisionJob.run_id == run.run_id,
                DecisionJob.agent_id == actor.agent_id,
                DecisionJob.run_epoch == run.run_epoch,
                DecisionJob.status.in_(("pending", "running", "completed")),
                DecisionJob.input_context["overheard"].astext == "true",
            ).order_by(DecisionJob.created_at.desc()).limit(1))
            if last_overheard_ms is not None and event.sim_time_ms - last_overheard_ms < cooldown_ms:
                return False

        # Handle TALK ActionCompleted:
        # - Non-final turn: suppress speaker while waiting for listener's MessageDelivered reply.
        # - Final ended turn: wake both speaker & partner, skipping a partner already busy/conversing.
        if event.type is EventType.ACTION_COMPLETED and event.payload.get("type") == "TALK":
            if event.payload.get("conversation_ended") is True:
                if actor.agent_id != event.payload.get("agent_id") and (
                    actor.action_id is not None or _in_active_conversation(actor, run.sim_time_ms)
                ):
                    return False
            else:
                active_conv = actor.state.get("active_conversation") if isinstance(actor.state, dict) else None
                if (
                    isinstance(active_conv, dict)
                    and not active_conv.get("ended", False)
                    and active_conv.get("last_speaker_id") == actor.agent_id
                    and run.sim_time_ms < int(active_conv.get("locked_until_ms", 0))
                ):
                    return False

        if event.type is EventType.ACTION_INTERRUPTED:
            if event.payload.get("reason") not in WAKE_INTERRUPTS:
                return False
            if event.payload.get("run_epoch") != run.run_epoch:
                return False
            if actor.action_id is not None or _in_active_conversation(actor, run.sim_time_ms):
                return False

        rejection_count = 0
        rejection_schedule_id = None
        if event.type in (EventType.AGENT_ARRIVED, EventType.ACTION_COMPLETED, EventType.ACTION_REJECTED):
            command = await session.get(CommandRecord, event.causation_id)
            if command is None or command.run_id != run.run_id or command.payload.get("run_epoch") != run.run_epoch:
                return False
            if event.type is EventType.ACTION_REJECTED:
                reason = event.payload.get("reason")
                recoverable = run.config_snapshot.get("campus_clock") and reason in {
                    "invalid_action", "invalid_schedule", "invalid_target", "no_route", "target_busy",
                    "not_nearby", "actor_busy", "dialogue_turn_limit", "invalid_message",
                }
                if reason not in RETRYABLE_REJECTIONS and not recoverable:
                    return False
                if not command.request_id.startswith("proposal:"):
                    return False
                origin = await session.get(DecisionJob, command.request_id.removeprefix("proposal:"))
                if (origin is None or origin.run_id != run.run_id
                        or origin.run_epoch != run.run_epoch or origin.agent_id != actor.agent_id):
                    return False
                rejection_schedule_id = event.payload.get("schedule_id")
                rejection_count = 1
                if origin.input_context.get("rejection_schedule_id") == rejection_schedule_id:
                    rejection_count += origin.input_context.get("rejection_count", 0)
                if rejection_count >= 3 and not run.config_snapshot.get("campus_clock"):
                    return False
        elif event.type is EventType.MESSAGE_DELIVERED:
            command = await session.get(CommandRecord, event.causation_id)
            if command is not None and (
                command.run_id != run.run_id or command.payload.get("run_epoch") != run.run_epoch
            ):
                return False
        elif event.type in (EventType.RUN_STARTED, EventType.RUN_RESUMED):
            if event.payload.get("run_epoch") != run.run_epoch:
                return False
        # NoticePublished & AgentObserved carry no run_epoch; _rule_run(run) guarantees non-terminal run.

        stimuli = dict(activity_stimuli or {})
        if aid := event.payload.get("activity_id"):
            stimuli[aid] = max(event.seq, stimuli.get(aid, 0))
        context = {
            "activity_stimuli": stimuli,
            "source_event_seq": event.seq,
            "source_event_type": event.type.value,
            "rejection_count": rejection_count,
            "rejection_schedule_id": rejection_schedule_id,
        }
        if is_overheard:
            context["overheard"] = True
            context["overheard_sim_time_ms"] = event.sim_time_ms
        return await self._enqueue(
            session, run, actor, event, task_key("event", event.event_id, actor.agent_id), context,
            merge=not is_overheard,
        )

    async def _enqueue(
        self, session: AsyncSession, run: Run, actor: AgentState, event: DomainEvent,
        key: str, context: dict, *, merge: bool,
    ) -> bool:
        if actor.agent_id == player_id(run.config_snapshot):
            return False
        job_id = f"job-{uuid4().hex}"
        values = dict(
            job_id=job_id, task_key=key, run_id=run.run_id, agent_id=actor.agent_id,
            source_event_id=event.event_id, run_epoch=run.run_epoch,
            agent_plan_version=actor.plan_version, context_event_seq=run.last_seq,
            input_context=context,
        )
        while True:
            inserted = await session.scalar(insert(DecisionJob).values(**values).on_conflict_do_nothing()
                                            .returning(DecisionJob.job_id))
            if inserted is not None:
                logger.info("Rule task queued run_id=%s agent_id=%s job_id=%s source_event_id=%s correlation_id=%s",
                            run.run_id, actor.agent_id, job_id, event.event_id, event.correlation_id)
                return True
            campus = bool(run.config_snapshot.get("campus_clock"))
            if (not merge and not campus) or await session.scalar(select(exists().where(DecisionJob.task_key == key))):
                return False
            active = await session.scalar(select(DecisionJob).where(
                DecisionJob.run_id == run.run_id, DecisionJob.agent_id == actor.agent_id,
                DecisionJob.status.in_(ACTIVE),
            ).with_for_update())
            if active is None:
                continue
            if campus:
                # The fresh context reads all due schedules. A schedule tick never displaces
                # a committed message/completion, even when deliveries arrive out of order.
                reasons = sorted({*active.input_context.get("wake_reasons", ()),
                                  *context.get("wake_reasons", ()), context["source_event_type"]})
                stimuli = dict(active.input_context.get("activity_stimuli", {}))
                for aid, seq in context.get("activity_stimuli", {}).items():
                    stimuli[aid] = max(seq, stimuli.get(aid, 0))
                if stimuli:
                    active.input_context = {**active.input_context, "activity_stimuli": stimuli}
                watermark = max(event.seq, active.input_context.get("stimulus_seq", 0),
                                active.input_context.get("source_event_seq", 0))
                if reasons != active.input_context.get("wake_reasons") or watermark != active.input_context.get("stimulus_seq"):
                    active.input_context = {**active.input_context, "wake_reasons": reasons, "stimulus_seq": watermark}
                if not merge:
                    return False
            previous = active.input_context.get("pending_stimulus", {})
            if campus and previous and event.type in (EventType.AGENT_OBSERVED, EventType.OBJECT_OBSERVED):
                return False
            if event.seq > max(previous.get("event_seq", 0), active.input_context.get("source_event_seq", 0)):
                active.input_context = {
                    **active.input_context, "pending_stimulus": {
                        "event_id": event.event_id, "event_seq": event.seq, "correlation_id": event.correlation_id,
                    },
                }
                active.needs_reevaluation = True
            return False

    async def _wake_reminders(self) -> int:
        # Use the latest immutable revision. The partial due index excludes consumed reminders.
        async with self.sessions() as session:
            ids = (await session.scalars(select(Entry.run_id).join(Run, Run.run_id == Entry.run_id)
                .where(Run.status == "RUNNING", Entry.due_ms <= Run.sim_time_ms, latest())
                .distinct().order_by(Entry.run_id))).all()
        count = 0
        for rid in ids:
            async with self.sessions.begin() as session:
                run = await _share_run(session, rid)
                if not run or run.status != "RUNNING":
                    continue
                rows = (await session.scalars(select(Entry).where(
                    Entry.run_id == rid, Entry.due_ms <= run.sim_time_ms, latest())
                    .order_by(Entry.due_ms, Entry.seq))).all()
                handled = set()
                for note in rows:
                    aid = note.agent_id
                    if aid in handled:
                        continue
                    handled.add(aid)
                    actor = await session.get(AgentState, (rid, aid))
                    if (not actor or sleeping(actor) or actor.action_type == "TALK"
                            or _in_active_conversation(actor, run.sim_time_ms)
                            or _action_ending_soon(actor, run, self.action_tail_guard_ms)
                            or await session.scalar(select(_pending_proposal(rid, aid)))
                            or await session.scalar(select(_partner_speaking_to(rid, aid)))):
                        continue
                    source = await session.get(EventRecord, note.event_id)
                    count += await self._enqueue(session, run, actor, event_from_record(source),
                        task_key("reminder", rid, run.run_epoch, aid, note.item_id, note.seq),
                        {"source_event_type": "Reminder", "source_event_seq": run.last_seq,
                         "wake_reasons": ["Reminder"]}, merge=False)
        return count

    async def wake_due(self) -> int:
        due = cast(AgentState.plan["next_evaluation_at_sim_time_ms"].astext, BigInteger)
        wakeable_action = or_(AgentState.action_type.is_(None), AgentState.action_type != "TALK")
        async with self.sessions() as session:
            run_ids = (await session.scalars(select(Run.run_id).join(
                AgentState, AgentState.run_id == Run.run_id,
            ).where(
                Run.status == "RUNNING", Run.config_snapshot["schema_version"].astext.in_(("2", "3")),
                due <= Run.sim_time_ms,
                wakeable_action,
            ).distinct().order_by(Run.run_id))).all()
        created = await self._wake_reminders()
        for run_id in run_ids:
            async with self.sessions.begin() as session:
                run = await _share_run(session, run_id)
                if run is None or run.status != "RUNNING" or not _rule_run(run):
                    continue
                actors = (await session.scalars(select(AgentState).where(
                    AgentState.run_id == run_id,
                    due <= run.sim_time_ms,
                    wakeable_action,
                    ~_pending_proposal(run_id, AgentState.agent_id),
                    ~_partner_speaking_to(run_id, AgentState.agent_id),
                ).order_by(AgentState.agent_id))).all()
                for actor in actors:
                    if actor.agent_id == player_id(run.config_snapshot):
                        continue
                    reasons = actor.plan.get("wake_reasons", ["schedule"])
                    if sleeping(actor) or (
                        actor.action_id and actor.action_ends_at_ms is not None and actor.action_ends_at_ms <= run.sim_time_ms
                    ):
                        continue
                    if _action_ending_soon(actor, run, self.action_tail_guard_ms, wake_reasons=reasons):
                        continue
                    if _in_active_conversation(actor, run.sim_time_ms):
                        continue
                    record = await session.scalar(select(EventRecord).where(
                        EventRecord.run_id == run_id, EventRecord.type == EventType.DECISION_RECORDED.value,
                        EventRecord.causation_id == actor.plan.get("last_proposal_command_id"),
                        EventRecord.payload["agent_id"].astext == actor.agent_id,
                    ).order_by(EventRecord.seq.desc()).limit(1))
                    if record is None and run.config_snapshot.get("campus_clock"):
                        # A restored host can have a due reminder but no prior decision.
                        record = await session.scalar(select(EventRecord).where(
                            EventRecord.run_id == run_id, EventRecord.type.in_(("RunStarted", "RunResumed"))
                        ).order_by(EventRecord.seq.desc()).limit(1))
                    if record is None:
                        continue
                    key = task_key("wake", run_id, run.run_epoch, actor.agent_id, actor.plan_version,
                                   actor.plan["next_evaluation_at_sim_time_ms"])
                    trigger = "ScheduleDue" if "schedule" in reasons else "Reevaluation"
                    created += await self._enqueue(
                        session, run, actor, event_from_record(record), key,
                        {"source_event_seq": record.seq, "source_event_type": trigger, "rejection_count": 0,
                         "wake_reasons": reasons,
                         "activity_stimuli": {reason.split(":", 1)[1]: record.seq for reason in reasons
                                              if reason.startswith(("host:", "speech:"))}},
                        merge=False,
                    )
        return created

    async def claim(self) -> JobClaim | None:
        async with self.sessions() as session:
            candidates = (await session.execute(select(DecisionJob.job_id, DecisionJob.run_id).join(
                Run, Run.run_id == DecisionJob.run_id,
            ).where(
                Run.status == "RUNNING",
                or_(
                    (DecisionJob.status == "pending") & (DecisionJob.next_attempt_at <= func.now())
                    & ~_pending_proposal(DecisionJob.run_id, DecisionJob.agent_id)
                    & ~_actor_talking(DecisionJob.run_id, DecisionJob.agent_id)
                    & ~_partner_speaking_to(DecisionJob.run_id, DecisionJob.agent_id),
                    (DecisionJob.status == "running") & (DecisionJob.lease_expires_at <= func.now()),
                ),
            ).order_by(DecisionJob.next_attempt_at, DecisionJob.created_at, DecisionJob.job_id).limit(50))).all()

        reclaimed_targets: list[tuple[str, str]] = []
        claimed: JobClaim | None = None
        for job_id, run_id in candidates:
            async with self.sessions.begin() as session:
                run = await _share_run(session, run_id)
                if run is None or run.status != "RUNNING" or not _rule_run(run):
                    continue
                job = await session.scalar(select(DecisionJob).where(
                    DecisionJob.job_id == job_id,
                ).with_for_update(skip_locked=True))
                if job is None or job.status not in ACTIVE:
                    continue
                now = await session.scalar(select(func.clock_timestamp()))
                if job.agent_id == player_id(run.config_snapshot):
                    self._cancel(job, now, "player_controlled")
                    reclaimed_targets.append((run_id, job_id))
                    continue
                if job.run_epoch != run.run_epoch:
                    self._cancel(job, now, "stale_epoch")
                    reclaimed_targets.append((run_id, job_id))
                    continue
                if job.status == "running":
                    if job.lease_expires_at is not None and job.lease_expires_at <= now:
                        logger.warning("lease_expired job=%s attempt=%d", job_id, job.attempts)
                        await self._retry(session, run, job, now, "lease_expired")
                        reclaimed_targets.append((run_id, job_id))
                    continue
                if (
                    job.next_attempt_at > now
                    or await session.scalar(select(_pending_proposal(run_id, job.agent_id)))
                    or await session.scalar(select(_actor_talking(run_id, job.agent_id)))
                    or await session.scalar(select(_partner_speaking_to(run_id, job.agent_id)))
                ):
                    continue

                actor = None
                if run.config_snapshot.get("campus_clock"):
                    actor = await session.get(AgentState, (run_id, job.agent_id))
                    if actor and sleeping(actor):
                        self._cancel(job, now, "sleeping")
                        continue
                    if actor and actor.action_id and actor.action_ends_at_ms is not None and actor.action_ends_at_ms <= run.sim_time_ms:
                        continue
                source_type = job.input_context.get("source_event_type")
                if run.config_snapshot.get("campus_clock") and actor:
                    if (job.input_context.get("source_event_seq", 0) <= actor.plan.get("sleep_through_seq", -1)
                            or (source_type in ("ScheduleDue", "Reevaluation") and not actor.plan.get("wake_reasons"))):
                        self._cancel(job, now, "obsolete_stimulus")
                        await self._promote_stimulus(session, run, job)
                        continue
                    if job.input_context.get("rejection_count", 0) >= 3:
                        source_type = "RuleRecovery"
                if (source_type == EventType.ACTION_STARTED.value and actor
                        and _in_active_conversation(actor, run.sim_time_ms)):
                    self._cancel(job, now, "conversation_protected")
                    await self._promote_stimulus(session, run, job)
                    continue
                if source_type == EventType.MESSAGE_DELIVERED.value and job.input_context.get("overheard"):
                    if actor is None:
                        actor = await session.get(AgentState, (run_id, job.agent_id))
                    if actor is not None and (
                        actor.action_type in ("MOVE", "TALK")
                        or actor.action_payload.get("activity_role") == "host"
                        or _in_active_conversation(actor, run.sim_time_ms)
                    ):
                        self._cancel(job, now, "stale_overheard")
                        await self._promote_stimulus(session, run, job)
                        continue
                if source_type in (EventType.AGENT_OBSERVED.value, EventType.OBJECT_OBSERVED.value, "ScheduleDue"):
                    if actor is None:
                        actor = await session.get(AgentState, (run_id, job.agent_id))
                    if actor is not None:
                        in_conv = _in_active_conversation(actor, run.sim_time_ms)
                        stale_obs = source_type in (EventType.AGENT_OBSERVED.value, EventType.OBJECT_OBSERVED.value) and (
                            actor.action_id is not None or in_conv
                        )
                        stale_sched = source_type == "ScheduleDue" and (
                            actor.action_type == "TALK" or in_conv
                        )
                        if stale_obs or stale_sched:
                            reason = "stale_observation" if stale_obs else "stale_schedule_wake"
                            self._cancel(job, now, reason)
                            await self._promote_stimulus(session, run, job)
                            continue
                if _action_ending_soon(
                    actor,
                    run,
                    self.action_tail_guard_ms,
                    wake_reasons=tuple(job.input_context.get("wake_reasons", ())),
                    source_type=source_type,
                ):
                    continue
                if run.config_snapshot.get("campus_clock"):
                    logger.info("campus_queue job=%s wait_ms=%d", job.job_id, (now-job.created_at).total_seconds()*1000)

                job.attempts += 1
                job.status = "running"
                job.claimed_by = uuid4().hex
                job.lease_expires_at = now + self.lease
                job.error_code = None
                logger.info("Rule task claimed run_id=%s job_id=%s attempt=%s", run_id, job_id, job.attempts)
                claimed = JobClaim(
                    job_id,
                    run_id,
                    job.agent_id,
                    job.run_epoch,
                    job.claimed_by,
                    job.attempts,
                    source_event_id=job.source_event_id,
                    source_event_type=source_type,
                    wake_reasons=tuple(job.input_context.get("wake_reasons", ())),
                    activity_stimuli=tuple(sorted(job.input_context.get("activity_stimuli", {}))),
                )
                break

        if reclaimed_targets and self.budget is not None:
            for target_run_id, target_job_id in reclaimed_targets:
                await self.budget.reclaim_orphans(run_id=target_run_id, job_id=target_job_id)
        return claimed

    async def _owned(self, session: AsyncSession, claim: JobClaim) -> tuple[Run, DecisionJob, datetime] | None:
        run = await _share_run(session, claim.run_id)
        if run is None:
            return None
        job = await session.scalar(select(DecisionJob).where(
            DecisionJob.job_id == claim.job_id, DecisionJob.run_id == claim.run_id,
        ).with_for_update())
        if job is None or job.status != "running" or job.claimed_by != claim.token or job.attempts != claim.attempt:
            return None
        now = await session.scalar(select(func.clock_timestamp()))
        if run.status in TERMINAL or run.run_epoch != claim.run_epoch:
            self._cancel(job, now, "run_terminal" if run.status in TERMINAL else "stale_epoch")
            return None
        if job.lease_expires_at is None or job.lease_expires_at <= now:
            return None
        return run, job, now

    @staticmethod
    def _cancel(job: DecisionJob, now: datetime, reason: str) -> None:
        job.status = "cancelled"
        job.error_code = reason
        job.claimed_by = job.lease_expires_at = None
        job.completed_at = now
        job.result = _result(error_code=reason)

    async def renew(self, claim: JobClaim) -> bool:
        async with self.sessions.begin() as session:
            owned = await self._owned(session, claim)
            if not owned:
                return False
            run, job, now = owned
            if run.status != "RUNNING":
                return False
            job.lease_expires_at = now + self.lease
            return True

    async def record_context(self, claim: JobClaim, context: DecisionContext) -> bool:
        async with self.sessions.begin() as session:
            owned = await self._owned(session, claim)
            if owned is None:
                return False
            _, job, _ = owned
            if (context.run_id, context.agent_id, context.run_epoch) != (claim.run_id, claim.agent_id, claim.run_epoch):
                raise ValueError("rule context does not match its claim")
            # A normal stimulus merged between claim and context capture must get
            # a general decision. Reclaim the same job before reserving any budget.
            if context.speech_task and tuple(job.input_context.get("wake_reasons", ())) != claim.wake_reasons:
                job.status = "pending"
                job.claimed_by = job.lease_expires_at = None
                job.attempts -= 1
                return False
            job.input_context = {**job.input_context, "context": context.model_dump(mode="json")}
            job.agent_plan_version = context.agent_plan_version
            job.context_event_seq = context.context_event_seq
            job.input_context_versions = {"resource_revisions": [list(entry) for entry in context.resource_revisions]}
            return True

    async def complete(self, claim: JobClaim, context: DecisionContext, proposal: ActionProposal) -> bool:
        async with self.sessions.begin() as session:
            owned = await self._owned(session, claim)
            if owned is None:
                return False
            run, job, now = owned
            if job.agent_id == player_id(run.config_snapshot) or proposal.source == "human":
                self._cancel(job, now, "player_controlled")
                return False
            if context.campus_clock and run.status != "RUNNING":
                self._cancel(job, now, "run_paused")
                return False
            if job.input_context.get("context") != context.model_dump(mode="json") or proposal.agent_id != claim.agent_id:
                raise ValueError("rule result does not match its recorded context")
            source = await session.get(EventRecord, job.source_event_id)
            if source is None:
                raise ValueError("rule task lacks a committed source event")
            effective_context = context
            if (
                proposal.schedule_updates
                and context.simulation_mode == "hybrid"
                and context.agent_tier != "background"
            ):
                open_ids = {loc.location_id for loc in context.known_locations if loc.is_open}
                base_items = [sched.model_dump(mode="json") for sched in context.pending_schedules()]
                merged_dicts = apply_schedule_updates_to_items(
                    base_items,
                    proposal.schedule_updates,
                    sim_time_ms=context.sim_time_ms,
                    open_location_ids=open_ids, campus=context.campus_clock is not None,
                )
                effective_context = context.model_copy(
                    update={"schedule": tuple(RuleScheduleItem.model_validate(entry) for entry in merged_dicts)}
                )

            item = effective_context.next_schedule()
            if (proposal.action == ActionType.TALK or proposal.routine_step or proposal.continue_current or proposal.release_turn
                    or proposal.action in (ActionType.PICK_UP, ActionType.PLACE)):
                schedule_id = None
            elif proposal.source == "rule":
                schedule_id = item.schedule_id if item is not None else None
            elif (
                proposal.action == ActionType.MOVE
                and item is not None
                and item.at_sim_time_ms <= effective_context.sim_time_ms
                and proposal.target == item.target_location_id
            ):
                schedule_id = item.schedule_id
            else:
                schedule_id = None

            observed = context.current_action or context.ongoing_action
            proposal_data = proposal.model_dump(mode="json", exclude_none=False)
            if context.campus_clock:
                proposal_data["observed_at_ms"] = context.sim_time_ms
                if proposal.action == ActionType.JOIN_ACTIVITY:
                    activity = next((a for a in context.known_activities if a.activity_id == proposal.target), None)
                    if activity and activity.activity_type:
                        proposal_data["transition_version"] = activity.transition_version
                        if proposal.continue_current or proposal.message:
                            proposal_data["opportunity_index"] = activity.opportunity_index
            command = CommandEnvelope(
                command_id=f"cmd-{uuid4().hex}", request_id=f"proposal:{job.job_id}",
                run_id=run.run_id, type=CommandKind.PROPOSE_ACTION,
                payload={
                    "run_epoch": context.run_epoch, "agent_plan_version": context.agent_plan_version,
                    "resource_revisions": [pair for pair in context.resource_revisions if pair[0] == proposal.target],
                    "proposal": proposal_data, "expires_at_sim_time_ms": context.sim_time_ms + PROPOSAL_VALIDITY_MS,
                    "schedule_id": schedule_id,
                    **({"observed_action_id": observed.action_id} if context.campus_clock and observed else {}),
                },
            )
            receipt = await PostgresTransactionalCommandWriter(session).append(
                command, source.correlation_id, source.event_id,
            )
            if proposal.source == "model":
                handled_ids = {
                    *effective_context.completed_schedule_ids,
                    *effective_context.superseded_schedule_ids,
                    effective_context.active_schedule_id,
                    schedule_id,
                }
                if proposal.action == ActionType.TALK:
                    next_item = min(
                        (
                            sched for sched in effective_context.schedule
                            if sched.schedule_id not in handled_ids
                        ),
                        key=lambda sched: (sched.at_sim_time_ms, sched.schedule_id),
                        default=None,
                    )
                else:
                    next_item = min(
                        (
                            sched for sched in effective_context.schedule
                            if sched.schedule_id not in handled_ids
                            and sched.at_sim_time_ms > effective_context.sim_time_ms
                        ),
                        key=lambda sched: (sched.at_sim_time_ms, sched.schedule_id),
                        default=None,
                    )
                due = next_item.at_sim_time_ms if next_item is not None else None
            else:
                if item is not None and schedule_id is not None and (proposal.action == ActionType.MOVE or (
                    effective_context.current_action is None and item.at_sim_time_ms <= effective_context.sim_time_ms
                    and item.target_location_id == effective_context.location_id
                )):
                    item = effective_context.next_schedule(excluding=item.schedule_id)
                due = item.at_sim_time_ms if item is not None else None
            job.result = _result(proposal_data, receipt.command_id, due)
            if context.cognition and proposal.personal_notes:
                job.result["personal_notes"] = [n.model_dump(mode="json") for n in proposal.personal_notes]
            job.status = "completed"
            job.completed_at = now
            job.error_code = None
            job.claimed_by = job.lease_expires_at = None
            proposed_busy = proposal.action in (
                ActionType.MOVE, ActionType.TALK, ActionType.JOIN_ACTIVITY,
            ) or (proposal.action == ActionType.WAIT and proposal.duration_ms is not None)
            await self._promote_stimulus(session, run, job, proposed_busy=proposed_busy)
            logger.info("Rule proposal persisted run_id=%s job_id=%s command_id=%s source_event_id=%s correlation_id=%s",
                        run.run_id, job.job_id, receipt.command_id, source.event_id, source.correlation_id)
            return True

    async def _promote_stimulus(
        self, session: AsyncSession, run: Run, job: DecisionJob, *, proposed_busy: bool = False
    ) -> None:
        stimulus = job.input_context.get("pending_stimulus")
        if not job.needs_reevaluation or not stimulus:
            return
        job.needs_reevaluation = False
        job.input_context = {key: value for key, value in job.input_context.items() if key != "pending_stimulus"}
        if job.status == "completed" and stimulus["event_seq"] <= job.context_event_seq:
            return
        record = await session.get(EventRecord, stimulus["event_id"])
        actor = await session.get(AgentState, (run.run_id, job.agent_id))
        if record is not None and actor is not None:
            if record.type in (EventType.AGENT_OBSERVED.value, EventType.OBJECT_OBSERVED.value) and (
                proposed_busy or actor.action_id is not None or _in_active_conversation(actor, run.sim_time_ms)
            ):
                return
            await session.flush()
            # Only one event owns the follow-up job. Preserve every activity
            # that changed after the model's context was read, even out of order.
            unseen = {
                aid: seq for aid, seq in job.input_context.get("activity_stimuli", {}).items()
                if seq > actor.plan.get("sleep_through_seq", -1)
                and (job.status != "completed" or seq > job.context_event_seq)
            }
            await self._event_task(session, run, actor, event_from_record(record), activity_stimuli=unseen)

    async def _retry(self, session: AsyncSession, run: Run, job: DecisionJob, now: datetime, reason: str) -> None:
        job.claimed_by = job.lease_expires_at = None
        job.error_code = reason
        if job.attempts < MAX_ATTEMPTS:
            job.status = "pending"
            job.next_attempt_at = now + timedelta(seconds=job.attempts)
        else:
            job.status = "failed"
            job.completed_at = now
            job.result = _result(error_code=reason)
            await self._promote_stimulus(session, run, job)

    async def fail(self, claim: JobClaim, error_code: str) -> bool:
        async with self.sessions.begin() as session:
            owned = await self._owned(session, claim)
            if owned is None:
                return False
            run, job, now = owned
            await self._retry(session, run, job, now, error_code)
            return True

    async def retry_failed(self, job_id: str) -> bool:
        async with self.sessions.begin() as session:
            run_id = await session.scalar(select(DecisionJob.run_id).where(DecisionJob.job_id == job_id))
            if run_id is None:
                return False
            run = await _share_run(session, run_id)
            job = await session.scalar(select(DecisionJob).where(DecisionJob.job_id == job_id).with_for_update())
            if run is None or job is None or not _rule_run(run) or job.status != "failed" or job.run_epoch != run.run_epoch:
                return False
            if await session.scalar(select(exists().where(
                CommandRecord.request_id == f"proposal:{job_id}",
            ))) or await session.scalar(select(exists().where(
                DecisionJob.run_id == run_id, DecisionJob.agent_id == job.agent_id, DecisionJob.status.in_(ACTIVE),
            ))):
                return False
            job.status = "pending"
            job.error_code = None
            job.attempts = 0
            job.result = None
            job.completed_at = None
            job.next_attempt_at = await session.scalar(select(func.clock_timestamp()))
            return True
