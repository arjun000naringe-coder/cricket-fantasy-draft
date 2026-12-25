import json
import os
import re
import threading
import time
import uuid
from collections import OrderedDict, defaultdict, deque

from flask import Flask, render_template, request, jsonify
from game_engine import Game
from bot_player import BotPlayer
from constraints import get_random_constraint
from prompt_generator import generate_prompt
from llm_client import chat

app = Flask(__name__)

# In-memory game store: newest-last, capped so a public instance can't grow unbounded.
games = OrderedDict()
MAX_GAMES = 300

VOTES_FILE = os.path.join(os.path.dirname(__file__), "data", "votes.json")
_votes_lock = threading.Lock()


def _load_votes():
    if os.path.exists(VOTES_FILE):
        with open(VOTES_FILE) as f:
            return json.load(f)
    return []


def _save_vote(vote):
    with _votes_lock:
        all_votes = _load_votes()
        all_votes.append(vote)
        tmp = VOTES_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(all_votes, f, indent=2)
        os.replace(tmp, VOTES_FILE)

ROLE_ORDER = {"Batsman": 0, "Wicket-keeper": 1, "All-rounder": 2, "Bowler": 3}


def _sanitize(text, maxlen=60):
    """Neutralize HTML injection in user-supplied text that is echoed into the
    chat UI via innerHTML. Strips angle brackets only, so names with apostrophes
    (O'Brien, D'Arcy) still match the player database."""
    return re.sub(r"[<>]", "", str(text or ""))[:maxlen].strip()


def _register_game(game):
    game_id = uuid.uuid4().hex
    games[game_id] = game
    while len(games) > MAX_GAMES:
        games.popitem(last=False)
    return game_id


# --- Simple per-IP rate limiting (in-process; assumes a single worker) ---

_RATE_BUCKETS = defaultdict(deque)
_RATE_LIMITS = {  # path -> (max requests, window seconds)
    "/api/simulate": (6, 600),
    "/api/hint": (20, 60),
}
_DEFAULT_LIMIT = (60, 60)


@app.before_request
def _rate_limit():
    if not request.path.startswith("/api/"):
        return None
    ip = (request.headers.get("X-Forwarded-For") or request.remote_addr or "?").split(",")[0].strip()
    limit, window = _RATE_LIMITS.get(request.path, _DEFAULT_LIMIT)
    now = time.time()
    bucket = _RATE_BUCKETS[(ip, request.path)]
    while bucket and bucket[0] < now - window:
        bucket.popleft()
    if len(bucket) >= limit:
        return jsonify({"error": "Slow down — too many requests. Try again in a bit."}), 429
    bucket.append(now)
    return None


def _format_stats_card(player, game_format):
    fmt = player.get("formats", {}).get(game_format, {})
    if not fmt:
        return None

    role = player.get("role", "Unknown")
    bat_hand = player.get("bat_hand", "?")
    bowl_style = player.get("bowl_style", "N/A")
    role_line = role
    if bat_hand != "?":
        role_line += f" · {bat_hand}-hand bat"
    if bowl_style and bowl_style != "N/A":
        role_line += f" · {bowl_style}"

    def v(key):
        val = fmt.get(key)
        return val if val not in (None, "", 0, 0.0) else "–"

    # Uniform stat layout per format: limited overs surfaces SR and economy,
    # Tests keep the classic five.
    if game_format in ("ODI", "T20I"):
        items = [
            ("Mat", fmt.get("matches", "–"), False),
            ("Runs", fmt.get("runs", 0), False),
            ("BatAvg", v("bat_avg"), False),
            ("SR", v("bat_sr"), True),
            ("Wkts", fmt.get("wickets", 0), False),
            ("BowlAvg", v("bowl_avg"), False),
            ("Econ", v("economy"), True),
        ]
    else:
        items = [
            ("Mat", fmt.get("matches", "–"), False),
            ("Runs", fmt.get("runs", 0), False),
            ("BatAvg", v("bat_avg"), False),
            ("Wkts", fmt.get("wickets", 0), False),
            ("BowlAvg", v("bowl_avg"), False),
        ]

    stat_spans = ""
    for label, val, hl in items:
        vcls = "stat-highlight" if hl else "stat-value"
        stat_spans += (f'<div class="stat-item"><div class="stat-label">{label}</div>'
                       f'<div class="{vcls}">{val}</div></div>')

    name = _sanitize(player.get("name", "Unknown"))
    country = _sanitize(player.get("country", "?"))

    return (
        f'<div class="player-card">'
        f'<div class="player-card-header">'
        f'<span><span class="player-name-main">{name}</span> <span class="player-country">— {country}</span></span>'
        f'<span class="badge badge-added">ADDED</span>'
        f'</div>'
        f'<div class="player-card-body">'
        f'<div class="player-card-role">{role_line}</div>'
        f'<div class="stats-grid">{stat_spans}</div>'
        f'</div>'
        f'</div>'
    )


