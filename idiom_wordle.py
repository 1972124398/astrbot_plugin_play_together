"""成语密语 (Idiom Wordle): a four-character idiom guessing game.

The rules are plain Wordle on a four-character idiom:

* one random four-character idiom from the read-only shared vocabulary
  (``idioms.WORDS`` filtered to exactly four Han characters) is the secret;
* the player has at most six guesses, every accepted guess must itself be a
  four-character idiom from the same vocabulary;
* each accepted guess is scored with the standard two-pass Wordle algorithm:
  exact positions are marked first, then the remaining characters of the
  answer are counted so duplicate letters can never be marked more often than
  they occur in the answer;
* a fully exact guess ends the puzzle with ``puzzle_win``; a sixth wrong guess
  ends it with ``puzzle_over``; conceding ends it with ``stopped`` and never
  reveals the answer;
* invalid payloads (empty input, wrong length, non-Han characters, broken
  JSON, unknown words, guesses already tried) are rejected without consuming
  an attempt and without touching the rule state or the RNG.

Only :meth:`IdiomWordleGame.public` crosses the client boundary.  It is an
explicit allowlist: the secret is included only after a ``puzzle_win`` or
``puzzle_over`` finish (never while playing and never after a ``stopped``
finish), and no internal state dictionary is ever returned.  A hint reveals
one fixed character position; it never reveals the whole answer and asking
again returns the exact same line without spending a guess or RNG.

The game is single-player friendly and works unchanged in a party room (the
room shell treats party members as the shared "human" side, ``pvp`` stays
false).  There is no AI turn, no timer and no best-score bookkeeping.
"""

import copy
import json
import re
from collections import Counter

from .game_api import Game, Turn
from .idioms import WORDS as _IDIOM_WORDS
from .word_games import WORD_GAMES

IDIOM_WORDLE_KEYS = ("idiom_wordle",)

LENGTH = 4
MAX_ATTEMPTS = 6
MAX_PAYLOAD_LENGTH = 256
MIN_VOCABULARY = 500
HINT_POSITION = 2  # 1-based: the hint always reveals this single character

STATUS_PLAYING = "playing"
STATUS_FINISHED = "finished"
OUTCOMES = ("puzzle_win", "puzzle_over", "stopped")
REVEAL_OUTCOMES = frozenset({"puzzle_win", "puzzle_over"})
STATES = ("exact", "present", "absent")
STATE_SET = frozenset(STATES)

# Short Chinese labels used by the public view and the browser legend.
MARK_LABELS = {
    "exact": "位置和字都正确",
    "present": "字对但位置不对",
    "absent": "答案里没有这个字",
}
LEGEND_LABELS = {
    "exact": "位置正确",
    "present": "位置不对",
    "absent": "不在答案",
}

# Only the first character of the event is ever exposed; a rebuild from these
# fields makes it impossible for hand-edited private state to leak through.
EVENT_TYPES = frozenset({"start", "guess", "win", "lose", "concede"})

_HAN = "\u3400-\u4dbf\u4e00-\u9fff"
_HAN_RE = re.compile(f"^[{_HAN}]+$")
_HAN4_RE = re.compile(f"^[{_HAN}]{{{LENGTH}}}$")
_TRIM_CHARS = " \t\r\n\u3000「」『』“”‘’\"'《》〈〉。，,！!？?；;：:、…—"

# Every answer/guess is drawn from this filtered, read-only view of idioms.WORDS.
VOCABULARY = frozenset(
    word for word in _IDIOM_WORDS
    if isinstance(word, str) and len(word) == LENGTH and _HAN4_RE.fullmatch(word)
)
ANSWER_POOL = tuple(sorted(VOCABULARY))

# Safety net only for the (currently impossible) case that the shared
# vocabulary yields no usable words at all.  It is never mixed into the normal
# 961-word pool; tests assert that the real vocabulary is well above
# MIN_VOCABULARY.
FALLBACK_ANSWERS = ("一心一意", "心想事成", "画蛇添足", "井底之蛙", "守株待兔", "对牛弹琴")

RULES_SUMMARY = (
    f"猜一个四字成语，每局最多 {MAX_ATTEMPTS} 次机会。"
    "绿色=位置和字都正确，黄色=字对但位置不对，灰色=答案里没有这个字；"
    "重复字按答案里剩余的字数计算，多出来的重复字会变灰。"
)

