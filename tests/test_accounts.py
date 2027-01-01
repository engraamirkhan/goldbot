import json
import os
import stat
from pathlib import Path
from typing import Any

import pytest

from goldbot.ops import accounts as acc_mod
from tests.live_prereqs import write_prereqs
from tests.pre_focus import PRE_FOCUS_ACCOUNTS  # config/accounts.yaml before the 2026-12-19 focus


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    # redirect registry, phase file and secret fallback to tmp; disable keyring so the file fallback is used
    cfg = tmp_path / "accounts.yaml"
    cfg.write_text((acc_mod.ACCOUNTS_FILE).read_text())
    monkeypatch.setattr(acc_mod, "ACCOUNTS_FILE", cfg)
    monkeypatch.setattr(acc_mod, "PHASE_FILE", tmp_path / "phase_state.json")
    monkeypatch.setattr(acc_mod, "ROOT", tmp_path)
    monkeypatch.setattr(acc_mod, "keyring", None)
    monkeypatch.setattr(acc_mod, "_PLATFORM", "linux")                       # headless Linux CI: the one place a file may stand in
    monkeypatch.setenv("GOLDBOT_ALLOW_PLAINTEXT", "1")
    acc_mod.register_prompter(lambda msg, secret: "pw-from-owner" if secret else "12345")
    yield cfg
    acc_mod.register_prompter(None)


def test_registry_demo_first_and_live_locked(isolated):
    accs = acc_mod.load_accounts(isolated)
    assert {a.mode for a in accs.values() if a.enabled} == {"demo"}
    assert all(not a.is_live for a in acc_mod.enabled_accounts())
    assert not acc_mod.unlock_live("icm-live", "ENABLE LIVE icm-live", isolated)   # gate not passed


def test_prompt_stores_and_reuses_credential(isolated):
    acc = acc_mod.ensure_login(acc_mod.load_accounts(isolated)["icm-demo"])
    assert acc.login == 12345
    pw = acc_mod.account_password(acc)
    assert pw == "pw-from-owner"
    acc_mod.register_prompter(lambda m, s: (_ for _ in ()).throw(AssertionError("should not prompt twice")))
    assert acc_mod.account_password(acc) == "pw-from-owner"
    # never written to the yaml: neither the password nor the login (the repo is public)
    assert "pw-from-owner" not in isolated.read_text() and "12345" not in isolated.read_text()
    assert acc_mod.get_secret("mt5-login-icm-demo") == "12345"
    assert acc_mod.load_accounts(isolated)["icm-demo"].login == 12345      # read back from the keyring


def test_an_account_name_that_looks_like_a_login_fails_at_load(isolated, monkeypatch):
    """Account names reach the owner's dashboard, Telegram /status and the digest: a name carrying 5+ digits (an MT5
    login) is refused when config/accounts.yaml is loaded (the displays also cut such runs, as a backstop)."""
    import yaml
    raw = yaml.safe_load(isolated.read_text())
    raw["accounts"]["icm-demo-51234567"] = raw["accounts"].pop("icm-demo")
    isolated.write_text(yaml.safe_dump(raw))
    looked_up: list[str] = []
    real_get = acc_mod.get_secret

    def spy(key: str) -> str | None:
        looked_up.append(key)
        return real_get(key)
    monkeypatch.setattr(acc_mod, "get_secret", spy)
    with pytest.raises(ValueError, match="5 or more digits") as excinfo:
        acc_mod.load_accounts(isolated)
    # security review: the error never echoes the name, and the keyring is not asked for its login
    assert "51234567" not in str(excinfo.value) and "17 characters" in str(excinfo.value)
    assert not any("51234567" in k for k in looked_up)
    # backstop: building the record directly fails without the input in the error either
    with pytest.raises(ValueError) as direct:
        acc_mod.Account(account_id="icm-demo-51234567", broker="icm", mode="demo", server="s", login=None,
                        terminal_path="t", server_tz="Europe/Athens", symbol="XAUUSD", magic_base=1, enabled=True)
    assert "51234567" not in str(direct.value)
    for ok in ("icm-demo", "icm-live", "ftmo-2026"):
        assert acc_mod.ACCOUNT_ID_LOGIN.search(ok) is None


