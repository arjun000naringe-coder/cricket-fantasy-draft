import sys, os; sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # allow imports from repo root
"""
Enrich the curated player dataset with the stats the new simulation needs:

  - per international format (Test/ODI/T20I): batting strike rate, balls faced,
    not-outs, bowling economy, balls bowled, innings counts
  - a combined "T20" block: career stats across ALL T20 cricket
    (T20Is + IPL + other leagues), from statsguru class=6

Curation script — writes the tracked seed (data/players.json) via save_players.

Usage:
  python3 scripts/enrich_stats.py --top 30      # top N by ODI+T20I matches
  python3 scripts/enrich_stats.py --names "Virat Kohli,Jasprit Bumrah"
  python3 scripts/enrich_stats.py --all
  python3 scripts/enrich_stats.py --missing     # only players not yet enriched
"""

import argparse
import time

from scraper import (
    load_players, save_players,
    _fetch_statsguru_batting, _fetch_statsguru_bowling, fetch_all_t20_stats,
)

DELAY_S = 2.5   # be polite to ESPN (a 1.2s pace got us rate-limited ~200 requests in)
MAX_CONSECUTIVE_FAILURES = 8   # stop early if ESPN starts rejecting — resume later with --missing


def _is_enriched(player):
    for fmt in ("ODI", "T20I"):
        f = player.get("formats", {}).get(fmt)
        if f and "bat_sr" not in f:
            return False
    if "T20I" in player.get("formats", {}) and "T20" not in player["formats"]:
        return False
    return True


def enrich_player(player):
    pid = player.get("espn_id")
    if not pid:
        return "no espn_id"

    batting = _fetch_statsguru_batting(pid)
    time.sleep(DELAY_S)
    bowling = _fetch_statsguru_bowling(pid)
    time.sleep(DELAY_S)
    if not batting and not bowling:
        return "statsguru fetch failed"

    for fmt, stats in player.get("formats", {}).items():
        if fmt not in ("Test", "ODI", "T20I"):
            continue
        stats.update(batting.get(fmt, {}))
        stats.update(bowling.get(fmt, {}))

    if "T20I" in player.get("formats", {}):
        t20 = fetch_all_t20_stats(pid)
        time.sleep(DELAY_S)
        if t20:
            player["formats"]["T20"] = t20
        else:
            return "enriched intl; all-T20 fetch failed"
    return "ok"


def main():
    ap = argparse.ArgumentParser()
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument("--top", type=int, help="top N players by ODI+T20I matches")
    group.add_argument("--names", type=str, help="comma-separated player names")
    group.add_argument("--all", action="store_true", help="every player with an espn_id")
    group.add_argument("--missing", action="store_true", help="players not yet enriched")
    args = ap.parse_args()

    players = load_players()

    if args.names:
        wanted = {n.strip().lower() for n in args.names.split(",")}
        targets = [p for p in players if p["name"].lower() in wanted]
    elif args.top:
        def lo_matches(p):
            f = p.get("formats", {})
            return f.get("ODI", {}).get("matches", 0) + f.get("T20I", {}).get("matches", 0)
        targets = sorted(players, key=lo_matches, reverse=True)[:args.top]
    elif args.missing:
        targets = [p for p in players if p.get("espn_id") and not _is_enriched(p)]
    else:
        targets = [p for p in players if p.get("espn_id")]

    print(f"Enriching {len(targets)} players...")
    ok = 0
    consecutive_failures = 0
    for i, p in enumerate(targets, 1):
        status = enrich_player(p)
        ok += status == "ok"
        consecutive_failures = 0 if status == "ok" else consecutive_failures + 1
        print(f"  [{i}/{len(targets)}] {p['name']}: {status}", flush=True)
        if i % 10 == 0:
            save_players(players)   # checkpoint
        if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
            print(f"\n{MAX_CONSECUTIVE_FAILURES} consecutive failures — ESPN is likely "
                  f"rate-limiting. Stopping; resume later with --missing.")
            break
    save_players(players)
    print(f"Done: {ok}/{len(targets)} fully enriched. Saved to data/players.json")


if __name__ == "__main__":
    main()