RULES = {
    "length": LENGTH,
    "max_attempts": MAX_ATTEMPTS,
    "vocabulary_size": len(VOCABULARY),
    "marks": dict(MARK_LABELS),
    "legend": dict(LEGEND_LABELS),
    "summary": RULES_SUMMARY,
}


class WordleInputError(ValueError):
    """A friendly reason why submitted text cannot be used as a guess."""

    def __init__(self, message, code="invalid"):
        super().__init__(message)
        self.message = message
        self.code = code


# --------------------------------------------------------------------------- #
# Small allowlisted helpers
# --------------------------------------------------------------------------- #
def _rules_view():
    return copy.deepcopy(RULES)


def _answer_of(data):
    """Return the secret only when it is a well-formed four-character word."""
    if not isinstance(data, dict):
        return ""
    answer = data.get("answer")
    if isinstance(answer, str) and _HAN4_RE.fullmatch(answer):
        return answer
    return ""


def _status_of(data):
    """Return a normalised ``(status, outcome)`` pair.

    Only the documented terminal outcomes are ever honoured, and an outcome is
    only meaningful together with ``status == "finished"``.  Unknown/corrupt
    values degrade to an ordinary playing state instead of crashing or
    revealing anything.
    """
    if not isinstance(data, dict):
        return STATUS_PLAYING, ""
    if data.get("status") != STATUS_FINISHED:
        return STATUS_PLAYING, ""
    outcome = data.get("outcome")
    if isinstance(outcome, str) and outcome in OUTCOMES:
        return STATUS_FINISHED, outcome
    return STATUS_FINISHED, ""


def _hint_line(answer):
    if not (isinstance(answer, str) and _HAN4_RE.fullmatch(answer)):
        return ""
    return f"答案的第 {HINT_POSITION} 个字是「{answer[HINT_POSITION - 1]}」。"


def _next_seq(data, history):
    """Next event sequence number; tolerates old or hand-edited state."""
    seq = data.get("seq") if isinstance(data, dict) else None
    if type(seq) is not int or seq < 0:
        seq = len(history) + 1
    return seq + 1


def _event_view(event):
    """Explicit allowlist for ``last_event`` (never carries the secret)."""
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
        if type(attempt) is int and 1 <= attempt <= MAX_ATTEMPTS:
            view["attempt"] = attempt
        marks = event.get("marks")
        if isinstance(marks, (list, tuple)) and len(marks) == LENGTH and all(
                isinstance(mark, str) and mark in STATE_SET for mark in marks):
            view["marks"] = list(marks)
    return view


def _parse_history_entry(item):
    """Whitelist-read one stored guess row; return ``None`` when malformed."""
    if not isinstance(item, dict):
        return None
    guess = item.get("guess")
    if not (isinstance(guess, str) and _HAN4_RE.fullmatch(guess)):
        return None
    raw_marks = item.get("marks", item.get("result"))
    if not isinstance(raw_marks, (list, tuple)) or len(raw_marks) != LENGTH:
        return None
    if any(not isinstance(mark, str) or mark not in STATE_SET for mark in raw_marks):
        return None
    return {"guess": guess, "marks": list(raw_marks)}


def _read_history(data):
    """Clean, bounded guess history from possibly hand-edited state."""
    if not isinstance(data, dict):
        return []
    raw = data.get("guesses")
    if not isinstance(raw, (list, tuple)):
        return []
    history = []
    for item in raw:
        if len(history) >= MAX_ATTEMPTS:
            break
        parsed = _parse_history_entry(item)
        if parsed is not None:
            history.append(parsed)
    return history


def _public_guess(entry, index):
    guess = entry["guess"]
    marks = list(entry["marks"])
    return {
        "attempt": index + 1,
        "guess": guess,
        "marks": marks,
        # ``result`` mirrors ``marks`` for consumers that use Wordle wording.
        "result": list(marks),
        "labels": [MARK_LABELS[mark] for mark in marks],
        "characters": [
            {"char": char, "state": mark, "label": MARK_LABELS[mark]}
            for char, mark in zip(guess, marks)
        ],
    }


