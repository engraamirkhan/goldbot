"""Per (account, arm) net GBP and net R of closed demo trades, with a day-clustered percentile bootstrap CI.

Quant condition 1-C on the research-director's bleeding-arms ruling of 2026-12-08 (PERF-BLEEDING-ARMS): the CI script,
seed and cluster key behind its quoted CIs, attached and re-runnable anywhere. Report-only: no trial, K +0.

Input: a CSV or Parquet export of closed exploration trades, one row per fill, with the columns of
`goldbot.ops.learning_ledger.LearningClose` this needs: account, arm_id (family when empty), opened_utc, exit_utc,
pnl (GBP, net of every cost the broker reported), r (pnl over the loss at the stop), voided, censored (closed by
anything but the arm's own stop, target or hold) and net (commission and swap both recorded). No account login or
market data is read or written.

Window: fills opened in [start, end) and closed by `end` (what the ledger held at `end`). Net GBP sums every row,
voided rows included (they are still money). R rows are the non-voided, non-censored rows with an R
(`--keep-censored` keeps censored rows in, as the 12-08 read did). Mean R is the trade-weighted mean (sum R over n).
`n_net` counts the rows whose commission and swap are both recorded; `basis` reads "not all net" when n_net < n.

Bootstrap: the cluster is the day of `opened_utc` under `--cluster-key` (`utc_date`, the UTC calendar date, the
ruling's key; or `ny17_session_day`, the repo's session day rolling at 17:00 New York). Each of B draws resamples
whole days with replacement (the same number of days as observed); the statistic of a draw is sum R / n R over the
drawn days (mean R) and the sum of the drawn days' net GBP (net GBP). Percentile intervals at 90 % and 95 %. Every
(account, arm) group draws from its own `numpy.random.default_rng(seed)` stream (R first, then net), so a group's
interval does not depend on which other groups are in the file. Fewer than two days: no interval.

Beside the percentile intervals, a cluster-robust (CR1) t interval of mean R: the ratio estimator's day residuals
e_d = sum_d R - mean R * n_d, Var = k / (k - 1) * sum e_d^2 / (sum n)^2, Student t with k - 1 df (`r_t90_*`,
`r_t95_*`); `few_days` flags k < 10, where neither interval is reliable.

Which interval decides (addendum 2026-12-08): a stop or kill read uses the percentile day bootstrap CI90 of this
script (seed 20261209, B 10,000, utc_date); a re-enable or promotion read needs both the percentile and the CR1-t
interval to clear 0.

`--emulate-ruling-1208` reproduces the ruling's own R CI90s: ONE generator `default_rng(7)` shared across every
(account, arm) group of the window in sorted order (before any `--arms` filter), B 4,000, one `integers` call per
draw, censored rows kept. Only the R percentile columns change; the net GBP columns stay per group.

  .venv/bin/python scripts/research/arm_day_cluster_ci.py --input closes.csv --end 2026-12-08T13:31Z --days 14 \
      [--seed 20261209] [--draws 10000] [--cluster-key utc_date] [--arms S1A Z2P ...] [--json OUT]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Literal

import numpy as np
import pandas as pd
from scipy import stats as sps

from goldbot.data import holdout_guard

ClusterKey = Literal["utc_date", "ny17_session_day"]
SEED = 20261209
DRAWS = 10_000
LEVELS = (0.90, 0.95)
FEW_DAYS = 10
EMULATE_SEED, EMULATE_DRAWS = 7, 4000
COLUMNS = ("account", "arm_id", "family", "opened_utc", "exit_utc", "pnl", "r", "voided", "censored", "net")


def load(path: Path) -> pd.DataFrame:
    """The trade export; refused (HoldoutSealed) when any fill opened inside the sealed holdout."""
    frame = pd.read_parquet(path) if path.suffix == ".parquet" else pd.read_csv(path)
    if "opened_utc" in frame.columns:
        holdout_guard.refuse(frame, what=f"arm_day_cluster_ci {path.name}", col="opened_utc")
    return frame


def _bool(s: pd.Series) -> pd.Series:
    return s.astype(str).str.strip().str.lower().isin(("true", "1"))


def prepare(frame: pd.DataFrame, *, cluster_key: ClusterKey) -> pd.DataFrame:
    """Typed columns, the group's arm (family when arm_id is empty) and the cluster `day` of each row."""
    missing = [c for c in COLUMNS if c not in frame.columns]
    if missing:
        raise ValueError(f"export lacks columns {missing}")
    df = frame.loc[:, list(COLUMNS)].copy()
    df["opened_utc"] = pd.to_datetime(df["opened_utc"], utc=True, format="ISO8601")
    df["exit_utc"] = pd.to_datetime(df["exit_utc"], utc=True, format="ISO8601")
    df["pnl"] = pd.to_numeric(df["pnl"], errors="coerce").fillna(0.0)
    df["r"] = pd.to_numeric(df["r"], errors="coerce")
    df["voided"] = _bool(df["voided"])
    df["censored"] = _bool(df["censored"])
    df["net"] = _bool(df["net"])
    arm = df["arm_id"].astype("string")
    df["arm"] = arm.where(arm.notna() & (arm != ""), df["family"].astype("string")).astype(str)
    if cluster_key == "utc_date":
        df["day"] = df["opened_utc"].dt.strftime("%Y-%m-%d")
    elif cluster_key == "ny17_session_day":
        df["day"] = (df["opened_utc"].dt.tz_convert("America/New_York") + pd.Timedelta(hours=7)).dt.strftime("%Y-%m-%d")
    else:
        raise ValueError(f"unknown cluster key {cluster_key!r}")
    return df


