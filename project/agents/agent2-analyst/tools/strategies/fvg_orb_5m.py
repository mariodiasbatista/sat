"""
Strategy B — FVG + ORB, 5-minute opening range (video variant).

Based on the instructional video where the speaker argues the 9:30-9:35
5-minute candle is meaningfully distinct "from every other 5-minute window"
and uses it alone as the opening range.

Full setup:
  1. OR = [high, low] of the first single 5-min candle
  2. Breakout = first subsequent 5-min candle whose close crosses the OR
  3. FVG = first matching 3-candle gap on 1-min within 60 min of breakout
  4. Entry = FVG zone edge on retracement
  5. SL = opposite zone edge
  6. TP = 2× SL distance

Tradeoff vs. the 15-min variant: tighter OR ⇒ more breakouts ⇒ more signals,
but stops are also tighter. Which regime wins is empirical. Use backtest.py
to compare on your own candle data.
"""
from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from .base import Candle, Signal, Strategy
from . import _common


class FvgOrb5MinStrategy(Strategy):
    name = "fvg_orb_5m"
    description = "FVG + ORB — 5-min opening range (first 1×5m candle, video variant)"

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
        # 1. Opening range from first single 5-min candle (the video's thesis)
        if len(c5) < 1:
            return None
        or_candle = c5[0]
        or_high = or_candle.high
        or_low = or_candle.low

        # 2. Breakout among candles 2+
        br = _common.find_first_breakout(c5[1:], or_high, or_low)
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