def test_the_committed_registry_holds_no_login_numbers():
    import yaml
    raw = yaml.safe_load(acc_mod.ACCOUNTS_FILE.read_text())
    assert all(a.get("login") is None for a in raw["accounts"].values())


def test_live_unlock_requires_gate_and_phrase(isolated, tmp_path, monkeypatch):
    write_prereqs(tmp_path)
    monkeypatch.setattr(acc_mod, "gate_unmet", lambda gate: [])     # met on the evidence: tests/test_gate_lost_record.py
    acc_mod.PHASE_FILE.write_text(json.dumps({"phase": 3, "gates_passed": ["backtest_to_paper", "paper_to_tiny_live"]}))
    assert not acc_mod.unlock_live("icm-live", "yes please", isolated)
    assert acc_mod.unlock_live("icm-live", "ENABLE LIVE icm-live", isolated)
    assert any(a.is_live for a in acc_mod.enabled_accounts())


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_secret_and_user_files_are_never_readable_by_others(isolated, tmp_path, monkeypatch):
    from goldbot.api.auth import AuthStore

    def chmod_fails(self, mode, **kw):              # e.g. a filesystem that ignores chmod: must not leave 0644
        raise OSError("chmod not supported")
    monkeypatch.setattr(Path, "chmod", chmod_fails)
    old = os.umask(0o022)
    try:
        acc_mod.set_secret("mt5-icm-demo", "pw1")
        acc_mod.set_secret("telegram-bot-token", "tok")
        store = AuthStore(tmp_path / "auth", owner_email="o@x.io")
        store.bootstrap_owner(store.setup_code or "", "o@x.io", "a long password here")
    finally:
        os.umask(old)
    db_files = [p for p in (tmp_path / "auth").iterdir() if p.name.startswith("aux.db")]   # aux.db and its -wal/-shm
    assert tmp_path / "auth" / "aux.db" in db_files
    for f in (tmp_path / "state" / ".secrets.json", *db_files):
        assert stat.S_IMODE(f.stat().st_mode) & 0o077 == 0, f
    assert json.loads((tmp_path / "state" / ".secrets.json").read_text()) == {"mt5-icm-demo": "pw1", "telegram-bot-token": "tok"}
    assert not [p for p in (tmp_path / "state").iterdir() if p.name not in (".secrets.json", ".secrets.lock")]     # no temp files left behind


class _FakeKeyring:
    """A working backend in a dict (class name outside the `fail` module, like macOS/Windows backends)."""
    def __init__(self): self.d = {}
    def set_password(self, svc, k, v): self.d[k] = v
    def get_password(self, svc, k): return self.d.get(k)
    def get_keyring(self): return type("Keyring", (), {"__module__": "keyring.backends.macOS"})()


def test_set_secret_refuses_plaintext_without_the_opt_in(isolated, monkeypatch, tmp_path):
    monkeypatch.delenv("GOLDBOT_ALLOW_PLAINTEXT")
    monkeypatch.delenv("PYTHON_KEYRING_BACKEND", raising=False)     # the deliberate fail-backend is also an opt-in (CI sets it)
    with pytest.raises(RuntimeError, match="GOLDBOT_ALLOW_PLAINTEXT"):
        acc_mod.set_secret("k", "v")
    assert not (tmp_path / "state" / ".secrets.json").exists()


@pytest.mark.parametrize("platform", ["darwin", "win32"])
def test_set_secret_never_falls_back_to_a_file_on_macos_or_windows(isolated, monkeypatch, tmp_path, platform):
    monkeypatch.setattr(acc_mod, "_PLATFORM", platform)             # opt-in is still set by the fixture
    with pytest.raises(RuntimeError, match="keyring"):
        acc_mod.set_secret("k", "v")
    assert not (tmp_path / "state" / ".secrets.json").exists()


