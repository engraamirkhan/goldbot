"""geo-v1 demo rows: the nightly labels, the loop's demo frame and the forward reads (architecture 2026-12-11 slice S4;
card section 10 "geo_label 23:35 daily ... every non-taken candidate gets all-template replay labels. Computes the
kill rule"; S2 carry-over "label_day job (needs S1 labels + lane-1 MFE/MAE + S3 decisions)").

* `label_day`: every r2-labelled gold candidate decided on or after NOMINAL_FROM gets its net R under each of the eight
  templates once (aux 58 `geo_template_labels`, write-once), taken or not, replayed on its account's own 1m minutes
  from the r2 entry price with S1's template table (`geo_labels.dense_template`) and `rl_exits.fixed_template`, at the
  W2 bps costs the history labels carry, so G0..G7 of a row compare on one scale and demo and history share one cost
  rule. S1's `template_labels` refuses anything outside learn 2010-17 by design, so the demo episode is built here with
  the same arithmetic (`demo_episode`, held equal to `rl_exits.episodes_from_bars` by a test).
* `load_demo`: the loop's demo frame. Admission (card, quant ruling 2026-12-11): a row enters only when decided on or
  after NOMINAL_FROM with a point-in-time snapshot whose read_rule is engine_read-1/-2, read through
  `feature_snapshots.CURRENT_SNAPSHOTS` (a re-snapshot row over the nightly one, by the fixed rule). It returns both
  coverage ratios' counts (labels, admissible). Every candidate is in it, untaken and model-skipped ones included; the
  `<ARM>GEO` rows' candidates are the same events as their base rows' and are left out of training (their decisions
  are read by `decisions`); the arm column is the base arm. MFE / MAE are lane 1's (exploration_obs, aux 55).
* `prequential`: the card's prequential score of served decisions (S3's `geo_decisions`) on the model branch, over
  the admissible rows of the given model shas (the champion's lineage, or the shadow sha after its shadow row) on the
  last PREQ_MIN_DAYS distinct session days (quant ruling 2026-12-11): the model's own choice (its template when kept,
  0 for a skip or a pass-through sample) against no-model (G0) and the random feasible template, all on replay
  labels, with the market columns' coverage and the fills shown apart. A SHADOW decision never sends, yet it is valued
  at the model's own choice (the look is about the model, not the fills).
* `kill_rule`: card section 8, the anytime harm e-process against G0 (sr-v4 rev 9's empirical-Bernstein process,
  `sr_v4_harm.run_paths`) above LOOP.kill_e, or clause 2 (the cumulative delta against G0 below LOOP.kill_delta and
  the day-clustered bound, from LOOP.kill_n rows on LOOP.bound_min_days session days), over the procedure's capped
  harm stream (`_harm_stream`), shadow rows included: writes `geo_suspended` (serving then sends nothing on GEO rows).
  LOOP.kill_e / kill_z are the pair scripts/research/geo_kill_sim.py picked (`geo_constants`, card section 10a).
* `harm_read`: the forward read `geo_loop.rollback_check` takes on the served sha's capped harm stream since its
  pointer row (e-process against its parent, the cumulative delta against G0 with its day-clustered SE and days).
* `_harm_stream` (quant S7 ruling on the 42/day candidate rate): kill and revert read at most LOOP.harm_cap
  model-branch rows a session day, those with the lowest sha256(candidate_id): deterministic and blind to outcomes,
  so the false-alarm rate the sim measured holds at any candidate rate. Prequential reads and the shadow look stay
  uncapped; `geo_rate` is reported only (the rate tripwire is retired as a hold).

Demo labels are outcome information about closed paths: never a feature, never joined before their exit. Nothing here
imports the engine or sends anything.
"""
from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import yaml

from goldbot.data.daily import session_date
from goldbot.data.timeutil import epoch_ns
from goldbot.db.connection import Database, now_ns
from goldbot.labels.triple_barrier import rollover_nights
from goldbot.research import arms as arm_spec
from goldbot.research import geo_labels as GL
from goldbot.research import geo_loop as gl
from goldbot.research import geo_store as gs
from goldbot.research import geo_v1 as G
from goldbot.research import rl_exits as X
from goldbot.research import self_retrain as sr
from goldbot.research import sr_v4_harm as H
from goldbot.research.exploration_data import GOLD, REPLAY_V2, SEND_CLOCK_TFS, one_per_event, read_obs
from goldbot.research.feature_snapshots import CURRENT_SNAPSHOTS
from goldbot.research.geo_constants import LOOP
from goldbot.research.rl_sim import SimCosts

