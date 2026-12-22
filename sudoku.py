"""Classic Sudoku with three grid sizes, a fixed unique-solution bank and best times.

Three difficulty tiers share one rule set but use different grids and boxes::

    easy     轻松   4×4  2×2 boxes  11–12 givens   (5–4 empty cells)
    classic  经典   6×6  2×3 boxes  16 givens      (default, 20 empty cells)
    expert   挑战   9×9  3×3 boxes  25 givens      (56 empty cells)

Puzzles come from a small curated bank embedded below (8 / 10 / 12 puzzles).  A
puzzle is picked with the room's ``rng`` and never generated on demand, so a new
round costs microseconds; the most recent one or two puzzles of a tier are
skipped so consecutive rounds differ.  The bank is re-validated at import time:
every entry has a complete valid solution, the puzzle agrees with it, and an
independent bitmask solver counts exactly one solution.  ``data["puzzle"]``,
``data["solution"]`` and ``data["board"]`` are flat row-major integer lists
(``0`` = empty) of length ``size * size``; ``data["given"]`` is the matching
boolean mask.  Only :meth:`SudokuGame.public` crosses the client boundary and
it never contains ``solution``, history or solver output.

Web moves are tiny JSON objects with a strict allowlist::

    {"action": "set", "row": 2, "col": 4, "value": 5}   # also plain {row,col,value}
    {"action": "erase", "row": 2, "col": 4}
    {"action": "undo"} | {"action": "reset"}
    {"action": "level", "value": "easy" | "classic" | "expert"}

``"type"`` or ``"op"`` may replace ``"action"``.  ``row``/``col`` are 0-based
plain integers; ``value`` is a plain integer in ``1..size``.  Booleans, floats,
numeric strings, extra/missing fields, duplicate keys, NaN/Infinity, malformed
JSON and unknown actions are all ignored without touching rule state or
consuming randomness.  ``describe_action`` yields readable facts for the shared
conversation and never reveals a correct value on a wrong attempt.

Rules chosen here (and covered by ``tests/test_sudoku.py``)
------------------------------------------------------------
* Givens are immutable and ``erase`` only clears non-given cells.
* ``set`` refuses values that clash with the same digit in the row, column or
  box.  A refused clash is a true no-op: no board change, no counter, no undo
  entry, no timer start.  Setting a cell to the value it already holds is an
  idempotent no-op.
* A non-clashing value that simply is not the solution is **accepted**: the
  player's board keeps it, ``attempts`` and ``mistakes`` both increase, the
  cell is listed in ``wrong`` and the UI paints it as a wrong entry.  It can be
  overwritten, erased or undone; messages never spell out the correct digit.
  Only a completely filled ``board == solution`` wins (``puzzle_win``).
* ``undo`` walks a bounded history (last 100 accepted set/erase actions);
  ``reset`` returns to the same initial puzzle in ``ready`` state (timer
  cleared, counters/history/hint cleared, difficulty unlocked again) while
  every tier's best time survives.
* ``level`` is honoured only while the round is still ``ready`` (no accepted
  set yet): it swaps to a fresh puzzle of the target tier, keeps all best
  times, does not start the clock and does not count a move.  The first
  accepted ``set`` locks the tier for the rest of the round.
* The clock starts on the first accepted ``set`` (hints, refused input and
  difficulty switches do not start it).  ``on_pause`` freezes it and
  ``on_resume`` excludes the paused span, so pausing never eats time and never
  drops the board.  ``elapsed`` is whole seconds (floored).
* ``hint`` picks an empty cell (or, when the board is full but wrong, a wrong
  cell), reveals its correct digit from the solution and rotates through the
  candidates on repeated calls.  It never edits the board or changes the
  clock, attempts or mistakes.  The next state-changing action clears it.
  The shared "更多 → 提示" menu is the only caller of :meth:`hint`.
* A win records the tier's best time: elapsed seconds clamped to the inclusive
  range 1..86400; only a strictly faster (or first) win updates the record and
  raises ``new_best``.  ``concede`` freezes the round as ``stopped`` and never
  writes a record.
* "再来一局" (``restart``) trusts exactly two already-public fields from
  ``previous_view``: a plain, whitelisted ``difficulty`` id (otherwise the
  default ``classic``) and a ``best_times`` mapping whose values are plain,
  non-boolean integers in 1..86400 (all other keys and values are dropped).
  Everything else in the old view is ignored on purpose.
"""

import json
import math
import time

from .game_api import PUZZLE_GAMES, Game, Turn

# --------------------------------------------------------------------------- #
# Difficulty table
# --------------------------------------------------------------------------- #

DIFFICULTIES = {
    "easy": {
        "id": "easy", "name": "轻松", "size": 4, "box_rows": 2, "box_cols": 2,
        "box_label": "2×2 宫", "clue_range": (11, 12),
    },
    "classic": {
        "id": "classic", "name": "经典", "size": 6, "box_rows": 2, "box_cols": 3,
        "box_label": "2 行 × 3 列宫", "clue_range": (16, 16),
    },
    "expert": {
        "id": "expert", "name": "挑战", "size": 9, "box_rows": 3, "box_cols": 3,
        "box_label": "3×3 宫", "clue_range": (25, 25),
    },
}
DIFFICULTY_ORDER = ("easy", "classic", "expert")
DIFFICULTY_IDS = DIFFICULTY_ORDER
DEFAULT_DIFFICULTY = "classic"

STATUSES = ("ready", "playing", "finished", "stopped")
TERMINAL_STATUSES = ("finished", "stopped")
EVENT_TYPES = ("start", "set", "erase", "undo", "reset", "level", "hint", "win", "stopped")

MIN_BEST_TIME = 1
MAX_BEST_TIME = 24 * 60 * 60
MAX_HISTORY = 100
MAX_PAYLOAD = 400

ACTION_FIELDS = ("action", "type", "op")
ACTION_SET = "set"
ACTION_ERASE = "erase"
ACTION_UNDO = "undo"
ACTION_RESET = "reset"
ACTION_LEVEL = "level"

SET_KEYS = frozenset((*ACTION_FIELDS, "row", "col", "value"))
ERASE_KEYS = frozenset((*ACTION_FIELDS, "row", "col"))
LEVEL_KEYS = frozenset((*ACTION_FIELDS, "value"))

# --------------------------------------------------------------------------- #
# Curated puzzle bank (puzzle, solution).  0 / "." means an empty cell.
# Every entry was checked offline and is re-checked at import by validate_bank.
# The trailing notes are offline difficulty gauges: "singles" = solvable with
# naked singles alone, "hidden" = also solvable with hidden singles.
# --------------------------------------------------------------------------- #

EASY_BANK = (
    ("2314002332401402", "2314412332411432"),  # 12 clues, singles=1, hidden=1
    ("2104040143120043", "2134342143121243"),  # 11 clues, singles=1, hidden=1
    ("2301003231244203", "2341143231244213"),  # 12 clues, singles=1, hidden=1
    ("2314413000203240", "2314413214233241"),  # 11 clues, singles=1, hidden=1
    ("3024243102034012", "3124243112434312"),  # 12 clues, singles=1, hidden=1
    ("0030310213244210", "2431314213244213"),  # 11 clues, singles=1, hidden=1
    ("3102403023041423", "3142423123141423"),  # 12 clues, singles=1, hidden=1
    ("2134340003201043", "2134341243211243"),  # 11 clues, singles=1, hidden=1
)

CLASSIC_BANK = (
    ("302000560023020004000215203040601000", "312456564123125364436215253641641532"),  # 16 clues
    ("010050265010054230020540006000530000", "413652265413654231321546146325532164"),  # 16 clues
    ("264100003402400621010000500010021000", "264135153462435621612354546213321546"),  # 16 clues
    ("320615060420050004030060000040640200", "324615165423256134431562512346643251"),  # 16 clues
    ("000003600504500002201400024360360200", "452613613524546132231456124365365241"),  # 16 clues
    ("360000004031506300413000040063005040", "361425254631526314413256142563635142"),  # 16 clues
    ("300510105034601000430100003060540000", "364512125634651243432156213465546321"),  # 16 clues
    ("004610002453003060420031005000600005", "354612162453513264426531235146641325"),  # 16 clues
    ("040615000030624003005040030504050060", "243615561432624153315246136524452361"),  # 16 clues
    ("001000356100120346004000002401000650", "241563356124125346634215562431413652"),  # 16 clues
)

