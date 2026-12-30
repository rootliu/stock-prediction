"""Pair frozen direct forecasts against the live compass code, or replay SHFE alone."""
from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from evaluate_gold_reversal import validate_pool_input
from models import gold_compass, gold_pool
from models.direction_confidence import maturity_calibration_rows


COMPASS = ["compass_down", "compass_flat", "compass_up"]
GUARDS = ("compass_v2", "expiry")


def add_guards(shfe, rows):
    """Score the live guard, plus an offline test requiring shock coverage to maturity."""
    if not rows.horizon.between(1, 10).all():
        raise ValueError("expiry experiment requires horizons 1..10")
    histories = {h: gold_compass.prepare(shfe, shock_sessions=11 - int(h))
                 for h in rows.horizon.unique() if h >= 5}
    extra = []
    for row in rows.to_dict("records"):
        h = row["horizon"]
        guarded = gold_compass.guarded(row, row["origin_close"])
        alternative = guarded
        if h in histories:
            base = gold_compass.estimate(histories[h], row["origin_date"], h)
            alternative = gold_compass.guarded(base, row["origin_close"])
        extra.append({**guarded, **{"expiry_" + key: alternative["compass_v2_" + key]
                                     for key in ("close", "direction", "down", "flat", "up", "neutral")}})
    return pd.concat([rows, pd.DataFrame(extra, index=rows.index)], axis=1)


def models(rows):
    if "pred_close" in rows:
        yield "direct", "pred_close", gold_pool.DIRECT
    yield "compass", "compass_close", COMPASS
    for name in GUARDS:
        if name + "_direction" in rows:
            yield name, name + "_close", [name + "_" + key for key in ("down", "flat", "up")]


def direction(group, name, price):
    if name in GUARDS:
        return group[name + "_direction"].map({"down": -1, "undecided": 0, "up": 1}).to_numpy(int)
    return np.sign(group[price].to_numpy() - group.origin_close.to_numpy())


def reliability(rows):
    """Confidence in the stated side, not the probability of whichever class was largest."""
    out = []
    for band, subset in [("1-3", rows[rows.horizon <= 3]), ("5-10", rows[rows.horizon >= 5])]:
        for name, price, columns in models(subset):
            side = direction(subset, name, price)
            p = subset[columns].to_numpy()
            confidence = np.where(side > 0, p[:, 2], p[:, 0])
            correct = (side * subset.actual_delta.to_numpy()) > .5
            bins = np.searchsorted([.50, .55, .60, .70], confidence, side="right")
            for i, label in enumerate(("<50", "50-55", "55-60", "60-70", "70+")):
                mask = (side != 0) & (bins == i)
                out.append(dict(horizon=band, model=name, tier=label, n=mask.sum(),
                                targets=subset.target_date[mask].nunique(), hits=correct[mask].sum(),
                                confidence=confidence[mask].mean() if mask.any() else np.nan,
                                hit_rate=correct[mask].mean() if mask.any() else np.nan))
    return pd.DataFrame(out)


def pair(shfe, records):
    hist = gold_compass.prepare(shfe)
    rows = records.sort_values(["target_date", "horizon"]).reset_index(drop=True)
    validate_pool_input(shfe, rows)
    starts = hist.dates.get_indexer(pd.to_datetime(rows.origin_date))
    if not np.allclose(hist.close[starts], rows.origin_close, rtol=0, atol=.005):
        raise ValueError("wrong SHFE origin price")
    estimates = [gold_compass.estimate(hist, row.origin_date, row.horizon)
                 for row in rows.itertuples()]
    return pd.concat([rows, pd.DataFrame(estimates)], axis=1)


def stress(shfe, start, end):
    """Older regime check. No historical direct forecasts are implied here."""
    hist = gold_compass.prepare(shfe)
    rows = []
    for i in np.flatnonzero((hist.dates >= start) & (hist.dates <= end)):
        if i < gold_compass.TREND + gold_compass.WINDOW + 10:
            raise ValueError("not enough pre-window history")
        for h in range(1, 11):
            origin = hist.dates[i - h]
            rows.append(dict(origin_date=origin, target_date=hist.dates[i], horizon=h,
                             period=str(hist.dates[i].year), origin_close=hist.close[i - h],
                             actual_close=hist.close[i], actual_delta=round(hist.close[i] - hist.close[i - h], 6),
                             **gold_compass.estimate(hist, origin, h)))
    if not rows:
        raise ValueError("no stress test dates")
    return pd.DataFrame(rows)


