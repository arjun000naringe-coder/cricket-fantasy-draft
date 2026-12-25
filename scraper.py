import requests
from bs4 import BeautifulSoup
import json
import os
import re
import threading
from difflib import SequenceMatcher

import wiki_players
from wiki_players import LookupUnavailable

# Curated seed dataset — tracked in git, only changed by curation scripts.
DATA_PATH = os.path.join(os.path.dirname(__file__), "data", "players.json")
# Runtime overlay — players scraped (or enriched) during live games land here,
# gitignored, so deploys never conflict with what the running game learned.
# Merged over the seed by load_players(); promote into the seed via
# scripts (see repo docs) whenever you want to curate.
LIVE_PATH = os.path.join(os.path.dirname(__file__), "data", "players_live.json")

_live_lock = threading.Lock()

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.5",
}

FORMAT_LABELS = {
    "Test": "Test matches",
    "ODI": "One-Day Internationals",
    "T20I": "Twenty20 Internationals",
}


def _load_json(path):
    if os.path.exists(path):
        with open(path, "r") as f:
            return json.load(f)
    return []


def load_players():
    """Seed dataset with the live-scrape overlay merged on top.

    An overlay entry replaces its seed counterpart (matched by espn_id, then
    name) — it may carry enriched metadata; unmatched entries are appended."""
    base = _load_json(DATA_PATH)
    live = _load_json(LIVE_PATH)
    if not live:
        return base
    by_id = {p["espn_id"]: i for i, p in enumerate(base) if p.get("espn_id")}
    by_name = {p["name"].lower(): i for i, p in enumerate(base)}
    merged = list(base)
    for lp in live:
        idx = by_id.get(lp.get("espn_id")) if lp.get("espn_id") else None
        if idx is None:
            idx = by_name.get(lp["name"].lower())
        if idx is None:
            merged.append(lp)
        else:
            merged[idx] = lp
    return merged


def save_players(players):
    """Rewrite the curated seed. For curation/maintenance scripts only —
    runtime scrapes go through _upsert_live instead."""
    with open(DATA_PATH, "w") as f:
        json.dump(players, f, indent=2)


def _upsert_live(player):
    """Record one scraped/enriched player in the runtime overlay."""
    with _live_lock:
        live = _load_json(LIVE_PATH)
        for i, p in enumerate(live):
            same_id = player.get("espn_id") and p.get("espn_id") == player["espn_id"]
            if same_id or p["name"].lower() == player["name"].lower():
                live[i] = player
                break
        else:
            live.append(player)
        tmp = LIVE_PATH + ".tmp"
        with open(tmp, "w") as f:
            json.dump(live, f, indent=2)
        os.replace(tmp, LIVE_PATH)


