"""dp-v1's shared encoder `seq1-emb-v2` (card docs/research/prereg-2026-11-29-deep-policy.md rev 2, §2.1, §4, §5,
§11; ADR 0113 C1, C2, C5). Outcome-free: no label, outcome or P&L is read anywhere in this module (tested by AST).

The card's five rules, as coded:
1. **Pretext: the next bar only**, at the window's own tf: at every position t the TCN predicts bar t + 1's close move
   and range inside the window (`seq1_embed.pretext_targets`), never a multi-bar forward quantity.
2. **Timeframe channels 1m-1d** (`ENC_TFS`; 1w pooled into the 1d channel, `enc_tf`). **2h is refused** (CTO C5).
   `seq1.judged_tf` keeps refusing sub-hour for the label head (R11); this module never calls it.
3. **Multi-instrument corpus, cut lazily** from the raw 1m parquet through `resample_bars` (`segment_bars`,
   `build_corpus`): no design `.npz` is written. Members (`CORPUS_MEMBERS`): XAUUSD (Dukascopy) and the FX10 pairs
   (HistData) at every encoder tf on A / A-consistent months; XAUEUR, XAGUSD, indices and energy at 1d / 1w on B months
   (`tier_ok`, the r11-v2.1 served tiers file, sha256 `TIERS_SHA256`, which `load_tiers` checks).
4. **No instrument id and no tick volume**: the inputs are the `seq1.bar_windows` channels (ATR-scaled OHLC moves +
   valid) and the tf one-hot only.
5. **Three views per decision** (`view_inputs`: native, 1h, 1d; 64 closed bars each, as of the decision), 8 dims each
   -> z in R^24 (`embed_views`), then a label-free PCA fit on the training span's corpus windows (`fit_pca`,
   `PcaArtifact`, sha pinned to the encoder).

Windows (raising checks, never `assert`): `check_span` refuses any minute or bar outside learn_old 2003-01..2005-12 and
learn 2010-01..2017-12 - test_old, the 2006-01 embargo and **every month 2018-01..2026-09** (confirm, 2025, the
holdout) raise `CorpusWindowBreach`. `load_minutes` refuses a sealed year before reading a byte; `segment_bars` cuts
each learn segment on its own (no window spans the 2006-2009 gap) and drops a bar completed after its segment's end.

Per-fold encoders (card §2.1, Q1): each OOF fold y in 2014..2017 fits its own encoder and PCA on corpus windows whose
decision is at or before `fold_cutoff(y)` = y-01-01 - `fold_embargo()`; `fold_embargo` = max(the 1d view's 64-bar
span in calendar time + the sr-v4 arms' longest hold (RBR15, 5 d), xl-v1's longest action horizon 2 x H (10 d)), so no
bar of a test decision's 1d view and no in-trade bar of xl-v1 was a pretext target. `check_fresh` raises on a corpus
window inside the embargo. The served v0 is fit on the whole corpus (cutoff 2018-01-01).
Per fold the in-sample against out-of-fold pretext loss is reported (`pretext_loss`; descriptive only, Q1 condition 6).

Sampling (`quotas`): about `CORPUS_N` (2.0M) windows per fit, equal per (instrument, tf) cell; a cell with fewer
eligible windows gives all of them and the rest is shared equally among the others (water-filling); within a cell a
fixed-seed draw (`CORPUS_SEED`, the cell's name).

Fit (ADR 0113 C1): CPU only (never MPS: `fit` refuses a non-CPU parameter), `use_deterministic_algorithms`, at most
`MAX_THREADS` (8) threads, a checkpoint after every epoch that resumes to the same bytes (`ckpt`; tested), and a
free-disk pause below `MIN_FREE_GIB` (15 GiB, `DiskGuard`, the statvfs figure `df` prints). The trunk, loss,
regularisation, validation stop and seeds are seq1-emb-v1's (`seq1_embed`); the served embedding is the first seed.
"""
from __future__ import annotations

import hashlib
import json
import logging
import shutil
import time
import zlib
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from goldbot.config import tf_seconds
from goldbot.data import holdout_guard
from goldbot.data.daily import session_date
from goldbot.data.resample import BAR_COLUMNS, resample_bars
from goldbot.research import seq1 as S
from goldbot.research import seq1_embed as E
from goldbot.research.seq1_np import PcaArtifact, load_pca, pca_transform

log = logging.getLogger(__name__)

SPEC_ID = "seq1-emb-v2"
ENC_TFS: tuple[str, ...] = ("1m", "5m", "15m", "30m", "1h", "4h", "1d")
DAILY_TFS: tuple[str, ...] = ("1d", "1w")
VIEWS: tuple[str, ...] = ("native", "1h", "1d")
NATIVE_TFS: tuple[str, ...] = ENC_TFS     # a decision's native tf; 1w is corpus-only (its 64-week view would outrun
                                          # the fold embargo, which is sized on the longest view: `fold_embargo`)
PARITY_ATOL = 2e-6                        # numpy against torch (ADR 0113 C2)
DIM = 8
N_Z = DIM * len(VIEWS)
GOLD = "XAUUSD"
FX10: tuple[str, ...] = ("AUDJPY", "AUDUSD", "EURJPY", "EURUSD", "GBPJPY", "GBPUSD", "NZDUSD", "USDCAD", "USDCHF",
                         "USDJPY")
B_MEMBERS: tuple[str, ...] = ("XAUEUR", "XAGUSD", "DE40", "UK100", "US30", "US500", "USTEC", "XTIUSD")
CORPUS_MEMBERS: tuple[str, ...] = (GOLD, *FX10, *B_MEMBERS)
TIERS_SHA256 = "ff653ea7729606613824f25b7a122d69b807c1c57e76a5242b5c16af7466503b"   # tiers_served_r11-v2.1.csv
INTRADAY_TIERS = frozenset({"A", "A-consistent"})
DAILY_TIERS = frozenset({"A", "A-consistent", "B"})
HISTDATA_DIR = "histdata_m1"

SEGMENTS: tuple[tuple[pd.Timestamp, pd.Timestamp], ...] = (
    (pd.Timestamp("2003-01-01", tz="UTC"), pd.Timestamp("2006-01-01", tz="UTC")),     # learn_old
    (pd.Timestamp("2010-01-01", tz="UTC"), pd.Timestamp("2018-01-01", tz="UTC")),     # learn
)
CORPUS_N = 2_000_000
CORPUS_SEED = 20261129
OOF_YEARS: tuple[int, ...] = (2014, 2015, 2016, 2017)
LONGEST_HOLD = pd.Timedelta(days=5)       # sr-v4 §4: the arms' longest learn horizon (RBR15, 5 d)
XL_2H = pd.Timedelta(days=10)             # xl-v1 EMBARGO_DAYS: RBR15 2 x H = 10 d, the longest
MIN_FREE_GIB = 15
MAX_THREADS = 8