# geo-demo-w2-2 (quant S6 ruling, demo label entry rule): the label enters at the mid open of the entry minute
# (floor_min(decision + send delay)), as the history labels do, not at the r2 fill price; w2-1 rows are stale
LABEL_VERSION = "geo-demo-w2-2"
_NET_SQL = [f"net_g{i}" for i in range(len(GL.TEMPLATES))]


def _ns(ts: pd.Timestamp) -> int:
    return int(epoch_ns(pd.DatetimeIndex([pd.Timestamp(ts)]))[0])


# ---------------------------------------------------------------------------------------------- labels
def entry_mid_open(bars: pd.DataFrame, start: pd.Timestamp, ts_ns: np.ndarray | None = None) -> float | None:
    """The demo label's entry (quant S6 ruling): the mid open of the bar opening in floor_min(`start`); None when no
    bar opens in that minute (never a later bar)."""
    ts = epoch_ns(pd.DatetimeIndex(bars["ts_utc"])) if ts_ns is None else ts_ns
    want = _ns(pd.Timestamp(start).floor("min"))
    a = int(np.searchsorted(ts, want, side="left"))
    if a >= len(ts) or int(ts[a]) != want:
        return None
    return float(X._mid(bars.iloc[a:a + 1], "open")[0])


def demo_episode(bars: pd.DataFrame, *, side: int, entry: float | None, d0: float, start: pd.Timestamp,
                 deadline: pd.Timestamp, costs: SimCosts, ts_ns: np.ndarray | None = None,
                 vis_ns: np.ndarray | None = None) -> X.Episode | None:
    """`rl_exits.episodes_from_bars`' episode of one demo candidate, without its learn-window refusal: the minutes
    opening at or after `start` (the entry minute) and closing by `deadline`, mid OHLC in R of d0 from `entry` (None:
    `entry_mid_open`, the label's rule; no bar in that minute gives None), the W2 swap per rollover night. `bars`
    sorted by ts_utc with visible_at. None without a step.
    `ts_ns` / `vis_ns`: `bars`' ts_utc / visible_at as epoch ns, when the caller converted them once for many
    candidates (SRE review 2026-12-11 MEDIUM 4: a month of minutes per candidate dominated the label job)."""
    ts = epoch_ns(pd.DatetimeIndex(bars["ts_utc"])) if ts_ns is None else ts_ns
    vis = epoch_ns(pd.DatetimeIndex(bars["visible_at"])) if vis_ns is None else vis_ns
    if entry is None:
        entry = entry_mid_open(bars, start, ts)
        if entry is None:
            return None
    a = int(np.searchsorted(ts, _ns(start), side="left"))
    z = int(np.searchsorted(vis, _ns(deadline), side="right"))
    if z <= a or not (d0 > 0):
        return None
    b = bars.iloc[a:z]
    o, h, lo, c = (X._mid(b, k) for k in ("open", "high", "low", "close"))

    def orient(x: np.ndarray) -> np.ndarray:
        return side * (x - entry) / d0

    hi_r, lo_r = (orient(h), orient(lo)) if side > 0 else (orient(lo), orient(h))
    sw = costs.swap
    nights = rollover_nights(pd.DatetimeIndex(b["ts_utc"]), pd.DatetimeIndex(b["visible_at"]), sw.server_tz,
                             sw.triple_weekday, sw.seven_night).astype(float)
    k = 1e-4 * entry / d0
    n = z - a
    return X.Episode(open_r=orient(o), high_r=hi_r, low_r=lo_r, close_r=orient(c),
                     swap_r=costs.swap_r(np.full(n, k), np.full(n, side), nights), k=k,
                     day=str(pd.Timestamp(start).normalize().date()), decision_utc=pd.Timestamp(start),
                     end_utc=pd.Timestamp(deadline))


def template_nets(ep: X.Episode, *, a_d0: float, own_target_d0: float, costs: SimCosts) -> list[float | None]:
    """Net R of G0..G7 on one episode (None where a template cannot be built: no ATR)."""
    out: list[float | None] = []
    for t in GL.TEMPLATES:
        tpl = GL.dense_template(t, a_d0, own_target_d0)
        out.append(None if tpl is None else float(X.fixed_template(ep, tpl, costs=costs)))
    return out


