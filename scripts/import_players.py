"""Add well-known international cricketers to data/players.json from Wikipedia.

    python3 scripts/import_players.py fetch  DIR   # download articles (slow: rate limited)
    python3 scripts/import_players.py merge  DIR   # show what would be added
    python3 scripts/import_players.py merge  DIR --write

Stats of players already in the game are never changed. They only get a note of
which article they match, so that a later lookup recognises them, and the name
people know them by if they were filed under a formal one.
"""
import json
import os
import re
import sys
import time
from difflib import SequenceMatcher

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import wiki_players
from scraper import _MAJOR_TEAMS, load_players, save_players, to_record

PAGES = 30            # of 50 cricketers each, most linked first
PAUSE = 6.5           # seconds; anonymous programs get 10 requests a minute
MIN_MATCHES = {"Test": 25, "ODI": 40, "T20I": 30}
COUNTRIES = set(_MAJOR_TEAMS) | {"Scotland", "Netherlands"}

LISTS = sorted(COUNTRIES)


def _cached(path, fetch):
    if not os.path.exists(path):
        data = fetch()
        with open(path, "w") as f:
            json.dump(data, f)
        time.sleep(PAUSE)
    with open(path) as f:
        return json.load(f)


def _articles(folder):
    found = {}
    for name in sorted(os.listdir(folder)):
        if re.match(r"\d+\.json$", name):
            with open(os.path.join(folder, name)) as f:
                for p in wiki_players.parse_pages(json.load(f)):
                    found.setdefault(p["_title"], p)
    return list(found.values())


def _well_known(p):
    return (not p["_female"] and p["country"] in COUNTRIES and
            any(p["formats"].get(f, {}).get("matches", 0) >= n for f, n in MIN_MATCHES.items()))


def _plausible(p):
    """Guard against vandalised or badly formatted tables."""
    for fmt, limit in (("Test", 201), ("ODI", 470), ("T20I", 200)):
        b = p["formats"].get(fmt)
        if b and (b["matches"] > limit or b["bat_avg"] > 100 or b["runs"] > 19000
                  or b["wickets"] > 801 or b["runs"] > b["matches"] * 200
                  or (b["matches"] >= 25 and not b["runs"] and not b["wickets"])):
            return False
    return True


def fetch(folder):
    os.makedirs(folder, exist_ok=True)
    for i in range(PAGES):
        _cached(os.path.join(folder, f"{i * 50:05d}.json"),
                lambda: wiki_players.fetch_most_linked(i * 50))
        print(f"articles {i + 1}/{PAGES}", flush=True)
    for i in range(0, len(LISTS), 4):
        _cached(os.path.join(folder, f"t20i_{i:02d}.json"),
                lambda: wiki_players.fetch_t20i_lists(LISTS[i:i + 4], attempts=5, timeout=45, max_wait=60))
        print(f"T20I lists {i + 4}/{len(LISTS)}", flush=True)
    # Cricinfo ids recognise players we hold under another form of their name.
    wanted = [p["_wikidata"] for p in _articles(folder)
              if p["_wikidata"] and not p["_female"]
              and any(f in p["formats"] for f in MIN_MATCHES)]
    for i in range(0, len(wanted), 50):
        _cached(os.path.join(folder, f"ids_{i:05d}.json"),
                lambda: wiki_players.cricinfo_ids(wanted[i:i + 50]))
        print(f"ids {i + 50}/{len(wanted)}", flush=True)


def _same_career(article, players):
    """A player we hold without a Cricinfo id, under some other spelling: same
    country, and a nearly identical name or identical matches and runs."""
    for p in players:
        if p.get("espn_id") or p.get("country") != article["country"]:
            continue
        if SequenceMatcher(None, p["name"].lower(), article["name"].lower()).ratio() >= 0.9:
            return p
        for fmt, b in article["formats"].items():
            h = p["formats"].get(fmt) if fmt != "T20" else None
            if h and b["runs"] >= 50 and (h["matches"], h["runs"]) == (b["matches"], b["runs"]):
                return p
    return None


def merge(folder, write):
    ids, lists = {}, {}
    for name in os.listdir(folder):
        for prefix, target in (("ids_", ids), ("t20i_", lists)):
            if name.startswith(prefix):
                with open(os.path.join(folder, name)) as f:
                    target.update(json.load(f))
    players = load_players()          # includes players looked up on this machine
    by_id = {p["espn_id"]: p for p in players if p.get("espn_id")}
    by_name = {" ".join(wiki_players.tokens(p["name"])): p for p in players}
    matched, added, rejected = [], [], []
    for a in _articles(folder):
        if a["_female"]:
            continue
        a["espn_id"] = ids.get(a["_wikidata"])
        held = by_id.get(a["espn_id"]) if a["espn_id"] else None
        for n in (a["name"], a["_full_name"]):
            same_name = by_name.get(" ".join(wiki_players.tokens(n)))
            # Two different Cricinfo ids means two people who share a name.
            if not held and same_name and not (a["espn_id"] and same_name.get("espn_id")):
                held = same_name
        held = held or _same_career(a, players)
        if "T20I" in a["_unlisted"]:
            block = wiki_players.t20i_block(a, lists.get(a["country"], []))
            if block:
                a["formats"]["T20I"] = block
                a["_unlisted"].remove("T20I")
        if held:
            held.setdefault("wiki_title", a["_title"])
            common = " ".join(wiki_players.tokens(a["name"]))
            if len(held["name"]) > len(a["name"]) + 4 and common not in by_name:
                print(f"  renamed {held['name']} -> {a['name']}")
                by_name[common] = held
                held["name"] = a["name"]
            matched.append((held, a))
        elif _well_known(a):
            if not _plausible(a):
                rejected.append(a)
                continue
            record = to_record(a)
            if " ".join(wiki_players.tokens(record["name"])) in by_name:
                record["name"] = a["_title"]
            by_name[" ".join(wiki_players.tokens(record["name"]))] = record
            added.append(record)
    print(f"{len(players)} held, {len(matched)} matched to an article, {len(added)} to add, "
          f"rejected as implausible: {[a['name'] for a in rejected]}")
    if write:
        save_players(players + added)
        print(f"wrote {len(players) + len(added)} players")
    return players, matched, added


if __name__ == "__main__":
    command, folder = sys.argv[1], sys.argv[2]
    if command == "fetch":
        fetch(folder)
    else:
        merge(folder, "--write" in sys.argv)
