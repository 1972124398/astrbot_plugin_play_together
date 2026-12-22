"""Server-side rules, exact solver and safe checking for the 24 game.

The browser only ever sees :meth:`TwentyFourGame.public`: four small integer
cards, the attempt counter, the current hint, the lifecycle state and the
validated expression after a win.  Solver output (the full list of solutions)
never crosses the boundary; a hint is a single, separately verified *first
step* of one real solution.

Moves are a plain expression string such as ``"6*4*(3-2)"`` or
``"8/(3-8/3)"`` (``×``/``÷`` are accepted too), or a JSON object
``{"expression": "..."}`` (as a dict or a JSON string).  A hand-written
recursive-descent parser evaluates the expression with :class:`Fraction`; no
``eval``/``exec``/``compile`` is used anywhere, and every number, operator,
bracket, length and card usage is checked before the rule state is touched.
"""

import itertools
import json
from collections import Counter
from dataclasses import dataclass
from fractions import Fraction

from .game_api import PUZZLE_GAMES, Game, Turn

MIN_CARD = 1
MAX_CARD = 13
CARD_COUNT = 4
TARGET = Fraction(24, 1)

# A generous but firm ceiling: four cards and three operators need far fewer
# characters, and it bounds parser recursion well below Python's limit.
MAX_EXPRESSION_LENGTH = 64
MAX_PAYLOAD_LENGTH = 256

# ``best_attempts`` is the number of legal-but-wrong tries before a win; 0 is
# a valid ("flawless") record.  Anything outside this range is ignored.
MIN_BEST_ATTEMPTS = 0
MAX_BEST_ATTEMPTS = 9999

DEAL_TRIES = 64

OPS = ("+", "-", "*", "/")
OP_SYMBOLS = {"+": "+", "-": "-", "*": "×", "/": "÷"}

# The five full binary parenthesizations of four operands.  Permuting the
# operands and the three operators over these shapes covers every expression
# tree that can be built from four cards (including partial fractions such as
# 8/(3-8/3)).
SHAPES = (
    "(({a} {o1} {b}) {o2} {c}) {o3} {d}",
    "({a} {o1} ({b} {o2} {c})) {o3} {d}",
    "({a} {o1} {b}) {o2} ({c} {o3} {d})",
    "{a} {o1} (({b} {o2} {c}) {o3} {d})",
    "{a} {o1} ({b} {o2} ({c} {o3} {d}))",
)

# A last-resort safety net: if a caller passes a pathological rng that never
# produces a solvable hand, dealing still terminates with a known-solvable
# hand (and still avoids repeating the previous hand whenever possible).
#    1 × 2 × 3 × 4 = 24
#    8 ÷ (3 - 8 ÷ 3) = 24
#    2 × 6 + 3 × 4 = 24
#    5 × (5 - 1 ÷ 5) = 24
#    4 × (6 ÷ (8 - 7)) = 24
FALLBACK_DEALS = (
    (1, 2, 3, 4),
    (3, 3, 8, 8),
    (2, 3, 4, 6),
    (1, 5, 5, 5),
    (4, 6, 7, 8),
)


# --------------------------------------------------------------------------- #
# Exact solver
# --------------------------------------------------------------------------- #
def _valid_card(value):
    """True only for a real ``int`` card in the 1..13 range (not a bool)."""
    return type(value) is int and MIN_CARD <= value <= MAX_CARD


def _as_cards(cards):
    """Return a 4-tuple of valid cards, or ``None`` for anything else."""
    if isinstance(cards, (list, tuple)) and len(cards) == CARD_COUNT and all(_valid_card(v) for v in cards):
        return tuple(cards)
    return None


def _apply(op, left, right):
    """Exact Fraction arithmetic; ``None`` means division by zero."""
    if left is None or right is None:
        return None
    if op == "+":
        return left + right
    if op == "-":
        return left - right
    if op == "*":
        return left * right
    if right == 0:
        return None
    return left / right


def _fraction_text(value):
    """Compact exact text for a Fraction: ``8/3``, ``24``, ``-1/2``."""
    value = Fraction(value)
    if value.denominator == 1:
        return str(value.numerator)
    return f"{value.numerator}/{value.denominator}"


