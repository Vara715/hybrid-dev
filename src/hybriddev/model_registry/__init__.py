"""Model discovery catalogue and qualification helpers."""
from hybriddev.model_registry.catalog import (
    get_model,
    latest_qualification,
    list_models,
    mark_rate_limited,
    model_success_rate,
    observe,
    record_qualification,
    reset_model_state,
    select_model,
    set_model_enabled,
    sync_discovery,
)

__all__ = [
    "get_model", "latest_qualification", "list_models", "mark_rate_limited", "model_success_rate",
    "observe", "record_qualification", "reset_model_state", "select_model", "set_model_enabled", "sync_discovery",
]