NICKNAMES = {
    "msd": "MS Dhoni", "dhoni": "MS Dhoni",
    "abd": "AB de Villiers", "de villiers": "AB de Villiers",
    "vk": "Virat Kohli", "kohli": "Virat Kohli",
    "rohit": "Rohit Sharma", "hitman": "Rohit Sharma",
    "sachin": "Sachin Tendulkar", "tendulkar": "Sachin Tendulkar",
    "ponting": "Ricky Ponting",
    "warne": "Shane Warne",
    "murali": "Muttiah Muralitharan", "muralitharan": "Muttiah Muralitharan",
    "mcgrath": "Glenn McGrath",
    "wasim": "Wasim Akram", "akram": "Wasim Akram",
    "steyn": "Dale Steyn",
    "gayle": "Chris Gayle", "gail": "Chris Gayle", "universe boss": "Chris Gayle",
    "bumrah": "Jasprit Bumrah",
    "cummins": "Pat Cummins",
    "stokes": "Ben Stokes",
    "kallis": "Jacques Kallis",
    "gilchrist": "Adam Gilchrist", "gilly": "Adam Gilchrist",
    "lara": "Brian Lara",
    "dravid": "Rahul Dravid", "the wall": "Rahul Dravid",
    "sehwag": "Virender Sehwag",
    "smith": "Steve Smith",
    "williamson": "Kane Williamson",
    "root": "Joe Root",
    "babar": "Babar Azam",
    "warner": "David Warner",
    "ashwin": "Ravichandran Ashwin",
    "jadeja": "Ravindra Jadeja",
    "shakib": "Shakib Al Hasan",
    "starc": "Mitchell Starc",
    "rabada": "Kagiso Rabada",
    "rashid": "Rashid Khan",
    "pant": "Rishabh Pant",
    "buttler": "Jos Buttler",
    "maxwell": "Glenn Maxwell",
    "amla": "Hashim Amla",
    "sangakkara": "Kumar Sangakkara", "sanga": "Kumar Sangakkara",
    "jayawardene": "Mahela Jayawardene",
    "malinga": "Lasith Malinga",
    "kumble": "Anil Kumble",
    "harbhajan": "Harbhajan Singh",
    "anderson": "James Anderson", "jimmy": "James Anderson",
    "broad": "Stuart Broad",
    "flintoff": "Andrew Flintoff", "freddie": "Andrew Flintoff",
    "pollard": "Kieron Pollard",
    "russell": "Andre Russell",
    "bravo": "Dwayne Bravo",
    "afridi": "Shahid Afridi", "boom boom": "Shahid Afridi",
    "jayasuriya": "Sanath Jayasuriya",
    "dilshan": "Tillakaratne Dilshan",
    "de kock": "Quinton de Kock", "qdk": "Quinton de Kock",
    "du plessis": "Faf du Plessis", "faf": "Faf du Plessis",
    "hazlewood": "Josh Hazlewood",
    "shami": "Mohammed Shami",
    "siraj": "Mohammed Siraj",
    "sky": "Suryakumar Yadav", "surya": "Suryakumar Yadav",
    "hardik": "Hardik Pandya",
    "gill": "Shubman Gill",
    "punter": "Ricky Ponting",
    "tugga": "Steve Waugh",
    "pup": "Michael Clarke",
    "gaz": "Nathan Lyon",
    "binga": "Brett Lee",
    "huss": "Michael Hussey", "hussey": "Michael Hussey", "mr cricket": "Michael Hussey",
    "dizzy": "Jason Gillespie",
    "pigeon": "Glenn McGrath",
    "haydos": "Matthew Hayden", "hayden": "Matthew Hayden",
    "starcy": "Mitchell Starc",
    "davey": "David Warner",
    "maxi": "Glenn Maxwell",
    "smithy": "Steve Smith",
    "mitch": "Mitchell Johnson",
    "inzy": "Inzamam-ul-Haq", "inzamam": "Inzamam-ul-Haq",
    "akhtar": "Shoaib Akhtar", "shoaib": "Shoaib Akhtar",
    "waqar": "Waqar Younis",
    "kapil": "Kapil Dev",
    "ganguly": "Sourav Ganguly", "dada": "Sourav Ganguly",
    "zaheer": "Zaheer Khan",
    "lee": "Brett Lee",
    "imran": "Imran Khan",
}


def find_player_local(name, players=None):
    if players is None:
        players = load_players()
    name_lower = name.strip().lower()

    for p in players:
        if p["name"].lower() == name_lower:
            return p

    if name_lower in NICKNAMES:
        full_name = NICKNAMES[name_lower].lower()
        for p in players:
            if p["name"].lower() == full_name:
                return p

    for p in players:
        parts = p["name"].lower().split()
        if name_lower in parts:
            return p

    candidates = []
    for p in players:
        full_ratio = SequenceMatcher(None, name_lower, p["name"].lower()).ratio()
        if full_ratio > 0.75:
            candidates.append((p, full_ratio))

    if candidates:
        candidates.sort(key=lambda x: -x[1])
        return candidates[0][0]

    return None


def _find_player_local_strict(name, players):
    """Like find_player_local but requires last-name match for fuzzy results."""
    name_lower = name.strip().lower()
    input_parts = name_lower.split()
    input_last = input_parts[-1] if input_parts else ""

    for p in players:
        if p["name"].lower() == name_lower:
            return p

    if name_lower in NICKNAMES:
        full_name = NICKNAMES[name_lower].lower()
        for p in players:
            if p["name"].lower() == full_name:
                return p

    for p in players:
        parts = p["name"].lower().split()
        if name_lower in parts:
            return p

    candidates = []
    for p in players:
        pname_lower = p["name"].lower()
        pname_parts = pname_lower.split()
        p_last = pname_parts[-1] if pname_parts else ""

        full_ratio = SequenceMatcher(None, name_lower, pname_lower).ratio()
        if full_ratio > 0.75:
            last_ratio = SequenceMatcher(None, input_last, p_last).ratio()
            if last_ratio > 0.8:
                candidates.append((p, full_ratio))

    if candidates:
        candidates.sort(key=lambda x: -x[1])
        return candidates[0][0]

    return None


