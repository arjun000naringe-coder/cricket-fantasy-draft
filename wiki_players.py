"""Player lookup through the public Wikipedia and Wikidata APIs.

Wikipedia's API is open to programs and works from any network, including the
hosted server. One search request returns the matching cricketers together with
the career table ("Infobox cricketer") at the top of each article.

Not in that table: strike rate, innings and not outs. They are left out of the
stats block, and the match engine then uses the average for the player's role.
Economy is not listed either, but follows exactly from the bowling average,
wickets and balls bowled.
"""
import os
import re
import threading
import time
import unicodedata
from difflib import SequenceMatcher

import requests

WIKIPEDIA_API = "https://en.wikipedia.org/w/api.php"
WIKIDATA_API = "https://www.wikidata.org/w/api.php"

# Wikimedia allows 10 requests a minute to anonymous programs and 200 to ones
# that give a contact (a URL or email). A lookup costs one request, or two for
# a misspelt name, and each player found is saved, so 10 is enough for a small
# group. Set LOOKUP_CONTACT to get the higher limit.
_contact = os.environ.get("LOOKUP_CONTACT", "").strip()
HEADERS = {"User-Agent": "cricket-stats-lookup/1.0 "
                         + (f"({_contact}) " if _contact else "") + "python-requests"}
MAX_WAIT = 8         # longest pause, in seconds, a player should sit through
CRICINFO_ID_PROPERTY = "P2697"

EXACT = 1.0          # typed name is the player's name
MIN_SCORE = 0.8      # below this it is a different person


class LookupUnavailable(Exception):
    """The source could not be reached. This is not the same as 'no such player'."""


# --- Requests ---------------------------------------------------------------

_one_at_a_time = threading.Lock()


def _get(url, params, attempts=2, timeout=8, max_wait=MAX_WAIT):
    params = dict(params, format="json", formatversion=2)
    problem, wait = None, 1
    for attempt in range(attempts):
        if attempt:
            if wait > max_wait:
                break
            time.sleep(wait)
        wait = 1
        try:
            with _one_at_a_time:
                resp = requests.get(url, params=params, headers=HEADERS, timeout=timeout)
            if resp.status_code == 200:
                data = resp.json()
                if "error" not in data:
                    return data
                problem = data["error"].get("code")
            else:
                problem = f"HTTP {resp.status_code}"
                if resp.status_code in (429, 503):
                    asked = resp.headers.get("Retry-After", "")
                    wait = int(asked) + 1 if asked.isdigit() else 5
        except (requests.RequestException, ValueError) as e:
            problem = type(e).__name__
    raise LookupUnavailable(problem)


_PAGE_PARAMS = {
    "action": "query", "prop": "revisions|pageprops", "ppprop": "wikibase_item",
    "rvprop": "content", "rvslots": "main", "rvsection": 0,
}


def parse_pages(data):
    pages = data.get("query", {}).get("pages", [])
    players = []
    for page in sorted(pages, key=lambda p: p.get("index", 0)):
        revisions = page.get("revisions")
        if not revisions:
            continue
        text = revisions[0].get("slots", {}).get("main", {}).get("content", "")
        player = parse_player(page["title"], text)
        if player:
            player["_wikidata"] = page.get("pageprops", {}).get("wikibase_item")
            players.append(player)
    return players


def _search(name):
    query = re.sub(r'["\\:]', " ", name)
    found = parse_pages(_get(WIKIPEDIA_API, dict(
        _PAGE_PARAMS, generator="search", gsrlimit=8,
        gsrsearch=f'{query} hastemplate:"Infobox cricketer"')))
    if any(match_score(name, p) >= MIN_SCORE for p in found):
        return found
    # Nothing fits: try again allowing for a spelling mistake.
    return found + parse_pages(_get(WIKIPEDIA_API, dict(
        _PAGE_PARAMS, generator="prefixsearch", gpslimit=8,
        gpsprofile="fuzzy", gpssearch=query)))


def fetch_most_linked(offset):
    """50 cricketer articles in order of how many others link to them, which is
    a fair stand-in for how well known they are. For the bulk import script."""
    return _get(WIKIPEDIA_API, dict(
        _PAGE_PARAMS, generator="search", gsrsearch='hastemplate:"Infobox cricketer"',
        gsrsort="incoming_links_desc", gsrlimit=50, gsroffset=offset),
        attempts=5, timeout=45, max_wait=60)


