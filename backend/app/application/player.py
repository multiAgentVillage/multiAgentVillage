"""Narrow, replayable player intents. No caller-supplied actor, source or schedule."""
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import Field, StrictBool, StrictStr

from app.application.workbench import RunView
from app.domain.commands import CommandEnvelope, CommandKind, PROPOSAL_VALIDITY_MS
from app.domain.configuration import BoundedId
from app.domain.contract_types import ContractModel, NonNegativeInt, PositiveInt
from app.domain.decisions import ActionProposal, PlayerObject
from app.domain.run_states import RunStatus


class Walk(ContractModel):
    action: Literal["MOVE"]
    target_tile: tuple[NonNegativeInt, NonNegativeInt]


class Talk(ContractModel):
    action: Literal["TALK"]
    target: BoundedId
    message: StrictStr = Field(min_length=1, max_length=500)
    conversation_id: BoundedId | None = None
    end_conversation: StrictBool = False


class Rest(ContractModel):
    action: Literal["WAIT"]
    duration_ms: PositiveInt = Field(le=300000)
    location_note: StrictStr | None = Field(default=None, max_length=120)


class Join(ContractModel):
    action: Literal["JOIN_ACTIVITY"]
    target: BoundedId


class Pickup(ContractModel):
    action: Literal["PICK_UP"]
    target: BoundedId
    object_version: PositiveInt


class Drop(ContractModel):
    action: Literal["PLACE"]
    target: BoundedId
    object_version: PositiveInt
    hide: StrictBool = False


class Create(ContractModel):
    action: Literal["CREATE"]
    new_object: PlayerObject


class PlayerRequest(ContractModel):
    request_id: BoundedId
    run_epoch: NonNegativeInt
    plan_version: NonNegativeInt
    sim_time_ms: NonNegativeInt
    intent: Annotated[Walk | Talk | Rest | Join | Pickup | Drop | Create, Field(discriminator="action")]

    def command(self, state: RunView) -> CommandEnvelope:
        players = [a for a in state.agents if a.tier == "player"]
        if len(players) != 1 or state.status != RunStatus.RUNNING:
            raise ValueError("当前运行未启用玩家或尚未运行")
        player = players[0]
        if (state.run_epoch != self.run_epoch or player.plan_version != self.plan_version
                or not 0 <= state.sim_time_ms - self.sim_time_ms <= PROPOSAL_VALIDITY_MS):
            raise ValueError("角色状态已更新，请重新操作")
        data = self.intent.model_dump()
        action = data.pop("action")
        summary = {"MOVE": "步行", "TALK": "交谈", "WAIT": "停留", "JOIN_ACTIVITY": "参加活动",
                   "PICK_UP": "拾取物体", "PLACE": "放下物体", "CREATE": "在脚下投放物体"}[action]
        proposal = ActionProposal(
            agent_id=player.agent_id, source="human", action="PLACE" if action == "CREATE" else action,
            target=data.pop("target", None), summary=summary, **data,
        )
        return CommandEnvelope(
            command_id=f"cmd-{uuid4().hex}", request_id=self.request_id, run_id=state.run_id,
            type=CommandKind.PROPOSE_ACTION, payload={
                "run_epoch": self.run_epoch, "agent_plan_version": self.plan_version,
                "resource_revisions": [], "proposal": proposal.model_dump(mode="json", exclude_none=False),
                "expires_at_sim_time_ms": self.sim_time_ms + PROPOSAL_VALIDITY_MS,
            },
        )
