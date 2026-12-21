import json

import pytest

from app.application.decision_service import DecisionService
from app.cognition.host_speech import PROMPT_VERSION, build_speech_request, parse_speech
from app.cognition.llm_strategy import LLMDecisionStrategy
from app.domain.commands import PauseRunCommand, ProposeActionCommand, StopRunCommand
from app.domain.decisions import KnownActivityView
from app.domain.errors import CommandRejected
from app.ports.model_gateway import InvalidModelOutput, ModelResponse, ModelTimeout
from test_stage7_public import HOST, LECTURE, World, context, join, place, waiting


def timer(**updates):
    act = KnownActivityView(activity_id=LECTURE, name="讲座", location_id="x", location_name="讲台",
                            starts_at_ms=0, ends_at_ms=90000, activity_type="hosted", status="active",
                            host_agent_id=HOST, opportunity_index=2, remaining_opportunities=2,
                            previous_speeches=("从二校门讲起",), transition_version=1)
    return context(**{**dict(agent_id=HOST, agent_name="沈知行", location_id="x", sim_time_ms=25000,
                             known_activities=(act,), trigger_event_type="Reevaluation",
                             wake_reasons=("speech:"+LECTURE,), nearby_notes=("不应出现",),
                             retrieved_memories=[dict(memory_id="s", importance=7, content="私聊秘密", sim_time_ms=1)],
                             ongoing_action=dict(action_id="act", type="JOIN_ACTIVITY", started_at_ms=0,
                                                 ends_at_ms=90000, activity_id=LECTURE)), **updates})


class Mock:
    def __init__(self, output, allow=True):
        self.output = output
        self.requests, self.calls, self.results, self.invalid = [], [], [], []
        self.allow = allow

    async def generate(self, request):
        self.requests.append(request)
        if isinstance(self.output, Exception):
            raise self.output
        return ModelResponse(text=self.output, input_tokens=100, output_tokens=20)

    async def reserve(self, run_id, job_id, **kwargs):
        self.calls.append(kwargs["prompt_version"])
        return "call" if self.allow else None

    async def settle(self, *args, **kwargs):
        self.results.append(kwargs["request_status"])

    async def mark_invalid_output(self, call_id, error):
        self.invalid.append(error)

    async def decide(self, ctx):
        service = DecisionService(LLMDecisionStrategy(self), budget=self, max_retries=1)
        return await service.decide(ctx, job_id="job")


@pytest.mark.parametrize("text", ["", "[]", "{}", "null", "bad{}", '{"message":NaN}', '{"message": true}',
                                  '{"message":[]}', '{"message":"  "}', '{"message":null,"message":"后文"}',
                                  '{"message":"\\ud800"}', '{"message":"\\u0000"}'])
def test_invalid_speech(text):
    with pytest.raises(InvalidModelOutput):
        parse_speech(text)


@pytest.mark.asyncio
@pytest.mark.parametrize("output,result", [
    ('{"message":null}', "silent"), ('{"message":" 甲 ","action":"MOVE","target":"x"}', "spoken"),
    ('{"message":1}', "invalid_model_output.speech_field"), ("{", "invalid_model_output.speech_json"),
    (ModelTimeout(), "model_timeout"), (json.dumps({"message": "风"*159+"🌲山"}), "truncated"),
])
async def test_single_request(output, result):
    mock = Mock(output)
    proposal = await mock.decide(timer())
    assert mock.calls == [PROMPT_VERSION] and len(mock.requests) == len(mock.results) == 1
    req, = mock.requests
    assert req.json_mode and req.single_attempt and "从二校门讲起" in req.prompt
    for private in ("continue_current", "JOIN_ACTIVITY", "MOVE", "不应出现", "私聊秘密", "图书馆", LECTURE):
        assert private not in req.prompt + req.system_prompt
    assert proposal.continue_current == "act" and proposal.target == LECTURE and proposal.opportunity_index == 2
    assert proposal.speech_outcome == result
    assert proposal.message == {"spoken": "甲", "truncated": "风"*159+"🌲"}.get(result)
    assert mock.invalid == ([result] if result.startswith("invalid") else [])
    assert parse_speech(json.dumps({"message":"风"*160})) == ("风"*160, "spoken")


@pytest.mark.asyncio
async def test_denied_and_exhausted():
    mock = Mock("{}", False)
    assert (await mock.decide(timer())).speech_outcome == "reservation_denied"
    assert (await mock.decide(timer(model_allowed=False, budget_exhausted=True))).speech_outcome == "budget_exhausted"
    assert mock.calls == [PROMPT_VERSION] and not mock.requests


