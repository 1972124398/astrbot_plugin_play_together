"""猜珠 (Mastermind): a four-slot, six-colour code-breaking puzzle.

The rules are the classic Mastermind board:

* a secret row of :data:`SLOTS` (4) beads is drawn with ``rng.choice`` from the
  :data:`COLOR_COUNT` (6) colours, numbered ``0..5``; repeats are allowed;
* the player has at most :data:`MAX_GUESSES` (8) submissions.  Every accepted
  guess costs exactly one attempt, even when it is completely wrong;
* feedback is the standard black/white pair computed from *counts*, never from
  position-by-position marking:
  ``exact`` = positions where colour and slot both match;
  ``misplaced`` = ``sum(min(guess_count[c], answer_count[c])) - exact``.
  Duplicate colours therefore can never be counted more often than they occur
  in the answer;
* a guess with all four positions exact wins (``status="won"``,
  ``outcome="puzzle_win"``).  The eighth wrong guess ends the round
  (``status="lost"``, ``outcome="puzzle_over"``) and reveals the answer;
  conceding ends it as ``stopped`` and never touches wins/losses or records;
* :data:`MAX_HINTS` (2) positional hints per round reveal the colour of one
  still-hidden slot (lowest index first), never a whole colour count and never
  the rest of the secret.  A hint costs no guess.  A round won after using a
  hint is deliberately ineligible for the personal best record;
* ``best_attempts`` is the fewest guesses needed for a **hint-free win** across
  rounds.  It is kept on ``restart`` (from the already-public previous view,
  including the legacy ``best_guesses`` spelling) and is only lowered by a
  strictly better hint-free win.

Only :meth:`MastermindGame.public` crosses the client boundary.  It is an
explicit allow-list rebuilt from validated primitives: colour codes and the
answer are never returned while the round is open (and the answer is only
present once a round has finished).  Hints in the public view are limited to
the positions that were actually revealed.  All payloads are untrusted text or
hand-edited dictionaries: invalid JSON, wrong types, booleans masquerading as
integers, out-of-range colours, wrong lengths, repeated guesses and oversized
input are rejected with a friendly Chinese :class:`Turn` without writing a
single rule field or consuming an attempt.

The game is a solo/party-co-op puzzle: no AI turn, no timer and no PvP.  In a
party room every seat shares the same "human" side exactly like a solo room;
the room shell handles seats, pause, hint and concede, and ``state`` skips
personal records for party rooms.
"""

import copy
import itertools
import json
from collections import Counter

from .game_api import PUZZLE_GAMES, Game, Turn

MASTERMIND_KEYS = ("mastermind",)

SLOTS = 4
COLOR_COUNT = 6
COLOR_IDS = tuple(range(COLOR_COUNT))
MAX_GUESSES = 8
MAX_HINTS = 2
MIN_BEST_ATTEMPTS = 1
MAX_BEST_ATTEMPTS = MAX_GUESSES

# The palette is public information (the browser mirrors these ids, names and
# symbols).  Symbols + names make the six beads distinguishable without colour.
COLOR_NAMES = ("绯红", "琥珀", "蜜黄", "翠绿", "湖蓝", "紫晶")
COLOR_SYMBOLS = ("♥", "▲", "★", "◆", "●", "■")
PALETTE = tuple(
    {"id": color, "name": COLOR_NAMES[color], "symbol": COLOR_SYMBOLS[color]}
    for color in COLOR_IDS
)

STATUS_PLAYING = "playing"
STATUS_WON = "won"
STATUS_LOST = "lost"
STATUS_STOPPED = "stopped"
STATUSES = (STATUS_PLAYING, STATUS_WON, STATUS_LOST, STATUS_STOPPED)
TERMINAL_STATUSES = frozenset({STATUS_WON, STATUS_LOST, STATUS_STOPPED})

OUTCOMES = ("puzzle_win", "puzzle_over", "stopped")
WIN_OUTCOME = "puzzle_win"
LOSE_OUTCOME = "puzzle_over"
STOPPED_OUTCOME = "stopped"
STATUS_OUTCOME = {
    STATUS_WON: WIN_OUTCOME,
    STATUS_LOST: LOSE_OUTCOME,
    STATUS_STOPPED: STOPPED_OUTCOME,
}
OUTCOME_STATUS = {
    WIN_OUTCOME: STATUS_WON,
    LOSE_OUTCOME: STATUS_LOST,
    STOPPED_OUTCOME: STATUS_STOPPED,
}
REVEAL_OUTCOMES = frozenset({WIN_OUTCOME, LOSE_OUTCOME, STOPPED_OUTCOME})

# Every possible secret, used for a uniform draw that can avoid the previous
# round's already-public answer.  6 ** 4 == 1296 small tuples.
ALL_SECRETS = tuple(itertools.product(COLOR_IDS, repeat=SLOTS))
# Last-resort codes if a caller supplies a broken rng: still valid, still
# avoiding the previous answer whenever possible.
FALLBACK_SECRETS = (
    (0, 1, 2, 3),
    (5, 4, 3, 2),
    (1, 1, 4, 4),
    (2, 5, 0, 3),
    (3, 0, 5, 2),
)
DEAL_TRIES = 16

MAX_PAYLOAD_LENGTH = 512
EVENT_TYPES = frozenset({"start", "guess", "win", "lose", "concede", "hint"})
MAX_EVENT_ECHO = 24

