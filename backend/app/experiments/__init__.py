"""experiments —— 实验/场景配置创作。

对外契约：实验模板、配置校验、实验 CRUD、Run 创建依赖的配置读取。
"""
from app.experiments.configuration import (
    ActivityConfig,
    BoundedId,
    ConfigurationError,
    PositionConfig,
    RouteConfig,
    default_config,
    default_v3_config,
    normalize_config,
    preserve_schedule_ids,
    validate_config,
)
from app.experiments.service import (
    CreateExperimentResult,
    ExperimentList,
    ExperimentService,
    ExperimentStore,
    ExperimentSummary,
    ExperimentView,
    TemplateView,
)
from app.experiments.configuration import ExperimentNotFound, validate_identifier

__all__ = [
    "ActivityConfig", "BoundedId", "ConfigurationError", "PositionConfig",
    "RouteConfig", "default_config", "default_v3_config", "normalize_config",
    "preserve_schedule_ids", "validate_config",
    "CreateExperimentResult", "ExperimentList", "ExperimentService", "ExperimentStore",
    "ExperimentSummary", "ExperimentView", "TemplateView",
    "ExperimentNotFound", "validate_identifier",
]