def ece(prob, actual):
    # Ten fixed probability bins, including exact 1 in the last one.
    bins = np.minimum((prob * 10).astype(int), 9)
    return np.abs(np.bincount(bins, weights=prob - actual)).sum() / len(prob)


def score(group, name, price, columns):
    d = group.actual_delta.to_numpy()
    truth = np.column_stack([d < -.5, np.abs(d) <= .5, d > .5])
    p = group[columns].to_numpy(float)
    if (not np.isfinite(p).all() or (p < 0).any() or (p > 1).any()
            or not np.allclose(p.sum(axis=1), 1., rtol=0, atol=1e-6)):
        raise ValueError("invalid probability vector")
    point = group[price].to_numpy()
    side = np.sign(point - group.origin_close.to_numpy())
    hits = side == np.sign(d)
    up = hits[d > 0].mean() if (d > 0).any() else np.nan
    down = hits[d < 0].mean() if (d < 0).any() else np.nan
    err = np.abs(point - group.actual_close.to_numpy())
    best = p.max(axis=1)
    unique = (p == best[:, None]).sum(axis=1) == 1
    correct = (p.argmax(axis=1) == truth.argmax(axis=1)) & unique
    strong = (best >= .60) & unique
    diagnostics = {}
    if "compass_v2_direction" in group:
        call = direction(group, name, price)
        active = call != 0
        matches = active & (call == np.sign(d))
        recall = [matches[d * sign > 0].mean() if (d * sign > 0).any() else np.nan
                  for sign in (-1, 1)]
        support = np.where(call > 0, p[:, 2], p[:, 0])[active]
        diagnostics.update(direction_n=active.sum(), direction_hits=matches.sum(),
                           direction_accuracy=matches.mean(), direction_balanced=np.mean(recall),
                           direction_down_recall=recall[0], direction_up_recall=recall[1],
                           direction_ece=ece(support, (d * call)[active] > .5) if active.any() else np.nan)
    if name == "compass":
        rule = group.compass_rule.to_numpy()
        active = rule != 0
        flipped = group.compass_conflict.to_numpy(bool)
        support = group.compass_rule_probability.to_numpy(float)[active]
        diagnostics.update(
            rule_n=active.sum(), rule_hits=((rule == np.sign(d)) & active).sum(),
            rule_probability=support.mean() if active.any() else np.nan,
            rule_ece=ece(support, (rule[active] * d[active]) > .5) if active.any() else np.nan,
            flips=flipped.sum(), flip_hits=hits[flipped].sum())
    return dict(model=name, n=len(d), targets=group.target_date.nunique(),
                sign_hits=int(hits.sum()), accuracy=hits.mean(), up_recall=up, down_recall=down,
                balanced=(up + down) / 2, always_down=(d < 0).mean(), always_up=(d > 0).mean(),
                predicted_down=(side < 0).sum(), unchanged=(side == 0).sum(),
                brier=np.square(p - truth).sum(axis=1).mean(),
                prior_brier=np.square(gold_pool.PRIOR - truth).sum(axis=1).mean(),
                up_ece=ece(p[:, 2], truth[:, 2]), tied=(~unique).sum(),
                top_ece=ece(best[unique], correct[unique]) if unique.any() else np.nan,
                top3_accuracy=correct.mean(), mean_top=best.mean(),
                high_n=strong.sum(), high_hits=correct[strong].sum(),
                mae=err.mean(), p95=np.quantile(err, .95), no_change_mae=np.abs(d).mean(),
                **diagnostics)


def nonoverlapping(rows):
    """Greedy from the first target, separately for each trading-session horizon."""
    keep = []
    for _, group in rows.sort_values("target_date").groupby("horizon"):
        indices = maturity_calibration_rows(group.origin_date, group.target_date, 0)
        keep.extend(group.index[indices])
    return rows.loc[keep]


def summarize(rows, *, by_period=True):
    results = []
    periods = rows.groupby("period") if by_period else []
    for period, section in [("all", rows), *periods]:
        groups = [("1-3", section[section.horizon <= 3]), ("5-10", section[section.horizon >= 5]),
                  ("all", section)]
        if period == "all":
            groups.extend((str(h), g) for h, g in section.groupby("horizon"))
        for horizon, group in groups:
            if group.empty:
                continue
            for args in models(group):
                results.append(dict(period=period, horizon=horizon, **score(group, *args)))
    return pd.DataFrame(results)