@pytest.mark.asyncio
async def test_shared_special_ledger_and_consecutive_format_stop(tmp_path, monkeypatch):
    from pathlib import Path
    from runpy import run_path
    from app.config import Settings
    from app.infrastructure.providers.model import OpenAICompatibleProviderAdapter
    from app.ports.model_gateway import ModelUnavailable

    backend = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(backend))
    campaign = run_path(str(backend / "scripts" / "phase2_day.py"))["Campaign"]
    for _ in range(10):
        campaign("knowledge", tmp_path).claim()
    special = campaign("knowledge", tmp_path)
    gateway = special.gateway(Settings(_env_file=None, llm_base_url="https://mock.invalid"))
    outputs = iter(["{}", '{"message":null}', "{", '{"message":true}'])

    async def generate(self, request):
        return ModelResponse(text=next(outputs), input_tokens=1, output_tokens=1)

    monkeypatch.setattr(OpenAICompatibleProviderAdapter, "generate", generate)
    try:
        assert gateway.max_http_requests == special.config()["budget"]["max_model_requests"] == 190
        for _ in range(4):
            assert not gateway.blocked
            await gateway.generate(build_speech_request(timer()))
        assert gateway.blocked
        with pytest.raises(ModelUnavailable):
            campaign("knowledge", tmp_path).claim()
    finally:
        await gateway.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [
    dict(trigger_event_type="NoticePublished"), dict(trigger_event_type="ScheduleDue"),
    dict(trigger_event_type="ActionStarted"), dict(wake_reasons=("speech:"+LECTURE,"NoticePublished")),
    dict(wake_reasons=("speech:"+LECTURE,"host:other")), dict(wake_reasons=()),
    dict(schedule=[dict(schedule_id="abc", at_sim_time_ms=25000, target_location_id="x")]),
    dict(agent_id="li-mu"), dict(sim_time_ms=90000),
])
async def test_general_decision_for_mixed_stimuli(change):
    mock = Mock('{"action":"WAIT","target":null}')
    await mock.decide(timer(**change))
    assert mock.calls == ["campus-v3-unified-2-routine-2"]
    assert "MOVE" in mock.requests[0].system_prompt
    assert "续讲" not in mock.requests[0].system_prompt
    assert "本次可发言" not in mock.requests[0].prompt
    assert "从二校门讲起" not in mock.requests[0].prompt


@pytest.mark.asyncio
async def test_mixed_stimulus_keeps_action_choice_but_cannot_publish():
    ctx = timer(wake_reasons=("speech:"+LECTURE, "NoticePublished"))
    mock = Mock('{"continue_current":true}')
    proposal = await mock.decide(ctx)
    assert proposal.continue_current == "act" and not proposal.message
    assert len(mock.requests) == 1
    mock = Mock('{"continue_current":true,"message":"通用决策不能代讲"}')
    rejected = await mock.decide(ctx)
    assert rejected.continue_current == "act" and not rejected.message
    assert mock.invalid == ["invalid_model_output.public_message"]
    assert len(mock.requests) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["duplicate", "paused", "stopped", "left", "expired", "next", "epoch", "deadline", "version"])
async def test_authoritative_revalidation(state):
    sim = World()
    host = place(sim, HOST, "auditorium-stage")
    sim.advance(180000)
    join(sim, HOST, "开场")
    sim.advance(25000)
    proposal = await Mock('{"message":"续讲"}').decide(timer())
    proposal = proposal.model_copy(update=dict(continue_current=host.action_id, observed_at_ms=205000))
    identity = host.action_id, host.action_ends_at_ms, host.plan_version
    if state == "duplicate":
        event, = sim.propose(proposal)
        assert event.payload["speech_outcome"] == "spoken"
        assert event.payload["public_speech"]["message"] == "续讲"
        assert identity == (host.action_id, host.action_ends_at_ms, host.plan_version)
        assert sim.world.activities[LECTURE].state == sim.fold.activities[LECTURE].state
    elif state == "paused":
        sim.send(PauseRunCommand)
    elif state == "stopped":
        sim.send(StopRunCommand)
    elif state == "left":
        sim.propose(waiting(agent_id=HOST))
    elif state in ("expired", "next"):
        sim.advance(65000 if state == "expired" else 25000)
    elif state == "version":
        proposal = proposal.model_copy(update={"transition_version": 99})
    if state in ("epoch","deadline"):
        w = sim.world
        cmd = ProposeActionCommand(command_id="old", run_id=w.run_id, proposal=proposal, resource_revisions=(),
                                   agent_plan_version=host.plan_version, run_epoch=w.run_epoch+int(state=="epoch"),
                                   expires_at_sim_time_ms=204999 if state=="deadline" else 205999)
        assert w.validate(cmd).reason == ("stale_epoch" if state=="epoch" else "proposal_expired")
    else:
        with pytest.raises(CommandRejected):
            sim.propose(proposal)
