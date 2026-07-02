import sys, os; sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # allow imports from repo root
#!/usr/bin/env python3
"""
Constraint-generation tuning loop.

  generate (LLM, given PROMPT vN)  ->  score every output with the Fun rubric
  -> report fun distribution -> (human refines PROMPT) -> repeat.

Run:  python3 gen_loop.py <prompt_version> [n_per_format]
"""
import json
import re
import sys

from llm_client import chat
from constraint_score import score

GEN_MODEL = "gemma4:31b"
N_DEFAULT = 14

STORED_FIELDS = (
    "country/region, role (batsman/bowler/all-rounder/wicket-keeper), batting hand, "
    "bowling style (pace vs spin, left/right arm), and per-format career stats: "
    "matches, runs, batting average, centuries, fifties, highest score, wickets, "
    "bowling average, best bowling, 5-wicket hauls, catches, stumpings"
)

# ---------------------------------------------------------------------------
# PROMPT VERSIONS — edit / append, then re-run with the new version number.
# ---------------------------------------------------------------------------

PROMPTS = {
    # v1 — naive baseline (what a first attempt looks like)
    1: """Generate {n} fun fantasy-cricket draft constraints for the {fmt} format.
Each constraint starts with "Only select players who...".
Make them interesting and varied. One per line, no numbering.""",

    # v2 — encode the rubric: measurable-only fields, ban not-measurable data,
    #      push OR/AND stat combos, target a moderate pool, require a keeper.
    2: """You are designing constraints for a fantasy-cricket DRAFT game. A constraint
is a one-line rule that filters which players a user may pick. Generate {n}
constraints for the {fmt} format.

THE GOAL: each constraint should be FUN — feasible, enforceable, and just hard
enough that a keen cricket fan has to think to find qualifying players.

YOU MAY ONLY reference data we actually store:
  {fields}

NEVER use anything we do NOT store (these make a constraint unenforceable):
  - where a performance happened (e.g. "a century in Australia / at Lord's / in Asia")
  - match context (e.g. "in a losing cause", "fifty in BOTH innings", "century AND
    wicket in the SAME match", "in a single match")
  - opponent-specific feats ("century against India")
  - debut year / age, career span, captaincy, World Cup participation, Man of the Match
  - sixes hit, ducks scored, strike rate, economy, batting position number

WHAT MAKES THEM FUN (lean heavily on these shapes):
  - OR-combinations of two stat thresholds across roles, e.g.
    "batting average above 40 OR bowling average below 30"
  - region + role/style combos, e.g. "spinners OR batsmen from the West Indies, Sri Lanka or Pakistan"
  - "did X but never Y" twists, e.g. "played 20+ matches but never scored a century"
  - handedness / bowling-style filters ("left-handed batsmen OR left-arm bowlers")

DIFFICULTY: aim for a pool that's pruned but not tiny — neither "almost everyone
qualifies" (too easy) nor "only a handful" (too hard). Avoid blanket filters like
"right-handed batsmen and right-arm bowlers" that keep most of the player pool.

BALANCE: the surviving pool must still allow a full XI — including at least one
wicket-keeper — so don't exclude keepers wholesale.

Output: exactly {n} constraints, one per line, each starting "Only select players who"
or "Only select <role/region>...". No numbering, no commentary.""",

    # v3 — fix v2's two leak patterns: (a) too-broad pools, (b) low-recall stat fields.
    3: """You are designing constraints for a fantasy-cricket DRAFT game. A constraint
is a one-line rule that filters which players a user may pick. Generate {n}
constraints for the {fmt} format.

THE GOAL: each constraint should be FUN — feasible, enforceable, and just hard
enough that a keen cricket fan has to think to find qualifying players.

YOU MAY ONLY reference these stored, EASILY-RECALLED attributes:
  - country / region (subcontinent, SENA, Asia, Caribbean, Africa, Oceania, Southern Hemisphere)
  - role (batsman, bowler, all-rounder, wicket-keeper)
  - batting hand (left / right), bowling style (pace/fast vs spin, left/right arm)
  - career stats: matches, runs, batting average, centuries, fifties, wickets,
    bowling average, 5-wicket hauls, catches, stumpings

DO NOT use (unenforceable OR hard to recall):
  - where/against whom a performance happened, match context ("losing cause",
    "both innings", "same match"), debut year/age, career span, captaincy,
    World Cup, Man of the Match, sixes, ducks, strike rate, economy, batting position
  - single-innings bests: "highest score", "best bowling figures" (nobody recalls these)

FUN SHAPES (use these):
  - OR-combinations of two stat thresholds across roles:
    "batting average above 40 OR bowling average below 30"
  - region + role/style combos: "spinners OR batsmen from the West Indies, Sri Lanka or Pakistan"
  - "did a lot of X but never Y" twists — BUT the X floor must be HIGH enough that
    the pool stays pruned (see difficulty rule)
  - handedness / bowling-style filters

DIFFICULTY — this is critical. Target a pool of roughly 30–180 qualifying players:
  - NOT a blanket filter that keeps most players (too easy). Avoid low thresholds.
  - For "played a lot but never achieved Y" twists, set the activity floor HIGH:
      {fmt}: at least {match_floor}+ matches (or {run_floor}+ runs) before the "but never..." part.
  - For two-clause OR constraints, make at least ONE clause genuinely selective so
    the union doesn't balloon past ~180.

BALANCE: the pool must still allow a full XI INCLUDING at least one wicket-keeper.
If a constraint would exclude all keepers (e.g. "left-arm bowlers OR batsmen from
England"), add a keeper-friendly branch or pick a stat keepers can also meet.

Output: exactly {n} constraints, one per line, each starting "Only select".
No numbering, no commentary.""",

    # v4 — v3 plus: every stat threshold must be SELECTIVE, and ban rare+rare combos.
    4: """You are designing constraints for a fantasy-cricket DRAFT game. A constraint
is a one-line rule that filters which players a user may pick. Generate {n}
constraints for the {fmt} format.

THE GOAL: each constraint should be FUN — feasible, enforceable, and just hard
enough that a keen cricket fan has to think to find qualifying players.

YOU MAY ONLY reference these stored, EASILY-RECALLED attributes:
  - country / region (subcontinent, SENA, Asia, Caribbean, Africa, Oceania, Southern Hemisphere)
  - role (batsman, bowler, all-rounder, wicket-keeper)
  - batting hand (left / right), bowling style (pace/fast vs spin, left/right arm)
  - career stats: matches, runs, batting average, centuries, fifties, wickets,
    bowling average, 5-wicket hauls, catches, stumpings

DO NOT use (unenforceable OR hard to recall):
  - where/against whom a performance happened, match context ("losing cause",
    "both innings", "same match"), debut year/age, career span, captaincy,
    World Cup, Man of the Match, sixes, ducks, strike rate, economy, batting position
  - single-innings bests: "highest score", "best bowling figures"

FUN SHAPES:
  - OR-combinations of two stat thresholds across roles
  - region + role/style combos
  - "did a lot of X but never Y" twists (X floor must be HIGH)
  - handedness / bowling-style filters

DIFFICULTY — target a pool of roughly 40–170 qualifying players. TWO HARD RULES:

  (1) EVERY stat threshold must be SELECTIVE on its own — it must exclude a real
      chunk of players. Use values around these "meaningful" marks for {fmt}:
        batting average: above {bat_hi} (good) — never below {bat_lo} as a *qualifier*
        bowling average: below {bowl_lo} (good) — never above {bowl_hi} as a *qualifier*
        runs: {run_floor}+      wickets: {wkt_floor}+      matches: {match_floor}+
      Do NOT pair a region/role clause with a near-useless stat like "batting
      average above 20" or "50+ matches" — that keeps almost everyone.

  (2) Do NOT combine two RARE conditions (e.g. "5+ centuries OR 20+ five-wicket
      hauls", "150+ matches OR bowling average below 15") — the pool collapses
      below 30. At most ONE clause may be demanding; the other should be moderate.

BALANCE: the pool must allow a full XI INCLUDING at least one wicket-keeper. If a
constraint would exclude all keepers, add a keeper-friendly branch.

Output: exactly {n} constraints, one per line, each starting "Only select".
No numbering, no commentary.""",
}

