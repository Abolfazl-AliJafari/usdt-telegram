"""Persistent previous price storage for change calculations."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def loadPreviousPrices(path: str) -> dict[str, float | int]:
    p = Path(path)
    if not p.exists():
        return {}
    try:
        data: Any = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {}
        out: dict[str, float | int] = {}
        for k, v in data.items():
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                out[str(k)] = v
        return out
    except Exception as exc:
        logger.warning("Failed to load previous prices file: %s", exc)
        return {}


def savePreviousPrices(path: str, prices: dict[str, float | int]) -> None:
    p = Path(path)
    try:
        p.write_text(json.dumps(prices, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as exc:
        logger.warning("Failed to save previous prices file: %s", exc)