def cricinfo_ids(wikidata_ids):
    """{wikidata id: Cricinfo player id} for up to 50 entities. For the bulk
    import script, which uses it to recognise players already in the game."""
    data = _get(WIKIDATA_API, {"action": "wbgetentities", "props": "claims",
                               "ids": "|".join(wikidata_ids)},
                attempts=5, timeout=45, max_wait=60)
    result = {}
    for qid, entity in (data.get("entities") or {}).items():
        for claim in (entity.get("claims") or {}).get(CRICINFO_ID_PROPERTY, []):
            value = claim["mainsnak"].get("datavalue", {}).get("value")
            if value:
                result[qid] = str(value)
                break
    return result


# --- Names ------------------------------------------------------------------

def tokens(name):
    text = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    text = re.sub(r"['’.]", "", text.lower())
    return [t for t in re.split(r"[^a-z0-9]+", text) if t and t not in ("sir", "lord")]


def match_score(query, player):
    """How well a typed name fits a player: 1.0 = same name, 0 = someone else."""
    typed, title = tokens(query), tokens(player["name"])
    full = tokens(player.get("_full_name"))
    if not typed or not title:
        return 0.0
    if typed == title or typed == full:
        return EXACT
    if len(typed) == 1:
        return 0.85 if typed[0] in title else 0.0
    # 'Donald Bradman' for Don Bradman: first name and surname from the full name.
    if typed[-1] == title[-1] and set(typed) <= set(full) | set(title):
        same_first = typed[0] in (title[0], full[0] if full else None)
        return 0.95 if same_first else 0.9
    # 'Rod Marsh' for Rodney Marsh, and the other way round.
    if typed[-1] == title[-1] and min(len(typed[0]), len(title[0])) >= 3 and (
            typed[0].startswith(title[0]) or title[0].startswith(typed[0])):
        return 0.9
    surname = SequenceMatcher(None, typed[-1], title[-1]).ratio()
    first = SequenceMatcher(None, typed[0], title[0]).ratio()
    whole = SequenceMatcher(None, " ".join(typed), " ".join(title)).ratio()
    if surname >= 0.8 and first >= 0.7 and whole >= 0.82:
        return whole * 0.9 + 0.08
    return 0.0


# --- Wikitext ---------------------------------------------------------------

def _clean(value):
    value = re.sub(r"<!--.*?-->", "", value, flags=re.S)
    value = re.sub(r"<ref[^>]*/>|<ref.*?</ref>", "", value, flags=re.S | re.I)
    value = re.sub(r"\{\{\s*(?:not ?out|\*)\s*\}\}", "*", value, flags=re.I)
    value = re.sub(r"\[\[(?:[^\[\]|]*\|)?([^\[\]|]*)\]\]", r"\1", value)
    value = re.sub(r"\{\{\s*(?:efn|refn|sfn|cn|citation needed)\b[^{}]*\}\}", "", value, flags=re.I)
    for _ in range(3):   # {{nowrap|x}} -> x, {{flag|India}} -> India
        value = re.sub(r"\{\{[^{}|]*\|([^{}|]*)(?:\|[^{}]*)?\}\}", r"\1", value)
    value = re.sub(r"\{\{[^{}]*\}\}|<[^>]+>|&nbsp;|'{2,}", " ", value)
    # Anyone can edit an article and this text ends up in the game's page, so
    # nothing that could form markup is let through.
    value = re.sub(r"[<>{}\[\]&\"`]", " ", value)
    return re.sub(r"\s+", " ", value).strip()[:120]


def _infobox_fields(text):
    """{normalised field name: raw value} for the cricketer infobox."""
    start = re.search(r"\{\{\s*Infobox cricketer", text, flags=re.I)
    if not start:
        return {}
    text = re.sub(r"<!--.*?-->", "", text[start.start():], flags=re.S)
    parts, depth, last, i = [], 0, 0, 0
    while i < len(text):
        pair = text[i:i + 2]
        if pair in ("{{", "[["):
            depth += 1
            i += 2
        elif pair in ("}}", "]]"):
            depth -= 1
            if depth == 0:
                break
            i += 2
        else:
            if text[i] == "|" and depth == 1:
                parts.append(text[last:i])
                last = i + 1
            i += 1
    parts.append(text[last:i])
    fields = {}
    for part in parts[1:]:
        key, sep, value = part.partition("=")
        key = re.sub(r"[^a-z0-9]", "", key.lower())
        if sep and key and (value.strip() or key not in fields):
            fields[key] = value.strip()
    return fields