EXPERT_BANK = (
    ("006000073500001002709050000010240000000106200000075400804000009000400007000307000", "186924573543781962729653184318249756457136298692875431874562319935418627261397845"),  # 25 clues, needs > hidden singles
    ("100070680000000002000302007500800000906043000082000006009004000670120900000000300", "125479683397586142468312597534867219916243875782951436859634721673128954241795368"),  # 25 clues
    ("307800500000409000900036000170008020000020004000500073000000016205000040680000000", "347812569861459237952736481179348625538627194426591873794285316215963748683174952"),  # 25 clues, needs > hidden singles
    ("054000200006000010003001908008900003700102006000060009000293000009070040000000300", "154689237986327514273451968618945723795132486432768159841293675329576841567814392"),  # 25 clues
    ("000009100609000530140003002400980000000004700300020006000001009000002000026500800", "235479168679218534148653972457986321862134795391725486784361259513892647926547813"),  # 25 clues
    ("610200500000000908009000000100980000000630041080400300300070000001005003095000060", "618293574427516938539748612143982756952637841786451329364179285271865493895324167"),  # 25 clues
    ("000008354000000000390024000728090000530000070000003080900030407000000000240500100", "672918354481356792395724816728195643534682971169473285956831427813247569247569138"),  # 25 clues
    ("000000050000006170091053000540090000000008900270000805807000310000012008030000000", "762189453385426179491753286548297631613548927279631845827965314954312768136874592"),  # 25 clues
    ("900000021200000700075040090000080040000000659003070000006430000700206000100950000", "948763521261895734375142896629581347817324659453679218596438172734216985182957463"),  # 25 clues
    ("100000540060700000904013680000040090000005061270000000000070914000009000000500030", "127968543368754129954213687586147392493825761271396458835672914612439875749581236"),  # 25 clues
    ("000560020040000006000100000050300000000020500130408070470000100020000650065030800", "318569724542873916697142385259317468784926531136458279473685192821794653965231847"),  # 25 clues
    ("304500000052067000009002100200050000000406008000001030006000079000800050027000300", "364518792152967843879342165238759614791436528645281937586123479913874256427695381"),  # 25 clues, needs > hidden singles
)

_BANK_SOURCES = {"easy": EASY_BANK, "classic": CLASSIC_BANK, "expert": EXPERT_BANK}


# --------------------------------------------------------------------------- #
# Puzzle helpers / independent solver (also used by validate_bank)
# --------------------------------------------------------------------------- #

def _spec(difficulty):
    """Return the spec for a known difficulty id, else raise ``ValueError``."""
    if type(difficulty) is not str or difficulty not in DIFFICULTIES:
        raise ValueError("unknown difficulty")
    return DIFFICULTIES[difficulty]


