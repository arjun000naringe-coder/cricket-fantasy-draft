"""
Match commentary: code finds the story, the LLM only tells it.

For every segment (a limited-overs innings or a Test day) we compute candidate
storylines from the scorecard, then deal each segment a different lead angle,
opening and voice, so segments differ by construction even though they are
written in parallel. Drafts that use numbers absent from the facts, or stock
phrases, are rewritten once; if the LLM is unavailable the storylines
themselves are shown.
"""
import random
import re
import time
from concurrent.futures import ThreadPoolExecutor

import cricket_engine_v2 as engine
from llm_client import chat

MODEL = "gemma4:31b"
CALL_TIMEOUT = 20
TOTAL_BUDGET = 45

# Shared by every game in the process: the LLM provider rejects bursts.
_POOL = ThreadPoolExecutor(max_workers=6)

SYSTEM = (
    "You are one half of a cricket commentary pair, talking to two friends who each "
    "drafted one of these teams. You are specific, opinionated and occasionally funny. "
    "You say what happened and why it mattered, in plain spoken English. You never "
    "invent facts, and you never pad with stock commentary phrases."
)

VOICES = [
    "a dry ex-player who understates everything and lets the numbers sting",
    "a sharp tactician who explains why it happened, not just what happened",
    "a warm storyteller who follows one player through the passage of play",
    "a cheeky friend in the group chat who enjoys teasing whichever side deserves it",
]

OPENINGS = [
    "Open with a blunt sentence of six words or fewer.",
    "Open on one player's name and exactly what they did.",
    "Open with the single most telling number and why it matters.",
    "Open at the moment the passage turned, in the present tense.",
    "Open with a question a watching fan would be asking, then answer it.",
    "Open with where things finished, then explain how they got there.",
    "Open from the bowling side's point of view.",
    "Open with a contrast between two players.",
    "Open with a wry aside to the drafter whose team had the worse of it.",
]

CLICHES = [
    "heavy lifting", "damage was done", "damage is done", "bleed", "wheels f", "scoreboard ticking",
    "momentum", "nightmare", "masterclass", "heroic", "fightback", "tore through", "tearing through",
    "ripped through", "carnage", "dominan", "daunting", "catastrophic", "destroyer",
    "lone warrior", "lone-warrior", "steer", "rollercoaster", "blistering", "stunning",
    "spirited", "relentless", "formidable", "commanding", "agonizing", "agonising",
    "thrilling", "clinical", "on the brink", "held their nerve", "under the grey",
    "overcast skies", "propel", "testament", "resilien", "gritty",
]


# --- Storylines -------------------------------------------------------------

def _draft_slots(m, teams):
    """name -> (drafter, pick number). Team lists are in draft order."""
    slots = {}
    for team_name, players in teams.items():
        drafter = re.sub(r"'s XI$", "", team_name)
        for i, p in enumerate(players, 1):
            slots[p["name"]] = (drafter, i)
    return slots


def _draft_angles(bats, bowls, slots):
    """bats: [(name, runs, out)], bowls: [(name, wickets, runs)]."""
    out = []
    for name, runs, _ in bats:
        drafter, pick = slots.get(name, (None, 0))
        if drafter and pick >= 8 and runs >= 50:
            out.append((74, "bargain", f"{name} made {runs}, a great return for {drafter} on a late draft pick (number {pick} of 11)"))
        if drafter and pick <= 2 and runs < 10:
            out.append((58, "flop", f"{name}, {drafter}'s number {pick} pick in the draft, made just {runs}, a poor return on an early pick"))
    for name, wkts, _ in bowls:
        drafter, pick = slots.get(name, (None, 0))
        if drafter and pick >= 8 and wkts >= 3:
            out.append((74, "bargain", f"{name} took {wkts} wickets, a great return for {drafter} on a late draft pick (number {pick} of 11)"))
    return out


def _falls(inn):
    """[(over, score, wicket_no, text)] in order, from the phase snapshots."""
    out = []
    for ph in inn["phases"]:
        for f in ph["falls"]:
            score, wkt = f["at"].split("/")
            out.append((float(f["over"]), int(score), int(wkt), f["text"]))
    return out


