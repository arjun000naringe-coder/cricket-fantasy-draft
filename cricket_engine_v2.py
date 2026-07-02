"""
Authoritative cricket simulation engine (v2 — the only engine).

Code decides every outcome — innings totals, per-player scorecards, wickets,
results, margins, follow-ons, draws and Player of the Match — from player
career stats, modulated by venue/pitch conditions. The LLM layer (in
match_simulator) only narrates the scorecards this engine produces.

Self-contained: the pitch profiles, toss, day mapping, POTM and series
aggregation originally in cricket_engine.py (v1) are folded in below; v1 is
archived at archive/cricket_engine_v1.py. On top of the v1 base this engine
adds:

  Fix 1  — Bayesian regression of bat_avg / bowl_avg toward pool means.
  Couple — batting mean depends on the opposition attack (damped by BETA).
  Fix 2  — role-based bowler eligibility, an over budget, and a bowling card
           whose wickets/overs/runs are derived from records (not random noise).

See MATCH_ENGINE_REHASH_SPEC.md for the full design and rule ledger.
"""

import random

# ---------------------------------------------------------------------------
# Pitch profiles  (conditions modify OUTCOMES, not just narrative)
#   pace / spin : multipliers on a bowler's share of wickets by type
#   bat         : scoring-ease multiplier on totals
#   deteriorate : extra spin weighting added per subsequent innings (Test wear)
#   desc        : narrator-facing description of the surface
# ---------------------------------------------------------------------------

_COUNTRY_PITCH = {
    "India":        dict(pace=0.85, spin=1.35, bat=1.05, deteriorate=0.12,
                         desc="dry surface that grips and turns more as the match wears on; spinners are central"),
    "Australia":    dict(pace=1.30, spin=0.85, bat=1.00, deteriorate=0.05,
                         desc="hard, bouncy, true surface with pace and carry; fast bowlers thrive"),
    "England":      dict(pace=1.30, spin=0.80, bat=0.92, deteriorate=0.05,
                         desc="green-tinged surface under overcast skies; seam and swing dominate"),
    "South Africa": dict(pace=1.32, spin=0.80, bat=0.95, deteriorate=0.05,
                         desc="quick, bouncy pitch with steep carry; seamers are dangerous"),
    "Pakistan":     dict(pace=1.00, spin=1.20, bat=1.05, deteriorate=0.10,
                         desc="flat early then slow and dry; spin and reverse swing come into play later"),
    "Sri Lanka":    dict(pace=0.80, spin=1.42, bat=1.00, deteriorate=0.14,
                         desc="dry, humid conditions with sharp turn; spinners dictate terms"),
    "West Indies":  dict(pace=1.20, spin=0.95, bat=0.98, deteriorate=0.07,
                         desc="pace-friendly with variable bounce"),
    "New Zealand":  dict(pace=1.25, spin=0.85, bat=0.95, deteriorate=0.05,
                         desc="seam-friendly surface with a breeze and lateral movement"),
    "Bangladesh":   dict(pace=0.80, spin=1.45, bat=1.00, deteriorate=0.14,
                         desc="slow, low pitch that takes rank turn; spinners dominate"),
    "UAE":          dict(pace=0.90, spin=1.30, bat=1.00, deteriorate=0.12,
                         desc="slow, low and tired surface that aids spin"),
}

# Venue keyword overrides (most specific wins). Keyword matched in venue string.
_VENUE_OVERRIDES = {
    "WACA":        dict(pace=1.45, spin=0.70, bat=1.00, desc="the fastest, bounciest deck in world cricket; express pace rules"),
    "Perth":       dict(pace=1.45, spin=0.70, bat=1.00, desc="raw pace and steep bounce; a fast bowler's paradise"),
    "Gabba":       dict(pace=1.35, spin=0.80, desc="bouncy and quick, especially early"),
    "Galle":       dict(pace=0.68, spin=1.60, bat=1.00, deteriorate=0.17, desc="a spinner's haven that turns square from day two"),
    "Chinnaswamy": dict(pace=0.95, spin=1.15, bat=1.18, desc="a flat, high-scoring batting belter at altitude"),
    "Wankhede":    dict(pace=0.95, spin=1.25, bat=1.08, desc="true bounce early then sharp turn; aids spin later"),
    "Sharjah":     dict(pace=0.85, spin=1.35, bat=0.98, desc="slow, low and well-worn; tailor-made for spin"),
    "Lord's":      dict(pace=1.30, spin=0.82, bat=0.95, desc="the famous slope with seam and swing under cloud"),
}

