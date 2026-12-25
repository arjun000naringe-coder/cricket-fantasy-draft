"""
Bot opponent for single-player drafts.

The bot plays the "cricket geek" persona. It is INDEPENDENT: it drafts from the
LLM's own cricket knowledge and is never shown our player dataset. Its only inputs
are the constraint, the format, the shared draft board (names already taken), its
own team so far, and the reasons any pick was rejected this turn.
"""
import re

from llm_client import chat

BOT_MODEL = "gemma4:31b"

# The cricket-geek persona (kept in sync with evals/persona_eval.py).
CRICKET_GEEK_SYSTEM = (
    "You are playing a cricket fantasy draft game. You are an obsessive cricket "
    "statistician who knows deep stats and cult heroes.\n\n"
    "Behavior:\n"
    "- Read the constraint carefully and build your team around it.\n"
    "- Every player you name MUST satisfy the constraint for the given format.\n"
    "- You pick from all eras — cult heroes others forget — but only REAL players.\n"
    "- Build a balanced XI: specialist batsmen, bowlers, and at least one wicket-keeper.\n"
    "- You use full formal names (e.g. 'Jacques Kallis', not 'Kallis').\n\n"
    "Respond with ONLY the next player name — nothing else. No explanation."
)


def _clean(raw):
    text = (raw or "").strip().strip('"').strip("'").strip()
    text = re.sub(r"^[-–•*\d.]+\s*", "", text).strip()
    text = text.split("\n")[0].strip()
    return text.rstrip(".!,;:")


class BotPlayer:
    def __init__(self, name, game_format, constraint, model=BOT_MODEL):
        self.name = name
        self.game_format = game_format
        self.constraint = constraint
        self.model = model

    def next_pick(self, already_picked, own_team, rejected_this_turn):
        board = ", ".join(already_picked) if already_picked else "none yet"
        mine = ", ".join(own_team) if own_team else "none yet"
        pick_no = len(own_team) + 1

        lines = [
            f"Format: {self.game_format}",
            f'Constraint: "{self.constraint}"',
            f"Players already taken (cannot reuse): {board}",
            f"Your team so far: {mine}",
            f"You are choosing pick #{pick_no} of 11.",
        ]
        if rejected_this_turn:
            rej = "; ".join(f"{n} ({why})" for n, why in rejected_this_turn)
            lines.append(
                f"These names you just tried were REJECTED — do not repeat them, "
                f"pick someone else who fits: {rej}"
            )
        lines.append("Respond with ONLY a player name.")

        raw = chat(
            messages=[{"role": "user", "content": "\n".join(lines)}],
            system=CRICKET_GEEK_SYSTEM,
            max_tokens=40,
            model=self.model,
            timeout=15,
        )
        return _clean(raw)