BASE = S.SPEC.model_copy(update={"judged_tfs": ENC_TFS, "threads": MAX_THREADS})
SPEC = E.EmbedSpec(spec_id=SPEC_ID, base=BASE, dim=DIM,
                   pretext="next bar only, at the window's own tf: its close move and range (ATR units)")


class CorpusWindowBreach(PermissionError):
    """A corpus minute or bar outside learn_old / learn, or a fold corpus window inside the fold embargo."""


def enc_tf(tf: str) -> str:
    """The tf channel a window carries: itself for 1m..1d, 1d for 1w; 2h and unknown tfs raise (CTO C5)."""
    if tf == "2h":
        raise ValueError("2h stays out of seq1-emb-v2 until TF-2h has a bar rule of record (CTO C5); a new spec")
    j = S.POOLED_INTO.get(tf, tf)
    if j not in ENC_TFS:
        raise ValueError(f"seq1-emb-v2 encodes {', '.join(ENC_TFS)} (1w pooled into 1d), not {tf}")
    return j


def member_tfs(instrument: str) -> tuple[str, ...]:
    """Corpus tfs of a member: gold and FX10 at every encoder tf and 1w; the B members at 1d and 1w only."""
    if instrument == GOLD or instrument in FX10:
        return (*ENC_TFS, "1w")
    if instrument in B_MEMBERS:
        return DAILY_TFS
    raise ValueError(f"{instrument} is not a seq1-emb-v2 corpus member")


# ---------------------------------------------------------------------------------------------- windows that raise
def _window_name(t: pd.Timestamp) -> str:
    if t < SEGMENTS[0][0]:
        return "before learn_old"
    if t < pd.Timestamp("2006-02-01", tz="UTC"):
        return "the 2006-01 embargo"
    if t < SEGMENTS[1][0]:
        return "test_old"
    if t < pd.Timestamp("2025-10-01", tz="UTC"):
        return "confirm"
    if t < pd.Timestamp("2026-10-01", tz="UTC"):
        return "the holdout"
    return "after the holdout (not admitted to this corpus)"


def in_span(ts: Iterable[Any]) -> np.ndarray:
    t = pd.DatetimeIndex(pd.to_datetime(pd.Series(list(ts) if not isinstance(ts, (pd.Series, pd.Index)) else ts),
                                        utc=True))
    ok = np.zeros(len(t), dtype=bool)
    for lo, hi in SEGMENTS:
        ok |= np.asarray((t >= lo) & (t < hi))
    return ok


def check_span(ts: pd.Series | pd.DatetimeIndex, *, what: str) -> None:
    """Raise `CorpusWindowBreach` if any timestamp lies outside learn_old 2003-01..2005-12 and learn 2010-01..2017-12."""
    t = pd.DatetimeIndex(pd.to_datetime(ts, utc=True))
    bad = ~in_span(t)
    if bad.any():
        first = t[bad][0]
        raise CorpusWindowBreach(f"seq1-emb-v2 corpus ({what}): {int(bad.sum())} timestamps outside learn_old / "
                                 f"learn, first {first} in {_window_name(first)}; refused")


def _segment_of_year(y: int) -> tuple[pd.Timestamp, pd.Timestamp]:
    for lo, hi in SEGMENTS:
        if lo.year <= y < hi.year:
            return lo, hi
    raise CorpusWindowBreach(f"seq1-emb-v2 corpus: year {y} is in {_window_name(pd.Timestamp(f'{y}-06-01', tz='UTC'))}"
                             "; only 2003-2005 and 2010-2017 are read")


def minute_files(instrument: str, raw: Path, year: int) -> Path:
    if instrument == GOLD:
        return Path(raw) / f"xauusd_1m_dukascopy_{year}.parquet"
    return Path(raw) / HISTDATA_DIR / instrument / f"{instrument.lower()}_1m_bid_{year}.parquet"


def load_minutes(instrument: str, raw: Path | str, years: Sequence[int]) -> pd.DataFrame:
    """An instrument's 1m minutes for `years` (one segment), BAR_COLUMNS: XAUUSD from the Dukascopy yearly files
    (bid + ask), the others from HistData (bid only: ask = bid). Error-flagged minutes are dropped. A sealed year
    raises before any file is read; any minute outside the learn segments raises (`check_span`), never trimmed."""
    segs = {_segment_of_year(int(y)) for y in years}
    if len(segs) != 1:
        raise ValueError(f"load_minutes reads one learn segment at a time, got years {list(years)}")
    frames = []
    for y in sorted(years):
        f = minute_files(instrument, Path(raw), int(y))
        if f.exists():
            frames.append(pd.read_parquet(f))
    if not frames:
        raise FileNotFoundError(f"no 1m files for {instrument} {list(years)} under {raw}")
    b = pd.concat(frames, ignore_index=True)
    b["ts_utc"] = pd.to_datetime(b["ts_utc"], utc=True).dt.as_unit("ns")
    b["visible_at"] = pd.to_datetime(b["visible_at"], utc=True).dt.as_unit("ns")
    check_span(b["ts_utc"], what=f"{instrument} minutes")
    holdout_guard.refuse(b["ts_utc"], what=f"seq1-emb-v2 {instrument} minutes")      # also raised by check_span
    flags = b["dq_flag"].fillna("").astype(str) if "dq_flag" in b else pd.Series("", index=b.index)
    b = b[~flags.str.startswith("error").to_numpy()]
    b = b.drop_duplicates("ts_utc").sort_values("ts_utc").reset_index(drop=True)
    if instrument != GOLD:
        for k in ("open", "high", "low", "close"):
            b[f"ask_{k}"] = b[f"bid_{k}"]
        for k in ("tick_count", "spread_mean", "spread_max"):
            b[k] = np.nan                                  # no tick volume enters the encoder in any case (rule 4)
    return b[BAR_COLUMNS]