def _extract_commentary(text):
    import re
    quoted = re.findall(r'"([^"]{15,})"', text)
    if quoted:
        return quoted[-1]
    lines = [l.strip() for l in text.strip().splitlines() if l.strip()]
    if lines:
        last = lines[-1].strip('"').strip()
        if len(last) > 10:
            return last
    return text.strip().strip('"')[:150]


def _generate_pick_commentary(player, game_format, constraint):
    fmt_stats = player.get("formats", {}).get(game_format, {})
    try:
        result = chat(
            messages=[{
                "role": "user",
                "content": f'The player just drafted {player["name"]} ({player.get("country", "?")}, {player.get("role", "?")}) in a {game_format} fantasy game with constraint: "{constraint}". Stats: {fmt_stats}. Write ONE short, fun, debate-sparking sentence about this pick. Be opinionated — praise bold picks, question safe ones, reference rivalries or iconic moments. No more than 25 words. Reply with ONLY the sentence, nothing else.',
            }],
            system="You are a cricket fantasy draft commentator. Be witty, opinionated, and fun. Reply with ONLY one sentence, no explanation or reasoning.",
            max_tokens=60,
        )
        return _extract_commentary(result)
    except Exception:
        return ""


def _order_team(team):
    return sorted(team, key=lambda p: ROLE_ORDER.get(p.get("role", "Unknown"), 5))


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/start", methods=["POST"])
def start_game():
    data = request.json
    num_players = data.get("num_players", 1)
    player_names = data.get("player_names", [])
    if not player_names:
        player_names = [data.get("player_name", "Player 1")]
    player_names = [_sanitize(n, 30) or f"Player {i + 1}" for i, n in enumerate(player_names[:4])]
    num_players = len(player_names)
    game_format = data.get("format", "T20I")
    venue_country = data.get("venue_country", "Worldwide")
    constraint_choice = data.get("constraint_choice", "random")

    if constraint_choice == "random":
        constraint = get_random_constraint(game_format)
    elif constraint_choice == "ai":
        constraint = generate_prompt(game_format)
    else:
        constraint = _sanitize(data.get("custom_constraint", ""), 250)
        if not constraint:
            constraint = get_random_constraint(game_format)

    vs_bot = data.get("vs_bot", False)
    bots = {}
    if vs_bot:
        bot_name = "Cricket Geek"
        player_names = [player_names[0], bot_name]
        num_players = 2
        bots[bot_name] = BotPlayer(bot_name, game_format, constraint)

    game = Game(num_players, player_names, game_format, constraint, venue_country=venue_country, bots=bots)
    game_id = _register_game(game)

    from cricket_engine_v2 import country_pitch_desc
    return jsonify({
        "game_id": game_id,
        "constraint": constraint,
        "format": game_format,
        "player_names": player_names,
        "venue_country": venue_country,
        "pitch_desc": country_pitch_desc(venue_country),
        "current_turn": game.current_player,
        "vs_bot": vs_bot,
    })