# per-format floors injected into v3 to keep "but never..." twists selective
FLOORS = {"Test": (40, 3000), "ODI": (100, 3000), "T20I": (40, 1000)}
# per-format "meaningful" stat marks for v4 (bat_hi, bat_lo, bowl_lo, bowl_hi, wkt_floor)
MARKS = {
    "Test": dict(bat_hi=42, bat_lo=30, bowl_lo=28, bowl_hi=40, wkt_floor=100),
    "ODI":  dict(bat_hi=38, bat_lo=28, bowl_lo=28, bowl_hi=38, wkt_floor=100),
    "T20I": dict(bat_hi=32, bat_lo=22, bowl_lo=24, bowl_hi=34, wkt_floor=40),
}


def generate(version, fmt, n):
    mf, rf = FLOORS.get(fmt, (40, 2000))
    prompt = PROMPTS[version].format(n=n, fmt=fmt, fields=STORED_FIELDS,
                                     match_floor=mf, run_floor=rf,
                                     **MARKS.get(fmt, MARKS["Test"]))
    raw = chat(messages=[{"role": "user", "content": prompt}], max_tokens=900, model=GEN_MODEL)
    lines = []
    for ln in raw.splitlines():
        ln = ln.strip()
        ln = re.sub(r"^\s*[\d]+[\.\)]\s*", "", ln)      # strip numbering
        ln = re.sub(r"^[-*]\s*", "", ln)                 # strip bullets
        if ln.lower().startswith("only select"):
            lines.append(ln)
    return lines


