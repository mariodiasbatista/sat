"""
Strategy A — FVG + ORB, 15-minute opening range.

Opening range is the first 3 five-minute candles (first 15 min of session).
This is the conventional ORB convention: a wider window gives the market time
to establish a meaningful range before accepting a breakout.

Full setup:
  1. OR = [max(high), min(low)] of the first 3 five-min candles
  2. Breakout = first subsequent 5-min candle whose close crosses the OR
  3. FVG = first matching 3-candle gap on 1-min within 60 min of breakout
  4. Entry = FVG zone edge on retracement
  5. SL = opposite zone edge
  6. TP = 2× SL distance
"""
from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from .base import Candle, Signal, Strategy
from . import _common


class FvgOrb15MinStrategy(Strategy):
    name = "fvg_orb_15m"
    description = "FVG + ORB — 15-min opening range (first 3×5m candles)"

    def __init__(
        self,
        fvg_window_minutes: int = 60,
        rr_multiple: float = 2.0,
        min_stop_distance: float = 0.05,
    ):
        self.fvg_window_minutes = fvg_window_minutes
        self.rr_multiple = rr_multiple
        self.min_stop_distance = min_stop_distance

    def detect(
        self,
        c5: List[Candle],
        c1: List[Candle],
        session_start: datetime,
    ) -> Optional[Signal]:
        # 1. Opening range from first 3 five-min candles
        if len(c5) < 3:
            return None
        or_candles = c5[:3]
        or_high = max(c.high for c in or_candles)
        or_low = min(c.low for c in or_candles)

        # 2. Breakout among candles 4+
        br = _common.find_first_breakout(c5[3:], or_high, or_low)
        if not br:
            return None
        direction, breakout_candle = br

        # 3. FVG on 1-min after breakout
        fvg = _common.find_fvg(c1, direction, breakout_candle.ts, self.fvg_window_minutes)
        if not fvg:
            return None
        zone_low, zone_high, fvg_ts = fvg

        # 4. Retracement into FVG
        retr = _common.find_retracement(c1, zone_low, zone_high, fvg_ts)
        if retr is None:
            return None

        # 5-6. Entry/SL/TP
        return _common.build_signal(
            direction=direction,
            zone_low=zone_low, zone_high=zone_high,
            or_high=or_high, or_low=or_low,
            breakout_ts=breakout_candle.ts, fvg_ts=fvg_ts, retracement_ts=retr.ts,
            rr_multiple=self.rr_multiple,
            min_stop_distance=self.min_stop_distance,
        )