def _with_visible(bars: pd.DataFrame) -> pd.DataFrame:
    b = bars.sort_values("ts_utc", kind="stable").reset_index(drop=True)
    if "visible_at" not in b.columns:
        b = b.assign(visible_at=pd.to_datetime(b["ts_utc"], utc=True) + pd.Timedelta(minutes=1))
    return b


def _snapshots(db: Database) -> pd.DataFrame:
    """candidate_id, read_rule and the FEATURES of every ok CURRENT_SNAPSHOTS row."""
    with db.connection() as conn:
        got = conn.execute(f"SELECT s.candidate_id, s.read_rule, v.features FROM {CURRENT_SNAPSHOTS} s "
                           "JOIN exploration_feature_vectors v ON v.sha256 = s.vector_sha256 WHERE s.status = 'ok'"
                           ).fetchall()
    if not got:
        return pd.DataFrame(columns=["candidate_id", "read_rule", *sr.FEATURES])
    vals = pd.DataFrame([json.loads(f) for *_, f in got]).reindex(columns=list(sr.FEATURES)).astype(float)
    head = pd.DataFrame([g[:2] for g in got], columns=["candidate_id", "read_rule"])
    return pd.concat([head, vals], axis=1)


def _r2_entry(db: Database) -> pd.DataFrame:
    with db.connection() as conn:
        return pd.read_sql_query("SELECT candidate_id, entry_price AS r2_entry FROM exploration_replay "
                                 "WHERE replay_version = ?", conn, params=[REPLAY_V2])


def _labelled_ids(db: Database) -> set[str]:
    with db.connection() as conn:
        return {str(c) for (c,) in conn.execute("SELECT candidate_id FROM geo_template_labels WHERE label_version = ?",
                                                (LABEL_VERSION,))}


