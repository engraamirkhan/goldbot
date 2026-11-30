"""dp-v1's shared encoder `seq1-emb-v2` (card docs/research/prereg-2026-11-29-deep-policy.md §2.1, §5; ADR 0113 C1):
next-bar pretext only, 1m-1d tf channels (no 2h, 1w pooled into 1d), a multi-instrument corpus cut lazily from raw
1m minutes, windows that raise outside learn_old / learn, per-fold encoders behind the fold embargo, three views per
decision, a label-free PCA, the truncation tests at the decision and in trade, checkpoints that resume to the same
bytes and the free-disk pause."""
from __future__ import annotations

import ast
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from goldbot.data.resample import BAR_COLUMNS
from goldbot.research import seq1 as S
from goldbot.research import seq1_emb_v2 as V
from tests.research.test_seq1 import _bars

ROOT = Path(__file__).resolve().parents[2]


def _minutes(start: str, days: int, seed: int = 7) -> pd.DataFrame:
    """Weekday 1m mid bars (bid = ask), as a raw HistData/Dukascopy frame after `history_minutes`."""
    rng = np.random.default_rng(seed)
    ts = pd.date_range(start, periods=days * 1440, freq="1min", tz="UTC")
    ts = ts[ts.dayofweek < 5]
    n = len(ts)
    c = 1500 * np.exp(np.cumsum(rng.normal(0, 0.0004, n)))
    o = np.concatenate(([1500.0], c[:-1]))
    h = np.maximum(o, c) * (1 + np.abs(rng.normal(0, 0.0001, n)))
    lo = np.minimum(o, c) * (1 - np.abs(rng.normal(0, 0.0001, n)))
    f = pd.DataFrame({"ts_utc": ts, "visible_at": ts + pd.Timedelta(minutes=1)})
    for side in ("bid", "ask"):
        f[f"{side}_open"], f[f"{side}_high"], f[f"{side}_low"], f[f"{side}_close"] = o, h, lo, c
    f["tick_count"] = np.nan
    f["spread_mean"] = np.nan
    f["spread_max"] = np.nan
    return f[BAR_COLUMNS]


# ---------------------------------------------------------------------------------------------- the spec
def test_the_spec_is_the_seq1_trunk_with_1m_to_1d_channels_and_no_2h():
    assert V.SPEC.spec_id == "seq1-emb-v2" and V.SPEC.dim == 8
    assert V.ENC_TFS == ("1m", "5m", "15m", "30m", "1h", "4h", "1d") and "2h" not in V.SPEC.base.judged_tfs
    assert S.n_inputs(V.SPEC.base) == 5 + 7
    b, s1 = V.SPEC.base, S.SPEC
    for k in ("window", "hidden", "kernel", "dilations", "dropout", "max_epochs", "patience", "batch", "lr",
              "weight_decay", "seeds"):
        assert getattr(b, k) == getattr(s1, k), k
    assert V.VIEWS == ("native", "1h", "1d") and V.N_Z == 24
    assert V.enc_tf("1w") == "1d" and V.enc_tf("15m") == "15m"
    with pytest.raises(ValueError, match="2h"):
        V.enc_tf("2h")
    assert V.SPEC.base.threads <= V.MAX_THREADS == 8


def test_the_corpus_members_are_gold_fx10_and_the_daily_b_members():
    assert V.GOLD == "XAUUSD"
    assert set(V.FX10) == {"AUDJPY", "AUDUSD", "EURJPY", "EURUSD", "GBPJPY", "GBPUSD", "NZDUSD", "USDCAD", "USDCHF",
                           "USDJPY"}
    assert {"XAUEUR", "XAGUSD", "XTIUSD"} <= set(V.B_MEMBERS)
    assert V.member_tfs("XAUUSD") == (*V.ENC_TFS, "1w") and V.member_tfs("XAGUSD") == ("1d", "1w")
    assert V.TIERS_SHA256.startswith("ff653ea7")


def test_the_pretext_never_reads_a_label_or_an_outcome():
    for f in ("seq1_emb_v2.py", "seq1_np.py"):
        tree = ast.parse((ROOT / "goldbot/research" / f).read_text())
        names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
        attrs = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        mods = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        assert not ({"gross_r", "gross_r_raw", "net_r", "load_labels", "load_learn", "skeleton"} & (names | attrs))
        assert not {m for m in mods if m and ("dense_labels" in m or "learn_labels" in m)}