def test_wine_on_a_linux_host_uses_the_linux_rule(isolated, monkeypatch, tmp_path):
    """The MT5 boxes run Windows Python under Wine (sys.platform win32, no keyring): with the opt-in it stores to the
    file (found bringing up the icm-probe box 2026-10-19); real Windows stays refused (the test above)."""
    monkeypatch.setattr(acc_mod, "_PLATFORM", "win32")
    monkeypatch.setattr(acc_mod, "_under_wine", lambda: True)
    acc_mod.set_secret("k", "v")
    assert (tmp_path / "state" / ".secrets.json").exists() and acc_mod.get_secret("k") == "v"
    monkeypatch.delenv("GOLDBOT_ALLOW_PLAINTEXT")
    monkeypatch.delenv("PYTHON_KEYRING_BACKEND", raising=False)
    with pytest.raises(RuntimeError, match="GOLDBOT_ALLOW_PLAINTEXT"):
        acc_mod.set_secret("k2", "v")                               # Wine without the opt-in: refused, as on Linux


def test_under_wine_is_false_off_windows_and_when_unprovable(monkeypatch):
    monkeypatch.setattr(acc_mod, "_PLATFORM", "linux")
    assert acc_mod._under_wine() is False
    monkeypatch.setattr(acc_mod, "_PLATFORM", "win32")              # no ctypes.WinDLL here: not provable -> real Windows
    assert acc_mod._under_wine() is False


def test_set_command_says_which_store_it_used(isolated, capsys):
    assert acc_mod.main(["set", "some-key"]) == 0
    assert "state/.secrets.json" in capsys.readouterr().out.replace("\\", "/")


def test_set_command_says_keyring_when_the_keyring_took_it(isolated, monkeypatch, capsys):
    monkeypatch.setattr(acc_mod, "keyring", _FakeKeyring())
    assert acc_mod.main(["set", "some-key"]) == 0
    assert "in the OS keyring" in capsys.readouterr().out


def test_get_secret_reads_an_existing_fallback_file_silently(isolated, monkeypatch, tmp_path, capsys):
    f = tmp_path / "state" / ".secrets.json"
    f.parent.mkdir()
    f.write_text(json.dumps({"old": "v"}))
    monkeypatch.setattr(acc_mod, "_PLATFORM", "darwin")
    assert acc_mod.get_secret("old") == "v"
    assert capsys.readouterr().err == ""                           # a service reads all day: no journal noise


def test_existing_fallback_file_moves_into_the_keyring_and_is_deleted(isolated, monkeypatch, tmp_path, capsys):
    f = tmp_path / "state" / ".secrets.json"
    f.parent.mkdir()
    f.write_text(json.dumps({"a": "secret-a", "b": "secret-b"}))
    kr = _FakeKeyring()
    monkeypatch.setattr(acc_mod, "keyring", kr)
    monkeypatch.setattr(acc_mod.sys.stdin, "isatty", lambda: True, raising=False)
    assert acc_mod.get_secret("a") == "secret-a"
    assert kr.d == {"a": "secret-a", "b": "secret-b"}
    assert not f.exists()                                           # emptied, so removed
    out = capsys.readouterr()
    assert "secret-a" not in out.out + out.err                      # values are never printed


def test_a_keyring_that_fails_a_write_keeps_the_fallback_key(isolated, monkeypatch, tmp_path):
    f = tmp_path / "state" / ".secrets.json"
    f.parent.mkdir()
    f.write_text(json.dumps({"a": "x", "b": "y"}))
    kr = _FakeKeyring()
    real = kr.set_password
    def flaky(s, k, v):
        if k != "a":
            raise OSError("locked")
        real(s, k, v)
    monkeypatch.setattr(kr, "set_password", flaky)
    monkeypatch.setattr(acc_mod, "keyring", kr)
    acc_mod.migrate_fallback()
    assert json.loads(f.read_text()) == {"b": "y"}


def test_secret_store_reports_keyring_for_a_failing_backend_as_file(isolated, monkeypatch):
    class Fail(_FakeKeyring):
        def get_keyring(self): return type("Keyring", (), {"__module__": "keyring.backends.fail"})()
    monkeypatch.setattr(acc_mod, "keyring", Fail())
    assert acc_mod.secret_store() == "file"


def test_a_service_without_a_terminal_does_not_migrate_the_file(isolated, monkeypatch, tmp_path):
    f = tmp_path / "state" / ".secrets.json"
    f.parent.mkdir()
    f.write_text(json.dumps({"a": "x"}))
    monkeypatch.setattr(acc_mod, "keyring", _FakeKeyring())
    monkeypatch.setattr(acc_mod.sys.stdin, "isatty", lambda: False, raising=False)
    assert acc_mod.get_secret("a") == "x"
    assert f.exists()