def segment_bars(minutes: pd.DataFrame, tf: str) -> pd.DataFrame:
    """`tf` bars of one learn segment's minutes (`resample_bars`, late-revised bars dropped). A bar that opens before
    the segment or completes after its end is dropped (it would be partial); every kept bar lies inside the segment."""
    t = pd.DatetimeIndex(pd.to_datetime(minutes["ts_utc"], utc=True))
    check_span(t, what=f"{tf} bar minutes")
    if len(t) == 0:
        return pd.DataFrame(columns=BAR_COLUMNS)
    lo, hi = _segment_of_year(int(t[0].year))
    if t[-1] >= hi:
        raise ValueError("segment_bars takes one learn segment's minutes")
    b = resample_bars(minutes[BAR_COLUMNS], tf, drop_late=True)
    ts = pd.DatetimeIndex(pd.to_datetime(b["ts_utc"], utc=True))
    vis = pd.DatetimeIndex(pd.to_datetime(b["visible_at"], utc=True))
    b = b[np.asarray((ts >= lo) & (vis <= hi))].reset_index(drop=True)
    check_span(b["ts_utc"], what=f"{tf} bars")
    check_span(pd.DatetimeIndex(pd.to_datetime(b["visible_at"], utc=True)) - pd.Timedelta(1, "ns"), what=f"{tf} bars")
    return b


# ---------------------------------------------------------------------------------------------- windows (numpy)
@dataclass(frozen=True)
class Prepared:
    """One (instrument, tf, segment) bar series ready to cut windows: `seq1.bar_windows`' arithmetic, vectorised."""
    ts: np.ndarray            # bar open, int64 ns
    vis: np.ndarray           # visible_at, int64 ns (sorted)
    moves: np.ndarray         # (n, 4) float64: log open/high/low/close over the previous close
    scale: np.ndarray         # (n,) float64: ATR14 / close at the bar (NaN before the warm-up)
    ok: np.ndarray            # (n,) a window ending at this bar is valid

    def __len__(self) -> int:
        return len(self.vis)


def prepare(bars: pd.DataFrame, spec: E.EmbedSpec = SPEC) -> Prepared:
    b = bars.sort_values("visible_at", kind="stable").reset_index(drop=True)
    vis = S._ns(b["visible_at"])
    ts = S._ns(b["ts_utc"])
    o, h, lo, c = (S._mid(b, k) for k in ("open", "high", "low", "close"))
    prev = np.concatenate(([np.nan], c[:-1]))
    tr = np.fmax(np.fmax(h - lo, np.abs(h - prev)), np.abs(lo - prev))
    atr = pd.Series(tr).ewm(alpha=1 / spec.base.atr_n, adjust=False, min_periods=spec.base.atr_n).mean().to_numpy()
    with np.errstate(divide="ignore", invalid="ignore"):
        moves = np.stack([np.log(o / prev), np.log(h / prev), np.log(lo / prev), np.log(c / prev)], axis=1)
        ok = np.isfinite(atr) & (atr > 0) & (c > 0)
        scale = np.where(ok, atr / c, np.nan)
    return Prepared(ts=ts, vis=vis, moves=moves, scale=scale, ok=ok)


def cut(p: Prepared, last: np.ndarray, spec: E.EmbedSpec = SPEC, *, chunk: int = 32_768
        ) -> tuple[np.ndarray, np.ndarray]:
    """(windows (m, 5, window) float32, ok (m,)) ending at bar indices `last` (-1 = no bar yet): bit for bit
    `seq1.bar_windows` (tested)."""
    L = spec.base.window
    last = np.asarray(last, dtype=np.int64)
    out = np.zeros((len(last), len(S.CHANNELS), L), dtype=np.float32)
    okr = np.zeros(len(last), dtype=bool)
    valid = last >= 0
    okr[valid] = p.ok[last[valid]]
    rel = np.arange(-L + 1, 1)
    for a in range(0, len(last), chunk):
        sl = slice(a, a + chunk)
        rows = np.flatnonzero(okr[sl]) + a
        if not len(rows):
            continue
        j = last[rows]
        idx = j[:, None] + rel
        pos = idx >= 0
        m = p.moves[np.clip(idx, 0, None)] / p.scale[j][:, None, None]
        with np.errstate(invalid="ignore"):
            good = np.isfinite(m).all(axis=2) & pos
        seg = np.where(good[:, :, None], np.clip(m, -S.INPUT_CLIP, S.INPUT_CLIP), 0.0)
        out[rows, :4, :] = seg.transpose(0, 2, 1)
        out[rows, 4, :] = good
    return out, okr


def window_from(p: Prepared, last: np.ndarray, spec: E.EmbedSpec = SPEC) -> np.ndarray:
    """The open (int64 ns) of the first bar a window reads (its previous close too: `seq1.window_start`)."""
    return p.ts[np.clip(np.asarray(last) - spec.base.window, 0, None)]


def one_hot(tf_code: np.ndarray, spec: E.EmbedSpec = SPEC) -> np.ndarray:
    k = len(spec.base.judged_tfs)
    out = np.zeros((len(tf_code), k, spec.base.window), dtype=np.float32)
    out[np.arange(len(tf_code)), np.asarray(tf_code, dtype=np.int64), :] = 1.0
    return out


def view_inputs(prep: Mapping[str, Prepared], native: str, decision_utc: pd.Series | Sequence[Any],
                spec: E.EmbedSpec = SPEC) -> tuple[np.ndarray, np.ndarray]:
    """The three views of each decision: (X (n, 3, 5 + 7, window) float32, ok (n,)). Each view is the last `window`
    bars of its tf whose `visible_at` is at or before the decision (a 1h or 1d bar enters only at its close), with
    its tf channel (1w -> 1d). ok is False when a view has no valid window yet."""
    if native not in NATIVE_TFS:
        raise ValueError(f"a decision's native tf is one of {', '.join(NATIVE_TFS)}, not {native}: 1w windows are "
                         "corpus-only (the fold embargo is sized on the 1d view)")
    dec = S._ns(pd.Series(decision_utc) if not isinstance(decision_utc, pd.Series) else decision_utc)
    n = len(dec)
    X = np.zeros((n, len(VIEWS), S.n_inputs(spec.base), spec.base.window), dtype=np.float32)
    ok = np.ones(n, dtype=bool)
    for k, tf in enumerate((native, "1h", "1d")):
        p = prep[tf]
        last = np.searchsorted(p.vis, dec, side="right") - 1
        w, okv = cut(p, last, spec)
        X[:, k, :len(S.CHANNELS)] = w
        X[:, k, len(S.CHANNELS):] = one_hot(np.full(n, ENC_TFS.index(enc_tf(tf))), spec)
        ok &= okv
    return X, ok