# ---------------------------------------------------------------------------------------------- windows that raise
@pytest.mark.parametrize("ts", ["2019-03-04 10:00", "2025-11-03 10:00", "2026-09-29 10:00", "2008-05-05 10:00",
                                "2006-01-10 10:00", "2018-01-01 00:00", "2002-12-31 23:59"])
def test_a_bar_outside_learn_old_and_learn_raises(ts):
    ok = pd.Series(pd.to_datetime(["2004-06-01 10:00", "2012-06-01 10:00"], utc=True))
    V.check_span(ok, what="fixture")
    with pytest.raises(V.CorpusWindowBreach):
        V.check_span(pd.concat([ok, pd.Series(pd.to_datetime([ts], utc=True))]), what="fixture")


def test_load_minutes_refuses_a_sealed_year_before_reading_and_a_planted_bar_inside_a_file(tmp_path):
    with pytest.raises(V.CorpusWindowBreach):
        V.load_minutes("EURUSD", tmp_path, [2008])
    with pytest.raises(V.CorpusWindowBreach):
        V.load_minutes("EURUSD", tmp_path, [2019])
    d = tmp_path / "histdata_m1" / "EURUSD"
    d.mkdir(parents=True)
    m = _minutes("2011-03-01", 3)
    raw = m.rename(columns={f"bid_{k}": f"bid_{k}" for k in "ohlc"})[["ts_utc", "visible_at", "bid_open", "bid_high",
                                                                      "bid_low", "bid_close"]]
    raw.assign(source="histdata", dq_flag=None).to_parquet(d / "eurusd_1m_bid_2011.parquet")
    got = V.load_minutes("EURUSD", tmp_path, [2011])
    assert len(got) == len(raw) and got["ts_utc"].min().year == 2011
    planted = pd.concat([raw, raw.tail(1).assign(ts_utc=pd.Timestamp("2019-02-01", tz="UTC"),
                                                 visible_at=pd.Timestamp("2019-02-01 00:01", tz="UTC"))])
    planted.assign(source="histdata", dq_flag=None).to_parquet(d / "eurusd_1m_bid_2011.parquet")
    with pytest.raises(V.CorpusWindowBreach):
        V.load_minutes("EURUSD", tmp_path, [2011])


def test_segment_bars_drop_a_bar_completed_after_the_segment_end():
    m = _minutes("2005-12-20", 12)
    m = m[m["ts_utc"] < pd.Timestamp("2006-01-01", tz="UTC")]
    for tf in ("1h", "1d", "1w"):
        b = V.segment_bars(m, tf)
        assert (pd.DatetimeIndex(b["visible_at"]) <= pd.Timestamp("2006-01-01", tz="UTC")).all()


# ---------------------------------------------------------------------------------------------- windows
def test_cut_equals_seq1_bar_windows_bit_for_bit():
    bars = _bars("2012-01-02", 600)
    dec = bars["visible_at"].iloc[::7].reset_index(drop=True)
    want, ok_w = S.bar_windows(bars, dec, V.SPEC.base)
    p = V.prepare(bars)
    last = np.searchsorted(p.vis, S._ns(dec), side="right") - 1
    got, ok_g = V.cut(p, last)
    np.testing.assert_array_equal(ok_g, ok_w)
    np.testing.assert_array_equal(got[ok_g], want[ok_w])


def _bars_by_tf(m: pd.DataFrame) -> dict[str, pd.DataFrame]:
    return {tf: V.segment_bars(m, tf) for tf in ("1m", "5m", "15m", "30m", "1h", "4h", "1d", "1w")}


@pytest.fixture(scope="module")
def minutes() -> pd.DataFrame:
    return _minutes("2011-01-03", 130)