def label_day(db: Database, bars_for: Callable[[str, str], pd.DataFrame], *, cutoff: pd.Timestamp,
              brokers: Sequence[str], costs: SimCosts | None = None,
              since: pd.Timestamp | None = None) -> dict[str, Any]:
    """Write the template labels of every r2-labelled gold candidate (resolved by `cutoff`, decided on or after
    NOMINAL_FROM, not quarantined or void) that has none yet. `bars_for(account, broker)`: the account's own 1m
    minutes; an account whose read raises is skipped and named in `errors` (code review S6 C3). Returns labelled /
    no_path / no_bars / pending counts per account, and `aged_out`: unlabelled candidates
    decided before `since` (the caller's bar lookback), left out of the read: their minutes are no longer read, so a
    path that never completed is not replayed every night for ever (SRE review 2026-12-11 LOW 5). `attrition` (quant
    S7 ruling, LOW): per arm and in total, the decisions (every resolved candidate from NOMINAL_FROM, labelled or not)
    and those lost to a label (aged out, or no path), with the lost share the label job WARNs on.

    A candidate is labelled only when its whole hold is past (code review S6 C1, HIGH): its deadline (decision + send
    delay + max hold, the last moment any template can still be open) is <= `cutoff` AND the account's minutes reach
    it (a minute visible at or after the deadline). Otherwise it is `pending`, read again on a later night: a label
    replayed short of its deadline time-exits the open templates at the last bar and is written once for ever. Aging
    stays by decision time, not by deadline: an older candidate's first minutes are not in the bars read, so a label
    after it would start late. The caller's lookback (geo_jobs.LABEL_LOOKBACK, 35 days) is far above any GEO base
    arm's hold, so every candidate gets nights with its whole path before it ages out."""
    costs = costs or SimCosts.w2()
    done = _labelled_ids(db)
    snaps = _snapshots(db)[["candidate_id", "atr14_pct"]]
    entries = _r2_entry(db)                     # reported only (r2_entry_offset_r), never a label input
    out: dict[str, Any] = {"labelled": 0, "no_path": 0, "no_bars": 0, "pending": 0, "aged_out": 0, "accounts": {}}
    rows: list[tuple[Any, ...]] = []
    offsets: dict[str, list[float]] = {}
    arms: dict[str, dict[str, int]] = {}

    def arm(a: Any) -> dict[str, int]:
        return arms.setdefault(str(a), {"decisions": 0, "aged_out": 0, "no_path": 0})
    for broker in brokers:
        c = read_obs(db, broker=broker, evidence="posterior", instrument=GOLD, replay_version=REPLAY_V2, as_of=cutoff)
        if c.empty:
            continue
        c = c[c["decision_utc"] >= gl.NOMINAL_FROM]
        for a, n in c["arm_id"].value_counts().items():
            arm(a)["decisions"] += int(n)
        c = c[~c["candidate_id"].isin(done)]
        if since is not None:
            old = c["decision_utc"] < since
            out["aged_out"] += int(old.sum())
            for a, n in c.loc[old, "arm_id"].value_counts().items():
                arm(a)["aged_out"] += int(n)
            c = c[~old]
        c = c[c["label_exit_utc"].notna()].merge(entries, on="candidate_id", how="left").merge(
            snaps, on="candidate_id", how="left")
        for account, part in c.groupby("account_id", sort=True):
            acct = out["accounts"].setdefault(str(account), {"labelled": 0, "no_path": 0, "pending": 0})
            try:
                bars = bars_for(str(account), str(broker))
            except Exception as exc:              # noqa: BLE001 - one account's minutes never stop the others
                out.setdefault("errors", {})[str(account)] = f"{type(exc).__name__}: {exc}"
                continue
            if bars.empty:
                out["no_bars"] += len(part)
                continue
            bars = _with_visible(bars)
            ts_ns = epoch_ns(pd.DatetimeIndex(bars["ts_utc"]))           # once per account, not per candidate
            vis_ns = epoch_ns(pd.DatetimeIndex(bars["visible_at"]))
            for r in part.to_dict("records"):
                decision = pd.Timestamp(r["decision_utc"])
                delay = arm_spec.send_delay_s(str(r["arm_id"]), str(r["tf"]), decision)
                start = (decision + pd.Timedelta(seconds=float(delay))).floor("min")
                deadline = (decision + (pd.Timedelta(seconds=float(delay)) if r["tf"] in SEND_CLOCK_TFS
                                        else pd.Timedelta(0)) + pd.Timedelta(seconds=int(r["max_hold_s"] or 0)))
                if deadline > cutoff or not len(vis_ns) or int(vis_ns[-1]) < _ns(deadline):
                    acct["pending"] += 1                      # the hold is not over, or its minutes not in: later
                    out["pending"] += 1
                    continue
                d0 = float(r["stop_dist"])
                entry = entry_mid_open(bars, start, ts_ns)
                ep = None if entry is None else demo_episode(bars, side=int(r["side"]), entry=entry, d0=d0,
                                                             start=start, deadline=deadline, costs=costs,
                                                             ts_ns=ts_ns, vis_ns=vis_ns)
                if ep is None or entry is None:
                    acct["no_path"] += 1
                    out["no_path"] += 1
                    arm(r["arm_id"])["no_path"] += 1
                    continue
                atr = r.get("atr14_pct")
                a_d0 = float(atr) * entry / d0 if atr is not None and math.isfinite(float(atr)) and atr > 0 \
                    else float("nan")
                nets = template_nets(ep, a_d0=a_d0, own_target_d0=float(r["target_dist"]) / d0, costs=costs)
                rows.append((str(r["candidate_id"]), str(account), LABEL_VERSION, *nets, now_ns()))
                acct["labelled"] += 1
                r2 = r.get("r2_entry")
                if r2 is not None and math.isfinite(float(r2)) and d0 > 0:
                    offsets.setdefault(str(r["arm_id"]), []).append(int(r["side"]) * (float(r2) - entry) / d0)
    if rows:
        with db.write() as conn:
            out["labelled"] = sum(conn.execute(
                f"INSERT OR IGNORE INTO geo_template_labels (candidate_id, account_id, label_version, "
                f"{', '.join(_NET_SQL)}, written_ns) VALUES ({', '.join('?' * (4 + len(_NET_SQL)))})", row).rowcount
                for row in rows)
    out["r2_entry_offset_r"] = {a: float(np.mean(v)) for a, v in sorted(offsets.items())}   # report, never a label
    decided = sum(v["decisions"] for v in arms.values())
    lost = sum(v["aged_out"] + v["no_path"] for v in arms.values())
    out["attrition"] = {"decisions": decided, "lost": lost, "share": lost / decided if decided else 0.0,
                        "arms": dict(sorted(arms.items()))}
    return out


