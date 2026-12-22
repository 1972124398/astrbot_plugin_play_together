"""Server-side rules for the three-peg Tower of Hanoi ("汉诺塔").

The browser only ever sees :meth:`HanoiGame.public`.  Every round has three
pegs (0 = A, 1 = B, 2 = C) and one of three levels::

    easy     轻松   3 discs   shortest solution   7 moves
    classic  经典   4 discs   shortest solution  15 moves   (default)
    expert   挑战   5 discs   shortest solution  31 moves

All discs start on peg A, largest at the bottom (``[N, ..., 1]``), and the
round is won when the complete tower stands on peg C.  A legal move takes the
top disc of one peg and puts it on another peg whose top disc is larger (or
onto an empty peg).  There is no randomness anywhere in this game.

Web moves are small JSON objects with a strict allowlist::

    {"action": "move", "from": 0, "to": 2}   # from/to: 0=A, 1=B, 2=C
    {"from": 0, "to": 2}                     # top-level shorthand
    {"action": "undo"}                       # undo the last move (bounded history)
    {"action": "reset"}                       # reset the current level to its initial board
    {"action": "level", "value": "easy" | "classic" | "expert"}

Anything else -- malformed JSON, duplicate keys, booleans, floats, numeric
strings, out-of-range pegs, extra or conflicting fields, unknown actions,
same-peg moves, moves from an empty peg, big-on-small moves, difficulty
switches after the first legal move -- is rejected with a friendly Turn and
does not touch a single field of the private state.  The rules never consume
the ``rng`` argument either.

Difficulty may only be switched while the round is still ``ready`` (before
the first legal move): switching deals the target level's initial board,
never adds a move and never starts the clock, while keeping every level's
best records.  The first legal move locks the difficulty, starts the clock
(``started_at`` from the injected clock) and sets ``status`` to ``playing``.
``undo`` restores the previous pegs and move count from the bounded history
(``UNDO_LIMIT`` snapshots) and clears the hint, but it never rewinds the
clock or unlocks the difficulty.  ``reset`` puts the current level back to
its initial board, clears counters / history / timer / hint, keeps the bests
and makes the round ``ready`` again (so the difficulty can be switched once
more).  A round that has already ended cannot be undone, reset or switched.

Each level stores its own ``best_moves`` and ``best_time`` (whole seconds,
minimum 1).  Only a win can write a record, and only a strictly better value
replaces the old one.  :meth:`HanoiGame.restart` ("再来一局") reads only a
plain ``difficulty`` id and validated per-level records from the previous
public view (the ``difficulties`` list, the ``best_moves_all`` / ``best_times``
maps, and the scalar ``best_moves`` / ``best_time`` for the previous level);
every other field (pegs, moves, history, status, hint, ...) is ignored.

The game overrides :meth:`Game.on_pause` / :meth:`Game.on_resume`.  While a
started round is paused, ``data["paused_at"]`` freezes ``elapsed`` and the
eventual best time; resuming shifts ``started_at`` forward by exactly the
paused span so time spent in the pause menu never counts.  Repeated, stale or
malformed notifications are tolerated, and legacy states without the optional
pause markers keep working.

:meth:`HanoiGame.hint` is optimal, not heuristic.  With at most 5 discs the
whole state space has only ``3**5 = 243`` states, so a breadth-first search
from the goal state gives the exact shortest distance for every position.
A hint picks a legal move that lowers that distance by exactly one; when
several moves are equally optimal they are rotated by ``hint_count``.  Hinting
never moves a disc, counts a move, starts the clock or changes any record;
the stored hint is cleared by the next legal action.
"""

import json
import math
import time
from collections import deque
from functools import lru_cache

from .game_api import PUZZLE_GAMES, Game, Turn

DIFFICULTIES = {
    "easy": {"id": "easy", "name": "轻松", "discs": 3},
    "classic": {"id": "classic", "name": "经典", "discs": 4},
    "expert": {"id": "expert", "name": "挑战", "discs": 5},
}
DIFFICULTY_ORDER = ("easy", "classic", "expert")
DIFFICULTY_IDS = DIFFICULTY_ORDER
DEFAULT_DIFFICULTY = "classic"

PEG_COUNT = 3
PEG_NAMES = ("A", "B", "C")
START_PEG = 0
GOAL_PEG = 2
MAX_DISCS = max(spec["discs"] for spec in DIFFICULTIES.values())

STATUSES = ("ready", "playing", "won", "stopped")
EVENT_TYPES = ("start", "move", "undo", "reset", "level", "hint", "win", "stopped")
MOVE_EVENT_TYPES = ("move", "undo", "win")

UNDO_LIMIT = 200
MIN_BEST_TIME = 1
MAX_BEST_TIME = 24 * 60 * 60
MIN_BEST_MOVES = 1
MAX_BEST_MOVES = 100_000

# The BFS table is only built for the small levels offered by the game.  A
# larger number is rejected by the public helper so a hostile value can never
# allocate an unbounded table (3**8 = 6561 states is still tiny).
MAX_SOLVER_DISCS = 8

MAX_PAYLOAD = 240
ACTION_FIELDS = ("action",)
MOVE_ACTIONS = ("move",)
UNDO_ACTIONS = ("undo",)
RESET_ACTIONS = ("reset",)
LEVEL_ACTIONS = ("level",)

_INVALID_COMMAND_TEXT = (
    "没认出这一步操作。移动请提交 {\"action\":\"move\",\"from\":0,\"to\":2} 或 "
    "{\"from\":0,\"to\":2}（0=A 柱、1=B 柱、2=C 柱）；也可以用 {\"action\":\"undo\"}、"
    "{\"action\":\"reset\"} 或 {\"action\":\"level\",\"value\":\"easy|classic|expert\"}。"
    "这一步没有生效。"
)
_BROKEN_STATE_TEXT = "这一局汉诺塔的数据不完整，点“再来一局”重新开始吧。"


# --------------------------------------------------------------------------- levels
def discs_for(difficulty=DEFAULT_DIFFICULTY):
    """Number of discs for a level id, falling back to classic."""
    spec = DIFFICULTIES.get(difficulty) if isinstance(difficulty, str) else None
    return spec["discs"] if spec else DIFFICULTIES[DEFAULT_DIFFICULTY]["discs"]


def difficulty_name(difficulty=DEFAULT_DIFFICULTY):
    """Display name of a level, falling back to the default level."""
    spec = DIFFICULTIES.get(difficulty) if isinstance(difficulty, str) else None
    return spec["name"] if spec else DIFFICULTIES[DEFAULT_DIFFICULTY]["name"]


def resolve_difficulty(value):
    """Return a known level id; missing or unknown values mean classic."""
    return value if isinstance(value, str) and value in DIFFICULTIES else DEFAULT_DIFFICULTY


def min_moves_for_discs(discs):
    """Fewest legal moves needed to move a complete tower of *discs* discs."""
    return (1 << discs) - 1


def min_moves_for(difficulty=DEFAULT_DIFFICULTY):
    """Fewest legal moves for a level, falling back to classic."""
    return min_moves_for_discs(discs_for(difficulty))


def initial_pegs(discs=DIFFICULTIES[DEFAULT_DIFFICULTY]["discs"]):
    """Fresh board: every disc on peg A, largest at the bottom -> ``[N..1]``."""
    return [list(range(discs, 0, -1)), [], []]


def goal_pegs(discs=DIFFICULTIES[DEFAULT_DIFFICULTY]["discs"]):
    """Solved board: every disc on peg C, largest at the bottom -> ``[N..1]``."""
    return [[], [], list(range(discs, 0, -1))]


def peg_name(peg):
    """Human-readable name of a peg index (``0 -> "A 柱"``)."""
    return f"{PEG_NAMES[peg]} 柱"


def _route(source, target, verb="移到"):
    """Phrase a move between two pegs: ``从 A 柱移到 C 柱``."""
    return f"从 {PEG_NAMES[source]} 柱{verb} {PEG_NAMES[target]} 柱"


# --------------------------------------------------------------------------- helpers
def _now():
    return time.time()


def _is_timestamp(value):
    """A finite, non-boolean epoch-seconds value."""
    return (not isinstance(value, bool) and isinstance(value, (int, float))
            and math.isfinite(value))


def _valid_best_time(value):
    """A recorded best time is a plain (non-bool) integer in range."""
    return type(value) is int and MIN_BEST_TIME <= value <= MAX_BEST_TIME