def _evaluate_shape(shape, a, b, c, d, o1, o2, o3):
    """Evaluate one of the five four-operand shapes with exact arithmetic."""
    if shape == 0:  # ((a o1 b) o2 c) o3 d
        return _apply(o3, _apply(o2, _apply(o1, a, b), c), d)
    if shape == 1:  # (a o1 (b o2 c)) o3 d
        return _apply(o3, _apply(o1, a, _apply(o2, b, c)), d)
    if shape == 2:  # (a o1 b) o2 (c o3 d)
        return _apply(o2, _apply(o1, a, b), _apply(o3, c, d))
    if shape == 3:  # a o1 ((b o2 c) o3 d)
        return _apply(o1, a, _apply(o3, _apply(o2, b, c), d))
    return _apply(o1, a, _apply(o2, b, _apply(o3, c, d)))  # a o1 (b o2 (c o3 d))


def _format_shape(shape, perm, ops):
    a, b, c, d = perm
    o1, o2, o3 = (OP_SYMBOLS[op] for op in ops)
    return SHAPES[shape].format(a=a, b=b, c=c, d=d, o1=o1, o2=o2, o3=o3)


def solve_24(cards, limit=None):
    """Return every distinct expression for ``cards`` that equals 24 exactly.

    The four cards are used once each; only ``+ - * /`` and parentheses are
    allowed.  All permutations, all five parenthesizations and all three
    operators are enumerated, and every intermediate value is a Fraction, so
    partial results like ``8/3`` are handled correctly.  Divisions by zero
    simply discard that branch.  ``limit`` may cap the number of distinct
    expressions collected (useful as a fast solvability test).
    """
    values = _as_cards(cards)
    if values is None:
        return []
    cap = limit if type(limit) is int and limit > 0 else None
    found = set()
    seen = set()
    fractions = {value: Fraction(value) for value in set(values)}
    for perm in itertools.permutations(values):
        if perm in seen:
            continue
        seen.add(perm)
        a, b, c, d = (fractions[value] for value in perm)
        for o1 in OPS:
            for o2 in OPS:
                for o3 in OPS:
                    for shape in range(len(SHAPES)):
                        if _evaluate_shape(shape, a, b, c, d, o1, o2, o3) == TARGET:
                            found.add(_format_shape(shape, perm, (o1, o2, o3)))
                            if cap is not None and len(found) >= cap:
                                return sorted(found)
    return sorted(found)


def solve_values(values, target=24, limit=None):
    """General exact solver for a small list of values (hint cross-checks).

    Unlike :func:`solve_24` this accepts any short list of ints/Fractions and
    merges values pairwise, so it can verify a three-number remainder after a
    hinted first step.  For four cards it covers the same five tree shapes.
    Expressions are fully parenthesized and returned in sorted order.
    """
    try:
        goal = Fraction(target)
        items = []
        for value in values:
            fraction = Fraction(value)
            items.append((fraction, _fraction_text(fraction)))
    except (TypeError, ValueError, ZeroDivisionError):
        return []
    if not items:
        return []
    cap = limit if type(limit) is int and limit > 0 else None
    found = set()

    def search(current):
        if len(current) == 1:
            value, expression = current[0]
            if value == goal:
                found.add(expression)
                return cap is not None and len(found) >= cap
            return False
        count = len(current)
        for i in range(count - 1):
            for j in range(i + 1, count):
                rest = [current[k] for k in range(count) if k != i and k != j]
                left_value, left_expr = current[i]
                right_value, right_expr = current[j]
                orders = [(left_value, left_expr, right_value, right_expr)]
                if left_value != right_value:
                    orders.append((right_value, right_expr, left_value, left_expr))
                for op in OPS:
                    for lv, le, rv, re in orders:
                        result = _apply(op, lv, rv)
                        if result is None:
                            continue
                        expression = f"({le} {OP_SYMBOLS[op]} {re})"
                        if search(rest + [(result, expression)]):
                            return True
                if cap is not None and len(found) >= cap:
                    return True
        return False

    search(items)
    return sorted(found)


def first_steps(cards):
    """Every truthful first merge that still leaves a solvable remainder.

    A step merges two *original cards* with one operator, then checks with the
    exact solver that the result plus the two untouched cards can still make
    24.  That is precisely a first step of a real solution, so hint text can
    never suggest an impossible move.  Results are deterministic and carry
    exact Fractions.
    """
    values = _as_cards(cards)
    if values is None:
        return []
    steps = []
    seen = set()
    for i in range(CARD_COUNT):
        for j in range(i + 1, CARD_COUNT):
            first, second = values[i], values[j]
            rest = [values[k] for k in range(CARD_COUNT) if k not in (i, j)]
            for op in OPS:
                if op in "+*" or first == second:
                    orders = ((first, second),)
                else:
                    orders = ((first, second), (second, first))
                for left, right in orders:
                    result = _apply(op, Fraction(left), Fraction(right))
                    if result is None:
                        continue
                    key = (left, op, right, result)
                    if key in seen:
                        continue
                    if solve_values([result, *rest], target=TARGET, limit=1):
                        seen.add(key)
                        steps.append({"left": left, "op": op, "right": right,
                                      "result": result, "rest": rest})
    return steps