_SPIN_WORDS = ("spin", "orthodox", "legbreak", "leg break", "offbreak", "off break",
               "off-break", "chinaman", "wrist", "googly", "slow left")
_PACE_WORDS = ("fast", "medium", "seam", "swing", "pace", "quick")


def get_pitch(venue):
    """Resolve a pitch profile from a venue string."""
    for kw, prof in _VENUE_OVERRIDES.items():
        if kw.lower() in venue.lower():
            base = dict(_COUNTRY_PITCH.get(_country_for_venue(venue), _COUNTRY_PITCH["India"]))
            base.update(prof)
            return base
    country = _country_for_venue(venue)
    return dict(_COUNTRY_PITCH.get(country, _COUNTRY_PITCH["India"]))


def country_pitch_desc(country):
    """Narrator-facing pitch description for a venue country (pre-draft brief)."""
    prof = _COUNTRY_PITCH.get(country)
    return prof["desc"] if prof else None


_VENUE_CITY_COUNTRY = {
    "Mumbai": "India", "Kolkata": "India", "Bangalore": "India", "Bengaluru": "India",
    "Chennai": "India", "Ahmedabad": "India", "Delhi": "India", "Wankhede": "India",
    "Eden Gardens": "India", "Chinnaswamy": "India", "Chidambaram": "India", "Modi": "India",
    "Melbourne": "Australia", "Sydney": "Australia", "Gabba": "Australia", "Brisbane": "Australia",
    "Adelaide": "Australia", "WACA": "Australia", "Perth": "Australia",
    "Lord's": "England", "Oval": "England", "Old Trafford": "England", "Manchester": "England",
    "Edgbaston": "England", "Birmingham": "England", "Headingley": "England", "Leeds": "England", "London": "England",
    "Newlands": "South Africa", "Cape Town": "South Africa", "Wanderers": "South Africa",
    "Johannesburg": "South Africa", "Centurion": "South Africa", "Kingsmead": "South Africa", "Durban": "South Africa",
    "Karachi": "Pakistan", "Lahore": "Pakistan", "Rawalpindi": "Pakistan", "Gaddafi": "Pakistan",
    "Colombo": "Sri Lanka", "Galle": "Sri Lanka", "Pallekele": "Sri Lanka", "Premadasa": "Sri Lanka",
    "Barbados": "West Indies", "Jamaica": "West Indies", "Trinidad": "West Indies",
    "Kensington": "West Indies", "Sabina": "West Indies", "Queen's Park": "West Indies",
    "Wellington": "New Zealand", "Christchurch": "New Zealand", "Auckland": "New Zealand",
    "Basin Reserve": "New Zealand", "Hagley": "New Zealand", "Eden Park": "New Zealand",
    "Dhaka": "Bangladesh", "Chittagong": "Bangladesh", "Sher-e-Bangla": "Bangladesh", "Zahur": "Bangladesh",
    "Dubai": "UAE", "Abu Dhabi": "UAE", "Sharjah": "UAE",
}


def _country_for_venue(venue):
    for city, country in _VENUE_CITY_COUNTRY.items():
        if city.lower() in venue.lower():
            return country
    return "India"


# ---------------------------------------------------------------------------
# Player helpers / format tuning
# ---------------------------------------------------------------------------

def _fmt(player, game_format):
    return player.get("formats", {}).get(game_format, {})