def _int(value):
    m = re.match(r"\D{0,3}(\d[\d,]*)", value)
    return int(m.group(1).replace(",", "")) if m else 0


def _float(value):
    m = re.match(r"\D{0,3}(\d[\d,]*(?:\.\d+)?)", value)
    return float(m.group(1).replace(",", "")) if m else 0.0


def _pair(value):
    left, _, right = value.partition("/")
    return _int(left), _int(right)


def _format_of(label):
    label = re.sub(r"[^a-z0-9]", "", _clean(label).lower())
    label = re.sub(r"^(womens|w)(?=test|odi|oneday|t20|twenty)", "", label)
    return {"test": "Test", "tests": "Test", "testcricket": "Test",
            "odi": "ODI", "odis": "ODI", "onedayinternational": "ODI",
            "onedayinternationals": "ODI",
            "t20i": "T20I", "t20is": "T20I", "twenty20international": "T20I",
            "twenty20internationals": "T20I",
            "t20": "T20", "t20s": "T20", "twenty20": "T20"}.get(label)


def _format_block(fields, n):
    def get(*names):
        for name in names:
            if fields.get(f"{name}{n}"):
                return _clean(fields[f"{name}{n}"])
        return ""

    hundreds, fifties = _pair(get("100s50s", "hundredsfifties"))
    catches, stumpings = _pair(get("catchesstumpings"))
    wickets, bowl_avg = _int(get("wickets")), _float(get("bowlavg"))
    balls = _int(get("deliveries"))
    if "over" in fields.get("deliveries", "").lower():
        balls *= 6
    top_score = re.match(r"\d+\s*\*?", get("topscore"))
    best = re.match(r"\d+\s*/\s*\d+", get("bestbowling"))
    block = {
        "matches": _int(get("matches")),
        "runs": _int(get("runs")),
        "bat_avg": _float(get("batavg")),
        "hundreds": hundreds,
        "fifties": fifties,
        "highest_score": top_score.group(0).replace(" ", "") if top_score else "0",
        "wickets": wickets,
        "bowl_avg": bowl_avg,
        "best_bowling": best.group(0).replace(" ", "") if best else "-",
        "five_wickets": _int(get("fivefor")),
        "balls_bowled": balls,
        "catches": catches,
        "stumpings": stumpings,
    }
    if balls and wickets and bowl_avg:
        block["economy"] = round(bowl_avg * wickets * 6 / balls, 2)
    return block


def _bat_hand(value):
    value = value.lower()
    return "Left" if "left" in value else ("Right" if "right" in value else "Unknown")


def _bowl_style(value):
    v = re.sub(r"[-–\s]+", " ", value.lower())
    if not v:
        return "N/A"
    left = "left" in v
    if "googly" in v:
        return "Leg break googly"
    if left and re.search(r"unorthodox|wrist|chinaman", v):
        return "Left-arm wrist spin"
    if left and re.search(r"orthodox|spin|slow", v):
        return "Slow left-arm orthodox"
    if re.search(r"leg ?(break|spin)|wrist", v):
        return "Right-arm leg break"
    if re.search(r"off ?(break|spin|cutter)", v):
        return "Right-arm off break"
    arm = "Left-arm" if left else "Right-arm"
    if "medium" in v:
        return f"{arm} medium-fast" if "fast" in v else f"{arm} medium"
    if "fast" in v or "pace" in v:
        return f"{arm} fast"
    if "slow" in v or "spin" in v:
        return f"{arm} slow"
    return "N/A"


def _role(value):
    v = value.lower()
    if "keeper" in v and "occasional" not in v and "part" not in v:
        return "Wicket-keeper"
    if re.search(r"all[- ]?rounder", v):
        return "All-rounder"
    if "bowler" in v:
        return "Bowler"
    if re.search(r"bat(ter|sman|sm[ae]n)|order|opener|opening", v):
        return "Batsman"
    return None