RATE_DAYS = 20               # geo_rate's window: the first this many session days of GEO decisions (report only)


def geo_rate(db: Database, days: int = RATE_DAYS) -> tuple[int, float] | None:
    """(days, mean GEO decisions per session day) over the first `days` distinct session days of `geo_decisions`;
    None before there are that many. Days without a decision are not counted, so the mean is the larger one. Reported
    only: the rate tripwire is retired as a hold (quant S7 ruling; the harm stream's cap bounds the reads instead)."""
    with db.connection() as conn:
        ns = np.array([int(v) for (v,) in conn.execute(
            "SELECT json_extract(body, '$.decision_ns') FROM geo_decisions") if v is not None], dtype=np.int64)
    if not len(ns):
        return None
    day = session_days(ns)
    first = np.unique(day)[:days]
    if len(first) < days:
        return None
    return days, float(np.isin(day, first).sum() / days)


SHADOW_STALL_DAYS = 3        # a shadow this many session days old with no decision in the last session day stalls


def shadow_stalled(db: Database, sha: str, *, since_ns: int, now: pd.Timestamp) -> bool:
    """SRE re-verify S6 C2: the shadow (`sha`, its row written at `since_ns`) is at least SHADOW_STALL_DAYS session days
    old and none of its decisions (`geo_decisions`, any branch) falls in the last closed session day: it would wait for
    a look that never comes (serving unwired, its rows refused)."""
    today = session_days(np.array([_ns(now)], dtype=np.int64))[0]
    born = session_days(np.array([since_ns], dtype=np.int64))[0]
    if np.busday_count(born, today) < SHADOW_STALL_DAYS:
        return False
    last = np.busday_offset(today, -1, roll="backward")
    with db.connection() as conn:
        ns = np.array([int(v) for (v,) in conn.execute(
            "SELECT json_extract(body, '$.decision_ns') FROM geo_decisions WHERE model_sha = ?", (sha,))
            if v is not None], dtype=np.int64)
    return not bool((session_days(ns) >= last).any()) if len(ns) else True


def stale_labels(db: Database, *, since: pd.Timestamp | None = None) -> int:
    """Candidates with a row of another label version and none of LABEL_VERSION, decided at or after `since` (the
    label job's window; None: any time). Rows of another version are excluded from every read (`_labels`,
    `_labelled_ids`), and the label job WARNs `geo:stale_label_version:<n>` while any exist (quant S6 ruling). SRE
    re-verify S7 N1: it counts candidates still waiting for a current label, not old rows, so it goes to 0 once the
    window is relabelled; a candidate decided before the window has aged out (its minutes are gone) and never counts."""
    where, params = "", list[str | int]([LABEL_VERSION, LABEL_VERSION])
    if since is not None:
        where = " AND t.candidate_id IN (SELECT candidate_id FROM exploration_obs WHERE decision_ns >= ?)"
        params.append(_ns(since))
    with db.connection() as conn:
        return int(conn.execute(
            "SELECT COUNT(DISTINCT t.candidate_id) FROM geo_template_labels t WHERE t.label_version != ? "
            "AND NOT EXISTS (SELECT 1 FROM geo_template_labels c WHERE c.candidate_id = t.candidate_id "
            f"AND c.label_version = ?){where}", params).fetchone()[0])


# ---------------------------------------------------------------------------------------------- the demo frame
def geo_bases(path: Path | None = None) -> dict[str, str]:
    """`<ARM>GEO` row id -> its base_arm, from the spec rows alone (default config/exploration_arms.yaml)."""
    p = Path(arm_spec.REPO_ROOT / "config" / "exploration_arms.yaml" if path is None else path)
    raw = yaml.safe_load(p.read_text()) or {}
    return {str(r["id"]): str(r["base_arm"]) for r in raw.get("arms", [])
            if isinstance(r, dict) and r.get("geo_policy") and r.get("base_arm")}


def _labels(db: Database) -> pd.DataFrame:
    with db.connection() as conn:
        df = pd.read_sql_query(f"SELECT candidate_id, {', '.join(_NET_SQL)} FROM geo_template_labels "
                               "WHERE label_version = ?", conn, params=[LABEL_VERSION])
    return df.rename(columns=dict(zip(_NET_SQL, GL.NET_COLS, strict=True)))