def test_views_have_three_windows_with_their_own_tf_channel(minutes):
    bb = _bars_by_tf(minutes)
    prep = {tf: V.prepare(b) for tf, b in bb.items()}
    dec = pd.Series(bb["15m"]["visible_at"].iloc[-40:].to_numpy())
    X, ok = V.view_inputs(prep, "15m", dec)
    assert X.shape == (len(dec), 3, S.n_inputs(V.SPEC.base), V.SPEC.base.window) and ok.all()
    oh = X[:, :, 5:, 0]
    for k, tf in enumerate(("15m", "1h", "1d")):
        assert (oh[:, k, V.ENC_TFS.index(tf)] == 1).all() and (oh[:, k].sum(axis=1) == 1).all()
    with pytest.raises(ValueError, match="corpus-only"):        # code review LOW 4 on #556: no native 1w decision
        V.view_inputs(prep, "1w", dec)


def _check_truncation(minutes: pd.DataFrame, native: str, dec: pd.Series) -> None:
    full = {tf: V.prepare(b) for tf, b in _bars_by_tf(minutes).items()}
    Xf, okf = V.view_inputs(full, native, dec)
    for i, t in enumerate(pd.DatetimeIndex(dec)):
        cut_m = minutes[pd.DatetimeIndex(minutes["visible_at"]) <= t]
        tr = {tf: V.prepare(V.segment_bars(cut_m, tf)) for tf in (native, "1h", "1d")}
        Xt, okt = V.view_inputs(tr, native, dec.iloc[i:i + 1])
        assert okt[0] == okf[i]
        np.testing.assert_array_equal(Xt[0], Xf[i])       # bit for bit, all three views


def test_truncation_at_the_decision_all_three_views_bit_for_bit(minutes):
    rng = np.random.default_rng(11)
    for native in ("1m", "15m", "1h", "4h", "1d"):
        b = V.segment_bars(minutes, native)
        vis = pd.DatetimeIndex(b["visible_at"])
        pick = rng.choice(np.flatnonzero(vis > vis[0] + pd.Timedelta(days=80)), 3, replace=False)
        # at a bar close, and between closes (a 1h or 1d bar still open at the decision never enters)
        dec = pd.Series([*vis[pick], vis[pick[0]] + pd.Timedelta(seconds=37)])
        _check_truncation(minutes, native, dec)


def test_truncation_in_trade_at_every_bar_close_bit_for_bit(minutes):
    rng = np.random.default_rng(12)
    for native in ("1m", "5m", "15m"):
        b = V.segment_bars(minutes, native)
        vis = pd.DatetimeIndex(b["visible_at"])
        entry = int(rng.choice(np.flatnonzero(vis > vis[0] + pd.Timedelta(days=90))[:-40]))
        closes = pd.Series(vis[entry + 1:entry + 6])             # in-trade bar closes after the entry
        _check_truncation(minutes, native, closes)


# ---------------------------------------------------------------------------------------------- the corpus
def test_quotas_are_equal_per_cell_and_a_small_cell_takes_all():
    q = V.quotas({"a": 10, "b": 1_000, "c": 1_000, "d": 50}, 600)
    assert q == {"a": 10, "d": 50, "b": 270, "c": 270}
    assert V.quotas({"a": 10, "b": 20}, 600) == {"a": 10, "b": 20}


def test_the_fold_embargo_is_the_1d_view_window_plus_the_longest_hold_or_xl_2h():
    emb = V.fold_embargo()
    assert emb == max(V.view_span("1d") + V.LONGEST_HOLD, V.XL_2H)
    # sized on the longest view a decision can have: 1w is not a native tf (its 64-week view would outrun it)
    assert "1w" not in V.NATIVE_TFS and max(V.NATIVE_TFS, key=V.tf_seconds) == "1d"
    assert all(V.view_span(t) <= V.view_span("1d") for t in (*V.NATIVE_TFS, "1h"))
    assert V.view_span("1w") + V.LONGEST_HOLD > emb
    assert emb >= pd.Timedelta(days=64 * 7 / 5 + 5) and V.XL_2H == pd.Timedelta(days=10)
    assert V.fold_cutoff(2014) == pd.Timestamp("2014-01-01", tz="UTC") - emb
    assert V.fold_cutoff(None) == pd.Timestamp("2018-01-01", tz="UTC")


