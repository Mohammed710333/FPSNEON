r"""Persistent configuration management stored in %APPDATA%\NeonFPS\config.json."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

APP_NAME = "NeonFPS"
VALID_CORNERS = ("top-left", "top-right", "bottom-left", "bottom-right")


@dataclass
class AppConfig:
    visible: bool = True
    corner: str = "top-left"
    show_extra_metrics: bool = True
    click_through: bool = True
    custom_x: Optional[int] = None
    custom_y: Optional[int] = None
    margin: int = 16


def get_config_dir() -> Path:
    r"""Return %APPDATA%\NeonFPS, falling back to the user's Roaming directory."""
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / APP_NAME
    return Path.home() / "AppData" / "Roaming" / APP_NAME


def get_config_path() -> Path:
    """Return full path to config.json."""
    return get_config_dir() / "config.json"


def _coerce_optional_int(value: object) -> Optional[int]:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    return None


def load_config() -> AppConfig:
    """Load preferences from disk, creating defaults if missing or unreadable."""
    path = get_config_path()
    if not path.exists():
        cfg = AppConfig()
        save_config(cfg)
        return cfg

    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("Configuration root must be a JSON object")
    except (OSError, ValueError, TypeError):
        cfg = AppConfig()
        save_config(cfg)
        return cfg

    corner = str(raw.get("corner", "top-left")).lower()
    if corner not in VALID_CORNERS:
        corner = "top-left"

    margin_raw = raw.get("margin", 16)
    margin = (
        int(margin_raw)
        if isinstance(margin_raw, (int, float)) and not isinstance(margin_raw, bool)
        else 16
    )
    margin = max(0, min(margin, 128))

    return AppConfig(
        visible=bool(raw.get("visible", True)),
        corner=corner,
        show_extra_metrics=bool(raw.get("show_extra_metrics", True)),
        click_through=bool(raw.get("click_through", True)),
        custom_x=_coerce_optional_int(raw.get("custom_x")),
        custom_y=_coerce_optional_int(raw.get("custom_y")),
        margin=margin,
    )


def save_config(cfg: AppConfig) -> None:
    r"""Atomically persist configuration to %APPDATA%\NeonFPS\config.json."""
    config_dir = get_config_dir()
    config_dir.mkdir(parents=True, exist_ok=True)

    target = config_dir / "config.json"
    tmp_path = config_dir / "config.json.tmp"
    payload = json.dumps(asdict(cfg), indent=2)

    try:
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, target)
    except OSError:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