def find_player_candidates(name, players=None, max_results=3):
    if players is None:
        players = load_players()
    name_lower = name.strip().lower()

    if name_lower in NICKNAMES:
        full_name = NICKNAMES[name_lower].lower()
        for p in players:
            if p["name"].lower() == full_name:
                return [p]

    scored = []
    input_parts = name_lower.split()
    input_last = input_parts[-1] if input_parts else ""

    for p in players:
        pname = p["name"].lower()

        if pname == name_lower:
            return [p]

        if pname.startswith(name_lower) or name_lower.startswith(pname):
            scored.append((p, 0.95))
            continue

        if name_lower in pname or pname in name_lower:
            scored.append((p, 0.90))
            continue

        score = 0
        pname_parts = pname.split()
        p_last = pname_parts[-1] if pname_parts else ""

        full_ratio = SequenceMatcher(None, name_lower, pname).ratio()
        score = max(score, full_ratio)

        matching_parts = 0
        for ipart in input_parts:
            best_part_score = 0
            for ppart in pname_parts:
                pr = SequenceMatcher(None, ipart, ppart).ratio()
                best_part_score = max(best_part_score, pr)
            if best_part_score > 0.75:
                matching_parts += 1
                score = max(score, best_part_score * 0.9)

        if matching_parts >= 2:
            score = max(score, 0.85)

        if score > 0.7:
            if len(input_parts) > 1:
                last_sim = SequenceMatcher(None, input_last, p_last).ratio()
                first_sim = SequenceMatcher(None, input_parts[0], pname_parts[0]).ratio() if pname_parts else 0
                if last_sim < 0.6:
                    continue
                if last_sim < 0.85 and first_sim < 0.6:
                    continue
            scored.append((p, score))

    scored.sort(key=lambda x: -x[1])
    return [p for p, _ in scored[:max_results]]


def _search_player_espn_api(name):
    """Fallback: search via ESPN's autocomplete API."""
    url = f"https://site.web.api.espn.com/apis/common/v3/sports/cricket/cricinfo/athletes?query={requests.utils.quote(name)}&limit=5"
    try:
        resp = requests.get(url, headers=HEADERS, timeout=10)
        if resp.status_code != 200:
            return None, None, ""
        data = resp.json()
        athletes = data.get("items", data.get("athletes", []))
        if not athletes:
            return None, None, ""
        search_lower = name.strip().lower()
        for a in athletes:
            a_name = (a.get("displayName") or a.get("fullName", "")).lower()
            if search_lower in a_name or a_name in search_lower:
                return str(a["id"]), None, ""
        return str(athletes[0]["id"]), None, ""
    except (requests.RequestException, ValueError, KeyError):
        return None, None, ""


def _clean_search_name(name):
    """Strip honorifics and overly formal prefixes for ESPN search."""
    cleaned = re.sub(r'^(Sir|Lord|Dr|Dame)\s+', '', name, flags=re.IGNORECASE).strip()
    return cleaned


def _search_espn_html(name):
    """Search ESPN HTML and return candidates list."""
    url = f"https://search.espncricinfo.com/ci/content/player/search.html?search={requests.utils.quote(name)}"
    try:
        resp = requests.get(url, headers=HEADERS, timeout=10)
        soup = BeautifulSoup(resp.text, "html.parser")
        links = soup.find_all("a", href=re.compile(r"/content/player/\d+\.html"))
        candidates = []
        for link in links:
            match = re.search(r"/player/(\d+)\.html", link["href"])
            if match:
                pid = match.group(1)
                text = link.get_text(strip=True)
                country = ""
                container = link.parent.parent if link.parent else None
                if container:
                    for child in container.children:
                        if child == link.parent:
                            break
                        child_text = child.get_text(strip=True) if hasattr(child, "get_text") else str(child).strip()
                        if child_text:
                            country = child_text
                candidates.append((pid, text, country))
        return candidates
    except requests.RequestException:
        return []


