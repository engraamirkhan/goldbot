"""Health `checkout_drift` (goldbot/ops/checks/checkout_drift.py; prevention of incident 2026-12-01, docs/incidents/
2026-12-01-foreign-scratchpad-script-on-brain.md): the deployed checkout has tracked changes, or HEAD is not the sha
goldbot-deploy last recorded as running (state/deploys.jsonl). WARN and told on Telegram; never FAIL; read-only.
Tested on a temporary git repository."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest

from goldbot.ops.checks import checkout_drift as C

NOW = pd.Timestamp("2026-12-03 12:00", tz="UTC")


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "checkout"
    r.mkdir()
    _git(r, "init", "-q")
    _git(r, "config", "user.email", "t@example.invalid")
    _git(r, "config", "user.name", "t")
    (r / "a.py").write_text("x = 1\n")
    (r / ".gitignore").write_text("state/\n")
    _git(r, "add", ".")
    _git(r, "commit", "-q", "-m", "one")
    (r / "a.py").write_text("x = 2\n")
    _git(r, "commit", "-q", "-am", "two")
    (r / "state").mkdir()
    return r


def _head(repo: Path, rev: str = "HEAD") -> str:
    return _git(repo, "rev-parse", rev)


def _deploys(repo: Path, *records: dict[str, str]) -> None:
    lines = [json.dumps({"ts": "2026-12-01T09:58:00Z", "role": "brain", "detail": "", "from": "", "to": "", **r})
             for r in records]
    (repo / "state" / "deploys.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _judge(repo: Path, now: pd.Timestamp = NOW) -> Any:
    return C.judge(repo, repo / "state", now)


def test_ok_when_head_is_the_last_deployed_sha_and_the_tree_is_clean(repo):
    _deploys(repo, {"result": "deployed", "from": _head(repo, "HEAD~1"), "to": _head(repo)})
    (repo / "untracked.txt").write_text("ignored: untracked files are not drift\n")
    c = _judge(repo)
    assert c.name == "checkout_drift" and c.status == "ok", c
    assert _head(repo)[:8] in c.reason


def test_warn_on_a_tracked_change(repo):
    _deploys(repo, {"result": "deployed", "to": _head(repo)})
    (repo / "a.py").write_text("x = 3\n")
    c = _judge(repo)
    assert c.status == "warn" and "a.py" in c.reason and "tracked change" in c.reason, c


def test_warn_on_a_stray_data_file_in_the_checkout_root_even_when_gitignored(repo):
    """Diagnostics 2026-12-02: a `<stdout>` file and root-level parquet files were left in the brain's checkout (a
    script writing to a literal path). Other untracked files are still not drift, nor parquet files below the root."""
    (repo / ".gitignore").write_text("state/\n*.parquet\n/<stdout>\n")
    _git(repo, "commit", "-q", "-am", "ignore")
    _deploys(repo, {"result": "deployed", "to": _head(repo)})
    (repo / "notes.txt").write_text("not data\n")
    (repo / "sub").mkdir()
    (repo / "sub" / "deep.parquet").write_bytes(b"PAR1")
    assert _judge(repo).status == "ok"
    (repo / "bars.parquet").write_bytes(b"PAR1")
    (repo / "<stdout>").write_text("x\n")
    c = _judge(repo)
    assert c.status == "warn", c
    assert "2 stray data file(s) in the checkout root: <stdout>, bars.parquet" in c.reason
    assert "notes.txt" not in c.reason and "deep.parquet" not in c.reason


def test_a_tracked_parquet_in_the_root_is_not_stray(repo):
    (repo / "fixture.parquet").write_bytes(b"PAR1")
    _git(repo, "add", "fixture.parquet")
    _git(repo, "commit", "-q", "-m", "fixture")
    _deploys(repo, {"result": "deployed", "to": _head(repo)})
    assert _judge(repo).status == "ok"


def test_warn_on_a_staged_or_deleted_tracked_file(repo):
    _deploys(repo, {"result": "deployed", "to": _head(repo)})
    (repo / ".gitignore").unlink()
    c = _judge(repo)
    assert c.status == "warn" and ".gitignore" in c.reason, c


def test_warn_when_head_is_not_the_last_deployed_sha(repo):
    _deploys(repo, {"result": "deployed", "to": _head(repo, "HEAD~1")})
    c = _judge(repo)
    assert c.status == "warn" and _head(repo)[:8] in c.reason and _head(repo, "HEAD~1")[:8] in c.reason, c


@pytest.mark.parametrize(("result", "field"), [("deployed_degraded", "to"), ("rolled_back_manual", "to"),
                                               ("rolled_back", "from"), ("rollback_reverted", "from")])
def test_the_running_sha_follows_goldbot_deploys_results(repo, result, field):
    """As goldbot-deploy's own ran_here(): a deploy or an owner's rollback runs `to`; a rollback after a failed
    deploy restores `from`."""
    other = "to" if field == "from" else "from"
    _deploys(repo, {"result": result, field: _head(repo), other: _head(repo, "HEAD~1")})
    assert _judge(repo).status == "ok"


def test_a_refusal_changes_nothing(repo):
    _deploys(repo, {"result": "deployed", "to": _head(repo)},
             {"result": "refused", "from": _head(repo), "to": _head(repo, "HEAD~1")})
    assert _judge(repo).status == "ok"


def test_after_a_failed_deploy_head_is_not_judged_but_a_tracked_change_still_is(repo):
    _deploys(repo, {"result": "deployed", "to": _head(repo, "HEAD~1")},
             {"result": "failed", "from": _head(repo, "HEAD~1"), "to": _head(repo)})
    c = _judge(repo)
    assert c.status == "ok" and "failed" in c.reason, c                 # `deploy` already FAILs on it
    (repo / "a.py").write_text("x = 9\n")
    assert _judge(repo).status == "warn"


def test_inside_goldbot_deploys_window_head_is_not_judged(repo):
    """Between the switch and the record HEAD is already the target: health_after must not read worse."""
    _deploys(repo, {"result": "deployed", "to": _head(repo, "HEAD~1")})
    t = int(NOW.timestamp())
    (repo / "state" / "deploy_window.json").write_text(json.dumps({"from": t - 60, "until": t + 600,
                                                                   "source": "goldbot-deploy"}))
    c = _judge(repo)
    assert c.status == "ok" and "deploy in progress" in c.reason, c


def test_a_manual_alert_window_does_not_hide_drift(repo):
    _deploys(repo, {"result": "deployed", "to": _head(repo, "HEAD~1")})
    t = int(NOW.timestamp())
    (repo / "state" / "deploy_window_manual.json").write_text(json.dumps({"from": t - 60, "until": t + 600,
                                                                          "source": "manual"}))
    assert _judge(repo).status == "warn"


def test_the_check_never_writes_the_index(repo):
    """Read-only: `git status` would refresh .git/index; --no-optional-locks keeps it untouched."""
    _deploys(repo, {"result": "deployed", "to": _head(repo)})
    (repo / "a.py").touch()                                             # stat change only: status would refresh
    index = repo / ".git" / "index"
    before = (index.stat().st_mtime_ns, index.read_bytes())
    _judge(repo)
    assert (index.stat().st_mtime_ns, index.read_bytes()) == before


def test_not_a_repository_or_no_git_warns_and_never_fails(repo, tmp_path, monkeypatch):
    _deploys(repo, {"result": "deployed", "to": _head(repo)})
    bare = tmp_path / "plain"
    (bare / "state").mkdir(parents=True)
    (bare / "state" / "deploys.jsonl").write_text((repo / "state" / "deploys.jsonl").read_text())
    c = C.judge(bare, bare / "state", NOW)
    assert c.status == "warn" and "can't check" in c.reason
    monkeypatch.setattr(C, "GIT", "git-that-does-not-exist")
    c = _judge(repo)
    assert c.status == "warn" and "can't check" in c.reason


def test_an_unreadable_deploys_record_still_judges_the_tree(repo):
    (repo / "state" / "deploys.jsonl").write_text("{not json\n")
    c = _judge(repo)
    assert c.status == "ok" and "no readable deploy record" in c.reason, c


@pytest.mark.parametrize("scenario", ["dirty", "mismatch", "no_git", "failed"])
def test_never_fails(repo, monkeypatch, scenario):
    _deploys(repo, {"result": "failed" if scenario == "failed" else "deployed", "to": _head(repo, "HEAD~1")})
    if scenario == "dirty":
        (repo / "a.py").write_text("x = 5\n")
    if scenario == "no_git":
        monkeypatch.setattr(C, "GIT", "git-that-does-not-exist")
    assert _judge(repo).status != "fail"


def test_runs_only_on_a_deployed_checkout(repo, monkeypatch):
    """Where goldbot-deploy keeps its record inside the checkout the code runs from (/opt/goldbot/state): never on a
    dev tree or a test state dir, so the health golden and a developer's dirty tree stay out of it."""
    ctx: Any = SimpleNamespace(state_dir=repo / "state", now=NOW)
    monkeypatch.setattr(C, "ROOT", repo)
    assert not C.deployed_checkout(ctx)                                 # no deploys.jsonl yet
    _deploys(repo, {"result": "deployed", "to": _head(repo)})
    assert C.deployed_checkout(ctx)
    monkeypatch.setattr(C, "ROOT", repo.parent)
    assert not C.deployed_checkout(ctx)                                 # the code runs from another tree
    monkeypatch.setattr(C, "ROOT", repo)
    c = C.check_checkout_drift(ctx)
    assert c is not None and c.status == "ok"


def test_the_check_is_registered_and_tells_the_owner():
    from goldbot.ops import health
    assert "check_checkout_drift" in health.__all__
    assert health._alerting("checkout_drift", "warn")