def test_tier_mask_drops_a_window_that_touches_a_c_month():
    bars = V.segment_bars(_minutes("2011-01-03", 130), "1d")
    months = {m: "A" for m in pd.period_range("2010-12", "2011-06", freq="M").astype(str)}
    months["2011-03"] = "C"
    ok = V.tier_ok(bars, months, "1d")
    okb = V.tier_ok(bars, {**months, "2011-03": "B"}, "1d")
    oki = V.tier_ok(bars, {**months, "2011-03": "B"}, "1h")
    vis = pd.DatetimeIndex(bars["visible_at"])
    assert not ok[(vis > pd.Timestamp("2011-03-02", tz="UTC"))].any()      # every later 64-bar window holds March
    assert ok[vis < pd.Timestamp("2011-02-27", tz="UTC")].all()
    assert okb.all() and not oki.all()                                    # B is daily-only


def _corpus(n_per: int = 300, seed: int = 0) -> V.Corpus:
    rng = np.random.default_rng(seed)
    parts = []
    for tf in ("1h", "4h"):
        bars = _bars("2011-01-03", 900, tf=tf, seed=int(rng.integers(100)))
        p = V.prepare(bars)
        idx = np.arange(80, 80 + n_per)
        X, ok = V.cut(p, idx)
        parts.append(V.Corpus(X5=X[ok], tf_code=np.full(int(ok.sum()), V.ENC_TFS.index(tf), np.int8),
                              cell=np.full(int(ok.sum()), f"XAUUSD:{tf}"),
                              decision_ns=p.vis[idx][ok], window_from_ns=p.ts[np.clip(idx - 64, 0, None)][ok]))
    return V.Corpus.concat(parts)


def test_the_fold_freshness_check_raises_on_a_bar_inside_the_embargo():
    c = _corpus()
    V.check_fresh(c, pd.Timestamp("2014-01-01", tz="UTC"))
    with pytest.raises(V.CorpusWindowBreach, match="embargo"):
        V.check_fresh(c, pd.Timestamp("2011-03-01", tz="UTC"))


def test_corpus_inputs_add_the_tf_one_hot_and_the_sha_is_stable():
    c = _corpus()
    X = c.inputs(np.arange(5))
    assert X.shape == (5, 12, 64) and X.dtype == np.float32
    np.testing.assert_array_equal(X[:, :5], c.X5[:5])
    assert c.sha256() == _corpus().sha256() != _corpus(seed=1).sha256()


# ---------------------------------------------------------------------------------------------- torch
def _has_torch() -> bool:
    try:
        import torch  # noqa: F401
    except ImportError:
        return False
    return True


needs_torch = pytest.mark.skipif(not _has_torch(), reason="the optional dl group (torch) is not installed")
FAST = V.SPEC.model_copy(update={"base": V.SPEC.base.model_copy(update={"max_epochs": 2, "batch": 128,
                                                                         "threads": 1})})


@needs_torch
def test_trunk_codes_are_causal():
    with S.TorchState(1) as torch:
        net = V.build(FAST, seed=1)
        net.eval()
        x = torch.from_numpy(_corpus().inputs(np.arange(4)))
        t = 40
        y = x.clone()
        y[:, :, t + 1:] += 3.0
        with torch.no_grad():
            a, b = net.codes(x), net.codes(y)
    assert torch.equal(a[:, :t + 1], b[:, :t + 1]) and not torch.equal(a[:, t + 1:], b[:, t + 1:])


@needs_torch
def test_the_fit_is_reproducible_and_a_resumed_fit_gives_the_same_bytes(tmp_path):
    c = _corpus()
    a = V.fit(c, seed=5, spec=FAST)
    b = V.fit(c, seed=5, spec=FAST, ckpt=tmp_path / "x.ckpt")
    assert a.sha256 == b.sha256 and a.outcome_free and a.spec.spec_id == "seq1-emb-v2"
    one = FAST.model_copy(update={"base": FAST.base.model_copy(update={"max_epochs": 1})})
    ck = tmp_path / "r.ckpt"
    V.fit(c, seed=5, spec=one, ckpt=ck)                            # stops after epoch 1, its checkpoint kept
    r = V.fit(c, seed=5, spec=FAST, ckpt=ck)                       # resumes at epoch 2
    assert r.sha256 == a.sha256
    with pytest.raises(ValueError, match="checkpoint"):
        V.fit(_corpus(seed=3), seed=5, spec=FAST, ckpt=ck)         # another corpus never resumes this one


class _Planted:                                                     # an arbitrary object a pickle could carry
    def __reduce__(self):
        return (print, ("planted",))