def test_brain_path_fail_backend_with_opt_in_stores_and_reads_without_noise(isolated, monkeypatch, tmp_path, capsys):
    class Fail(_FakeKeyring):
        def get_keyring(self): return type("Keyring", (), {"__module__": "keyring.backends.fail"})()
        def get_password(self, *a): raise RuntimeError("no backend")
        def set_password(self, *a): raise RuntimeError("no backend")
    monkeypatch.setattr(acc_mod, "keyring", Fail())
    assert acc_mod.set_secret("k", "v") == "file"
    for _ in range(3):
        assert acc_mod.get_secret("k") == "v"
    assert acc_mod.main(["set", "k2"]) == 0
    assert "k2" in json.loads((tmp_path / "state" / ".secrets.json").read_text())
    assert capsys.readouterr().err == ""


def test_an_explicit_fail_keyring_backend_on_linux_counts_as_the_opt_in(isolated, monkeypatch):
    monkeypatch.delenv("GOLDBOT_ALLOW_PLAINTEXT")
    monkeypatch.setenv("PYTHON_KEYRING_BACKEND", "keyring.backends.fail.Keyring")
    assert acc_mod.set_secret("k", "v") == "file"
    monkeypatch.setattr(acc_mod, "_PLATFORM", "darwin")
    with pytest.raises(RuntimeError):
        acc_mod.set_secret("k2", "v")                               # never on macOS


# ---------------------------------------------------------------- set --stdin / export (secrets copied by pipe)
class _Pipe:
    """A stdin/stdout stand-in: a pipe unless `tty`."""

    def __init__(self, text: str = "", tty: bool = False):
        import io
        self._buf, self._tty = io.StringIO(text), tty

    def isatty(self) -> bool:
        return self._tty

    def read(self, n: int = -1) -> str:
        return self._buf.read(n)

    def write(self, s: str) -> int:
        return self._buf.write(s)

    def flush(self) -> None:
        pass

    def getvalue(self) -> str:
        return self._buf.getvalue()


def test_set_stdin_stores_the_piped_value_without_a_prompt_or_echo(isolated, monkeypatch, capsys):
    acc_mod.register_prompter(lambda m, s: (_ for _ in ()).throw(AssertionError("--stdin must not prompt")))
    monkeypatch.setattr(acc_mod.sys, "stdin", _Pipe("v2:cookie-value-xyz\n"))
    assert acc_mod.main(["set", "tradingview-sessionid", "--stdin"]) == 0
    assert acc_mod.get_secret("tradingview-sessionid") == "v2:cookie-value-xyz"
    out = capsys.readouterr()
    assert "cookie-value-xyz" not in out.out + out.err


@pytest.mark.parametrize("text,tty", [("", False), ("   \n", False), ("a\nb\n", False), ("x" * 9000, False),
                                      ("v", True)])
def test_set_stdin_refuses_empty_multiline_oversized_or_a_terminal_and_stores_nothing(isolated, monkeypatch, capsys,
                                                                                       text, tty):
    monkeypatch.setattr(acc_mod.sys, "stdin", _Pipe(text, tty=tty))
    assert acc_mod.main(["set", "k-stdin", "--stdin"]) == 1
    assert acc_mod.get_secret("k-stdin") is None
    out = capsys.readouterr()
    assert "refused" in out.err and (not text.strip() or text.strip()[:20] not in out.out + out.err)


def _export_through_a_real_pipe(monkeypatch, key: str) -> tuple[int, str]:
    r, w = os.pipe()
    with os.fdopen(w, "w") as wf, monkeypatch.context() as m:
        m.setattr(acc_mod.sys, "stdout", wf)
        rc = acc_mod.main(["export", key])
    with os.fdopen(r) as rf:
        return rc, rf.read()


def test_export_writes_the_secret_only_to_a_pipe(isolated, monkeypatch):
    acc_mod.set_secret("tradingview-sessionid-sign", "v2:SIGN-abc")
    assert _export_through_a_real_pipe(monkeypatch, "tradingview-sessionid-sign") == (0, "v2:SIGN-abc")
    assert _export_through_a_real_pipe(monkeypatch, "not-stored") == (1, "")


