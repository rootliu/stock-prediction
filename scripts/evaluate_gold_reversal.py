"""Compare frozen direct forecasts with a causal conditional-return challenger."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ml-service"))
from models import gold_pool
from models.gold_reversal import estimate, history


def validate_pool_input(shfe, records):
    dates = pd.DatetimeIndex(shfe.date)
    if not dates.is_monotonic_increasing or dates.has_duplicates or dates.hasnans:
        raise ValueError("invalid SHFE sessions")
    start = dates.get_indexer(pd.to_datetime(records.origin_date))
    end = dates.get_indexer(pd.to_datetime(records.target_date))
    if (records.empty or not pd.api.types.is_integer_dtype(records.horizon) or records.horizon.isna().any()
            or records.duplicated(["target_date", "horizon"]).any()
            or (start < 0).any() or (end <= start).any() or (end - start != records.horizon).any()):
        raise ValueError("duplicate or misaligned forecast")
    actual = shfe.close.to_numpy()[end]
    if (not np.allclose(actual, records.actual_close, rtol=0, atol=.005)
            or not np.allclose(actual - records.origin_close, records.actual_delta, rtol=0, atol=.0001)
            or not np.isfinite(records.pred_close).all() or (records.pred_close <= 0).any()):
        raise ValueError("invalid price or outcome")


def evaluate(shfe, records, *, pool=False, prior=None):
    if pool:
        records = records.copy()
        records["scored"] = True
        if prior is not None:
            if pd.to_datetime(prior.target_date).max() >= pd.to_datetime(records.target_date).min():
                raise ValueError("history must precede the scoring window")
            records = pd.concat([prior.assign(scored=False), records], ignore_index=True)
        for col in ("origin_date", "target_date"):
            records[col] = pd.to_datetime(records[col]).dt.strftime("%Y-%m-%d")
        validate_pool_input(shfe, records)
    rows = []
    for origin, group in records.groupby("origin_date"):
        hist = history(shfe, origin)
        closes = hist[0]
        for row in group.to_dict("records"):
            if not np.isclose(closes[-1], row["origin_close"], atol=0.005, rtol=0):
                raise ValueError(f"origin close mismatch: {origin}")
            rows.append(dict(row, **estimate(hist, row["horizon"]),
                             momentum=np.sign(closes[-1] - closes[-4])))
    frame = pd.DataFrame(rows)
    if pool:
        frame = gold_pool.walk_forward(frame)
        frame = frame.loc[frame.scored].drop(columns="scored")
    out = []
    for label, g in [("1-3", frame[frame.horizon <= 3]), ("5-10", frame[frame.horizon >= 5]),
                     ("down_shock", frame[frame.challenger_state == "down_shock"])] + [
                         (str(h), g) for h, g in frame.groupby("horizon")]:
        if g.empty:
            continue
        d = g.actual_delta.to_numpy()
        truth = np.column_stack([d < -0.5, abs(d) <= 0.5, d > 0.5])
        models = [("direct", g.pred_close, gold_pool.DIRECT, g.direction_signal),
                  ("challenger", g.challenger_close, gold_pool.REVERSAL, g.challenger_signal),
                  ("unchanged", g.origin_close, None, None)]
        if pool:
            models.append(("pool", g.pool_close, ["pool_down", "pool_flat", "pool_up"], None))
        for name, point, cols, signals in models:
            rec = dict(group=label, model=name, n=len(g), targets=g.target_date.nunique(),
                       mae=(g.actual_close-point).abs().mean(),
                       mape=(100*(g.actual_close-point).abs()/g.actual_close).mean(),
                       sign_hits=(np.sign(point-g.origin_close) == np.sign(d)).sum(),
                       momentum_hits=(g.momentum == np.sign(d)).sum())
            if pool:
                rec["moves"] = (point != g.origin_close).sum()
                rec["point_down"] = (point < g.origin_close).sum()
                rec["actual_down"] = (d < 0).sum()
                rec["bias"] = (point - g.actual_close).mean()
            if cols:
                p = g[cols].to_numpy(float)
                valid = np.isfinite(p).all(axis=1)
                if (p[valid] < 0).any() or not np.allclose(p[valid].sum(axis=1), 1):
                    raise ValueError("invalid probability vector")
                rec.update(brier_n=valid.sum(), watch=(signals == "watch").sum() if signals is not None else None)
                if valid.any():
                    score = lambda q: np.square(q - truth[valid]).sum(axis=1).mean()
                    rec.update(brier=score(p[valid]), prior_brier=score(gold_pool.PRIOR),
                               half_shrink_brier=score(.5 * (p[valid] + gold_pool.PRIOR)))
            out.append(rec)
    return frame, pd.DataFrame(out)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("shfe", "records", "out"):
        parser.add_argument("--"+key, required=True, type=Path)
    parser.add_argument("--pool", action="store_true", help="score the experimental causal pool")
    parser.add_argument("--history", nargs="+", type=Path, help="earlier direct CSVs for pool warm-up only")
    args = parser.parse_args()
    if args.history and not args.pool:
        parser.error("--history requires --pool")
    prior = pd.concat([pd.read_csv(path) for path in args.history]) if args.history else None
    rows, metrics = evaluate(pd.read_csv(args.shfe), pd.read_csv(args.records), pool=args.pool, prior=prior)
    args.out.mkdir(exist_ok=True, parents=True)
    rows.to_csv(args.out / "paired.csv", index=False)
    metrics.to_csv(args.out / "metrics.csv", index=False, float_format="%.6f")
    print(metrics.head(9).to_string(index=False))