def _innings_angles(m, ii, slots):
    inn = m["innings"][ii]
    bat_team, bowl_team = inn["batting_team"], inn["bowling_team"]
    total, wkts, t20 = inn["total"], inn["wickets"], m["format"] == "T20I"
    falls = _falls(inn)
    angles = []

    best = None
    for i in range(len(falls)):
        for j in range(i + 2, len(falls)):
            overs, runs, n = falls[j][0] - falls[i][0], falls[j][1] - falls[i][1], j - i + 1
            if overs <= (4 if t20 else 8) and runs <= 12 * (n - 1):
                if best is None or n > best[0]:
                    best = (n, falls[i], falls[j])
    if best:
        n, a, b = best
        angles.append((60 + 6 * n, "collapse",
                       f"{bat_team} lost {n} wickets while the score moved from {a[1]}/{a[2]} to {b[1]}/{b[2]}"))

    bats = sorted(inn["batting"], key=lambda b: -b["runs"])
    top = bats[0]
    second = bats[1] if len(bats) > 1 else None
    figure = f"{top['runs']}{'' if top['out'] else ' not out'} off {top['balls']} balls"
    if top["runs"] >= 100:
        angles.append((92, "hundred", f"{top['name']} made {figure} for {bat_team}"))
    elif second and top["runs"] >= 40 and top["runs"] >= 2 * second["runs"]:
        angles.append((80, "lone hand",
                       f"{top['name']} made {figure}, and the next best for {bat_team} was {second['name']} with {second['runs']}"))
    elif top["runs"] >= 30:
        angles.append((52, "top score", f"{top['name']} top-scored for {bat_team} with {figure}"))
    if second and second["runs"] >= (35 if t20 else 60):
        angles.append((56, "two hands",
                       f"{top['name']} ({top['runs']}) and {second['name']} ({second['runs']}) did the bulk of the scoring for {bat_team}"))

    bowls = sorted(inn["bowling"], key=lambda b: (-b["wickets"], b["runs"]))
    if bowls and bowls[0]["wickets"] >= (3 if t20 else 4):
        b = bowls[0]
        angles.append((66 + 5 * b["wickets"], "spell",
                       f"{b['name']} took {b['wickets']}/{b['runs']} in {b['overs']} overs for {bowl_team}"))
    regulars = [b for b in inn["bowling"] if b.get("balls", 0) >= (18 if t20 else 48)]
    if regulars:
        tight = min(regulars, key=lambda b: b["runs"] / b["balls"])
        run_rate = total / max(inn["balls"], 1)
        if tight["runs"] / tight["balls"] < 0.72 * run_rate:
            angles.append((57, "squeeze",
                           f"{tight['name']} went for just {tight['runs']} in {tight['overs']} overs while {bat_team} made {total}/{wkts}"))
        loose = max(regulars, key=lambda b: b["runs"] / b["balls"])
        if loose["runs"] / loose["balls"] > 1.35 * run_rate:
            angles.append((54, "expensive",
                           f"{loose['name']} went for {loose['runs']} in {loose['overs']} overs"))

    phases = inn["phases"]
    first = phases[0]
    if first["wickets"] >= 3 and not first["is_last"]:
        angles.append((63, "bad start", f"{bat_team} were {first['score']}/{first['wickets']} after {first['over_end']} overs"))
    elif first["wickets"] == 0 and not first["is_last"]:
        angles.append((50, "solid start", f"{bat_team} reached {first['score']} without loss after {first['over_end']} overs"))
    if len(phases) >= 3:
        late = total - phases[-2]["score"]
        if late >= (55 if t20 else 90):
            angles.append((61, "late runs", f"{bat_team} added {late} runs after over {phases[-2]['over_end']}"))

    if ii == 1:
        margin = m.get("margin", "")
        runs_m = re.match(r"(\d+) run", margin)
        wkts_m = re.match(r"(\d+) wicket", margin)
        if runs_m and int(runs_m.group(1)) <= 12:
            angles.append((95, "close finish", f"{bat_team} finished on {total}/{wkts}, {margin} short"))
        elif runs_m:
            angles.append((60, "short", f"{bat_team} finished on {total}/{wkts}, beaten by {margin}"))
        elif wkts_m:
            left = engine._LO_BALLS[m["format"]] - inn["balls"]
            close = int(wkts_m.group(1)) <= 3 or left <= 6
            angles.append((90 if close else 64, "close finish" if close else "cruise",
                           f"{bat_team} won by {margin} with {left} balls to spare"))

    angles += _draft_angles([(b["name"], b["runs"], b["out"]) for b in inn["batting"][:7]],
                            [(b["name"], b["wickets"], b["runs"]) for b in inn["bowling"]], slots)
    angles.append((10, "score", f"{bat_team} made {total}/{wkts} in {engine.overs_notation(inn['balls'])} overs"))
    return angles