def test_export_refuses_a_terminal_a_regular_file_and_a_stream_without_a_descriptor(isolated, monkeypatch, tmp_path):
    acc_mod.set_secret("k-exp", "v2:SIGN-abc")
    term = _Pipe(tty=True)                                   # no file descriptor at all
    monkeypatch.setattr(acc_mod.sys, "stdout", term)
    assert acc_mod.main(["export", "k-exp"]) == 1 and term.getvalue() == ""
    f = tmp_path / "out.txt"                                 # `export k > file`
    with open(f, "w") as fh, monkeypatch.context() as m:
        m.setattr(acc_mod.sys, "stdout", fh)
        assert acc_mod.main(["export", "k-exp"]) == 1
    assert f.read_text() == ""
    assert not acc_mod._is_pipe(term)


def test_export_piped_into_set_stdin_round_trips(isolated, monkeypatch):
    acc_mod.set_secret("src", "token-123")
    rc, value = _export_through_a_real_pipe(monkeypatch, "src")
    assert rc == 0
    monkeypatch.setattr(acc_mod.sys, "stdin", _Pipe(value))
    assert acc_mod.main(["set", "dst", "--stdin"]) == 0
    assert acc_mod.get_secret("dst") == "token-123"



# ---------------------------------------------------------------------------------------------- rl-v1 (R201 slice A)
def test_rl_policy_refused_off_probe_only():
    """rl-v1 7a R1: "`rl_policy` is refused at load unless the account is `mode: demo` and `probe_only`"."""
    from pydantic import ValidationError
    base: dict[str, Any] = dict(account_id="x", broker="icm", server="s", login=None, terminal_path="t",
                                server_tz="UTC", symbol="XAUUSD", magic_base=1, enabled=True)
    rl = acc_mod.RlPolicy(variant="A")
    with pytest.raises(ValidationError, match="probe_only"):
        acc_mod.Account(**base, mode="demo", rl_policy=rl)
    with pytest.raises(ValidationError, match="demo accounts only"):
        acc_mod.Account(**base, mode="live", rl_policy=rl)


def test_rl_variant_unique_per_account():
    """rl-v1 section 4 (quant rev 2 T2): load refuses two accounts serving the same `rl_policy.variant`."""
    rl = acc_mod.RlPolicy(variant="A")
    base: dict[str, Any] = dict(broker="icm", server="s", login=None, terminal_path="t", server_tz="UTC", symbol="XAUUSD",
                magic_base=1, enabled=True, mode="demo")
    a = acc_mod.Account(account_id="a", **base).model_copy(update={"probe_only": True, "rl_policy": rl})
    b = acc_mod.Account(account_id="b", **base).model_copy(update={"probe_only": True, "rl_policy": rl})
    with pytest.raises(ValueError, match="variant A is served by more than one account"):
        acc_mod.rl_variants_unique([a, b])
    acc_mod.rl_variants_unique([a, b.model_copy(update={"rl_policy": acc_mod.RlPolicy(variant="B")})])
    acc_mod.rl_variants_unique([a, b.model_copy(update={"rl_policy": None})])
    # and load_accounts calls it: the repo's file serves no variant twice
    acc_mod.rl_variants_unique(acc_mod.load_accounts(logins=False).values())


# ------------------------------------------------------- rl-v1 account amendments 2026-12-01 (trading-safety R3, V1, V2)
VANTAGE_SEVEN = ("RBR15", "Z3D", "Z5P", "Z9D", "Z10D", "S1A", "S1B")


def _cohort(*arms: str) -> acc_mod.LearningCohort:
    return acc_mod.LearningCohort(prereg="docs/research/prereg-amendment-2026-12-01-vantage-learning-cohort.md",
                                  arms=arms, since="2026-12-02", until="2027-01-15", arm_loss_cap_gbp=15.0,
                                  week_loss_cap_gbp=30.0, max_per_day=12, max_per_hour=3)


