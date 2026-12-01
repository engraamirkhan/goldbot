"""rl-v1 serving contract (H-112, R201 slice B0; goldbot/research/rl_posterior.py) and aux migration 49 `rl_serving`.

Card rules (prereg-2026-11-30-rl-v1.md): "If any input of x, any draw, cost(x), gap, any Q or B's CVaR score is not
finite, the decision is skip, with propensity 0 for every take (logged `rl_gate:nonfinite`), and no explore draw is
taken. The argmax runs over finite values only; ties resolve to skip, then to the smallest f" (section 3); "Each
posterior carries the account id and its sha, and the engine refuses one that is not its own" (section 7a R1);
"`explore_u` reads only candidate_id and variant" (section 5)."""
from __future__ import annotations

import inspect
import json
import sqlite3
from pathlib import Path

import pandas as pd
import pytest

from goldbot.db.connection import Database
from goldbot.research import rl_posterior as P
from goldbot.research.rl_log import mu_of

NOW = pd.Timestamp("2026-12-01 21:15", tz="UTC")
AS_OF = pd.Timestamp("2026-12-01 21:00", tz="UTC")
LATER = NOW + pd.Timedelta(seconds=1)


def _db(tmp_path: Path) -> Database:
    return Database.open(tmp_path, "aux")


def _post(means: tuple[float, float, float] = (0.0, 0.0, 0.0), *, account: str = "icm-probe", variant: str = "A",
          var: float = 0.0, es: tuple[float, float, float] | None = None, as_of: pd.Timestamp = AS_OF) -> P.Posterior:
    """A one-arm posterior (intercept only): Q_a = mean_a - f cost + f gap; `var` 0 draws the mean exactly."""
    acts = tuple(P.ActionPosterior(f=f, mean=(m,), cov=((var,),), sigma2=1.0, es=None if es is None else es[i],
                                   n_rows=0, prior_rows=0.0)
                 for i, (f, m) in enumerate(zip((0.25, 0.5, 1.0), means, strict=True)))
    return P.Posterior(account_id=account, broker="icm", variant_id=variant, as_of_utc=as_of,  # type: ignore[arg-type]
                       columns=("arm:RBR15",), actions=acts)


def _cid_without_explore(variant: str = "A") -> str:
    """A candidate id whose explore draw is above the variant's floor (the decision is the Thompson one)."""
    return next(c for c in (f"c-{i}" for i in range(1000)) if P.explore_u(c, variant) >= P.EPSILON[variant])


# ------------------------------------------------------------------------------------------- non-finite guard (R9)
@pytest.mark.parametrize("case", ["x_nan", "cost_nan", "gap_inf", "q_overflow", "b_without_es"])
def test_rl_nonfinite_is_skip(case):
    """Any non-finite input, draw or score is a skip: p_TS(skip) 1, mu 1 on the skip (every take 0), gate
    rl_gate:nonfinite, and no explore draw is taken, even for a candidate whose explore_u is under the floor."""
    cid = next(c for c in (f"c-{i}" for i in range(1000)) if P.explore_u(c, "A") < P.EPSILON["A"])
    post, x, cost, gap, variant = _post((0.5, 0.5, 0.5)), [1.0], 0.0, 0.0, "A"
    if case == "x_nan":
        x = [float("nan")]
    elif case == "cost_nan":
        cost = float("nan")
    elif case == "gap_inf":
        gap = float("inf")
    elif case == "q_overflow":
        post, x = _post((1e308, 1e308, 1e308)), [10.0]
    else:
        built = _post((0.5, 0.5, 0.5), variant="B", es=(-0.3, -0.6, -1.2))      # B refuses construction without ES;
        post = built.model_copy(update={"actions": tuple(a.model_copy(update={"es": None})   # the guard still holds
                                                         for a in built.actions)})
        variant = "B"
        cid = next(c for c in (f"c-{i}" for i in range(1000)) if P.explore_u(c, "B") < P.EPSILON["B"])
    out = P.thompson(post, x, cost, gap, variant, cid)
    assert out.gate == "rl_gate:nonfinite"
    assert out.p_ts == (1.0, 0.0, 0.0, 0.0)
    assert out.f_a == 0.0 and out.f_ts == 0.0 and out.action == "skip"
    assert out.explore is False and out.mu == 1.0


