import sys, os; sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # allow imports from repo root
#!/usr/bin/env python3
"""
Automated Fun-scorer for draft constraints (implements the EVALS.md rubric).

Given a constraint string + format, returns the 6 rubric metrics:
  feasibility, recall, difficulty, role_reasonability, measurability, fun

Objective metrics (feasibility, role) come from running the real checker over the
full DB. The judgment metrics (recall, measurability) are approximated with
keyword classifiers tuned to the stored player schema, so the loop can grade
itself without a human in the loop.
"""
import json
import re
from collections import Counter

from constraint_checker import validate_constraint

players = json.load(open("data/players.json"))
FEASIBILITY_FLOOR = 30

# --- vocab tied to what we actually store / can reliably get -----------------

# event/context data we DON'T store and can't reliably get even for stars
NOT_MEASURABLE = [
    r"\bin australia\b", r"\bin england\b", r"\bin india\b", r"\bin asia\b",
    r"losing cause", r"both innings", r"same (?:match|test|odi|t20i|game)",
    r"against (?:india|australia|england|pakistan|south africa|new zealand)",
    r"\bduck", r"\bsix(?:es)?\b", r"\bcontinent", r"different countries",
    r"in a single (?:test|odi|t20i|match|game)", r"\bhat-?trick",
    r"\bstrike rate\b", r"\beconomy\b", r"\bpartnership",
]
# documented but fringe-shaky facts (LLM right for stars, wrong for the rest)
HIGH_RISK = [
    r"debut", r"\bcaptain", r"world cup", r"lord's", r"man of the match",
    r"\bmom\b", r"career span", r"semi.?final", r"knockout", r"turning \d+",
    r"before the year", r"between \d{4}", r"after \d{4}", r"won a test series",
]
# stored / directly checkable signal -> measurable + good recall
MEASURABLE_HI_RECALL = [
    r"average", r"centur", r"hundred", r"\bwickets?\b", r"\bruns?\b",
    r"left-handed", r"right-handed", r"left-arm", r"right-arm", r"\bspin",
    r"\bpace\b", r"\bfast\b", r"subcontinent", r"\bsena\b", r"\basia",
    r"all-rounder", r"wicket-keeper", r"\bkeeper", r"fift", r"\bmatches\b",
    r"\btests\b", r"\bodis\b", r"\bt20is\b", r"five-wicket", r"5-wicket",
    r"caribbean", r"africa", r"oceania", r"southern hemisphere",
    r"catches", r"stumpings",
]


def _role_bucket(role):
    r = (role or "").lower()
    if "keeper" in r:
        return "keeper"
    if "bowler" in r:
        return "bowler"
    if "all" in r:
        return "allrounder"
    return "batsman"


def _objective(constraint, fmt):
    """Feasibility + role spread from the real checker."""
    pool = [p for p in players if fmt in p.get("formats", {})]
    qualified, undetermined = [], 0
    for p in pool:
        try:
            res = validate_constraint(p, constraint, fmt)
        except Exception:
            res = None
        if res is None:
            undetermined += 1
        elif res[0]:
            qualified.append(p)
    roles = Counter(_role_bucket(p.get("role")) for p in qualified)
    role_ok = (roles["batsman"] + roles["allrounder"] + roles["keeper"] >= 6
               and roles["bowler"] + roles["allrounder"] >= 4
               and roles["keeper"] >= 1)
    return len(qualified), undetermined, dict(roles), role_ok


def _measurability(cl):
    if any(re.search(p, cl) for p in NOT_MEASURABLE):
        return "not-measurable"
    if any(re.search(p, cl) for p in HIGH_RISK):
        return "high-risk"
    if any(re.search(p, cl) for p in MEASURABLE_HI_RECALL):
        return "measurable"
    return "low-risk"   # role/position-ish, inferable


def _recall(cl, meas):
    if meas in ("not-measurable",):
        return "low"
    if meas == "high-risk":
        return "medium"
    # measurable: averages/centuries/region/hand/role read as high recall
    if any(re.search(p, cl) for p in MEASURABLE_HI_RECALL):
        return "high"
    return "medium"


def score(constraint, fmt):
    cl = constraint.lower()
    qualified, undetermined, roles, role_ok = _objective(constraint, fmt)
    meas = _measurability(cl)

    # feasibility: trust the checker only when it could actually decide most players
    pool = sum(1 for p in players if fmt in p.get("formats", {}))
    decided = pool - undetermined
    if meas in ("not-measurable", "high-risk"):
        feasible = None            # can't enforce -> feasibility moot
    elif qualified >= FEASIBILITY_FLOOR:
        feasible = True            # qualified is a true lower bound: >=30 IS feasible
    elif undetermined > pool * 0.5:
        feasible = None            # checker couldn't decide most -> genuinely unknown
    else:
        feasible = False           # checker decided the pool, fewer than 30 qualify

    # difficulty from pool size (only meaningful when measurable & feasible)
    if feasible is None or not feasible:
        difficulty = "too-difficult"
    elif qualified > 200:
        difficulty = "easy"
    else:
        difficulty = "moderate"

    recall = _recall(cl, meas)

    # --- derive fun (EVALS.md rule) ---
    if meas in ("not-measurable", "high-risk") or feasible is None or not feasible \
            or difficulty == "too-difficult":
        fun = "no-fun"
    elif difficulty == "moderate" and meas in ("measurable", "low-risk") \
            and recall in ("high", "medium") and role_ok:
        fun = "very-fun"
    else:
        fun = "moderate-fun"

    return {
        "constraint": constraint, "format": fmt,
        "qualified": qualified, "undetermined": undetermined, "roles": roles,
        "feasible": feasible, "recall": recall, "difficulty": difficulty,
        "role_ok": role_ok, "measurability": meas, "fun": fun,
    }


if __name__ == "__main__":
    # sanity check against a few known constraints
    samples = [
        ("Only select players with a Test batting average above 40 OR bowling average below 30", "Test"),
        ("Only select players who have scored a century or taken a 5-wicket haul in Australia", "Test"),
        ("Only select right-handed batsmen and right-arm bowlers only — no lefties allowed", "Test"),
        ("Only select players who have hit at least 10 sixes in Test cricket", "Test"),
    ]
    for c, f in samples:
        s = score(c, f)
        print(f"{s['fun']:13} | feas={s['feasible']} q={s['qualified']:3} "
              f"diff={s['difficulty']:13} meas={s['measurability']:14} | {c[:60]}")