@needs_torch
def test_a_checkpoint_resumes_under_weights_only_and_a_planted_object_is_refused(tmp_path):
    """Security LOW on #556: resume reads the checkpoint with torch.load(weights_only=True)."""
    torch = S.torch_module()
    c = _corpus()
    a = V.fit(c, seed=5, spec=FAST)
    one = FAST.model_copy(update={"base": FAST.base.model_copy(update={"max_epochs": 1})})
    ck = tmp_path / "w.ckpt"
    V.fit(c, seed=5, spec=one, ckpt=ck)
    d = torch.load(ck, weights_only=True)                          # the checkpoint is weights-only loadable
    assert {"net", "opt", "torch_rng", "np_rng", "best", "epoch"} <= set(d)
    assert V.fit(c, seed=5, spec=FAST, ckpt=ck).sha256 == a.sha256   # and resumes to the same bytes
    torch.save({**d, "best": _Planted()}, ck)
    with pytest.raises(Exception, match="(?i)weights.only|unpickl|global"):
        V.fit(c, seed=5, spec=FAST, ckpt=ck)


@needs_torch
def test_the_fit_pauses_while_free_disk_is_below_15_gib(tmp_path):
    free = iter([10 * 2 ** 30, 12 * 2 ** 30] + [40 * 2 ** 30] * 100)
    slept: list[float] = []
    guard = V.DiskGuard(tmp_path, free_bytes=lambda p: next(free), sleep=slept.append, poll_s=60)
    assert V.MIN_FREE_GIB == 15
    V.fit(_corpus(), seed=5, spec=FAST, ckpt=tmp_path / "d.ckpt", disk=guard)
    assert slept == [60, 60] and guard.paused_s == 120
    busy = iter(["a ci_local run is in progress"] * 2 + [None] * 100)      # re-checked at every epoch (LOW 2)
    slept2: list[float] = []
    g2 = V.DiskGuard(tmp_path, free_bytes=lambda p: 40 * 2 ** 30, sleep=slept2.append, poll_s=30,
                     busy=lambda: next(busy))
    V.fit(_corpus(), seed=5, spec=FAST, disk=g2)
    assert slept2 == [30, 30]


def test_the_counts_cache_key_covers_the_member_set_years_and_tiers():
    k = V.counts_key(V.fold_cutoff(2014), ["XAUUSD", "EURUSD"], [2010, 2011], None)
    assert k == V.counts_key(V.fold_cutoff(2014), ["EURUSD", "XAUUSD"], [2011, 2010], None)
    assert k != V.counts_key(V.fold_cutoff(2014), ["XAUUSD", "GBPUSD"], [2010, 2011], None)     # same count
    assert k != V.counts_key(V.fold_cutoff(2014), ["XAUUSD", "EURUSD"], [2010, 2012], None)
    assert k != V.counts_key(V.fold_cutoff(2015), ["XAUUSD", "EURUSD"], [2010, 2011], None)


@needs_torch
def test_pretext_loss_in_and_out_and_the_embedding_of_three_views(minutes):
    c = _corpus()
    art = V.fit(c, seed=5, spec=FAST)
    loss = V.pretext_loss(art, c, np.arange(len(c)))
    assert loss is not None and loss > 0
    bb = _bars_by_tf(minutes)
    prep = {tf: V.prepare(b) for tf, b in bb.items()}
    dec = pd.Series(bb["15m"]["visible_at"].iloc[-30:].to_numpy())
    X, ok = V.view_inputs(prep, "15m", dec)
    z = V.embed_views(art, X)
    assert z.shape == (30, 24) and np.isfinite(z).all()


# ---------------------------------------------------------------------------------------------- PCA
def test_pca_is_label_free_standardised_signed_and_sha_pinned():
    rng = np.random.default_rng(0)
    Z = rng.normal(0, 1, (2000, 24)) @ rng.normal(0, 1, (24, 24))
    p = V.fit_pca(Z, encoder_sha256="e" * 64)
    assert p.n_components == 24 and p.n_fit == 2000
    pc = V.pca_transform(p, Z)
    np.testing.assert_allclose(pc.std(axis=0, ddof=1), 1.0, atol=1e-9)
    np.testing.assert_allclose(pc.mean(axis=0), 0.0, atol=1e-9)
    assert (np.diff(np.asarray(p.sd)) <= 0).all()
    q = V.load_pca(p.model_dump_json())
    assert q.sha256 == p.sha256
    bad = p.model_dump(mode="json")
    bad["mean"][0] += 1.0
    import json
    with pytest.raises(ValueError, match="sha"):
        V.load_pca(json.dumps(bad))
    comp = np.asarray(p.components)
    assert (comp[np.arange(24), np.abs(comp).argmax(axis=1)] > 0).all()   # the sign rule: largest loading positive