def hint_text(step):
    """User-facing text for one verified first step."""
    rest = "、".join(str(value) for value in step["rest"])
    result = _fraction_text(step["result"])
    return (f"第一步可以先算 {step['left']} {OP_SYMBOLS[step['op']]} {step['right']} = {result}，"
            f"把 {result} 当作一张新牌，再和剩下的 {rest} 一起凑出 24。")


# --------------------------------------------------------------------------- #
# Safe expression parser
# --------------------------------------------------------------------------- #
class ExpressionError(ValueError):
    """A friendly reason why submitted text cannot be used as an expression."""

    def __init__(self, message, code="invalid"):
        super().__init__(message)
        self.message = message
        self.code = code


@dataclass(frozen=True)
class ParsedExpression:
    """Result of parsing one expression without checking it against cards."""

    value: Fraction
    numbers: tuple
    source: str


@dataclass(frozen=True)
class CheckedExpression:
    """A parsed expression whose numbers match the dealt cards exactly."""

    value: Fraction
    display: str
    numbers: tuple
    source: str


_OPERATOR_ALIASES = {"+": "+", "-": "-", "*": "*", "/": "/", "×": "*", "÷": "/"}
_SPACES = " \t\r\n"
# Characters that look like operators but are outside the documented alphabet;
# a dedicated message is friendlier than "unsupported character".
_LOOKALIKES = "−－＋（）：＝"


def _tokenize(source):
    """Turn an expression into tokens and collect its numeric literals.

    The alphabet is deliberately small: ASCII digits, ``+ - * / × ÷ ( )`` and
    ASCII whitespace.  Digits are read as whole runs, so ``12`` is the number
    twelve and never the cards 1 and 2.  Leading zeros (``06``) are rejected
    instead of being silently normalised.
    """
    tokens = []
    numbers = []
    index = 0
    length = len(source)
    while index < length:
        char = source[index]
        if char in _SPACES:
            index += 1
            continue
        if char in _OPERATOR_ALIASES:
            tokens.append(_OPERATOR_ALIASES[char])
            index += 1
            continue
        if char in "()":
            tokens.append(char)
            index += 1
            continue
        if "0" <= char <= "9":
            end = index + 1
            while end < length and "0" <= source[end] <= "9":
                end += 1
            raw = source[index:end]
            if len(raw) > 1 and raw[0] == "0":
                raise ExpressionError(
                    f"数字「{raw}」不用写前导 0，直接写成 {int(raw)} 就好。", "number")
            value = int(raw)
            numbers.append(value)
            tokens.append(("num", value))
            index = end
            continue
        if char in _LOOKALIKES:
            raise ExpressionError(
                f"字符「{char}」请改用半角 + - × ÷ ( )，或者直接点下面的按钮输入。", "character")
        raise ExpressionError(
            f"算式里出现了不支持的字符「{char}」，只能用数字、+ - × ÷、括号和空格。", "character")
    return tokens, numbers


