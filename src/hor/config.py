"""Herompea configuration loader.

All machine-specific values come from environment variables so that the
repository stays portable. See config/hor.example.env for the full list.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field


class ConfigError(ValueError):
    """Raised when a required configuration value is missing or invalid."""


def _path(name: str, default: str | None = None, required: bool = False) -> str | None:
    value = os.environ.get(name, default)
    if required and not value:
        raise ConfigError(f"environment variable {name} is required")
    if value:
        value = os.path.expandvars(os.path.expanduser(value))
        if not os.path.isabs(value):
            raise ConfigError(f"{name} must be an absolute path, got {value!r}")
    return value


@dataclass(frozen=True)
class HorConfig:
    """Resolved Herompea configuration."""

    workspace: str
    evidence_dir: str
    hermes_home: str | None = None
    omp_cli: str | None = None
    omp_models_file: str | None = None
    rea_dir: str | None = None
    rea_node: str | None = None
    rea_entry: str | None = None
    default_provider: str = "hrt"
    default_model: str = "hrt/deepseek-v4.1-flash-1214"
    warnings: list[str] = field(default_factory=list)

    @property
    def rea_ready(self) -> bool:
        return all((self.rea_dir, self.rea_node, self.rea_entry))

    @property
    def omp_ready(self) -> bool:
        return all((self.omp_cli, self.omp_models_file))


def load_config(require_agents: bool = False) -> HorConfig:
    """Load configuration from the environment and validate it.

    Raises ConfigError when a mandatory value is missing or not absolute.
    """
    workspace = _path("HOR_WORKSPACE", required=True)
    evidence = _path("HOR_EVIDENCE_DIR", os.path.join(workspace, "evidence"))  # type: ignore[arg-type]

    cfg = HorConfig(
        workspace=workspace,  # type: ignore[arg-type]
        evidence_dir=evidence,  # type: ignore[arg-type]
        hermes_home=_path("HERMES_HOME"),
        omp_cli=_path("HOR_OMP_CLI"),
        omp_models_file=_path("HOR_OMP_MODELS"),
        rea_dir=_path("HOR_REA_DIR"),
        rea_node=_path("HOR_REA_NODE"),
        rea_entry=_path("HOR_REA_ENTRY"),
        default_provider=os.environ.get("HOR_PROVIDER", "hrt"),
        default_model=os.environ.get("HOR_MODEL", "hrt/deepseek-v4.1-flash-1214"),
    )

    if not os.path.isdir(cfg.workspace):
        raise ConfigError(f"HOR_WORKSPACE is not a directory: {cfg.workspace}")

    if require_agents:
        if not cfg.omp_ready:
            raise ConfigError("OMP not configured: set HOR_OMP_CLI and HOR_OMP_MODELS")
        if not cfg.rea_ready:
            raise ConfigError("REA not configured: set HOR_REA_DIR, HOR_REA_NODE, HOR_REA_ENTRY")
    else:
        if not cfg.omp_ready:
            cfg.warnings.append("OMP not configured; OMP workflows will be unavailable")
        if not cfg.rea_ready:
            cfg.warnings.append("REA not configured; REA workflows will be unavailable")

    return cfg