# --------------------------------------------------------------------------- #
# Pure rules
# --------------------------------------------------------------------------- #
def evaluate_guess(answer, guess):
    """Return standard Wordle marks for ``guess`` against ``answer``.

    Pass one marks every exact position.  Pass two walks the remaining
    characters left to right and spends one remaining count of the guessed
    character from the answer to mark ``present``; when the answer has fewer
    copies of a repeated character than the guess, the extra copies stay
    ``absent``.  The inputs are never modified.
    """
    if not isinstance(answer, str) or not isinstance(guess, str) or len(answer) != len(guess):
        raise ValueError("answer and guess must be strings of the same length")
    marks = ["absent"] * len(guess)
    remaining = Counter()
    for index, (secret, char) in enumerate(zip(answer, guess)):
        if char == secret:
            marks[index] = "exact"
        else:
            remaining[secret] += 1
    for index, char in enumerate(guess):
        if marks[index] != "absent":
            continue
        if remaining.get(char, 0) > 0:
            marks[index] = "present"
            remaining[char] -= 1
    return marks


# Backwards-friendly alias for callers that prefer "score".
score_guess = evaluate_guess


def extract_guess(text):
    """Return the normalised four-character candidate from a move payload.

    Accepts a plain string (surrounding spaces, quotes and punctuation are
    trimmed), a dict ``{"guess": "..."}`` or a JSON string of that object.
    Structural problems raise :class:`WordleInputError` with a friendly Chinese
    message; length, script and vocabulary checks happen separately so callers
    can report precise reasons.  This function has no side effects.
    """
    source = None
    if isinstance(text, dict):
        if "guess" not in text:
            raise WordleInputError(
                '提交内容里需要有一个 guess 字段，例如 {"guess": "四字成语"}；这次不计次数。',
                "payload")
        value = text.get("guess")
        if not isinstance(value, str):
            raise WordleInputError("guess 需要是四个汉字组成的字符串；这次不计次数。", "payload")
        source = value
    elif isinstance(text, str):
        raw = text.strip()
        if not raw:
            raise WordleInputError("还没有输入成语。请填一个四字成语再提交，这次不计次数。", "empty")
        if len(raw) > MAX_PAYLOAD_LENGTH:
            raise WordleInputError(
                f"输入太长了（最多 {MAX_PAYLOAD_LENGTH} 个字符），直接填一个四字成语就好；这次不计次数。",
                "too_long")
        if raw[0] in "{[":
            try:
                payload = json.loads(raw)
            except (ValueError, RecursionError):
                raise WordleInputError(
                    '没看懂这段 JSON。可以直接输入四字成语，或用 {"guess": "四字成语"} 提交；这次不计次数。',
                    "payload") from None
            if not isinstance(payload, dict):
                raise WordleInputError(
                    '提交内容需要是四字成语，或用 {"guess": "四字成语"} 提交；这次不计次数。',
                    "payload")
            if "guess" not in payload:
                raise WordleInputError(
                    'JSON 里需要有一个 guess 字段，例如 {"guess": "四字成语"}；这次不计次数。',
                    "payload")
            value = payload.get("guess")
            if not isinstance(value, str):
                raise WordleInputError("guess 需要是四个汉字组成的字符串；这次不计次数。", "payload")
            source = value
        else:
            source = raw
    else:
        raise WordleInputError(
            '请直接输入一个四字成语，或用 {"guess": "四字成语"} 提交；这次不计次数。', "type")

    if len(source) > MAX_PAYLOAD_LENGTH:
        raise WordleInputError(
            f"输入太长了（最多 {MAX_PAYLOAD_LENGTH} 个字符），直接填一个四字成语就好；这次不计次数。",
            "too_long")
    guess = "".join(source.split()).strip(_TRIM_CHARS)
    if not guess:
        raise WordleInputError("还没有输入成语。请填一个四字成语再提交，这次不计次数。", "empty")
    if len(guess) != LENGTH:
        if len(guess) < LENGTH:
            raise WordleInputError(
                f"还差一点：一个成语正好四个汉字，现在只有 {len(guess)} 个字符。补齐再提交，这次不计次数。",
                "length")
        raise WordleInputError(
            f"一个成语正好四个汉字，现在输入了 {len(guess)} 个字符。请删到四个字再提交，这次不计次数。",
            "length")
    if not _HAN4_RE.fullmatch(guess):
        raise WordleInputError(
            "只能填四个汉字组成的成语，不要夹字母、数字或符号；这次不计次数。", "script")
    return guess