def search_player_espn(name):
    cleaned = _clean_search_name(name)

    candidates = _search_espn_html(cleaned)
    if candidates:
        return _pick_best_candidate(candidates, cleaned)

    # If full name fails and has 3+ words, try first + last name only
    parts = cleaned.split()
    if len(parts) >= 3:
        short_name = f"{parts[0]} {parts[-1]}"
        candidates = _search_espn_html(short_name)
        if candidates:
            return _pick_best_candidate(candidates, cleaned)

    return _search_player_espn_api(cleaned)


def _extract_full_name(text):
    """Extract full name from ESPN search result text like 'Markram, AK (Aiden Markram, 1994- )'.
    Handles country-tagged entries like 'Pathan, Irfan K (Ind)\\n(Irfan Pathan, 1984- )'."""
    # Find all parenthesized groups and pick the best one (a real name, not "Ind")
    for m in re.finditer(r"\(([^)]+)\)", text):
        inner = m.group(1).strip()
        name_part = inner.split(",")[0].strip()
        if len(name_part) > 4 and " " in name_part and any(c.isalpha() for c in name_part):
            return name_part
    # Fallback: text before first paren, cleaned up
    before_paren = text.split("(")[0].strip()
    if before_paren and any(c.isalpha() for c in before_paren):
        return re.sub(r"\s+", " ", before_paren).strip()
    return text.split("\n")[0].strip()


def _pick_best_candidate(candidates, search_name):
    if len(candidates) == 1:
        full_name = _extract_full_name(candidates[0][1])
        country = candidates[0][2] if len(candidates[0]) > 2 else ""
        return candidates[0][0], full_name, country

    search_lower = search_name.strip().lower()
    search_parts = set(search_lower.split())

    all_parsed = []
    for item in candidates:
        pid, text = item[0], item[1]
        country = item[2] if len(item) > 2 else ""
        display_name = _extract_full_name(text)
        name_parts = set(display_name.lower().split())
        overlap = len(search_parts & name_parts)
        name_ratio = SequenceMatcher(None, search_lower, display_name.lower()).ratio()
        all_parsed.append((pid, text, display_name, overlap, name_ratio, country))

    all_parsed.sort(key=lambda x: (-x[3], -x[4]))

    if not all_parsed:
        full_name = _extract_full_name(candidates[0][1])
        country = candidates[0][2] if len(candidates[0]) > 2 else ""
        return candidates[0][0], full_name, country

    if len(all_parsed) == 1:
        return all_parsed[0][0], all_parsed[0][2], all_parsed[0][5]

    top_overlap = all_parsed[0][3]
    tied = [x for x in all_parsed if x[3] == top_overlap]

    if len(tied) == 1:
        return tied[0][0], tied[0][2], tied[0][5]

    # Prefer international players (those with a country tag from search)
    for pid, text, display_name, _, _, country in tied:
        if country and country in _MAJOR_TEAMS:
            return pid, display_name, country

    return tied[0][0], tied[0][2], tied[0][5]


BAT_STYLE_MAP = {
    "lhb": "Left", "left-hand bat": "Left",
    "rhb": "Right", "right-hand bat": "Right",
}

BOWL_STYLE_MAP = {
    "right-arm fast": "Right-arm fast",
    "right-arm medium-fast": "Right-arm medium-fast",
    "right-arm fast-medium": "Right-arm medium-fast",
    "right-arm medium": "Right-arm medium",
    "left-arm fast": "Left-arm fast",
    "left-arm medium-fast": "Left-arm medium-fast",
    "left-arm fast-medium": "Left-arm medium-fast",
    "left-arm medium": "Left-arm medium",
    "right-arm offbreak": "Right-arm offbreak",
    "right-arm legbreak": "Right-arm legbreak",
    "legbreak": "Leg break",
    "legbreak googly": "Leg break googly",
    "slow left-arm orthodox": "Slow left-arm orthodox",
    "left-arm wrist spin": "Left-arm wrist spin",
    "offbreak": "Offbreak",
    "slow left-arm chinaman": "Left-arm wrist spin",
}