# the loop's columns an empty frame still carries (code review S6 C2: an empty geo_template_labels gave a frame
# without closed_ns, and the fine-tune and the refit raised KeyError instead of reporting WARN)
FRAME_COLUMNS = ("candidate_id", "account_id", "arm_id", "arm", "family", "tf", "side", "geo_row", "decided_ns", "closed_ns",
                 "read_rule", "entry_price", "fill_r", "mfe_r", "mae_r", "r_g0", "r_twin", *GL.NET_COLS, *sr.FEATURES)


def _empty_frame() -> pd.DataFrame:
    return pd.DataFrame(columns=list(dict.fromkeys(FRAME_COLUMNS)))


def labelled_frame(db: Database, *, now: pd.Timestamp, brokers: Sequence[str],
                   bases: Mapping[str, str]) -> pd.DataFrame:
    """Every closed gold candidate with template labels (resolved by `now`), its snapshot (read_rule, FEATURES), lane
    1's MFE / MAE and the loop's columns. GEO rows included (flag `geo_row`); nothing admitted or deduplicated yet.
    Empty: FRAME_COLUMNS, no rows."""
    parts = [read_obs(db, broker=b, evidence="posterior", instrument=GOLD, replay_version=REPLAY_V2, as_of=now)
             for b in brokers]
    obs = pd.concat([p for p in parts if len(p)], ignore_index=True) if any(len(p) for p in parts) else pd.DataFrame()
    if obs.empty:
        return _empty_frame()
    df = (obs.drop(columns=[c for c in ("entry_price",) if c in obs.columns])
          .merge(_labels(db), on="candidate_id", how="inner").merge(_r2_entry(db), on="candidate_id", how="left")
          .merge(_snapshots(db), on="candidate_id", how="left", suffixes=("_obs", "")))
    if df.empty:
        return _empty_frame()
    df["geo_row"] = df["arm_id"].isin(set(bases))
    df["arm"] = df["arm_id"].map(lambda a: bases.get(str(a), str(a)))
    df["entry_price"] = df["r2_entry"]
    df["decided_ns"] = epoch_ns(pd.DatetimeIndex(df["decision_utc"]))
    df["closed_ns"] = epoch_ns(pd.DatetimeIndex(df["label_exit_utc"]))
    df["horizon_end_utc"] = sr.horizon_end(df)
    for k in ("mfe", "mae"):
        df[f"{k}_r"] = pd.to_numeric(df[f"label_{k}_r"], errors="coerce") if f"label_{k}_r" in df.columns else np.nan
    df["fill_r"] = df["label_fill_r"]
    df["r_g0"] = df[GL.NET_COLS[0]]
    ok = G.feasible(df)
    rnd = G.random_template(df, ok, G.SPEC.seed)
    df["r_twin"] = df[GL.NET_COLS].to_numpy(dtype=float)[np.arange(len(df)), rnd]
    return df.reset_index(drop=True)


def load_demo(db: Database, *, now: pd.Timestamp, brokers: Sequence[str], bases: Mapping[str, str]
              ) -> tuple[pd.DataFrame, dict[str, int]]:
    """The loop's demo frame (module docstring): admissible rows only (decided on or after NOMINAL_FROM, read_rule
    engine_read-1/-2 on the CURRENT_SNAPSHOTS row), GEO rows left out, one row per event; and the counts every read
    states: labels (closed demo rows with template labels), admissible, geo_rows."""
    df = labelled_frame(db, now=now, brokers=brokers, bases=bases)
    if df.empty:
        return df, {"labels": 0, "admissible": 0, "geo_rows": 0}
    train = df[~df["geo_row"]]
    adm = train[gl.admissible(train)]
    adm = one_per_event(adm).reset_index(drop=True)
    return adm, {"labels": len(train), "admissible": len(adm), "geo_rows": int(df["geo_row"].sum())}