def test_rl_masked_take_is_minus_infinity_not_a_nonfinite_skip():
    """Card T1: an infeasible take has Q = -inf at decision; the argmax runs over the finite values only."""
    out = P.thompson(_post((0.1, 0.3, 0.9)), [1.0], 0.0, 0.0, "A", _cid_without_explore(), masked=(1.0,))
    assert out.gate is None and out.f_ts == 0.5 and out.p_ts == (0.0, 0.0, 1.0, 0.0)


# ------------------------------------------------------------------------------------------- ties
def test_rl_ties_resolve_to_skip_then_smallest_f():
    cid = _cid_without_explore()
    skip_tie = P.thompson(_post((0.0, 0.0, -1.0)), [1.0], 0.0, 0.0, "A", cid)
    assert skip_tie.p_ts == (1.0, 0.0, 0.0, 0.0) and skip_tie.f_ts == 0.0
    take_tie = P.thompson(_post((0.3, 0.3, 0.1)), [1.0], 0.0, 0.0, "A", cid)
    assert take_tie.p_ts == (0.0, 1.0, 0.0, 0.0) and take_tie.f_ts == 0.25
    every_tie = P.thompson(_post((0.2, 0.2, 0.2)), [1.0], 0.0, 0.0, "A", cid)
    assert every_tie.f_ts == 0.25


def test_rl_action_value_is_draw_minus_f_cost_plus_f_gap_and_b_scores_its_cvar():
    """Q_a = theta_a x - f_a cost + f_a gap; B scores Q_a - eta (Q_a - ES_a)."""
    cid = _cid_without_explore("B")
    # A: Q = (0.3 - 0.25 c, 0.5 - 0.5 c, 0.6 - c) at c 0.2 -> (0.25, 0.4, 0.4): tie -> 0.5
    assert P.thompson(_post((0.3, 0.5, 0.6)), [1.0], 0.2, 0.0, "A", _cid_without_explore()).f_ts == 0.5
    # gap 0.2 cancels the cost: (0.3, 0.5, 0.6) -> 1
    assert P.thompson(_post((0.3, 0.5, 0.6)), [1.0], 0.2, 0.2, "A", _cid_without_explore()).f_ts == 1.0
    # B with ES (-0.3, -0.6, -1.2), eta 0.05: 0.95 Q + 0.05 ES = (0.27, 0.445, 0.51) -> 1; deep tail flips it to 0.5
    assert P.thompson(_post((0.3, 0.5, 0.6), variant="B", es=(-0.3, -0.6, -1.2)), [1.0], 0.0, 0.0, "B", cid).f_ts == 1.0
    assert P.thompson(_post((0.3, 0.5, 0.6), variant="B", es=(-0.3, -0.6, -3.0)), [1.0], 0.0, 0.0, "B", cid).f_ts == 0.5


def test_rl_propensity_is_the_logged_p_ts_with_the_epsilon_floor_and_256_seeded_draws_reproduce():
    post = _post((0.0, 0.05, 0.0), var=0.01)
    cid = _cid_without_explore()
    a, b = P.thompson(post, [1.0], 0.0, 0.0, "A", cid), P.thompson(post, [1.0], 0.0, 0.0, "A", cid)
    assert a == b                                               # deterministic from (candidate, variant, sha)
    assert abs(sum(a.p_ts) - 1.0) < 1e-12 and all(abs(p * P.TS_DRAWS - round(p * P.TS_DRAWS)) < 1e-9 for p in a.p_ts)
    assert 0.0 < a.p_ts[0] < 1.0                                # a real distribution, not a point
    assert a.mu == pytest.approx(mu_of(a.f_a, a.p_ts, P.EPSILON["A"]))
    other = P.thompson(_post((0.0, 0.05, 0.0), var=0.01, as_of=AS_OF + pd.Timedelta(days=1)), [1.0], 0.0, 0.0, "A",
                       cid)
    assert other.posterior_sha != a.posterior_sha               # another posterior seeds other draws