class _ExpressionParser:
    """Recursive-descent parser: + - lowest, then * /, then numbers/parens.

    Only binary operators are accepted (no unary minus), which keeps the rules
    and the card-usage check straightforward.  Recursion depth is bounded by
    ``MAX_EXPRESSION_LENGTH`` (at most half of it in brackets).
    """

    def __init__(self, tokens):
        self.tokens = tokens
        self.index = 0

    def _peek(self):
        return self.tokens[self.index] if self.index < len(self.tokens) else None

    def _take(self):
        token = self._peek()
        if token is not None:
            self.index += 1
        return token

    def parse(self):
        if not self.tokens:
            raise ExpressionError("还没有写算式。先用四张牌和运算符写出一个算式吧。", "empty")
        value = self._expression()
        token = self._peek()
        if token is not None:
            if token == ")":
                raise ExpressionError("右括号多了一个，检查一下括号是否成对。", "syntax")
            if token == "(" or isinstance(token, tuple):
                raise ExpressionError("两个数字或括号之间缺少运算符，不能直接连在一起写。", "syntax")
            raise ExpressionError("算式里有运算符的位置不对，检查一下 + - × ÷ 的前后。", "syntax")
        return value

    def _expression(self):
        value = self._term()
        while True:
            token = self._peek()
            if token not in ("+", "-"):
                return value
            self._take()
            right = self._term()
            value = _apply(token, value, right)

    def _term(self):
        value = self._factor()
        while True:
            token = self._peek()
            if token not in ("*", "/"):
                return value
            self._take()
            right = self._factor()
            if token == "/" and right == 0:
                raise ExpressionError("算式里有除以 0 的步骤，这个算式没有结果。检查一下括号里的减法。", "divide_by_zero")
            value = _apply(token, value, right)

    def _factor(self):
        token = self._peek()
        if token is None:
            raise ExpressionError("算式还没写完：最后还缺一个数字或右括号。", "syntax")
        if isinstance(token, tuple):
            self._take()
            return Fraction(token[1], 1)
        if token == "(":
            self._take()
            if self._peek() == ")":
                raise ExpressionError("括号里是空的，括号中要写一个完整的算式。", "syntax")
            value = self._expression()
            if self._peek() != ")":
                raise ExpressionError("左括号还没有配上右括号，检查一下括号是否成对。", "syntax")
            self._take()
            return value
        if token == ")":
            raise ExpressionError("右括号前面少了数字或算式，检查一下括号的位置。", "syntax")
        if token == "-":
            raise ExpressionError("这里不能直接写负号：每个数字都用牌面上的数，通过运算符和括号组合。", "syntax")
        raise ExpressionError(f"运算符「{OP_SYMBOLS[token]}」前面还缺一个数字或算式。", "syntax")


def parse_expression(text):
    """Parse ``text`` as arithmetic and return a :class:`ParsedExpression`.

    Raises :class:`ExpressionError` with a user-facing Chinese message for
    wrong types, empty/overlong input, unsupported characters, syntax errors
    and division by zero.  The parser never executes arbitrary code.
    """
    if not isinstance(text, str):
        raise ExpressionError("算式需要是一段文字。", "type")
    source = text.strip()
    if not source:
        raise ExpressionError("还没有写算式。先用四张牌和运算符写出一个算式吧。", "empty")
    if len(source) > MAX_EXPRESSION_LENGTH:
        raise ExpressionError(
            f"算式太长了（最多 {MAX_EXPRESSION_LENGTH} 个字符），精简一下再试。", "too_long")
    tokens, numbers = _tokenize(source)
    value = _ExpressionParser(tokens).parse()
    return ParsedExpression(value=value, numbers=tuple(numbers), source=source)


def evaluate_expression(text):
    """Safely evaluate a bare expression string exactly (returns a Fraction)."""
    return parse_expression(text).value


def _display_expression(source):
    """Drop cosmetic whitespace and render * and / as × and ÷ for display."""
    return "".join(source.split()).replace("*", "×").replace("/", "÷")


def _card_usage_error(numbers, cards):
    """Explain a card-multiset mismatch in friendly Chinese, or return ``""``."""
    required = Counter(cards)
    used = Counter(numbers)
    if required == used:
        return ""
    wrong = sorted(value for value in used if value not in required)
    extra = sorted(value for value in required if used[value] > required[value])
    missing = sorted(value for value in required if used[value] < required[value])
    parts = []
    for value in wrong:
        concatenated = ""
        text = str(value)
        for first in sorted(required):
            for second in sorted(required):
                if first == second and required[first] < 2:
                    continue
                if str(first) + str(second) == text:
                    concatenated = f"数字 {value} 不是牌面上的牌：不能把 {first} 和 {second} 拼成 {value}"
                    break
            if concatenated:
                break
        parts.append(concatenated or f"数字 {value} 不是牌面上的牌")
    if extra:
        details = []
        for value in extra:
            if required[value] == 1:
                details.append(f"数字 {value} 用了 {used[value]} 次，但牌里只有 1 张 {value}")
            else:
                details.append(f"数字 {value} 用了 {used[value]} 次，但牌里只有 {required[value]} 张 {value}")
        parts.extend(details)
    if missing:
        parts.append("数字 " + "、".join(str(value) for value in missing) + " 还没用到")
    return "；".join(parts) + "。四张牌要各用一次，不能多用、漏用或拼数字。"


