import re
import time
from scraper import find_player_local, find_player_candidates, load_players, look_up_player, LookupUnavailable
from prompt_generator import validate_player_against_constraint, generate_hint
from constraint_checker import validate_constraint
from constraint_verdicts import get_verdict, store_verdict
from llm_client import chat


def _is_valid_player_name(name):
    if not name or len(name) > 50:
        return False
    if re.search(r'[0-9/():\[\]{}]', name):
        return False
    if len(name.split()) > 6:
        return False
    noise = ["innings", "wicket", "bowler", "batsmen", "scored", "average",
             "select", "constraint", "fantasy", "draft", "pick ", "analyze"]
    lower = name.lower()
    if any(w in lower for w in noise):
        return False
    return True


class Game:
    def __init__(self, num_players, player_names, game_format, constraint, venue_country="Worldwide", bots=None):
        self.num_players = num_players
        self.player_names = player_names
        self.game_format = game_format
        self.constraint = constraint
        self.venue_country = venue_country
        self.teams = {name: [] for name in player_names}
        self.current_turn_index = 0
        self.all_picked = []
        self.hinted_players = []
        self.players_db = load_players()
        self.bots = bots or {}   # name -> BotPlayer
        self._bot_rejected = {}  # name -> [(tried_name, reason)] persisted across the whole draft

    def is_bot(self, name):
        return name in self.bots

    @property
    def current_player(self):
        return self.player_names[self.current_turn_index]

    @property
    def current_pick_number(self):
        return len(self.teams[self.current_player]) + 1

    def is_draft_complete(self):
        return all(len(team) == 11 for team in self.teams.values())

    def advance_turn(self):
        self.current_turn_index = (self.current_turn_index + 1) % self.num_players

    def resolve_player(self, cricketer_name):
        name_lower = cricketer_name.strip().lower()

        # Exact match — no confirmation needed
        for p in self.players_db:
            if p["name"].lower() == name_lower:
                return p, True

        # Check nickname — resolve via fuzzy matching on the target name
        from scraper import NICKNAMES
        if name_lower in NICKNAMES:
            nick_target = NICKNAMES[name_lower]
            nick_candidates = find_player_candidates(nick_target, self.players_db)
            if len(nick_candidates) == 1:
                return nick_candidates[0], True
            if len(nick_candidates) > 1:
                return nick_candidates[0], "confirm"

        # Find candidates (fuzzy)
        candidates = find_player_candidates(cricketer_name, self.players_db)

        if len(candidates) == 1:
            p = candidates[0]
            if p["name"].lower() == name_lower:
                return p, True
            return p, "confirm"

        if len(candidates) > 1:
            return candidates, "choose"

        # No local match — try LLM spelling correction
        corrected = self._llm_correct_name(cricketer_name)
        if corrected and corrected.lower() != name_lower:
            from difflib import SequenceMatcher
            corrected_lower = corrected.lower()
            input_words = name_lower.split()
            corrected_words = corrected_lower.split()
            overall_sim = SequenceMatcher(None, name_lower, corrected_lower).ratio()
            words_found = sum(
                1 for w in input_words
                if any(SequenceMatcher(None, w, cw).ratio() > 0.7 for cw in corrected_words)
            )
            is_plausible = overall_sim > 0.4 and words_found >= 1
            if is_plausible:
                candidates = find_player_candidates(corrected, self.players_db)
                if len(candidates) == 1:
                    return candidates[0], "confirm"
                if len(candidates) > 1:
                    return candidates, "choose"
                # Not in local DB either — return corrected name for an online lookup
                return corrected, False

        return None, False

    def _llm_correct_name(self, name):
        try:
            result = chat(
                messages=[{
                    "role": "user",
                    "content": f'The user typed "{name}" as a cricketer\'s name in a {self.game_format} fantasy game. If this is misspelled, reply with the corrected full name. If only a surname or partial name was given, reply with the most likely full name for that format. Reply with ONLY the full player name, nothing else.',
                }],
                system="You are a cricket name spellchecker. Reply with only the corrected player name, nothing else.",
                max_tokens=30,
            )
            lines = [l.strip().strip('"').strip("'") for l in result.strip().splitlines() if l.strip()]
            return lines[-1] if lines else result.strip().strip('"').strip("'")
        except Exception:
            return None

    def make_pick(self, cricketer_name, confirmed_player=None):
        if confirmed_player:
            player_data = confirmed_player
        else:
            cleaned = re.sub(r'^[-–•*\d.]+\s*', '', cricketer_name).strip()
            if cleaned != cricketer_name:
                cricketer_name = cleaned
            if not _is_valid_player_name(cricketer_name):
                return False, "That doesn't look like a player name. Try typing a cricketer's name.", None

            name_lower = cricketer_name.strip().lower()
            for picked in self.all_picked:
                if picked["name"].lower() == name_lower:
                    return False, f"{picked['name']} has already been picked by another team.", None

            result, status = self.resolve_player(cricketer_name)

            if status == "confirm":
                return None, None, ("confirm", result)

            if status == "choose":
                return None, None, ("choose", result)

            if status is True:
                player_data = result
            else:
                # Not in the database: look them up online.
                lookup_name = result if isinstance(result, str) else cricketer_name
                player_data, exact, problem = self.look_up(lookup_name)
                if problem:
                    return False, problem, None
                if not exact:
                    return None, None, ("confirm", player_data)

        # Check duplicate with resolved name
        for picked in self.all_picked:
            if picked["name"].lower() == player_data["name"].lower():
                return False, f"{player_data['name']} has already been picked.", None

        if not self._has_played_format(player_data):
            return False, self._format_problem(player_data), None

        result = validate_constraint(player_data, self.constraint, self.game_format)
        if result is not None:
            is_valid, reason = result
        else:
            # LLM fallback — consult the persistent verdict cache first so the
            # same player always gets the same ruling (incl. looked-up newcomers).
            cached = get_verdict(self.constraint, self.game_format, player_data["name"])
            if cached is not None:
                is_valid, reason = cached
            else:
                is_valid, reason = validate_player_against_constraint(
                    player_data, self.constraint, self.game_format
                )
                store_verdict(self.constraint, self.game_format,
                              player_data["name"], is_valid, reason)

        if not is_valid:
            return False, f"{player_data['name']} doesn't meet the constraint. {reason}", None

        prev_player = self.current_player
        self.teams[self.current_player].append(player_data)
        self.all_picked.append(player_data)
        self.advance_turn()
        return True, f"{player_data['name']} added to {prev_player}'s team!", None

    def look_up(self, name):
        """Online lookup. Returns (player, exact, problem); problem is a message
        for the user when there is no usable player."""
        try:
            player, exact = look_up_player(name, self.game_format)
        except LookupUnavailable:
            return None, False, ("Player search is busy right now, so I couldn't check "
                                 f"{name}. Try again in a minute or pick someone else.")
        if not player:
            return None, False, f"I couldn't find a cricketer called {name}. Check the spelling and try again."
        if not self._has_played_format(player):
            return None, False, self._format_problem(player)
        self.players_db = load_players()
        return player, exact, None

    def _format_problem(self, player):
        if self.game_format in player.get("no_stats_for", []):
            return f"I don't have {self.game_format} stats for {player['name']}. Pick someone else."
        return f"{player['name']} hasn't played any {self.game_format} matches."

    def _has_played_format(self, player):
        return (player.get("formats", {}).get(self.game_format, {}).get("matches") or 0) > 0

    def bot_take_turn(self, max_attempts=12, time_budget=60):
        """Drive one bot pick through the normal make_pick path.

        Returns a transcript dict: the resolved pick, every attempt (name, ok, reason),
        and whether the last-resort DB fallback fired. Fallback is expected to be RARE
        (target: never) — a non-zero count is a signal to tune the bot prompt.
        """
        bot = self.bots[self.current_player]
        me = self.current_player
        attempts = []
        # Draft-level memory: never re-try a name that already failed this draft.
        rejected = self._bot_rejected.setdefault(me, [])

        deadline = time.monotonic() + time_budget
        for _ in range(max_attempts):
            if time.monotonic() > deadline:
                break
            try:
                name = bot.next_pick(
                    already_picked=[p["name"] for p in self.all_picked],
                    own_team=[p["name"] for p in self.teams[me]],
                    rejected_this_turn=rejected,
                )
                success, message, action = self.make_pick(name)

                # No human in the loop: auto-resolve confirm/choose.
                if action:
                    action_type, data = action
                    confirmed = data if action_type == "confirm" else (data[0] if data else None)
                    if confirmed:
                        success, message, _ = self.make_pick(name, confirmed_player=confirmed)
            except Exception as e:
                print(f"  Bot turn failed ({e}), using the database fallback...")
                break

            attempts.append({"name": name, "success": bool(success), "reason": message})
            if success:
                return {"player": self.all_picked[-1]["name"], "attempts": attempts,
                        "fallback": False}
            rejected.append((name, message))

        # Last resort: a random valid player from the DB (breaks independence once).
        fb = self._fallback_valid_pick()
        if fb:
            success, message, _ = self.make_pick(fb["name"], confirmed_player=fb)
            attempts.append({"name": fb["name"], "success": bool(success),
                             "reason": "FALLBACK: " + str(message)})
            return {"player": fb["name"], "attempts": attempts, "fallback": True}
        return {"player": None, "attempts": attempts, "fallback": True}

    def _fallback_valid_pick(self):
        import random
        picked = {p["name"].lower() for p in self.all_picked}
        pool = [p for p in self.players_db
                if self._has_played_format(p)
                and p["name"].lower() not in picked]
        random.shuffle(pool)
        # Prefer players the programmatic checker can confirm valid.
        for p in pool:
            res = validate_constraint(p, self.constraint, self.game_format)
            if res is not None and res[0]:
                return p
        # Fuzzy constraint: fall back to the LLM verdict on a few candidates.
        for p in pool[:10]:
            try:
                is_valid, reason = validate_player_against_constraint(p, self.constraint, self.game_format)
            except Exception:
                return None
            if is_valid:
                store_verdict(self.constraint, self.game_format, p["name"], is_valid, reason)
                return p
        return None

    def get_hint(self):
        clue, player = generate_hint(
            self.constraint, self.all_picked, self.game_format,
            players_db=self.players_db, already_hinted=self.hinted_players,
        )
        if player:
            self.hinted_players.append(player)
        return clue

    def get_team_summary(self, player_name):
        team = self.teams[player_name]
        if not team:
            return f"{player_name}'s team: (empty)"

        lines = [f"\n{'='*50}", f"  {player_name}'s Team ({self.game_format})", f"{'='*50}"]
        for i, p in enumerate(team, 1):
            role = p.get("role", "Unknown")
            country = p.get("country", "Unknown")
            fmt_stats = p.get("formats", {}).get(self.game_format, {})
            runs = fmt_stats.get("runs", "?")
            wickets = fmt_stats.get("wickets", "?")
            avg = fmt_stats.get("bat_avg", "?")
            lines.append(f"  {i:2d}. {p['name']:<25s} {role:<15s} {country:<15s} Runs: {runs}  Wkts: {wickets}  Avg: {avg}")
        lines.append(f"{'='*50}")
        return "\n".join(lines)