RULES_SUMMARY = (
    f"从 {COLOR_COUNT} 种彩珠里选 {SLOTS} 颗排成一列（可以重复），在 {MAX_GUESSES} 次内猜中。"
    "每次提交后：黑豆=颜色和位置都对，白豆=颜色对但位置不对；重复颜色按两边的数量取小计。"
    f"每局最多 {MAX_HINTS} 次位置提示，会直接告诉你某一位的颜色；用过提示的局仍可获胜，但不计入最佳纪录。"
)

RULES = {
    "slots": SLOTS,
    "colors": COLOR_COUNT,
    "max_guesses": MAX_GUESSES,
    "max_hints": MAX_HINTS,
    "palette": [dict(item) for item in PALETTE],
    "feedback": {
        "exact": "颜色和位置都正确（黑豆）",
        "misplaced": "颜色正确但位置不对（白豆）",
    },
    "summary": RULES_SUMMARY,
}


class MastermindInputError(ValueError):
    """A friendly reason why a submitted payload cannot be used as a move."""

    def __init__(self, message, code="invalid"):
        super().__init__(message)
        self.message = message
        self.code = code


# --------------------------------------------------------------------------- #
# Small validated helpers (all pure, none mutate their input)
# --------------------------------------------------------------------------- #
def _is_color(value):
    """True only for a real ``int`` in 0..5 (booleans and floats are rejected)."""
    return type(value) is int and 0 <= value < COLOR_COUNT


def as_code(value):
    """Return a 4-tuple of valid colour ids, or ``None`` for anything else."""
    if isinstance(value, (list, tuple)) and len(value) == SLOTS and all(_is_color(item) for item in value):
        return tuple(value)
    return None


def _color_text(color):
    return f"{COLOR_NAMES[color]}{COLOR_SYMBOLS[color]}（{color} 号）"


def code_text(colors):
    """Public, human-friendly rendering of a validated four-colour row."""
    code = as_code(colors)
    if code is None:
        return "（无效彩珠）"
    return "、".join(f"{COLOR_NAMES[color]}{COLOR_SYMBOLS[color]}" for color in code)


def _rules_view():
    return copy.deepcopy(RULES)


# --------------------------------------------------------------------------- #
# Feedback and payload validation
# --------------------------------------------------------------------------- #
def evaluate_guess(answer, guess):
    """Return standard Mastermind ``(exact, misplaced)`` for two 4-colour rows.

    ``exact`` counts slots where both the colour and position match.  The total
    number of colour matches is ``sum(min(answer_count[c], guess_count[c]))``;
    subtracting the exact matches leaves the white pegs.  This is the classic
    count-based rule, so repeated colours can never be over-counted.  Inputs are
    never modified; malformed rows raise :class:`ValueError`.
    """
    secret = as_code(answer)
    attempt = as_code(guess)
    if secret is None or attempt is None:
        raise ValueError("answer and guess must each be four colour ids in 0..5")
    exact = sum(1 for expected, actual in zip(secret, attempt) if expected == actual)
    secret_counts = Counter(secret)
    guess_counts = Counter(attempt)
    shared = sum(min(secret_counts[color], guess_counts[color]) for color in secret_counts)
    return exact, shared - exact


def feedback(answer, guess):
    """Dictionary form of :func:`evaluate_guess` for callers/tests."""
    exact, misplaced = evaluate_guess(answer, guess)
    return {"exact": exact, "misplaced": misplaced}


# Backwards-friendly aliases for callers that prefer a different name.
score_guess = evaluate_guess


def parse_colors(value):
    """Validate a submitted colour row and return it as a tuple.

    Only a genuine list/tuple of four real integers in 0..5 is accepted.  A
    boolean, float (even ``2.0``), numeric string, nested list or anything else
    raises :class:`MastermindInputError` with a precise Chinese reason and has
    no side effects.
    """
    if not isinstance(value, (list, tuple)):
        raise MastermindInputError(
            "彩珠需要是 4 个 0～5 的整数，例如 [0, 1, 2, 3]；这次不计次数。",
            "type")
    if len(value) != SLOTS:
        if len(value) < SLOTS:
            message = f"一次要摆 {SLOTS} 颗彩珠，现在只有 {len(value)} 颗。补齐再提交，这次不计次数。"
        else:
            message = f"一次只能摆 {SLOTS} 颗彩珠，现在有 {len(value)} 颗。删到 {SLOTS} 颗再提交，这次不计次数。"
        raise MastermindInputError(message, "length")
    for index, item in enumerate(value):
        if not _is_color(item):
            raise MastermindInputError(
                f"第 {index + 1} 位不是可用的彩珠编号：每颗只能是 0～5 的整数，"
                "不能用小数、字符串或 true/false；这次不计次数。",
                "color")
    return tuple(value)


def extract_payload(text):
    """Parse a move payload from a dict, a JSON object string or a raw string.

    Structural problems raise :class:`MastermindInputError` with a friendly
    Chinese message; no rule state is touched.  Payloads are bounded in length
    before parsing and deeply nested / malformed JSON is caught.
    """
    if isinstance(text, dict):
        payload = text
    elif isinstance(text, str):
        raw = text.strip()
        if not raw:
            raise MastermindInputError(
                '还没有提交彩珠。可以点选彩珠后按“提交”，或用 {"action": "submit", "colors": [0, 1, 2, 3]} 提交；这次不计次数。',
                "empty")
        if len(raw) > MAX_PAYLOAD_LENGTH:
            raise MastermindInputError(
                f"提交内容太长了（最多 {MAX_PAYLOAD_LENGTH} 个字符）。在游戏页面点选彩珠提交就好，这次不计次数。",
                "too_long")
        if raw[0] in "{[":
            try:
                payload = json.loads(raw)
            except (ValueError, RecursionError):
                raise MastermindInputError(
                    '没看懂这段 JSON。可以使用 {"action": "submit", "colors": [0, 1, 2, 3]} 或 {"action": "hint"}；这次不计次数。',
                    "payload") from None
            if not isinstance(payload, dict):
                raise MastermindInputError(
                    '提交内容需要是一个 JSON 对象，例如 {"action": "submit", "colors": [0, 1, 2, 3]}；这次不计次数。',
                    "payload")
        else:
            raise MastermindInputError(
                '直接打字暂时认不出彩珠。请在游戏页面点选彩珠提交，或使用 {"action": "submit", "colors": [0, 1, 2, 3]}；这次不计次数。',
                "payload")
    else:
        raise MastermindInputError(
            '请提交一个 JSON 对象，例如 {"action": "submit", "colors": [0, 1, 2, 3]}；这次不计次数。',
            "type")
    return payload