def check_expression(text, cards):
    """Validate an expression against the dealt cards.

    Checks card usage after exact parsing; returns :class:`CheckedExpression`
    whose ``value`` is the exact Fraction and ``display`` is the normalised
    text (×/÷).  Raises :class:`ExpressionError` on any problem.
    """
    values = _as_cards(cards)
    if values is None:
        raise ExpressionError("牌面数据有误，无法核对算式。", "cards")
    parsed = parse_expression(text)
    usage = _card_usage_error(parsed.numbers, values)
    if usage:
        raise ExpressionError(usage, "cards")
    return CheckedExpression(value=parsed.value, display=_display_expression(parsed.source),
                             numbers=parsed.numbers, source=parsed.source)


def extract_expression(text):
    """Return the expression string from a bare string or ``{"expression": ...}``.

    Accepts a dict or a JSON object string.  Malformed payloads raise
    :class:`ExpressionError` instead of leaking ``JSONDecodeError``/``TypeError``.
    """
    if isinstance(text, dict):
        payload = text
    elif isinstance(text, str):
        raw = text.strip()
        if not raw:
            raise ExpressionError("还没有写算式。先用四张牌和运算符写出一个算式吧。", "empty")
        if len(raw) > MAX_PAYLOAD_LENGTH:
            raise ExpressionError(
                f"输入太长了（最多 {MAX_PAYLOAD_LENGTH} 个字符），精简一下再试。", "too_long")
        if not raw.startswith("{"):
            return raw
        try:
            payload = json.loads(raw)
        except (ValueError, RecursionError):
            raise ExpressionError(
                '没看懂这段 JSON。可以直接写算式，或用 {"expression": "你的算式"} 提交。',
                "payload") from None
    else:
        raise ExpressionError('请直接写一个算式，或用 {"expression": "你的算式"} 提交。', "type")

    if not isinstance(payload, dict) or "expression" not in payload:
        raise ExpressionError(
            '提交内容里需要有一个 expression 字段，例如 {"expression": "6*4*(3-2)"}。', "payload")
    expression = payload.get("expression")
    if not isinstance(expression, str):
        raise ExpressionError("expression 需要是一段算式文字。", "payload")
    expression = expression.strip()
    if not expression:
        raise ExpressionError("expression 里还没有写算式。", "empty")
    if len(expression) > MAX_EXPRESSION_LENGTH:
        raise ExpressionError(
            f"算式太长了（最多 {MAX_EXPRESSION_LENGTH} 个字符），精简一下再试。", "too_long")
    return expression


# --------------------------------------------------------------------------- #
# Dealing and reading persisted public views
# --------------------------------------------------------------------------- #
def _deal_cards(rng, avoid=None):
    """Draw a sorted, guaranteed-solvable hand that differs from ``avoid``.

    Candidates come from ``rng.randint`` and are verified by the exact solver;
    the previous hand (as a multiset) is skipped.  A small fallback list
    guarantees termination even for a pathological rng.
    """
    blocked = tuple(sorted(avoid)) if avoid is not None else None
    for _ in range(DEAL_TRIES):
        cards = [rng.randint(MIN_CARD, MAX_CARD) for _ in range(CARD_COUNT)]
        if blocked is not None and tuple(sorted(cards)) == blocked:
            continue
        if solve_24(cards, limit=1):
            return sorted(cards)
    for fallback in FALLBACK_DEALS:
        if blocked is None or tuple(sorted(fallback)) != blocked:
            return list(fallback)
    return [1, 2, 3, 4]


def _previous_cards(previous_view):
    """Whitelist-read the prior hand from an already-public view."""
    if not isinstance(previous_view, dict):
        return None
    raw = previous_view.get("cards")
    if not isinstance(raw, (list, tuple)) or len(raw) != CARD_COUNT:
        return None
    if not all(_valid_card(value) for value in raw):
        return None
    return sorted(raw)


def _previous_best(previous_view):
    """Whitelist-read a strictly typed best_attempts record (0..9999)."""
    if not isinstance(previous_view, dict):
        return None
    value = previous_view.get("best_attempts")
    if type(value) is not int or not MIN_BEST_ATTEMPTS <= value <= MAX_BEST_ATTEMPTS:
        return None
    return value