_MAJOR_TEAMS = [
    "Australia", "Bangladesh", "England", "India", "Ireland",
    "New Zealand", "Pakistan", "South Africa", "Sri Lanka",
    "West Indies", "Zimbabwe", "Afghanistan",
]


def _infer_country_from_opponents(player_id):
    """Infer a player's country. ESPN API is the primary source now;
    statsguru inference is no longer available."""
    return "Unknown"


def _fetch_player_metadata_espn(player_id, search_full_name=None, search_country=None):
    url = f"https://site.web.api.espn.com/apis/common/v3/sports/cricket/cricinfo/athletes/{player_id}"
    try:
        resp = requests.get(url, headers=HEADERS, timeout=10)
        if resp.status_code == 200:
            data = resp.json()
            athlete = data.get("athlete", {})
            if athlete:
                # Prefer ESPN's shortName (clean common form, e.g. 'Viv Richards')
                # over the long formal displayName/fullName — keeps stored names
                # consistent with what users type and what dedup looks up.
                name = athlete.get("shortName") or athlete.get("displayName") or athlete.get("fullName", "")

                bat_hand = "Unknown"
                for bs in athlete.get("batStyle", []):
                    desc = bs.get("description", "").lower()
                    bat_hand = BAT_STYLE_MAP.get(desc, bat_hand)
                    if bat_hand != "Unknown":
                        break

                bowl_style_str = "N/A"
                for bw in athlete.get("bowlStyle", []):
                    desc = bw.get("description", "")
                    bowl_style_str = BOWL_STYLE_MAP.get(desc.lower(), desc)
                    break

                country = "Unknown"
                team = athlete.get("team", {})
                if team.get("displayName"):
                    country = team["displayName"]

                return {
                    "name": name,
                    "country": country,
                    "bat_hand": bat_hand,
                    "bowl_style": bowl_style_str,
                    "_from_api": True,
                }
    except (requests.RequestException, ValueError):
        pass

    # Fallback: use search_full_name + country from HTML search
    if not search_full_name:
        return None
    country = search_country or _infer_country_from_opponents(player_id)
    return {
        "name": search_full_name,
        "country": country,
        "bat_hand": "Unknown",
        "bowl_style": "N/A",
        "_from_api": False,
    }


def _fetch_statsguru_allround(player_id):
    url = f"https://stats.espncricinfo.com/ci/engine/player/{player_id}.html?class=11;template=results;type=allround"
    try:
        resp = requests.get(url, headers=HEADERS, timeout=15)
        if resp.status_code != 200:
            return None
        soup = BeautifulSoup(resp.text, "html.parser")
    except requests.RequestException:
        return None

    for table in soup.find_all("table"):
        caption = table.find("caption")
        if not caption or "summary" not in caption.get_text(strip=True).lower():
            continue

        rows = table.find_all("tr")
        if len(rows) < 2:
            continue

        headers = [c.get_text(strip=True) for c in rows[0].find_all(["th", "td"])]

        formats = {}
        for row in rows[1:]:
            cells = [c.get_text(strip=True) for c in row.find_all(["th", "td"])]
            if not cells or not cells[0]:
                continue

            grouping = cells[0]
            fmt = None
            for fmt_key, label in FORMAT_LABELS.items():
                if grouping == label:
                    fmt = fmt_key
                    break
            if not fmt:
                continue

            def col(name):
                try:
                    idx = headers.index(name)
                    return cells[idx] if idx < len(cells) else ""
                except ValueError:
                    return ""

            formats[fmt] = {
                "matches": _to_int(col("Mat")),
                "runs": _to_int(col("Runs")),
                "bat_avg": _to_float(col("Bat Av")),
                "hundreds": _to_int(col("100")),
                "highest_score": col("HS") or "0",
                "wickets": _to_int(col("Wkts")),
                "bowl_avg": _to_float(col("Bowl Av")),
                "best_bowling": col("BBI") or "-",
                "five_wickets": _to_int(col("5")),
                "catches": _to_int(col("Ct")),
                "stumpings": _to_int(col("St")),
            }

        return formats if formats else None

    return None