def _payload_action(payload):
    """Return a normalised action name or raise a friendly input error."""
    action = payload.get("action")
    if action is None:
        raise MastermindInputError(
            '提交内容里需要 action 字段：{"action": "submit", "colors": [0, 1, 2, 3]} 或 {"action": "hint"}；这次不计次数。',
            "payload")
    if not isinstance(action, str) or not action.strip():
        raise MastermindInputError(
            'action 需要是 "submit" 或 "hint"；这次不计次数。',
            "payload")
    normalised = action.strip().lower()
    if normalised not in {"submit", "hint"}:
        shown = normalised[:MAX_EVENT_ECHO]
        raise MastermindInputError(
            f'没有看懂操作「{shown}」。可以提交彩珠（submit）或使用位置提示（hint）；这次不计次数。',
            "payload")
    return normalised


# --------------------------------------------------------------------------- #
# Reading private state: whitelist, normalise and never raise
# --------------------------------------------------------------------------- #
def _answer_of(data):
    """Return the secret as a valid 4-tuple, or ``None`` when corrupted."""
    if not isinstance(data, dict):
        return None
    return as_code(data.get("answer"))


def _normalize_best(value):
    """Accept only a real integer in 1..8 as a best-attempts record."""
    if type(value) is int and MIN_BEST_ATTEMPTS <= value <= MAX_BEST_ATTEMPTS:
        return value
    return None


def _previous_best(previous_view):
    """Read a best record from an already-public view (or legacy field name)."""
    if not isinstance(previous_view, dict):
        return None
    for key in ("best_attempts", "best_guesses"):
        best = _normalize_best(previous_view.get(key))
        if best is not None:
            return best
    return None


def _previous_answer(previous_view):
    """Read the previous round's already-public answer, if it was revealed."""
    if not isinstance(previous_view, dict):
        return None
    return as_code(previous_view.get("answer"))


def _parse_history_entry(item, answer):
    """Whitelist-read one stored guess row; return ``None`` when malformed.

    When the secret is available the feedback is recomputed from the colours
    (the stored numbers are never trusted).  Without a usable secret, only a
    self-consistent pair of small non-negative integers is kept.
    """
    if not isinstance(item, dict):
        return None
    colors = as_code(item.get("colors"))
    if colors is None:
        return None
    if answer is not None:
        exact, misplaced = evaluate_guess(answer, colors)
    else:
        exact = item.get("exact")
        misplaced = item.get("misplaced")
        if type(exact) is not int or type(misplaced) is not int:
            return None
        if not (0 <= exact <= SLOTS and 0 <= misplaced <= SLOTS and exact + misplaced <= SLOTS):
            return None
    return {"colors": list(colors), "exact": exact, "misplaced": misplaced}


def _read_history(data, answer=None):
    """Clean, bounded guess history from possibly hand-edited private state."""
    if not isinstance(data, dict):
        return []
    raw = data.get("guesses")
    if not isinstance(raw, (list, tuple)):
        return []
    history = []
    for item in raw:
        if len(history) >= MAX_GUESSES:
            break
        parsed = _parse_history_entry(item, answer)
        if parsed is not None:
            history.append(parsed)
    return history


def _read_revealed(data, answer=None):
    """Whitelist-read positional hints as ``[{index, color}, ...]``.

    Entries are capped at :data:`MAX_HINTS`, must name a unique slot, and the
    colour is forced to the real answer when the secret is known, so a
    hand-edited hint can never claim a false colour.  Sorted by slot index.
    """
    if not isinstance(data, dict):
        return []
    raw = data.get("revealed")
    if not isinstance(raw, (list, tuple)):
        return []
    revealed = []
    taken = set()
    for item in raw:
        if len(revealed) >= MAX_HINTS:
            break
        if not isinstance(item, dict):
            continue
        index = item.get("index")
        color = item.get("color")
        if type(index) is not int or not 0 <= index < SLOTS:
            continue
        if type(color) is not int or not 0 <= color < COLOR_COUNT:
            continue
        if index in taken:
            continue
        if answer is not None:
            color = answer[index]
        taken.add(index)
        revealed.append({"index": index, "color": color})
    revealed.sort(key=lambda entry: entry["index"])
    return revealed


def _hints_used(data, revealed=None):
    """Effective number of hints spent this round, clamped to 0..MAX_HINTS.

    Both the stored counter and the actual revealed entries count, so a
    hand-edited state can neither grant extra hints nor hide a used hint from
    the best-record eligibility check.
    """
    if revealed is None:
        revealed = _read_revealed(data, _answer_of(data))
    stored = data.get("hints_used") if isinstance(data, dict) else None
    if type(stored) is not int or stored < 0:
        stored = 0
    return min(MAX_HINTS, max(stored, len(revealed)))


