"""HOR: Hermes-OMP-REA multi-agent orchestration.

Public surface of the package.
"""
from .config import ConfigError, HorConfig, load_config

__version__ = "0.1.0a0"
__all__ = ["ConfigError", "HorConfig", "load_config", "__version__"]
