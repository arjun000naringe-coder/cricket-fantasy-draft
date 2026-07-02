import sys, os; sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # allow imports from repo root
#!/usr/bin/env python3
"""India XI vs Australia XI — 7-Test series across hand-picked global venues."""
import json
import time
from scraper import load_players
import cricket_engine_v1 as E
import match_simulator as ms
from llm_client import chat

players = {p["name"]: p for p in load_players()}

INDIA = ["Sunil Gavaskar", "Virender Sehwag", "Rahul Dravid", "Sachin Tendulkar",
         "Virat Kohli", "VVS Laxman", "MS Dhoni", "Kapil Dev",
         "Ravichandran Ashwin", "Anil Kumble", "Jasprit Bumrah"]
AUS = ["Matthew Hayden", "David Warner", "Ricky Ponting", "Stephen Rodger Waugh",
       "Michael Clarke", "Adam Gilchrist", "Shane Warne", "Pat Cummins",
       "Mitchell Starc", "Glenn McGrath", "Nathan Lyon"]

india = [players[n] for n in INDIA]
aus = [players[n] for n in AUS]

# 7 venues: 2 subcontinent spin, 2 Aus pace, 1 SA pace, 2 England swing
VENUES = [
    "MA Chidambaram Stadium, Chennai",   # India — turning
    "Galle International Stadium",        # Sri Lanka — big spin
    "WACA Ground, Perth",                # Australia — express pace
    "The Gabba, Brisbane",               # Australia — pace & bounce
    "The Wanderers, Johannesburg",       # South Africa — pace & bounce
    "Lord's, London",                    # England — swing
    "Headingley, Leeds",                 # England — seam & swing
]

# 1) Run the authoritative engine for all 7 (instant)
matches = []
for i, venue in enumerate(VENUES, 1):
    m = E.simulate_test(india, aus, "India XI", "Australia XI", venue)
    matches.append((i, venue, m))

# 2) One vivid match-report narration per match, in parallel
def innings_brief(m):
    out = []
    for inn in m["innings"]:
        out.append(f"{inn['batting_team']} {inn['total']}/{inn['wickets']} "
                   f"(top: {ms._render_bat_top(inn, 2)}; bowl: {ms._render_bowl_top(inn, 2)})")
    return "\n".join(out)

def narr_job(args):
    i, venue, m = args
    facts = (f"{m['toss']}\n{innings_brief(m)}\nRESULT: {m['result_text']}\n"
             f"PLAYER OF THE MATCH: {m['potm']['name']} ({m['potm']['reason']})")
    prompt = (f"Write a vivid 4-5 sentence Test match report for a game at {venue}.\n"
              f"Pitch: {m['pitch']['desc']}.\n"
              f"Confirmed facts — do not contradict, do not invent players/numbers:\n{facts}\n\n"
              f"Show clearly how the pitch and conditions shaped the contest "
              f"(spin vs pace, swing, bounce). No markdown. Return ONLY the prose report.")
    try:
        return i, chat(messages=[{"role": "user", "content": prompt}],
                       system=ms.SYSTEM_PROMPT, max_tokens=320, model=ms.SIM_MODEL).strip()
    except Exception as e:
        return i, ""

from concurrent.futures import ThreadPoolExecutor
t0 = time.time()
with ThreadPoolExecutor(max_workers=7) as ex:
    reports = dict(ex.map(narr_job, matches))
elapsed = time.time() - t0

# 3) Series aggregate
agg = E.aggregate_series("India XI", "Australia XI", [m for _, _, m in matches])

# 4) Print detailed summaries
def card(inn):
    bats = sorted(inn["batting"], key=lambda b: b["runs"], reverse=True)[:3]
    bowls = [b for b in inn["bowling"] if b["wickets"] > 0][:3]
    b = ", ".join(f"{x['name']} {x['runs']}{'' if x['out'] else '*'}({x['balls']})" for x in bats)
    w = ", ".join(f"{x['name']} {x['wickets']}/{x['runs']}" for x in bowls)
    return b, w

print(f"INDIA XI: {', '.join(INDIA)}")
print(f"AUSTRALIA XI: {', '.join(AUS)}")
print(f"\n[7 Tests simulated; narration {elapsed:.0f}s]\n")

out = {"india": INDIA, "australia": AUS, "matches": [], "series": None}
for i, venue, m in matches:
    print("=" * 78)
    print(f"MATCH {i} — {venue}")
    print(f"Pitch: {m['pitch']['desc']}")
    print(f"Toss: {m['toss']}")
    labels = ["1st innings", "2nd innings", "3rd innings", "4th innings"]
    for j, inn in enumerate(m["innings"]):
        b, w = card(inn)
        print(f"  {labels[j]}: {inn['batting_team']} {inn['total']}/{inn['wickets']} ({inn['overs']} ov)")
        print(f"      bat: {b}")
        if w:
            print(f"      bowl: {w}")
    print(f"  RESULT: {m['result_text']}")
    print(f"  PLAYER OF THE MATCH: {m['potm']['name']} ({m['potm']['reason']})")
    print(f"\n  {reports.get(i,'')}\n")
    out["matches"].append({"match": i, "venue": venue, "pitch": m["pitch"]["desc"],
                           "result": m["result_text"], "potm": m["potm"],
                           "innings": [{"team": inn["batting_team"], "total": inn["total"],
                                        "wkts": inn["wickets"], "overs": inn["overs"]} for inn in m["innings"]],
                           "report": reports.get(i, "")})

print("=" * 78)
w = agg["wins"]
sw = agg["series_winner"] or "Series drawn"
print(f"SERIES RESULT: {sw}  ({w['India XI']}-{w['Australia XI']}" + (f", {agg['draws']} drawn" if agg['draws'] else "") + ")")
pos = agg["player_of_series"]
print(f"PLAYER OF THE SERIES: {pos['name']} ({pos['runs']} runs, {pos['wickets']} wickets)")
out["series"] = {"winner": sw, "wins": w, "draws": agg["draws"], "player_of_series": pos}

with open("eval_indaus_output.json", "w") as f:
    json.dump(out, f, indent=2)
