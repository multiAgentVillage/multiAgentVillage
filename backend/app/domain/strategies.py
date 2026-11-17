"""GoF Strategy interface and the W2 rule strategy.

The rule strategy reads only the role's own unfinished schedule (contract
section 6): never notice free text, never routes or coordinates. WAIT is a real
proposal entering the same command chain; World records DecisionRecorded and
the next evaluation time. Task keys use the contract's compact-JSON SHA-256.
"""
from __future__ import annotations

import hashlib
import json
from typing import Protocol

from app.domain.decisions import (
    ActionProposal, ActionType, DecisionContext, ScheduleItem,
)


class DecisionStrategy(Protocol):
    async def decide(self, context: DecisionContext) -> ActionProposal: ...


def pending_schedule_items(context: DecisionContext) -> tuple[ScheduleItem, ...]:
    """Unfinished schedule, ordered by (at_sim_time_ms, schedule_id)."""
    completed = set(context.completed_schedule_ids)
    return tuple(sorted(
        (item for item in context.schedule if item.schedule_id not in completed),
        key=lambda item: (item.at_sim_time_ms, item.schedule_id),
    ))


def driving_schedule_id(context: DecisionContext) -> str | None:
    """The schedule_id that drives the next decision, or None without schedule."""
    pending = pending_schedule_items(context)
    return pending[0].schedule_id if pending else None


def next_evaluation_at_sim_time_ms(
    context: DecisionContext, proposal: ActionProposal,
) -> int | None:
    """Advisory wake point for the persisted result.

    The authoritative plan is always World's AgentState.plan; this value only
    documents what the rule computed. A due item already at the target is
    handed to World for completion, so evaluation moves to the following item.
    """
    pending = pending_schedule_items(context)
    if not pending:
        return None
    item = pending[0]
    if (
        proposal.action == ActionType.WAIT
        and context.sim_time_ms >= item.at_sim_time_ms
        and context.location_id == item.target_location_id
    ):
        rest = pending[1:]
        return rest[0].at_sim_time_ms if rest else None
    return item.at_sim_time_ms


def _compact_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _key_hash(values: list[object]) -> str:
    return hashlib.sha256(_compact_json(values).encode("utf-8")).hexdigest()


def event_task_key(source_event_id: str, agent_id: str) -> str:
    """Contract section 6: event: + SHA256([source_event_id, agent_id])."""
    return "event:" + _key_hash([source_event_id, agent_id])


def wake_task_key(
    run_id: str, run_epoch: int, agent_id: str, plan_version: int, due_sim_time_ms: int,
) -> str:
    """Contract section 6: wake: + SHA256([run_id, epoch, agent_id, plan_version, due])."""
    return "wake:" + _key_hash([run_id, run_epoch, agent_id, plan_version, due_sim_time_ms])


def proposal_request_id(job_id: str) -> str:
    """Stable proposal command request_id derived from the job, never per retry."""
    return f"proposal:{job_id}"


class RuleDecisionStrategy:
    async def decide(self, context: DecisionContext) -> ActionProposal:
        pending = pending_schedule_items(context)
        if not pending:
            return ActionProposal(
                agent_id=context.agent_id, action=ActionType.WAIT, target=None,
                source="rule", summary="无待办日程，保持空闲",
            )
        item = pending[0]
        if context.current_action is not None:
            # Tasks are only created for idle roles; this guards a lost race.
            return ActionProposal(
                agent_id=context.agent_id, action=ActionType.WAIT, target=None,
                source="rule", summary="动作进行中，暂不重复评估",
            )
        if context.sim_time_ms < item.at_sim_time_ms:
            return ActionProposal(
                agent_id=context.agent_id, action=ActionType.WAIT, target=None,
                source="rule", summary="日程未到，保持空闲",
            )
        if context.location_id == item.target_location_id:
            return ActionProposal(
                agent_id=context.agent_id, action=ActionType.WAIT, target=None,
                source="rule", summary="已在目标地点，等待世界确认完成",
            )
        name = next(
            (known.name for known in context.known_locations
             if known.location_id == item.target_location_id),
            item.target_location_id,
        )
        return ActionProposal(
            agent_id=context.agent_id, action=ActionType.MOVE,
            target=item.target_location_id, source="rule",
            summary=f"按日程前往{name}",
        )
