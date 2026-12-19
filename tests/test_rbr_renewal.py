"""The RBR* replay-only `end_utc` renewal (prereg-amendment-2026-12-01-rbr-end-utc-renewal.md; 0 K, outcome-blind).

Rule: "every hashed field except `params.end_utc` (rule, timeframe, every other param, max_open) is byte-identical, the
row keeps its id, and its config_hash is recomputed. RBR15, RBR1H, RBR4H, RBRC15, RBRC1H, RBRC4H and RBR15RL set
`end_utc: "2027-06-30T22:00:00Z"` ... in one commit (RBR15RL's body must equal RBR15's: `exit_policy.check_families`)."
The two hash-derived keys: RBR15RL's learning `k_id` is re-derived from the new hash; its `learning.until` (run policy,
unhashed, at most 45 days ahead) is renewed separately."""
from __future__ import annotations

from pathlib import Path

import pandas as pd

from goldbot.engine import arm_snapshot, exit_policy, exploration
from goldbot.ops import accounts as acc_mod
from goldbot.research import arms

# config/accounts.yaml before the 2026-12-19 focus de-registration (tests/pre_focus.py): the arms these tests
# read left the live file; the record keeps their mechanisms covered until removal waves W2/W3 delete them
from tests.pre_focus import PRE_FOCUS_ACCOUNTS

OLD_END, NEW_END = "2026-12-31T22:00:00Z", "2027-06-30T22:00:00Z"
# each row's frozen hash on origin/main before the renewal (the amendment's registry check names these seven)
OLD_HASH = {"RBR15": "9881bb8a197f047a", "RBR1H": "ffb5ce616cf45374", "RBR4H": "5545f66c7894ee01",
            "RBRC15": "cad9abbc5ec75d9e", "RBRC1H": "ac8697399a617af8", "RBRC4H": "8680874ff968cdaa",
            "RBR15RL": "e32ff29e10195788"}
# the unhashed run policy each row had before the renewal: (status, role, control_mode, forward_only)
# (RBR15's control_mode is replay_only since the 2026-12-07 research-director ruling RBR15-WAIVER-HARM-WATCH: STOP, a
# later unhashed policy change: "An earlier stop is a status or control_mode change, never another end_utc edit")
OLD_POLICY = {"RBR15": ("run", "strategy", "replay_only", True), "RBR1H": ("run", "strategy", "replay_only", True),
              "RBR4H": ("run", "strategy", "replay_only", True), "RBRC15": ("run", "control", "replay_only", True),
              "RBRC1H": ("run", "control", "replay_only", True), "RBRC4H": ("run", "control", "replay_only", True),
              "RBR15RL": ("run", "learning", "broker", True)}
OLD_K_ID = "cca75a93a0b5"
OLD_LEARNING = {"prereg": "docs/research/prereg-2026-11-30-rl-v1.md", "control": "RBRC15", "loss_cap_gbp": 130.0,
                "since": "2026-12-01"}


def _rows() -> dict[str, arms.Arm]:
    return {a.id: a for a in arms.load_arms(exploration.SPEC_PATH, check_hash=True)}


def _before(row: arms.Arm) -> arms.Arm:
    """The row as it was before the renewal: the old end_utc and its old frozen hash."""
    return row.model_copy(update={"params": {**row.params, "end_utc": OLD_END}, "config_hash": OLD_HASH[row.id]})


def test_rbr_renewal_changes_only_end_utc(tmp_path: Path) -> None:
    rows = _rows()
    for arm_id, old_hash in OLD_HASH.items():
        row = rows[arm_id]
        assert row.params["end_utc"] == NEW_END, arm_id
        # every other hashed field is byte-identical: the old end_utc gives back the old frozen hash exactly
        assert arms.arm_hash(_before(row)) == old_hash, arm_id
        assert row.config_hash == arms.arm_hash(row) != old_hash, arm_id
        assert (row.status, row.role, row.control_mode, row.forward_only) == OLD_POLICY[arm_id], arm_id

    # RBR15RL: the k_id is re-derived from the new hash (the old one was derived from the old hash), until renewed
    rl = rows["RBR15RL"]
    assert rl.learning is not None
    assert arms.learning_k_id("RBR15RL", OLD_HASH["RBR15RL"], rl.learning["prereg"]) == OLD_K_ID
    assert rl.learning["k_id"] == arms.learning_k_id("RBR15RL", arms.arm_hash(rl), rl.learning["prereg"]) != OLD_K_ID
    assert {k: rl.learning[k] for k in OLD_LEARNING} == OLD_LEARNING
    until, since = pd.Timestamp(rl.learning["until"]), pd.Timestamp(rl.learning["since"])
    assert pd.Timestamp("2026-12-31") < until and until - since <= pd.Timedelta(days=arms.LEARNING_MAX_DAYS)

    # RBR15RL's body is still RBR15's byte for byte, and the family loads on icm-probe (check_families at load)
    base = rows["RBR15"]
    assert (rl.rule, rl.timeframe, rl.params, rl.max_open) == (base.rule, base.timeframe, base.params, base.max_open)
    accs = acc_mod.load_accounts(PRE_FOCUS_ACCOUNTS, logins=False)
    cfg = exploration.config_for(accs["icm-probe"])
    assert cfg is not None and {"RBR15", "RBR15RL"} <= {a.arm_id for a in cfg.arms}
    exit_policy.check_families(cfg.arms, cfg.base_specs)

    # R136: the last good rows are keyed by arm id, so the renewed row replaces the old one under the same id; the
    # arm stays configured (no drop, no INVALID_RULE refusal) and its open positions keep every exit
    snap = tmp_path / "state"
    arm_snapshot.remember(snap, (_before(rows[a]) for a in OLD_HASH))
    cfg = exploration.config_for(accs["icm-probe"], state_dir=snap)
    assert cfg is not None and {"RBR15", "RBR15RL"} <= {a.arm_id for a in cfg.arms}
    assert not {"RBR15", "RBR15RL"} & set(cfg.dropped) and not {"RBR15", "RBR15RL"} & set(cfg.invalid)
    refused = exploration.entry_refused(cfg)
    assert not any(refused.get(a, "").startswith(arm_snapshot.INVALID_RULE) for a in ("RBR15", "RBR15RL"))
    last = arm_snapshot.recall(snap) or {}
    for arm_id in OLD_HASH:
        assert last[arm_id].config_hash == rows[arm_id].config_hash, arm_id
