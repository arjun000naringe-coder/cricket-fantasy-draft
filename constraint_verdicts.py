"""
Persistent cache of LLM constraint verdicts.

When the programmatic checker (constraint_checker.py) can't decide whether a
player meets a constraint, the game falls back to an LLM ruling. Those rulings
are cached here — keyed by (format, constraint text, player) — so that:

  1. The same player always gets the SAME ruling for the same constraint,
     across picks, players, and server restarts. Fairness comes from
     consistency: even a wrong verdict is at least wrong for everyone.
  2. Repeat checks are instant (no LLM call, no latency).
  3. Players scraped live from ESPN are covered automatically — their first
     pick triggers one LLM check, and the verdict is cached from then on.

Only LLM verdicts are cached. Programmatic results are already deterministic
and instant, so they never enter this cache.
"""

import json
import os
import re
import threading

VERDICTS_PATH = os.path.join(os.path.dirname(__file__), "data", "constraint_verdicts.json")

_lock = threading.Lock()
_cache = None  # {constraint_key: {player_key: {"valid": bool, "reason": str}}}


def _constraint_key(constraint, game_format):
    text = re.sub(r"\s+", " ", (constraint or "").strip().lower())
    return f"{game_format}::{text}"


def _player_key(player_name):
    return (player_name or "").strip().lower()


def _load():
    global _cache
    if _cache is None:
        try:
            with open(VERDICTS_PATH) as f:
                _cache = json.load(f)
        except (OSError, ValueError):
            _cache = {}
    return _cache


def get_verdict(constraint, game_format, player_name):
    """Return (is_valid, reason) if this ruling is cached, else None."""
    entry = _load().get(_constraint_key(constraint, game_format), {})
    v = entry.get(_player_key(player_name))
    if v is None:
        return None
    return v["valid"], v.get("reason", "")


def store_verdict(constraint, game_format, player_name, is_valid, reason):
    """Persist an LLM ruling so every future check of this player against
    this constraint returns the same answer."""
    with _lock:
        cache = _load()
        entry = cache.setdefault(_constraint_key(constraint, game_format), {})
        entry[_player_key(player_name)] = {
            "valid": bool(is_valid),
            "reason": (reason or "")[:200],
        }
        tmp = VERDICTS_PATH + ".tmp"
        with open(tmp, "w") as f:
            json.dump(cache, f, indent=2)
        os.replace(tmp, VERDICTS_PATH)