def _resolve_status(data, history):
    """Return a consistent ``(status, outcome)`` pair for any state shape.

    Stored terminal statuses win (``finished`` + a known outcome is accepted as
    a legacy spelling).  Otherwise a full-history win or an exhausted history is
    treated as finished so a damaged save can never show ``playing`` with zero
    guesses left.  Conflicting ``status``/``outcome`` values are normalised to
    one consistent pair instead of being echoed back.
    """
    raw_status = data.get("status") if isinstance(data, dict) else None
    raw_outcome = data.get("outcome") if isinstance(data, dict) else None
    if raw_status == "finished":
        raw_status = OUTCOME_STATUS.get(raw_outcome) if isinstance(raw_outcome, str) else None
    if isinstance(raw_status, str) and raw_status in TERMINAL_STATUSES:
        return raw_status, STATUS_OUTCOME[raw_status]
    if history:
        last = history[-1]
        if last.get("exact") == SLOTS:
            return STATUS_WON, WIN_OUTCOME
    if len(history) >= MAX_GUESSES:
        return STATUS_LOST, LOSE_OUTCOME
    return STATUS_PLAYING, ""


def _next_seq(data, history):
    """Next event sequence number; tolerates old or hand-edited state."""
    seq = data.get("seq") if isinstance(data, dict) else None
    if type(seq) is not int or seq < 0:
        seq = len(history) + 1
    return seq + 1


def _event_view(event):
    """Explicit allowlist for ``last_event`` (never carries the whole secret)."""
    if not isinstance(event, dict):
        return None
    kind = event.get("type")
    if kind not in EVENT_TYPES:
        return None
    seq = event.get("seq")
    if type(seq) is not int or seq < 0:
        seq = 0
    view = {"seq": seq, "type": kind}
    if kind in {"guess", "win", "lose"}:
        attempt = event.get("attempt")
        if type(attempt) is int and 1 <= attempt <= MAX_GUESSES:
            view["attempt"] = attempt
        colors = as_code(event.get("colors"))
        if colors is not None:
            view["colors"] = list(colors)
        exact = event.get("exact")
        if type(exact) is int and 0 <= exact <= SLOTS:
            view["exact"] = exact
        misplaced = event.get("misplaced")
        if type(misplaced) is int and 0 <= misplaced <= SLOTS:
            view["misplaced"] = misplaced
        if kind == "win" and isinstance(event.get("new_best_attempts"), bool):
            view["new_best_attempts"] = event["new_best_attempts"]
    elif kind == "hint":
        index = event.get("index")
        if type(index) is int and 0 <= index < SLOTS:
            view["index"] = index
        color = event.get("color")
        if type(color) is int and 0 <= color < COLOR_COUNT:
            view["color"] = color
        used = event.get("hints_used")
        if type(used) is int and 1 <= used <= MAX_HINTS:
            view["hints_used"] = used
    return view


# --------------------------------------------------------------------------- #
# Drawing
# --------------------------------------------------------------------------- #
def _deal_secret(rng, avoid=None):
    """Pick a uniformly random 4-colour secret, avoiding the last answer.

    The normal path is a single ``rng.choice`` over the 1295 (or 1296)
    candidates that exclude the previous round's already-public answer.  A
    broken rng falls back to bounded ``randint`` draws and finally to a static
    list, so the round can always start.  The class of the RNG is never
    inspected and no RNG is touched by validation or by hints.
    """
    blocked = avoid if as_code(avoid) is not None else None
    candidates = [code for code in ALL_SECRETS if code != blocked] or list(ALL_SECRETS)
    try:
        picked = as_code(rng.choice(candidates))
    except Exception:  # noqa: BLE001 - a hostile/broken rng must not break start
        picked = None
    if picked is not None:
        return picked
    for _ in range(DEAL_TRIES):
        try:
            picked = tuple(rng.randint(0, COLOR_COUNT - 1) for _ in range(SLOTS))
        except Exception:  # noqa: BLE001
            break
        if picked != blocked:
            return picked
    for fallback in FALLBACK_SECRETS:
        if fallback != blocked:
            return fallback
    return FALLBACK_SECRETS[0]


