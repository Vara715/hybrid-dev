"""Layered, validated configuration: defaults < global < project < run overrides < CLI."""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Literal

import platformdirs
import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


Tier = Literal["brain", "senior", "free", "lightweight", "general"]


class ProviderCfg(Strict):
    enabled: bool = True
    executable: str
    tier: Tier = "general"
    requires_free_model: bool = False
    preferred_model: str | None = None
    preferred_models: list[str] = Field(default_factory=list)
    disabled_models: list[str] = Field(default_factory=list)
    allow_experimental: bool = False
    reasoning_effort: str | None = Field(None, pattern=r"^[a-zA-Z0-9_-]{1,32}$")
    max_calls_24h: int | None = Field(None, ge=0)
    max_concurrency: int = Field(1, ge=1, le=16)
    roles: list[Literal["lead", "worker", "reviewer"]] = ["worker"]
    quota_cost: float = Field(1.0, ge=0, le=2)  # relative scarcity; used by quota-saving routing
    agent: str | None = Field(None, pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.:-]{0,127}$")
    role_agents: dict[Literal["lead", "worker", "reviewer"], str] = Field(default_factory=dict)
    role_models: dict[Literal["lead", "worker", "reviewer"], str] = Field(default_factory=dict)

    @field_validator("role_agents")
    @classmethod
    def validate_role_agents(cls, value: dict[str, str]) -> dict[str, str]:
        for agent in value.values():
            if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.:-]{0,127}", agent):
                raise ValueError(f"invalid native agent name {agent!r}")
        return value

    @staticmethod
    def _validate_model_id(model: str) -> str:
        if not model or len(model) > 200 or any(c.isspace() or ord(c) < 32 for c in model) or model.startswith("-"):
            raise ValueError(f"invalid model identifier {model!r}")
        return model

    @field_validator("role_models")
    @classmethod
    def validate_role_models(cls, value: dict[str, str]) -> dict[str, str]:
        for model in value.values():
            ProviderCfg._validate_model_id(model)
        return value

    @field_validator("preferred_models", "disabled_models")
    @classmethod
    def validate_model_lists(cls, value: list[str]) -> list[str]:
        for model in value:
            ProviderCfg._validate_model_id(model)
        return value

    def model_for(self, role: Literal["lead", "worker", "reviewer"] | None = None) -> str | None:
        if role is not None and role in self.role_models:
            return self.role_models[role]
        return self.preferred_model

    def agent_for(self, role: Literal["lead", "worker", "reviewer"] | None = None) -> str | None:
        if role is not None and role in self.role_agents:
            return self.role_agents[role]
        return self.agent


class Optimization(Strict):
    profile: Literal["balanced", "quality-first", "speed-first", "quota-saving", "manual"] = "balanced"
    learning_enabled: bool = True


class Routing(Strict):
    preferred_lead: str = "codex"
    preferred_senior: str = "antigravity"
    preferred_worker: str = "opencode"
    category_providers: dict[str, str] = Field(default_factory=lambda: {"testing": "opencode"})
    automatic_fallback: bool = True
    allow_critical_downgrade: bool = False
    allow_opencode_orchestration: bool = True
    allow_free_for_complex: bool = False


class Execution(Strict):
    max_active_projects: int = Field(3, ge=1, le=32)
    max_parallel_tasks: int = Field(3, ge=1, le=32)
    adaptive_concurrency: bool = True
    max_attempts: int = Field(2, ge=1, le=10)
    auto_resume: bool = False
    lease_seconds: int = Field(60, ge=5)
    task_timeout_seconds: int = Field(1800, ge=1)
    verify_timeout_seconds: int = Field(300, ge=1)


class Qualification(Strict):
    suite_version: str = "v1"
    min_pass_rate: float = Field(0.75, ge=0, le=1)
    required_tasks: list[str] = Field(default_factory=lambda: ["feature_multifile", "test_generation"])
    task_timeout_seconds: int = Field(300, ge=1)


class Budget(Strict):
    additional_paid_usage: bool = False


class Security(Strict):
    approve_remote_push: bool = True
    approve_merge: bool = True
    approve_system_install: bool = True
    approve_external_deployment: bool = True