def _day_angles(card, prev_situation, situation, team_of, slots):
    angles = []
    for name, runs in card["top_bat"]:
        if runs >= 100:
            angles.append((88 + runs // 50, "hundred", f"{name} was out for {runs} for {team_of[name]}"))
        elif runs >= 50:
            angles.append((62, "fifty", f"{name} was out for {runs} for {team_of[name]}"))
    for name, wkts in card["top_bowl"]:
        if wkts >= 4:
            angles.append((68 + 4 * wkts, "spell", f"{name} took {wkts} wickets for {team_of[name]} on the day"))
    for st in card["states"]:
        if st["done"] and st["wickets"] >= 10 and st["runs"] < 180:
            angles.append((78, "bowled out cheaply", f"{st['team']} were all out for {st['runs']}"))
        elif st["runs"] >= 400:
            angles.append((66, "big total", f"{st['team']} have piled up {st['runs']}"))
        elif not st["done"] and st["wickets"] <= 2 and st["runs"] >= 100:
            angles.append((60, "in control", f"{st['team']} are {st['runs']}/{st['wickets']}"))
    if situation:
        angles.append((55, "state of play", situation))
    if prev_situation and situation:
        angles.append((57, "swing", f"The day began with this: {prev_situation}. It ended with this: {situation}"))
    angles += _draft_angles([(n, r, True) for n, r in card["top_bat"]],
                            [(n, w, 0) for n, w in card["top_bowl"]], slots)
    angles.append((10, "score", "; ".join(card["stumps"])))
    return angles


def day_situation(card, m):
    """Where the Test stands at stumps, counting every innings so far."""
    states = card["states"]
    if not states or (card["is_last"] and m.get("winner")):
        return ""
    cur = states[-1]
    runs = {}
    for inn in m["innings"][:states[0]["idx"]]:
        runs[inn["batting_team"]] = runs.get(inn["batting_team"], 0) + inn["total"]
    for st in states:
        runs[st["team"]] = runs.get(st["team"], 0) + st["runs"]

    team, wkts, over = cur["team"], cur["wickets"], cur["done"] or cur["wickets"] >= 10
    if cur["idx"] == 0:
        return f"{team} {cur['runs']} all out" if wkts >= 10 else f"{team} {cur['runs']}/{wkts} at stumps"
    other = next((t for t in (m["innings"][0]["batting_team"], m["innings"][0]["bowling_team"]) if t != team))
    diff = runs[team] - runs.get(other, 0)
    left = f" with {10 - wkts} wicket{'s' if 10 - wkts != 1 else ''} in hand" if not over else ""
    if cur["idx"] == 3:
        return f"{team} need {1 - diff} more runs to win{left}" if diff <= 0 else ""
    if cur["idx"] == 2 and over and diff > 0:
        return f"{other} need {diff + 1} to win"
    if diff == 0:
        return f"Scores level{left and f', {team}' + left}"
    return f"{team} {'lead' if diff > 0 else 'trail'} by {abs(diff)} run{'s' if abs(diff) != 1 else ''}{left}"


# --- Facts ------------------------------------------------------------------

def _result_facts(m):
    lines = [f"RESULT: {m['result_text']}"]
    if m.get("potm"):
        reason = re.sub(r"(\d+) runs", r"scored \1 runs with the bat", m["potm"]["reason"])
        reason = re.sub(r"(\d+) wickets", r"took \1 wickets with the ball", reason)
        lines.append(f"Player of the match: {m['potm']['name']}, who across the WHOLE match "
                     f"(not just this passage) {reason}")
    return lines


def _innings_facts(m, ii):
    inn = m["innings"][ii]
    bat_team, bowl_team = inn["batting_team"], inn["bowling_team"]
    lines = [f"{bat_team} BATTED: {inn['total']}/{inn['wickets']} in {engine.overs_notation(inn['balls'])} overs"]
    if ii == 1:
        lines[0] += f", chasing {m['innings'][0]['total'] + 1} to win"
    for b in inn["batting"]:
        lines.append(f"  {b['name']} {b['runs']}{'' if b['out'] else ' not out'} ({b['balls']} balls)")
    lines.append(f"{bowl_team} BOWLED:")
    for b in inn["bowling"]:
        overs = b["overs"] if isinstance(b["overs"], str) else engine.overs_notation(b["balls"])
        lines.append(f"  {b['name']} {b['wickets']}/{b['runs']} in {overs} overs")
    lines.append("Wickets in order (score when it fell, over):")
    for over, score, wkt, text in _falls(inn):
        lines.append(f"  {text.replace('caught off', 'caught, bowler')} — {score}/{wkt}, over {over}")
    for ph in inn["phases"][:-1]:
        lines.append(f"After {ph['over_end']} overs: {ph['score']}/{ph['wickets']}")
    if ii == 0:
        lines.append(f"{bowl_team} need {inn['total'] + 1} to win.")
    else:
        lines += _result_facts(m)
    return "\n".join(lines)


def _day_facts(m, card, partials, prev_situation, situation, team_of):
    lines = []
    if prev_situation:
        lines.append(f"Overnight: {prev_situation}")
    for st in card["states"]:
        bowl_team = m["innings"][st["idx"]]["bowling_team"]
        lines.append(f"Innings {st['idx'] + 1}, {st['team']} batting against {bowl_team}: {st['text']}")
    if card["top_bat"]:
        lines.append("Highest scorers dismissed today: "
                     + ", ".join(f"{n} {r} (plays for {team_of[n]})" for n, r in card["top_bat"]))
    if card["top_bowl"]:
        lines.append("Most wickets today: "
                     + ", ".join(f"{n} {w} (plays for {team_of[n]})" for n, w in card["top_bowl"]))
    for p in partials:
        crease = [f"{b['name']} {b['runs']} not out" for b in p["batting"]
                  if not b["out"] and b["runs"] > 0]
        if crease:
            lines.append(f"At the crease for {p['batting_team']}: " + ", ".join(crease))
    if situation:
        lines.append(f"State of play: {situation}")
    if card["is_last"]:
        lines += _result_facts(m)
    return "\n".join(lines)


def build_segments(m, teams, partial_card):
    """One dict per narration segment: label, facts and ranked storylines."""
    slots = _draft_slots(m, teams)
    if m["format"] != "Test":
        return [{
            "label": f"{'First' if ii == 0 else 'Second'} innings — {inn['batting_team']}",
            "facts": _innings_facts(m, ii),
            "angles": _innings_angles(m, ii, slots),
        } for ii, inn in enumerate(m["innings"])]

    team_of = {p["name"]: t for t, players in teams.items() for p in players}
    segs, prev = [], ""
    for card in engine.test_day_cards(m):
        situation = day_situation(card, m)
        partials = [] if card["is_last"] else [
            partial_card(m["innings"][st["idx"]], st) for st in card["states"] if not st["done"]]
        angles = _day_angles(card, prev, situation, team_of, slots)
        if card["is_last"]:
            angles.append((86, "result", m["result_text"]))
        segs.append({
            "label": f"Day {card['day']}",
            "facts": _day_facts(m, card, partials, prev, situation, team_of),
            "angles": angles,
        })
        prev = situation
    return segs


# --- Dealing and writing ----------------------------------------------------

def _dealer(items):
    """Endless shuffled deck: nothing repeats until everything has been used."""
    deck = []
    while True:
        if not deck:
            deck = random.sample(items, len(items))
        yield deck.pop()


def _player(angle):
    """The player an angle is about, or None when it is about a team."""
    first_two = " ".join(angle[2].split()[:2]).rstrip(",")
    return None if "XI" in first_two or angle[1] in ("state of play", "swing", "result", "score") else first_two


def _plan(matches):
    """matches: list of (segments, match_struct, venue). Adds lead/support
    storylines and a style to every segment."""
    openings, voices, seen = _dealer(OPENINGS), _dealer(VOICES), {}
    for segments, _, _ in matches:
        pair = [next(voices), next(voices)]
        draft_told = set()
        for i, seg in enumerate(segments):
            angles = [a for a in seg["angles"]
                      if a[1] not in ("bargain", "flop") or _player(a) not in draft_told]
            ranked = sorted(angles, key=lambda a: -(a[0] - 22 * seen.get(a[1], 0)))
            chosen = []
            for a in ranked:
                about = _player(a)
                if len(chosen) < 3 and (not chosen or a[1] != "score") and (
                        about is None or about not in {_player(c) for c in chosen}):
                    chosen.append(a)
            draft_told |= {_player(a) for a in chosen if a[1] in ("bargain", "flop")}
            seg["lead"] = chosen[0][2]
            seg["support"] = [a[2] for a in chosen[1:]]
            seen[chosen[0][1]] = seen.get(chosen[0][1], 0) + 1
            seg["opening"], seg["voice"] = next(openings), pair[i % 2]


def _prompt(seg, earlier, m, venue):
    parts = [f"Commentate on {seg['label']} of a {m['format']} match."]
    if not earlier:
        parts.append(f"Venue: {venue}. Pitch: {m['pitch']['desc']}. Mention conditions only if they explain what happened.")
    else:
        parts.append("Viewers already heard about the following, so don't retell it, and don't mention "
                     "the venue, weather or pitch:\n" + "\n".join(f"- {e}" for e in earlier))
    parts.append(f"FACTS (complete and final):\n{seg['facts']}")
    parts.append(f"THE STORY: {seg['lead']}.")
    if seg["support"]:
        parts.append("Worth weaving in if it fits: " + "; ".join(seg["support"]) + ".")
    parts.append(
        f"HOW: Speak as {seg['voice']}. {seg['opening']}\n"
        "Write 45 to 75 words, one paragraph, varied sentence lengths. Build it around THE STORY "
        "rather than touring the scorecard: name at most four players. Use only numbers that appear "
        "in the facts, and keep every player on the team the facts put them in. Don't invent catches, "
        "shots, winning runs, crowd or weather, and don't say who dismissed a batter unless the facts do. No markdown.\n"
        "Never use these worn-out words: " + ", ".join(CLICHES) + "."
    )
    return "\n\n".join(parts)


def _numbers(text):
    return {int(n) for n in re.findall(r"\b\d+", text.replace(",", ""))}


def _problems(text, seg):
    """(ungrounded numbers, stock phrases) in a draft."""
    source = " ".join([seg["facts"], seg["lead"], *seg["support"], seg["label"]])
    allowed = _numbers(source)
    allowed |= {int(o) + 1 for o in re.findall(r"over (\d+)\.\d", source)}
    lower = text.lower()
    return sorted(_numbers(text) - allowed), [c for c in CLICHES if c in lower]


def fallback_text(seg):
    return " ".join(s.rstrip(".") + "." for s in [seg["lead"], *seg["support"]])


def _write(seg, prompt, deadline):
    messages = [{"role": "user", "content": prompt}]
    draft = None
    rewrites = 0
    for attempt in range(4):
        timeout = min(CALL_TIMEOUT, deadline - time.monotonic())
        if timeout < 2 or rewrites > 1:
            break
        try:
            text = chat(messages=messages, system=SYSTEM, max_tokens=200, model=MODEL,
                        timeout=timeout, strict=True)
        except Exception as e:
            print(f"  Commentary call failed ({e})")
            time.sleep(min(1 + attempt + random.random(), max(deadline - time.monotonic(), 0)))
            continue
        text = " ".join(re.sub(r"[<>*#]", "", text).split())
        if not text:
            continue
        numbers, stock = _problems(text, seg)
        if not numbers:
            draft = text
            if not stock:
                return text
        rewrites += 1
        notes = []
        if numbers:
            notes.append(f"these numbers are not in the facts: {', '.join(map(str, numbers))}")
        if stock:
            notes.append(f"these are stock phrases: {', '.join(stock)}")
        messages = messages[:1] + [
            {"role": "assistant", "content": text},
            {"role": "user", "content": "Rewrite it. Problems: " + "; ".join(notes)
                                        + ". Reply with only the new commentary."},
        ]
    return draft or fallback_text(seg)


def narrate(matches):
    """matches: list of (segments, match_struct, venue).
    Returns {(match index, segment index): text}; never raises, never blank."""
    _plan(matches)
    deadline = time.monotonic() + TOTAL_BUDGET
    futures = {}
    for mi, (segments, m, venue) in enumerate(matches):
        for si, seg in enumerate(segments):
            earlier = [s["lead"] for s in segments[:si]]
            futures[(mi, si)] = _POOL.submit(_write, seg, _prompt(seg, earlier, m, venue), deadline)
    return {key: f.result() for key, f in futures.items()}