def explorer(account_id: str, broker: str, arms: tuple[str, ...], *, cohort: acc_mod.LearningCohort | None = None,
             exploring: bool = True, **kw: Any) -> acc_mod.Account:
    """A demo probe_only account registering `arms` (exploration on unless `exploring` is False)."""
    ex = acc_mod.Exploration(enabled=True, pot_budgets=False, cohort=cohort,
                             arms={i: acc_mod.ExplorationArm(style="intraday", max_loss=15.0) for i in arms},
                             pots={"intraday": acc_mod.ExplorationPot(max_open=4)})
    base: dict[str, Any] = dict(broker=broker, server="s", login=None, terminal_path="t", server_tz="UTC",
                                symbol="XAUUSD", magic_base=1, enabled=True, mode="demo", probe_only=True,
                                daily_loss_limit_abs=200.0)
    acc = acc_mod.Account(account_id=account_id, exploration=ex, **(base | kw))
    return acc if exploring else acc.model_copy(update={"exploration": ex.model_copy(update={"enabled": False})})


def _variants(arms: tuple[str, ...]) -> list[acc_mod.Account]:
    return [explorer("icm-probe", "icm", arms), explorer("icm-demo", "icm", arms),
            explorer("vantage-demo", "vantage", arms)]


def test_a_shared_arm_is_refused_at_load_unless_an_rl_row_or_its_replay_only_control_on_variant_accounts(monkeypatch):
    """prereg-amendment-2026-12-01-rl-rows-on-variant-accounts.md section 3 (trading-safety R3): an id on two or more
    accounts with exploration enabled, switched on or not, passes only if it is in SHARED_RL_ARMS on variant accounts
    (demo, probe_only), or the cohort rule allows the pair. Load refuses anything else, so a config edit fails in CI."""
    assert acc_mod.SHARED_RL_ARMS == frozenset({"RBR15RL", "RBRC15"})
    assert acc_mod.shared_arm_problems(_variants(("RBR15RL", "RBRC15"))) == []
    fourth = explorer("icm-x", "icm", ("RBR15RL",))
    assert "icm-x" in acc_mod.shared_arm_problems([*_variants(("RBR15RL",)), fourth])[0]
    assert "Z1P" in acc_mod.shared_arm_problems([explorer("icm-probe", "icm", ("Z1P",)),
                                                 explorer("icm-demo", "icm", ("Z1P",))])[0]
    off_probe = explorer("icm-demo", "icm", ("RBR15RL",)).model_copy(update={"probe_only": False})
    assert acc_mod.shared_arm_problems([explorer("icm-probe", "icm", ("RBR15RL",)), off_probe])
    # switched off still counts (the account can be switched on without another load check); exploration off does not
    parked = explorer("icm-demo", "icm", ("Z1P",), enabled=False)
    assert acc_mod.shared_arm_problems([explorer("icm-probe", "icm", ("Z1P",)), parked])
    assert acc_mod.shared_arm_problems([explorer("icm-probe", "icm", ("Z1P",)),
                                        explorer("icm-demo", "icm", ("Z1P",), exploring=False)]) == []
    # the shipped file passes, and load_accounts raises what the validator finds
    assert acc_mod.shared_arm_problems(acc_mod.load_accounts(logins=False).values()) == []
    monkeypatch.setattr(acc_mod, "shared_arm_problems", lambda accs: ["arm X on a and b"])
    with pytest.raises(ValueError, match="arm X on a and b"):
        acc_mod.load_accounts(logins=False)


def test_loading_accounts_never_imports_the_rl_research_code_and_the_frozen_seven_are_rl_updates():
    """Trading-safety A2 on #588: every process that loads accounts must not depend on goldbot.research.rl_update
    importing cleanly, so COHORT_SHARED's ids are a frozen literal in accounts.py; this test (not the module) checks
    the literal still equals rl_update.ARMS["vantage"]."""
    import subprocess
    import sys
    code = ("import sys, goldbot.ops.accounts as a; "
            "print(int('goldbot.research.rl_update' in sys.modules), sorted(a.COHORT_VANTAGE_ARMS))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True,
                         cwd=Path(__file__).parents[1]).stdout.split(maxsplit=1)
    assert out[0] == "0", "goldbot.ops.accounts imports goldbot.research.rl_update at load"
    from goldbot.research.rl_update import ARMS
    assert acc_mod.COHORT_VANTAGE_ARMS == frozenset(ARMS["vantage"]) == frozenset(
        {"RBR15", "Z3D", "Z5P", "Z9D", "Z10D", "S1A", "S1B"})