def _is_woman(fields, text):
    if re.search(r"true|yes", fields.get("female", ""), flags=re.I):
        return True
    if any(re.search(r"women|\bW(Test|ODI|T20)", fields.get(f"column{n}", ""), flags=re.I)
           for n in range(1, 7)):
        return True
    # Otherwise go by the pronouns in the introduction.
    intro = text[text.rfind("\n}}"):].lower()
    return len(re.findall(r"\b(she|her)\b", intro)) > len(re.findall(r"\b(he|his|him)\b", intro))


def parse_player(title, text):
    """Player record from an article, or None if it has no career table.

    Keys starting with '_' are working data, removed before saving."""
    fields = _infobox_fields(text)
    formats = {}
    for n in range(1, 7):
        fmt = _format_of(fields.get(f"column{n}", ""))
        if fmt and fmt not in formats:
            block = _format_block(fields, n)
            if block["matches"]:
                formats[fmt] = block
    if not formats:
        return None
    # Some tables leave a format out even though the player has a cap in it.
    unlisted = [
        fmt for fmt, keys in (("Test", ("testdebutyear", "testcap")),
                              ("ODI", ("odidebutyear", "odicap")),
                              ("T20I", ("t20idebutyear", "t20icap")))
        if fmt not in formats and any(_int(_clean(fields.get(k, ""))) for k in keys)
    ]
    # For someone who changed country, the later one is listed second.
    countries = [_clean(fields.get(k, "")) for k in ("country2", "country")]
    country = next((c for c in countries if c and "world" not in c.lower()), "")
    return {
        "name": re.sub(r"\s*\(.*?\)\s*$", "", title),
        "country": country[:40] or "Unknown",
        "role": _role(_clean(fields.get("role", ""))),
        "bat_hand": _bat_hand(_clean(fields.get("batting", ""))),
        "bowl_style": _bowl_style(_clean(fields.get("bowling", ""))),
        "formats": formats,
        "_title": title,
        "_full_name": _clean(fields.get("fullname", "")),
        "_unlisted": unlisted,
        "_female": _is_woman(fields, text),
    }


# --- T20I lists --------------------------------------------------------------
# About one T20I player in five has no T20I column in their own article. The
# "List of <country> Twenty20 International cricketers" pages cover everyone.

_LIST_COLUMNS = {"mat": "matches", "runs": "runs", "hs": "highest_score", "avg": "bat_avg",
                 "50": "fifties", "50s": "fifties", "100": "hundreds", "100s": "hundreds",
                 "balls": "balls_bowled", "wkt": "wickets", "wkts": "wickets",
                 "bbi": "best_bowling", "ave": "bowl_avg", "ca": "catches", "st": "stumpings",
                 "inn": "innings_bat", "no": "not_outs"}


def _list_cell(cell):
    cell = re.sub(r"\{\{\s*sort\s*\|[^{}|]*\|([^{}]*)\}\}", r"\1", cell, flags=re.I)
    return _clean(cell.rpartition("|")[2] if re.match(r"\s*[\w-]+\s*=", cell) else cell)


