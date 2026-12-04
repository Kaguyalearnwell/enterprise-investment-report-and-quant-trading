"""Load backend/config/v2_default.toml (separate from the legacy strategy_default.toml)."""
from __future__ import annotations

import copy
import tomllib
from pathlib import Path

from backend.config.settings import PROJECT_ROOT

V2_CONFIG = PROJECT_ROOT / "backend" / "config" / "v2_default.toml"


def load_v2_config(path: Path | None = None, overrides: dict | None = None) -> dict:
    cfg = tomllib.loads((path or V2_CONFIG).read_text(encoding="utf-8"))
    if overrides:
        cfg = merge(cfg, overrides)
    return cfg


def merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in over.items():
        out[k] = merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out