def test_rl_explore_draw_is_uniform_over_the_take_sizes_and_logs_mu_with_the_floor():
    cids = [c for c in (f"e-{i}" for i in range(4000)) if P.explore_u(c, "C") < P.EPSILON["C"]]
    outs = [P.thompson(_post((-1.0, -1.0, -1.0), variant="C"), [1.0], 0.0, 0.0, "C", c) for c in cids]
    assert all(o.explore and o.f_ts == 0.0 and o.action == "take" for o in outs)
    sizes = pd.Series([o.f_a for o in outs]).value_counts(normalize=True)
    assert set(sizes.index) == {0.25, 0.5, 1.0} and (sizes - 1 / 3).abs().max() < 0.06
    assert all(o.mu == pytest.approx(P.EPSILON["C"] / 3) for o in outs)


def test_rl_explore_u_reads_only_candidate_and_variant():
    """Card section 5: `explore_u` reads only candidate_id and variant, so no posterior, input or outcome moves it."""
    assert list(inspect.signature(P.explore_u).parameters) == ["candidate_id", "variant"]
    cid = "cand-1"
    u = P.explore_u(cid, "A")
    assert 0.0 <= u < 1.0 and u == P.explore_u(cid, "A") and u != P.explore_u(cid, "B")
    outs = {P.thompson(_post(m, var=v), [x], c, 0.0, "A", cid).explore_u
            for m, v, x, c in (((0.0, 0.0, 0.0), 0.0, 1.0, 0.0), ((1.0, -1.0, 2.0), 0.5, 3.0, 0.1))}
    assert outs == {u}
    free = set(P.explore_u.__code__.co_names) - {"hashlib", "sha256", "encode", "hexdigest", "int", "float"}
    assert free <= {"_EXPLORE_TAG", "_UNIT"}, free


# ------------------------------------------------------------------------------------------- the served posterior
def test_rl_posterior_account_bound(tmp_path):
    """R1: a posterior is served only to the account it names, on its row and in its body."""
    db = _db(tmp_path)
    mine = _post((0.1, 0.2, 0.3), account="icm-probe")
    sha = P.publish(db, mine, preserve_ok=True, parent_sha=None, now=NOW)
    got = P.read_served(db, "icm-probe", "A", now=NOW)
    assert got == mine and got is not None and got.sha == sha
    assert P.read_served(db, "icm-demo", "A", now=NOW) is None              # not icm-demo's
    assert P.read_served(db, "icm-probe", "B", now=NOW) is None             # not variant B's
    # a row filed under icm-demo whose body names icm-probe is refused
    body = mine.body()
    with db.write() as conn:
        conn.execute("INSERT INTO rl_posteriors VALUES ('icm-demo', 'icm', 'A', ?, NULL, ?, ?, 1)",
                     (P.posterior_sha(body), body, int(NOW.value) + 1))
    assert P.read_served(db, "icm-demo", "A", now=LATER) is None


def test_rl_corrupt_posterior_body_not_served(tmp_path):
    db = _db(tmp_path)
    post = _post((0.1, 0.2, 0.3))
    good = P.publish(db, post, preserve_ok=True, parent_sha=None, now=NOW)
    tampered = post.body().replace("0.2", "0.9")
    junk = "{not json"
    with db.write() as conn:      # a newer row whose body no longer matches its sha, then one that is not a posterior
        conn.execute("INSERT INTO rl_posteriors VALUES ('icm-probe', 'icm', 'A', ?, ?, ?, ?, 1)",
                     ("f" * 64, good, tampered, int(NOW.value) + 1))
    assert P.read_served(db, "icm-probe", "A", now=NOW) == post                # before it was written
    assert P.read_served(db, "icm-probe", "A", now=LATER) is None
    with db.write() as conn:
        conn.execute("INSERT INTO rl_posteriors VALUES ('icm-probe', 'icm', 'A', ?, ?, ?, ?, 1)",
                     (P.posterior_sha(junk), good, junk, int(NOW.value) + 2))
    assert P.read_served(db, "icm-probe", "A", now=LATER) is None