def validate_guess(text, vocabulary=None):
    """Extract and validate a guess against the vocabulary.

    Returns the four-character word or raises :class:`WordleInputError`.
    Unknown words never reach the state-changing code path.
    """
    allowed = VOCABULARY if vocabulary is None else vocabulary
    guess = extract_guess(text)
    if guess not in allowed:
        raise WordleInputError(
            f"「{guess}」不在本局词库里，换一个常见四字成语试试；这次不计次数。", "vocabulary")
    return guess


# --------------------------------------------------------------------------- #
# The game
# --------------------------------------------------------------------------- #
class IdiomWordleGame(Game):
    """Four-character idiom Wordle: six guesses, standard marks, safe public view."""

    name = "成语密语"
    short_name = "成语密语"
    aliases = ("成语密语", "成语猜字", "成语密码", "idiom wordle", "wordle", "成语密语猜词")
    description = "四字成语版 Wordle：六次机会，绿黄灰三色逐格提示，重复字也照规矩来。"
    icon = "谜"
    category = WORD_GAMES
    web_script = "games/idiom-wordle.js"
    duration = "2–5 分钟"
    quick_messages = (
        ("给点线索", "这个成语我有点卡住了，给我一点不直接揭晓答案的线索吧。"),
        ("帮我理一理", "帮我理一理刚才猜的这几个词，绿色和黄色分别说明了什么？先别说出答案。"),
        ("就差一点", "我好像只差一点了，陪我聊聊接下来可以从哪里想。"),
        ("猜中啦", "我猜中啦！夸夸我的推理过程吧。"),
    )

    # ------------------------------------------------------------- lifecycle
    def start(self, config, rng):
        return self.restart(config, rng, {})

    def restart(self, config, rng, previous_view):
        """Pick a fresh answer and clear every per-round field.

        Only an already-public, valid ``answer`` from the previous view is read
        (to avoid serving the same idiom twice in a row); everything else is
        rebuilt from scratch.  No best-score or timing fields exist for this
        game.
        """
        previous_answer = ""
        if isinstance(previous_view, dict):
            candidate = previous_view.get("answer")
            if isinstance(candidate, str) and candidate in VOCABULARY:
                previous_answer = candidate
        pool = ANSWER_POOL or tuple(FALLBACK_ANSWERS)
        candidates = tuple(word for word in pool if word != previous_answer) or pool
        answer = rng.choice(candidates)
        return {
            "answer": answer,
            "guesses": [],
            "status": STATUS_PLAYING,
            "outcome": "",
            "hint_used": False,
            "seq": 1,
            "last_event": {"seq": 1, "type": "start"},
        }

    def controls(self, data):
        # The custom renderer owns the single real text input and the submit
        # button.  The shared "更多" menu still offers 提示 / 暂停 / 结束本局,
        # and the shared result area offers 再来一局 after a finish.
        return {"type": "custom", "again_label": "再来一局", "concede_label": "结束本局"}

    def ai_delay(self, data):
        """No autonomous AI turn exists for this game."""
        return None

    async def ai_turn(self, data, rng, speak):
        """Harmless if the shell ever calls it: no state change, no RNG use."""
        return Turn("成语密语没有 AI 回合，直接在输入框里猜一个四字成语吧。", "playful", generated=True)

    # ------------------------------------------------------------------ views
    def public(self, data, viewer="human"):
        """Explicit allowlist of client-safe state (never the private dict)."""
        source = data if isinstance(data, dict) else {}
        status, outcome = _status_of(source)
        history = _read_history(source)
        attempts = len(history)
        finished = status == STATUS_FINISHED
        answer = _answer_of(source)
        view = {
            "length": LENGTH,
            "max_attempts": MAX_ATTEMPTS,
            "attempts": attempts,
            "attempts_left": max(0, MAX_ATTEMPTS - attempts),
            "guesses": [_public_guess(entry, index) for index, entry in enumerate(history)],
            "status": status,
            "finished": finished,
            "outcome": outcome if finished else "",
            "next": "finished" if finished else "human",
            "last_event": _event_view(source.get("last_event")),
            "rules": _rules_view(),
        }
        # A hint is only shown while the puzzle is still open.  It is one fixed
        # position of the answer and never the whole secret.
        if not finished and answer and source.get("hint_used") is True:
            view["hint"] = _hint_line(answer)
        # The answer is revealed only after a win or an exhausted puzzle.  A
        # conceded (stopped) game stays hidden.
        if finished and outcome in REVEAL_OUTCOMES and answer:
            view["answer"] = answer
        return view

    def opening(self, data):
        return Turn(
            f"成语密语开始啦！这一局藏着一个四字成语，你有 {MAX_ATTEMPTS} 次机会。"
            "在下方输入框填一个四字成语，按 Enter 或点“提交”。每次提交后，每一格都会给出线索："
            "绿色表示位置和字都正确，黄色表示字对但位置不对，灰色表示答案里没有这个字；"
            "重复字按答案里剩余的字数计算，多出来的重复字会变灰。"
            "猜过的词不能重复提交，也不会扣次数；每个合法猜测都会消耗一次机会。"
            "需要帮忙时，可以在“更多”里看提示或结束本局。",
            "playful", generated=True)

    def instructions(self, data):
        return (
            "成语密语（idiom_wordle）是单人/多人同乐的猜词游戏：服务端用 rng.choice 从只读词库"
            f"（idioms.WORDS 过滤后共 {len(VOCABULARY)} 个四字成语）中随机选一个四字成语作为答案。"
            f"每局最多 {MAX_ATTEMPTS} 次猜测，提交内容是一个四字成语字符串，也接受 JSON "
            '{"guess": "XXXX"}。猜词必须正好四个汉字且在本局词库中；空输入、长度不对/非汉字、坏 JSON、'
            "缺 guess 字段、非词库词、重复猜同一个词都会被友好拒绝，不消耗尝试、不改动状态。"
            "每次合法猜测按标准 Wordle 计分：先标出位置和字都正确的 exact（绿），"
            "再按答案里剩余字符的计数从左到右标出字对但位置不对的 present（黄），其余 absent（灰）；"
            "重复字按剩余个数计数，不会多标。猜中（四个 exact）立即结束：status=finished、"
            "outcome=puzzle_win；第 6 次仍未猜中则 status=finished、outcome=puzzle_over；"
            "在“更多”里结束本局（concede）得到 status=finished、outcome=stopped，且不会揭晓答案。"
            "提示（hint）固定揭示答案第 2 个字，不消耗尝试或随机数，重复查看结果相同，也不会透露完整答案。"
            "公开视图只包含 length、max_attempts、attempts、attempts_left、guesses、status、finished、"
            "outcome、next、last_event、rules，以及进行中看过的 hint；只有 outcome 为 puzzle_win 或 "
            "puzzle_over 时才出现 answer，stopped 不揭晓答案。"
            "next 进行中恒为 human、终局为 finished；本游戏没有 AI 回合、没有 ai_delay、不调度 AI，"
            "也没有计时或最佳纪录。restart 会换一个新成语（尽量避开上一局公开过的答案）、"
            "清空猜测与提示并回到 playing。网页输入框按 Unicode 字符计数限制 4 个字，支持中文输入法；"
            "按 Enter 或点“提交”只调用 api.move(四字成语字符串)。"
        )

    # ------------------------------------------------------------------ moves
    def advance(self, data, text, rng):
        if not isinstance(data, dict):
            return Turn("这一局的数据有点问题，暂时没法核对猜测。可以点“再来一局”开一局新的。",
                        "playful", generated=True)
        answer = _answer_of(data)
        if not answer:
            return Turn("这一局的答案数据有点问题，暂时没法继续。可以点“再来一局”重新开始。",
                        "playful", generated=True)
        status, outcome = _status_of(data)
        history = _read_history(data)
        if status == STATUS_FINISHED:
            if outcome == "puzzle_win":
                return Turn(f"这一局已经猜中啦，答案是「{answer}」。想再玩可以点“再来一局”。",
                            "impressed", True, "puzzle_win", generated=True)
            if outcome == "puzzle_over":
                return Turn(f"这一局已经结束了，答案是「{answer}」。想再玩可以点“再来一局”。",
                            "playful", True, "puzzle_over", generated=True)
            return Turn("这一局已经收起来了。想继续时点“再来一局”，会换一个新成语。",
                        "relaxed", True, "stopped", generated=True)
        if len(history) >= MAX_ATTEMPTS:
            return Turn("这一局已经猜满 6 次了，但状态有点不对。可以点“再来一局”重新开始。",
                        "playful", generated=True)

        try:
            guess = validate_guess(text)
        except WordleInputError as error:
            return Turn(error.message, "playful", generated=True)

        seen = {entry["guess"] for entry in history}
        if guess in seen:
            return Turn(f"「{guess}」已经猜过了，换一个成语试试；这次不计次数。",
                        "playful", generated=True)

        marks = evaluate_guess(answer, guess)
        attempts = len(history) + 1
        entry = {"guess": guess, "marks": marks}
        seq = _next_seq(data, history)
        exact = marks.count("exact")
        present = marks.count("present")
        correct = guess == answer

        data["guesses"] = [*history, entry]
        data["seq"] = seq
        data["status"] = STATUS_PLAYING
        data["outcome"] = ""

        if correct:
            data["status"] = STATUS_FINISHED
            data["outcome"] = "puzzle_win"
            data["last_event"] = {"seq": seq, "type": "win", "attempt": attempts, "marks": list(marks)}
            if attempts == MAX_ATTEMPTS:
                facts = (f"猜中了！第 {attempts} 次压线猜出「{answer}」，太稳了。想再玩可以点“再来一局”。")
            else:
                facts = f"猜中了！第 {attempts} 次就猜出了「{answer}」。想再玩可以点“再来一局”。"
            return Turn(facts, "impressed", True, "puzzle_win", generated=True)

        if attempts >= MAX_ATTEMPTS:
            data["status"] = STATUS_FINISHED
            data["outcome"] = "puzzle_over"
            data["last_event"] = {"seq": seq, "type": "lose", "attempt": attempts, "marks": list(marks)}
            return Turn(
                f"六次机会用完啦，这次没猜中。答案是「{answer}」。想再玩可以点“再来一局”。",
                "playful", True, "puzzle_over", generated=True)

        data["last_event"] = {"seq": seq, "type": "guess", "attempt": attempts, "marks": list(marks)}
        left = MAX_ATTEMPTS - attempts
        summary = (f"位置正确 {exact} 个，字对但位置不对 {present} 个，"
                   f"其余 {LENGTH - exact - present} 个不在答案里")
        facts = f"第 {attempts} 次猜测「{guess}」：{summary}。还剩 {left} 次机会。"
        if exact == LENGTH - 1:
            facts += "就差一个字，再想想！"
        elif left == 1:
            facts += "最后一次机会，稳一稳。"
        else:
            facts += "继续找找线索。"
        return Turn(facts, "playful", generated=True)

    def hint(self, data):
        """Read-only hint: one fixed position, no attempt/RNG cost, stable."""
        if not isinstance(data, dict):
            return Turn("这一局的数据有点问题，暂时没有提示。可以点“再来一局”重新开始。",
                        "playful", generated=True)
        status, outcome = _status_of(data)
        if status == STATUS_FINISHED:
            if outcome in REVEAL_OUTCOMES:
                return Turn("这一局已经结束啦，不用再提示了。想玩可以点“再来一局”。",
                            "playful", generated=True)
            return Turn("这一局已经收起来了。想继续时点“再来一局”，我会换一个新成语。",
                        "relaxed", generated=True)
        answer = _answer_of(data)
        if not answer:
            return Turn("这一局的答案数据有点问题，暂时没有提示。可以点“再来一局”重新开始。",
                        "playful", generated=True)
        data["hint_used"] = True
        line = _hint_line(answer)
        return Turn(
            f"给你一条不扣次数的线索：{line} 重复查看不会多透露，继续猜猜看。",
            "playful", generated=True)

    def concede(self, data):
        """End the round as ``stopped`` without revealing the answer or a win."""
        if not isinstance(data, dict):
            return Turn("这一局先收起来了。想继续时点“再来一局”，会换一个新成语。",
                        "relaxed", True, "stopped", generated=True)
        status, outcome = _status_of(data)
        answer = _answer_of(data)
        if status == STATUS_FINISHED:
            if outcome == "puzzle_win" and answer:
                return Turn(f"这一局已经猜中啦，答案是「{answer}」，不用再收尾。想再玩可以点“再来一局”。",
                            "impressed", True, "puzzle_win", generated=True)
            if outcome == "puzzle_over" and answer:
                return Turn(f"这一局已经结束啦，答案是「{answer}」。想再玩可以点“再来一局”。",
                            "playful", True, "puzzle_over", generated=True)
            return Turn("这一局已经收起来了。想继续时点“再来一局”，会换一个新成语。",
                        "relaxed", True, "stopped", generated=True)
        history = _read_history(data)
        attempts = len(history)
        seq = _next_seq(data, history)
        data["status"] = STATUS_FINISHED
        data["outcome"] = "stopped"
        data["seq"] = seq
        data["last_event"] = {"seq": seq, "type": "concede"}
        left = max(0, MAX_ATTEMPTS - attempts)
        return Turn(
            f"这一局先收在这里：已经猜了 {attempts} 次，还剩 {left} 次机会没用。"
            "想继续时点“再来一局”，会换一个新成语。",
            "relaxed", True, "stopped", generated=True)

    # ---------------------------------------------------------------- bridge
    def describe_action(self, data, text):
        """Short activity line; never echoes the hidden answer or long noise."""
        try:
            guess = extract_guess(text)
        except WordleInputError:
            return "尝试提交成语密语猜测（输入无效）"
        if _HAN4_RE.fullmatch(guess):
            return f"提交成语密语猜测「{guess}」"
        return "尝试提交成语密语猜测（输入无效）"

    def scene_details(self, view):
        """Factual projection from an already-public view; never exposes answer."""
        if not isinstance(view, dict) or not view:
            return None
        status = STATUS_FINISHED if view.get("status") == STATUS_FINISHED else STATUS_PLAYING
        outcome = view.get("outcome") if status == STATUS_FINISHED else ""
        if outcome not in OUTCOMES:
            outcome = ""
        attempts = view.get("attempts")
        if type(attempts) is not int or attempts < 0:
            attempts = 0
        attempts = min(attempts, MAX_ATTEMPTS)
        attempts_left = max(0, MAX_ATTEMPTS - attempts)
        hint = view.get("hint") if isinstance(view.get("hint"), str) else ""
        last_guess = ""
        last_marks = []
        raw_guesses = view.get("guesses")
        if isinstance(raw_guesses, (list, tuple)) and raw_guesses:
            last = raw_guesses[-1]
            if isinstance(last, dict):
                candidate = last.get("guess")
                if isinstance(candidate, str) and _HAN4_RE.fullmatch(candidate):
                    last_guess = candidate
                marks = last.get("marks")
                if (isinstance(marks, (list, tuple)) and len(marks) == LENGTH
                        and all(isinstance(mark, str) and mark in STATE_SET for mark in marks)):
                    last_marks = list(marks)
        # The winning guess is the answer itself.  Keep the committed scene free
        # of the secret even after a win; only the public view reveals it.
        if status == STATUS_FINISHED and outcome == "puzzle_win":
            last_guess = ""
            last_marks = []

        if status == STATUS_FINISHED:
            if outcome == "puzzle_win":
                progress = "已猜中"
                summary = f"成语密语：已猜 {attempts} 次，挑战完成。"
                last_result = "猜中了成语"
            elif outcome == "puzzle_over":
                progress = "机会用完"
                summary = f"成语密语：{MAX_ATTEMPTS} 次机会用完，挑战结束。"
                last_result = "六次机会用完，没有猜中"
            else:
                progress = "已结束"
                summary = f"成语密语：已猜 {attempts} 次后收起了这一局。"
                last_result = "主动结束了这一局"
        else:
            progress = "进行中"
            summary = f"成语密语：已猜 {attempts} 次，还剩 {attempts_left} 次机会。"
            if attempts == 0:
                last_result = "刚刚开局，还没有猜测"
            elif last_guess and last_marks:
                last_result = (f"上一次猜「{last_guess}」：位置正确 {last_marks.count('exact')} 个，"
                               f"字对位置不对 {last_marks.count('present')} 个")
            else:
                last_result = f"已经猜了 {attempts} 次"

        return {
            "summary": summary,
            "attempts": attempts,
            "attempts_left": attempts_left,
            "status": status,
            "outcome": outcome,
            "progress": progress,
            "last_result": last_result,
            "last_guess": last_guess,
            "hint": hint,
        }
