import sys, os; sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # allow imports from repo root
#!/usr/bin/env python3
"""
Constraint rubric eval — runs every existing constraint through the programmatic
checker against the full player DB and reports the OBJECTIVE metrics:

  - Feasibility:  # players who qualify (checker -> True)
  - Role spread:  do qualifiers include batsmen, bowlers and a keeper?
  - Determinacy:  how many players the code could decide vs. needs LLM (None)

Recall / Difficulty / Measurability are judgment calls layered on top of this
(see EVALS.md) — this script supplies the hard numbers feasibility & role
reasonability are graded on.
"""
import json
from collections import Counter

from constraints import CONSTRAINTS
from constraint_checker import validate_constraint

FEASIBILITY_FLOOR = 30

players = json.load(open("data/players.json"))


def role_bucket(role):
    r = (role or "").lower()
    if "keeper" in r:
        return "keeper"
    if "bowler" in r:
        return "bowler"
    if "all" in r:
        return "allrounder"
    return "batsman"


def analyze(constraint, fmt):
    pool = [p for p in players if fmt in p.get("formats", {})]
    qualified, rejected, undetermined = [], 0, 0
    for p in pool:
        try:
            res = validate_constraint(p, constraint, fmt)
        except Exception:
            res = None
        if res is None:
            undetermined += 1
            continue
        is_valid, _ = res
        if is_valid:
            qualified.append(p)
        else:
            rejected += 1

    roles = Counter(role_bucket(p.get("role")) for p in qualified)
    # role reasonability: need batting cover, bowling cover, and a keeper
    has_bat = roles["batsman"] + roles["allrounder"] + roles["keeper"] >= 6
    has_bowl = roles["bowler"] + roles["allrounder"] >= 4
    has_keep = roles["keeper"] >= 1
    role_ok = has_bat and has_bowl and has_keep

    return {
        "qualified": len(qualified),
        "rejected": rejected,
        "undetermined": undetermined,
        "pool": len(pool),
        "roles": dict(roles),
        "role_ok": role_ok,
        "feasible_by_code": len(qualified) >= FEASIBILITY_FLOOR,
    }


out = {}
for fmt, clist in CONSTRAINTS.items():
    print(f"\n{'='*100}\n{fmt}  ({len(clist)} constraints)\n{'='*100}")
    out[fmt] = []
    for i, c in enumerate(clist, 1):
        a = analyze(c, fmt)
        out[fmt].append({"constraint": c, **a})
        # flag when the checker punts to LLM for most players
        llm = a["undetermined"]
        det = a["pool"] - llm
        tag = "LLM" if llm > a["pool"] * 0.5 else "   "
        feas = "Y" if a["feasible_by_code"] else ("?" if llm > a["pool"]*0.5 else "N")
        rk = "Y" if a["role_ok"] else "N"
        print(f"{i:2}. [{tag}] qual={a['qualified']:3} rej={a['rejected']:3} "
              f"llm={llm:3} | feas={feas} role={rk} {dict(a['roles'])}")
        print(f"      {c[:92]}")

json.dump(out, open(os.path.join(os.path.dirname(__file__), "output", "eval_constraints_output.json"), "w"), indent=2)
print("\nSaved -> eval_constraints_output.json")
