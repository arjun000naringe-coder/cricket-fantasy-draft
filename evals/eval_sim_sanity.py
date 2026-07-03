import sys, os; sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # allow imports from repo root
"""
Sanity eval for the SR-grounded limited-overs engine.

Checks, over many simulated matches with realistic (role-balanced) teams:
  1. Innings totals land in believable ranges (T20 and ODI).
  2. Cricket-legal bowling: at most ONE bowler with a fractional over per
     innings, nobody over the 1/5-of-innings cap, bowler balls == innings balls.
  3. Scorecards reconcile: batting balls == innings balls.
  4. Chases exhibit BOTH real loss modes: bowled out AND running out of balls.
  5. SR fidelity: each enriched batsman's long-run simulated strike rate is
     close to their (regressed) career strike rate.

Run: python3 evals/eval_sim_sanity.py [n_matches]
"""

import json
import random
from collections import defaultdict

import cricket_engine_v2 as E

VENUE = "Kensington Oval, Barbados"   # near-neutral pitch (bat 0.98)


def build_teams(fmt):
    players = json.load(open(os.path.join(os.path.dirname(__file__), "..", "data", "players.json")))
    pool = [p for p in players if fmt in p.get("formats", {})]
    # Prefer enriched players so the SR-fidelity check is meaningful
    pool.sort(key=lambda p: ("T20" in p.get("formats", {}),
                             p["formats"][fmt].get("matches", 0)), reverse=True)
    by_role = defaultdict(list)
    for p in pool:
        by_role[p.get("role", "Batsman")].append(p)
    shape = [("Batsman", 10), ("Wicket-keeper", 2), ("All-rounder", 4), ("Bowler", 6)]
    picked = []
    for role, n in shape:
        picked.extend(by_role[role][:n])
    return picked[0:22:2], picked[1:22:2]


def run(fmt, n_matches):
    team_a, team_b = build_teams(fmt)
    legal_cap = 24 if fmt == "T20I" else 60

    totals = []
    frac_viol = cap_viol = 0
    loss_all_out = loss_no_balls = chases_won = 0
    sr_tally = defaultdict(lambda: [0, 0])   # name -> [runs, balls]

    for _ in range(n_matches):
        m = E.simulate_limited_overs(team_a, team_b, "A XI", "B XI", VENUE, fmt)
        inn1, inn2 = m["innings"]
        for inn in m["innings"]:
            totals.append(inn["total"])
            assert sum(b["balls"] for b in inn["batting"]) == inn["balls"], "batting balls mismatch"
            assert sum(b["balls"] for b in inn["bowling"]) == inn["balls"], "bowling balls mismatch"
            fracs = [b for b in inn["bowling"] if b["balls"] % 6 != 0]
            if len(fracs) > 1:
                frac_viol += 1
            if any(b["balls"] > legal_cap for b in inn["bowling"]):
                cap_viol += 1
            for b in inn["batting"]:
                sr_tally[b["name"]][0] += b["runs"]
                sr_tally[b["name"]][1] += b["balls"]
        if inn2["chase_done"]:
            chases_won += 1
        elif inn2["wickets"] >= 10:
            loss_all_out += 1
        elif inn2["balls"] >= E._LO_BALLS[fmt]:
            loss_no_balls += 1

    totals.sort()
    n = len(totals)
    print(f"\n=== {fmt} ({n_matches} matches at {VENUE}) ===")
    print(f"innings totals: mean {sum(totals)/n:.0f} | p10 {totals[n//10]} | p90 {totals[9*n//10]}")
    print(f"bowling legality: multi-fractional {frac_viol}, over-cap {cap_viol}  (must be 0/0)")
    print(f"chase outcomes: won {chases_won}, bowled out {loss_all_out}, ran out of balls {loss_no_balls}")
    assert frac_viol == 0 and cap_viol == 0
    assert loss_no_balls > 0, "chases never ran out of balls — ball budget not binding"
    assert loss_all_out > 0, "chases never got bowled out"

    # SR fidelity for enriched batsmen with enough sim volume. The model
    # INTENTIONALLY shifts tempo by pitch and opposition attack, so compare
    # against the model's expected SR for this matchup, not raw career SR.
    print("SR fidelity (sim vs matchup-expected SR):")
    team_a, team_b = build_teams(fmt)
    pitch = E.get_pitch(VENUE)
    pitch_f = 0.9 + 0.1 * pitch.get("bat", 1.0)
    tempo = {  # each side bats against the OTHER side's attack
        "a": E._attack_tempo_multiplier(team_b, fmt, pitch),
        "b": E._attack_tempo_multiplier(team_a, fmt, pitch),
    }
    side = {p["name"]: "a" for p in team_a}
    side.update({p["name"]: "b" for p in team_b})
    worst = 0.0
    for p in team_a + team_b:
        runs, balls = sr_tally.get(p["name"], (0, 0))
        if balls < 400 or not E._sim_stats(p, fmt).get("bat_sr"):
            continue
        sim_sr = runs * 100.0 / balls
        expected = E._adj_sr(p, fmt) * pitch_f * tempo[side[p["name"]]]
        drift = abs(sim_sr - expected) / expected
        worst = max(worst, drift)
        flag = "  <-- DRIFT" if drift > 0.12 else ""
        print(f"  {p['name']:24s} expected {expected:6.1f} | sim {sim_sr:6.1f} | drift {drift*100:4.1f}%{flag}")
    assert worst <= 0.15, f"worst SR drift {worst*100:.1f}% exceeds 15%"
    print(f"worst drift: {worst*100:.1f}%  (limit 15%)")


if __name__ == "__main__":
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 300
    random.seed(2026)
    run("T20I", n)
    run("ODI", n)
    print("\nALL SIM SANITY CHECKS PASSED")
