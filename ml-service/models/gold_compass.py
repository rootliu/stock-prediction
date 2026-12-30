"""Shadow direction model: slow drift, temporary shock reversal, matured odds."""
from __future__ import annotations

import os
from dataclasses import dataclass

import numpy as np
import pandas as pd


TREND = 120
WINDOW = 240
PRIOR = np.array([9.5, 1., 9.5])  # Miss, flat, hit. No directional edge.


@dataclass(frozen=True)
class History:
    dates: pd.DatetimeIndex
    close: np.ndarray
    side: np.ndarray
    shock: np.ndarray


def prepare(daily, *, shock_sessions=10):
    """All rolling features end at or before their own row, even in batch replay."""
    if isinstance(shock_sessions, bool) or not isinstance(shock_sessions, int) or shock_sessions < 1:
        raise ValueError("expected positive shock lifetime")
    dates = pd.DatetimeIndex(pd.to_datetime(daily["date"])).normalize()
    close = daily["close"].to_numpy(float)
    if dates.hasnans or dates.has_duplicates or not dates.is_monotonic_increasing:
        raise ValueError("expected ordered unique SHFE sessions")
    if not np.isfinite(close).all() or (close <= 0).any():
        raise ValueError("invalid SHFE close")
    log_price = pd.Series(np.log(close))
    # Measure the five-session move against volatility BEFORE those sessions.
    sigma = log_price.diff().rolling(20).std().shift(5).clip(lower=.001)
    z = log_price.diff(5) / (sigma * np.sqrt(5))
    event = np.sign(z.where(z.abs() >= 2))
    if shock_sessions > 1:
        event = event.ffill(limit=shock_sessions - 1)
    trend = np.sign(log_price.diff(TREND))
    side = (-event).fillna(trend).fillna(0).to_numpy(copy=True)
    side[:TREND] = 0
    return History(dates, close, side, event.notna().to_numpy())


def estimate(history, origin, horizon):
    if not isinstance(horizon, (int, np.integer)) or isinstance(horizon, bool) or horizon < 1:
        raise ValueError("expected positive trading-session horizon")
    i = history.dates.get_indexer([pd.Timestamp(origin).normalize()])[0]
    if i < 0:
        raise ValueError("unknown SHFE origin")
    c, side, shock = history.close, history.side, history.shock
    # Each of h possible non-overlapping offsets has weight 1/h. Do not treat
    # the resulting fractional exposure as an independent sample count.
    idx = np.arange(max(TREND, i - horizon + 1 - WINDOW), i - horizon + 1)
    idx = idx[side[idx] != 0]
    delta = np.round(c[idx + horizon] - c[idx], 6)
    aligned = delta * side[idx]
    # Divide after summing to preserve exact ties even when h is not a power of two.
    weight = np.where(shock[idx] == shock[i], 1., .25)
    classes = np.array([aligned < -.5, np.abs(aligned) <= .5, aligned > .5])
    posterior = PRIOR + (classes @ weight) / horizon
    miss, flat, hit = posterior / posterior.sum()
    if not side[i]:
        miss = hit = (1 - flat) / 2
    down, up = (miss, hit) if side[i] > 0 else (hit, miss)
    # A weak directional advantage moves the experimental price only slightly.
    scale = np.median(np.abs(delta / c[idx])) if len(idx) else 0.
    point = round(float(c[i] * (1 + scale * (up - down))), 2)
    best = max(down, flat, up)
    if (down, flat, up).count(best) > 1:
        direction = "undecided"
    else:
        direction = ("down", "flat", "up")[int(np.argmax([down, flat, up]))]
    return dict(
        compass_method="trend_shock_v1",
        compass_state=("insufficient" if i < TREND else "reversal" if shock[i] else "trend"),
        compass_rule=int(side[i]), compass_exposure=round(float(weight.sum() / horizon), 2),
        compass_rule_probability=float(hit) if side[i] else None,
        compass_conflict=bool(side[i] and miss > hit),
        compass_down=float(down), compass_flat=float(flat), compass_up=float(up),
        compass_direction=direction, compass_close=point,
        compass_confidence=None if direction == "undecided" else round(100 * float(best), 1),
        compass_signal="watch",
    )


def guarded(baseline, origin_close):
    """Keep the ex-ante rule separate from the posterior and the price estimate."""
    side = baseline["compass_rule"]
    down, flat, up = (baseline["compass_" + key] for key in ("down", "flat", "up"))
    # Project conflicting odds onto the neutral boundary without reallocating flat mass.
    if baseline["compass_conflict"]:
        down = up = (1 - flat) / 2
    neutral = down == up
    support = (up if side > 0 else down) if side else None
    return dict(
        compass_v2_method="trend_shock_guard_v2",
        compass_v2_direction={-1: "down", 0: "undecided", 1: "up"}[side],
        compass_v2_down=down, compass_v2_flat=flat, compass_v2_up=up,
        compass_v2_confidence=None if support is None else round(100 * support, 1),
        compass_v2_neutral=neutral,
        compass_v2_close=float(origin_close) if neutral else baseline["compass_close"],
        compass_v2_signal="watch",
    )


def annotate(daily, origin, rows):
    if not rows or os.environ.get("GOLD_SHADOW_COMPASS", "1") == "0":
        return rows
    hist = prepare(daily.loc[pd.to_datetime(daily["date"]) <= pd.Timestamp(origin)])
    output = []
    for row in rows:
        baseline = estimate(hist, origin, row["model_details"]["horizon_days"])
        if os.environ.get("GOLD_SHADOW_COMPASS_V2", "1") != "0":
            baseline.update(guarded(baseline, hist.close[-1]))
        output.append(dict(row, **baseline))
    return output