def day_terms(rows: pd.DataFrame) -> pd.DataFrame:
    """Per cluster day of the R rows: sum of R and n."""
    ev = rows[rows["r"].notna()]
    return ev.groupby("day", sort=True)["r"].agg(sum_r="sum", n="count").reset_index()


def boot_mean_r(days: pd.DataFrame, *, rng: np.random.Generator, draws: int) -> np.ndarray:
    """Trade-weighted mean R of `draws` whole-day resamples (k days drawn with replacement from k)."""
    k = len(days)
    idx = rng.integers(0, k, size=(draws, k))
    s, n = days["sum_r"].to_numpy(dtype=float), days["n"].to_numpy(dtype=float)
    out: np.ndarray = s[idx].sum(axis=1) / n[idx].sum(axis=1)
    return out


def boot_net(day_net: np.ndarray, *, rng: np.random.Generator, draws: int) -> np.ndarray:
    k = len(day_net)
    out: np.ndarray = day_net[rng.integers(0, k, size=(draws, k))].sum(axis=1)
    return out


def cr1_t(days: pd.DataFrame, level: float) -> tuple[float | None, float | None]:
    """Cluster-robust (CR1) t interval of the trade-weighted mean R, days as clusters, k - 1 df."""
    k = len(days)
    if k < 2:
        return None, None
    s, n = days["sum_r"].to_numpy(dtype=float), days["n"].to_numpy(dtype=float)
    m = s.sum() / n.sum()
    se = float(np.sqrt(k / (k - 1) * ((s - m * n) ** 2).sum()) / n.sum())
    q = float(sps.t.ppf(1 - (1 - level) / 2, k - 1))
    return round(float(m - q * se), 4), round(float(m + q * se), 4)


