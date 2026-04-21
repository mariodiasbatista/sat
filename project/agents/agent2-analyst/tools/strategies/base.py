"""
Shared types and the Strategy contract.

Every strategy lives in its own module, implements `Strategy.detect`, and
returns either a fully specified `Signal` or `None`. No strategy module imports
from another — they are hermetic.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from typing import List, Optional


@dataclass
class Candle:
    ts: datetime
    open: float
    high: float
    low: float
    close: float


@dataclass
class Signal:
    direction: str            # 'LONG' | 'SHORT'
    entry: float
    sl: float
    tp: float
    fvg_zone_low: float
    fvg_zone_high: float
    or_high: float
    or_low: float
    breakout_ts: datetime     # timestamp of the 5-min candle that confirmed breakout
    fvg_ts: datetime          # timestamp of the third FVG candle
    retracement_ts: datetime  # timestamp of the 1-min candle that touched the FVG


class Strategy(ABC):
    """
    Contract for a trade-setup detector.

    A Strategy is pure: given a session's 5-min and 1-min candles, it returns
    exactly one Signal or None. It does not touch the DB, does not know about
    signal IDs, and does not emit side effects. This keeps each strategy
    testable in isolation and composable for backtesting.
    """

    # Unique key — used as the `strategy` column value in `signals` / `trades`.
    name: str = "abstract"

    # Human-readable description (shown in backtest output).
    description: str = ""

    @abstractmethod
    def detect(
        self,
        c5: List[Candle],
        c1: List[Candle],
        session_start: datetime,
    ) -> Optional[Signal]:
        """Return a Signal if the full setup is present, else None."""
        raise NotImplementedError