def _valid_best_moves(value, difficulty=None):
    """A recorded best move count is a plain integer in the level's range.

    Any winning line needs at least ``2**N - 1`` moves, so a smaller record
    can never be genuine and is treated as absent.
    """
    if type(value) is not int or not MIN_BEST_MOVES <= value <= MAX_BEST_MOVES:
        return False
    if difficulty in DIFFICULTIES:
        return min_moves_for(difficulty) <= value
    return True


def _normalize_best_times(raw):
    """Copy only valid per-level times into a complete three-key mapping."""
    result = {difficulty: None for difficulty in DIFFICULTY_ORDER}
    if isinstance(raw, dict):
        for difficulty in DIFFICULTY_ORDER:
            value = raw.get(difficulty)
            if _valid_best_time(value):
                result[difficulty] = value
    return result


def _normalize_best_moves(raw):
    """Copy only valid per-level move counts into a complete three-key mapping."""
    result = {difficulty: None for difficulty in DIFFICULTY_ORDER}
    if isinstance(raw, dict):
        for difficulty in DIFFICULTY_ORDER:
            value = raw.get(difficulty)
            if _valid_best_moves(value, difficulty):
                result[difficulty] = value
    return result


def _previous_difficulty(previous_view):
    """Read only a plain, known ``difficulty`` id from a prior public view."""
    if not isinstance(previous_view, dict):
        return DEFAULT_DIFFICULTY
    value = previous_view.get("difficulty")
    if type(value) is not str:
        return DEFAULT_DIFFICULTY
    return value if value in DIFFICULTIES else DEFAULT_DIFFICULTY


def _previous_records(previous_view):
    """Read per-level best moves / best times from a prior public view only.

    Primary sources are the ``difficulties`` list and the ``best_times`` /
    ``best_moves_all`` maps that :meth:`HanoiGame.public` emits.  For
    compatibility the scalar ``best_moves`` and ``best_time`` of the previous
    round's level are accepted as a fallback when a level is still empty.
    Every value must be a plain non-bool integer inside the strict range for
    its own level; anything else is ignored.  No board, history, status or
    other field is ever read here.
    """
    best_moves = {difficulty: None for difficulty in DIFFICULTY_ORDER}
    best_times = {difficulty: None for difficulty in DIFFICULTY_ORDER}
    if not isinstance(previous_view, dict):
        return best_moves, best_times

    difficulty = _previous_difficulty(previous_view)
    entries = previous_view.get("difficulties")
    if isinstance(entries, list):
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            key = entry.get("id")
            if type(key) is not str or key not in DIFFICULTIES:
                continue
            value = entry.get("best_moves")
            if _valid_best_moves(value, key):
                best_moves[key] = value
            value = entry.get("best_time")
            if _valid_best_time(value):
                best_times[key] = value

    raw_moves = previous_view.get("best_moves_all")
    if isinstance(raw_moves, dict):
        for key in DIFFICULTY_ORDER:
            value = raw_moves.get(key)
            if best_moves[key] is None and _valid_best_moves(value, key):
                best_moves[key] = value

    raw_times = previous_view.get("best_times")
    if isinstance(raw_times, dict):
        for key in DIFFICULTY_ORDER:
            value = raw_times.get(key)
            if best_times[key] is None and _valid_best_time(value):
                best_times[key] = value

    value = previous_view.get("best_moves")
    if best_moves[difficulty] is None and _valid_best_moves(value, difficulty):
        best_moves[difficulty] = value
    value = previous_view.get("best_time")
    if best_times[difficulty] is None and _valid_best_time(value):
        best_times[difficulty] = value
    return best_moves, best_times


# --------------------------------------------------------------------------- board helpers
def _normalize_state(pegs, discs):
    """Return ``((bottom..top), x3)`` for a legal tower layout, or ``None``.

    A layout is legal when it has three pegs, holds every disc ``1..discs``
    exactly once and each peg is strictly decreasing from bottom to top
    (larger discs underneath smaller ones).
    """
    if type(discs) is not int or not 1 <= discs <= MAX_SOLVER_DISCS:
        return None
    if not isinstance(pegs, (list, tuple)) or len(pegs) != PEG_COUNT:
        return None
    state = []
    seen = []
    for peg in pegs:
        if not isinstance(peg, (list, tuple)):
            return None
        items = []
        for disc in peg:
            if type(disc) is not int or not 1 <= disc <= discs:
                return None
            items.append(disc)
            seen.append(disc)
        if any(items[index] <= items[index + 1] for index in range(len(items) - 1)):
            return None
        state.append(tuple(items))
    if sorted(seen) != list(range(1, discs + 1)):
        return None
    return tuple(state)


def _pegs_ok(pegs, discs):
    """Strict check for the private state's pegs (plain lists, legal layout)."""
    if not isinstance(pegs, list) or len(pegs) != PEG_COUNT:
        return False
    if any(not isinstance(peg, list) for peg in pegs):
        return False
    return _normalize_state(pegs, discs) is not None


def _view_pegs(raw, discs):
    """Copy a valid stored layout, else fall back to the initial board."""
    if _pegs_ok(raw, discs):
        return [list(peg) for peg in raw]
    return initial_pegs(discs)


def _is_goal(pegs, discs):
    """True when peg C holds the full tower and the other pegs are empty."""
    return (len(pegs) == PEG_COUNT and not pegs[0] and not pegs[1]
            and list(pegs[2]) == list(range(discs, 0, -1)))


def _goal_count(pegs):
    """How many discs currently stand on the goal peg C (0..N)."""
    if not isinstance(pegs, (list, tuple)) or len(pegs) != PEG_COUNT:
        return 0
    peg = pegs[GOAL_PEG]
    return len(peg) if isinstance(peg, (list, tuple)) else 0


def _settled_count(pegs, discs):
    """How many discs already sit in their final place at the bottom of peg C.

    Only a matching bottom prefix of the goal tower counts: ``[4, 3]`` on C
    means two discs are settled, ``[2, 1]`` means none (disc 4 is missing).
    """
    if not _pegs_ok(pegs, discs):
        return 0
    expected = list(range(discs, 0, -1))
    count = 0
    for index, disc in enumerate(pegs[GOAL_PEG]):
        if index < discs and disc == expected[index]:
            count += 1
        else:
            break
    return count


# --------------------------------------------------------------------------- BFS solver
def _goal_state(discs):
    return ((), (), tuple(range(discs, 0, -1)))


def _step_state(state, source, target):
    """Apply one legal move to an immutable state, or return ``None``."""
    if source == target or not state[source]:
        return None
    disc = state[source][-1]
    if state[target] and state[target][-1] < disc:
        return None
    nxt = [list(peg) for peg in state]
    nxt[target].append(nxt[source].pop())
    return tuple(tuple(peg) for peg in nxt)


def _neighbors(state):
    """Every state reachable from *state* by one legal move."""
    for source in range(PEG_COUNT):
        if not state[source]:
            continue
        for target in range(PEG_COUNT):
            nxt = _step_state(state, source, target)
            if nxt is not None:
                yield nxt


@lru_cache(maxsize=None)
def _goal_distances(discs):
    """Exact BFS distance from every legal state back to the goal on peg C.

    Moves are reversible, so a breadth-first walk starting at the goal gives
    the shortest distance from each of the ``3**N`` states to that goal.
    The mapping is private and must never be mutated or exposed.
    """
    if type(discs) is not int or not 1 <= discs <= MAX_SOLVER_DISCS:
        return {}
    goal = _goal_state(discs)
    distances = {goal: 0}
    queue = deque([goal])
    while queue:
        state = queue.popleft()
        depth = distances[state] + 1
        for nxt in _neighbors(state):
            if nxt not in distances:
                distances[nxt] = depth
                queue.append(nxt)
    return distances


def distance_to_goal(pegs, discs=4):
    """Shortest number of legal moves from *pegs* to the solved board, or None."""
    state = _normalize_state(pegs, discs)
    if state is None:
        return None
    return _goal_distances(discs).get(state)


def optimal_moves(pegs, discs=4):
    """Return every legal move that shortens the BFS distance by exactly one.

    Each entry is ``(from_peg, to_peg)`` in deterministic source/target order.
    An empty list means the board is either already solved or invalid.
    """
    state = _normalize_state(pegs, discs)
    if state is None:
        return []
    distances = _goal_distances(discs)
    current = distances.get(state)
    if current is None or current == 0:
        return []
    result = []
    for source in range(PEG_COUNT):
        if not state[source]:
            continue
        for target in range(PEG_COUNT):
            nxt = _step_state(state, source, target)
            if nxt is not None and distances.get(nxt) == current - 1:
                result.append((source, target))
    return result