# ---------------------------------------------------------------------------------------------- decisions and reads
def decisions(db: Database, frame: pd.DataFrame) -> pd.DataFrame:
    """S3's recorded decisions joined to their candidates' labelled rows (`labelled_frame`), in decision order, with
    v_model (the model's own choice: its template's net R when kept and sent, or kept under a SHADOW pointer; 0 for a
    skip or a pass-through) and d_g0."""
    with db.connection() as conn:
        bodies = [json.loads(b) for (b,) in conn.execute("SELECT body FROM geo_decisions")]
    if not bodies or frame.empty:
        return pd.DataFrame()
    dec = pd.DataFrame(bodies).rename(columns={"template": "geo_template"})
    df = dec.merge(frame, on="candidate_id", how="inner", suffixes=("", "_obs"))
    if df.empty:
        return df
    net = df[GL.NET_COLS].to_numpy(dtype=float)
    tpl = pd.to_numeric(df["geo_template"], errors="coerce").fillna(0).astype(int).to_numpy()
    shadow_ptr = (df["pointer"] if "pointer" in df.columns else pd.Series("champion", index=df.index)) == "shadow"
    kept = df["keep"].astype(bool) & (df["sends"].astype(bool) | shadow_ptr) & ~df["explored"].astype(bool) \
        & df["geo_template"].notna()
    df["v_model"] = np.where(kept, net[np.arange(len(df)), tpl], 0.0)
    df["d_g0"] = df["v_model"] - df[GL.NET_COLS[0]]
    return df.sort_values(["decision_ns", "candidate_id"], kind="stable").reset_index(drop=True)


def _model_rows(dec: pd.DataFrame) -> pd.DataFrame:
    if dec.empty:
        return dec
    return dec[(dec["branch"] == "model") & np.isfinite(dec["d_g0"].to_numpy(dtype=float))]


def prequential(dec: pd.DataFrame, *, now: pd.Timestamp, shas: Collection[str] | None = None,
                since_ns: int | None = None, days: int | None = LOOP.preq_min_days, market: Sequence[str] = ()
                ) -> gl.PrequentialRead | None:
    """The prequential read on the model branch's admissible decisions (module docstring), decided by `now`, of the
    model shas in `shas` (all when None), decided after `since_ns` (the shadow row), on the last `days` distinct
    session days (all when None); None without any. coverage over `market` (None when not given); fills apart."""
    rows = _model_rows(dec)
    if rows.empty:
        return None
    t = rows["decision_ns"].to_numpy(dtype=np.int64)
    keep = (t <= _ns(now)) & gl.admissible(rows).to_numpy(dtype=bool)
    if shas is not None:
        keep &= rows["model_sha"].isin(set(shas)).to_numpy(dtype=bool)
    if since_ns is not None:
        keep &= t > since_ns
    rows = rows[keep]
    if rows.empty:
        return None
    day = session_date(pd.to_datetime(rows["decision_ns"].to_numpy(dtype=np.int64), utc=True))
    if days is not None:
        last = np.unique(day.to_numpy())[-days:]
        rows, day = rows[np.isin(day.to_numpy(), last)], day[np.isin(day.to_numpy(), last)]
    cov = gl.coverage(rows, tuple(market)) if market and set(market) <= set(rows.columns) else None
    fill = pd.to_numeric(rows["fill_r"], errors="coerce").dropna() if "fill_r" in rows.columns else pd.Series([])
    return gl.PrequentialRead(n=len(rows), days=int(day.nunique()), model=float(rows["v_model"].mean()),
                              no_model=float(rows["r_g0"].mean()), twin=float(rows["r_twin"].mean()), coverage=cov,
                              fill_n=len(fill), fill_mean=float(fill.mean()) if len(fill) else None)


def _max_e(d: np.ndarray, threshold: float) -> tuple[bool, float]:
    if not len(d):
        return False, 0.0
    got = H.run_paths(np.asarray(d, dtype=float)[None, :], fires=(threshold,))
    return bool(got["at"][0, 0] >= 0), float(math.exp(min(float(got["max_log_m"][0]), 700.0)))


def session_days(ns: np.ndarray) -> np.ndarray:
    """The 21:00-UTC session day (`goldbot.data.daily.session_date`) of each epoch-ns time, as datetime64[D]."""
    if not len(ns):
        return np.zeros(0, dtype="datetime64[D]")
    return session_date(pd.to_datetime(np.asarray(ns, dtype=np.int64), utc=True)).to_numpy().astype("datetime64[D]")


