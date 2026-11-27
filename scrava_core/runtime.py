"""Deployment runtime resolution.

Every path the application needs (configuration, credentials, data, logs,
queries and assets) is derived from an explicit *app root*. The app root is
resolved from, in order:

1. the ``app_root`` argument,
2. the ``SCRAVA_HOME`` environment variable,
3. the current working directory.

The package location (``Path(__file__).parents``) is never used for data or
credentials, because an installed core lives in ``site-packages`` rather than
in the deployment directory.

Importing this module has no side effects: directories are only created when
:func:`ensure_directories` is called explicitly.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

__all__ = ["AppRuntime", "resolve_runtime", "ensure_directories"]

ENV_APP_ROOT = "SCRAVA_HOME"

DEFAULT_CONFIG_PATH = Path("config") / "scrava.toml"
DEFAULT_CREDENTIALS_DIR = "LoginDB"
DEFAULT_DATA_DIR = "Data"
DEFAULT_LOGS_DIR = Path("Data") / "logs"
DEFAULT_QUERIES_DIR = "Queries"
DEFAULT_ENGINE_QUERIES_DIR = Path("Queries") / "EngineQueries"
DEFAULT_ASSETS_DIR = "assets"


@dataclass(frozen=True)
class AppRuntime:
    """Absolute paths that describe a Scrava deployment."""

    app_root: Path
    config_path: Path
    credentials_dir: Path
    data_dir: Path
    logs_dir: Path
    queries_dir: Path
    engine_queries_dir: Path
    assets_dir: Path

    def as_dict(self) -> dict[str, Path]:
        """Return the runtime paths keyed by field name."""
        return {
            "app_root": self.app_root,
            "config_path": self.config_path,
            "credentials_dir": self.credentials_dir,
            "data_dir": self.data_dir,
            "logs_dir": self.logs_dir,
            "queries_dir": self.queries_dir,
            "engine_queries_dir": self.engine_queries_dir,
            "assets_dir": self.assets_dir,
        }


def _resolve_app_root(app_root: str | Path | None) -> Path:
    if app_root is not None:
        return Path(app_root).expanduser().resolve()

    env_root = os.environ.get(ENV_APP_ROOT)
    if env_root:
        return Path(env_root).expanduser().resolve()

    return Path.cwd().resolve()


def _resolve_config_path(config_path: str | Path | None, root: Path) -> Path:
    if config_path is None:
        return root / DEFAULT_CONFIG_PATH

    path = Path(config_path).expanduser()
    if not path.is_absolute():
        path = root / path
    return path.resolve()


def resolve_runtime(
    app_root: str | Path | None = None,
    config_path: str | Path | None = None,
) -> AppRuntime:
    """Build an :class:`AppRuntime` without touching the filesystem.

    Relative ``config_path`` values are interpreted against the resolved app
    root. An explicit ``config_path`` wins over the default
    ``<app_root>/config/scrava.toml``.
    """
    root = _resolve_app_root(app_root)
    resolved_config = _resolve_config_path(config_path, root)

    return AppRuntime(
        app_root=root,
        config_path=resolved_config,
        credentials_dir=root / DEFAULT_CREDENTIALS_DIR,
        data_dir=root / DEFAULT_DATA_DIR,
        logs_dir=root / DEFAULT_LOGS_DIR,
        queries_dir=root / DEFAULT_QUERIES_DIR,
        engine_queries_dir=root / DEFAULT_ENGINE_QUERIES_DIR,
        assets_dir=root / DEFAULT_ASSETS_DIR,
    )


def ensure_directories(runtime: AppRuntime) -> None:
    """Create the runtime directories if they do not exist yet.

    ``config_path`` refers to a file, so it is not created here. This function
    is deliberately explicit: nothing is created at import time.
    """
    if not isinstance(runtime, AppRuntime):
        raise TypeError("ensure_directories expects an AppRuntime instance")

    for directory in (
        runtime.credentials_dir,
        runtime.data_dir,
        runtime.logs_dir,
        runtime.queries_dir,
        runtime.engine_queries_dir,
        runtime.assets_dir,
    ):
        directory.mkdir(parents=True, exist_ok=True)