def _overs_to_balls(overs_text):
    """Cricket overs notation -> balls: '110.2' = 110 overs 2 balls = 662."""
    text = str(overs_text or "").strip()
    m = re.match(r"^(\d+)(?:\.(\d))?$", text)
    if not m:
        return 0
    return int(m.group(1)) * 6 + int(m.group(2) or 0)


def _fetch_statsguru_summary(player_id, cls, typ):
    """Fetch a statsguru career-summary table. Returns (headers, rows) where
    rows are lists of cell strings, or (None, None) on failure."""
    url = f"https://stats.espncricinfo.com/ci/engine/player/{player_id}.html?class={cls};template=results;type={typ}"
    try:
        resp = requests.get(url, headers=HEADERS, timeout=15)
        if resp.status_code != 200:
            return None, None
        soup = BeautifulSoup(resp.text, "html.parser")
    except requests.RequestException:
        return None, None

    for table in soup.find_all("table"):
        caption = table.find("caption")
        if not caption or "summary" not in caption.get_text(strip=True).lower():
            continue
        trs = table.find_all("tr")
        if len(trs) < 2:
            continue
        headers = [c.get_text(strip=True) for c in trs[0].find_all(["th", "td"])]
        rows = []
        for tr in trs[1:]:
            cells = [c.get_text(strip=True) for c in tr.find_all(["th", "td"])]
            if cells and cells[0]:
                rows.append(cells)
        return headers, rows
    return None, None


def _col_getter(headers, cells):
    def col(name):
        try:
            idx = headers.index(name)
            return cells[idx] if idx < len(cells) else ""
        except ValueError:
            return ""
    return col


def _fetch_statsguru_batting(player_id):
    headers, rows = _fetch_statsguru_summary(player_id, 11, "batting")
    if not headers:
        return {}
    result = {}
    for cells in rows:
        fmt = next((k for k, label in FORMAT_LABELS.items() if cells[0] == label), None)
        if not fmt:
            continue
        col = _col_getter(headers, cells)
        result[fmt] = {
            "innings_bat": _to_int(col("Inns")),
            "fifties": _to_int(col("50")),
            "not_outs": _to_int(col("NO")),
            "balls_faced": _to_int(col("BF")),
            "bat_sr": _to_float(col("SR")),
        }
    return result


def _fetch_statsguru_bowling(player_id):
    headers, rows = _fetch_statsguru_summary(player_id, 11, "bowling")
    if not headers:
        return {}
    result = {}
    for cells in rows:
        fmt = next((k for k, label in FORMAT_LABELS.items() if cells[0] == label), None)
        if not fmt:
            continue
        col = _col_getter(headers, cells)
        result[fmt] = {
            "innings_bowl": _to_int(col("Inns")),
            "balls_bowled": _overs_to_balls(col("Overs")),
            "economy": _to_float(col("Econ")),
        }
    return result


# Statsguru class=6 ("all Twenty20") career summaries group by TEAM first, then
# by opposition ("v X"), host ("in X") and home/away — sum only the team rows.
_T20_NON_TEAM = re.compile(r"^(v |in |home$|away$|neutral)", re.IGNORECASE)


def _sum_t20_rows(headers, rows, cols_int, cols_balls=()):
    def accumulate(row_filter):
        totals = {c: 0 for c in list(cols_int) + list(cols_balls)}
        for cells in rows:
            if not row_filter(cells[0]):
                continue
            col = _col_getter(headers, cells)
            for c in cols_int:
                totals[c] += _to_int(col(c))
            for c in cols_balls:
                totals[c] += _overs_to_balls(col(c))
        return totals

    # Team rows come first; stop at the opposition/host groupings.
    seen_non_team = []
    def is_team_row(g):
        if seen_non_team or _T20_NON_TEAM.match(g):
            seen_non_team.append(g)
            return False
        return True
    totals = accumulate(is_team_row)
    if totals.get("Mat", 1) == 0:
        # Single-team players get NO team rows on statsguru — their summary
        # starts straight at "v Opponent". Those rows partition the career
        # (each match has exactly one opponent), so summing them is the total.
        totals = accumulate(lambda g: bool(re.match(r"^v ", g)))
    return totals