def main():
    version = int(sys.argv[1]) if len(sys.argv) > 1 else 2
    n = int(sys.argv[2]) if len(sys.argv) > 2 else N_DEFAULT
    formats = ["Test", "ODI", "T20I"]

    all_scored = []
    for fmt in formats:
        cons = generate(version, fmt, n)
        for c in cons:
            all_scored.append(score(c, fmt))

    dist = {"very-fun": 0, "moderate-fun": 0, "no-fun": 0}
    for s in all_scored:
        dist[s["fun"]] += 1
    total = len(all_scored)

    print(f"\n{'='*92}\nPROMPT v{version}  —  {total} constraints generated & scored")
    print(f"  very-fun: {dist['very-fun']}   moderate-fun: {dist['moderate-fun']}   no-fun: {dist['no-fun']}")
    good = dist["very-fun"] + dist["moderate-fun"]
    print(f"  fun-rate (very+moderate): {good}/{total} = {100*good/max(total,1):.0f}%   "
          f"very-fun-rate: {100*dist['very-fun']/max(total,1):.0f}%\n{'='*92}")

    for fun in ("very-fun", "moderate-fun", "no-fun"):
        rows = [s for s in all_scored if s["fun"] == fun]
        if not rows:
            continue
        print(f"\n----- {fun.upper()} ({len(rows)}) -----")
        for s in rows:
            print(f"[{s['format']:4}] q={s['qualified']:3} {s['measurability']:14} "
                  f"diff={s['difficulty']:13} role={'Y' if s['role_ok'] else 'N'} | {s['constraint'][:78]}")

    json.dump(all_scored, open(os.path.join(os.path.dirname(__file__), "output", f"gen_loop_v{version}_output.json"), "w"), indent=2)
    print(f"\nSaved -> gen_loop_v{version}_output.json")


if __name__ == "__main__":
    main()