def test_a_cohort_id_on_two_accounts_passes_only_for_the_frozen_icm_probe_vantage_demo_pair():
    """prereg-amendment-2026-12-01-vantage-learning-cohort.md section 5 (trading-safety V2, quant C3): `cohort_clashes`
    allows an id named in two accounts' cohorts only for COHORT_SHARED, the rl-v1 vantage arms on {icm-probe,
    vantage-demo}, both demo and probe_only; every other registration of a cohort arm on a second account is refused,
    and shared_arm_problems accepts those ids through it."""
    from goldbot.research.rl_update import ARMS
    assert acc_mod.COHORT_SHARED == {frozenset({"icm-probe", "vantage-demo"}): frozenset(ARMS["vantage"])}
    assert set(VANTAGE_SEVEN) == set(ARMS["vantage"])
    probe = explorer("icm-probe", "icm", (*VANTAGE_SEVEN, "Z1P"), cohort=_cohort(*VANTAGE_SEVEN, "Z1P"))
    vantage = explorer("vantage-demo", "vantage", VANTAGE_SEVEN, cohort=_cohort(*VANTAGE_SEVEN))
    assert acc_mod.cohort_clashes([probe, vantage]) is None
    assert acc_mod.shared_arm_problems([probe, vantage]) == []
    bare = explorer("vantage-demo", "vantage", ("RBR15",))                    # registered, not in its own cohort
    assert acc_mod.cohort_clashes([probe, bare]) is not None
    assert acc_mod.shared_arm_problems([probe, bare])
    z1p = explorer("vantage-demo", "vantage", ("Z1P",), cohort=_cohort("Z1P"))   # outside the frozen seven
    assert acc_mod.cohort_clashes([probe, z1p]) is not None
    demo = explorer("icm-demo", "icm", ("RBR15",), cohort=_cohort("RBR15"))      # not the pair
    assert acc_mod.cohort_clashes([probe, demo]) is not None
    loose = vantage.model_copy(update={"probe_only": False})
    assert acc_mod.cohort_clashes([probe, loose]) is not None


def test_a_non_icm_cohort_refuses_demo_unlimited_at_load():
    """prereg-amendment-2026-12-01-vantage-learning-cohort.md rule 3: on an unlimited account the cohort's caps are
    lifted (ADR 0097), so a cohort on an account whose broker is not icm is refused at load while demo_unlimited is
    true; icm-probe (icm, unlimited, cohort) still loads."""
    with pytest.raises(ValueError, match="demo_unlimited"):
        explorer("vantage-demo", "vantage", ("RBR15",), cohort=_cohort("RBR15"), demo_unlimited=True,
                 order_timeout_s=10.0)
    explorer("vantage-demo", "vantage", ("RBR15",), cohort=_cohort("RBR15"))
    explorer("icm-probe", "icm", ("RBR15",), cohort=_cohort("RBR15"), demo_unlimited=True, order_timeout_s=10.0)


def test_a_shared_rl_id_must_be_an_rl_row_or_its_replay_only_control_at_engine_start(tmp_path):
    """trading-safety R3: `exploration.config_for` raises (the deploy preflight, CI; the engine's own start demotes the row
    instead, tests/test_config_fault_demotion.py) when a SHARED_RL_ARMS id registered on the
    account is neither an `rl_policy: true` row nor a replay_only control named in such a row's learning.control (the
    in-code table can never let a broker control or a plain arm onto several accounts)."""
    from goldbot.engine import exploration
    from goldbot.research import arms as arms_mod
    acc = acc_mod.load_accounts(PRE_FOCUS_ACCOUNTS, logins=False)["icm-probe"]   # before the 2026-12-19 focus
    assert {"RBR15RL", "RBRC15"} <= set(acc.exploration.arms)
    assert exploration.config_for(acc) is not None                         # the shipped spec passes
    text = (arms_mod.REPO_ROOT / "config" / "exploration_arms.yaml").read_text()
    row = next(line for line in text.splitlines() if line.lstrip().startswith("- { id: RBRC15,"))
    for bad in (row.replace("control_mode: replay_only", "control_mode: broker"),
                row.replace("role: control, control_mode: replay_only", "role: strategy")):
        spec = tmp_path / "arms.yaml"
        spec.write_text(text.replace(row, bad))
        with pytest.raises(ValueError, match="RBRC15"):
            exploration.config_for(acc, spec_path=spec)