def _harm_stream(rows: pd.DataFrame, cap: int = LOOP.harm_cap) -> pd.DataFrame:
    """The harm stream (quant S7 ruling): per session day, the `cap` rows with the lowest sha256(candidate_id), in
    their decision order. Deterministic and blind to outcomes (only the id and the decision time choose), so a day of
    many candidates weighs no more than `cap` rows in the kill and revert reads; a day with `cap` or fewer is kept
    whole."""
    if rows.empty:
        return rows
    key = pd.DataFrame({"day": session_days(rows["decision_ns"].to_numpy(dtype=np.int64)),
                        "h": [hashlib.sha256(str(c).encode()).hexdigest() for c in rows["candidate_id"]]},
                       index=rows.index).sort_values(["day", "h"], kind="stable")
    keep = key.index[key.groupby("day").cumcount().to_numpy() < cap]
    return rows[rows.index.isin(keep)]


def kill_rule(db: Database, dec: pd.DataFrame, *, model_sha: str | None, now: pd.Timestamp) -> dict[str, Any]:
    """Card section 8 over the procedure's capped harm stream (`_harm_stream`: every model-branch decision, at most
    LOOP.harm_cap a session day), in decision order: the harm e-process against G0 above LOOP.kill_e, or kill clause
    2 (quant S6 ruling Q1, S7 day floor): once LOOP.kill_n rows on LOOP.bound_min_days session days are in, the mean
    delta against G0 below LOOP.kill_delta AND below 0 by LOOP.kill_z day-clustered standard errors
    (`geo_loop.day_bound`, `bound_trips`). A trip latches `geo_suspended` on the served model (or the last decided
    one). Shadow rows count: a shadow that harms is latched and fails its look."""
    rows = _harm_stream(_model_rows(dec))
    d = rows["d_g0"].to_numpy(dtype=float) if len(rows) else np.zeros(0)
    fired, e = _max_e(d, LOOP.kill_e)
    day = session_days(rows["decision_ns"].to_numpy(dtype=np.int64)) if len(rows) else np.zeros(0)
    _, mean, se = gl.day_bound(d, day)
    days = len(np.unique(day))
    delta_trip = gl.bound_trips(len(d), mean, se, n_min=LOOP.kill_n, days=days)
    sha = model_sha or (str(rows["model_sha"].iloc[-1]) if len(rows) else None)
    tripped: list[str] = []
    if sha is not None and fired:
        gs.suspend(db, sha, rule="e_process", detail=f"harm e-process {e:.2f} > {LOOP.kill_e} over {len(d)}", now=now)
        tripped.append("e_process")
    if sha is not None and delta_trip:
        gs.suspend(db, sha, rule="delta_bound", detail=f"mean delta vs G0 {mean:.4f} < {LOOP.kill_delta} and "
                   f"+ {LOOP.kill_z} x SE_day {se:.4f} < 0 over {len(d)}", now=now)
        tripped.append("delta_bound")
    return {"n": len(d), "days": days, "e": e, "mean_delta_g0": mean, "se_day": se, "tripped": tripped}


def harm_read(dec: pd.DataFrame, *, served_sha: str, parent_value: Callable[[pd.DataFrame], np.ndarray] | None,
              since_ns: int | None = None) -> gl.HarmRead:
    """`geo_loop.rollback_check`'s read on the served model's own model-branch decisions made after its pointer row
    (`since_ns`), capped (`_harm_stream`, quant S7 ruling): the e-process of its value against its parent's on the
    same candidates (0 without a parent), and the cumulative mean delta against G0 with its day-clustered SE and its
    session days (quant S6 ruling Q1; no rolling window)."""
    rows = _model_rows(dec)
    rows = rows[rows["model_sha"] == served_sha] if len(rows) else rows
    if since_ns is not None and len(rows):
        rows = rows[rows["decision_ns"].to_numpy(dtype=np.int64) > since_ns]
    rows = _harm_stream(rows)
    n = len(rows)
    e = 0.0
    if n and parent_value is not None:
        _, e = _max_e(rows["v_model"].to_numpy(dtype=float) - parent_value(rows), gl.REVERT_E)
    d = rows["d_g0"].to_numpy(dtype=float) if n else np.zeros(0)
    day = session_days(rows["decision_ns"].to_numpy(dtype=np.int64)) if n else np.zeros(0)
    _, mean, se = gl.day_bound(d, day)
    return gl.HarmRead(n=n, days=len(np.unique(day)), e_vs_parent=e, delta_mean=mean, delta_se=se)


__all__ = ["LABEL_VERSION", "LOOP", "decisions", "demo_episode", "geo_bases",
           "harm_read", "kill_rule", "label_day", "labelled_frame", "load_demo", "prequential", "template_nets"]