class Review(Strict):
    enabled: bool = True
    min_risk: Literal["medium", "high"] = "medium"   # tasks at or above this risk get an agent review (low = deterministic checks only)
    batch_max_tasks: int = Field(4, ge=1, le=16)


class Verification(Strict):
    isolation: Literal["host", "bubblewrap"] = "host"
    baseline: bool = False
    profiles: dict[str, list[list[str]]] = {}
    default_profile: str | None = None

    @model_validator(mode="after")
    def validate_commands(self):
        if self.default_profile is not None and self.default_profile not in self.profiles:
            raise ValueError("verification.default_profile must name a configured profile")
        for name, commands in self.profiles.items():
            if not name or not commands or any(not cmd or not cmd[0] or any("\0" in arg for arg in cmd) for cmd in commands):
                raise ValueError("verification profiles require a name and nonempty argv commands")
        return self

    def allows_remote_commands(self, commands: list[list[str]]) -> bool:
        allowed = {tuple(argv) for profile in self.profiles.values() for argv in profile}
        return all(tuple(argv) in allowed for argv in commands)


class Ingest(Strict):
    max_file_mb: int = Field(20, ge=1, le=500)
    max_text_chars: int = Field(200_000, ge=1000)


class Notifications(Strict):
    desktop: bool = False                  # best-effort OS notifications (Linux notify-send / macOS osascript); title only
    dedupe_window_seconds: int = Field(600, ge=0)
    external_include_details: bool = False  # plugin notifiers receive only generic titles unless you enable this


class Server(Strict):
    host: str = "127.0.0.1"
    port: int = 8765


def _default_providers() -> dict[str, ProviderCfg]:
    return {
        "codex": ProviderCfg(executable="codex", tier="brain", roles=["lead", "worker", "reviewer"], max_concurrency=1, quota_cost=1.0),
        "antigravity": ProviderCfg(executable="agy", tier="senior", roles=["lead", "worker", "reviewer"], max_concurrency=2, quota_cost=0.5),
        "opencode": ProviderCfg(
            enabled=True, executable="opencode", tier="free", requires_free_model=True,
            roles=["lead", "worker", "reviewer"], max_concurrency=2, quota_cost=0.1,
            preferred_models=[
                "opencode/deepseek-v4.1-flash-free",
                "opencode/mimo-v2.6-flash-free",
                "opencode/nemotron-3.5-super-vl-free",
                "opencode/big-pickle",
            ],
        ),
        "mock": ProviderCfg(enabled=False, executable="mock", tier="general", allow_experimental=True,
                            roles=["lead", "worker", "reviewer"], max_concurrency=4, quota_cost=0.0),
    }


class Config(Strict):
    version: int = 1
    optimization: Optimization = Optimization()
    providers: dict[str, ProviderCfg] = Field(default_factory=_default_providers)
    routing: Routing = Routing()
    execution: Execution = Execution()
    budget: Budget = Budget()
    qualification: Qualification = Qualification()
    security: Security = Security()
    review: Review = Review()
    ingest: Ingest = Ingest()
    verification: Verification = Verification()
    notifications: Notifications = Notifications()
    server: Server = Server()


class ConfigError(Exception):
    pass


def data_dir() -> Path:
    home = os.environ.get("HYBRIDDEV_HOME")
    p = Path(home) if home else Path(platformdirs.user_data_dir("hybriddev"))
    p.mkdir(parents=True, exist_ok=True)
    return p


def global_config_path() -> Path:
    home = os.environ.get("HYBRIDDEV_HOME")
    base = Path(home) if home else Path(platformdirs.user_config_dir("hybriddev"))
    return base / "config.yaml"