def fetch_all_t20_stats(player_id):
    """Combined career stats across ALL T20 cricket (T20Is + IPL + leagues),
    from statsguru class=6. Returns a format-block dict or None."""
    bh, brows = _fetch_statsguru_summary(player_id, 6, "batting")
    if not bh:
        return None
    bat = _sum_t20_rows(bh, brows, ["Mat", "Inns", "NO", "Runs", "BF", "100", "50"])
    if bat["Mat"] == 0:
        return None

    dismissals = max(bat["Inns"] - bat["NO"], 0)
    block = {
        "matches": bat["Mat"],
        "innings_bat": bat["Inns"],
        "not_outs": bat["NO"],
        "runs": bat["Runs"],
        "bat_avg": round(bat["Runs"] / dismissals, 2) if dismissals else 0.0,
        "balls_faced": bat["BF"],
        "bat_sr": round(bat["Runs"] * 100.0 / bat["BF"], 2) if bat["BF"] else 0.0,
        "hundreds": bat["100"],
        "fifties": bat["50"],
        "wickets": 0,
        "bowl_avg": 0.0,
        "economy": 0.0,
        "balls_bowled": 0,
        "innings_bowl": 0,
        "five_wickets": 0,
    }

    wh, wrows = _fetch_statsguru_summary(player_id, 6, "bowling")
    if wh:
        bowl = _sum_t20_rows(wh, wrows, ["Inns", "Runs", "Wkts", "5"], cols_balls=["Overs"])
        block.update({
            "wickets": bowl["Wkts"],
            "bowl_avg": round(bowl["Runs"] / bowl["Wkts"], 2) if bowl["Wkts"] else 0.0,
            "economy": round(bowl["Runs"] * 6.0 / bowl["Overs"], 2) if bowl["Overs"] else 0.0,
            "balls_bowled": bowl["Overs"],
            "innings_bowl": bowl["Inns"],
            "five_wickets": bowl["5"],
        })
    return block


def fetch_player_profile_espn(player_id, search_full_name=None, search_country=None):
    metadata = _fetch_player_metadata_espn(player_id, search_full_name=search_full_name, search_country=search_country)
    if not metadata:
        return None

    allround = _fetch_statsguru_allround(player_id)
    if allround:
        batting_extra = _fetch_statsguru_batting(player_id)
        bowling_extra = _fetch_statsguru_bowling(player_id)
        for fmt, stats in allround.items():
            stats.update(batting_extra.get(fmt, {}))
            stats.setdefault("innings_bat", 0)
            stats.setdefault("fifties", 0)
            stats.update(bowling_extra.get(fmt, {}))
            stats.setdefault("innings_bowl", 0)

    if not allround:
        return None

    role = _determine_role(allround, metadata["bowl_style"])

    return {
        "name": metadata["name"],
        "country": metadata["country"],
        "role": role,
        "bat_hand": metadata["bat_hand"],
        "bowl_style": metadata["bowl_style"],
        "formats": allround,
        "_from_api": metadata.get("_from_api", False),
    }


def _determine_role(formats, bowl_style):
    intl_keys = {"Test", "ODI", "T20I"}
    intl = {k: f for k, f in formats.items() if k in intl_keys}
    total_runs = sum(f.get("runs", 0) or 0 for f in intl.values())
    total_wickets = sum(f.get("wickets", 0) or 0 for f in intl.values())
    total_stumpings = sum(f.get("stumpings", 0) or 0 for f in intl.values())
    best_bat_avg = max((f.get("bat_avg", 0) or 0 for f in intl.values()), default=0)

    if total_stumpings > 5:
        return "Wicket-keeper"
    if total_runs > 2000 and total_wickets > 100 and best_bat_avg >= 25:
        return "All-rounder"
    if total_wickets > 100 and best_bat_avg < 25:
        return "Bowler"
    if total_runs > 3000 and total_wickets <= 100:
        return "Batsman"
    if total_wickets > 50 and total_runs < 2000:
        return "Bowler"
    if total_runs > 1000:
        return "Batsman"
    if total_wickets > 20:
        return "Bowler"
    return "All-rounder"