def _num(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def bowler_type(player):
    style = (player.get("bowl_style") or "").lower()
    role = (player.get("role") or "").lower()
    text = style + " " + role
    if any(w in text for w in _SPIN_WORDS):
        return "spin"
    if any(w in text for w in _PACE_WORDS):
        return "pace"
    # Fall back by role: a generic 'bowler' with no style -> treat as pace
    return "pace"


_FORMAT = {
    "Test": dict(run_rate=3.2, max_overs_per_innings=None),
    "ODI":  dict(run_rate=5.7, max_overs_per_innings=50),
    "T20I": dict(run_rate=8.2, max_overs_per_innings=20),
}


def _balls_faced(runs, game_format):
    if game_format == "Test":
        sr = random.uniform(45, 65)
    elif game_format == "ODI":
        sr = random.uniform(75, 105)
    else:
        sr = random.uniform(115, 165)
    return max(1, int(runs / (sr / 100.0)) + random.randint(0, 6))


def _bat_line(p, runs, balls, out):
    return {"name": p["name"], "runs": runs, "balls": balls, "out": out}


def _toss(team1_name, team2_name, game_format, pitch):
    winner = random.choice([team1_name, team2_name])
    # bowl-first bias on seamer/overcast decks, bat-first on flat tracks
    bowl_bias = 0.5
    if pitch.get("pace", 1) > 1.2:
        bowl_bias = 0.62
    if pitch.get("bat", 1) > 1.1:
        bowl_bias = 0.4
    decision = "bowl" if random.random() < bowl_bias else "bat"
    return winner, decision


def _test_chase_result(chasing_name, defending_name, inn4, target, overs_used, overs_total):
    if inn4["chase_done"]:
        return chasing_name, f"{10 - inn4['wickets']} wickets"
    if overs_used >= overs_total:
        return None, None  # time ran out -> draw
    if inn4["wickets"] >= 10:
        return defending_name, f"{target - 1 - inn4['total']} runs"
    return None, None  # survived / drawn


def _map_to_days(innings):
    """Slice the innings timeline into ~90-over days for day-by-day reveal."""
    PER_DAY = 90.0
    timeline = []
    for idx, inn in enumerate(innings):
        timeline.append((idx, inn["overs"]))
    days = []
    day_num = 1
    cur_innings = set()
    boundary = PER_DAY
    running = 0.0
    for idx, ov in timeline:
        running += ov
        cur_innings.add(idx)
        while running >= boundary and day_num < 5:
            days.append({"day": day_num, "through_overs": round(boundary, 0),
                         "innings_in_play": sorted(cur_innings)})
            day_num += 1
            boundary += PER_DAY
            cur_innings = {idx}
    days.append({"day": day_num, "through_overs": round(running, 0),
                 "innings_in_play": sorted(cur_innings)})
    # cap at 5 days
    return days[:5]


# ---------------------------------------------------------------------------
# Player of the Match / Series (computed, not invented)
# ---------------------------------------------------------------------------

def _impact(runs, wkts):
    return runs + 22 * wkts


def compute_potm(innings, winner):
    agg = {}   # name -> [runs, wkts, team]
    for inn in innings:
        for b in inn["batting"]:
            e = agg.setdefault(b["name"], [0, 0, inn["batting_team"]])
            e[0] += b["runs"]
        for bo in inn["bowling"]:
            e = agg.setdefault(bo["name"], [0, 0, inn["bowling_team"]])
            e[1] += bo["wickets"]
    best, best_score = None, -1
    for name, (runs, wkts, team) in agg.items():
        score = _impact(runs, wkts)
        if winner and team == winner:
            score *= 1.25
        if score > best_score:
            best, best_score = name, score
            best_stat = (runs, wkts)
    if not best:
        return None
    runs, wkts = best_stat
    bits = []
    if runs:
        bits.append(f"{runs} runs")
    if wkts:
        bits.append(f"{wkts} wickets")
    return {"name": best, "reason": " & ".join(bits) or "all-round contribution"}


def test_day_cards(match):
    """Slice a finished Test into up to 5 day cards for the day-by-day reveal.

    Innings totals/overs are interpolated across ~90-over days so each card has a
    believable stumps score and the performers who were active that day.
    """
    innings = match["innings"]
    starts, t = [], 0.0
    for inn in innings:
        starts.append(t)
        t += inn["overs"]
    match_end = t
    PER_DAY = 90.0

    # per-innings dismissal fall-overs (absolute), evenly spaced
    falls = []  # list per innings of [(fall_over_abs, batline), ...]
    for idx, inn in enumerate(innings):
        dism = [b for b in inn["batting"] if b["out"]]
        n = max(len(dism), 1)
        fl = []
        for k, b in enumerate(dism):
            fo = starts[idx] + inn["overs"] * (k + 0.7) / n
            fl.append((fo, b))
        falls.append(fl)

    def innings_state_at(idx, day_end):
        inn = innings[idx]
        s, e = starts[idx], starts[idx] + inn["overs"]
        team = inn["batting_team"]
        if day_end >= e - 0.01:  # innings complete by now
            if inn["wickets"] >= 10:
                return f"{team} {inn['total']} all out"
            if inn.get("chase_done"):
                return f"{team} {inn['total']}/{inn['wickets']}"
            return f"{team} {inn['total']}/{inn['wickets']} (declared)"
        # in progress
        frac = max(0.0, min(1.0, (day_end - s) / max(inn["overs"], 0.1)))
        runs = int(round(inn["total"] * frac))
        wk = sum(1 for fo, _ in falls[idx] if fo <= day_end)
        ov = round(day_end - s, 1)
        return f"{team} {runs}/{wk} ({ov} ov)"

    cards = []
    for d in range(1, 6):
        day_start, day_end = (d - 1) * PER_DAY, d * PER_DAY
        if day_start >= match_end:
            break
        day_end = min(day_end, match_end)
        in_play = [idx for idx, inn in enumerate(innings)
                   if starts[idx] < day_end - 0.01 and starts[idx] + inn["overs"] > day_start + 0.01]
        states = [innings_state_at(idx, day_end) for idx in in_play]

        # performers active in this day window
        bat_today, bowl_today = {}, {}
        for idx in in_play:
            inn = innings[idx]
            for fo, b in falls[idx]:
                if day_start < fo <= day_end + 0.01:
                    bat_today[b["name"]] = bat_today.get(b["name"], 0) + b["runs"]
            # credit bowlers proportionally to wickets falling in window
            window_w = sum(1 for fo, _ in falls[idx] if day_start < fo <= day_end + 0.01)
            tot_w = max(len([1 for fo, _ in falls[idx]]), 1)
            for bo in inn["bowling"]:
                if bo["wickets"]:
                    share = bo["wickets"] * window_w / tot_w
                    if share >= 0.5:
                        bowl_today[bo["name"]] = bowl_today.get(bo["name"], 0) + int(round(share))
        completed = [idx for idx in in_play
                     if starts[idx] + innings[idx]["overs"] <= day_end + 0.01]
        cards.append({
            "day": d,
            "stumps": states,
            "in_play": in_play,
            "completed": completed,
            "top_bat": sorted(bat_today.items(), key=lambda x: -x[1])[:2],
            "top_bowl": sorted(bowl_today.items(), key=lambda x: -x[1])[:2],
            "is_last": day_end >= match_end - 0.01,
        })
    if cards:
        cards[-1]["is_last"] = True
    return cards


# ---------------------------------------------------------------------------
# Fantasy points (Dream11-lite, derived from the engine's scorecards)
#
# Batting : 1 pt/run · +8 at a fifty, +24 total at a hundred (per innings)
#           · −2 for a duck (out for 0)
# Bowling : 25 pts/wicket · +8 for a 3-for, +16 for a 5-for (per innings)
#           · limited overs only: economy vs the format's par run rate
#             (≥2 overs bowled): −2 to +6
# POTM    : +25
#
# Fielding and Test strike-rate bonuses are intentionally omitted — the engine
# does not simulate catches or credible Test scoring tempo, and points must
# only reward what the simulation actually decides.
# ---------------------------------------------------------------------------

def compute_fantasy_points(match):
    fmt = match.get("format", "Test")
    par = _FORMAT.get(fmt, _FORMAT["Test"])["run_rate"]
    players = {}

    def entry(name, team):
        return players.setdefault(name, {"name": name, "team": team,
                                         "runs": 0, "wickets": 0, "points": 0})

    for inn in match["innings"]:
        for b in inn["batting"]:
            e = entry(b["name"], inn["batting_team"])
            e["runs"] += b["runs"]
            pts = b["runs"]
            if b["runs"] >= 100:
                pts += 24
            elif b["runs"] >= 50:
                pts += 8
            if b["runs"] == 0 and b["out"]:
                pts -= 2
            e["points"] += pts
        for bo in inn["bowling"]:
            e = entry(bo["name"], inn["bowling_team"])
            e["wickets"] += bo["wickets"]
            pts = 25 * bo["wickets"]
            if bo["wickets"] >= 5:
                pts += 16
            elif bo["wickets"] >= 3:
                pts += 8
            if fmt != "Test" and bo["overs"] >= 2:
                econ = bo["runs"] / bo["overs"]
                if econ <= par - 2:
                    pts += 6
                elif econ <= par - 1:
                    pts += 4
                elif econ >= par + 2:
                    pts -= 4
                elif econ >= par + 1:
                    pts -= 2
            e["points"] += pts

    potm = match.get("potm")
    if potm and potm["name"] in players:
        players[potm["name"]]["points"] += 25

    rows = sorted(players.values(), key=lambda r: -r["points"])
    team_totals = {}
    for r in rows:
        team_totals[r["team"]] = team_totals.get(r["team"], 0) + r["points"]
    return {"players": rows, "team_totals": team_totals}


def aggregate_fantasy(match_fantasies):
    """Sum per-match fantasy tables into a series leaderboard."""
    players, team_totals = {}, {}
    for f in match_fantasies:
        for r in f["players"]:
            e = players.setdefault(r["name"], {"name": r["name"], "team": r["team"],
                                               "runs": 0, "wickets": 0, "points": 0})
            e["runs"] += r["runs"]
            e["wickets"] += r["wickets"]
            e["points"] += r["points"]
        for team, pts in f["team_totals"].items():
            team_totals[team] = team_totals.get(team, 0) + pts
    rows = sorted(players.values(), key=lambda r: -r["points"])
    return {"players": rows, "team_totals": team_totals}


def aggregate_series(team1_name, team2_name, match_results):
    wins = {team1_name: 0, team2_name: 0}
    draws = 0
    agg = {}  # name -> [runs, wkts, team]
    for m in match_results:
        w = m.get("winner")
        if w in wins:
            wins[w] += 1
        else:
            draws += 1
        for inn in m["innings"]:
            for b in inn["batting"]:
                agg.setdefault(b["name"], [0, 0, inn["batting_team"]])[0] += b["runs"]
            for bo in inn["bowling"]:
                agg.setdefault(bo["name"], [0, 0, inn["bowling_team"]])[1] += bo["wickets"]
    if wins[team1_name] > wins[team2_name]:
        series_winner = team1_name
    elif wins[team2_name] > wins[team1_name]:
        series_winner = team2_name
    else:
        series_winner = None
    pos, pos_score = None, -1
    for name, (runs, wkts, team) in agg.items():
        s = _impact(runs, wkts)
        if s > pos_score:
            pos, pos_score, pos_stat = name, s, (runs, wkts)
    score_line = f"{wins[team1_name]}-{wins[team2_name]}" + (f" ({draws} drawn)" if draws else "")
    return {
        "wins": wins, "draws": draws, "series_winner": series_winner,
        "score_line": score_line,
        "player_of_series": {"name": pos, "runs": pos_stat[0], "wickets": pos_stat[1]} if pos else None,
        "totals": agg,
    }

# ---------------------------------------------------------------------------
# Fix 1 — regression
# ---------------------------------------------------------------------------

# Role-conditioned priors: regress toward the player's ROLE mean, not a global
# one (so a specialist bowler's batting isn't inflated toward the batsman mean).
#   [fmt]['bat'|'bowl'][role]  — role: bat (incl keeper) / all / bowl.
_POOL_BY_ROLE = {
    "Test": {"bat":  {"bat": 40.4, "all": 32.9, "bowl": 12.3},
             "bowl": {"bat": 43.1, "all": 35.7, "bowl": 30.8}},
    "ODI":  {"bat":  {"bat": 37.1, "all": 28.5, "bowl": 12.9},
             "bowl": {"bat": 41.9, "all": 34.0, "bowl": 29.3}},
    "T20I": {"bat":  {"bat": 27.9, "all": 22.4, "bowl": 11.4},
             "bowl": {"bat": 28.1, "all": 25.2, "bowl": 23.3}},
}
# League-average front-line bowler — coupling anchor + economy reference.
_LEAGUE_BOWL = {"Test": 30.8, "ODI": 29.3, "T20I": 23.3}

_K_BAT, _K_BOWL = 15, 25         # confidence constants (innings / wickets)
_BETA = 0.5                      # coupling strength (rule 21)


def _role_cat(player):
    r = (player.get("role") or "").lower()
    return "all" if "all" in r else ("bowl" if "bowl" in r else "bat")


def _prior(fmt, skill, player):
    return _POOL_BY_ROLE.get(fmt, _POOL_BY_ROLE["Test"])[skill][_role_cat(player)]


def _adj_bat(player, fmt):
    f = _fmt(player, fmt)
    raw = _num(f.get("bat_avg"))
    mean = _prior(fmt, "bat", player)
    if raw <= 0:
        return mean
    n = _num(f.get("innings_bat")) or _num(f.get("matches"))
    return (n * raw + _K_BAT * mean) / (n + _K_BAT)


def _adj_bowl(player, fmt):
    f = _fmt(player, fmt)
    raw = _num(f.get("bowl_avg"))
    mean = _prior(fmt, "bowl", player)
    if raw <= 0:
        return mean
    n = _num(f.get("wickets"))
    return (n * raw + _K_BOWL * mean) / (n + _K_BOWL)


# ---------------------------------------------------------------------------
# Fix 2 — eligibility / tiers / over budget
# ---------------------------------------------------------------------------

def _bowl_load(player, fmt):
    f = _fmt(player, fmt)
    m = _num(f.get("matches"))
    return (_num(f.get("wickets")) / m) if m > 0 else 0.0


def bowl_tier(player, fmt):
    """'front' (designated), 'part' (occasional), or None (does not bowl)."""
    role = (player.get("role") or "").lower()
    load = _bowl_load(player, fmt)
    if "bowl" in role:
        return "front"
    if "all" in role and load >= 1.0:
        return "front"
    if load >= 0.3:
        return "part"
    return None


def _pitch_mult(player, pitch):
    return pitch["pace"] if bowler_type(player) == "pace" else pitch["spin"]


def _quality(player, fmt, pitch):
    return (1.0 / max(_adj_bowl(player, fmt), 12.0)) * _pitch_mult(player, pitch)


_PART_WEIGHT = 0.2     # a part-timer bowls ~1/5 the overs of a front-liner


def _allocate(weights, total, cap):
    """Capped water-filling: split `total` among ids ∝ weight, none over `cap`;
    overflow from capped bowlers spills to the rest so the sum stays = total."""
    alloc = {k: 0.0 for k in weights}
    active = [k for k in weights if weights[k] > 0]
    remaining = total
    while active and remaining > 1e-6:
        wsum = sum(weights[k] for k in active)
        capped = [k for k in active if alloc[k] + remaining * weights[k] / wsum > cap + 1e-9]
        if capped:
            for k in capped:
                remaining -= (cap - alloc[k])
                alloc[k] = cap
            active = [k for k in active if k not in capped]
        else:
            for k in active:
                alloc[k] += remaining * weights[k] / wsum
            remaining = 0.0
    return alloc


def _over_budget(bowling_team, fmt, pitch, overs):
    """id(player) -> overs. Overs are set by TIER (stamina/rotation), not skill:
    front-liners bowl roughly equally; part-timers get ~1/5 of a front-liner's
    load; pure non-bowlers get none. Skill and pitch enter only via wickets."""
    tiers = {id(p): bowl_tier(p, fmt) for p in bowling_team}
    eligible = [p for p in bowling_team if tiers[id(p)] is not None]
    if not eligible:                                   # no one bowls (all pure bats)
        eligible = list(bowling_team)                  # degenerate: share equally
        weights = {id(p): 1.0 for p in eligible}
    else:
        weights = {id(p): (1.0 if tiers[id(p)] == "front" else _PART_WEIGHT)
                   for p in eligible}
    # Cap at 40% of the innings, but relax if too few bowlers to cover the innings
    # otherwise (e.g. a side that picked no specialist bowlers must bowl them more).
    cap = max(0.40 * overs, overs / len(eligible))
    return _allocate(weights, overs, cap)


# ---------------------------------------------------------------------------
# Coupling — batting mean depends on the opposition attack
# ---------------------------------------------------------------------------

def _attack_strength(bowling_team, fmt, pitch):
    fronts = [p for p in bowling_team if bowl_tier(p, fmt) == "front"]
    if not fronts:
        fronts = [p for p in bowling_team if bowl_tier(p, fmt) is not None]
    if not fronts:
        return None
    return sum(_quality(p, fmt, pitch) for p in fronts) / len(fronts)


def _coupling_multiplier(bowling_team, fmt, pitch):
    a = _attack_strength(bowling_team, fmt, pitch)
    if not a:
        return 1.0
    league = (1.0 / _LEAGUE_BOWL.get(fmt, _LEAGUE_BOWL["Test"])) * ((pitch["pace"] + pitch["spin"]) / 2.0)
    return (league / a) ** _BETA


_BASE = {"Test": 1.0, "ODI": 0.80, "T20I": 0.72}


def _bat_mean(adj_avg, fmt, pitch, mult):
    return max(2.0, adj_avg) * _BASE[fmt] * pitch.get("bat", 1.0) * mult


# ---------------------------------------------------------------------------
# Player ordering
# ---------------------------------------------------------------------------

def batting_order(team, fmt):
    return sorted(team, key=lambda p: _adj_bat(p, fmt), reverse=True)


# ---------------------------------------------------------------------------
# Bowling card (Fix 2 — derived, not random)
# ---------------------------------------------------------------------------

def _assign_wickets(bowling_team, fmt, pitch, num_wickets, budget):
    elig = [p for p in bowling_team if budget.get(id(p), 0) > 0]
    if not elig:
        elig = list(bowling_team)
        budget = {id(p): 1.0 for p in elig}
    weights = [max(budget[id(p)] * (1.0 / max(_adj_bowl(p, fmt), 12.0)) * _pitch_mult(p, pitch), 1e-6)
               for p in elig]
    caps = {id(p): max(1, round(budget[id(p)] / 3.0)) for p in elig}
    tally = {id(p): 0 for p in elig}
    for _ in range(num_wickets):
        avail = [(p, w) for p, w in zip(elig, weights) if tally[id(p)] < caps[id(p)]]
        if not avail:
            avail = list(zip(elig, weights))
        ps = [a[0] for a in avail]
        ws = [a[1] for a in avail]
        pick = random.choices(ps, weights=ws, k=1)[0]
        tally[id(pick)] += 1
    return elig, tally, budget


def _bowling_card(elig, fmt, pitch, total, tally, budget):
    pool_bowl = _LEAGUE_BOWL.get(fmt, _LEAGUE_BOWL["Test"])
    ew = {}
    for p in elig:
        econ = (_adj_bowl(p, fmt) / pool_bowl) ** 0.3
        ew[id(p)] = budget[id(p)] * econ
    s = sum(ew.values()) or 1.0
    runs_pool = int(total * 0.95)
    card = []
    for p in elig:
        card.append({
            "name": p["name"],
            "overs": round(budget[id(p)], 1),
            "runs": max(int(runs_pool * ew[id(p)] / s), 0),
            "wickets": tally.get(id(p), 0),
        })
    card.sort(key=lambda c: c["wickets"], reverse=True)
    return card


# ---------------------------------------------------------------------------
# Innings simulation (coupled)
# ---------------------------------------------------------------------------

def simulate_innings(batting_team, bowling_team, game_format, pitch,
                     innings_index, target=None, overs_available=None):
    cfg = _FORMAT[game_format]
    max_overs = cfg["max_overs_per_innings"]
    if overs_available is not None:
        max_overs = overs_available if max_overs is None else min(max_overs, overs_available)

    order = batting_order(batting_team, game_format)
    rr = cfg["run_rate"] * (0.9 + 0.2 * random.random()) * (0.5 + 0.5 * pitch.get("bat", 1.0))
    mult = _coupling_multiplier(bowling_team, game_format, pitch)   # opposition coupling

    batting, total, wickets, overs_used, chase_done = [], 0, 0, 0.0, False

    for i, p in enumerate(order):
        if wickets >= 10:
            break
        if max_overs is not None and overs_used >= max_overs:
            break
        adj = _adj_bat(p, game_format)
        mean = _bat_mean(adj, game_format, pitch, mult)
        if random.random() < 0.07:
            runs = 0
        else:
            runs = int(random.expovariate(1.0 / max(mean, 3.0)))
        if game_format != "Test":
            runs = max(int(runs * (1.0 - 0.04 * i)), 0)

        balls = _balls_faced(runs, game_format)
        overs_used += balls / 6.0
        if max_overs is not None and overs_used > max_overs:
            overspill = overs_used - max_overs
            balls = max(1, int(balls - overspill * 6))
            runs = min(runs, int(balls * rr / 6.0) + 2)
            overs_used = max_overs

        total += runs
        if target is not None and total >= target:
            batting.append(_bat_line(p, runs, balls, False))
            chase_done = True
            break

        batting.append(_bat_line(p, runs, balls, True))
        wickets += 1
        if max_overs is not None and overs_used >= max_overs:
            wickets -= 1
            batting[-1]["out"] = False
            break

    overs_used = round(min(overs_used, max_overs) if max_overs else overs_used, 1)
    budget = _over_budget(bowling_team, game_format, pitch, max(overs_used, 1.0))
    elig, tally, budget = _assign_wickets(bowling_team, game_format, pitch, wickets, budget)
    bowling = _bowling_card(elig, game_format, pitch, total, tally, budget)

    return {
        "batting_team": None, "bowling_team": None,
        "total": total, "wickets": wickets, "overs": overs_used,
        "declared": False, "chase_done": chase_done,
        "batting": batting, "bowling": bowling,
    }


# ---------------------------------------------------------------------------
# Match assembly (copied structure; calls THIS module's simulate_innings)
# ---------------------------------------------------------------------------

def simulate_limited_overs(team1, team2, team1_name, team2_name, venue, game_format):
    pitch = get_pitch(venue)
    toss_winner, decision = _toss(team1_name, team2_name, game_format, pitch)
    if (toss_winner == team1_name) == (decision == "bat"):
        first, second = (team1, team1_name), (team2, team2_name)
    else:
        first, second = (team2, team2_name), (team1, team1_name)

    inn1 = simulate_innings(first[0], second[0], game_format, pitch, 0)
    inn1["batting_team"], inn1["bowling_team"] = first[1], second[1]
    target = inn1["total"] + 1
    inn2 = simulate_innings(second[0], first[0], game_format, pitch, 1, target=target)
    inn2["batting_team"], inn2["bowling_team"] = second[1], first[1]

    if inn2["chase_done"]:
        winner, margin = second[1], f"{10 - inn2['wickets']} wickets"
    elif inn2["total"] == inn1["total"]:
        winner, margin = None, "a tie"
    else:
        winner, margin = first[1], f"{inn1['total'] - inn2['total']} runs"

    innings = [inn1, inn2]
    result_text = f"{winner} won by {margin}" if winner else "Match tied"
    return {
        "format": game_format, "venue": venue, "pitch": pitch,
        "toss": f"{toss_winner} won the toss and elected to {decision}",
        "innings": innings, "winner": winner, "margin": margin,
        "result_text": result_text, "potm": compute_potm(innings, winner),
    }


def simulate_test(team1, team2, team1_name, team2_name, venue):
    pitch = get_pitch(venue)
    toss_winner, decision = _toss(team1_name, team2_name, "Test", pitch)
    if (toss_winner == team1_name) == (decision == "bat"):
        A, An, B, Bn = team1, team1_name, team2, team2_name
    else:
        A, An, B, Bn = team2, team2_name, team1, team1_name

    OVERS_TOTAL = 450
    used = [0.0]

    def play(bat, bowl, batn, bowln, idx, target=None):
        remaining = OVERS_TOTAL - used[0]
        inn = simulate_innings(bat, bowl, "Test", pitch, idx, target=target,
                               overs_available=max(remaining, 0))
        inn["batting_team"], inn["bowling_team"] = batn, bowln
        used[0] += inn["overs"]
        return inn

    inn1 = play(A, B, An, Bn, 0)
    inn2 = play(B, A, Bn, An, 1)
    innings = [inn1, inn2]

    lead = inn1["total"] - inn2["total"]
    winner = margin = None
    follow_on = lead >= 200 and random.random() < 0.6 and used[0] < OVERS_TOTAL * 0.55

    if follow_on:
        inn3 = play(B, A, Bn, An, 2)
        innings.append(inn3)
        if inn2["total"] + inn3["total"] < inn1["total"]:
            winner = An
            margin = f"an innings and {inn1['total'] - inn2['total'] - inn3['total']} runs"
        else:
            target = inn2["total"] + inn3["total"] - inn1["total"] + 1
            inn4 = play(A, B, An, Bn, 3, target=target)
            innings.append(inn4)
            winner, margin = _test_chase_result(An, Bn, inn4, target, used[0], OVERS_TOTAL)
    else:
        inn3 = play(A, B, An, Bn, 2)
        innings.append(inn3)
        target = inn1["total"] + inn3["total"] - inn2["total"] + 1
        if used[0] >= OVERS_TOTAL:
            winner = None
        else:
            inn4 = play(B, A, Bn, An, 3, target=target)
            innings.append(inn4)
            winner, margin = _test_chase_result(Bn, An, inn4, target, used[0], OVERS_TOTAL)

    result_text = f"{winner} won by {margin}" if winner else "Match drawn"
    return {
        "format": "Test", "venue": venue, "pitch": pitch,
        "toss": f"{toss_winner} won the toss and elected to {decision}",
        "innings": innings, "winner": winner, "margin": margin,
        "result_text": result_text, "potm": compute_potm(innings, winner),
        "days": _map_to_days(innings),
    }
