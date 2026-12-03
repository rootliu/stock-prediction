"""Shadow-only conditional return estimates using matured SHFE sessions."""
from __future__ import annotations

import os

import numpy as np
import pandas as pd


def history(daily, origin):
    origin = pd.Timestamp(origin).normalize()
    dates = pd.to_datetime(daily["date"]).dt.normalize()
    close = daily.loc[dates <= origin, "close"].set_axis(dates[dates <= origin]).sort_index().tail(535)
    if close.empty or close.index[-1] != origin or close.index.has_duplicates:
        raise ValueError("missing or duplicate SHFE origin/session")
    c = close.to_numpy(dtype=float)
    if not np.isfinite(c).all() or (c <= 0).any():
        raise ValueError("invalid SHFE close")
    ret = close.pct_change()
    vol = ret.shift().rolling(20).std()
    trend = close.pct_change(3)
    states = np.select(
        [vol.isna(), (trend < 0) & (ret < -1.5 * vol.clip(lower=0.001)), trend < 0, trend > 0],
        ["insufficient", "down_shock", "down_trend", "up_trend"], default="flat")
    return c, states


def estimate(hist, horizon):
    c, states = hist
    if not isinstance(horizon, (int, np.integer)) or horizon < 1:
        raise ValueError("expected positive trading-session horizon")
    last = len(c) - 1
    state = states[last]
    candidates = np.arange(max(0, last - 504), last - horizon + 1)
    eligible = candidates[states[candidates] == state] if state != "insufficient" else []
    chosen = []
    for idx in reversed(eligible):
        if not chosen or chosen[-1] - idx >= horizon:
            chosen.append(idx)
    idx = np.asarray(chosen, dtype=int)
    n = len(idx)
    delta = c[idx + horizon] - c[idx]
    prior = np.array([9.5, 1., 9.5])
    counts = np.array([(delta < -0.5).sum(), (np.abs(delta) <= 0.5).sum(), (delta > 0.5).sum()])
    down, flat, up = (prior + counts) / (20 + n)
    ret = float(np.median(delta / c[idx])) * n / (n + 20) if n else 0.
    point = round(float(c[last] * (1 + ret)), 2)
    signal = "watch"
    if n >= 20 and up >= 0.60 and point > c[last] + 0.5:
        signal = "up"
    elif n >= 20 and down >= 0.60 and point < c[last] - 0.5:
        signal = "down"
    return dict(challenger_state=str(state), challenger_n=n, challenger_close=point,
                challenger_up=float(up), challenger_down=float(down), challenger_flat=float(flat),
                challenger_signal=signal)


def annotate(daily, origin, rows):
    if not rows or os.environ.get("GOLD_SHADOW_REVERSAL", "1") == "0":
        return rows
    hist = history(daily, origin)
    return [dict(row, **estimate(hist, row["model_details"]["horizon_days"])) for row in rows]