# ---------------------------------------------------------------------------------------------- tiers
def load_tiers(path: Path | str) -> dict[str, dict[str, str]]:
    """{instrument: {YYYY-MM: tier}} of the served r11-v2.1 tiers file; any other file (sha256) raises."""
    raw = Path(path).read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    if sha != TIERS_SHA256:
        raise ValueError(f"tiers file {path} sha256 {sha[:12]} is not the served r11-v2.1 file {TIERS_SHA256[:12]}")
    t = pd.read_csv(path, dtype=str)
    want = {i: ("dukascopy" if i == GOLD else "histdata") for i in CORPUS_MEMBERS}
    out: dict[str, dict[str, str]] = {}
    for k, mo, tier, src in zip(t["key"], t["month"], t["tier"], t["source"], strict=True):
        if k in want and src == want[k]:
            out.setdefault(str(k), {})[str(mo)] = str(tier)
    return out


def tier_ok(bars: pd.DataFrame, months: Mapping[str, str], tf: str, spec: E.EmbedSpec = SPEC) -> np.ndarray:
    """Per bar (in `prepare` order): True when every month a window ending at that bar reads (each bar's session
    month at its open and at its last instant, from the window's previous-close bar to the decision bar) has a tier
    the tf may use: A / A-consistent intraday; also B at 1d / 1w. Ungraded months fail."""
    b = bars.sort_values("visible_at", kind="stable").reset_index(drop=True)
    allowed = DAILY_TIERS if tf_seconds(tf) >= tf_seconds("1d") else INTRADAY_TIERS
    good = {m for m, t in months.items() if t in allowed}

    def _bad(ts: pd.DatetimeIndex) -> np.ndarray:
        mo = np.asarray(session_date(ts).to_period("M").astype(str))
        return ~np.isin(mo, list(good))

    ts = pd.DatetimeIndex(pd.to_datetime(b["ts_utc"], utc=True))
    vis = pd.DatetimeIndex(pd.to_datetime(b["visible_at"], utc=True)) - pd.Timedelta(1, "ns")
    bad = (_bad(ts) | _bad(vis)).astype(np.int64)
    cs = np.concatenate(([0], np.cumsum(bad)))
    j = np.arange(len(b))
    first = np.clip(j - spec.base.window, 0, None)
    return (cs[j + 1] - cs[first]) == 0


# ---------------------------------------------------------------------------------------------- folds
def view_span(tf: str, spec: E.EmbedSpec = SPEC) -> pd.Timedelta:
    """The calendar time a `window`-bar view of `tf` can span: window x tf x 7/5 (weekends) + 3 days (holidays)."""
    return pd.Timedelta(seconds=spec.base.window * tf_seconds(tf) * 7 / 5) + pd.Timedelta(days=3)


def fold_embargo(spec: E.EmbedSpec = SPEC) -> pd.Timedelta:
    """max(window x tf + the arms' longest hold, xl-v1's 2 x H) on the longest view any decision can have: the
    longest of the native tfs and the 1h / 1d views (1d; card §2.1, §5). `view_inputs` refuses any other native tf."""
    longest = max((*NATIVE_TFS, "1h", "1d"), key=tf_seconds)
    return max(view_span(longest, spec) + LONGEST_HOLD, XL_2H)


def fold_cutoff(oof_year: int | None, spec: E.EmbedSpec = SPEC) -> pd.Timestamp:
    """The last corpus decision a fold's encoder may see: y-01-01 - fold_embargo; None = the served v0 (learn end)."""
    if oof_year is None:
        return SEGMENTS[-1][1]
    if oof_year not in OOF_YEARS and not 2011 <= oof_year <= 2017:
        raise ValueError(f"an OOF fold year is inside learn 2011..2017, not {oof_year}")
    return pd.Timestamp(f"{oof_year}-01-01", tz="UTC") - fold_embargo(spec)


def fold_seeds(fold: str, spec: E.EmbedSpec = SPEC) -> list[int]:
    """The card's seeds (§11 ENC_SEEDS = seq1-v1's five; quant ruling 1 on #556): v0 fits all five and serves the
    first; an OOF fold fits the first only. `spec` must carry the card's seeds."""
    check_manifest_seeds(list(spec.base.seeds), "v0")
    return list(spec.base.seeds) if fold == "v0" else [spec.base.seeds[0]]


def check_manifest_seeds(seeds: Sequence[int], fold: str) -> None:
    """Raise `run_manifest.ManifestError` unless `seeds` are the card's: all of SPEC.base.seeds for v0, [the first]
    for an OOF fold. The manifest records the seeds; it never chooses them."""
    from goldbot.research import run_manifest as RM
    if tuple(SPEC.base.seeds) != RM.CARD_SEEDS[SPEC_ID]:
        raise RM.ManifestError("run_manifest.CARD_SEEDS and seq1_emb_v2.SPEC disagree on the card's seeds")
    RM.check_seeds(SPEC_ID, f"seq1-emb-v2:{fold}", seeds, fold=fold != "v0")


def counts_key(cutoff: pd.Timestamp, members: Sequence[str], years: Sequence[int], tfs: Sequence[str] | None,
               lo: pd.Timestamp | None = None, spec: E.EmbedSpec = SPEC) -> str:
    """The pass-1 counts cache key: cutoff, lower bound, the sorted member set, years, tfs, the tiers sha and the
    window (code review LOW 3 on #556: a member count alone let another set's counts be reused)."""
    body = {"cutoff": str(pd.Timestamp(cutoff)), "lo": str(lo), "members": sorted(members), "years": sorted(years),
            "tfs": sorted(tfs) if tfs is not None else None, "tiers": TIERS_SHA256, "window": spec.base.window}
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:16]


def split_report(c: Corpus, idx: np.ndarray) -> dict[str, Any]:
    """Decision and window-start range and the window count per tf (and per cell) of corpus rows `idx`."""
    i = np.asarray(idx)
    if not len(i):
        return {"n": 0}
    tf = np.array([str(x).split(":")[1] for x in c.cell[i]])
    ts = lambda a: str(pd.Timestamp(int(a), tz="UTC"))     # noqa: E731
    return {"n": len(i), "decision_from": ts(c.decision_ns[i].min()), "decision_to": ts(c.decision_ns[i].max()),
            "window_from_min": ts(c.window_from_ns[i].min()),
            "per_tf": {t: int((tf == t).sum()) for t in (*ENC_TFS, "1w") if (tf == t).any()},
            "per_cell": {k: int(n) for k, n in zip(*np.unique(c.cell[i].astype(str), return_counts=True),
                                                    strict=True)}}