# --------------------------------------------------------------------------- #
# The game
# --------------------------------------------------------------------------- #
class TwentyFourGame(Game):
    """One-player 24 game: guaranteed-solvable deals, exact checking, hints."""

    name = "24 点"
    short_name = "24点"
    aliases = ("24点", "二十四点", "twentyfour", "24 game", "算24")
    description = "四张牌，加减乘除带括号，各用一次凑出 24。每一手都保证有解，慢慢想。"
    icon = "÷"
    category = PUZZLE_GAMES
    web_script = "games/twentyfour.js"
    duration = "1–5 分钟"
    quick_messages = (
        ("给点思路", "这四张牌怎么凑 24？可以先从哪里入手？给我一点思路就好，先别把完整答案说出来。"),
        ("帮我检查", "帮我看看现在的思路离 24 还有多远，先别直接告诉我答案。"),
        ("有点卡住", "我有点卡住了，陪我聊聊这四张牌可以怎么组合出 24 吧。"),
        ("解出来啦", "我解出来啦！夸夸我的思路吧。"),
    )

    # ------------------------------------------------------------ lifecycle
    def start(self, config, rng):
        return self.restart(config, rng, {})

    def restart(self, config, rng, previous_view):
        """Deal a fresh hand; reuse only whitelisted, validated prior fields."""
        cards = _deal_cards(rng, _previous_cards(previous_view))
        return {
            "cards": cards,
            "attempts": 0,
            "hint": None,
            "hint_count": 0,
            "solved": False,
            "status": "playing",
            "expression": None,
            "best_attempts": _previous_best(previous_view),
            "new_best": False,
        }

    def controls(self, data):
        # The custom renderer owns the expression input, operator pad and
        # submit button; the shared "更多" menu still offers 提示 / 暂停 /
        # 结束本局, and the shared result area offers 再来一局 after a finish.
        return {"type": "custom", "again_label": "再来一局", "concede_label": "结束本局"}

    # ----------------------------------------------------------------- views
    def public(self, data, viewer="human"):
        """Explicit allowlist of client-safe state; never solver results."""
        source = data if isinstance(data, dict) else {}
        cards = source.get("cards")
        cards = list(cards) if isinstance(cards, (list, tuple)) and _as_cards(cards) is not None else []
        attempts = source.get("attempts")
        if type(attempts) is not int or attempts < 0:
            attempts = 0
        hint = source.get("hint")
        hint = hint.strip() if isinstance(hint, str) and hint.strip() else None
        status = source.get("status")
        if status not in ("playing", "won", "stopped"):
            status = "playing"
        solved = status == "won"
        expression = source.get("expression")
        expression = expression.strip() if isinstance(expression, str) and expression.strip() else None
        if not solved:
            expression = None
        best = source.get("best_attempts")
        if type(best) is not int or not MIN_BEST_ATTEMPTS <= best <= MAX_BEST_ATTEMPTS:
            best = None
        return {
            "cards": cards,
            "attempts": attempts,
            "hint": hint,
            "status": status,
            "solved": solved,
            "expression": expression,
            "best_attempts": best,
            "new_best": bool(source.get("new_best")) if solved else False,
            "max_length": MAX_EXPRESSION_LENGTH,
        }

    def opening(self, data):
        cards = _as_cards(data.get("cards")) or ()
        cards_text = "、".join(str(value) for value in cards)
        best = data.get("best_attempts")
        record = (f"你之前的最好成绩是 {best} 次试错，这次争取更少。" if best is not None
                  else "解出来后会记下你的最少试错次数。")
        return Turn(
            f"24 点开始啦！这一手的四张牌是 {cards_text}。四张牌各用一次，"
            "只用 + - × ÷ 和括号，算出 24。点数字牌和运算符，或在输入框直接写算式，"
            f"按 Enter 或“算 24”提交。{record}",
            "playful", generated=True)

    def instructions(self, data):
        source = data if isinstance(data, dict) else {}
        cards = _as_cards(source.get("cards"))
        cards_text = "、".join(str(value) for value in cards) if cards else "四张牌"
        best = source.get("best_attempts")
        if type(best) is not int or not MIN_BEST_ATTEMPTS <= best <= MAX_BEST_ATTEMPTS:
            best = None
        record = f"跨局最佳纪录是 {best} 次试错。" if best is not None else "还没有跨局最佳纪录。"
        return (
            "24 点是单人益智算术游戏：每局服务端用 rng 发出 4 张 1～13 的整数牌"
            f"（本局牌面 {cards_text}），并用穷举求解器确认至少存在一种解。"
            "玩家提交一个算式，把这四张牌各用恰好一次，只用 + - * /（也可写 ×、÷）、括号和空格，"
            "按先乘除后加减、同级从左到右的规则计算，结果恰好等于 24 即过关。"
            "数字按整体匹配，不能把 1 和 2 拼成 12，也不能多用、漏用数字；"
            "算式由手写解析器按有理数（Fraction）精确求值，不使用 eval，除数为 0 的步骤会被拒绝。"
            "只有算式合法但结果不等于 24 才记 1 次尝试（attempts 加 1），可以继续修改再试，"
            "连续 3 次以上试错会给一句鼓励，不设上限；空输入、超长（算式最多 64 字符）、"
            "非法字符、语法错误、括号不配对、除以 0、牌面数字不匹配等非法输入只给友善提示，"
            "不改变任何状态、不计尝试。过关后 finished=True、outcome 为 puzzle_win，"
            "公开视图中的 expression 为验证过的算式；在“更多”里结束本局（concede）得到 outcome stopped。"
            "提示（hint）会给出某个真实解的第一步，例如“先算 a × b = c”，不改变牌面、不消耗尝试，"
            "仅记录 hint_count；网页只读取公开的 hint 字段，不自行发 hint。"
            "重开（restart）会发一手新牌，避免与上一局公开的 cards 牌面完全相同，"
            f"并沿用严格校验过的 best_attempts（最少试错次数，0～{MAX_BEST_ATTEMPTS}，0 表示零失误）。"
            'advance 可直接接收算式字符串，也接受 JSON {"expression": "..."}。'
            "公开字段只有 cards、attempts、hint、status、solved、expression、best_attempts、"
            "new_best、max_length，绝不包含完整解数组或求解器结果。"
            f"{record}"
        )

    # ----------------------------------------------------------------- moves
    def advance(self, data, text, rng):
        if not isinstance(data, dict):
            return Turn("这一局的数据有点问题，可以点“再来一局”重新发牌。", generated=True)
        cards = data.get("cards")
        if _as_cards(cards) is None:
            return Turn("牌面数据有点问题，暂时没法核对算式。可以点“再来一局”重新发牌。",
                        generated=True)
        status = data.get("status", "playing")
        if status == "won":
            expression = data.get("expression")
            shown = f"{expression} = 24" if expression else "24"
            return Turn(f"这道题已经解出来啦：{shown}。想再玩可以点“再来一局”。",
                        "impressed", True, "puzzle_win", generated=True)
        if status == "stopped":
            return Turn("这一局已经收起来了。想继续时点“再来一局”，会换一手新牌。",
                        "relaxed", True, "stopped", generated=True)

        try:
            raw = extract_expression(text)
            checked = check_expression(raw, cards)
        except ExpressionError as error:
            # Illegal input: no writes at all, so attempts, hint, cards and
            # lifecycle stay exactly as they were.
            return Turn(f"{error.message} 这一步不计尝试，牌面也没有变化。", generated=True)

        attempts = data.get("attempts", 0)
        if type(attempts) is not int or attempts < 0:
            attempts = 0

        if checked.value == TARGET:
            data["attempts"] = attempts
            data["solved"] = True
            data["status"] = "won"
            data["expression"] = checked.display
            data["hint"] = None
            previous_best = data.get("best_attempts")
            if type(previous_best) is not int or not MIN_BEST_ATTEMPTS <= previous_best <= MAX_BEST_ATTEMPTS:
                previous_best = None
            new_best = previous_best is None or attempts < previous_best
            if new_best:
                data["best_attempts"] = attempts
            data["new_best"] = new_best
            best = data.get("best_attempts")
            if new_best and attempts == 0:
                record = "零失误，新的最佳纪录！"
            elif new_best:
                record = f"新的最佳纪录：试错 {attempts} 次！"
            else:
                record = f"最佳纪录仍是 {best} 次试错。"
            return Turn(
                f"算对了！{checked.display} = 24。{record}想再玩可以点“再来一局”。",
                "impressed", True, "puzzle_win", generated=True)

        attempts += 1
        data["attempts"] = attempts
        result_text = _fraction_text(checked.value)
        message = f"算式合法，但 {checked.display} = {result_text}，不是 24。第 {attempts} 次试错，"
        if attempts >= 3:
            message += "别急，可以换个思路，或者点“更多 → 提示”看看第一步。"
        else:
            message += "再调整一下运算或括号，继续试试。"
        return Turn(message, "playful", generated=True)

    def hint(self, data):
        """Show one verified first step of a real solution; no attempt cost."""
        status = data.get("status", "playing") if isinstance(data, dict) else "playing"
        if status == "won":
            expression = data.get("expression")
            shown = f"{expression} = 24" if expression else "24"
            return Turn(f"这题已经解出来了：{shown}。不用再提示啦，想玩可以点“再来一局”。",
                        "impressed", generated=True)
        if status == "stopped":
            return Turn("这一局已经收起来了。想继续时点“再来一局”，我会发一手新牌。",
                        "relaxed", generated=True)
        cards = data.get("cards") if isinstance(data, dict) else None
        steps = first_steps(cards)
        if not steps:
            return Turn("这一手暂时找不到合适的提示，可以点“再来一局”换一手新牌。", generated=True)
        count = data.get("hint_count", 0)
        if type(count) is not int or count < 0:
            count = 0
        body = hint_text(steps[count % len(steps)])
        data["hint_count"] = count + 1
        data["hint"] = body
        return Turn(f"给你一个不扣尝试的提示：{body}", "playful", generated=True)

    def concede(self, data):
        """End the puzzle as ``stopped`` without pretending it was solved."""
        status = data.get("status", "playing") if isinstance(data, dict) else "playing"
        if status == "won":
            expression = data.get("expression")
            shown = f"{expression} = 24" if expression else "24"
            return Turn(f"这题已经解出来了：{shown}，不用收尾啦。想再玩可以点“再来一局”。",
                        "impressed", True, "puzzle_win", generated=True)
        cards = _as_cards(data.get("cards")) or ()
        cards_text = "、".join(str(value) for value in cards)
        attempts = data.get("attempts", 0)
        if type(attempts) is not int or attempts < 0:
            attempts = 0
        if isinstance(data, dict):
            data["status"] = "stopped"
        return Turn(
            f"这一局先收在这里：牌面 {cards_text}，试错 {attempts} 次。"
            "想继续时点“再来一局”，会换一手新牌。",
            "relaxed", True, "stopped", generated=True)

    # ---------------------------------------------------------------- bridge
    def describe_action(self, data, text):
        cards = data.get("cards") if isinstance(data, dict) else None
        values = _as_cards(cards)
        try:
            raw = extract_expression(text)
            parsed = parse_expression(raw)
        except ExpressionError:
            return "尝试提交 24 点算式（输入无效）"
        display = _display_expression(parsed.source)
        if values is not None and not _card_usage_error(parsed.numbers, values):
            return f"提交 24 点算式：{display}"
        cards_text = "、".join(str(value) for value in values) if values else "牌面"
        return f"尝试用 {cards_text} 算 24：{display}"

    def scene_details(self, view):
        if not isinstance(view, dict) or not view:
            return None
        cards = _as_cards(view.get("cards"))
        if cards is None:
            return None
        cards_text = "、".join(str(value) for value in cards)
        attempts = view.get("attempts")
        if type(attempts) is not int or attempts < 0:
            attempts = 0
        status = view.get("status")
        if status not in ("playing", "won", "stopped"):
            status = "playing"
        hint = view.get("hint") if isinstance(view.get("hint"), str) else ""
        expression = view.get("expression") if isinstance(view.get("expression"), str) else ""
        best = view.get("best_attempts")
        if type(best) is not int or not MIN_BEST_ATTEMPTS <= best <= MAX_BEST_ATTEMPTS:
            best = None
        if status == "won":
            shown = f" {expression} = 24" if expression else " 24"
            summary = f"24 点：牌面 {cards_text}，用 {attempts} 次试错解出了{shown}。"
            progress = "已解出"
            last_result = f"解出：{expression} = 24" if expression else "已解出 24"
        elif status == "stopped":
            summary = f"24 点：牌面 {cards_text}，试错 {attempts} 次后先收起了这一局。"
            progress = "已结束"
            last_result = "主动结束了这一局"
        else:
            summary = f"24 点：牌面 {cards_text}，已试错 {attempts} 次，还在解。"
            progress = "进行中"
            last_result = "刚刚开局，还在思考" if attempts == 0 else f"已经试错 {attempts} 次，还在继续"
        if best is not None:
            summary += f"跨局最佳 {best} 次试错。"
        return {
            "summary": summary,
            "cards": list(cards),
            "cards_text": cards_text,
            "attempts": attempts,
            "status": status,
            "solved": status == "won",
            "expression": expression if status == "won" else "",
            "hint": hint,
            "best_attempts": best,
            "progress": progress,
            "last_result": last_result,
        }