def _is_metadata_partial(player):
    """Check if a player record was scraped from an unreliable source."""
    return bool(player.get("partial_metadata"))


def _find_by_espn_id(espn_id, players):
    """Find a player by ESPN ID — the stable dedup key."""
    for p in players:
        if p.get("espn_id") == espn_id:
            return p
    return None


def _update_metadata(existing, profile):
    """Update a player's metadata fields from a fresh profile."""
    changed = False
    for fmt, stats in profile["formats"].items():
        if fmt not in existing.get("formats", {}):
            existing.setdefault("formats", {})[fmt] = stats
            changed = True
        else:
            existing["formats"][fmt] = stats
            changed = True
    for field in ("country", "bat_hand", "role"):
        if existing.get(field) in ("Unknown", None) and profile.get(field) not in ("Unknown", None):
            existing[field] = profile[field]
            changed = True
    if existing.get("bowl_style") in ("Unknown",) and profile.get("bowl_style") not in ("Unknown",):
        existing["bowl_style"] = profile["bowl_style"]
        changed = True
    if not existing.get("espn_id") and profile.get("espn_id"):
        existing["espn_id"] = profile["espn_id"]
        changed = True
    return changed


def _already_known(found, players):
    """The record we already hold for a looked-up player, if any."""
    names = {" ".join(wiki_players.tokens(n)) for n in (found["name"], found["_full_name"]) if n}
    for p in players:
        if p.get("wiki_title") == found["_title"]:
            return p
    for p in players:
        # A record with another title is a namesake, not the same person.
        if not p.get("wiki_title") and " ".join(wiki_players.tokens(p["name"])) in names:
            return p
    return None


def to_record(found):
    """Database record for a player returned by wiki_players."""
    record = {
        "name": found["name"],
        "country": found["country"],
        "role": found["role"] or _determine_role(found["formats"], found["bowl_style"]),
        "bat_hand": found["bat_hand"],
        "bowl_style": found["bowl_style"],
        "formats": found["formats"],
        "wiki_title": found["_title"],
    }
    if found.get("espn_id"):
        record["espn_id"] = found["espn_id"]
    if found["_unlisted"]:
        # Played, but the source has no figures. Lets the game say so rather
        # than claim they never played the format.
        record["no_stats_for"] = found["_unlisted"]
    return record


def look_up_player(name, game_format):
    """Find a player who isn't in the database and save them.

    Returns (player, exact). exact is False when the name typed was only close,
    so the caller should check with the user. player is None if there is no such
    cricketer. Raises LookupUnavailable if the source can't be reached."""
    try:
        found, score = wiki_players.find_player(name, game_format)
    except LookupUnavailable as e:
        print(f"  Player lookup unavailable for {name!r}: {e}", flush=True)
        raise
    if not found:
        return None, False
    exact = score >= wiki_players.EXACT

    players = load_players()
    existing = _already_known(found, players)
    if existing:
        missing = {f: b for f, b in found["formats"].items()
                   if f not in existing.get("formats", {})}
        no_stats = [f for f in found["_unlisted"] if f not in existing.get("formats", {})]
        if missing or no_stats != existing.get("no_stats_for", []):
            existing.setdefault("formats", {}).update(missing)
            existing.setdefault("wiki_title", found["_title"])
            existing["no_stats_for"] = no_stats
            _upsert_live(existing)
        return existing, exact

    record = to_record(found)
    if any(p["name"].lower() == record["name"].lower() for p in players):
        record["name"] = found["_title"]   # 'Steve Smith (cricketer, born 1961)'
    _upsert_live(record)
    return record, exact


def scrape_and_cache(name, game_format):
    """Player record with stats in this format, or None. Used by scripts."""
    existing = _find_player_local_strict(name, load_players())
    if existing and game_format in existing.get("formats", {}):
        return existing
    try:
        player, _ = look_up_player(name, game_format)
    except LookupUnavailable:
        return None
    return player if player and game_format in player["formats"] else None


def _to_int(val):
    try:
        return int(re.sub(r"[^\d]", "", str(val)) or "0")
    except ValueError:
        return 0


def _to_float(val):
    try:
        return float(re.sub(r"[^\d.]", "", str(val)) or "0")
    except ValueError:
        return 0.0
