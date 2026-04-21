"""
Strategy registry.

Every concrete Strategy class registers itself here by its `name`. Callers
(the analyst, the backtest runner) look up strategies by key.
"""
from __future__ import annotations

from typing import Dict, Type

from .base import Candle, Signal, Strategy
from .fvg_orb_15m import FvgOrb15MinStrategy
from .fvg_orb_5m import FvgOrb5MinStrategy

REGISTRY: Dict[str, Type[Strategy]] = {
    FvgOrb15MinStrategy.name: FvgOrb15MinStrategy,
    FvgOrb5MinStrategy.name: FvgOrb5MinStrategy,
}


def get(name: str) -> Strategy:
    """Instantiate a strategy by its registered name."""
    try:
        cls = REGISTRY[name]
    except KeyError:
        raise ValueError(
            f"Unknown strategy '{name}'. Available: {sorted(REGISTRY)}"
        ) from None
    return cls()


def names() -> list[str]:
    return sorted(REGISTRY)


__all__ = ["Candle", "Signal", "Strategy", "REGISTRY", "get", "names"]
