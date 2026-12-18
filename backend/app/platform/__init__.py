"""platform —— 事件总线 / outbox / 进程壳 / 运行时容器（共享基础设施）。

不含业务逻辑，被业务模块依赖，不反向依赖业务模块（仅编排时需要）。
"""
from app.platform.runtime import Resources, build_resources
from app.platform.transport import EventHub, RedisStreamTransport, reconcile_once
from app.platform.dispatch_port import DispatchItem, DispatchQueue
from app.platform.dispatch import PostgresDispatchQueue
from app.platform.outbox_dispatcher import OutboxDispatcher
from app.platform.base import Loop, repeat, run_process
from app.platform.consumers import cognition_consumer, run_display
from app.platform.outbox import run as run_outbox
from app.platform.demo import initialize_demo
from app.platform.demo_data import DEFAULT_EXPERIMENT_ID, DEFAULT_RUN_ID, default_config

__all__ = [
    "Resources", "build_resources",
    "EventHub", "RedisStreamTransport", "reconcile_once",
    "DispatchItem", "DispatchQueue", "PostgresDispatchQueue", "OutboxDispatcher",
    "Loop", "repeat", "run_process",
    "cognition_consumer", "run_display", "run_outbox",
    "initialize_demo", "DEFAULT_EXPERIMENT_ID", "DEFAULT_RUN_ID", "default_config",
]
