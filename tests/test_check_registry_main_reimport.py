"""A check module run as `python -m` registers once as `__main__` and again under its package name when something
imports it (health.py imports goldbot.ops.sr_v4_cost_inputs): the CLI must not die on its own slot (brain 2026-11-30,
`register-serving` raised "slot (100, 169) is taken by check_cost_feed_stale")."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from goldbot.ops.checks import registry


def _fn(module: str, name: str = "check_x"):
    def f(ctx):  # pragma: no cover - never called
        return None
    f.__module__ = module
    f.__name__ = f.__qualname__ = name
    return f


@pytest.fixture
def slot(monkeypatch):
    monkeypatch.setattr(registry, "_REGISTRY", {})
    return dict(block=9_990, pos=1)


def test_a_main_copy_then_the_package_copy_keeps_the_package_one(slot):
    main, pkg = _fn("__main__"), _fn("goldbot.ops.x")
    registry.register_check("global", **slot)(main)
    registry.register_check("global", **slot)(pkg)
    assert registry._REGISTRY[(slot["block"], slot["pos"])].fn is pkg


def test_the_package_copy_then_a_main_copy_keeps_the_package_one(slot):
    main, pkg = _fn("__main__"), _fn("goldbot.ops.x")
    registry.register_check("global", **slot)(pkg)
    registry.register_check("global", **slot)(main)
    assert registry._REGISTRY[(slot["block"], slot["pos"])].fn is pkg


def test_two_different_checks_on_one_slot_still_raise(slot):
    registry.register_check("global", **slot)(_fn("goldbot.ops.a"))
    with pytest.raises(ValueError, match="is taken by"):
        registry.register_check("global", **slot)(_fn("goldbot.ops.b"))
    with pytest.raises(ValueError, match="is taken by"):
        registry.register_check("global", **slot)(_fn("__main__", "check_other"))


def test_sr_v4_cost_inputs_runs_as_a_module_without_a_slot_clash():
    root = Path(__file__).resolve().parents[1]
    code = ("import runpy, sys; sys.argv = ['x', 'register-serving', '--help']\n"
            "try:\n    runpy.run_module('goldbot.ops.sr_v4_cost_inputs', run_name='__main__')\n"
            "except SystemExit as e:\n    assert e.code == 0, e.code\n"
            "import goldbot.ops.health  # the re-import health.py does on the register path\n")
    r = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]
