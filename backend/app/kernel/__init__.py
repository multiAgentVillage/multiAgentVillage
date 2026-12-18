"""kernel —— 共享内核：契约类型、共享错误、共享 ORM schema（方案 A）。

被所有模块依赖，但不反向依赖任何业务模块。
"""
from app.kernel.contract_types import (
    ContractModel,
    FrozenJsonObject,
    FrozenJsonValue,
    Identifier,
    NonNegativeInt,
    PositiveInt,
    UtcTimestamp,
    as_utc,
)
from app.kernel.errors import RequestConflict
from app.kernel.models import (
    Base,
    Timestamps,
    Activity,
    AgentProfile,
    AgentState,
    CommandRecord,
    ConsumerReceipt,
    DecisionJob,
    EventRecord,
    Experiment,
    LocationState,
    Memory,
    ModelCall,
    OutboxRecord,
    Run,
    Snapshot,
    COMMAND_TYPES,
    EVENT_TYPES,
)

__all__ = [
    "ContractModel", "FrozenJsonObject", "FrozenJsonValue", "Identifier",
    "NonNegativeInt", "PositiveInt", "UtcTimestamp", "as_utc",
    "RequestConflict",
    "Base", "Timestamps",
    "Activity", "AgentProfile", "AgentState", "CommandRecord", "ConsumerReceipt",
    "DecisionJob", "EventRecord", "Experiment", "LocationState", "Memory",
    "ModelCall", "OutboxRecord", "Run", "Snapshot",
    "COMMAND_TYPES", "EVENT_TYPES",
]