def _box_index(row, col, size, box_rows, box_cols):
    """Box number of a cell; ``box_cols`` boxes fit on each box row."""
    return (row // box_rows) * (size // box_cols) + col // box_cols


def _decode_grid(text):
    values = []
    for ch in text.strip():
        if ch in "0.":
            values.append(0)
        elif "1" <= ch <= "9":
            values.append(int(ch))
        else:
            raise ValueError("bad puzzle digit")
    return tuple(values)


def _grid_values(grid, total):
    """Accept a compact string or a flat sequence and return plain ints."""
    if isinstance(grid, str):
        values = list(_decode_grid(grid))
    elif isinstance(grid, (list, tuple)):
        values = list(grid)
    else:
        raise ValueError("grid must be a string or a flat sequence")
    if len(values) != total:
        raise ValueError("grid has the wrong length")
    for value in values:
        if type(value) is not int or value < 0 or value > 9:
            raise ValueError("grid values must be plain integers")
    return values


def _build_bank():
    bank = {}
    for difficulty in DIFFICULTY_ORDER:
        spec = DIFFICULTIES[difficulty]
        total = spec["size"] * spec["size"]
        entries = []
        for index, (puzzle_text, solution_text) in enumerate(_BANK_SOURCES[difficulty], 1):
            puzzle = _decode_grid(puzzle_text)
            solution = _decode_grid(solution_text)
            if len(puzzle) != total or len(solution) != total:
                raise ValueError(f"bank entry {difficulty}-{index:02d} has the wrong length")
            if any(value > spec["size"] for value in puzzle + solution):
                raise ValueError(f"bank entry {difficulty}-{index:02d} has an out-of-range digit")
            entries.append({
                "id": f"{difficulty}-{index:02d}",
                "difficulty": difficulty,
                "puzzle": puzzle,
                "solution": solution,
                "clues": sum(1 for value in puzzle if value),
            })
        bank[difficulty] = tuple(entries)
    return bank


PUZZLE_BANK = _build_bank()
CLUE_RANGE = {
    difficulty: (min(item["clues"] for item in PUZZLE_BANK[difficulty]),
                 max(item["clues"] for item in PUZZLE_BANK[difficulty]))
    for difficulty in DIFFICULTY_ORDER
}


def count_solutions(puzzle, difficulty=DEFAULT_DIFFICULTY, limit=2):
    """Count solutions of *puzzle* up to *limit* with an MRV bitmask solver.

    Returns an int in ``0..limit``.  ``limit=2`` is the uniqueness test: the
    result is 1 only when exactly one completion exists.  Raises ``ValueError``
    for an unknown difficulty, a wrong grid length or out-of-range digits.
    """
    spec = _spec(difficulty)
    size, box_rows, box_cols = spec["size"], spec["box_rows"], spec["box_cols"]
    total = size * size
    values = _grid_values(puzzle, total)
    if any(value > size for value in values):
        raise ValueError("grid value out of range")
    if type(limit) is not int or limit < 1:
        limit = 2
    full = (1 << (size + 1)) - 2
    rows = [0] * size
    cols = [0] * size
    boxes = [0] * size
    for index, value in enumerate(values):
        if not value:
            continue
        row, col = divmod(index, size)
        box = _box_index(row, col, size, box_rows, box_cols)
        bit = 1 << value
        if rows[row] & bit or cols[col] & bit or boxes[box] & bit:
            return 0
        rows[row] |= bit
        cols[col] |= bit
        boxes[box] |= bit

    def search():
        best = -1
        best_mask = 0
        best_count = size + 1
        for index, value in enumerate(values):
            if value:
                continue
            row, col = divmod(index, size)
            box = _box_index(row, col, size, box_rows, box_cols)
            avail = full & ~(rows[row] | cols[col] | boxes[box])
            count = avail.bit_count()
            if count == 0:
                return 0
            if count < best_count:
                best_count = count
                best = index
                best_mask = avail
                if count == 1:
                    break
        if best < 0:
            return 1
        row, col = divmod(best, size)
        box = _box_index(row, col, size, box_rows, box_cols)
        found = 0
        mask = best_mask
        while mask:
            bit = mask & -mask
            mask -= bit
            values[best] = bit.bit_length() - 1
            rows[row] |= bit
            cols[col] |= bit
            boxes[box] |= bit
            found += search()
            values[best] = 0
            rows[row] ^= bit
            cols[col] ^= bit
            boxes[box] ^= bit
            if found >= limit:
                return limit
        return found

    return search()


def solve_puzzle(puzzle, difficulty=DEFAULT_DIFFICULTY):
    """Return one flat solution list for *puzzle*, or ``None`` when unsolvable."""
    spec = _spec(difficulty)
    size, box_rows, box_cols = spec["size"], spec["box_rows"], spec["box_cols"]
    total = size * size
    values = _grid_values(puzzle, total)
    if any(value > size for value in values):
        raise ValueError("grid value out of range")
    full = (1 << (size + 1)) - 2
    rows = [0] * size
    cols = [0] * size
    boxes = [0] * size
    for index, value in enumerate(values):
        if not value:
            continue
        row, col = divmod(index, size)
        box = _box_index(row, col, size, box_rows, box_cols)
        bit = 1 << value
        if rows[row] & bit or cols[col] & bit or boxes[box] & bit:
            return None
        rows[row] |= bit
        cols[col] |= bit
        boxes[box] |= bit

    def search():
        best = -1
        best_mask = 0
        best_count = size + 1
        for index, value in enumerate(values):
            if value:
                continue
            row, col = divmod(index, size)
            box = _box_index(row, col, size, box_rows, box_cols)
            avail = full & ~(rows[row] | cols[col] | boxes[box])
            count = avail.bit_count()
            if count == 0:
                return False
            if count < best_count:
                best_count = count
                best = index
                best_mask = avail
                if count == 1:
                    break
        if best < 0:
            return True
        row, col = divmod(best, size)
        box = _box_index(row, col, size, box_rows, box_cols)
        mask = best_mask
        while mask:
            bit = mask & -mask
            mask -= bit
            values[best] = bit.bit_length() - 1
            rows[row] |= bit
            cols[col] |= bit
            boxes[box] |= bit
            if search():
                return True
            values[best] = 0
            rows[row] ^= bit
            cols[col] ^= bit
            boxes[box] ^= bit
        return False

    return values if search() else None


def _valid_complete(values, size, box_rows, box_cols):
    """True when *values* is a finished, rule-abiding Sudoku grid."""
    if not isinstance(values, (list, tuple)) or len(values) != size * size:
        return False
    target = set(range(1, size + 1))
    if any(type(value) is not int or value not in target for value in values):
        return False
    for row in range(size):
        if set(values[row * size:(row + 1) * size]) != target:
            return False
    for col in range(size):
        if {values[row * size + col] for row in range(size)} != target:
            return False
    for box_row in range(0, size, box_rows):
        for box_col in range(0, size, box_cols):
            box = {values[(box_row + dr) * size + box_col + dc]
                   for dr in range(box_rows) for dc in range(box_cols)}
            if box != target:
                return False
    return True


def validate_bank():
    """Re-verify every embedded puzzle; raise ``ValueError`` on any problem.

    Checks clue counts, puzzle/solution agreement, a complete valid solution and
    exactly one solution (``count_solutions(..., limit=2) == 1``) which must
    equal the stored solution.  Returns ``True``; called at import and by tests.
    """
    for difficulty in DIFFICULTY_ORDER:
        spec = DIFFICULTIES[difficulty]
        size, box_rows, box_cols = spec["size"], spec["box_rows"], spec["box_cols"]
        low, high = spec["clue_range"]
        entries = PUZZLE_BANK[difficulty]
        if len(entries) < 2:
            raise ValueError(f"{difficulty}: puzzle bank needs at least two entries")
        if len({entry["id"] for entry in entries}) != len(entries):
            raise ValueError(f"{difficulty}: duplicate puzzle ids")
        for entry in entries:
            puzzle = list(entry["puzzle"])
            solution = list(entry["solution"])
            clues = sum(1 for value in puzzle if value)
            if not low <= clues <= high:
                raise ValueError(f"{entry['id']}: clue count {clues} outside {low}..{high}")
            if not _valid_complete(solution, size, box_rows, box_cols):
                raise ValueError(f"{entry['id']}: stored solution is not a valid grid")
            if any(value and value != solution[index] for index, value in enumerate(puzzle)):
                raise ValueError(f"{entry['id']}: a given disagrees with the solution")
            if count_solutions(puzzle, difficulty, 2) != 1:
                raise ValueError(f"{entry['id']}: puzzle does not have a unique solution")
            if solve_puzzle(puzzle, difficulty) != solution:
                raise ValueError(f"{entry['id']}: solver result differs from the stored solution")
            entry["clues"] = clues
    return True


# --------------------------------------------------------------------------- #
# Small validation helpers
# --------------------------------------------------------------------------- #

def _now():
    return time.time()


def _is_timestamp(value):
    """A non-boolean epoch-seconds number; float values must be finite.

    Python ints are arbitrary precision, so a corrupt save holding ``10**400``
    is still a (weird) timestamp rather than blowing up ``math.isfinite`` with
    ``OverflowError``.  Arithmetic on timestamps goes through :func:`_span`
    and never coerces huge ints to float.
    """
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    return False


def _span(later, earlier):
    """Return ``later - earlier`` clamped at zero, tolerating huge ints.

    Direct comparisons work for int/float of any magnitude in Python, but a
    subtraction that mixes a huge int with a float raises ``OverflowError``;
    corrupt timestamps must never crash a view or a move.
    """
    try:
        if later <= earlier:
            return 0
        difference = later - earlier
    except (TypeError, ValueError, OverflowError):
        return 0
    if isinstance(difference, float) and not math.isfinite(difference):
        return 0
    return difference


def _valid_best_time(value):
    """A recorded best time is a plain (non-bool) integer in range."""
    return type(value) is int and MIN_BEST_TIME <= value <= MAX_BEST_TIME


def _normalize_best_times(raw):
    """Copy only valid per-tier records into a complete three-key mapping."""
    result = {difficulty: None for difficulty in DIFFICULTY_ORDER}
    if isinstance(raw, dict):
        for difficulty in DIFFICULTY_ORDER:
            value = raw.get(difficulty)
            if _valid_best_time(value):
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


def _previous_best_times(previous_view):
    """Read only the whitelisted ``best_times`` mapping from a prior view."""
    if not isinstance(previous_view, dict):
        return _normalize_best_times(None)
    return _normalize_best_times(previous_view.get("best_times"))


def resolve_difficulty(value):
    """Return a known difficulty id; missing or unknown values mean classic."""
    if type(value) is not str or value not in DIFFICULTIES:
        return DEFAULT_DIFFICULTY
    return value


def difficulty_name(difficulty=DEFAULT_DIFFICULTY):
    return DIFFICULTIES[resolve_difficulty(difficulty)]["name"]


def _fmt_time(seconds):
    """Human readable duration for conversation facts (``MM:SS`` / ``H:MM:SS``)."""
    total = max(0, int(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _reject_constant(_text):
    raise ValueError("non-finite JSON constant")


def _strict_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _load_payload(text):
    """Decode a JSON string (or already-decoded dict) into a plain dict."""
    if isinstance(text, dict):
        return text
    if not isinstance(text, str):
        return None
    raw = text.strip()
    if not raw or len(raw) > MAX_PAYLOAD:
        return None
    try:
        payload = json.loads(raw, object_pairs_hook=_strict_pairs, parse_constant=_reject_constant)
    except (ValueError, TypeError, RecursionError):
        return None
    return payload if isinstance(payload, dict) else None


def parse_payload(text):
    """Strictly parse one move payload into a tuple, or ``None`` when invalid.

    Shapes (``type`` / ``op`` may replace ``action``; at most one action field)::

        ("set", row, col, value)      {"action":"set","row":..,"col":..,"value":..}
                                      or the plain top-level {"row":..,"col":..,"value":..}
        ("erase", row, col)           {"action":"erase","row":..,"col":..}
        ("undo",)                     {"action":"undo"}
        ("reset",)                    {"action":"reset"}
        ("level", difficulty)         {"action":"level","value":"easy"|"classic"|"expert"}

    Only plain integers are accepted for the numeric fields.  Out-of-range
    plain integers still parse as a tuple so the handler can explain the
    refusal; wrong types, missing fields, extra fields, duplicate keys and
    malformed JSON are rejected here without raising.
    """
    payload = _load_payload(text)
    if payload is None:
        return None
    action_fields = [key for key in ACTION_FIELDS if key in payload]
    if len(action_fields) > 1:
        return None
    if action_fields:
        action = payload[action_fields[0]]
        if type(action) is not str:
            return None
    else:
        action = None
    if action is None or action == ACTION_SET:
        if not set(payload).issubset(SET_KEYS):
            return None
        if any(key not in payload for key in ("row", "col", "value")):
            return None
        row, col, value = payload["row"], payload["col"], payload["value"]
        if type(row) is not int or type(col) is not int or type(value) is not int:
            return None
        return (ACTION_SET, row, col, value)
    if action == ACTION_ERASE:
        if not set(payload).issubset(ERASE_KEYS) or action_fields[0] not in payload:
            return None
        if any(key not in payload for key in ("row", "col")):
            return None
        row, col = payload["row"], payload["col"]
        if type(row) is not int or type(col) is not int:
            return None
        return (ACTION_ERASE, row, col)
    if action in (ACTION_UNDO, ACTION_RESET):
        if set(payload) != {action_fields[0]}:
            return None
        return (action,)
    if action == ACTION_LEVEL:
        if not set(payload).issubset(LEVEL_KEYS) or "value" not in payload:
            return None
        value = payload["value"]
        if type(value) is not str or value not in DIFFICULTIES:
            return None
        return (ACTION_LEVEL, value)
    return None


# --------------------------------------------------------------------------- #
# Rule-state view helpers
# --------------------------------------------------------------------------- #

def _event_view(event, size):
    """Copy only safe, allowlisted fields of the last action event."""
    if not isinstance(event, dict):
        return {"seq": 0, "type": "start"}
    view = {
        "seq": event["seq"] if type(event.get("seq")) is int else 0,
        "type": event["type"] if event.get("type") in EVENT_TYPES else "start",
    }
    row, col = event.get("row"), event.get("col")
    if type(row) is int and type(col) is int and 0 <= row < size and 0 <= col < size:
        view["row"] = row
        view["col"] = col
    value = event.get("value")
    if type(value) is int and 0 <= value <= size:
        view["value"] = value
    difficulty = event.get("difficulty")
    if type(difficulty) is str and difficulty in DIFFICULTIES:
        view["difficulty"] = difficulty
    for key in ("correct", "new_best"):
        value = event.get(key)
        if type(value) is bool:
            view[key] = value
    return view


def _move_view(move):
    """Copy only safe fields of ``data['last_move']``."""
    if not isinstance(move, dict):
        return None
    kind = move.get("kind")
    row, col, value = move.get("row"), move.get("col"), move.get("value")
    if kind not in (ACTION_SET, ACTION_ERASE, ACTION_UNDO):
        return None
    if type(row) is not int or type(col) is not int or type(value) is not int:
        return None
    return {"kind": kind, "row": row, "col": col, "value": value}


def _hint_view(hint, size, solution=None):
    """Copy the public hint object only when every field is well formed.

    ``size`` bounds row/col/value so a corrupt save cannot advertise a hint
    outside the board (e.g. 99/99/99).  When the flat ``solution`` grid is
    supplied, the hinted digit must also be the real answer for that cell.
    """
    if not isinstance(hint, dict):
        return None
    row, col, value, text = hint.get("row"), hint.get("col"), hint.get("value"), hint.get("text")
    if type(row) is not int or type(col) is not int or type(value) is not int:
        return None
    if not isinstance(text, str):
        return None
    if type(size) is not int or size < 1:
        return None
    if not (0 <= row < size and 0 <= col < size and 1 <= value <= size):
        return None
    if isinstance(solution, (list, tuple)) and len(solution) == size * size:
        if solution[row * size + col] != value:
            return None
    return {"row": row, "col": col, "value": value, "text": text}


def _view_int(view, key, default=0):
    value = view.get(key) if isinstance(view, dict) else None
    if type(value) is int:
        return value
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return int(value)
    return default


def _state_ok(data):
    """Light structural check of private rule state (never raises)."""
    if not isinstance(data, dict):
        return False
    difficulty = data.get("difficulty")
    if type(difficulty) is not str or difficulty not in DIFFICULTIES:
        return False
    spec = DIFFICULTIES[difficulty]
    size, box_rows, box_cols = spec["size"], spec["box_rows"], spec["box_cols"]
    total = size * size
    if data.get("size") != size or data.get("box_rows") != box_rows or data.get("box_cols") != box_cols:
        return False
    grids = {}
    for key, allow_zero in (("puzzle", True), ("solution", False), ("board", True)):
        grid = data.get(key)
        if not isinstance(grid, list) or len(grid) != total:
            return False
        if any(type(value) is not int or value < 0 or value > size for value in grid):
            return False
        if not allow_zero and any(value == 0 for value in grid):
            return False
        grids[key] = grid
    puzzle, solution, board = grids["puzzle"], grids["solution"], grids["board"]
    given = data.get("given")
    if not isinstance(given, list) or len(given) != total or any(type(value) is not bool for value in given):
        return False
    for index in range(total):
        if given[index] != (puzzle[index] != 0):
            return False
        if given[index] and board[index] != puzzle[index]:
            return False
        if puzzle[index] and puzzle[index] != solution[index]:
            return False
    status = data.get("status")
    if status not in STATUSES:
        return False
    if status == "finished" and data.get("outcome") != "puzzle_win":
        return False
    if status == "stopped" and data.get("outcome") != "stopped":
        return False
    for key in ("attempts", "mistakes", "event_seq", "hint_count"):
        value = data.get(key)
        if type(value) is not int or value < 0:
            return False
    if not isinstance(data.get("history"), list):
        return False
    if not isinstance(data.get("best_times"), dict):
        return False
    for key in ("started_at", "ended_at", "paused_at"):
        value = data.get(key)
        if value is not None and not _is_timestamp(value):
            return False
    return True


# --------------------------------------------------------------------------- #
# The game
# --------------------------------------------------------------------------- #

class SudokuGame(Game):
    """Three-tier Sudoku with a pre-verified uniquely solvable puzzle bank."""

    name = "数独"
    short_name = "数独"
    aliases = (
        "sudoku", "数独", "九宫格数独", "数独游戏",
        "数独挑战", "九宫格", "sudoku puzzle", "sudoku game",
    )
    description = (
        "暖纸木格里的经典数独：轻松 4×4、经典 6×6、挑战 9×9 三档，"
        "每道题都有唯一解；点格选数、键盘直填，支持擦除、撤销、重置、提示与最佳用时。"
    )
    icon = "⊡"
    category = PUZZLE_GAMES
    duration = "3–12 分钟"
    web_script = "games/sudoku.js"
    player_roles = {
        "human": "用户玩家，负责在数独棋盘上填数、擦除、撤销和切换难度",
        "ai": "你，AI伙伴，陪玩、观察进度、给推理思路，不直接报答案",
    }
    quick_messages = (
        ("看看现在进度", "帮我看看当前数独的难度、还剩多少格、用时和失误，顺便鼓励我一下，不要替我填。"),
        ("给点思路", "给我讲讲当前数独可以从哪里入手，聊聊排除法的思路，但别直接报答案。"),
        ("夸夸这一手", "看看我最近这几步数独，夸夸我的推理吧。"),
        ("卡住了", "我卡在这一步数独了，陪我梳理一下还能用的线索，但别替我落子。"),
    )

    def __init__(self, clock=None):
        # Tests may inject a deterministic clock; rule state stays JSON-only.
        self._clock = clock if callable(clock) else _now
        # Most recently served puzzle ids per tier, so consecutive rounds differ.
        self._recent = {difficulty: [] for difficulty in DIFFICULTY_ORDER}

    # --------------------------------------------------------------- lifecycle
    def start(self, config, rng):
        """Start a fresh round on the default tier (classic 6×6)."""
        return self._fresh(DEFAULT_DIFFICULTY, None, rng)

    def restart(self, config, rng, previous_view):
        """Start a fresh round, keeping only safe previous difficulty/best times.

        Only two already-public fields are read from *previous_view*: a plain,
        known ``difficulty`` id (missing, legacy or forged values fall back to
        ``classic``) and the whitelisted, range-checked ``best_times`` mapping.
        Every other value (board, puzzle, solution, status, hint, ...) is
        ignored on purpose.
        """
        difficulty = _previous_difficulty(previous_view)
        return self._fresh(difficulty, _previous_best_times(previous_view), rng)

    def _pick_entry(self, difficulty, rng, avoid=()):
        """Pick a bank puzzle with *rng*, skipping recently served ids."""
        bank = PUZZLE_BANK[difficulty]
        blocked = set(self._recent.get(difficulty, ()))
        blocked.update(item for item in avoid if type(item) is str)
        candidates = [entry for entry in bank if entry["id"] not in blocked]
        if not candidates:
            candidates = list(bank)
        chosen = None
        chooser = getattr(rng, "choice", None)
        if callable(chooser):
            try:
                chosen = chooser(candidates)
            except Exception:  # a hostile rng must never break a new round
                chosen = None
        if not isinstance(chosen, dict) or all(chosen.get("id") != entry["id"] for entry in candidates):
            chosen = candidates[0]
        else:
            chosen = next(entry for entry in candidates if entry["id"] == chosen.get("id"))
        self._remember(difficulty, chosen["id"])
        return chosen

    def _remember(self, difficulty, puzzle_id):
        """Remember a served/left puzzle id (most recent last, at most two)."""
        if difficulty not in DIFFICULTIES or type(puzzle_id) is not str:
            return
        recent = self._recent.setdefault(difficulty, [])
        if recent and recent[-1] == puzzle_id:
            return
        if puzzle_id in recent:
            recent.remove(puzzle_id)
        recent.append(puzzle_id)
        del recent[:-2]

    def _fresh(self, difficulty, best_times, rng, avoid=()):
        entry = self._pick_entry(difficulty, rng, avoid)
        return self._state_from_entry(entry, best_times)

    @staticmethod
    def _state_from_entry(entry, best_times=None):
        difficulty = entry["difficulty"]
        spec = DIFFICULTIES[difficulty]
        size, box_rows, box_cols = spec["size"], spec["box_rows"], spec["box_cols"]
        puzzle = list(entry["puzzle"])
        solution = list(entry["solution"])
        return {
            "difficulty": difficulty,
            "size": size,
            "box_rows": box_rows,
            "box_cols": box_cols,
            "puzzle_id": entry["id"],
            "puzzle": puzzle,
            "solution": solution,
            "board": list(puzzle),
            "given": [value != 0 for value in puzzle],
            "status": "ready",
            "outcome": "",
            "started_at": None,
            "ended_at": None,
            "paused_at": None,
            "history": [],
            "hint": None,
            "hint_count": 0,
            "attempts": 0,
            "mistakes": 0,
            "best_times": _normalize_best_times(best_times),
            "new_best": False,
            "event_seq": 0,
            "last_event": {"seq": 0, "type": "start"},
            "last_move": None,
        }

    def _fallback_state(self, difficulty=DEFAULT_DIFFICULTY):
        """A safe, well-formed state used when a stored round is corrupted."""
        difficulty = resolve_difficulty(difficulty)
        entry = PUZZLE_BANK[difficulty][0]
        state = self._state_from_entry(entry, None)
        state["status"] = "stopped"
        state["outcome"] = "stopped"
        state["event_seq"] = 1
        state["last_event"] = {"seq": 1, "type": "stopped"}
        return state

    # ---------------------------------------------------------- room lifecycle
    def on_pause(self, data, now):
        """Freeze a started round's clock at *now* while the room is paused.

        Only a non-terminal round whose timer is already running is marked; a
        ready round, a finished/stopped round, an already paused round and an
        invalid ``now`` are left untouched.  The first pause timestamp wins so
        repeated pause notifications are idempotent.
        """
        if not isinstance(data, dict):
            return
        if data.get("status") in TERMINAL_STATUSES:
            return
        started_at = data.get("started_at")
        if not _is_timestamp(started_at):
            return
        existing = data.get("paused_at")
        if _is_timestamp(existing) and existing >= started_at:
            return
        if not _is_timestamp(now) or now < started_at:
            return
        data["paused_at"] = now

    def on_resume(self, data, now):
        """Resume a paused round, excluding the paused span from elapsed time.

        The pause duration (``now - paused_at``, never negative and never past
        ``ended_at``) is added to ``started_at`` before ``paused_at`` is
        cleared, so ``elapsed`` keeps counting from where it froze.  Repeated
        resumes, legacy data without ``paused_at`` and invalid timestamps are
        safe no-ops; a malformed ``paused_at`` marker is cleared.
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
        if _is_timestamp(started_at) and paused_at < started_at:
            data["paused_at"] = None  # stale marker from before the round started
            return
        ended_at = data.get("ended_at")
        if _is_timestamp(started_at):
            limit = ended_at if _is_timestamp(ended_at) else now
            cutoff = now if now <= limit else limit
            duration = _span(cutoff, paused_at)
            if duration:
                try:
                    data["started_at"] = started_at + duration
                except OverflowError:
                    # Exotic corrupt timestamps (e.g. 10**400 mixed with a
                    # float) must not crash a resume; keep started_at frozen.
                    pass
        data["paused_at"] = None

    def _settle_pause(self, data):
        """A board edit arriving while paused resumes the clock first."""
        if data.get("paused_at") is not None:
            self.on_resume(data, self._clock())

    def controls(self, data):
        return {"type": "custom", "again_label": "再来一局", "concede_label": "结束本局"}

    # ------------------------------------------------------------------ public
    def public(self, data, viewer="human"):
        """Explicit allowlist of public state; never return the private dict."""
        if not _state_ok(data):
            raw_difficulty = data.get("difficulty") if isinstance(data, dict) else None
            data = self._fallback_state(resolve_difficulty(raw_difficulty))
        return self._view(data)

    def _view(self, data):
        difficulty = data["difficulty"]
        spec = DIFFICULTIES[difficulty]
        size, box_rows, box_cols = spec["size"], spec["box_rows"], spec["box_cols"]
        total = size * size
        puzzle = list(data["puzzle"])
        solution = data["solution"]
        board = list(data["board"])
        given = list(data["given"])
        status = data["status"]
        filled = sum(1 for value in board if value)
        clues = sum(1 for value in puzzle if value)
        wrong = [index for index in range(total)
                 if not given[index] and board[index] and board[index] != solution[index]]
        elapsed = self._elapsed(data)
        best_times = _normalize_best_times(data.get("best_times"))
        difficulties = [
            {
                "id": key,
                "name": DIFFICULTIES[key]["name"],
                "size": DIFFICULTIES[key]["size"],
                "box_rows": DIFFICULTIES[key]["box_rows"],
                "box_cols": DIFFICULTIES[key]["box_cols"],
                "clues": list(CLUE_RANGE[key]),
                "best_time": best_times[key],
            }
            for key in DIFFICULTY_ORDER
        ]
        history = data.get("history")
        undo_available = bool(history) and status in ("ready", "playing")
        hint = _hint_view(data.get("hint"), size, solution)
        raw_event = data.get("last_event")
        event = dict(raw_event) if isinstance(raw_event, dict) else {}
        event["seq"] = data.get("event_seq", 0)
        last_event = _event_view(event, size)
        if last_event.get("type") == "hint":
            # A hint event may only expose a digit that matches the validated
            # hint object; a corrupt save must not leak 99/99/99 (or a wrong
            # in-range digit) through last_event either.
            hint_ok = (
                hint is not None
                and last_event.get("row") == hint["row"]
                and last_event.get("col") == hint["col"]
                and last_event.get("value") == hint["value"]
            )
            if not hint_ok:
                last_event = {"seq": last_event.get("seq", 0), "type": "start"}
        return {
            "rows": size,
            "cols": size,
            "size": size,
            "box_rows": box_rows,
            "box_cols": box_cols,
            "difficulty": difficulty,
            "difficulty_name": spec["name"],
            "difficulty_locked": self._level_locked(data),
            "difficulties": difficulties,
            "clues": clues,
            "total": total,
            "filled": filled,
            "empty": total - filled,
            "puzzle": puzzle,
            "board": board,
            "given": given,
            "wrong": wrong,
            "elapsed": elapsed,
            "started": data.get("started_at") is not None,
            "started_at": data.get("started_at"),
            "status": status,
            "finished": status in TERMINAL_STATUSES,
            "completed": status == "finished",
            "outcome": data.get("outcome") or "",
            "attempts": int(data.get("attempts", 0)),
            "mistakes": int(data.get("mistakes", 0)),
            "hint": hint,
            "best_time": best_times[difficulty],
            "best_times": best_times,
            "new_best": status == "finished" and data.get("new_best") is True,
            "undo_available": undo_available,
            "last_move": _move_view(data.get("last_move")),
            "last_event": last_event,
        }

    # ------------------------------------------------------------------- moves
    def advance(self, data, text, rng):
        """Apply one web payload; never raise or mutate on invalid input."""
        if not _state_ok(data):
            return Turn("这局数独的状态不完整，点“再来一局”重新发一道题吧。", generated=True)
        parsed = parse_payload(text)
        if parsed is None:
            return Turn(
                "没认出这一步操作。在棋盘上点格子选中，再点数字键盘或直接按数字键填入；"
                "擦除、撤销、重置和换难度都有对应按钮，无效操作不会改动棋盘、计时或步数。",
                generated=True,
            )
        action = parsed[0]
        if action == ACTION_SET:
            return self._set(data, parsed[1], parsed[2], parsed[3])
        if action == ACTION_ERASE:
            return self._erase(data, parsed[1], parsed[2])
        if action == ACTION_UNDO:
            return self._undo(data)
        if action == ACTION_RESET:
            return self._reset(data)
        if action == ACTION_LEVEL:
            return self._level(data, parsed[1], rng)
        return Turn("没认出这一步操作，无效操作不会改动棋盘。", generated=True)

    @staticmethod
    def _level_locked(data):
        if not isinstance(data, dict):
            return True
        attempts = data.get("attempts", 0)
        return (
            data.get("status") != "ready"
            or data.get("started_at") is not None
            or (type(attempts) is int and attempts > 0)
        )

    @staticmethod
    def _next_seq(data):
        data["event_seq"] = int(data.get("event_seq", 0)) + 1
        return data["event_seq"]

    def _terminal_turn(self, data):
        """Terminal reminder that preserves the already-recorded outcome."""
        status = data.get("status")
        if status == "finished":
            return Turn("这一局数独已经完成啦，点“再来一局”可以换一道同档题目。", "relaxed", True,
                        "puzzle_win", generated=True)
        return Turn("这一局数独已经收起来了，点“再来一局”重新发一道题吧。", "relaxed", True,
                    "stopped", generated=True)

    def _set(self, data, row, col, value):
        size = data["size"]
        if type(row) is not int or type(col) is not int or not (0 <= row < size and 0 <= col < size):
            return Turn(f"位置超出棋盘范围了：行和列都要在 0–{size - 1} 之间。这一步没有生效，也不计步。",
                        generated=True)
        if type(value) is not int or not 1 <= value <= size:
            return Turn(f"数字要在 1–{size} 之间，才符合 {size}×{size} 数独的规则。这一步没有生效，也不计步。",
                        generated=True)
        if data["status"] in TERMINAL_STATUSES:
            return self._terminal_turn(data)
        index = row * size + col
        where = f"第 {row + 1} 行第 {col + 1} 列"
        if data["given"][index]:
            return Turn(f"{where}是题目给定的数字，不能修改；可以选别的空格填写。这一步没有生效。",
                        generated=True)
        board = data["board"]
        if board[index] == value:
            return Turn(f"{where}已经是 {value} 了，不用重复填写；改填别的数字或先用“擦除”清空。这一步没有生效。",
                        generated=True)
        conflicts = self._conflicts(data, index, value)
        if conflicts:
            with_row, with_col = conflicts[0]
            return Turn(
                f"{where}不能填 {value}：与第 {with_row + 1} 行第 {with_col + 1} 列已有的 {value} 冲突"
                "（同一行、同一列或同一个宫里不能有重复数字）。这一步没有生效，也不计步。",
                generated=True,
            )

        self._settle_pause(data)
        previous = board[index]
        data["history"] = (list(data["history"]) + [{
            "row": row, "col": col, "before": previous, "after": value,
        }])[-MAX_HISTORY:]
        board[index] = value
        first = data.get("started_at") is None
        if first:
            data["started_at"] = float(self._clock())
            data["status"] = "playing"
        data["attempts"] = int(data.get("attempts", 0)) + 1
        correct = value == data["solution"][index]
        if not correct:
            data["mistakes"] = int(data.get("mistakes", 0)) + 1
        data["hint"] = None
        data["last_move"] = {"kind": ACTION_SET, "row": row, "col": col, "value": value}

        if board == data["solution"]:
            elapsed, score, best, new_best = self._record_win(data, row, col, value)
            name = DIFFICULTIES[data["difficulty"]]["name"]
            record = (
                f"刷新了「{name}」最佳用时 {_fmt_time(best)}"
                if new_best else f"「{name}」最佳用时仍是 {_fmt_time(best)}"
            )
            time_text = _fmt_time(elapsed) if elapsed >= 1 else "不到 1 秒（按 1 秒记录）"
            return Turn(
                f"完成！「{name}」{size}×{size} 数独全部填对：用时 {time_text}，失误 {data['mistakes']} 次，"
                f"填入 {data['attempts']} 次；{record}。点“再来一局”可以换一道同档题目。",
                "impressed", True, "puzzle_win", generated=True,
            )

        seq = self._next_seq(data)
        data["last_event"] = {
            "seq": seq, "type": "set", "row": row, "col": col, "value": value, "correct": correct,
        }
        filled = sum(1 for cell in board if cell)
        total = size * size
        if correct:
            return Turn(f"{where}填入 {value}。已填 {filled}/{total} 格，还剩 {total - filled} 格。",
                        "playful", generated=True)
        return Turn(
            f"{where}填入 {value}，但这一格不对，已计入失误（共 {data['mistakes']} 次）。"
            "可以擦除或撤销后重试，也可以从右上角“更多”里要个提示。",
            "curious", generated=True,
        )

    def _conflicts(self, data, index, value):
        """Return the (row, col) positions that clash with placing *value*."""
        size = data["size"]
        box_rows, box_cols = data["box_rows"], data["box_cols"]
        row, col = divmod(index, size)
        box = _box_index(row, col, size, box_rows, box_cols)
        found = []
        for other, existing in enumerate(data["board"]):
            if other == index or existing != value:
                continue
            other_row, other_col = divmod(other, size)
            if (other_row == row or other_col == col
                    or _box_index(other_row, other_col, size, box_rows, box_cols) == box):
                found.append((other_row, other_col))
        return found

    def _erase(self, data, row, col):
        size = data["size"]
        if type(row) is not int or type(col) is not int or not (0 <= row < size and 0 <= col < size):
            return Turn(f"位置超出棋盘范围了：行和列都要在 0–{size - 1} 之间。这一步没有生效。",
                        generated=True)
        if data["status"] in TERMINAL_STATUSES:
            return self._terminal_turn(data)
        index = row * size + col
        where = f"第 {row + 1} 行第 {col + 1} 列"
        if data["given"][index]:
            return Turn(f"{where}是题目给定的数字，不能擦除；只能擦除自己填入的数字。这一步没有生效。",
                        generated=True)
        board = data["board"]
        if board[index] == 0:
            return Turn(f"{where}本来就是空格，不用擦除；先选中格子填入数字吧。这一步没有生效。",
                        generated=True)
        self._settle_pause(data)
        previous = board[index]
        data["history"] = (list(data["history"]) + [{
            "row": row, "col": col, "before": previous, "after": 0,
        }])[-MAX_HISTORY:]
        board[index] = 0
        data["hint"] = None
        data["last_move"] = {"kind": ACTION_ERASE, "row": row, "col": col, "value": 0}
        seq = self._next_seq(data)
        data["last_event"] = {"seq": seq, "type": "erase", "row": row, "col": col, "value": 0}
        filled = sum(1 for cell in board if cell)
        total = size * size
        return Turn(f"擦除了{where}的 {previous}。已填 {filled}/{total} 格，还剩 {total - filled} 格。",
                    "playful", generated=True)

    def _undo(self, data):
        if data["status"] in TERMINAL_STATUSES:
            return self._terminal_turn(data)
        history = data["history"]
        if not history:
            return Turn("现在没有可以撤销的步骤；填入或擦除数字之后才能撤销。这一步没有生效。",
                        generated=True)
        entry = history[-1]
        size = data["size"]
        valid = (
            isinstance(entry, dict)
            and type(entry.get("row")) is int and type(entry.get("col")) is int
            and 0 <= entry["row"] < size and 0 <= entry["col"] < size
            and type(entry.get("before")) is int and 0 <= entry["before"] <= size
        )
        if not valid:
            data["history"] = list(history[:-1])
            return Turn("上一步撤销记录不完整，已经跳过；棋盘其余内容没有改动，可以继续操作。",
                        generated=True)
        self._settle_pause(data)
        data["history"] = list(history[:-1])
        row, col = entry["row"], entry["col"]
        index = row * size + col
        restored = 0 if data["given"][index] else entry["before"]
        data["board"][index] = restored
        data["hint"] = None
        data["last_move"] = {"kind": ACTION_UNDO, "row": row, "col": col, "value": restored}
        seq = self._next_seq(data)
        data["last_event"] = {"seq": seq, "type": "undo", "row": row, "col": col, "value": restored}
        where = f"第 {row + 1} 行第 {col + 1} 列"
        now_text = "空格" if restored == 0 else f"数字 {restored}"
        return Turn(f"撤销了上一步，{where}现在是{now_text}。可以继续按自己的思路填写。",
                    "playful", generated=True)

    def _reset(self, data):
        if data["status"] in TERMINAL_STATUSES:
            return self._terminal_turn(data)
        difficulty = data["difficulty"]
        best_times = _normalize_best_times(data.get("best_times"))
        puzzle_id = data.get("puzzle_id")
        entry = next(
            (item for item in PUZZLE_BANK[difficulty] if item["id"] == puzzle_id), None
        )
        if entry is None:
            entry = {
                "id": puzzle_id if type(puzzle_id) is str and puzzle_id else "custom",
                "difficulty": difficulty,
                "puzzle": tuple(data["puzzle"]),
                "solution": tuple(data["solution"]),
                "clues": sum(1 for value in data["puzzle"] if value),
            }
        old_seq = int(data.get("event_seq", 0))
        fresh = self._state_from_entry(entry, best_times)
        fresh["event_seq"] = old_seq + 1
        fresh["last_event"] = {"seq": old_seq + 1, "type": "reset"}
        data.clear()
        data.update(fresh)
        spec = DIFFICULTIES[difficulty]
        return Turn(
            f"已重置本题：「{spec['name']}」{spec['size']}×{spec['size']} 回到初始题面，"
            "计时、步数、失误和撤销记录都已清空，各档最佳用时保留；开始前也可以重新切换难度。",
            "relaxed", generated=True,
        )

    def _level(self, data, target, rng):
        current = data["difficulty"]
        name = DIFFICULTIES[current]["name"]
        size = data["size"]
        if self._level_locked(data):
            if data["status"] in TERMINAL_STATUSES:
                return Turn(
                    f"这一局已经结束，「{name}」难度已锁定，不能再切换；点“再来一局”会从「{name}」开始新一局，"
                    "新一局开始前可以再换难度。这一步没有改动棋盘。",
                    generated=True,
                )
            return Turn(
                f"难度已经锁定在「{name}」（{size}×{size}）了：第一次填入数字后就不能再换；"
                "这一局结束后点“再来一局”会沿用当前难度，新一局开始前可以再换。这一步没有改动棋盘。",
                generated=True,
            )
        if target == current:
            return Turn(
                f"当前已经是「{name}」难度（{size}×{size}，{sum(1 for v in data['puzzle'] if v)} 个已知数），"
                "棋盘没有变化；开始前可以随时换到另一档。",
                generated=True,
            )
        best_times = _normalize_best_times(data.get("best_times"))
        old_seq = int(data.get("event_seq", 0))
        old_puzzle = data.get("puzzle_id")
        # Remember the puzzle we are leaving so coming back to this tier does
        # not immediately repeat it (also when this state came from a save or
        # was built directly rather than through _pick_entry).
        self._remember(current, old_puzzle)
        entry = self._pick_entry(target, rng, avoid=(old_puzzle,))
        fresh = self._state_from_entry(entry, best_times)
        fresh["event_seq"] = old_seq + 1
        fresh["last_event"] = {"seq": old_seq + 1, "type": "level", "difficulty": target}
        data.clear()
        data.update(fresh)
        spec = DIFFICULTIES[target]
        return Turn(
            f"已切换到「{spec['name']}」难度：{spec['size']}×{spec['size']}（{spec['box_label']}），"
            f"共 {spec['size'] * spec['size']} 格、{entry['clues']} 个已知数字。还没有开始计时，"
            "选一格填入第一个数字就开始；三档最佳用时都保留着。",
            "playful", generated=True,
        )

    # -------------------------------------------------------------------- hint
    def hint(self, data):
        """Reveal one correct digit for a cell without changing the board.

        Empty cells are preferred and rotate on repeated calls; if the board is
        full but still contains wrong entries, a wrong cell is offered instead.
        The timer, attempts, mistakes, undo history and best times are
        untouched, and the next state-changing action clears the hint.
        """
        if not _state_ok(data):
            return Turn("这局数独的状态不完整，点“再来一局”重新发一道题吧。", generated=True)
        status = data["status"]
        if status == "stopped":
            return Turn("这一局已经收起来了，点“再来一局”重新发一道题后再要提示吧。", generated=True)
        if status == "finished":
            return Turn("这一局已经完成啦，不需要提示了；点“再来一局”可以换一道同档题目。",
                        "relaxed", generated=True)
        size = data["size"]
        total = size * size
        board = data["board"]
        solution = data["solution"]
        empty = [index for index in range(total) if board[index] == 0]
        wrong = [index for index in range(total)
                 if not data["given"][index] and board[index] and board[index] != solution[index]]
        pool = empty or wrong
        if not pool:
            return Turn("现在没有需要提示的格子了，继续按自己的节奏填吧。", generated=True)
        hint_count = int(data.get("hint_count", 0))
        chosen = pool[hint_count % len(pool)]
        row, col = divmod(chosen, size)
        value = solution[chosen]
        where = f"第 {row + 1} 行第 {col + 1} 列"
        if not empty:
            text = f"现在没有空格了，{where}填的 {board[chosen]} 不对，正确数字是 {value}。"
        else:
            text = f"{where}可以填 {value}。"
        data["hint_count"] = hint_count + 1
        data["hint"] = {"row": row, "col": col, "value": value, "text": text}
        seq = self._next_seq(data)
        data["last_event"] = {"seq": seq, "type": "hint", "row": row, "col": col, "value": value}
        return Turn(
            f"提示：{text} 提示只标出这一格和数字，不会自动填入，也不计步、不计失误。",
            "curious", generated=True,
        )

    # ----------------------------------------------------------------- endings
    def _record_win(self, data, row, col, value):
        """Freeze the clock and update the tier's best time; return stats."""
        now = float(self._clock())
        data["ended_at"] = now
        data["paused_at"] = None
        data["status"] = "finished"
        data["outcome"] = "puzzle_win"
        data["hint"] = None
        elapsed = self._elapsed(data)
        score = max(MIN_BEST_TIME, min(elapsed, MAX_BEST_TIME))
        best_times = _normalize_best_times(data.get("best_times"))
        previous = best_times[data["difficulty"]]
        new_best = previous is None or score < previous
        if new_best:
            best_times[data["difficulty"]] = score
        data["best_times"] = best_times
        data["new_best"] = new_best
        data["last_move"] = {"kind": ACTION_SET, "row": row, "col": col, "value": value}
        seq = self._next_seq(data)
        data["last_event"] = {
            "seq": seq, "type": "win", "row": row, "col": col, "value": value,
            "correct": True, "new_best": new_best,
        }
        return elapsed, score, best_times[data["difficulty"]], new_best

    def _elapsed(self, data):
        started_at = data.get("started_at")
        if not _is_timestamp(started_at):
            return 0
        paused_at = data.get("paused_at")
        ended_at = data.get("ended_at")
        if _is_timestamp(paused_at) and paused_at >= started_at:
            cutoff = paused_at
        elif _is_timestamp(ended_at):
            cutoff = ended_at
        elif data.get("status") in TERMINAL_STATUSES:
            cutoff = started_at
        else:
            cutoff = self._clock()
        try:
            return max(0, int(_span(cutoff, started_at)))
        except (TypeError, ValueError, OverflowError):
            return 0

    def concede(self, data):
        """Give up on an active round as ``stopped`` without writing a record."""
        if not _state_ok(data):
            return Turn("这局数独的状态不完整，先点“再来一局”重新发一道题吧。", "relaxed", True,
                        "stopped", generated=True)
        status = data["status"]
        if status in TERMINAL_STATUSES:
            return self._terminal_turn(data)
        size = data["size"]
        filled = sum(1 for value in data["board"] if value)
        total = size * size
        elapsed = self._elapsed(data)
        data["hint"] = None
        paused_at = data.get("paused_at")
        if data.get("started_at") is not None:
            if _is_timestamp(paused_at) and _is_timestamp(data.get("started_at")) \
                    and paused_at >= data["started_at"]:
                data["ended_at"] = paused_at  # paused time never counts
            else:
                data["ended_at"] = float(self._clock())
        data["paused_at"] = None
        data["status"] = "stopped"
        data["outcome"] = "stopped"
        data["new_best"] = False
        seq = self._next_seq(data)
        data["last_event"] = {"seq": seq, "type": "stopped"}
        name = DIFFICULTIES[data["difficulty"]]["name"]
        if data.get("started_at") is None:
            facts = (
                f"这一局「{name}」数独先收在这里：还没有开始填，已填 {filled}/{total} 格，计时未开始。"
                "想继续时点“再来一局”，会重新发一道同档题目。"
            )
        else:
            facts = (
                f"这一局「{name}」数独先收在这里：已填 {filled}/{total} 格、还剩 {total - filled} 格，"
                f"用时 {_fmt_time(elapsed)}、失误 {data.get('mistakes', 0)} 次。答案就先不揭晓了，"
                "想继续时点“再来一局”，会重新发一道同档题目。"
            )
        return Turn(facts, "relaxed", True, "stopped", generated=True)

    # ------------------------------------------------------------- text / copy
    def opening(self, data):
        difficulty = resolve_difficulty(data.get("difficulty") if isinstance(data, dict) else None)
        spec = DIFFICULTIES[difficulty]
        size = spec["size"]
        total = size * size
        clues = CLUE_RANGE[difficulty][0]
        if isinstance(data, dict) and isinstance(data.get("puzzle"), list) and len(data["puzzle"]) == total:
            clues = sum(1 for value in data["puzzle"] if value)
        best = None
        if isinstance(data, dict):
            best = _normalize_best_times(data.get("best_times"))[difficulty]
        best_line = f"本档最佳用时 {_fmt_time(best)}，等你刷新。" if best is not None else "本档还没有最佳纪录，首胜就会写上。"
        return Turn(
            f"数独开始啦！当前是「{spec['name']}」难度：{size}×{size}（{spec['box_label']}），"
            f"共 {total} 格、已给出 {clues} 个数字。每一行、每一列、每个宫里，1–{size} 都要恰好出现一次。"
            "点格子选中后点数字键盘、或直接按数字键填入；方向键和 Tab 可以移动选格，Backspace 擦除，"
            "棋盘下方还有擦除、撤销和重置。提示、暂停和结束本局在右上角“更多”里。"
            "第一次合法填入后开始计时并锁定难度；开始前可以在上方切换三档：轻松 4×4、经典 6×6、挑战 9×9，"
            f"每档分别记录最佳用时。{best_line}",
            "playful", generated=True,
        )

    def instructions(self, data):
        difficulty = resolve_difficulty(data.get("difficulty") if isinstance(data, dict) else None)
        spec = DIFFICULTIES[difficulty]
        return (
            "数独是单人逻辑填数游戏：在三档宫格里，让每一行、每一列、每个宫都恰好包含 1–N 各一次。"
            "三档难度：轻松 4×4（2×2 宫，11–12 个已知数）、经典 6×6（2 行 × 3 列宫，16 个已知数，默认）、"
            "挑战 9×9（3×3 宫，25 个已知数）。"
            f"当前难度为「{spec['name']}」，{spec['size']}×{spec['size']}，{spec['box_label']}。"
            "题库为内置的固定精选题库（8 / 10 / 12 题，共 30 题），每道题都保证有唯一解；新一局用房间随机数 rng 抽取并避开最近一两次出现过的题目，"
            "不会在请求时现场生成；导入模块时 validate_bank() 会用独立求解器逐题校验：题面与解一致、解是合法完整盘面、"
            "且 count_solutions(puzzle, difficulty, limit=2) 恰好为 1，每档 clue 数量符合范围。"
            "题面 data[\"puzzle\"]、解 data[\"solution\"]、当前盘面 data[\"board\"] 均为 size×size 的行优先扁平整数列表（0 为空），"
            "data[\"given\"] 为同长度的布尔掩码；这三者与历史只保存在服务端私有规则状态里。"
            "公开视图 public 是显式白名单：rows、cols、size、box_rows、box_cols、difficulty、difficulty_name、"
            "difficulty_locked、difficulties（每档 id/name/size/box_rows/box_cols/clues/best_time）、clues、total、filled、empty、"
            "puzzle、board、given、wrong、elapsed、started、started_at、status、finished、completed、outcome、attempts、mistakes、"
            "hint、best_time、best_times、new_best、undo_available、last_move、last_event；绝不包含 solution、历史、solver 输出或随机数。"
            "其中 wrong 只列出“已填但不正确”的格子编号，不给正确数字；last_event.correct 只说明最近一次落子对不对。"
            "网页通过 api.move 提交 JSON（0 起始行列）：{\"action\":\"set\",\"row\":0,\"col\":2,\"value\":4}"
            "（也可省略 action，直接写 {\"row\":0,\"col\":2,\"value\":4}）；{\"action\":\"erase\",\"row\":0,\"col\":2}；"
            "{\"action\":\"undo\"}；{\"action\":\"reset\"}；{\"action\":\"level\",\"value\":\"easy\"|\"classic\"|\"expert\"}。"
            "action 也可写作 type 或 op（同一载荷只能出现一个）。"
            "落子规则：只能改非给定格，value 必须是 1–size 的普通整数；与同行、同列或同宫已有数字冲突的落子会被拒绝，"
            "返回说明且不改盘面、不计步、不计失误、不写撤销记录、不启动计时；对已填格重复填同一个数是幂等的无操作。"
            "若填入的数字不与任何已有数字冲突、但不是正确解，则接受该落子并计入 attempts 与 mistakes，"
            "该格进入 wrong 列表，可以覆盖、擦除或撤销；错误说明里不会透露正确数字（提示除外）。"
            "只有全部格子填满且 board == solution 才完成：status=finished、outcome=puzzle_win。"
            "erase（擦除）只清除非给定的已填格；undo（撤销）在最多 100 条已接受落子/擦除历史上回退一步"
            "（不改变 attempts/mistakes 计数）；"
            "reset（重置）回到本题初始状态：status=ready、计时清零、history/hint/attempts/mistakes/new_best 清空、同一道题保留，"
            "各档最佳用时保留，并且可以重新切换难度。"
            "难度切换：level 仅在 ready 阶段（还没有任何被接受的 set，因此 started_at 为空且 attempts 为 0）允许；"
            "切换会选一道目标档的新题并把该档状态清空，不计步、不开始计时、不消耗撤销历史，所有档的最佳用时保留；"
            "同一档的 level 是无操作。第一次被接受的 set 之后难度锁定，之后的 level 只返回说明、不改状态；reset 后会重新解锁。"
            "计时：started_at 在第一次被接受的 set 时写入，也就是第一次合法落子后才开始计时"
            "（错误但无冲突的落子也算开始；hint、被拒绝的输入、换难度不启动），"
            "elapsed 为向下取整的整秒；on_pause 冻结计时，on_resume 把暂停时长顺延掉，暂停不丢棋盘；"
            "完成或 concede 后计时冻结，ready 状态 elapsed=0。"
            "最佳用时：只有 puzzle_win 才可能写记录；用时按秒向下取整后，最小按 1 秒、最大按 86400 秒计入；"
            "首次完成或严格快于本档旧纪录时更新 best_times[difficulty] 并令 new_best=true，否则保留旧纪录；"
            "concede、reset、中途“再来一局”都不记成绩。"
            "concede（“结束本局”）把进行中的一局记为 status=stopped、outcome=stopped，保留棋盘、冻结当前用时，不揭晓答案；"
            "对已结束的局再次 concede 只返回说明。"
            "hint（“更多 → 提示”，由共享房间调用 Game.hint）不改棋盘、不计步、不计失误、不影响计时："
            "优先按 hint_count 轮换推荐一个空格及其来自 solution 的正确数字，public.hint 给出 {row,col,value,text}；"
            "如果盘面已满但仍有错误格，则推荐一个错误格并给出其正确数字；"
            "下一次被接受的 set 会清除 hint（erase/undo/reset/换难度也会清除），被拒绝的操作不会清除它；"
            "提示不会自动填入，也不会锁定难度或启动计时。hint 是唯一会在公开信息里出现空格正确数字的途径（以及其后的 last_event）。"
            "restart（“再来一局”）只从 previous_view 读取两个安全字段：严格白名单里的 difficulty（否则回退 classic）"
            "和 best_times（仅接受普通、非 bool、1–86400 的整数，逐档清理，其余键值丢弃）；"
            "其余旧字段（puzzle、solution、board、status、hint、new_best 等）一律忽略。"
            "任何坏 JSON、重复键、NaN/Infinity、布尔/浮点/字符串数字、越界整数、未知动作、多余或缺失字段都不会抛异常，也不会改变任何状态或消耗随机数。"
            "describe_action 给共享对话提供人类可读的动作描述，错误落子不会透露正确值；scene_details 给出难度、已填/总格数、用时、失误、状态与最近动作。"
        )

    def describe_action(self, data, text):
        parsed = parse_payload(text)
        if parsed is None:
            return "尝试执行无效的数独操作（已忽略）"
        action = parsed[0]
        if isinstance(data, dict):
            difficulty = resolve_difficulty(data.get("difficulty"))
        else:
            difficulty = DEFAULT_DIFFICULTY
        spec = DIFFICULTIES[difficulty]
        size = spec["size"]
        if action == ACTION_LEVEL:
            target = parsed[1]
            locked = self._level_locked(data) if isinstance(data, dict) else True
            if locked:
                return "尝试在难度锁定后切换难度（没有生效）"
            if target == difficulty:
                return f"确认继续使用「{spec['name']}」难度（{size}×{size}）"
            target_spec = DIFFICULTIES[target]
            return f"切换到「{target_spec['name']}」难度（{target_spec['size']}×{target_spec['size']}）"
        if action == ACTION_SET:
            row, col, value = parsed[1], parsed[2], parsed[3]
            if not (0 <= row < size and 0 <= col < size):
                return "尝试在棋盘范围外填入数字（已忽略）"
            if not 1 <= value <= size:
                return f"尝试填入不符合 1–{size} 的数字（已忽略）"
            where = f"第 {row + 1} 行第 {col + 1} 列"
            if isinstance(data, dict) and isinstance(data.get("given"), list) \
                    and len(data["given"]) == size * size and data["given"][row * size + col] is True:
                return f"尝试修改{where}的给定数字（没有生效）"
            return f"在{where}填入 {value}"
        if action == ACTION_ERASE:
            row, col = parsed[1], parsed[2]
            if not (0 <= row < size and 0 <= col < size):
                return "尝试擦除棋盘范围外的位置（已忽略）"
            return f"擦除第 {row + 1} 行第 {col + 1} 列的数字"
        if action == ACTION_UNDO:
            return "撤销上一步数独操作"
        if action == ACTION_RESET:
            return "重置当前数独题目"
        return "在数独里操作了一步"

    @staticmethod
    def _event_summary(event, size=9):
        kind = event.get("type") if isinstance(event, dict) else ""
        row = event.get("row") if isinstance(event, dict) else None
        col = event.get("col") if isinstance(event, dict) else None
        value = event.get("value") if isinstance(event, dict) else None
        has_pos = (type(row) is int and type(col) is int
                   and 0 <= row < size and 0 <= col < size)
        where = f"第 {row + 1} 行第 {col + 1} 列" if has_pos else ""
        if kind == "start":
            return "尚未开始"
        if kind == "set" and has_pos:
            text = f"在{where}填入 {value}"
            if event.get("correct") is False:
                text += "（不正确）"
            return text
        if kind == "erase" and has_pos:
            return f"擦除{where}"
        if kind == "undo" and has_pos:
            return f"撤销上一步（{where}现在是 {'空格' if value == 0 else str(value)}）"
        if kind == "reset":
            return "重置本题"
        if kind == "level":
            target = event.get("difficulty")
            if type(target) is str and target in DIFFICULTIES:
                return f"切换到「{DIFFICULTIES[target]['name']}」难度"
            return "切换难度"
        if kind == "hint" and has_pos:
            return f"提示{where}可以填 {value}"
        if kind == "win" and has_pos:
            return f"在{where}填入 {value}，完成整盘"
        if kind == "win":
            return "完成整盘"
        if kind == "stopped":
            return "主动结束了本局"
        return ""

    def scene_details(self, view):
        if not isinstance(view, dict):
            return None
        difficulty = resolve_difficulty(view.get("difficulty"))
        spec = DIFFICULTIES[difficulty]
        size = spec["size"]
        total = size * size
        clues = _view_int(view, "clues", CLUE_RANGE[difficulty][0])
        if not 1 <= clues <= total:
            clues = CLUE_RANGE[difficulty][0]
        raw_filled = _view_int(view, "filled", -1)
        if raw_filled < 0:
            board = view.get("board")
            raw_filled = sum(1 for value in board if type(value) is int and value) \
                if isinstance(board, list) and len(board) == total else 0
        filled = min(raw_filled, total)
        empty = total - filled
        elapsed = max(0, _view_int(view, "elapsed", 0))
        attempts = max(0, _view_int(view, "attempts", 0))
        mistakes = max(0, _view_int(view, "mistakes", 0))
        raw_status = view.get("status")
        status = raw_status if raw_status in STATUSES else "unknown"
        outcome = view.get("outcome") if isinstance(view.get("outcome"), str) else ""
        best_times = _normalize_best_times(view.get("best_times"))
        best_time = best_times[difficulty]
        if best_time is None:
            best_time = _normalize_best_times({difficulty: view.get("best_time")})[difficulty]
        new_best = status == "finished" and view.get("new_best") is True and best_time is not None
        event = view.get("last_event") if isinstance(view.get("last_event"), dict) else {}
        last_action = self._event_summary(event, size) if event else ""
        hint = view.get("hint") if isinstance(view.get("hint"), dict) else None
        hint_text = ""
        if hint is not None:
            hint_row, hint_col, hint_value = hint.get("row"), hint.get("col"), hint.get("value")
            if type(hint_row) is int and type(hint_col) is int and type(hint_value) is int \
                    and 0 <= hint_row < size and 0 <= hint_col < size:
                if isinstance(hint.get("text"), str) and hint["text"]:
                    hint_text = hint["text"]
                else:
                    hint_text = f"第 {hint_row + 1} 行第 {hint_col + 1} 列可以填 {hint_value}。"
        name = spec["name"]
        head = f"数独（{size}×{size}，「{name}」{clues} 个已知数）"
        progress_text = f"已填 {filled}/{total} 格，还剩 {empty} 格"
        if status == "finished":
            summary = (f"{head}：完成！{progress_text}，用时 {_fmt_time(elapsed)}、失误 {mistakes} 次、填入 {attempts} 次。")
            if new_best:
                summary += f"刷新「{name}」最佳用时：{_fmt_time(best_time)}。"
            elif best_time is not None:
                summary += f"「{name}」最佳用时 {_fmt_time(best_time)} 未刷新。"
        elif status == "stopped":
            summary = (f"{head}：已主动结束本局，{progress_text}，用时 {_fmt_time(elapsed)}、"
                       f"失误 {mistakes} 次，未揭晓答案。")
        elif status == "ready":
            summary = (f"{head}：尚未开始，{progress_text}，用时 0 秒；"
                       "选一格填入第一个数字后开始计时并锁定难度。")
        else:
            summary = (f"{head}：对局进行中，{progress_text}，用时 {_fmt_time(elapsed)}、失误 {mistakes} 次、"
                       f"填入 {attempts} 次。")
        if last_action and status in ("ready", "playing"):
            summary += f"最近动作：{last_action}。"
        if hint_text and status in ("ready", "playing"):
            summary += f"提示：{hint_text}"
        return {
            "summary": summary,
            "difficulty": difficulty,
            "difficulty_name": name,
            "size": size,
            "clues": clues,
            "filled": filled,
            "empty": empty,
            "total": total,
            "progress": f"{filled}/{total}",
            "elapsed": elapsed,
            "attempts": attempts,
            "mistakes": mistakes,
            "status": status,
            "outcome": outcome,
            "best_time": best_time,
            "new_best": new_best,
            "last_action": last_action,
            "hint": hint_text,
        }
# The bank is tiny and verifying it takes only a few milliseconds; refusing to
# import a broken bank keeps the "every puzzle has one solution" promise honest.
validate_bank()