@app.route("/api/pick", methods=["POST"])
def make_pick():
    data = request.json
    game_id = data.get("game_id")
    cricketer = _sanitize(data.get("cricketer", ""))
    confirmed_index = data.get("confirmed_index")
    confirmed_player = _sanitize(data.get("confirmed_player", "")) or None

    game = games.get(game_id)
    if not game:
        return jsonify({"error": "Game not found. Start a new game."}), 404

    def _pick_success_response(picked_player, game):
        stats = _format_stats_card(picked_player, game.game_format)
        prev_player = game.player_names[(game.current_turn_index - 1) % game.num_players]
        return jsonify({
            "status": "picked",
            "player": _player_summary(picked_player, game.game_format),
            "stats": stats,
            "picked_for": prev_player,
            "current_turn": game.current_player,
            "pick_number": len(game.teams[prev_player]),
            "next_pick": len(game.teams[game.current_player]) + 1,
            "draft_complete": game.is_draft_complete(),
        })

    if confirmed_player:
        for p in game.players_db:
            if p["name"] == confirmed_player:
                success, message, action = game.make_pick(cricketer, confirmed_player=p)
                if success:
                    return _pick_success_response(p, game)
                else:
                    return jsonify({"status": "rejected", "message": message})
        return jsonify({"status": "rejected", "message": "Player not found."})

    if not cricketer:
        return jsonify({"status": "rejected", "message": "Type a cricketer's name to pick them."})

    force_espn = data.get("force_espn", False)
    if force_espn:
        from scraper import scrape_and_cache
        player_data = scrape_and_cache(cricketer, game.game_format)
        if player_data:
            game.players_db = __import__('scraper').load_players()
            for picked in game.all_picked:
                if picked["name"].lower() == player_data["name"].lower():
                    return jsonify({"status": "rejected", "message": f"{player_data['name']} has already been picked."})
            return jsonify({
                "status": "confirm",
                "message": f"Found: <b>{player_data['name']}</b> ({player_data.get('country', '?')}, {player_data.get('role', '?')}). Add to team?",
                "candidate": player_data["name"],
            })
        else:
            return jsonify({"status": "rejected", "message": f"Could not find {cricketer} on ESPNcricinfo."})

    success, message, action = game.make_pick(cricketer)

    if action:
        action_type, action_data = action
        if action_type == "confirm":
            return jsonify({
                "status": "confirm",
                "message": f"Did you mean <b>{action_data['name']}</b> ({action_data.get('country', '?')}, {action_data.get('role', '?')})?",
                "candidate": action_data["name"],
            })
        elif action_type == "choose":
            candidates = []
            for p in action_data:
                candidates.append({
                    "name": p["name"],
                    "country": p.get("country", "?"),
                    "role": p.get("role", "?"),
                })
            return jsonify({
                "status": "choose",
                "message": "Multiple matches found. Which one?",
                "candidates": candidates,
            })

    if success:
        picked = game.all_picked[-1]
        return _pick_success_response(picked, game)
    else:
        return jsonify({"status": "rejected", "message": message})


def _player_summary(player, game_format):
    return {
        "name": player.get("name"),
        "country": player.get("country", "?"),
        "role": player.get("role", "?"),
        "bat_hand": player.get("bat_hand", "?"),
        "bowl_style": player.get("bowl_style", "N/A"),
    }


@app.route("/api/teams_raw", methods=["POST"])
def get_teams_raw():
    data = request.json
    game_id = data.get("game_id")
    game = games.get(game_id)
    if not game:
        return jsonify({"error": "Game not found."}), 404
    teams = {}
    for name in game.player_names:
        teams[name] = game.teams[name]
    return jsonify({"teams": teams, "format": game.game_format})


@app.route("/api/hint", methods=["POST"])
def get_hint():
    data = request.json
    game_id = data.get("game_id")
    game = games.get(game_id)
    if not game:
        return jsonify({"error": "Game not found."}), 404

    hint = game.get_hint()
    return jsonify({"hint": hint})


def _build_team_data(player_name, game):
    team = game.teams[player_name]
    ordered = _order_team(team)
    players = []
    for i, p in enumerate(ordered, 1):
        fmt = p.get("formats", {}).get(game.game_format, {})
        players.append({
            "number": i,
            "name": p["name"],
            "country": p.get("country", "?"),
            "role": p.get("role", "?"),
            "runs": fmt.get("runs", "-"),
            "bat_avg": fmt.get("bat_avg", "-"),
            "wickets": fmt.get("wickets", "-"),
            "bowl_avg": fmt.get("bowl_avg", "-"),
        })
    return {
        "team_name": f"{player_name}'s XI",
        "format": game.game_format,
        "count": len(team),
        "players": players,
    }


@app.route("/api/team", methods=["POST"])
def get_team():
    data = request.json
    game_id = data.get("game_id")
    game = games.get(game_id)
    if not game:
        return jsonify({"error": "Game not found."}), 404

    if game.num_players == 1:
        data = _build_team_data(game.player_names[0], game)
        data["next_pick"] = game.current_pick_number
        return jsonify(data)
    else:
        teams = [_build_team_data(name, game) for name in game.player_names]
        return jsonify({"teams": teams, "format": game.game_format, "next_pick": game.current_pick_number})


