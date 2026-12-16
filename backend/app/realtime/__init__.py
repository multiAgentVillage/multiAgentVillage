"""realtime —— 读模型 + WebSocket 实时展示（CQRS 读侧）。

对外契约 ``RealtimePorts``：订阅事件 → 投影 → 查询展示视图。
"""
from app.realtime.queries import (
    AgentDetail,
    AgentScheduleView,
    AgentView,
    DecisionMetricsView,
    DecisionSummaries,
    EventPage,
    LastDecisionView,
    LocationNoteView,
    LocationView,
    MemoryView,
    ModelCallMetricsView,
    RunBudgetView,
    RunMetricsView,
    RunSummary,
    RunView,
    StreamGroupMetricsView,
    WorkbenchQueries,
)
from app.realtime.realtime import ConnectionManager, RealtimeObserver
from app.realtime.workbench_store import ResourceNotFound

__all__ = [
    "AgentDetail", "AgentScheduleView", "AgentView", "DecisionMetricsView",
    "DecisionSummaries", "EventPage", "LastDecisionView", "LocationNoteView",
    "LocationView", "MemoryView", "ModelCallMetricsView", "RunBudgetView",
    "RunMetricsView", "RunSummary", "RunView", "StreamGroupMetricsView",
    "WorkbenchQueries", "ConnectionManager", "RealtimeObserver", "ResourceNotFound",
]