def _merge(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    out = dict(a)
    for k, v in b.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def _read(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as e:
        raise ConfigError(f"{path}: invalid YAML: {e}") from e
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: top level must be a mapping")
    return data


def _project_layer(project_root: Path, global_cfg: dict) -> dict:
    from hybriddev.security.policy import PathViolation, ensure_no_symlink_inside, read_bytes_no_follow

    cfg_path = project_root / ".hybriddev" / "config.yaml"
    try:
        real = ensure_no_symlink_inside(project_root, cfg_path)
        if not real.exists():
            return {}
        raw = read_bytes_no_follow(real).decode("utf-8")
    except PathViolation as exc:
        raise ConfigError(f"project config must not traverse a symbolic link or leave project root: {exc}") from exc
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"{cfg_path}: cannot read project config: {exc}") from exc
    try:
        local = yaml.safe_load(raw) or {}
    except yaml.YAMLError as e:
        raise ConfigError(f"{cfg_path}: invalid YAML: {e}") from e
    if not isinstance(local, dict):
        raise ConfigError(f"{cfg_path}: top level must be a mapping")
    # Executables and host security settings must originate from user-owned configuration.
    for key in ("security", "budget", "server"):
        if key in local and local[key] != global_cfg[key]:
            raise ConfigError(f"configure {key} in the global config: {global_config_path()}")
    verification = local.get("verification")
    if isinstance(verification, dict) and global_cfg["verification"]["isolation"] == "bubblewrap" and verification.get("isolation", "bubblewrap") != "bubblewrap":
        raise ConfigError("the project cannot disable host-required verifier isolation")
    if isinstance(verification, dict) and "profiles" in verification:
        raise ConfigError(f"define verification commands in {global_config_path()}")
    providers = local.get("providers", {})
    if isinstance(providers, dict):
        for name, value in providers.items():
            if isinstance(value, dict):
                trusted_provider = global_cfg["providers"].get(name, {})
                for field in ("max_concurrency", "max_calls_24h"):
                    maximum = trusted_provider.get(field)
                    if maximum is not None and field in value:
                        local_value = value[field]
                        if not isinstance(local_value, int) or local_value > maximum:
                            raise ConfigError(f"project {name}.{field} exceeds global limit {maximum}")
            if isinstance(value, dict) and "executable" in value:
                trusted = global_cfg["providers"].get(name, {}).get("executable")
                if value["executable"] != trusted:
                    raise ConfigError(f"configure the executable for {name} in {global_config_path()}")
    return local


SAFE_PREFERENCE_FIELDS: dict[str, set[str]] = {
    "optimization": {"profile", "learning_enabled"},
    "routing": {"preferred_lead", "preferred_worker", "automatic_fallback"},
    "notifications": {"desktop", "dedupe_window_seconds"},
}


def save_safe_preferences(updates: dict[str, Any]) -> Config:
    """Persist only allowlisted non-security runtime preferences atomically to the global config file."""
    import tempfile

    if not isinstance(updates, dict) or not updates:
        raise ConfigError("provide at least one preference section to update")
    for section, values in updates.items():
        allowed = SAFE_PREFERENCE_FIELDS.get(section)
        if allowed is None:
            raise ConfigError(f"section {section!r} must be edited directly in {global_config_path()}")
        if not isinstance(values, dict) or not values:
            raise ConfigError(f"section {section!r} must be a non-empty mapping")
        disallowed = set(values) - allowed
        if disallowed:
            raise ConfigError(f"key(s) {sorted(disallowed)} in {section!r} must be edited directly in {global_config_path()}")

    path = global_config_path()
    if path.is_symlink() or (path.parent.exists() and path.parent.is_symlink()):
        raise ConfigError(f"global config path must not be a symbolic link: {path}")
    existing = _read(path)
    merged_file = _merge(existing, updates)
    validated = Config.model_validate(_merge(Config().model_dump(), merged_file))
    path.parent.mkdir(parents=True, exist_ok=True)
    rendered = yaml.safe_dump(merged_file, sort_keys=False)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".config-")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(rendered)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return validated


def load_config(project_root: Path | None = None, overrides: dict[str, Any] | None = None,
                *, base: Config | None = None) -> Config:
    raw = base.model_dump() if base is not None else _merge(Config().model_dump(), _read(global_config_path()))
    if project_root:
        raw = _merge(raw, _project_layer(project_root, raw))
    raw = _merge(raw, overrides or {})
    try:
        return Config.model_validate(raw)
    except ValidationError as e:
        raise ConfigError(str(e)) from e
