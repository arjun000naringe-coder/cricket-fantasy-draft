import sys, os; sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # allow imports from repo root
#!/usr/bin/env python3
"""
Eval: random 2 Test teams, 5-match series across worldwide venues.
Dumps the player-facing transcript + structured JSON for a logic check.
"""
import json
import random
import sys
import time

from scraper import load_players
from match_simulator import simulate_series_web

SEED = int(sys.argv[1]) if len(sys.argv) > 1 else random.randint(1, 99999)
random.seed(SEED)

players = load_players()
test_pool = [p for p in players if "Test" in p.get("formats", {})
             and int(p["formats"]["Test"].get("matches", 0) or 0) > 0]

picked = random.sample(test_pool, 22)
team1, team2 = picked[:11], picked[11:]
T1, T2 = "Team Alpha", "Team Bravo"


def team_card(team):
    rows = []
    for p in team:
        s = p["formats"]["Test"]
        rows.append(f"   {p['name']:<26} {p.get('country','?'):<13} {p.get('role','?'):<22}"
                    f" {p.get('bat_hand','?'):<5} | {s.get('matches')}m {s.get('runs')}r "
                    f"avg{s.get('bat_avg')} {s.get('wickets')}w")
    return "\n".join(rows)


print(f"SEED={SEED}")
print(f"\n=== {T1} ===\n{team_card(team1)}")
print(f"\n=== {T2} ===\n{team_card(team2)}")
sys.stdout.flush()

t0 = time.time()
result = simulate_series_web(team1, team2, T1, T2, "worldwide", "Test", 5)
elapsed = time.time() - t0

# Player-facing transcript
print("\n" + "#" * 78)
print("#  PLAYER-FACING OUTPUT")
print("#" * 78)
for m in result["matches"]:
    print(f"\n{'='*78}\nMATCH {m['match_number']} — {m['venue']}\n{'='*78}")
    for seg in m["segments"]:
        print(f"\n----- {seg['label']} -----\n{seg['text']}")
    print(f"\n>>> MATCH SUMMARY:\n{m.get('match_summary','(none)')}")

print(f"\n{'='*78}\nSERIES SUMMARY\n{'='*78}")
print(result.get("series_summary") or "(none)")
print(f"\n[sim took {elapsed:.0f}s]")

# Structured dump for logic check
out = {
    "seed": SEED,
    "team1": {"name": T1, "players": [p["name"] for p in team1],
              "countries": sorted({p.get("country") for p in team1})},
    "team2": {"name": T2, "players": [p["name"] for p in team2],
              "countries": sorted({p.get("country") for p in team2})},
    "matches": [{"match_number": m["match_number"], "venue": m["venue"],
                 "result_line": m.get("result_line"),
                 "match_summary": m.get("match_summary"),
                 "segments": m.get("segments")} for m in result["matches"]],
    "series_summary": result.get("series_summary"),
}
with open(os.path.join(os.path.dirname(__file__), "output", "eval_match_sim_output.json"), "w") as f:
    json.dump(out, f, indent=2)
print("\nSaved structured output -> eval_match_sim_output.json")