def test_the_inner_split_is_a_time_split_by_row_share_across_the_2006_2009_hole():
    c = _corpus()
    old = c.take(np.arange(20))
    shift = pd.Timestamp("2011-01-03", tz="UTC").value - pd.Timestamp("2004-06-01", tz="UTC").value
    old = V.Corpus(old.X5, old.tf_code, old.cell, old.decision_ns - shift, old.window_from_ns - shift)
    both = V.Corpus.concat([old, c])
    fit_ix, val_ix = V.inner_split(both)
    assert len(fit_ix) >= 0.7 * len(both) and len(val_ix) >= 0.1 * len(both)
    assert both.decision_ns[fit_ix].max() + pd.Timedelta(days=1).value <= both.decision_ns[val_ix].min()
    assert (both.window_from_ns[val_ix] >= both.decision_ns[fit_ix].max()).all()
    rep = V.split_report(both, val_ix)                    # quant ruling 2 on #556: range and count per tf reported
    assert rep["n"] == len(val_ix) and sum(rep["per_tf"].values()) == len(val_ix)
    assert set(rep["per_tf"]) <= {"1h", "4h"} and rep["decision_from"] <= rep["decision_to"]


def test_manifest_seeds_must_equal_the_spec_seeds(tmp_path):
    """Quant ruling 1 on #556: the card fixes the seeds (§11 ENC_SEEDS = seq1-v1's five); the manifest records them.
    v0 records all five, an OOF fold the first only; anything else raises on record, on load and on rebuild."""
    from goldbot.research import model_quality as MQ
    from goldbot.research import run_manifest as RM
    from tests.test_run_manifest import git_repo, manifest_fields

    seeds = list(V.SPEC.base.seeds)
    assert RM.CARD_SEEDS[V.SPEC_ID] == tuple(seeds) == tuple(S.SPEC.seeds)
    assert V.fold_seeds("v0") == seeds and V.fold_seeds("2014") == [seeds[0]]
    V.check_manifest_seeds(seeds, "v0")
    V.check_manifest_seeds([seeds[0]], "2015")
    for bad, fold in (([seeds[1]], "2014"), (seeds, "2014"), ([seeds[0]], "v0"), (seeds[::-1], "v0"),
                      (MQ.seed_list("seq1-emb-v2:v0"), "v0")):
        with pytest.raises(RM.ManifestError, match="seeds"):
            V.check_manifest_seeds(bad, fold)
    other = V.SPEC.model_copy(update={"base": V.SPEC.base.model_copy(update={"seeds": (1, 2, 3, 4, 5)})})
    with pytest.raises(RM.ManifestError):
        V.fold_seeds("v0", other)
    repo = git_repo(tmp_path / "repo")
    kw = {"spec_id": V.SPEC_ID, "manifest_key": "seq1-emb-v2:v0"}
    m = RM.record(**manifest_fields(**kw, seeds=None), root=tmp_path / "m", repo=repo)
    assert m.seeds == seeds                                               # the card's, not the key's
    f = RM.record(**manifest_fields(**kw, seeds=None, fold_keys=["oof-2014"]), root=tmp_path / "m", repo=repo)
    assert f.seeds == [seeds[0]]
    with pytest.raises(RM.ManifestError, match="seeds"):
        RM.record(**manifest_fields(**kw, seeds=MQ.seed_list("seq1-emb-v2:v0")), root=tmp_path / "m", repo=repo)
    with pytest.raises(ValueError, match="seeds"):
        RM.RunManifest.model_validate({**m.model_dump(mode="json"), "seeds": [seeds[0]]})
    forged = m.model_construct(**{**dict(m), "seeds": [seeds[1]]})
    with pytest.raises(RM.RebuildRefused, match="seeds"):
        RM.rebuild(forged, repo=repo, data_root=tmp_path)