@app.route("/api/bot_pick", methods=["POST"])
def bot_pick():
    data = request.json
    game_id = data.get("game_id")
    game = games.get(game_id)
    if not game:
        return jsonify({"error": "Game not found."}), 404
    if not game.is_bot(game.current_player):
        return jsonify({"error": "Current player is not a bot."}), 400

    res = game.bot_take_turn()
    if not res["player"]:
        return jsonify({"status": "failed", "message": "Bot couldn't find a valid pick."})

    picked = game.all_picked[-1]
    prev_idx = (game.current_turn_index - 1) % game.num_players
    prev_player = game.player_names[prev_idx]
    stats = _format_stats_card(picked, game.game_format)

    return jsonify({
        "status": "picked",
        "player": _player_summary(picked, game.game_format),
        "stats": stats,
        "picked_for": prev_player,
        "current_turn": game.current_player,
        "pick_number": len(game.teams[prev_player]),
        "next_pick": len(game.teams[game.current_player]) + 1,
        "draft_complete": game.is_draft_complete(),
        "attempts": len(res["attempts"]),
        "fallback": res["fallback"],
    })


@app.route("/api/vote", methods=["POST"])
def cast_vote():
    data = request.json
    game_id = data.get("game_id")
    game = games.get(game_id)
    if not game:
        return jsonify({"error": "Game not found."}), 404
    vote = {
        "game_id": game_id,
        "pick_number": data.get("pick_number"),
        "player_name": _sanitize(data.get("player_name", "")),
        "picked_for": _sanitize(data.get("picked_for", "")),
        "vote": data.get("vote"),  # "up" or "down"
        "constraint": game.constraint,
        "format": game.game_format,
        "timestamp": time.time(),
    }
    _save_vote(vote)
    return jsonify({"status": "ok"})


@app.route("/api/votes", methods=["GET"])
def get_votes():
    direction = request.args.get("filter", "down")
    all_votes = _load_votes()
    filtered = [v for v in all_votes if v["vote"] == direction] if direction != "all" else all_votes
    return jsonify({"votes": filtered, "total": len(filtered)})


@app.route("/api/reroll_constraint", methods=["POST"])
def reroll_constraint():
    data = request.json
    game_format = data.get("format", "T20I")
    constraint = get_random_constraint(game_format)
    return jsonify({"constraint": constraint})


if os.environ.get("DEV_PREFILL") == "1":
    # Local development only (never set in production): prefill a finished
    # 2-team draft so the simulate flow can be tested without 22 picks.
    @app.route("/api/dev/prefill", methods=["POST"])
    def dev_prefill():
        from scraper import load_players
        data = request.json or {}
        game_format = data.get("format", "T20I")
        venue_country = data.get("venue_country", "India")
        players_db = load_players()
        pool = [p for p in players_db
                if game_format in p.get("formats", {}) and
                p["formats"][game_format].get("matches", 0) >= 20]
        pool.sort(key=lambda p: p["formats"][game_format].get("matches", 0), reverse=True)
        game = Game(2, ["DevA", "DevB"], game_format,
                    "Only select players who have played international cricket",
                    venue_country=venue_country)
        game.teams["DevA"] = pool[0:22:2]
        game.teams["DevB"] = pool[1:22:2]
        game.all_picked = game.teams["DevA"] + game.teams["DevB"]
        game_id = _register_game(game)
        return jsonify({"game_id": game_id})


@app.route("/api/venues", methods=["GET"])
def get_venues():
    from match_simulator import VENUES
    from cricket_engine_v2 import country_pitch_desc
    return jsonify({
        "countries": list(VENUES.keys()),
        "pitches": {c: country_pitch_desc(c) for c in VENUES.keys()},
    })


@app.route("/api/simulate", methods=["POST"])
def simulate_match_endpoint():
    from match_simulator import simulate_series_web
    data = request.json
    game_id = data.get("game_id")
    num_matches = data.get("num_matches", 1)
    game = games.get(game_id)
    if not game:
        return jsonify({"error": "Game not found."}), 404
    # Venue is chosen at game setup (pre-draft); body override kept for old clients.
    venue_country = data.get("venue_country") or game.venue_country

    if game.num_players < 2:
        return jsonify({"error": "Need at least 2 teams to simulate."}), 400

    matchups = []
    for i in range(len(game.player_names)):
        for j in range(i + 1, len(game.player_names)):
            matchups.append((game.player_names[i], game.player_names[j]))

    all_results = []
    for team_a_name, team_b_name in matchups:
        team_a = game.teams[team_a_name]
        team_b = game.teams[team_b_name]
        result = simulate_series_web(
            team_a, team_b,
            f"{team_a_name}'s XI", f"{team_b_name}'s XI",
            venue_country, game.game_format, num_matches,
        )
        all_results.append({
            "team_a": team_a_name,
            "team_b": team_b_name,
            **result,
        })

    return jsonify({"results": all_results})


if __name__ == "__main__":
    # Debug (and the Werkzeug debugger, which allows code execution) must be
    # opted into explicitly — never expose it on a public server.
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1", port=5050)
