"""Research data root path resolution shared across core and runtime modules."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Mapping, Optional

DEFAULT_RESEARCH_DATA_ROOT = Path.home() / "Library" / "Application Support" / "TradeLens AI" / "research"


def resolve_research_data_root(environ: Optional[Mapping[str, str]] = None) -> Path:
    """Resolves persistent research data root; TRADELENS_RESEARCH_DATA_ROOT takes precedence, zero /tmp fallback."""
    env_map = environ if environ is not None else os.environ
    raw = str(env_map.get("TRADELENS_RESEARCH_DATA_ROOT", "") or "").strip()
    if raw:
        return Path(raw).expanduser()
    return DEFAULT_RESEARCH_DATA_ROOT
