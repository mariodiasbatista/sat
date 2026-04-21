"""
Pure, strategy-agnostic primitives.

These helpers encode objective definitions (what IS an FVG, what IS a
retracement) that are shared by every FVG-based strategy. They never decide
what to do with the result — that is the individual strategy's job.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import List, Optional

from .base import Candle, Signal


def find_first_breakout(
    candles: List[Candle],
    or_high: float,
    or_low: float,
) -> Optional[tuple[str, Candle]]:
    """
    Return ('LONG' | 'SHORT', candle) for the first candle whose *close*
    crosses the OR. Returns None if no breakout is found in `candles`.
    """
    for c in candles:
        if c.close > or_high:
            return "LONG", c
        if c.close < or_low:
            return "SHORT", c
    return None


def find_fvg(
    c1: List[Candle],
    direction: str,
    after_ts: datetime,
    window_minutes: int,
) -> Optional[tuple[float, float, datetime]]:
    """
    First 3-candle FVG on 1-min matching `direction`, forming within
    `window_minutes` after `after_ts`. Returns (zone_low, zone_high, fvg_ts).
    """
    deadline = after_ts + timedelta(minutes=window_minutes)
    candles = [c for c in c1 if after_ts <= c.ts <= deadline]
    if len(candles) < 3:
        return None
    for i in range(len(candles) - 2):
        a, _, c = candles[i], candles[i + 1], candles[i + 2]
        if direction == "LONG" and a.high < c.low:
            return a.high, c.low, c.ts
        if direction == "SHORT" and a.low > c.high:
            return c.high, a.low, c.ts
    return None


def find_retracement(
    c1: List[Candle],
    zone_low: float,
    zone_high: float,
    after_ts: datetime,
) -> Optional[Candle]:
    """First 1-min candle after `after_ts` whose range touches the zone."""
    for c in c1:
        if c.ts <= after_ts:
            continue
        if c.low <= zone_high and c.high >= zone_low:
            return c
    return None


def build_signal(
    *,
    direction: str,
    zone_low: float,
    zone_high: float,
    or_high: float,
    or_low: float,
    breakout_ts: datetime,
    fvg_ts: datetime,
    retracement_ts: datetime,
    rr_multiple: float,
    min_stop_distance: float,
) -> Optional[Signal]:
    """Compute entry/SL/TP from zone + direction. Returns None if SL too tight."""
    entry = zone_high if direction == "LONG" else zone_low
    sl = zone_low if direction == "LONG" else zone_high
    risk = abs(entry - sl)
    if risk < min_stop_distance:
        return None
    tp = entry + rr_multiple * risk if direction == "LONG" else entry - rr_multiple * risk
    return Signal(
        direction=direction,
        entry=entry, sl=sl, tp=tp,
        fvg_zone_low=zone_low, fvg_zone_high=zone_high,
        or_high=or_high, or_low=or_low,
        breakout_ts=breakout_ts, fvg_ts=fvg_ts, retracement_ts=retracement_ts,
    )