def emulate_ruling_1208(df: pd.DataFrame) -> dict[tuple[str, str], np.ndarray]:
    """The 12-08 ad-hoc read's draws: one shared generator over every group in sorted order, a call per draw."""
    rng = np.random.default_rng(EMULATE_SEED)
    out: dict[tuple[str, str], np.ndarray] = {}
    ev = df[~df["voided"] & df["r"].notna()]
    for key, g in sorted(ev.groupby(["account", "arm"]), key=lambda kv: (str(kv[0][0]), str(kv[0][1]))):
        days = day_terms(g)
        s, n, k = days["sum_r"].to_numpy(dtype=float), days["n"].to_numpy(dtype=float), len(days)
        draws = []
        for _ in range(EMULATE_DRAWS):
            i = rng.integers(0, k, k)
            draws.append(s[i].sum() / n[i].sum())
        out[(str(key[0]), str(key[1]))] = np.asarray(draws)
    return out


def _ci(stats: np.ndarray, level: float) -> tuple[float, float]:
    tail = (1 - level) / 2 * 100
    lo, hi = np.percentile(stats, [tail, 100 - tail])
    return round(float(lo), 4), round(float(hi), 4)


def table(frame: pd.DataFrame, *, start: pd.Timestamp, end: pd.Timestamp, seed: int = SEED, draws: int = DRAWS,
          cluster_key: ClusterKey = "utc_date", arms: set[str] | None = None, keep_censored: bool = False,
          emulate_1208: bool = False) -> pd.DataFrame:
    df = prepare(frame, cluster_key=cluster_key)
    df = df[(df["opened_utc"] >= start) & (df["opened_utc"] < end) & (df["exit_utc"] <= end)]
    emulated = emulate_ruling_1208(df) if emulate_1208 else {}
    if emulate_1208:
        keep_censored = True
    if arms:
        df = df[df["arm"].isin(arms)]
    out: list[dict[str, Any]] = []
    for (account, arm), g in df.groupby(["account", "arm"], sort=True):
        ev = g[~g["voided"]] if keep_censored else g[~g["voided"] & ~g["censored"]]
        days = day_terms(ev)
        n_r = int(days["n"].sum())
        n_net = int(g["net"].sum())
        row: dict[str, Any] = {"account": account, "arm": arm, "n_trades": len(g), "n_r": n_r, "n_days": len(days),
                               "few_days": len(days) < FEW_DAYS, "n_net": n_net,
                               "basis": "net" if n_net == len(g) else "not all net",
                               "net_gbp": round(float(g["pnl"].sum()), 2),
                               "mean_r": round(float(days["sum_r"].sum() / n_r), 4) if n_r else None}
        rng = np.random.default_rng(seed)
        r_stats = boot_mean_r(days, rng=rng, draws=draws) if len(days) >= 2 else None
        if emulate_1208:
            r_stats = emulated.get((str(account), str(arm))) if len(days) >= 2 else None
        day_net = g.groupby("day")["pnl"].sum().to_numpy(dtype=float)
        row["n_days_net"] = len(day_net)
        net_stats = boot_net(day_net, rng=rng, draws=draws) if len(day_net) >= 2 else None
        for level in LEVELS:
            tag = f"{round(level * 100)}"
            row[f"r_ci{tag}_lo"], row[f"r_ci{tag}_hi"] = _ci(r_stats, level) if r_stats is not None else (None, None)
            row[f"net_ci{tag}_lo"], row[f"net_ci{tag}_hi"] = (_ci(net_stats, level) if net_stats is not None
                                                              else (None, None))
            row[f"r_t{tag}_lo"], row[f"r_t{tag}_hi"] = cr1_t(days, level)
        out.append(row)
    return pd.DataFrame(out)