def parse_t20i_list(text):
    """[(name, article title, Cricinfo id or None, stats block)] from a list page."""
    rows, columns = [], []
    for raw in re.split(r"\n\|-", text):
        ids = re.search(r"(?:espn)?cricinfo\.com/[^\s|\]}]*?(\d{3,})(?:\.html)?(?=[\s|\]}/<])", raw)
        row = re.sub(r"<ref[^>]*/>|<ref.*?</ref>|\{\{#tag:ref.*", "", raw, flags=re.S | re.I)
        cells = re.split(r"\n\s*[|!]|\|\||!!", row)[1:]
        person = re.search(r"\{\{\s*sort ?name\s*\|([^{}]*)\}\}", row, flags=re.I)
        if not person:
            if "Mat" in row or "BBI" in row:
                heads = [_list_cell(c) for c in cells if "colspan" not in c]
                if "Mat" in heads and columns:
                    columns = []       # a second table starts
                columns += [h for h in heads if not h.lower().startswith("ref")]
            continue
        if "Mat" not in columns:
            continue
        parts = [x.strip() for x in person.group(1).split("|")]
        plain = [x for x in parts if "=" not in x]
        if len(plain) < 2:
            continue
        name = f"{plain[0]} {plain[1]}".strip()
        dab = next((x.split("=")[1].strip() for x in parts if x.startswith("dab")), "")
        title = plain[2] if len(plain) > 2 and plain[2] else name + (f" ({dab})" if dab else "")
        values = dict(zip([c.lower() for c in columns], [_list_cell(c) for c in cells]))
        block = {field: 0 for field in _LIST_COLUMNS.values() if field not in ("innings_bat", "not_outs")}
        for column, field in _LIST_COLUMNS.items():
            if column not in values:
                continue
            value = values[column]
            if field in ("bat_avg", "bowl_avg"):
                block[field] = _float(value)
            elif field == "highest_score":
                block[field] = re.sub(r"[^\d*]", "", value) or "0"
            elif field == "best_bowling":
                block[field] = value if re.match(r"\d+/\d+$", value) else "-"
            else:
                block[field] = _int(value)
        block["five_wickets"] = 0     # not listed; best figures show if there was one
        if block["best_bowling"] and re.match(r"([5-9]|10)/", str(block["best_bowling"])):
            block["five_wickets"] = 1
        if block["balls_bowled"] and block["wickets"] and block["bowl_avg"]:
            block["economy"] = round(block["bowl_avg"] * block["wickets"] * 6 / block["balls_bowled"], 2)
        if 0 < block["matches"] <= 250 and block["bat_avg"] <= 150:
            rows.append((name, title, ids.group(1) if ids else None, block))
    return rows


def fetch_t20i_lists(countries, **limits):
    """{country: rows} for up to a dozen countries in one request."""
    titles = {f"List of {c} Twenty20 International cricketers": c for c in countries}
    data = _get(WIKIPEDIA_API, {"action": "query", "prop": "revisions", "rvprop": "content",
                                "rvslots": "main", "redirects": 1, "titles": "|".join(titles)}, **limits)
    query = data.get("query", {})
    for move in query.get("redirects", []):
        titles[move["to"]] = titles.get(move["from"])
    return {titles.get(page["title"]): parse_t20i_list(page["revisions"][0]["slots"]["main"]["content"])
            for page in query.get("pages", []) if page.get("revisions")}


_t20i_cache = {}


def _fill_t20i(player):
    """Add the T20I block from the country's list, if the article lacked it."""
    country = player["country"]
    if country not in _t20i_cache:
        try:
            _t20i_cache[country] = fetch_t20i_lists([country], timeout=12).get(country, [])
        except LookupUnavailable:
            return
    block = t20i_block(player, _t20i_cache[country])
    if block:
        player["formats"]["T20I"] = block
        player["_unlisted"].remove("T20I")


def t20i_block(player, rows):
    """This player's block from their country's list, by Cricinfo id, else by name."""
    if player.get("espn_id"):
        for _, _, pid, block in rows:
            if pid == player["espn_id"]:
                return dict(block)
    names = [r for r in rows if r[1] == player["_title"]] or [
        r for r in rows if tokens(r[0]) in (tokens(player["name"]), tokens(player["_full_name"]))]
    return dict(names[0][3]) if len(names) == 1 else None


# --- Lookup -----------------------------------------------------------------

def find_player(name, game_format):
    """Best match for a typed name as (player, score), or (None, 0).

    Between people who share a name, the one with the most matches in this
    format wins. Raises LookupUnavailable if Wikipedia can't be reached."""
    ranked = []
    for player in _search(name):
        score = match_score(name, player)
        if score >= MIN_SCORE:
            played = player["formats"].get(game_format, {}).get("matches", 0)
            international = sum(player["formats"].get(f, {}).get("matches", 0)
                                for f in ("Test", "ODI", "T20I"))
            ranked.append((bool(international), score, played, international, player))
    if not ranked:
        return None, 0
    best = max(ranked, key=lambda r: r[:4])
    if game_format == "T20I" and "T20I" in best[4]["_unlisted"]:
        _fill_t20i(best[4])
    return best[4], best[1]