# ---------------------------------------------------------------------------------------------- the corpus
@dataclass(frozen=True)
class Corpus:
    """Corpus windows, without the constant tf channels (added per batch by `inputs`): X5 (n, 5, window) float32,
    tf_code (index into ENC_TFS), cell ("<instrument>:<tf>"), decision and window start (int64 ns)."""
    X5: np.ndarray
    tf_code: np.ndarray
    cell: np.ndarray
    decision_ns: np.ndarray
    window_from_ns: np.ndarray
    meta: dict[str, Any] = field(default_factory=dict, compare=False)

    def __len__(self) -> int:
        return len(self.decision_ns)

    def take(self, idx: np.ndarray) -> Corpus:
        i = np.asarray(idx)
        return Corpus(self.X5[i], self.tf_code[i], self.cell[i], self.decision_ns[i], self.window_from_ns[i],
                      dict(self.meta))

    @staticmethod
    def concat(parts: Sequence[Corpus]) -> Corpus:
        return Corpus(np.concatenate([p.X5 for p in parts]), np.concatenate([p.tf_code for p in parts]),
                      np.concatenate([p.cell for p in parts]), np.concatenate([p.decision_ns for p in parts]),
                      np.concatenate([p.window_from_ns for p in parts]))

    def inputs(self, idx: np.ndarray, spec: E.EmbedSpec = SPEC) -> np.ndarray:
        i = np.asarray(idx)
        return np.ascontiguousarray(np.concatenate([self.X5[i], one_hot(self.tf_code[i], spec)], axis=1))

    def sha256(self) -> str:
        h = hashlib.sha256()
        for a in (self.X5, self.tf_code.astype(np.int8), self.decision_ns.astype(np.int64),
                  self.window_from_ns.astype(np.int64)):
            h.update(np.ascontiguousarray(a).tobytes())
        h.update("\n".join(map(str, self.cell)).encode())
        return h.hexdigest()


def check_fresh(c: Corpus, cutoff: pd.Timestamp) -> None:
    """Encoder freshness (card §5): no corpus window of a fold may end after its cutoff (inside the fold embargo)."""
    late = c.decision_ns > pd.Timestamp(cutoff).value
    if late.any():
        raise CorpusWindowBreach(f"{int(late.sum())} corpus windows end after the fold cutoff {cutoff}: inside the "
                                 "fold embargo; refused")
    check_span(pd.DatetimeIndex(pd.to_datetime(c.decision_ns, utc=True)) - pd.Timedelta(1, "ns"), what="corpus")
    check_span(pd.DatetimeIndex(pd.to_datetime(c.window_from_ns, utc=True)), what="corpus window starts")


def quotas(counts: Mapping[str, int], n: int) -> dict[str, int]:
    """Equal windows per cell summing to min(n, total): a cell with fewer gives all; the rest is shared equally
    (water-filling; a remainder goes one each to the first cells in name order)."""
    out: dict[str, int] = {}
    left, todo = n, sorted(counts, key=lambda k: (counts[k], k))
    while todo:
        share = left // len(todo)
        small = [k for k in todo if counts[k] <= share]
        if not small:
            rem = left - share * len(todo)
            for i, k in enumerate(sorted(todo)):
                out[k] = share + (1 if i < rem else 0)
            break
        for k in small:
            out[k] = int(counts[k])
            left -= int(counts[k])
        todo = [k for k in todo if k not in small]
    return out


def _cell_rng(cell: str) -> np.random.Generator:
    return np.random.default_rng([CORPUS_SEED, zlib.crc32(cell.encode())])


def _years_by_segment(years: Iterable[int]) -> list[list[int]]:
    out: dict[pd.Timestamp, list[int]] = {}
    for y in sorted(set(years)):
        out.setdefault(_segment_of_year(y)[0], []).append(y)
    return [out[k] for k in sorted(out)]


def _eligible(bars: pd.DataFrame, p: Prepared, months: Mapping[str, str], tf: str, lo_ns: int, hi_ns: int,
              spec: E.EmbedSpec) -> np.ndarray:
    """Window-end bar indices: a valid window, tier-clean, decision in [lo, hi] (hi = the fold cutoff)."""
    keep = p.ok & tier_ok(bars, months, tf, spec) & (p.vis >= lo_ns) & (p.vis <= hi_ns)
    return np.flatnonzero(keep)


def iter_cells(raw: Path, members: Sequence[str], tfs: Sequence[str] | None, years: Sequence[int],
               tiers: Mapping[str, Mapping[str, str]], spec: E.EmbedSpec = SPEC) -> Iterable[tuple[str, str, int, pd.DataFrame, Prepared]]:
    """(instrument, tf, segment number, bars, prepared) for every corpus cell segment, one instrument's minutes in
    memory at a time."""
    for inst in members:
        want = [t for t in member_tfs(inst) if tfs is None or t in tfs]
        for si, ys in enumerate(_years_by_segment(years)):
            files = [y for y in ys if minute_files(inst, raw, y).exists()]
            if not files:
                continue
            m = load_minutes(inst, raw, files)
            for tf in want:
                b = segment_bars(m, tf)
                if len(b):
                    yield inst, tf, si, b, prepare(b, spec)
            del m