# --------------------------------------------------------------------------- #
# The game
# --------------------------------------------------------------------------- #
class MastermindGame(Game):
    """Four slots, six colours, eight guesses, black/white feedback, two hints."""

    name = "猜珠"
    short_name = "猜珠"
    aliases = ("mastermind", "猜珠", "珠玑", "密码破译", "猜颜色", "彩珠密码", "珠链密码")
    description = "猜出四颗彩珠的排列，黑白线索帮你一步步破译。"
    icon = "珠"
    category = PUZZLE_GAMES
    web_script = "games/mastermind.js"
    duration = "2–5 分钟"
    quick_messages = (
        ("给点思路", "这局猜珠我有点卡住了，帮我理一理黑白线索说明了什么，先别把答案说出来。"),
        ("复盘一下", "帮我复盘一下我已经猜过的彩珠，哪些位置比较确定，下一步可以怎么试？"),
        ("用个提示", "给我一点不直接说完整答案的推理方向吧，就像猜珠的位置提示那样。"),
        ("猜中啦", "我猜中彩珠啦！夸夸我的破译思路吧。"),
    )

    # ------------------------------------------------------------- lifecycle
    def start(self, config, rng):
        """Start a pristine round: no best record, no history, no hints."""
        return self.restart(config, rng, {})

    def restart(self, config, rng, previous_view):
        """Draw a fresh secret and clear every per-round field.

        Only two already-public pieces of the previous view are reused: a
        strictly validated ``best_attempts`` record (legacy ``best_guesses`` is
        accepted too) and the revealed ``answer`` so two consecutive rounds
        avoid the same code whenever the pool allows it.  Guesses, hints,
        timers and best-flag are always rebuilt from scratch.
        """
        previous = previous_view if isinstance(previous_view, dict) else {}
        answer = _deal_secret(rng, _previous_answer(previous))
        return {
            "answer": list(answer),
            "guesses": [],
            "revealed": [],
            "hints_used": 0,
            "status": STATUS_PLAYING,
            "outcome": "",
            "best_attempts": _previous_best(previous),
            "new_best_attempts": False,
            "seq": 1,
            "last_event": {"seq": 1, "type": "start"},
        }

    def controls(self, data):
        # The custom renderer owns the slots, palette, submit button and the
        # history board.  The shared "更多" menu still provides 提示 / 暂停 /
        # 结束本局 and the shared result area offers 再来一局 after a finish.
        return {"type": "custom", "again_label": "再来一局", "concede_label": "结束本局"}

    def ai_delay(self, data):
        """No autonomous AI turn exists for this game."""
        return None

    async def ai_turn(self, data, rng, speak):
        """Harmless if the shell ever calls it: no state change, no RNG use."""
        return Turn("猜珠没有 AI 回合，在游戏页面点选彩珠再提交就好。", "playful", generated=True)

    # ----------------------------------------------------------------- views
    def public(self, data, viewer="human"):
        """Explicit allowlist of client-safe state; never the private dict.

        ``viewer`` is accepted for contract compatibility but never changes the
        allowlist: "ai", None and human viewers all get exactly the same safe
        projection.  Rebuilt lists and dicts are fresh objects every call.
        """
        source = data if isinstance(data, dict) else {}
        answer = _answer_of(source)
        history = _read_history(source, answer)
        status, outcome = _resolve_status(source, history)
        finished = status in TERMINAL_STATUSES
        attempts = len(history)
        revealed = _read_revealed(source, answer)
        hints_used = _hints_used(source, revealed)
        best = _normalize_best(source.get("best_attempts"))
        new_best = bool(
            status == STATUS_WON
            and source.get("new_best_attempts") is True
            and best is not None
            and best == attempts
            and hints_used == 0
        )
        hint_available = bool(
            not finished and answer is not None and hints_used < MAX_HINTS
        )
        view = {
            "slots": SLOTS,
            "colors": COLOR_COUNT,
            "max_guesses": MAX_GUESSES,
            "max_hints": MAX_HINTS,
            "guesses": [
                {"colors": list(entry["colors"]), "exact": entry["exact"], "misplaced": entry["misplaced"]}
                for entry in history
            ],
            "attempts": attempts,
            "attempts_left": max(0, MAX_GUESSES - attempts),
            "status": status,
            "finished": finished,
            "outcome": outcome if finished else "",
            "next": "finished" if finished else "human",
            "revealed": [{"index": item["index"], "color": item["color"]} for item in revealed],
            "hints_used": hints_used,
            "hints_left": max(0, MAX_HINTS - hints_used),
            "hint_available": hint_available,
            "best_attempts": best,
            "new_best_attempts": new_best,
            "last_event": _event_view(source.get("last_event")),
            "rules": _rules_view(),
        }
        # The answer is only ever present on a finished round.  It stays hidden
        # while playing and is included after a win, an exhausted round or a
        # concede (so "结束本局" still teaches the solution and restart can
        # avoid repeating it).
        if finished and answer is not None:
            view["answer"] = list(answer)
        return view

    def _best_record_line(self, data, attempts, new_best, previous_best, hints_used):
        best = _normalize_best(data.get("best_attempts"))
        if hints_used > 0:
            if best is not None:
                return f"本局用过 {hints_used} 次位置提示，不计入最佳纪录；最佳纪录仍是 {best} 次猜中。"
            return f"本局用过 {hints_used} 次位置提示，不计入最佳纪录；下次不用提示猜中就能留下纪录。"
        if new_best and previous_best is None:
            return f"新的最佳纪录：{attempts} 次猜中！"
        if new_best:
            return f"刷新最佳纪录：{attempts} 次猜中！（之前是 {previous_best} 次）"
        if best is not None:
            return f"最佳纪录仍是 {best} 次猜中。"
        return ""

    def opening(self, data):
        """Friendly live-room opener; never reveals the secret or the palette's use."""
        best = _normalize_best(data.get("best_attempts")) if isinstance(data, dict) else None
        record = (f"你之前的最佳纪录是 {best} 次猜中，这次争取更少。" if best is not None
                  else "不用提示猜中，会记下你的最少猜测次数。")
        return Turn(
            f"猜珠开始啦！这一局藏着 {SLOTS} 颗彩珠排成一列，每颗有 {COLOR_COUNT} 种颜色可选，可以重复。"
            f"你有 {MAX_GUESSES} 次机会：在下方点选彩珠填满 {SLOTS} 个槽，按 Enter 或“提交”。"
            "每次提交后，黑豆表示颜色和位置都正确，白豆表示颜色对但位置不对。"
            f"卡住时可以在“更多 → 提示”里要位置提示，每局最多 {MAX_HINTS} 次（用过提示的局不计最佳）。{record}",
            "playful", generated=True)

    def instructions(self, data):
        """Full, factual game description for the AI companion / help page."""
        best = _normalize_best(data.get("best_attempts")) if isinstance(data, dict) else None
        record = f"当前跨局最佳纪录是 {best} 次猜中。" if best is not None else "还没有跨局最佳纪录。"
        return (
            "猜珠（mastermind，Mastermind/珠玑）是单人或多人在同一张桌上协作同乐的益智游戏，不做 PvP，也没有 AI 回合。"
            f"服务端用 rng.choice 从 {COLOR_COUNT} 种颜色（编号 0～5）中可重复地选出 {SLOTS} 颗彩珠作为秘密答案，"
            f"玩家每局最多提交 {MAX_GUESSES} 次猜测。一次提交是 JSON："
            '{"action": "submit", "colors": [c0, c1, c2, c3]}，也接受等价的 dict；'
            '{"action": "hint"} 或通用提示入口 hint() 会使用一次位置提示。'
            "提交的 colors 必须正好 4 项、每项都是 0～5 的真实整数；布尔值、浮点数（即使 2.0）、字符串数字、"
            "长度不对、缺少 action、未知 action、坏 JSON、超长输入（超过 512 字符）都会被友好拒绝，"
            "不改变任何状态也不扣次数；同一组排列重复提交同样会被拒绝且不计次数。"
            "每次合法猜测消耗 1 次机会并记入 guesses（按提交顺序），反馈按标准 Mastermind 计数法计算："
            "exact 是黑豆（颜色和位置都正确的个数）；misplaced 是白豆（颜色对但位置不对的个数），"
            "公式为 misplaced=Σ按颜色 min(猜测中该颜色次数, 答案中该颜色次数) − exact。"
            "重复颜色按数量取小计，绝不会把颜色多算。"
            "每次猜测的黑白反馈（exact/misplaced）都在公开的 guesses 历史里。"
            "exact=4 立即获胜：status=won、outcome=puzzle_win、finished=true、next=finished，并公开 answer；"
            f"第 {MAX_GUESSES} 次仍未猜中则 status=lost、outcome=puzzle_over、finished=true、next=finished，同样公开 answer。"
            "在“更多”里结束本局（concede）得到 status=stopped、outcome=stopped，不计入胜负战绩和最佳纪录，但会公开答案方便复盘。"
            f"位置提示每局最多 {MAX_HINTS} 次，每次按 0→3 的顺序揭示第一个尚未揭示的位置，记入 revealed（[{{index, color}}]），"
            "不扣猜测次数、不改 guesses、不直接结束游戏；提示用尽或已无未揭示位置时只返回说明不改状态；"
            "终局后的提示也不会改状态。提示只公开被选位置的颜色，不暴露其余答案。"
            "最佳纪录字段 best_attempts 表示“未使用任何提示的成功局”里的最少猜测次数（1～8）："
            "只有不用提示且严格更少时才刷新，首次无提示获胜即为新纪录并置 new_best_attempts=true；"
            "用过提示的局获胜不刷新 best_attempts（new_best_attempts=false，原有最佳仍显示）；失败或主动结束不写最佳。"
            "restart 会清空 guesses/revealed/hints_used/终局状态，用新的 rng 抽答案并尽量避开上一局公开的 answer，"
            "仅保留严格校验过的 best_attempts（兼容旧字段 best_guesses）；start 则连最佳也清空；"
            "单人最佳由 state.record_bests 落盘（BEST_FIELDS 已含 best_attempts），party 不落盘，由房间壳处理。"
            "公开视图（public，viewer 为 human/ai/None 时白名单一致）只包含 slots、colors、max_guesses、max_hints、guesses、"
            "attempts、attempts_left、status、finished、outcome、next、revealed、hints_used、hints_left、hint_available、"
            "best_attempts、new_best_attempts、last_event、rules，以及仅终局才出现的 answer；"
            "进行中绝不会出现 answer 或 secret，隐藏答案也不会通过提示或 last_event 泄漏；"
            "损坏的手改存档会被白名单重建且不抛异常：历史乱项被丢弃、提示颜色以真实答案为准、"
            "非法 best_attempts（布尔、字符串、越界、0 等）被忽略。"
            f"{record}"
        )

    # ----------------------------------------------------------------- moves
    def _terminal_turn(self, status, outcome, answer, history, hints_used=0):
        """Consistent finished Turn for an already-finished round."""
        if status == STATUS_WON:
            shown = f"答案是 {code_text(answer)}。" if answer is not None else ""
            return Turn(f"这一局已经猜中啦，{shown}想再玩可以点“再来一局”。",
                        "impressed", True, WIN_OUTCOME, generated=True)
        if status == STATUS_LOST:
            shown = f"答案是 {code_text(answer)}。" if answer is not None else ""
            return Turn(f"这一局已经猜满 {MAX_GUESSES} 次啦，{shown}想再玩可以点“再来一局”。",
                        "playful", True, LOSE_OUTCOME, generated=True)
        return Turn("这一局已经收起来了。想继续时点“再来一局”，会换一组新的彩珠。",
                    "relaxed", True, STOPPED_OUTCOME, generated=True)

    def advance(self, data, text, rng):
        """Apply one submit/hint payload.  ``rng`` is never consumed here."""
        if not isinstance(data, dict):
            return Turn("这一局的数据有点问题，暂时没法核对彩珠。可以点“再来一局”开一局新的。",
                        "playful", generated=True)
        answer = _answer_of(data)
        history = _read_history(data, answer)
        status, outcome = _resolve_status(data, history)
        if status != STATUS_PLAYING:
            revealed = _read_revealed(data, answer)
            return self._terminal_turn(status, outcome, answer, history, _hints_used(data, revealed))
        if answer is None:
            return Turn("这一局的答案彩珠数据有点问题，暂时没法核对。可以点“再来一局”重新开始。",
                        "playful", generated=True)

        try:
            payload = extract_payload(text)
            action = _payload_action(payload)
        except MastermindInputError as error:
            return Turn(error.message, "playful", generated=True)

        if action == "hint":
            # ``advance`` routes the JSON hint action to the same code path as
            # the generic hint() hook; invalid hint payloads never reach here.
            return self.hint(data)

        try:
            colors = parse_colors(payload.get("colors"))
        except MastermindInputError as error:
            return Turn(error.message, "playful", generated=True)

        if any(tuple(entry["colors"]) == colors for entry in history):
            return Turn(
                f"这组彩珠（{code_text(colors)}）已经猜过了，换一种排列试试；这次不计次数。",
                "playful", generated=True)

        exact, misplaced = evaluate_guess(answer, colors)
        attempts = len(history) + 1
        revealed = _read_revealed(data, answer)
        hints_used = _hints_used(data, revealed)
        previous_best = _normalize_best(data.get("best_attempts"))
        seq = _next_seq(data, history)
        entry = {"colors": list(colors), "exact": exact, "misplaced": misplaced}

        data["guesses"] = [*history, entry]
        data["seq"] = seq
        data["status"] = STATUS_PLAYING
        data["outcome"] = ""
        data["new_best_attempts"] = False
        data["best_attempts"] = previous_best

        if exact == SLOTS:
            data["status"] = STATUS_WON
            data["outcome"] = WIN_OUTCOME
            eligible = hints_used == 0
            new_best = bool(eligible and (previous_best is None or attempts < previous_best))
            if new_best:
                data["best_attempts"] = attempts
            data["new_best_attempts"] = new_best
            data["last_event"] = {
                "seq": seq, "type": "win", "attempt": attempts,
                "colors": list(colors), "exact": exact, "misplaced": misplaced,
                "new_best_attempts": new_best,
            }
            if attempts == 1:
                praise = "一发入魂，第一次就猜中了！"
            elif attempts == MAX_GUESSES:
                praise = f"第 {attempts} 次压线猜中，太稳了！"
            else:
                praise = f"第 {attempts} 次猜中啦！答案是 {code_text(answer)}。"
            record_line = self._best_record_line(data, attempts, new_best, previous_best, hints_used)
            facts = f"{praise}{record_line}想再玩可以点“再来一局”。"
            return Turn(facts, "impressed", True, WIN_OUTCOME, generated=True)

        if attempts >= MAX_GUESSES:
            data["status"] = STATUS_LOST
            data["outcome"] = LOSE_OUTCOME
            data["best_attempts"] = previous_best
            data["new_best_attempts"] = False
            data["last_event"] = {
                "seq": seq, "type": "lose", "attempt": attempts,
                "colors": list(colors), "exact": exact, "misplaced": misplaced,
            }
            best_line = f" 最佳纪录仍是 {previous_best} 次猜中。" if previous_best is not None else ""
            return Turn(
                f"{MAX_GUESSES} 次机会用完啦，这次没有猜中。答案是 {code_text(answer)}。{best_line}"
                "想再玩可以点“再来一局”，会换一组新的彩珠。",
                "playful", True, LOSE_OUTCOME, generated=True)

        data["last_event"] = {
            "seq": seq, "type": "guess", "attempt": attempts,
            "colors": list(colors), "exact": exact, "misplaced": misplaced,
        }
        left = MAX_GUESSES - attempts
        facts = (f"第 {attempts} 次猜测：位置正确 {exact} 个，颜色正确但位置不对 {misplaced} 个。")
        if left == 1:
            facts += "还剩最后 1 次机会，稳一稳。"
        else:
            facts += f"还剩 {left} 次机会。"
        if exact == SLOTS - 1 and misplaced == 0:
            facts += "只差一位就全对啦，再想想！"
        elif exact + misplaced == 0:
            facts += "这四种颜色都不在答案里，换换颜色试试。"
        else:
            facts += "继续用黑白线索推理吧。"
        return Turn(facts, "playful", generated=True)

    def hint(self, data):
        """Reveal one still-hidden slot colour; costs no guess and uses no RNG."""
        if not isinstance(data, dict):
            return Turn("这一局的数据有点问题，暂时没有提示。可以点“再来一局”重新开始。",
                        "playful", generated=True)
        answer = _answer_of(data)
        history = _read_history(data, answer)
        status, outcome = _resolve_status(data, history)
        revealed = _read_revealed(data, answer)
        hints_used = _hints_used(data, revealed)
        if status != STATUS_PLAYING:
            if status == STATUS_WON:
                return Turn("这一局已经猜中啦，不用再提示了。想玩可以点“再来一局”。",
                            "impressed", generated=True)
            if status == STATUS_LOST:
                return Turn("这一局已经结束了，答案已经公开，不用再提示啦。想玩可以点“再来一局”。",
                            "playful", generated=True)
            return Turn("这一局已经收起来了。想继续时点“再来一局”，我会换一组新的彩珠。",
                        "relaxed", generated=True)
        if answer is None:
            return Turn("这一局的答案彩珠数据有点问题，暂时没有提示。可以点“再来一局”重新开始。",
                        "playful", generated=True)
        if hints_used >= MAX_HINTS:
            return Turn(
                f"这一局的 {MAX_HINTS} 次位置提示都用完啦，接下来靠黑白线索推理吧；这次没有改动任何状态。",
                "playful", generated=True)
        taken = {item["index"] for item in revealed}
        index = next((slot for slot in range(SLOTS) if slot not in taken), None)
        if index is None:
            return Turn("四个位置都已经揭示过了，不用再提示啦；这次没有改动任何状态。",
                        "playful", generated=True)

        color = answer[index]
        revealed = [*revealed, {"index": index, "color": color}]
        revealed.sort(key=lambda item: item["index"])
        new_used = hints_used + 1
        seq = _next_seq(data, history)
        data["revealed"] = revealed
        data["hints_used"] = new_used
        data["seq"] = seq
        data["last_event"] = {
            "seq": seq, "type": "hint", "index": index, "color": color,
            "hints_used": new_used,
        }
        left = MAX_HINTS - new_used
        if left > 0:
            tail = f"还剩 {left} 次位置提示。"
        else:
            tail = "位置提示已经用完。"
        return Turn(
            f"位置提示：第 {index + 1} 位是{_color_text(color)}。"
            f"本局用过位置提示后，即使猜中也不计入最佳纪录；{tail}",
            "playful", generated=True)

    def concede(self, data):
        """End the round as ``stopped``: no win/loss, no record, no RNG."""
        if not isinstance(data, dict):
            return Turn("这一局先收起来了。想继续时点“再来一局”，会换一组新的彩珠。",
                        "relaxed", True, STOPPED_OUTCOME, generated=True)
        answer = _answer_of(data)
        history = _read_history(data, answer)
        status, outcome = _resolve_status(data, history)
        if status == STATUS_WON:
            return self._terminal_turn(status, outcome, answer, history)
        if status == STATUS_LOST:
            return self._terminal_turn(status, outcome, answer, history)
        if status == STATUS_STOPPED:
            return Turn("这一局已经收起来了。想继续时点“再来一局”，会换一组新的彩珠。",
                        "relaxed", True, STOPPED_OUTCOME, generated=True)
        revealed = _read_revealed(data, answer)
        hints_used = _hints_used(data, revealed)
        seq = _next_seq(data, history)
        data["status"] = STATUS_STOPPED
        data["outcome"] = STOPPED_OUTCOME
        data["new_best_attempts"] = False
        data["seq"] = seq
        data["last_event"] = {"seq": seq, "type": "concede"}
        shown = f" 答案是 {code_text(answer)}。" if answer is not None else ""
        return Turn(
            f"这一局先收在这里：已经猜了 {len(history)} 次，用了 {hints_used} 次位置提示，不计入胜负战绩和最佳纪录。"
            f"{shown}想继续时点“再来一局”，会换一组新的彩珠。",
            "relaxed", True, STOPPED_OUTCOME, generated=True)

    # ---------------------------------------------------------------- bridge
    def describe_action(self, data, text):
        """Short activity line; never echoes the hidden answer or long noise."""
        try:
            payload = extract_payload(text)
            action = _payload_action(payload)
        except MastermindInputError:
            return "尝试提交猜珠猜测（输入无效）"
        if action == "hint":
            return "请求猜珠的位置提示"
        colors = as_code(payload.get("colors"))
        if colors is None:
            return "尝试提交猜珠猜测（输入无效）"
        return f"提交猜珠猜测：{code_text(colors)}"

    def scene_details(self, view):
        """Factual projection from an already-public view; never exposes answers."""
        if not isinstance(view, dict) or not view:
            return None
        source = view
        answer = _answer_of(source)
        history = _read_history(source, answer)
        status, outcome = _resolve_status(source, history)
        attempts = len(history)
        attempts_left = max(0, MAX_GUESSES - attempts)
        revealed = _read_revealed(source, answer)
        hints_used = _hints_used(source, revealed)
        best = _normalize_best(source.get("best_attempts"))
        new_best = bool(
            status == STATUS_WON and source.get("new_best_attempts") is True
            and best is not None and best == attempts and hints_used == 0
        )
        last_result = ""
        if history:
            last = history[-1]
            last_result = (f"上一次猜测：位置正确 {last['exact']} 个，"
                           f"颜色正确但位置不对 {last['misplaced']} 个")
        if status == STATUS_WON:
            progress = "已猜中"
            summary = f"猜珠：第 {attempts} 次猜中，用了 {hints_used} 次位置提示。"
            last_result = f"第 {attempts} 次猜中彩珠"
            if new_best:
                last_result += f"，刷新最佳纪录 {best} 次"
        elif status == STATUS_LOST:
            progress = "机会用完"
            summary = f"猜珠：{MAX_GUESSES} 次机会用完，没有猜中。"
            last_result = f"{MAX_GUESSES} 次机会用完，没有猜中"
        elif status == STATUS_STOPPED:
            progress = "已结束"
            summary = f"猜珠：猜了 {attempts} 次后收起了这一局。"
            last_result = "主动结束了这一局"
        else:
            progress = "进行中"
            summary = f"猜珠：已猜 {attempts} 次，还剩 {attempts_left} 次机会。"
            if attempts == 0:
                last_result = "刚刚开局，还没有猜测"
            elif not last_result:
                last_result = f"已经猜了 {attempts} 次"
        if hints_used:
            summary += f"已用 {hints_used} 次位置提示。"
        if best is not None:
            summary += f"跨局最佳 {best} 次猜中。"
        return {
            "summary": summary,
            "attempts": attempts,
            "attempts_left": attempts_left,
            "status": status,
            "outcome": outcome,
            "progress": progress,
            "last_result": last_result,
            "hints_used": hints_used,
            "hints_left": max(0, MAX_HINTS - hints_used),
            "revealed": [dict(item) for item in revealed],
            "best_attempts": best,
            "new_best_attempts": new_best,
        }