def plot(metrics, path):
    from matplotlib.figure import Figure
    from matplotlib.ticker import PercentFormatter

    table = metrics.loc[(metrics.period == "all") & metrics.horizon.str.isnumeric()].copy()
    table["horizon"] = table.horizon.astype(int)
    direct = table[table.model == "direct"].sort_values("horizon")
    hit_rate = "direction_accuracy" if "direction_accuracy" in table else "accuracy"
    fig = Figure(figsize=(11, 4.1), layout="constrained")
    axes = fig.subplots(1, 2)
    for ax, col, title, ref, label in [
        (axes[0], hit_rate, "Direction hit rate   /   higher is better", "always_down", "Always down"),
        (axes[1], "brier", "Three-class Brier   /   lower is better", "prior_brier", "Neutral prior"),
    ]:
        ax.set_title(title, loc="left", fontsize=11, weight="bold", pad=10)
        ax.plot(direct.horizon, direct[ref], "--", color="#798799", lw=1.5, label=label)
        for key, name, color, marker in [("direct", "Direct", "#b44a16", "s"),
                                         ("compass", "Compass", "#00776d", "o"),
                                         ("compass_v2", "V2", "#234e9c", "D")]:
            data = table[table.model == key].sort_values("horizon")
            if not data.empty:
                ax.plot(data.horizon, data[col], marker=marker, lw=2, color=color, label=name)
        ax.grid(axis="y", alpha=.2)
        ax.spines[["top", "right"]].set_visible(False)
        ax.set_xticks(direct.horizon)
        ax.set_xlabel("Trading sessions ahead")
        ax.legend(loc="upper center", bbox_to_anchor=(.5, -.2), ncol=4, frameon=False, fontsize=9)
    axes[0].yaxis.set_major_formatter(PercentFormatter(1, decimals=0))
    fig.savefig(path, dpi=160)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shfe", type=Path, required=True)
    parser.add_argument("--records", type=Path, nargs="+", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--stress", nargs=2, metavar=("FIRST", "LAST"))
    parser.add_argument("--plot", action="store_true")
    parser.add_argument("--guard", action="store_true", help="compare V2 and offline shock expiry")
    args = parser.parse_args()
    shfe = pd.read_csv(args.shfe, parse_dates=["date"])
    inputs = []
    for path in args.records:
        frame = pd.read_csv(path, parse_dates=["origin_date", "target_date"])
        if not frame.confidence_method.eq("maturity_bin_dirichlet_v2").all():
            raise ValueError(f"unexpected direct calibration: {path}")
        first, last = frame.target_date.min(), frame.target_date.max()
        inputs.append(frame.assign(period=f"{first.date()}..{last.date()}"))
    records = pd.concat(inputs, ignore_index=True)
    cols = ["period", "origin_date", "target_date", "horizon", "origin_close", "actual_close",
            "actual_delta", "pred_close", "direction_signal", "confidence", *gold_pool.DIRECT]
    rows = pair(shfe, records[cols])
    if args.guard:
        rows = add_guards(shfe, rows)
    metrics = summarize(rows)
    args.out.mkdir(parents=True, exist_ok=True)
    if args.guard:
        reliability(rows).to_csv(args.out / "reliability.csv", index=False, float_format="%.6f")
    rows.to_csv(args.out / "paired.csv", index=False, float_format="%.10g")
    metrics.to_csv(args.out / "metrics.csv", index=False, float_format="%.6f")
    summarize(nonoverlapping(rows), by_period=False).to_csv(
        args.out / "nonoverlap.csv", index=False, float_format="%.6f")
    print(metrics.head(6).to_string(index=False))
    if args.plot:
        plot(metrics, args.out / "by_horizon.png")
    if args.stress:
        older = stress(shfe, *map(pd.Timestamp, args.stress))
        if args.guard:
            older = add_guards(shfe, older)
            reliability(older).to_csv(args.out / "stress_reliability.csv", index=False, float_format="%.6f")
        summarize(older).to_csv(args.out / "stress.csv", index=False, float_format="%.6f")


if __name__ == "__main__":
    main()