def test_rl_served_posterior_is_the_latest_that_passed_the_preserve_check_and_is_stale_after_49_hours(tmp_path):
    db = _db(tmp_path)
    parent = _post((0.1, 0.2, 0.3))
    psha = P.publish(db, parent, preserve_ok=True, parent_sha=None, now=NOW)
    child = _post((0.4, 0.5, 0.6), as_of=AS_OF + pd.Timedelta(days=1))
    P.publish(db, child, preserve_ok=False, parent_sha=psha, now=NOW + pd.Timedelta(days=1))
    assert P.read_served(db, "icm-probe", "A", now=NOW + pd.Timedelta(days=1)) == parent      # the parent stays
    assert P.read_served(db, "icm-probe", "A", now=NOW + pd.Timedelta(hours=49)) == parent
    assert P.read_served(db, "icm-probe", "A", now=NOW + pd.Timedelta(hours=49, seconds=1)) is None


def test_rl_posterior_store_unreadable_serves_nothing(tmp_path):
    db = _db(tmp_path)
    P.publish(db, _post(), preserve_ok=True, parent_sha=None, now=NOW)
    with db.connection() as conn:
        conn.execute("DROP TRIGGER rl_posteriors_no_delete")
        conn.execute("DROP TABLE rl_posteriors")
    assert P.read_served(db, "icm-probe", "A", now=NOW) is None


def test_rl_kill_latch_absent_is_not_killed_and_unreadable_store_is_killed(tmp_path):
    """Card section 9: a latched kill holds per (account, variant); no latch row is not killed; a store that cannot be
    read counts as a kill."""
    db = _db(tmp_path)
    assert P.killed(db, "icm-probe", "A") is False
    with db.write() as conn:
        conn.execute("INSERT INTO rl_kill_latch VALUES ('icm-probe', 'A', 'KR2', ?, '{}')", (int(NOW.value),))
    assert P.killed(db, "icm-probe", "A") is True and P.killed(db, "icm-demo", "A") is False
    with db.connection() as conn:
        conn.execute("DROP TRIGGER rl_kill_latch_no_delete")
        conn.execute("DROP TABLE rl_kill_latch")
    assert P.killed(db, "icm-demo", "B") is True


def test_rl_posterior_refuses_more_than_14_inputs_and_non_finite_parameters():
    with pytest.raises(ValueError):
        P.Posterior(account_id="a", broker="icm", variant_id="A", as_of_utc=AS_OF,
                    columns=tuple(f"arm:{i}" for i in range(15)),
                    actions=tuple(P.ActionPosterior(f=f, mean=(0.0,) * 15, cov=((0.0,) * 15,) * 15, sigma2=1.0,
                                                    n_rows=0, prior_rows=0.0) for f in (0.25, 0.5, 1.0)))
    with pytest.raises(ValueError):
        P.ActionPosterior(f=0.25, mean=(float("nan"),), cov=((0.0,),), sigma2=1.0, n_rows=0, prior_rows=0.0)


# ------------------------------------------------------------------------------------------- migration 49
@pytest.mark.parametrize("table,row", [
    ("rl_posteriors", ("icm-probe", "icm", "A", "a" * 64, None, json.dumps({}), 1, 1)),
    ("rl_kill_latch", ("icm-probe", "A", "KR1", 1, "{}")),
    ("rl_breaker_trips", ("icm-probe", "A", 1, "a" * 64)),
])
def test_rl_serving_tables_are_append_only(tmp_path, table, row):
    db = _db(tmp_path)
    with db.write() as conn:
        conn.execute(f"INSERT INTO {table} VALUES ({', '.join('?' * len(row))})", row)
    with db.connection() as conn:
        col = conn.execute(f"SELECT name FROM pragma_table_info('{table}')").fetchone()[0]
        for sql in (f"UPDATE {table} SET {col} = {col}", f"DELETE FROM {table}"):
            with pytest.raises(sqlite3.DatabaseError, match="append-only"):
                conn.execute(sql)


def test_rl_kill_latch_holds_one_row_per_account_variant_and_rule(tmp_path):
    db = _db(tmp_path)
    with db.write() as conn:
        conn.execute("INSERT INTO rl_kill_latch VALUES ('icm-probe', 'A', 'KR1', 1, '{}')")
    with pytest.raises(sqlite3.IntegrityError), db.write() as conn:
        conn.execute("INSERT INTO rl_kill_latch VALUES ('icm-probe', 'A', 'KR1', 2, '{}')")
