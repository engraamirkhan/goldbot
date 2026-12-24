"""The news blackout in force (`current`), and the re-score of open trades in it.

`current` (moved out of engine/runner.py): the tier-1 event whose window holds `now`, else a news shock, and whether
the archived calendar can judge the tier-1 window at all (`Engine._tier1_fault`). TIER1-CALENDAR-FAIL-CLOSED
(trading-safety review 2026-12-11 of ADR 0123): "with news_blackout on, an empty or stale calendar fails closed as
calendar_unavailable, the free account included". Stale is `risk.windows.calendar_gap`, the tier-2 window's own rule: no
event around now, the newest fetch over 7 days old, or an archive that ends within 24 h. A quiet weekend is not stale:
the new Forex Factory week is fetched on Sunday (06:10 and 18:00 UTC), before the open. Entries only.

News-blackout re-score of open trades (design, News blackout: "early close if p < 0.5"), moved out of
engine/runner.py, and the trades whose agent has no served model (PR #494 trading-safety MEDIUM-3).

In a tier-1 calendar blackout each open trade of a known agent is re-scored by its model on the agent's latest
completed bar with the trade's side; p < 0.5 closes it at market, never gated by approval.

An agent's model can be dropped at a model reload while it has open trades: the serving rule refuses it
(model_registry.load_for_serving, ADR 0109), or a CUSUM alarm retired the champion and its previous model would not
serve (model_watch `restore_refused`). Such a trade cannot be re-scored. Its exits are untouched: the broker stop and
target and the exit policy still manage it; nothing here gates or delays an exit. The engine says so once per
position and event (`blackout_rescore_no_model`) and publishes the positions (`open_without_model`) so health warns
while any is open.
"""
from __future__ import annotations

import logging
import time
from typing import Any

import numpy as np
import pandas as pd

from goldbot.data.econ_calendar import blackout_window
from goldbot.data.news import engine_shock
from goldbot.risk.windows import calendar_gap

log = logging.getLogger("goldbot.engine")


def current(eng: Any, now: pd.Timestamp, now_wall: pd.Timestamp | None = None) -> dict | None:
    """The blackout event in force at `now` (calendar re-read every 5 min, news every minute): the tier-1 event when it
    binds, else the news shock, else a tier-1 event that does not bind; the shock is kept apart (`_shock_event`, ADR
    0123 F1). Sets `_tier1_fault`, why the tier-1 window cannot be judged (None: it can, or it does not bind here).
    `now_wall` is the engine's clock (`Engine._now`: the host clock live, tick time in replays); the calendar's
    freshness is judged on it too, so the Saturday fetch is not "in the future" of Friday's last tick
    (TIER1-CALENDAR-WEEKEND-CLOCK, `calendar_gap`)."""
    eng._shock_event = None
    binds = eng.gate.limits.blackout_entries
    if eng.store is None:
        eng._tier1_fault = "no data store" if binds else None
        return None
    try:
        why = calendar_gap(eng._calendar_events(now), now, now_wall)
    except Exception as exc:        # noqa: BLE001 - entries refused; raising here would also stop the pass
        why = f"calendar unreadable ({type(exc).__name__}: {exc})"
    eng._tier1_fault = why if binds else None
    hit = blackout_window(eng._calendar[1], now, eng.cfg.blackout_before_min, eng.cfg.blackout_after_min)
    if eng.cfg.shock_blackout_min > 0:          # ADR 0072 M2: the shock is the event unless tier-1 binds (0123)
        try:
            eng._news, eng._shock_event = engine_shock(eng._news, eng.store, now, eng.cfg)
        except Exception as exc:    # noqa: BLE001 - an unreadable store refuses the entries, never stops the exits
            if not binds:
                raise
            eng._tier1_fault = eng._tier1_fault or f"news unreadable ({type(exc).__name__}: {exc})"
    eng._blackout_event = hit if hit is not None and binds else (eng._shock_event or hit)
    return eng._blackout_event


def calendar_seen(ev: pd.DataFrame, seen: tuple[Any, Any]) -> tuple[Any, Any]:
    """(the latest event, the newest fetch) of the calendar just read, for the state file; `seen` when it is empty."""
    if ev.empty:
        return seen
    return (pd.to_datetime(ev["ts_utc"], utc=True).max(),
            pd.to_datetime(ev["received_utc"], utc=True).max() if "received_utc" in ev.columns else None)


def served_model(eng: Any, agent: Any) -> Any:
    """The agent's served model (keyed by agent id, or by family in a single-agent setup), None when it has none."""
    return eng.models.get(agent.agent_id) or eng.models.get(agent.family)


def open_without_model(eng: Any) -> list[int]:
    """Open positions of a known agent that has no served model."""
    return sorted(pid for pid, tr in eng.open.items()
                  if (a := eng.agents.get(tr.agent_id)) is not None and served_model(eng, a) is None)


def _note_no_model(eng: Any, pid: int, tr: Any, ev: dict) -> None:
    """Record `blackout_rescore_no_model` once per (position, blackout event)."""
    said: set[tuple[int, str]] = eng.__dict__.setdefault("_no_model_said", set())
    key = (pid, str(ev.get("title")))
    if key in said:
        return
    said.add(key)
    log.warning("blackout re-score skipped for position %s: agent %s has no served model", pid, tr.agent_id)
    eng.decisions.append({"ts": time.time(), "agent": tr.agent_id, "action": "blackout_rescore_no_model",
                          "position": pid, "event": ev.get("title")})


def rescore(eng: Any, pid: int, tr: Any, complete: pd.DataFrame, close_ts: pd.Timestamp, frames: dict[str, Any],
            ev: dict) -> None:
    """Re-score one open trade; close it at market (`_policy_close`, never gated) when p < 0.5."""
    agent = eng.agents.get(tr.agent_id)
    if agent is None:
        return
    model = served_model(eng, agent)
    if model is None:
        _note_no_model(eng, pid, tr, ev)
        return
    fr = frames.get(agent.timeframe)
    if fr is None:
        fr = eng._frame(complete, agent.timeframe, close_ts)
        if fr is None:
            return
        frames[agent.timeframe] = fr
    Xm = eng._scoring_frame(fr, model)
    if Xm is None:
        return                                        # a model only scores the frame version it was trained on
    feats = Xm.drop(columns=["ts_utc"]).iloc[[len(Xm) - 1]].replace([np.inf, -np.inf], np.nan)
    feats["side"] = tr.side
    cols = [c for c in model.feature_names if c in feats.columns] if model.feature_names else list(feats.columns)
    p = float(model.predict(feats[cols])[0])
    if p < 0.5:
        eng._policy_close(pid, tr, "blackout_close", p=round(p, 4), event=ev.get("title"))