def provenance(script: Path) -> dict[str, str]:
    sha = hashlib.sha256(script.read_bytes()).hexdigest()
    try:
        head = subprocess.run(["git", "-C", str(script.parent), "rev-parse", "HEAD"], capture_output=True, text=True,
                              check=True).stdout.strip()
        dirty = subprocess.run(["git", "-C", str(script.parent), "status", "--porcelain", "--", str(script)],
                               capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        head, dirty = "unknown", ""
    return {"script": "scripts/research/arm_day_cluster_ci.py", "script_sha256": sha, "git_head": head,
            "script_dirty": "yes" if dirty else "no"}


def _fmt(v: Any, spec: str) -> str:
    return "n/a" if v is None or (isinstance(v, float) and np.isnan(v)) else format(v, spec)


def markdown(t: pd.DataFrame) -> str:
    lines = ["| account | arm | n trades | n R | n days | net GBP | net GBP CI95 | mean R | R CI90 | R CI95 | R t90 | "
             "R t95 | basis |", "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in t.to_dict("records"):
        lines.append(f"| {r['account']} | {r['arm']} | {r['n_trades']} | {r['n_r']} | {r['n_days']} | "
                     f"{r['net_gbp']:+.2f} | {_fmt(r['net_ci95_lo'], '+.2f')}..{_fmt(r['net_ci95_hi'], '+.2f')} | "
                     f"{_fmt(r['mean_r'], '+.3f')} | {_fmt(r['r_ci90_lo'], '+.3f')}..{_fmt(r['r_ci90_hi'], '+.3f')} | "
                     f"{_fmt(r['r_ci95_lo'], '+.3f')}..{_fmt(r['r_ci95_hi'], '+.3f')} | "
                     f"{_fmt(r['r_t90_lo'], '+.3f')}..{_fmt(r['r_t90_hi'], '+.3f')} | "
                     f"{_fmt(r['r_t95_lo'], '+.3f')}..{_fmt(r['r_t95_hi'], '+.3f')} | "
                     f"{r['basis']}{' (few days)' if r['few_days'] else ''} |")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    ap.add_argument("--input", type=Path, required=True)
    ap.add_argument("--end", required=True, help="window end, UTC (exclusive for opens, inclusive for closes)")
    ap.add_argument("--days", type=float, default=14.0)
    ap.add_argument("--seed", type=int, default=SEED)
    ap.add_argument("--draws", type=int, default=DRAWS)
    ap.add_argument("--cluster-key", choices=("utc_date", "ny17_session_day"), default="utc_date")
    ap.add_argument("--arms", nargs="*")
    ap.add_argument("--keep-censored", action="store_true", help="keep censored rows in R (the 12-08 read)")
    ap.add_argument("--emulate-ruling-1208", action="store_true",
                    help="the 12-08 read's R CI90 draws: shared default_rng(7), B 4000, sorted groups, censored kept")
    ap.add_argument("--json", type=Path)
    a = ap.parse_args(argv)
    end = pd.Timestamp(a.end)
    end = end.tz_localize("UTC") if end.tzinfo is None else end.tz_convert("UTC")
    start = end - pd.Timedelta(days=a.days)
    t = table(load(a.input), start=start, end=end, seed=a.seed, draws=a.draws, cluster_key=a.cluster_key,
              arms=set(a.arms) if a.arms else None, keep_censored=a.keep_censored,
              emulate_1208=a.emulate_ruling_1208)
    meta = {**provenance(Path(__file__).resolve()), "input_sha256": hashlib.sha256(a.input.read_bytes()).hexdigest(),
            "window_start_utc": start.isoformat(), "window_end_utc": end.isoformat(), "seed": a.seed,
            "draws": a.draws, "cluster_key": a.cluster_key, "levels": list(LEVELS),
            "censored_in_r": bool(a.keep_censored or a.emulate_ruling_1208),
            "r_percentile_draws": (f"emulate-ruling-1208: shared default_rng({EMULATE_SEED}), B {EMULATE_DRAWS}"
                                   if a.emulate_ruling_1208 else f"per group default_rng({a.seed}), B {a.draws}"),
            "statistic": "mean R = sum R / n over resampled whole days; net GBP = sum of resampled days' net"}
    print(json.dumps(meta, indent=1))
    print(markdown(t))
    if a.json:
        a.json.write_text(json.dumps({"meta": meta, "rows": t.to_dict("records")}, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