def build_corpus(raw: Path | str, *, tiers: Mapping[str, Mapping[str, str]], cutoff: pd.Timestamp,
                 n: int = CORPUS_N, members: Sequence[str] = CORPUS_MEMBERS, tfs: Sequence[str] | None = None,
                 years: Sequence[int] = (*range(2003, 2006), *range(2010, 2018)), lo: pd.Timestamp | None = None,
                 spec: E.EmbedSpec = SPEC, counts: Mapping[str, int] | None = None, pca_views: int = 0,
                 progress: Callable[[str], None] | None = None) -> tuple[Corpus, dict[str, Any], dict[str, Any]]:
    """The fold corpus: windows deciding in [lo, cutoff], equal per (instrument, tf) cell (`quotas`), from raw 1m.
    Pass 1 counts eligible windows per cell (skipped when `counts` is given); pass 2 cuts the drawn windows.
    `pca_views` > 0 also returns that many gold/FX10 corpus decisions' three views (for the label-free PCA).
    Returns (corpus, report, {"views": X (m, 3, C, L), "views_cell": (m,) "<instrument>:<native tf>" per view row}).
    """
    raw = Path(raw)
    lo_ns = (lo or SEGMENTS[0][0]).value
    hi_ns = pd.Timestamp(cutoff).value
    say = progress or (lambda s: None)
    t0 = time.perf_counter()
    if counts is None:
        cnt: dict[str, int] = {}
        for inst, tf, _si, b, p in iter_cells(raw, members, tfs, years, tiers, spec):
            cell = f"{inst}:{tf}"
            cnt[cell] = cnt.get(cell, 0) + len(_eligible(b, p, tiers.get(inst, {}), tf, lo_ns, hi_ns, spec))
        counts = cnt
        say(f"pass 1: {len(cnt)} cells, {sum(cnt.values()):,} eligible windows, {time.perf_counter() - t0:.0f} s")
    q = quotas({k: v for k, v in counts.items() if v > 0}, n)
    # within a cell: one fixed-seed draw over the cell's eligible windows in time order (segments in order)
    pick = {c: np.sort(_cell_rng(c).choice(counts[c], q[c], replace=False)) for c in q}
    seen: dict[str, int] = {}
    parts: list[Corpus] = []
    views: list[np.ndarray] = []
    view_cells: list[np.ndarray] = []          # each view row's "<instrument>:<native tf>" (the stability gold tag)
    # the PCA's view sample: every `stride`-th corpus window of the gold / FX10 cells below 1w, cut per instrument
    # segment while its bars are in memory (fixed, so the sample is part of the corpus' definition)
    pca_cells = [c for c in q if c.split(":")[0] in (GOLD, *FX10) and c.split(":")[1] != "1w"]
    stride = max(1, -(-sum(q[c] for c in pca_cells) // pca_views)) if pca_views > 0 and pca_cells else 0
    group: tuple[str, int] | None = None
    gprep: dict[str, Prepared] = {}
    gdec: list[tuple[str, np.ndarray]] = []

    def flush() -> None:
        for tf_, ds in gdec:
            X, ok = view_inputs(gprep, tf_, pd.Series(pd.to_datetime(ds, utc=True)), spec)
            views.append(X[ok])
            view_cells.append(np.full(int(ok.sum()), f"{group[0] if group else ''}:{tf_}", dtype=object))
        gprep.clear()
        gdec.clear()

    t1 = time.perf_counter()
    for inst, tf, si, b, p in iter_cells(raw, members, tfs, years, tiers, spec):
        if (inst, si) != group:
            flush()
            group = (inst, si)
        cell = f"{inst}:{tf}"
        if stride and (inst == GOLD or inst in FX10):
            gprep[tf] = p
        if cell not in q:
            continue
        el = _eligible(b, p, tiers.get(inst, {}), tf, lo_ns, hi_ns, spec)
        a = seen.get(cell, 0)
        seen[cell] = a + len(el)
        k = pick[cell]
        mine = k[(k >= a) & (k < a + len(el))] - a
        if not len(mine):
            continue
        last = el[mine]
        X, ok = cut(p, last, spec)
        if not ok.all():
            raise RuntimeError(f"{cell}: an eligible window is not valid")
        parts.append(Corpus(X, np.full(len(last), ENC_TFS.index(enc_tf(tf)), np.int8),
                            np.full(len(last), cell, dtype=object), p.vis[last], window_from(p, last, spec)))
        if stride and cell in pca_cells:
            gdec.append((tf, p.vis[last][::stride]))
    flush()
    for c, s in seen.items():
        if s != counts[c]:
            raise RuntimeError(f"{c}: pass 2 saw {s} eligible windows, pass 1 counted {counts[c]}")
    corpus = Corpus.concat(parts)
    check_fresh(corpus, cutoff)
    out: dict[str, Any] = {}
    if pca_views > 0:
        out["views"] = (np.concatenate(views) if views else
                        np.zeros((0, len(VIEWS), S.n_inputs(spec.base), spec.base.window), np.float32))
        out["views_cell"] = np.concatenate(view_cells) if view_cells else np.zeros(0, dtype=object)
    report = {"cutoff": str(cutoff), "lo": str(pd.Timestamp(lo_ns, tz="UTC")), "n_target": n, "n": len(corpus),
              "cells": len(q), "counts": dict(sorted(counts.items())), "quotas": dict(sorted(q.items())),
              "pass2_s": round(time.perf_counter() - t1, 1), "corpus_sha256": corpus.sha256(),
              "ram_gib": round(corpus.X5.nbytes / 2 ** 30, 3)}
    say(f"pass 2: {len(corpus):,} windows in {report['pass2_s']} s")
    return corpus, report, out


# ---------------------------------------------------------------------------------------------- the network
build = E.build


def layout(spec: E.EmbedSpec = SPEC) -> tuple[list[str], list[tuple[int, ...]]]:
    """The artifact's parameter names (sorted, as `seq1.state_bytes`) and shapes, without torch."""
    b = spec.base
    h, ni = b.hidden, S.n_inputs(b)
    shp: dict[str, tuple[int, ...]] = {"trunk.inp.weight": (h, ni), "trunk.inp.bias": (h,),
                                       "bottleneck.weight": (spec.dim, h), "bottleneck.bias": (spec.dim,),
                                       "decoder.weight": (2, spec.dim), "decoder.bias": (2,)}
    for i in range(len(b.dilations)):
        for ab in ("a", "b"):
            shp[f"trunk.blocks.{i}.{ab}.mix.weight"] = (h, b.kernel * h)
            shp[f"trunk.blocks.{i}.{ab}.mix.bias"] = (h,)
    names = sorted(shp)
    return names, [shp[k] for k in names]


def random_artifact(spec: E.EmbedSpec = SPEC, *, seed: int) -> E.EmbedArtifact:
    """An untrained artifact (uniform +-1/sqrt(fan_in), torch's Linear init range) built without torch: the parity
    and DP-off tests' fixture. Never served (n_train 0)."""
    names, shapes = layout(spec)
    rng = np.random.default_rng(seed)
    chunks = []
    for name, shape in zip(names, shapes, strict=True):
        fan_in = shape[1] if len(shape) == 2 else dict(zip(names, shapes, strict=True))[name[:-4] + "weight"][1]
        k = 1 / np.sqrt(fan_in)
        chunks.append(rng.uniform(-k, k, shape).astype("<f4").tobytes())
    blob = b"".join(chunks)
    return E.EmbedArtifact(spec=spec, seed=seed, torch_version="none", names=tuple(names), shapes=tuple(shapes),
                           blob=blob, n_train=0, n_val=0, best_epoch=0, val_loss=0.0,
                           train_end=pd.Timestamp("2000-01-01", tz="UTC"),
                           sha256=S.weights_sha(spec.base, seed, (spec.spec_id, *names), shapes, blob))


# ---------------------------------------------------------------------------------------------- the fit
class DiskGuard:
    """Pause while free disk under `path` is below `min_gib`, or while `busy()` names a reason (the trainer passes
    "a ci_local run is in progress"; ADR 0113 C1): sleep `poll_s` and re-check. Checked before the first epoch and
    after every checkpoint."""

    def __init__(self, path: Path | str, *, min_gib: float = MIN_FREE_GIB, poll_s: float = 300,
                 free_bytes: Callable[[Path], int] | None = None, sleep: Callable[[float], Any] = time.sleep,
                 say: Callable[[str], None] | None = None, busy: Callable[[], str | None] | None = None) -> None:
        self.path, self.min_bytes, self.poll_s = Path(path), int(min_gib * 2 ** 30), poll_s
        self.free_bytes = free_bytes or (lambda p: int(shutil.disk_usage(p).free))
        self.sleep, self.say = sleep, say or (lambda s: log.warning(s))
        self.busy = busy or (lambda: None)
        self.paused_s = 0.0

    def _why(self) -> str | None:
        free = self.free_bytes(self.path)
        if free < self.min_bytes:
            return f"free disk {free / 2 ** 30:.1f} GiB < {self.min_bytes / 2 ** 30:.0f} GiB"
        return self.busy()

    def check(self) -> None:
        while (why := self._why()) is not None:
            self.say(f"{why}: fit paused (checkpoint kept), re-check in {self.poll_s:.0f} s")
            self.sleep(self.poll_s)
            self.paused_s += self.poll_s


def inner_split(c: Corpus, spec: E.EmbedSpec = SPEC) -> tuple[np.ndarray, np.ndarray]:
    """(fit idx, validation idx), split by time: validation = the latest `val_share` of the corpus windows by
    decision time (a share of rows, not of the calendar span: the corpus has a 2006-2009 hole and thin early tiers, so
    a calendar cut can leave almost nothing to fit); fit rows decide at least 1 day before the cut
    (`windows.label_embargo` of a zero hold); a validation window starts at or after the last fit decision (quant 8 on
    #489, as `seq1_embed.embed_split`)."""
    d = c.decision_ns
    at = int(np.sort(d)[min(len(d) - 1, int(len(d) * (1 - spec.base.val_share)))])
    fit = d + pd.Timedelta(days=1).value <= at
    val = d >= at
    if fit.any():
        val &= c.window_from_ns >= d[fit].max()
    return np.flatnonzero(fit), np.flatnonzero(val)


def _same_run(ck: Mapping[str, Any], spec: E.EmbedSpec, seed: int, corpus_sha: str) -> bool:
    a = json.loads(ck["spec"])
    b = json.loads(spec.model_dump_json())
    a["base"].pop("max_epochs", None)
    b["base"].pop("max_epochs", None)
    return bool(a == b and ck["seed"] == seed and ck["corpus_sha256"] == corpus_sha)


def fit(c: Corpus, *, seed: int, spec: E.EmbedSpec = SPEC, ckpt: Path | None = None, disk: DiskGuard | None = None,
        say: Callable[[str], None] | None = None, stats: dict[str, Any] | None = None) -> E.EmbedArtifact:
    """The pretext fit (masked squared error, Adam + weight decay + dropout, seq1's validation stop on the pretext
    loss), streaming batches from the corpus (tf channels added per batch). With `ckpt`: a checkpoint after every epoch
    (net, optimiser, both RNG states, best state) and a resume that reproduces the uninterrupted fit's bytes."""
    b = spec.base
    if b.threads > MAX_THREADS:
        raise ValueError(f"seq1-emb-v2 fits use at most {MAX_THREADS} threads (ADR 0113 C1), not {b.threads}")
    say = say or (lambda s: log.info(s))
    st = stats if stats is not None else {}
    st.setdefault("epoch_s", [])
    fit_ix, val_ix = inner_split(c, spec)
    if len(fit_ix) == 0 or len(val_ix) == 0:
        raise ValueError("seq1-emb-v2 fit: no fit or no validation rows after the split")
    csha = c.sha256()
    Xv = c.inputs(val_ix, spec)
    Tv, Mv = E.pretext_targets(Xv)
    with S.TorchState(b.threads) as torch:
        net = build(spec, seed=seed)
        if any(p.device.type != "cpu" for p in net.parameters()):
            raise RuntimeError("seq1-emb-v2 record fits run on the CPU only (ADR 0113 C1: never MPS)")
        rng = np.random.default_rng(seed)
        opt = torch.optim.Adam(net.parameters(), lr=b.lr, weight_decay=b.weight_decay)
        best: tuple[float, int, tuple[list[str], list[tuple[int, ...]], bytes]] | None = None
        since, start, done = 0, 1, False
        if ckpt is not None and Path(ckpt).exists():
            ck = torch.load(ckpt, weights_only=True)      # plain tensors, dicts, ints, bytes only (security LOW on #556)
            if not _same_run(ck, spec, seed, csha):
                raise ValueError(f"checkpoint {ckpt} belongs to another spec, seed or corpus: refused (delete it to "
                                 "start over)")
            net.load_state_dict(ck["net"])
            opt.load_state_dict(ck["opt"])
            torch.set_rng_state(ck["torch_rng"])
            rng.bit_generator.state = ck["np_rng"]
            best, since, start, done = ck["best"], ck["since"], ck["epoch"] + 1, ck["done"]
            say(f"resumed at epoch {start} from {ckpt}")
        if disk is not None:
            disk.check()
        tv, mv = torch.from_numpy(Tv), torch.from_numpy(Mv)
        for epoch in range(start, b.max_epochs + 1):
            if done:
                break
            t0 = time.perf_counter()
            net.train()
            order = fit_ix[rng.permutation(len(fit_ix))]
            for a in range(0, len(order), b.batch):
                xb = c.inputs(order[a:a + b.batch], spec)
                T, M = E.pretext_targets(xb)
                m = torch.from_numpy(M)
                tot = m.sum()
                if float(tot) <= 0:
                    continue
                loss = ((net(torch.from_numpy(xb)) - torch.from_numpy(T)) ** 2 * m[:, :, None]).sum() / tot
                opt.zero_grad()
                loss.backward()
                opt.step()
            net.eval()
            sse = 0.0
            with torch.no_grad():
                for a in range(0, len(Xv), 8192):
                    x = torch.from_numpy(Xv[a:a + 8192])
                    sse += float(((net(x) - tv[a:a + 8192]) ** 2 * mv[a:a + 8192, :, None]).sum())
            vl = sse / float(Mv.sum())
            if not np.isfinite(vl):
                raise ValueError(f"seq1-emb-v2 fit: the validation loss is not finite at epoch {epoch}")
            if best is None or vl < best[0]:
                best, since = (vl, epoch, S.state_bytes(net)), 0
            else:
                since += 1
                done = since >= b.patience
            st["epoch_s"].append(round(time.perf_counter() - t0, 2))
            say(f"epoch {epoch}: val {vl:.5f} ({st['epoch_s'][-1]} s, {len(fit_ix):,} windows)")
            if ckpt is not None:
                tmp = Path(str(ckpt) + ".tmp")
                torch.save({"spec": spec.model_dump_json(), "seed": seed, "corpus_sha256": csha, "epoch": epoch,
                            "net": net.state_dict(), "opt": opt.state_dict(), "torch_rng": torch.get_rng_state(),
                            "np_rng": rng.bit_generator.state, "best": best, "since": since, "done": done}, tmp)
                tmp.replace(ckpt)
            if disk is not None:
                disk.check()
        version = str(torch.__version__)
    if best is None:
        raise ValueError("seq1-emb-v2 fit: no epoch ran")
    val_loss, best_epoch, (names, shapes, blob) = best
    return E.EmbedArtifact(spec=spec, seed=seed, torch_version=version, names=tuple(names), shapes=tuple(shapes),
                           blob=blob, n_train=len(fit_ix), n_val=len(val_ix), best_epoch=best_epoch,
                           val_loss=val_loss, train_end=pd.Timestamp(int(c.decision_ns.max()), tz="UTC"),
                           sha256=S.weights_sha(b, seed, (spec.spec_id, *names), shapes, blob))


def pretext_loss(art: E.EmbedArtifact, c: Corpus, idx: np.ndarray, *, chunk: int = 8192) -> float | None:
    """The masked pretext loss of `art` on corpus rows `idx` (in-fold or out-of-fold; never a label)."""
    idx = np.asarray(idx)
    with S.TorchState(art.spec.base.threads) as torch:
        net = E._net_of(art)
        sse, n = 0.0, 0.0
        with torch.no_grad():
            for a in range(0, len(idx), chunk):
                x = c.inputs(idx[a:a + chunk], art.spec)
                T, M = E.pretext_targets(x)
                sse += float(((net(torch.from_numpy(x)) - torch.from_numpy(T)) ** 2
                              * torch.from_numpy(M)[:, :, None]).sum())
                n += float(M.sum())
    return sse / n if n > 0 else None


def baseline_losses(c: Corpus, idx: np.ndarray, mean: np.ndarray, *, chunk: int = 65_536) -> dict[str, float]:
    """Zero, fit-mean and trailing-range pretext losses on corpus rows `idx` (what a learned pretext must beat)."""
    sz = sm = st = n = 0.0
    for a in range(0, len(idx), chunk):
        X = c.X5[np.asarray(idx)[a:a + chunk]]
        T, M = E.pretext_targets(X)
        cur = X[:, E.R_HIGH, :-1] - X[:, E.R_LOW, :-1]
        tr = np.stack([np.full(cur.shape, mean[0], np.float32), cur], axis=2)
        sz += float(((T ** 2) * M[:, :, None]).sum())
        sm += float((((T - mean[None, None, :]) ** 2) * M[:, :, None]).sum())
        st += float((((T - tr) ** 2) * M[:, :, None]).sum())
        n += float(M.sum())
    return {"zero": sz / n, "fit_mean": sm / n, "trailing_range": st / n} if n else {}


def target_mean(c: Corpus, idx: np.ndarray, *, chunk: int = 65_536) -> np.ndarray:
    s, n = np.zeros(2), 0.0
    for a in range(0, len(idx), chunk):
        T, M = E.pretext_targets(c.X5[np.asarray(idx)[a:a + chunk]])
        s += (T * M[:, :, None]).sum(axis=(0, 1))
        n += float(M.sum())
    return (s / max(n, 1.0)).astype(np.float32)


def embed_views(art: E.EmbedArtifact, Xv: np.ndarray) -> np.ndarray:
    """Views (n, 3, C, L) -> z (n, 24) with the torch forward (the research path; serving is `seq1_np`)."""
    x = np.asarray(Xv)
    n, k = x.shape[:2]
    return E.embed(art, x.reshape(n * k, *x.shape[2:])).reshape(n, k * art.spec.dim)


# ---------------------------------------------------------------------------------------------- PCA (label-free)
def fit_pca(Z: np.ndarray, *, encoder_sha256: str) -> PcaArtifact:
    """All 24 PCs of the view codes, from their covariance (float64, eigh), largest variance first, each signed so
    its largest-magnitude loading is positive; standardised on the fit rows. Reads codes only."""
    z = np.asarray(Z, dtype=np.float64)
    if z.ndim != 2 or len(z) < z.shape[1] + 1:
        raise ValueError(f"fit_pca needs more rows than columns, got {z.shape}")
    mu = z.mean(axis=0)
    ev, vec = np.linalg.eigh(np.cov(z - mu, rowvar=False))
    order = np.argsort(ev)[::-1]
    ev, comp = ev[order], vec[:, order].T
    sign = np.sign(comp[np.arange(len(comp)), np.abs(comp).argmax(axis=1)])
    comp = comp * sign[:, None]
    sd = np.sqrt(np.clip(ev, 1e-24, None))
    p = PcaArtifact(encoder_sha256=encoder_sha256, n_fit=len(z), mean=tuple(float(x) for x in mu),
                    components=tuple(tuple(float(x) for x in r) for r in comp), sd=tuple(float(x) for x in sd))
    return p.model_copy(update={"sha256": p.compute_sha256()})


__all__ = ["B_MEMBERS", "CORPUS_MEMBERS", "CORPUS_N", "CORPUS_SEED", "DIM", "ENC_TFS", "FX10", "GOLD", "LONGEST_HOLD",
           "MAX_THREADS", "MIN_FREE_GIB", "NATIVE_TFS", "N_Z", "PARITY_ATOL", "OOF_YEARS", "SPEC", "TIERS_SHA256", "VIEWS", "XL_2H", "Corpus",
           "CorpusWindowBreach", "DiskGuard", "PcaArtifact", "Prepared", "baseline_losses", "build", "build_corpus",
           "check_fresh", "check_manifest_seeds", "counts_key", "check_span", "fold_seeds", "split_report", "cut", "embed_views", "enc_tf", "fit", "fit_pca", "fold_cutoff",
           "fold_embargo", "inner_split", "layout", "load_minutes", "load_pca", "load_tiers", "member_tfs",
           "pca_transform", "prepare", "pretext_loss", "quotas", "random_artifact", "segment_bars", "target_mean",
           "tier_ok", "view_inputs", "view_span"]