# --------------------------------------------------------------------------- input parsing
def _unique_object(pairs):
    """``json.loads`` hook that rejects duplicate keys instead of hiding them."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _decode_payload(text):
    """Decode a JSON object from a string or a dict; anything else is ``None``."""
    if isinstance(text, dict):
        return text
    if isinstance(text, str):
        raw = text.strip()
        if not raw or len(raw) > MAX_PAYLOAD:
            return None
        try:
            payload = json.loads(raw, object_pairs_hook=_unique_object)
        except (ValueError, RecursionError):
            return None
        return payload if isinstance(payload, dict) else None
    return None


def _parse_peg(value):
    """A plain integer peg index 0..2, else ``None`` (bools/floats rejected)."""
    if type(value) is not int or not 0 <= value < PEG_COUNT:
        return None
    return value


def parse_command(text):
    """Parse one allowlisted command, returning ``(kind, value)`` or ``None``.

    ``kind`` is ``"move"`` (value ``(from_peg, to_peg)``), ``"undo"``,
    ``"reset"`` or ``"level"`` (value a known level id).  Only a plain
    ``action`` field is accepted; ``type`` / ``op`` or any extra key are
    rejected as conflicting/unknown fields.  Duplicate JSON keys, booleans,
    floats, numeric strings and non-object payloads are rejected as well.
    """
    payload = _decode_payload(text)
    if payload is None:
        return None
    keys = set(payload)

    if "action" in payload:
        action = payload["action"]
        if type(action) is not str:
            return None
        if action in UNDO_ACTIONS:
            return ("undo", None) if keys == {"action"} else None
        if action in RESET_ACTIONS:
            return ("reset", None) if keys == {"action"} else None
        if action in LEVEL_ACTIONS:
            if keys != {"action", "value"}:
                return None
            value = payload["value"]
            if type(value) is not str or value not in DIFFICULTIES:
                return None
            return ("level", value)
        if action not in MOVE_ACTIONS or keys != {"action", "from", "to"}:
            return None
    elif keys != {"from", "to"}:
        return None

    source = _parse_peg(payload.get("from"))
    target = _parse_peg(payload.get("to"))
    if source is None or target is None:
        return None
    return ("move", (source, target))


# --------------------------------------------------------------------------- view sanitising
def _event_view(event):
    """Copy only the allowlisted fields of the last action event."""
    if not isinstance(event, dict):
        return {"seq": 0, "type": "start"}
    seq = event.get("seq")
    kind = event.get("type")
    view = {
        "seq": seq if type(seq) is int and seq >= 0 else 0,
        "type": kind if kind in EVENT_TYPES else "start",
    }
    if view["type"] in ("move", "undo", "hint", "win"):
        source = _parse_peg(event.get("from"))
        target = _parse_peg(event.get("to"))
        if source is not None:
            view["from"] = source
        if target is not None:
            view["to"] = target
        disc = event.get("disc")
        if type(disc) is int and 1 <= disc <= MAX_DISCS:
            view["disc"] = disc
    if view["type"] in ("level", "reset"):
        level = event.get("difficulty")
        if type(level) is str and level in DIFFICULTIES:
            view["difficulty"] = level
            view["discs"] = DIFFICULTIES[level]["discs"]
    for flag in ("new_best", "new_best_moves", "new_best_time"):
        if type(event.get(flag)) is bool:
            view[flag] = event[flag]
    for key in ("moves", "elapsed"):
        value = event.get(key)
        if type(value) is int and value >= 0:
            view[key] = value
    return view


def _hint_view(hint):
    """Copy only the allowlisted fields of the stored hint, or ``None``."""
    if not isinstance(hint, dict):
        return None
    source = _parse_peg(hint.get("from"))
    target = _parse_peg(hint.get("to"))
    disc = hint.get("disc")
    text = hint.get("text")
    if source is None or target is None or source == target:
        return None
    if type(disc) is not int or not 1 <= disc <= MAX_DISCS:
        return None
    if type(text) is not str or not text.strip() or len(text) > 240:
        return None
    kind = hint.get("kind")
    return {
        "from": source,
        "to": target,
        "from_name": PEG_NAMES[source],
        "to_name": PEG_NAMES[target],
        "disc": disc,
        "kind": kind if isinstance(kind, str) and kind else "optimal",
        "text": text,
    }


def _last_move_view(last_event):
    """The last move-like event as a small ``last_move`` dict, or ``None``."""
    if not isinstance(last_event, dict) or last_event.get("type") not in MOVE_EVENT_TYPES:
        return None
    source = _parse_peg(last_event.get("from"))
    target = _parse_peg(last_event.get("to"))
    disc = last_event.get("disc")
    if source is None or target is None or source == target:
        return None
    if type(disc) is not int or not 1 <= disc <= MAX_DISCS:
        return None
    return {"type": last_event["type"], "from": source, "to": target, "disc": disc}


def _history_entry_ok(entry, discs):
    """Structural check for one undo snapshot; never raises on junk input."""
    if not isinstance(entry, dict):
        return False
    if not _pegs_ok(entry.get("pegs"), discs):
        return False
    moves = entry.get("moves")
    if type(moves) is not int or moves < 0:
        return False
    move = entry.get("move")
    if move is not None:
        if not isinstance(move, dict):
            return False
        source = _parse_peg(move.get("from"))
        target = _parse_peg(move.get("to"))
        disc = move.get("disc")
        if source is None or target is None or source == target:
            return False
        if type(disc) is not int or not 1 <= disc <= discs:
            return False
    return True


def _reverted_move(current_pegs, previous_pegs, discs):
    """Identify the single disc that moved back, as ``(disc, from, to)``.

    The undo motion starts on the peg that currently holds the disc and ends
    on the peg where the snapshot had it.  ``None`` is returned when the two
    layouts differ in anything other than one disc changing peg.
    """
    changed = []
    for disc in range(1, discs + 1):
        before = next((peg for peg in range(PEG_COUNT) if disc in previous_pegs[peg]), -1)
        after = next((peg for peg in range(PEG_COUNT) if disc in current_pegs[peg]), -1)
        if before != after:
            changed.append((disc, after, before))
    if len(changed) != 1:
        return None
    disc, source, target = changed[0]
    if source < 0 or target < 0 or source == target:
        return None
    return disc, source, target


class HanoiGame(Game):
    """Three-peg Tower of Hanoi with three levels, undo, optimal hints and bests."""

    name = "汉诺塔"
    short_name = "汉诺塔"
    aliases = (
        "hanoi", "tower of hanoi", "汉诺塔", "河内塔", "汉诺塔游戏", "汉诺塔问题",
        "towers of hanoi", "hanoi tower", "tower-of-hanoi", "hanoi tower puzzle",
        "河内塔游戏", "tower of hanoi puzzle",
    )
    description = (
        "三根柱子、三档盘数（轻松 3 盘、经典 4 盘、挑战 5 盘）：每次只移动一根柱子的柱顶圆盘，"
        "大盘不能压小盘，把整座塔从 A 柱搬到 C 柱。最少 7 / 15 / 31 步，可撤销、重置、"
        "查看 BFS 最优提示，还能刷新每档的最佳步数和最佳用时。"
    )
    icon = "塔"
    category = PUZZLE_GAMES
    duration = "1–5 分钟"
    web_script = "games/hanoi.js"
    player_roles = {
        "human": "用户玩家，负责选择并移动圆盘",
        "ai": "你，AI伙伴，陪玩、观察盘面、讲解策略和聊天",
    }
    quick_messages = (
        ("现在怎么走？", "帮我看看当前这盘汉诺塔，下一步该把哪个盘移到哪根柱？先别替我走。"),
        ("夸夸这一步", "看看我刚才走的这步汉诺塔，夸夸我的思路吧。"),
        ("我有点卡住", "这盘汉诺塔我有点卡住了，陪我理一理接下来该怎么挪，别直接替我走。"),
        ("歇一会儿", "盯着汉诺塔看久了有点累，陪我聊两句放松一下吧。"),
    )

    def __init__(self, clock=None):
        # Tests may inject a deterministic clock; the rule state itself is JSON-only.
        self._clock = clock if callable(clock) else _now

    # --------------------------------------------------------------- lifecycle
    def start(self, config, rng):
        """Deal a fresh classic (4-disc) round in the ready state."""
        return self._fresh_state(DEFAULT_DIFFICULTY, None, None)

    def restart(self, config, rng, previous_view):
        """Start a fresh round, keeping the previous level and valid records.

        Only a plain, known ``difficulty`` id and validated per-level records
        are read from *previous_view* (see :func:`_previous_records`).  Missing,
        legacy or forged values fall back to ``classic`` / no records.
        """
        difficulty = _previous_difficulty(previous_view)
        best_moves, best_times = _previous_records(previous_view)
        return self._fresh_state(difficulty, best_moves, best_times)

    def _fresh_state(self, difficulty, best_moves, best_times, event_seq=0):
        difficulty = resolve_difficulty(difficulty)
        discs = DIFFICULTIES[difficulty]["discs"]
        return {
            "difficulty": difficulty,
            "discs": discs,
            "pegs": initial_pegs(discs),
            "moves": 0,
            "history": [],
            "status": "ready",
            "started_at": None,
            "ended_at": None,
            "paused_at": None,
            "best_moves": _normalize_best_moves(best_moves),
            "best_times": _normalize_best_times(best_times),
            "new_best": False,
            "new_best_moves": False,
            "new_best_time": False,
            "hint": None,
            "hint_count": 0,
            "event_seq": event_seq if type(event_seq) is int and event_seq >= 0 else 0,
            "last_event": {"seq": 0, "type": "start"},
        }

    # ---------------------------------------------------------- room lifecycle
    def on_pause(self, data, now):
        """Freeze a started round's clock at *now* while the room is paused.

        Only a non-terminal round whose first move has already started the
        timer is marked; a ready round, a finished/stopped round, an already
        paused round and an invalid ``now`` are left untouched.  The first
        pause timestamp wins so repeated pause notifications are idempotent.
        """
        if not isinstance(data, dict):
            return
        if data.get("status") in ("won", "stopped"):
            return
        started_at = data.get("started_at")
        if not _is_timestamp(started_at):
            return
        existing = data.get("paused_at")
        if _is_timestamp(existing) and float(existing) >= float(started_at):
            return
        if not _is_timestamp(now) or float(now) < float(started_at):
            return
        data["paused_at"] = float(now)

    def on_resume(self, data, now):
        """Resume a paused round, excluding the paused span from ``elapsed``.

        The pause duration (``now - paused_at``, never negative, capped at
        ``ended_at`` for a round that ended while paused) is added to
        ``started_at`` before ``paused_at`` is cleared, so elapsed time keeps
        counting from where it froze.  Repeated resumes, legacy data without
        ``paused_at`` and invalid timestamps are safe no-ops; a malformed
        ``paused_at`` marker is simply cleared.  Terminal rounds only drop the
        marker and keep their recorded elapsed time.
        """
        if not isinstance(data, dict):
            return
        paused_at = data.get("paused_at")
        if paused_at is None:
            return
        if not _is_timestamp(paused_at):
            data["paused_at"] = None
            return
        if not _is_timestamp(now):
            return  # keep the frozen marker until a usable resume time arrives
        started_at = data.get("started_at")
        if _is_timestamp(started_at) and float(paused_at) < float(started_at):
            data["paused_at"] = None  # stale marker from before the round started
            return
        ended_at = data.get("ended_at")
        if _is_timestamp(started_at):
            limit = float(ended_at) if _is_timestamp(ended_at) else float(now)
            duration = max(0.0, min(float(now), limit) - float(paused_at))
            if duration:
                data["started_at"] = float(started_at) + duration
        data["paused_at"] = None

    def controls(self, data):
        return {"type": "custom", "again_label": "再来一局", "concede_label": "结束本局"}

    # ------------------------------------------------------------------ public
    def public(self, data, viewer="human"):
        """Explicit allowlist of public state; never return the private dict.

        ``pegs`` is three nested lists (bottom -> top) holding plain disc
        numbers.  Only small copies of the stored hint / event survive; the
        undo history, hint counter, event counter and pause markers are never
        exposed.  Missing or malformed fields fall back to safe defaults so an
        old or damaged save can still be rendered.
        """
        source = data if isinstance(data, dict) else {}
        difficulty = self._difficulty(source)
        discs = DIFFICULTIES[difficulty]["discs"]
        pegs = _view_pegs(source.get("pegs"), discs)
        status = source.get("status") if source.get("status") in STATUSES else "ready"
        raw_moves = source.get("moves")
        moves = raw_moves if type(raw_moves) is int and raw_moves >= 0 else 0
        raw_started = source.get("started_at")
        started = _is_timestamp(raw_started)
        best_moves = _normalize_best_moves(source.get("best_moves"))
        best_times = _normalize_best_times(source.get("best_times"))
        raw_history = source.get("history")
        undo_available = (
            status == "playing"
            and isinstance(raw_history, list)
            and 0 < len(raw_history) <= UNDO_LIMIT
            and _history_entry_ok(raw_history[-1], discs)
        )
        status_won = status == "won"
        new_best_moves = status_won and source.get("new_best_moves") is True
        new_best_time = status_won and source.get("new_best_time") is True
        new_best = (new_best_moves or new_best_time
                    or (status_won and source.get("new_best") is True))
        last_event = _event_view(source.get("last_event"))
        hint = _hint_view(source.get("hint"))
        difficulties = [
            {
                "id": key,
                "name": DIFFICULTIES[key]["name"],
                "discs": DIFFICULTIES[key]["discs"],
                "best_moves": best_moves[key],
                "best_time": best_times[key],
            }
            for key in DIFFICULTY_ORDER
        ]
        return {
            "discs": discs,
            "difficulty": difficulty,
            "difficulty_name": difficulty_name(difficulty),
            "difficulties": difficulties,
            "pegs": pegs,
            "peg_names": list(PEG_NAMES),
            "moves": moves,
            "min_moves": min_moves_for_discs(discs),
            "elapsed": self._elapsed(source),
            "started_at": float(raw_started) if started else None,
            "status": status,
            "finished": status in ("won", "stopped"),
            "outcome": self._outcome(status),
            "best_moves": best_moves[difficulty],
            "best_time": best_times[difficulty],
            "best_moves_all": best_moves,
            "best_times": best_times,
            "hint": hint,
            "undo_available": undo_available,
            "last_move": _last_move_view(last_event),
            "last_event": last_event,
            "progress": _goal_count(pegs),
            "settled": _settled_count(pegs, discs),
            "new_best": new_best,
            "new_best_moves": new_best_moves,
            "new_best_time": new_best_time,
        }

    # ------------------------------------------------------------------- moves
    def advance(self, data, text, rng):
        """Apply one allowlisted human command to *data* and return a Turn.

        Never raises on hostile input.  Invalid, illegal, locked and terminal
        requests return an explanatory Turn without mutating any field.  The
        game has no randomness, so ``rng`` is never used.
        """
        if not self._data_ok(data):
            return Turn(_BROKEN_STATE_TEXT, generated=True)
        command = parse_command(text)
        if command is None:
            return Turn(_INVALID_COMMAND_TEXT, generated=True)
        kind, value = command
        if kind == "level":
            return self._select_level(data, value)
        status = data.get("status") or "ready"
        if status in ("won", "stopped"):
            return self._terminal_turn(status)
        if kind == "undo":
            return self._undo(data)
        if kind == "reset":
            return self._reset(data)
        source, target = value
        return self._move(data, source, target)

    def _terminal_turn(self, status):
        if status == "won":
            return Turn(
                "这一局汉诺塔已经过关啦，想再玩可以点“再来一局”重新开始；"
                "新一局首步前还能再选难度。这一步没有改动盘面。",
                generated=True,
            )
        return Turn(
            "这一局汉诺塔已经收起来了，想继续可以点“再来一局”重新开始。"
            "这一步没有改动盘面。",
            generated=True,
        )

    def _select_level(self, data, target):
        """Switch difficulty only before the first successful move.

        The clock is untouched, every level's bests survive and the new level
        starts on its initial board.  The first legal move locks the level; a
        reset returns the round to ready and unlocks it again.
        """
        current = self._difficulty(data)
        status = data.get("status") or "ready"
        moves = data.get("moves")
        moves = moves if type(moves) is int and moves >= 0 else 0
        locked = moves > 0 or data.get("started_at") is not None or status != "ready"
        if locked:
            if status in ("won", "stopped"):
                return Turn(
                    f"这一局已经结束，「{difficulty_name(current)}」{discs_for(current)} 盘难度已锁定，不能再切换；"
                    "点“再来一局”会沿用当前难度开始新一局，新一局首步前可以再换难度。"
                    "这一步没有改动盘面。",
                    generated=True,
                )
            return Turn(
                f"难度已经锁定在「{difficulty_name(current)}」（{discs_for(current)} 盘）了："
                "第一步合法移动之后就不能再换；想重新选难度可以点“重置本关”回到初始盘面，"
                "或点“再来一局”开始新一局。这一步没有改动盘面。",
                generated=True,
            )
        if target == current:
            return Turn(
                f"当前已经是「{difficulty_name(current)}」难度（{discs_for(current)} 盘），盘面没有变化。"
                "首步前可以随时换一档。",
                generated=True,
            )
        best_moves = _normalize_best_moves(data.get("best_moves"))
        best_times = _normalize_best_times(data.get("best_times"))
        fresh = self._fresh_state(target, best_moves, best_times, event_seq=self._event_seq(data))
        data.clear()
        data.update(fresh)
        seq = self._next_seq(data)
        data["last_event"] = {
            "seq": seq,
            "type": "level",
            "difficulty": target,
            "discs": DIFFICULTIES[target]["discs"],
        }
        discs = DIFFICULTIES[target]["discs"]
        return Turn(
            f"已切换到「{difficulty_name(target)}」难度（{discs} 盘，最少 {min_moves_for_discs(discs)} 步），"
            "圆盘重新按大在下、小在上摆回了 A 柱。还没有开始计时，第一步移动后锁定难度；"
            "三档最佳成绩都保留着。",
            "playful", generated=True,
        )

    def _move(self, data, source, target):
        difficulty = self._difficulty(data)
        discs = DIFFICULTIES[difficulty]["discs"]
        pegs = [list(peg) for peg in data["pegs"]]

        if source == target:
            return Turn(
                "同一根柱子不用移：请再选另一根柱子作为落点。这一步没有改动盘面。",
                generated=True,
            )
        if not pegs[source]:
            return Turn(
                f"{peg_name(source)}是空的，没有圆盘可以移；先看看另外两根柱子的柱顶。"
                "这一步没有改动盘面。",
                generated=True,
            )
        disc = pegs[source][-1]
        if pegs[target] and pegs[target][-1] < disc:
            return Turn(
                f"{disc} 号盘比 {peg_name(target)}顶的 {pegs[target][-1]} 号盘大，"
                "大盘不能压在小盘上。这一步没有改动盘面。",
                generated=True,
            )

        status = data.get("status") or "ready"
        moves = data.get("moves")
        moves = moves if type(moves) is int and moves >= 0 else 0
        started_at = data.get("started_at")
        first = started_at is None and moves == 0 and status == "ready"

        raw_history = data.get("history")
        history = list(raw_history) if isinstance(raw_history, list) else []
        history.append({
            "pegs": [list(peg) for peg in data["pegs"]],
            "moves": moves,
            "move": {"from": source, "to": target, "disc": disc},
        })
        if len(history) > UNDO_LIMIT:
            del history[:-UNDO_LIMIT]

        pegs[source].pop()
        pegs[target].append(disc)
        data["difficulty"] = difficulty
        data["discs"] = discs
        data["pegs"] = pegs
        data["history"] = history
        data["moves"] = moves + 1
        data["hint"] = None
        data["ended_at"] = None
        data.setdefault("paused_at", None)
        data["best_moves"] = _normalize_best_moves(data.get("best_moves"))
        data["best_times"] = _normalize_best_times(data.get("best_times"))
        data["new_best"] = False
        data["new_best_moves"] = False
        data["new_best_time"] = False
        if started_at is None:
            data["started_at"] = float(self._clock())
            data["status"] = "playing"
        elif status == "ready":
            data["status"] = "playing"

        if _is_goal(pegs, discs):
            return self._win(data, disc, source, target)

        seq = self._next_seq(data)
        data["last_event"] = {
            "seq": seq,
            "type": "move",
            "from": source,
            "to": target,
            "disc": disc,
        }
        lead = "第一步成功移动，计时开始，难度也锁定啦：" if first else ""
        return Turn(
            f"{lead}把 {disc} 号盘{_route(source, target)}。"
            f"已走 {moves + 1} 步，用时 {self._elapsed(data)} 秒。",
            "playful", generated=True,
        )

    def _undo(self, data):
        raw_history = data.get("history")
        history = list(raw_history) if isinstance(raw_history, list) else []
        if not history:
            return Turn(
                "还没有可以撤销的步骤。这一步没有改动盘面。",
                generated=True,
            )
        snapshot = history.pop()
        difficulty = self._difficulty(data)
        discs = DIFFICULTIES[difficulty]["discs"]
        if not _history_entry_ok(snapshot, discs):
            return Turn(
                "上一步的撤销记录不完整，没有生效。可以点“重置本关”回到当前难度的初始盘面。",
                generated=True,
            )
        current_pegs = [list(peg) for peg in data["pegs"]]
        previous_pegs = [list(peg) for peg in snapshot["pegs"]]
        reverted = _reverted_move(current_pegs, previous_pegs, discs)
        if reverted is None and isinstance(snapshot.get("move"), dict):
            move = snapshot["move"]
            source = _parse_peg(move.get("from"))
            target = _parse_peg(move.get("to"))
            disc = move.get("disc")
            if (source is not None and target is not None and source != target
                    and type(disc) is int and 1 <= disc <= discs):
                reverted = (disc, target, source)

        data["difficulty"] = difficulty
        data["discs"] = discs
        data["pegs"] = previous_pegs
        data["moves"] = snapshot["moves"]
        data["history"] = history
        data["hint"] = None
        data["new_best"] = False
        data["new_best_moves"] = False
        data["new_best_time"] = False
        seq = self._next_seq(data)
        event = {"seq": seq, "type": "undo"}
        if reverted is not None:
            disc, source, target = reverted
            event.update({"from": source, "to": target, "disc": disc})
        data["last_event"] = event
        moves = snapshot["moves"]
        if reverted is not None:
            disc, source, target = reverted
            tail = ""
            if moves == 0:
                tail = "已回到初始盘面，但本局已经开始计时，难度保持锁定；想重新选难度可以点“重置本关”。"
            return Turn(
                f"撤销了上一步：把 {disc} 号盘{_route(source, target, '移回')}。"
                f"当前计为 {moves} 步，用时 {self._elapsed(data)} 秒（计时不会倒退）。{tail}",
                "playful", generated=True,
            )
        return Turn(
            f"撤销了上一步，当前计为 {moves} 步，用时 {self._elapsed(data)} 秒（计时不会倒退）。",
            "playful", generated=True,
        )

    def _reset(self, data):
        """Reset the current level to its initial board; keep every record."""
        difficulty = self._difficulty(data)
        best_moves = _normalize_best_moves(data.get("best_moves"))
        best_times = _normalize_best_times(data.get("best_times"))
        fresh = self._fresh_state(difficulty, best_moves, best_times, event_seq=self._event_seq(data))
        data.clear()
        data.update(fresh)
        seq = self._next_seq(data)
        data["last_event"] = {
            "seq": seq,
            "type": "reset",
            "difficulty": difficulty,
            "discs": DIFFICULTIES[difficulty]["discs"],
        }
        discs = DIFFICULTIES[difficulty]["discs"]
        return Turn(
            f"已重置「{difficulty_name(difficulty)}」{discs} 盘：圆盘回到初始盘面，步数、撤销历史、提示和用时都清零，"
            "回到待开始状态；首步前可以重新选择难度，三档最佳成绩照旧保留。",
            "playful", generated=True,
        )

    # -------------------------------------------------------------------- hint
    def _propose_hint(self, data, pegs, discs):
        """Pick one legal optimal move from *pegs*; ``None`` when solved/invalid."""
        state = _normalize_state(pegs, discs)
        if state is None:
            return None
        distances = _goal_distances(discs)
        current = distances.get(state)
        if current is None or current == 0:
            return None
        options = optimal_moves(pegs, discs)
        if not options:
            return None
        hint_count = data.get("hint_count")
        hint_count = hint_count if type(hint_count) is int and hint_count >= 0 else 0
        source, target = options[hint_count % len(options)]
        disc = pegs[source][-1]
        remaining = current - 1
        text = (
            f"把 {disc} 号盘{_route(source, target)}；"
            f"这是当前最优解法的一步，走完离通关最少还剩 {remaining} 步。"
        )
        return {
            "from": source,
            "to": target,
            "disc": disc,
            "kind": "optimal",
            "text": text,
        }

    def hint(self, data):
        """Suggest a legal next move that strictly shortens the optimal path.

        BFS on the (at most 243-state) graph proves the move is optimal.  The
        board, move counter, clock, status, undo history and records are left
        untouched; only ``hint`` / ``hint_count`` and a ``hint`` event are
        written.  The next legal action clears the hint.  When several moves
        are equally optimal they are rotated by ``hint_count``.
        """
        if not isinstance(data, dict) or not self._data_ok(data):
            return Turn(_BROKEN_STATE_TEXT, generated=True)
        status = data.get("status")
        if status == "won":
            return Turn(
                "这一局已经过关啦，不需要提示了；点“再来一局”可以继续挑战。这一步没有改动盘面。",
                generated=True,
            )
        if status == "stopped":
            return Turn(
                "这一局已经收起来了，点“再来一局”重新开始后再要提示吧。这一步没有改动盘面。",
                generated=True,
            )
        difficulty = self._difficulty(data)
        discs = DIFFICULTIES[difficulty]["discs"]
        pegs = [list(peg) for peg in data["pegs"]]
        proposal = self._propose_hint(data, pegs, discs)
        if proposal is None:
            return Turn(
                "全部圆盘已经在 C 柱上，或者当前没有可以继续的移动，给不出提示。这一步没有改动盘面。",
                generated=True,
            )
        hint_count = data.get("hint_count")
        hint_count = hint_count if type(hint_count) is int and hint_count >= 0 else 0
        data["hint"] = proposal
        data["hint_count"] = hint_count + 1
        seq = self._next_seq(data)
        data["last_event"] = {
            "seq": seq,
            "type": "hint",
            "from": proposal["from"],
            "to": proposal["to"],
            "disc": proposal["disc"],
        }
        return Turn(
            f"提示：{proposal['text']}这一步不会移动圆盘、不计步，"
            "也不会启动计时或改写最佳成绩。",
            "curious", generated=True,
        )

    # ---------------------------------------------------------------- endings
    def _win(self, data, disc, source, target):
        data["status"] = "won"
        data["ended_at"] = float(self._clock())
        data["hint"] = None
        difficulty = self._difficulty(data)
        discs = DIFFICULTIES[difficulty]["discs"]
        elapsed = self._elapsed(data)
        moves = data.get("moves")
        moves = moves if type(moves) is int and moves >= 0 else 0
        best_moves = _normalize_best_moves(data.get("best_moves"))
        best_times = _normalize_best_times(data.get("best_times"))
        min_moves = min_moves_for_discs(discs)

        record_time = max(MIN_BEST_TIME, elapsed)
        new_best_time = (
            record_time <= MAX_BEST_TIME
            and (best_times[difficulty] is None or record_time < best_times[difficulty])
        )
        if new_best_time:
            best_times[difficulty] = record_time
        new_best_moves = (
            min_moves <= moves <= MAX_BEST_MOVES
            and (best_moves[difficulty] is None or moves < best_moves[difficulty])
        )
        if new_best_moves:
            best_moves[difficulty] = moves
        new_best = new_best_time or new_best_moves
        data["best_moves"] = best_moves
        data["best_times"] = best_times
        data["new_best"] = new_best
        data["new_best_moves"] = new_best_moves
        data["new_best_time"] = new_best_time

        seq = self._next_seq(data)
        data["last_event"] = {
            "seq": seq,
            "type": "win",
            "from": source,
            "to": target,
            "disc": disc,
            "new_best": new_best,
            "new_best_moves": new_best_moves,
            "new_best_time": new_best_time,
            "moves": moves,
            "elapsed": elapsed,
        }
        name = difficulty_name(difficulty)
        line = self._record_line(name, best_moves[difficulty], best_times[difficulty],
                                 new_best_moves, new_best_time)
        return Turn(
            f"挑战完成！「{name}」{discs} 盘全部搬到 C 柱，用了 {moves} 步、{elapsed} 秒"
            f"（最少 {min_moves} 步）。{line}点“再来一局”可以继续挑战，新一局首步前还能换一档难度。",
            "impressed", True, "puzzle_win", generated=True,
        )

    @staticmethod
    def _record_line(name, best_moves, best_time, new_best_moves, new_best_time):
        """One honest sentence about how this win compares with the records."""
        if new_best_moves or new_best_time:
            fresh = []
            if new_best_moves and best_moves is not None:
                fresh.append(f"最佳步数 {best_moves} 步")
            if new_best_time and best_time is not None:
                fresh.append(f"最佳用时 {best_time} 秒")
            return f"刷新了「{name}」{'、'.join(fresh)}！"
        records = []
        if best_moves is not None:
            records.append(f"最佳步数 {best_moves} 步")
        if best_time is not None:
            records.append(f"最佳用时 {best_time} 秒")
        if records:
            return f"「{name}」目前{'、'.join(records)}，本局还没有刷新纪录。"
        return f"「{name}」暂时还没有可用的最佳纪录。"

    def concede(self, data):
        """End the round voluntarily as ``stopped``; never writes any record."""
        if not isinstance(data, dict):
            return Turn(_BROKEN_STATE_TEXT, "relaxed", True, "stopped", generated=True)
        status = data.get("status")
        if status == "stopped":
            return Turn(self._stopped_facts(data), "relaxed", True, "stopped", generated=True)
        if status == "won":
            return Turn(
                "这局汉诺塔已经过关啦，点“再来一局”可以继续挑战。",
                "relaxed", True, "puzzle_win", generated=True,
            )
        if not self._data_ok(data):
            return Turn(_BROKEN_STATE_TEXT, "relaxed", True, "stopped", generated=True)
        data["hint"] = None
        data["status"] = "stopped"
        if data.get("started_at") is not None:
            data["ended_at"] = float(self._clock())
        seq = self._next_seq(data)
        data["last_event"] = {"seq": seq, "type": "stopped"}
        return Turn(self._stopped_facts(data), "relaxed", True, "stopped", generated=True)

    def _stopped_facts(self, data):
        difficulty = self._difficulty(data)
        discs = DIFFICULTIES[difficulty]["discs"]
        pegs = _view_pegs(data.get("pegs"), discs)
        done = _goal_count(pegs)
        moves = data.get("moves")
        moves = moves if type(moves) is int and moves >= 0 else 0
        if data.get("started_at") is None:
            return (
                f"这一局汉诺塔先收在这里：「{difficulty_name(difficulty)}」{discs} 盘，还没有开始计时，"
                f"已到 C 柱 {done}/{discs}。想继续时点“再来一局”，下一局会沿用当前难度并保留各档最佳成绩。"
            )
        return (
            f"这一局汉诺塔先收在这里：「{difficulty_name(difficulty)}」{discs} 盘，"
            f"用时 {self._elapsed(data)} 秒、已走 {moves} 步，已到 C 柱 {done}/{discs}。"
            "想继续时点“再来一局”，下一局会沿用当前难度并保留各档最佳成绩。"
        )

    # ------------------------------------------------------------- text/copy
    def opening(self, data):
        difficulty = self._difficulty(data) if isinstance(data, dict) else DEFAULT_DIFFICULTY
        name = difficulty_name(difficulty)
        discs = discs_for(difficulty)
        min_moves = min_moves_for_discs(discs)
        best_moves = _normalize_best_moves(data.get("best_moves") if isinstance(data, dict) else None)
        best_times = _normalize_best_times(data.get("best_times") if isinstance(data, dict) else None)
        record = ""
        if best_moves[difficulty] is not None or best_times[difficulty] is not None:
            bits = []
            if best_moves[difficulty] is not None:
                bits.append(f"{best_moves[difficulty]} 步")
            if best_times[difficulty] is not None:
                bits.append(f"{best_times[difficulty]} 秒")
            record = f"你在这档已有的最佳纪录是 {' / '.join(bits)}，看看这次能不能刷新它。"
        return Turn(
            f"汉诺塔开始啦：现在摆好的是「{name}」难度，{discs} 个圆盘从大到小叠在 A 柱，"
            "目标是把整座塔搬到 C 柱。每次只能移动一根柱子的最上面一个圆盘，大盘不能放到小盘上。"
            f"这一档最少 {min_moves} 步；第一步合法移动后才开始计时并锁定难度。"
            "首步前可以点上面的难度胶囊切换（轻松 3 盘、经典 4 盘、挑战 5 盘），"
            "三档各自记住最佳步数和最佳用时。"
            "点一根柱子选柱顶盘，再点另一根柱子放下；也可以按 1/2/3 或 A/B/C。"
            "走错了可以撤销，卡住了在“更多”里要提示，或点“结束本局”。"
            f"{record}",
            "playful", generated=True,
        )

    def instructions(self, data):
        difficulty = self._difficulty(data) if isinstance(data, dict) else DEFAULT_DIFFICULTY
        name = difficulty_name(difficulty)
        discs = discs_for(difficulty)
        min_moves = min_moves_for_discs(discs)
        return (
            "汉诺塔是单人经典益智游戏：三根柱子编号为 0=A 柱、1=B 柱、2=C 柱，"
            "N 个大小不同的圆盘初始全部按大在下、小在上叠在 A 柱（pegs[0] 从底到顶为 [N,...,1]），"
            "目标是把整座塔原样搬到 C 柱（pegs[2] 为 [N,...,1]，另外两柱为空）。"
            "每一步只能拿起源柱最上面的一个圆盘，放到空柱或柱顶圆盘更大的柱子上；"
            "不能同柱移动、不能从空柱拿盘、不能把大盘放到小盘上、也不能越过其他圆盘。"
            "三档难度：easy 轻松 3 盘（最少 7 步）、classic 经典 4 盘（默认，最少 15 步）、"
            "expert 挑战 5 盘（最少 31 步）；最少步数恒为 2^N-1，当前档为"
            f"「{name}」{discs} 盘（最少 {min_moves} 步）。本游戏没有任何随机性。"
            "网页只通过 api.move 提交 JSON：{\"action\":\"move\",\"from\":0,\"to\":2}，"
            "也接受省略 action 的顶层 {\"from\":0,\"to\":2}；from/to 必须是 0、1、2 的普通整数。"
            "{\"action\":\"undo\"} 撤销上一步（最多保留最近 200 步的快照）；"
            "{\"action\":\"reset\"} 重置当前难度到初始盘面；"
            "{\"action\":\"level\",\"value\":\"easy\"|\"classic\"|\"expert\"} 切换难度。"
            "只接受上述 action 字段：额外字段、与 action 冲突的字段、未知动作、缺失字段、"
            "布尔/浮点/字符串/容器类型的 from/to、越界柱号、坏 JSON、重复键、超长输入都会返回说明，"
            "不改变任何状态。另需注意：同柱、空源、大压小等虽然格式合法，也是非法移动，"
            "同样不改盘面、不计步、不启动计时。"
            "难度只在 ready 阶段（还没有成功移动过，status 为 ready 且 started_at 为空）可切换："
            "切换会按目标难度重新摆好初始圆盘，不累加步数、不开始计时、保留各档最佳；"
            "同档切换只返回说明不改盘面；第一次合法移动后锁定难度，此后的 level 操作只返回说明、不改任何字段。"
            "undo 历史把 pegs 和步数恢复到上一步之前并清掉提示；撤销不会让计时倒退或停止，"
            "也不会解除难度锁定——即使撤销回到 0 步、盘面回到初始状态，status 仍是 playing、started_at 仍在、"
            "仍需 reset 才能重新选难度。没有可撤销步骤、已过关或已结束时 undo 被拒绝且不改状态。"
            "reset 只在未结束的 ready/playing 轮次允许：圆盘、步数、撤销历史、提示、计时全部清零并回到 ready，"
            "保留各档最佳成绩，也重新开放难度切换；已结束（won/stopped）后请用“再来一局”。"
            "计时：started_at 在第一次合法移动时取自服务端时钟（float 秒），status 变为 playing；"
            "elapsed 为 started_at 到当前时刻（或 ended_at / 暂停时刻）的整数秒。"
            "暂停时 on_pause 记录 paused_at 冻结计时，恢复时 on_resume 把暂停时长顺延到 started_at 并清除 paused_at；"
            "重复、乱序、早于开始时刻、非法的暂停/恢复通知都安全无害，缺 paused_at 的旧数据照常计算。"
            "过关或主动结束后计时冻结。"
            "完成检测：C 柱恰好是完整的 N 个盘且 A、B 两柱为空，即 finished=true、outcome=\"puzzle_win\"；"
            "在“更多”里结束本局 outcome=\"stopped\"，不写任何纪录；过关后结束本局仍保留 puzzle_win。"
            "最佳纪录：每个难度分别保存 best_moves（最少步数，整数，至少 2^N-1、至多 100000）与 "
            "best_time（最快用时，整数秒 1–86400），未创造纪录时为 None。只有过关才可能刷新纪录："
            "步数严格小于旧值（或首次）才更新 best_moves；用时取 max(1, elapsed)，严格小于旧值（或首次）才更新 best_time；"
            "平局、变慢或变多都不覆盖旧值。过关时 public 的 new_best / new_best_moves / new_best_time 与 "
            "last_event 会标明刷新情况。提示、非法/非法移动、undo、reset、未过关和主动结束（stopped）都不改最佳纪录。"
            "“再来一局”restart 只从 previous_view 读取白名单字段：合法 difficulty（普通字符串 easy/classic/expert，"
            "否则回退 classic）以及每档最佳纪录（优先 difficulties 列表每项的 best_moves/best_time，其次读 "
            "best_moves_all 与 best_times 映射，再其次读上一局当前档的标量 best_moves / best_time）；"
            "所有值必须是各自难度范围内、非 bool 的普通整数，非法项按无成绩处理；盘面、历史、步数、状态、提示等其它字段一律不信任。"
            "hint 使用 BFS 精确求最短距离（N≤5 时状态数 3^N≤243，全状态可达）：先算出从当前局面到目标的最短步数 D，"
            "再在所有合法移动中选一个走完后距离正好变成 D-1 的步，因此给出的永远是当前最优路径上的合法一步，"
            "不会给出错误或绕路的建议；若有多条同样最优的步，按 hint_count 轮换。hint 不改盘面、不计步、"
            "不启动计时、不锁定难度、不改成绩，只写入 public.hint（from/to/from_name/to_name/disc/kind/text）、"
            "递增 hint_count 并记一条 hint 事件；下一次合法移动、undo、reset 或 level 会清空提示。"
            "已过关或已结束时 hint 只返回说明不改状态。"
            "public 显式白名单：discs、difficulty、difficulty_name、difficulties（每档 id/name/discs/best_moves/best_time）、"
            "pegs（3 个数组，从底到顶的盘号）、peg_names、moves、min_moves、elapsed、started_at、"
            "status（ready/playing/won/stopped）、finished、outcome、best_moves、best_time、best_moves_all、best_times、"
            "hint、undo_available、last_move、last_event（seq/type 及本次动作的安全字段）、"
            "progress（C 柱上的圆盘数）、settled（已在 C 柱底部就位的圆盘数）、"
            "new_best、new_best_moves、new_best_time。"
            "内部撤销历史 history、hint_count、event_seq、paused_at、ended_at、BFS 距离表与求解路径绝不出现在 public 中。"
        )

    def describe_action(self, data, text):
        command = parse_command(text)
        if command is None:
            return "尝试执行无效的汉诺塔操作（已忽略）"
        kind, value = command
        state = data if isinstance(data, dict) else {}
        status = state.get("status") if state.get("status") in STATUSES else "ready"
        moves = state.get("moves")
        moves = moves if type(moves) is int and moves >= 0 else 0
        difficulty = self._difficulty(state)
        discs = DIFFICULTIES[difficulty]["discs"]
        locked = moves > 0 or state.get("started_at") is not None or status != "ready"
        if kind == "level":
            label = f"「{difficulty_name(value)}」{discs_for(value)} 盘"
            if locked:
                return "尝试在难度锁定后切换难度（没有生效）"
            if difficulty == value:
                return f"确认继续使用{label}难度（盘面没有变化）"
            return f"切换到{label}难度"
        if kind == "undo":
            if status in ("won", "stopped"):
                return "尝试在结束后撤销（没有生效）"
            history = state.get("history")
            if not isinstance(history, list) or not history:
                return "尝试撤销（没有可撤销的步骤）"
            return "撤销上一步"
        if kind == "reset":
            if status in ("won", "stopped"):
                return "尝试在结束后重置（没有生效）"
            return "重置当前难度（回到初始盘面）"
        source, target = value
        if source == target:
            return f"尝试把圆盘移到同一根 {PEG_NAMES[source]} 柱（没有生效）"
        raw_pegs = state.get("pegs")
        if not _pegs_ok(raw_pegs, discs):
            return f"尝试把圆盘{_route(source, target)}"
        if status in ("won", "stopped"):
            return "尝试在结束后移动圆盘（没有生效）"
        if not raw_pegs[source]:
            return f"尝试从空的 {PEG_NAMES[source]} 柱移动圆盘（没有生效）"
        disc = raw_pegs[source][-1]
        if raw_pegs[target] and raw_pegs[target][-1] < disc:
            return (
                f"尝试把 {disc} 号盘{_route(source, target)}（大压小，没有生效）"
            )
        return f"把 {disc} 号盘{_route(source, target)}"

    def scene_details(self, view):
        if not isinstance(view, dict):
            return None
        difficulty = resolve_difficulty(view.get("difficulty"))
        discs = DIFFICULTIES[difficulty]["discs"]
        min_moves = min_moves_for_discs(discs)
        pegs = _view_pegs(view.get("pegs"), discs)
        progress_count = _goal_count(pegs)
        settled = _settled_count(pegs, discs)
        moves = max(0, self._view_int(view, "moves", 0))
        elapsed = max(0, self._view_int(view, "elapsed", 0))
        status = view.get("status") if view.get("status") in STATUSES else "unknown"
        outcome = view.get("outcome") if isinstance(view.get("outcome"), str) else ""
        event = view.get("last_event") if isinstance(view.get("last_event"), dict) else {}
        # A hint has its own field below; do not repeat it as the last action.
        last_action = "" if event.get("type") == "hint" else self._event_summary(event)

        best_moves, best_times = _previous_records(view)
        top_moves = view.get("best_moves")
        if _valid_best_moves(top_moves, difficulty):
            best_moves[difficulty] = top_moves
        top_time = view.get("best_time")
        if _valid_best_time(top_time):
            best_times[difficulty] = top_time
        best_moves_value = best_moves[difficulty]
        best_time_value = best_times[difficulty]
        new_best_moves = status == "won" and view.get("new_best_moves") is True and best_moves_value is not None
        new_best_time = status == "won" and view.get("new_best_time") is True and best_time_value is not None
        new_best = status == "won" and (new_best_moves or new_best_time or view.get("new_best") is True)

        hint = _hint_view(view.get("hint"))
        hint_text = hint["text"] if hint else ""

        name = difficulty_name(difficulty)
        head = f"汉诺塔（「{name}」{discs} 盘，最少 {min_moves} 步）"
        if status == "won":
            summary = f"{head}：挑战完成！全部圆盘搬到 C 柱，用时 {elapsed} 秒、{moves} 步。"
            if new_best_moves or new_best_time:
                fresh = []
                if new_best_moves:
                    fresh.append(f"最佳步数 {best_moves_value} 步")
                if new_best_time:
                    fresh.append(f"最佳用时 {best_time_value} 秒")
                summary += f"刷新了「{name}」{'、'.join(fresh)}。"
            elif best_moves_value is not None or best_time_value is not None:
                current = []
                if best_moves_value is not None:
                    current.append(f"最佳步数 {best_moves_value} 步")
                if best_time_value is not None:
                    current.append(f"最佳用时 {best_time_value} 秒")
                summary += f"「{name}」{'、'.join(current)}未刷新。"
        elif status == "stopped":
            summary = (
                f"{head}：已主动结束本局，C 柱已有 {progress_count}/{discs} 个圆盘"
                f"（底部就位 {settled} 个），用时 {elapsed} 秒、已走 {moves} 步。"
            )
        elif status == "ready":
            summary = f"{head}：尚未开始计时，C 柱已有 {progress_count}/{discs} 个圆盘，已走 {moves} 步。"
        else:
            summary = (
                f"{head}：C 柱已有 {progress_count}/{discs} 个圆盘（底部就位 {settled} 个），"
                f"已走 {moves} 步、用时 {elapsed} 秒。"
            )
        if status in ("ready", "playing") and last_action:
            summary += f"最近动作：{last_action}。"
        if hint_text and status in ("ready", "playing"):
            summary += f"提示：{hint_text}"
        return {
            "game": "汉诺塔",
            "summary": summary,
            "progress": f"{progress_count}/{discs}",
            "progress_count": progress_count,
            "settled": settled,
            "discs": discs,
            "difficulty": difficulty,
            "difficulty_name": name,
            "moves": moves,
            "min_moves": min_moves,
            "elapsed": elapsed,
            "status": status,
            "outcome": outcome,
            "best_moves": best_moves_value,
            "best_time": best_time_value,
            "new_best": new_best,
            "new_best_moves": new_best_moves,
            "new_best_time": new_best_time,
            "last_action": last_action,
            "hint": hint_text,
        }

    @staticmethod
    def _event_summary(event):
        if not isinstance(event, dict):
            return ""
        kind = event.get("type")
        source = _parse_peg(event.get("from"))
        target = _parse_peg(event.get("to"))
        disc = event.get("disc") if type(event.get("disc")) is int else None
        if kind == "start":
            return "尚未开始"
        if kind == "move" and disc is not None and source is not None and target is not None:
            return f"把 {disc} 号盘{_route(source, target)}"
        if kind == "undo":
            if disc is not None and source is not None and target is not None:
                return f"撤销上一步，把 {disc} 号盘{_route(source, target, '移回')}"
            return "撤销上一步"
        if kind == "reset":
            return "重置当前难度（回到初始盘面）"
        if kind == "level":
            level = event.get("difficulty")
            if type(level) is str and level in DIFFICULTIES:
                return f"切换到「{difficulty_name(level)}」{DIFFICULTIES[level]['discs']} 盘难度"
            return "切换难度"
        if kind == "hint" and disc is not None and source is not None and target is not None:
            return f"提示把 {disc} 号盘{_route(source, target)}"
        if kind == "win":
            if disc is not None and source is not None and target is not None:
                return (
                    f"最后一手把 {disc} 号盘{_route(source, target)}，"
                    "全部圆盘到达 C 柱，挑战完成"
                )
            return "全部圆盘到达 C 柱，挑战完成"
        if kind == "stopped":
            return "主动结束了本局"
        return ""

    # ----------------------------------------------------------------- helpers
    def _difficulty(self, data):
        """Resolve the stored level id; unknown/missing values mean classic."""
        if not isinstance(data, dict):
            return DEFAULT_DIFFICULTY
        value = data.get("difficulty")
        if type(value) is str and value in DIFFICULTIES:
            return value
        return DEFAULT_DIFFICULTY

    def _elapsed(self, data):
        if not isinstance(data, dict):
            return 0
        started_at = data.get("started_at")
        if not _is_timestamp(started_at):
            return 0
        paused_at = data.get("paused_at")
        ended_at = data.get("ended_at")
        if _is_timestamp(paused_at) and float(paused_at) >= float(started_at):
            # A live pause marker is the cutoff: elapsed stays frozen while the
            # room is paused and even if the round ends before a resume arrives.
            cutoff = paused_at
        elif _is_timestamp(ended_at):
            cutoff = ended_at
        elif data.get("status") in ("won", "stopped"):
            cutoff = started_at
        else:
            cutoff = self._clock()
        try:
            return max(0, int(float(cutoff) - float(started_at)))
        except (TypeError, ValueError, OverflowError):
            return 0

    @staticmethod
    def _outcome(status):
        return {"won": "puzzle_win", "stopped": "stopped"}.get(status, "")

    @staticmethod
    def _event_seq(data):
        current = data.get("event_seq")
        return current if type(current) is int and current >= 0 else 0

    @staticmethod
    def _next_seq(data):
        seq = HanoiGame._event_seq(data) + 1
        data["event_seq"] = seq
        return seq

    def _data_ok(self, data):
        """Structural check of the private state; never raises on junk input."""
        if not isinstance(data, dict):
            return False
        raw_difficulty = data.get("difficulty")
        if raw_difficulty is not None and (
            type(raw_difficulty) is not str or raw_difficulty not in DIFFICULTIES
        ):
            return False
        difficulty = raw_difficulty if raw_difficulty is not None else DEFAULT_DIFFICULTY
        discs = DIFFICULTIES[difficulty]["discs"]
        stored_discs = data.get("discs")
        if stored_discs is not None and (type(stored_discs) is not int or stored_discs != discs):
            return False
        if not _pegs_ok(data.get("pegs"), discs):
            return False
        status = data.get("status")
        if status is not None and status not in STATUSES:
            return False
        moves = data.get("moves")
        if moves is not None and (type(moves) is not int or moves < 0):
            return False
        for key in ("started_at", "ended_at", "paused_at"):
            value = data.get(key)
            if value is not None and not _is_timestamp(value):
                return False
        history = data.get("history")
        if history is not None:
            if not isinstance(history, list) or len(history) > UNDO_LIMIT:
                return False
            for entry in history:
                if not _history_entry_ok(entry, discs):
                    return False
        return True

    @staticmethod
    def _view_int(view, key, default):
        value = view.get(key)
        if type(value) is int:
            return value
        if isinstance(value, float) and math.isfinite(value) and value.is_integer():
            return int(value)
        return default
