"""数字炸弹 (Number Bomb): one hidden integer, a shrinking safe range and two seats.

Rules
-----
Every round draws one hidden integer ``bomb`` from ``1..100`` with the injected
``rng`` (exactly one ``randint(1, 100)`` call at ``start`` / ``restart``).  The
public safe range starts as ``[1, 100]``.  The side to move chooses one integer
inside that range:

* guessing the bomb loses immediately – the opponent wins;
* a miss shrinks the range: ``guess > bomb`` sets ``high = guess - 1`` (recorded
  as ``safe-high``, "guessed too high"), ``guess < bomb`` sets
  ``low = guess + 1`` (recorded as ``safe-low``, "guessed too low");
* ``next`` toggles after every accepted guess.  When ``low == high`` the only
  legal guess is the bomb itself, so the side to move is forced to guess it and
  lose (conceding leads to the same winner).  A miss always removes at least
  one legal number, so a round can never loop or be skipped forever.

Solo: the user (``next == "human"``) moves first, the local AI partner
(``next == "ai"``) answers automatically with a midpoint strategy – an even
number of candidates is split by one ``rng.randint(0, 1)`` draw between the two
middle values, an odd count takes the unique middle.  No model is ever asked.

PvP (core injects ``data["pvp"] = True`` and ``data["seat_names"]``): seat 0 is
``"human"`` and moves first, seat 1 is ``"ai"`` and moves second.  ``advance``
always acts for whichever side ``data["next"]`` names – the room shell is what
rejects out-of-turn seats.  Outcomes stay from seat 0's point of view:
``user_won`` = seat 0 wins, ``bot_won`` = seat 1 wins.  ``ai_delay`` is ``None``
and ``ai_turn`` is a harmless no-op in PvP.  ``concede`` forfeits for the side
to move (the other seat wins) and never overwrites an already finished result.

The browser only sees :meth:`NumberBombGame.public`, an explicit allowlist.
``bomb``, the RNG state and the private history list never leave this module;
public history is trimmed to the last ``HISTORY_LIMIT`` guesses and rebuilt from
allowlisted fields.  ``last_event`` carries no bomb value either – a hit is only
visible as ``result == "bomb"`` on the guess that ends the round.
"""

import json
import re

from .game_api import CASUAL_GAMES, Game, Turn

MIN_NUMBER = 1
MAX_NUMBER = 100
START_LOW = MIN_NUMBER
START_HIGH = MAX_NUMBER
HISTORY_LIMIT = 10
AI_DELAY = 0.9
MAX_PAYLOAD = 240
MAX_DIGITS = 6

STATUSES = ("playing", "user_won", "bot_won", "stopped")
TERMINAL = frozenset(("user_won", "bot_won", "stopped"))
RESULTS = ("safe-high", "safe-low", "bomb")
EVENT_TYPES = ("start", "safe", "bomb", "concede", "stopped")
PAYLOAD_KEYS = frozenset(("number",))
PLAIN_INTEGER = re.compile(r"[0-9]{1,%d}" % MAX_DIGITS)
SEAT_FALLBACK = ("玩家 1", "玩家 2")


# --------------------------------------------------------------------- helpers
def _is_plain_int(value):
    """True for a real ``int``; bools, floats, strings and subclasses fail."""
    return type(value) is int


def _safe_range(data):
    """Return a trustworthy ``(low, high)``; corrupt input falls back to 1..100."""
    if isinstance(data, dict):
        low, high = data.get("low"), data.get("high")
        if (_is_plain_int(low) and _is_plain_int(high)
                and START_LOW <= low <= high <= START_HIGH):
            return low, high
    return START_LOW, START_HIGH


def _valid_state(data):
    """Whether *data* is a complete, consistent rule state safe to mutate."""
    if not isinstance(data, dict):
        return False
    bomb, low, high = data.get("bomb"), data.get("low"), data.get("high")
    if not _is_plain_int(bomb) or not START_LOW <= bomb <= START_HIGH:
        return False
    if not (_is_plain_int(low) and _is_plain_int(high)):
        return False
    if not START_LOW <= low <= bomb <= high <= START_HIGH:
        return False
    return data.get("next") in ("human", "ai") and data.get("status") in STATUSES


def _safe_status(data):
    status = data.get("status") if isinstance(data, dict) else None
    return status if status in STATUSES else "playing"


def _safe_next(data):
    return "ai" if isinstance(data, dict) and data.get("next") == "ai" else "human"


def _safe_count(data):
    value = data.get("guess_count") if isinstance(data, dict) else None
    if _is_plain_int(value) and value >= 0:
        return value
    history = data.get("history") if isinstance(data, dict) else None
    return len(history) if isinstance(history, list) else 0


def _draw_bomb(rng):
    """Draw the hidden bomb with the injected RNG, tolerating hostile RNGs."""
    fallback = (START_LOW + START_HIGH) // 2
    try:
        value = rng.randint(START_LOW, START_HIGH)
    except Exception:
        return fallback
    if _is_plain_int(value) and START_LOW <= value <= START_HIGH:
        return value
    if _is_plain_int(value):
        span = MAX_NUMBER - MIN_NUMBER + 1
        return MIN_NUMBER + (value - MIN_NUMBER) % span
    return fallback


def _clean_seat_names(value):
    """Return exactly two trimmed seat names, keeping blanks as blanks."""
    names = []
    if isinstance(value, (list, tuple)):
        for item in list(value)[:2]:
            names.append(item.strip() if isinstance(item, str) and item.strip() else "")
    while len(names) < 2:
        names.append("")
    return names


def _seat_names(data):
    """Display names for seat 0/1, falling back to 玩家 1 / 玩家 2."""
    raw = data.get("seat_names") if isinstance(data, dict) else None
    names = _clean_seat_names(raw)
    return [names[0] or SEAT_FALLBACK[0], names[1] or SEAT_FALLBACK[1]]


def parse_guess(text):
    """Return the integer carried by *text*, or ``None`` when it is malformed.

    Accepted shapes: a plain ASCII digit string (``"37"``, surrounding
    whitespace ignored, at most six digits), a JSON object ``{"number": 37}``
    with exactly that one field, or an already-decoded dict of the same shape.
    The value has to be a real integer: ``50.0``, ``"50"``, ``true``, negative
    numbers, unknown/extra fields, arrays and malformed JSON all return
    ``None``.  Range checks happen in :meth:`NumberBombGame.advance` against the
    current public range.
    """
    payload = text
    if isinstance(text, str):
        raw = text.strip()
        if not raw or len(raw) > MAX_PAYLOAD:
            return None
        if raw.startswith("{"):
            try:
                payload = json.loads(raw)
            except (ValueError, RecursionError):
                return None
        else:
            if not PLAIN_INTEGER.fullmatch(raw):
                return None
            return int(raw)
    if not isinstance(payload, dict) or set(payload) != PAYLOAD_KEYS:
        return None
    number = payload.get("number")
    return number if _is_plain_int(number) else None


def _history_view(raw):
    """Allowlisted copy of the latest guesses (never the private list itself)."""
    if not isinstance(raw, list):
        return []
    entries = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        guess, seat, result = item.get("guess"), item.get("seat"), item.get("result")
        if not _is_plain_int(guess) or not START_LOW <= guess <= START_HIGH:
            continue
        if not _is_plain_int(seat) or seat not in (0, 1) or result not in RESULTS:
            continue
        seq = item.get("seq")
        entry = {
            "seq": seq if _is_plain_int(seq) and seq >= 0 else len(entries) + 1,
            "seat": seat,
            "guess": guess,
            "result": result,
        }
        low, high = item.get("low"), item.get("high")
        if (_is_plain_int(low) and _is_plain_int(high)
                and START_LOW <= low <= high <= START_HIGH):
            entry["low"], entry["high"] = low, high
        entries.append(entry)
    return entries[-HISTORY_LIMIT:]


def _event_view(raw):
    """Allowlisted copy of the last rule event; unknown shapes become ``start``."""
    base = {"seq": 0, "type": "start"}
    if not isinstance(raw, dict):
        return base
    kind = raw.get("type")
    if kind not in EVENT_TYPES:
        return base
    seq = raw.get("seq")
    view = {"seq": seq if _is_plain_int(seq) and seq >= 0 else 0, "type": kind}
    seat = raw.get("seat")
    if _is_plain_int(seat) and seat in (0, 1):
        view["seat"] = seat
    guess = raw.get("guess")
    if _is_plain_int(guess) and START_LOW <= guess <= START_HIGH:
        view["guess"] = guess
    if raw.get("result") in RESULTS:
        view["result"] = raw["result"]
    low, high = raw.get("low"), raw.get("high")
    if (_is_plain_int(low) and _is_plain_int(high)
            and START_LOW <= low <= high <= START_HIGH):
        view["low"], view["high"] = low, high
    if raw.get("outcome") in ("user_won", "bot_won"):
        view["outcome"] = raw["outcome"]
    return view


class NumberBombGame(Game):
    """数字炸弹: hidden 1..100 bomb, shrinking range, solo AI + two-seat PvP."""

    name = "数字炸弹"
    short_name = "数字炸弹"
    aliases = (
        "数字炸弹", "number bomb", "numberbomb", "number_bomb", "bomb",
        "拆弹", "猜炸弹", "数字爆破", "拆弹专家",
    )
    description = (
        "一颗藏在 1～100 里的数字炸弹，轮流猜数、范围越缩越窄；"
        "猜中炸弹的人出局，对方获胜。单人挑战 AI，或双人轮流拆弹。"
    )
    icon = "炸"
    category = CASUAL_GAMES
    duration = "1–3 分钟"
    web_script = "games/number-bomb.js"
    companion_speech = False
    player_roles = {
        "human": "用户玩家，先手猜数",
        "ai": "你，AI伙伴，后手猜数",
    }
    quick_messages = (
        ("现在什么局势？", "现在数字炸弹的安全区缩到哪了？简单说说局势和我的下一步思路，别透露炸弹。"),
        ("给我点思路", "帮我分析一下当前安全区和已经猜过的数字，给点拆弹思路，但别直接替我猜。"),
        ("稳住别慌", "数字炸弹越缩越小了，陪我聊两句放松一下，别剧透炸弹。"),
    )
    AI_DELAY = AI_DELAY

    # ------------------------------------------------------------------ pvp
    @staticmethod
    def _is_pvp(data):
        """Whether this room is a two-seat PvP match (core injects ``pvp``)."""
        return isinstance(data, dict) and data.get("pvp") is True

    @classmethod
    def _seat_names(cls, data):
        """Human-readable names for seat 0 (first) and seat 1 (second)."""
        return _seat_names(data)

    # -------------------------------------------------------------- lifecycle
    def start(self, config, rng):
        """Start a fresh round: draw a hidden bomb and reset the range."""
        return self._new_state(config, rng)

    def restart(self, config, rng, previous_view):
        """Start a fresh round; only ``pvp``/``seat_names`` survive a rematch."""
        options = dict(config) if isinstance(config, dict) else {}
        previous = previous_view if isinstance(previous_view, dict) else {}
        if "pvp" not in options and previous.get("pvp") is True:
            options["pvp"] = True
        if options.get("pvp") is True:
            names = _clean_seat_names(options.get("seat_names"))
            if not any(names):
                names = _clean_seat_names(previous.get("seat_names"))
                if any(names):
                    options["seat_names"] = names
        return self._new_state(options, rng)

    def _new_state(self, config, rng):
        bomb = _draw_bomb(rng)
        data = {
            "bomb": bomb,
            "low": START_LOW,
            "high": START_HIGH,
            "next": "human",
            "status": "playing",
            "guess_count": 0,
            "history": [],
            "seq": 0,
            "last_event": {"seq": 0, "type": "start"},
        }
        if isinstance(config, dict) and config.get("pvp") is True:
            data["pvp"] = True
            names = _clean_seat_names(config.get("seat_names"))
            if any(names):
                data["seat_names"] = names
        return data

    def controls(self, data):
        return {"type": "custom", "again_label": "再来一局", "concede_label": "认输"}

    # ---------------------------------------------------------------- copy
    def opening(self, data):
        low, high = _safe_range(data)
        if self._is_pvp(data):
            first, second = self._seat_names(data)
            return Turn(
                f"双人数字炸弹开始：{first} 先手，{second} 后手。"
                f"系统已在 {MIN_NUMBER}～{MAX_NUMBER} 里藏好一颗整数炸弹，当前安全区是 {low}～{high}。"
                "两位轮流猜安全区里的一个整数：猜中炸弹的一方立即出局，另一方获胜；"
                "没猜中时，范围会收缩到炸弹所在的那一侧。只剩一个数字时，轮到的一方只能猜它并出局。"
                f"{first} 先请。",
                generated=True,
            )
        return Turn(
            f"数字炸弹开始啦：我在 {MIN_NUMBER}～{MAX_NUMBER} 里藏了一颗整数炸弹，当前安全区是 {low}～{high}。"
            "你每次猜一个范围内的整数：猜中炸弹就出局，猜偏了我会告诉你猜高了还是猜低了，并把范围收紧。"
            "只剩一个数字时，轮到谁谁就只能猜它并出局。你先来，敢不敢从中间开始？",
            "playful", generated=True,
        )

    def instructions(self, data):
        pvp = self._is_pvp(data)
        low, high = _safe_range(data)
        if pvp:
            first, second = self._seat_names(data)
            who = (f"双人数字炸弹：{first} 是席 0（先手，data.next == \"human\"），"
                   f"{second} 是席 1（后手，data.next == \"ai\"），双方轮流猜数。")
        else:
            who = "单人数字炸弹：用户先手（data.next == \"human\"），AI 伙伴后手（data.next == \"ai\"），轮流猜数。"
        common = (
            "每局开始时由服务端 rng 在 "
            f"{MIN_NUMBER}～{MAX_NUMBER} 里选一个隐藏整数作为炸弹，当前安全区是 {low}～{high}，"
            f"初始范围固定为 {START_LOW}～{START_HIGH}。"
            "当前方每次只能猜安全区内的一个整数：猜中炸弹，猜者立即输、对方获胜；猜偏了范围按方向收缩——"
            "猜的数比炸弹大（猜测偏高）则 high 改为 guess-1，结果记作 safe-high；"
            "猜的数比炸弹小（猜测偏低）则 low 改为 guess+1，结果记作 safe-low；随后轮到对方。"
            "每猜一次，范围内至少少一个数；当 low==high 时唯一合法猜测就是炸弹，轮到的一方只能猜它并出局"
            "（认输也会由对方获胜），所以一局一定会在有限步内结束，不存在跳过或无限循环。"
            "输入：网页输入框直接填一个纯数字字符串（如 37），或提交 JSON {\"number\": 37}；"
            "只接受 number 一个字段（已解码的同形字典也可）。JSON 中的值必须是整数；"
            "空串、坏 JSON、数组、未知或额外字段、小数、布尔、字符串数字、0、负数、超过 100 以及不在当前安全区里的数字"
            "都会被拒绝并返回说明：不改变任何状态、不消耗随机数、不计猜测次数。"
        )
        mode_solo = (
            "单人：轮到用户（next==human）才接受猜测；轮到伙伴（next==ai）时的输入只会得到稍候提示，不改状态。"
            "伙伴自动猜数时取安全区中点；候选个数为偶数时用 rng 在两个中点中随机选一个，为奇数时取唯一中点，绝不调用模型。"
            "终局：猜中炸弹后 status/outcome 为 user_won（用户胜）或 bot_won（伙伴胜）；主动认输为 stopped，"
            "已终局再认输不会覆盖原结果。"
        )
        mode_pvp = (
            "双人：advance 只作用于当前行动方——next==human 即席 0，next==ai 即席 1；猜完 next 切换到另一方。"
            "越席提交由房间核心按座位拒绝，本模块不接收任何座位声明；双人模式不会自动代猜，也不会调用模型。"
            "终局：猜中炸弹后 status/outcome 为 user_won（席 0 胜）或 bot_won（席 1 胜）。"
            "双人认输：当前行动方 forfeit，对方获胜（席 0 认输 → bot_won，席 1 认输 → user_won），"
            "已终局再认输不会覆盖原结果；双人认输不会得到 stopped。"
        )
        tail = (
            "提示：只基于公开安全区给出中点建议（偶数个候选时提示两个中点），不改状态、不消耗 rng、不保证安全、不泄露炸弹。"
            "再来一局：rng 重新选炸弹并清空范围、历史与猜测次数；只从 config 或上一局公开视图读取 pvp 与 seat_names 保留双人信息。"
            "公开字段：low、high、range、range_size、guess_count、history（最近 10 次猜测：seq/seat/guess/result/low/high）、"
            "history_total、last_event、next、status、outcome、finished、rules；双人时追加 pvp=True、seat_names、sides。"
            "公开视图永远不含 bomb、rng 或内部历史引用；炸弹只在猜中那一手的 guess（result==bomb）中体现。"
        )
        return who + common + (mode_pvp if pvp else mode_solo) + tail

    def describe_action(self, data, text):
        guess = parse_guess(text)
        if guess is None:
            return "尝试输入一个无效的数字（已忽略）"
        source = data if isinstance(data, dict) else {}
        status = source.get("status")
        if status in TERMINAL:
            return f"想再猜 {guess}（本局已结束）"
        if not _valid_state(source):
            return f"猜 {guess}"
        low, high = source["low"], source["high"]
        seat = 1 if source.get("next") == "ai" else 0
        if self._is_pvp(source):
            who = f"{self._seat_names(source)[seat]}（{'先手' if seat == 0 else '后手'}）"
        else:
            who = "你" if seat == 0 else "伙伴"
        if not low <= guess <= high:
            return f"{who}猜了范围外的 {guess}（没有生效）"
        return f"{who}猜 {guess}"

    # ---------------------------------------------------------------- public
    def public(self, data, viewer="human"):
        """Explicit allowlist of client-safe fields; everything is copied."""
        source = data if isinstance(data, dict) else {}
        low, high = _safe_range(source)
        status = _safe_status(source)
        next_turn = _safe_next(source)
        pvp = self._is_pvp(source)
        count = _safe_count(source)
        view = {
            "low": low,
            "high": high,
            "range": [low, high],
            "range_size": high - low + 1,
            "guess_count": count,
            "history": _history_view(source.get("history")),
            "history_total": count,
            "last_event": _event_view(source.get("last_event")),
            "next": next_turn,
            "status": status,
            "outcome": status if status in TERMINAL else "",
            "finished": status in TERMINAL,
            "rules": self.instructions(source),
        }
        if pvp:
            view["pvp"] = True
            view["seat_names"] = self._seat_names(source)
            view["sides"] = ["先手", "后手"]
        return view

    # ---------------------------------------------------------------- moves
    def advance(self, data, text, rng):
        """Accept one guess from the side to move; invalid input mutates nothing."""
        if not _valid_state(data):
            return Turn("这局数字炸弹的状态还不完整，点“再来一局”重新藏一颗炸弹吧。", generated=True)
        status = data["status"]
        if status in TERMINAL:
            if status == "stopped":
                return Turn("这一局已经收起来了，想继续可以点“再来一局”重新藏一颗炸弹。", "relaxed", generated=True)
            return Turn("这一局已经结束了，想再玩可以点“再来一局”重新藏一颗炸弹。", "relaxed", generated=True)
        pvp = self._is_pvp(data)
        if not pvp and data["next"] == "ai":
            return Turn("等伙伴猜完这一手，再轮到你；现在这一步没有生效。", generated=True)
        guess = parse_guess(text)
        if guess is None:
            return Turn(
                "没认出这次输入。请直接填一个整数（例如 37），或提交 {\"number\": 37}；"
                "空值、小数、布尔、额外字段和坏 JSON 都不会生效。",
                generated=True,
            )
        low, high = data["low"], data["high"]
        if not low <= guess <= high:
            if pvp:
                return Turn(
                    f"现在安全区是 {low}～{high}，只能猜这个范围里的整数；"
                    f"{guess} 不在范围内，这次没有生效。",
                    generated=True,
                )
            return Turn(
                f"现在安全区是 {low}～{high}，只能猜这个范围里的整数；"
                f"你猜的 {guess} 不在范围内，这次没有生效。",
                generated=True,
            )
        return self._apply_guess(data, guess)

    def _apply_guess(self, data, guess):
        """Apply a well-formed, in-range guess for ``data["next"]``."""
        bomb = data["bomb"]
        low, high = data["low"], data["high"]
        pvp = self._is_pvp(data)
        seat = 1 if data["next"] == "ai" else 0
        names = self._seat_names(data)
        raw_history = data.get("history")
        history = list(raw_history) if isinstance(raw_history, list) else []
        existing_count = data.get("guess_count")
        count = (existing_count if _is_plain_int(existing_count) and existing_count >= 0
                 else len(history)) + 1
        existing_seq = data.get("seq")
        seq = (existing_seq if _is_plain_int(existing_seq) and existing_seq >= 0
               else len(history)) + 1
        data["guess_count"] = count
        data["seq"] = seq

        if guess == bomb:
            outcome = "bot_won" if seat == 0 else "user_won"
            data["status"] = outcome
            data["next"] = "ai" if outcome == "bot_won" else "human"
            history.append({"seq": seq, "seat": seat, "guess": guess, "result": "bomb",
                            "low": low, "high": high})
            data["history"] = history
            data["last_event"] = {"seq": seq, "type": "bomb", "seat": seat, "guess": guess,
                                  "result": "bomb", "low": low, "high": high}
            if pvp:
                loser, winner = names[seat], names[1 - seat]
                facts = (f"{loser} 猜了 {guess} —— 正中炸弹！{loser} 出局，这局由 {winner} 拿下。"
                         "点“再来一局”可以再战一盘。")
                feeling = "relaxed"
            elif seat == 0:
                facts = (f"你猜了 {guess} —— 正中炸弹！这局你出局，伙伴拿下这一局。"
                         "点“再来一局”再试一次吧。")
                feeling = "relaxed"
            else:
                facts = (f"伙伴猜了 {guess} —— 正中炸弹！伙伴出局，这局你赢了！"
                         "点“再来一局”再来一局吧。")
                feeling = "impressed"
            return Turn(facts, feeling, True, outcome, generated=True)

        if guess > bomb:
            data["high"] = guess - 1
            result = "safe-high"
            direction = "猜高了——炸弹比它小"
            narrow = data["high"] - data["low"] <= 4
        else:
            data["low"] = guess + 1
            result = "safe-low"
            direction = "猜低了——炸弹比它大"
            narrow = data["high"] - data["low"] <= 4
        new_low, new_high = data["low"], data["high"]
        data["next"] = "human" if seat == 1 else "ai"
        next_seat = 1 - seat
        history.append({"seq": seq, "seat": seat, "guess": guess, "result": result,
                        "low": new_low, "high": new_high})
        data["history"] = history
        data["last_event"] = {"seq": seq, "type": "safe", "seat": seat, "guess": guess,
                              "result": result, "low": new_low, "high": new_high}

        if pvp:
            facts = (f"{names[seat]} 猜了 {guess}，{direction}，范围缩到 {new_low}～{new_high}。"
                     f"轮到 {names[next_seat]}。")
            if new_low == new_high:
                facts += f"安全区只剩 {new_low} 这一个数字了，轮到的一方只能猜它并出局。"
        elif seat == 0:
            facts = f"你猜了 {guess}，{direction}，范围缩到 {new_low}～{new_high}。"
            facts += ("安全区只剩一个数字了，轮到伙伴只能猜它并出局。"
                      if new_low == new_high else "轮到伙伴了。")
        else:
            facts = f"伙伴猜了 {guess}，{direction}，范围缩到 {new_low}～{new_high}。"
            facts += ("安全区只剩一个数字了，轮到你了，只能猜它并出局。"
                      if new_low == new_high else "轮到你了。")
        feeling = "nervous" if (new_low == new_high or narrow) else "playful"
        return Turn(facts, feeling, False, "", generated=True)

    # ------------------------------------------------------------------ AI
    def ai_delay(self, data):
        """Seconds until the partner's automatic guess; never in PvP."""
        if self._is_pvp(data):
            return None
        if not _valid_state(data):
            return None
        if data["status"] != "playing" or data["next"] != "ai":
            return None
        return self.AI_DELAY

    def _ai_guess(self, data, rng):
        """Midpoint strategy: random between the two middles for even windows."""
        low, high = data["low"], data["high"]
        count = high - low + 1
        middle = (low + high) // 2
        if count <= 1:
            return low
        if count % 2 == 0:
            try:
                pick = rng.randint(0, 1)
            except Exception:
                pick = 0
            if not _is_plain_int(pick):
                pick = 0
            return middle + 1 if pick % 2 == 1 else middle
        return middle

    async def ai_turn(self, data, rng, speak):
        """Play one local midpoint guess for the partner; ``speak`` is never used."""
        if self._is_pvp(data):
            return Turn("双人对战由两位玩家轮流猜数，不需要自动代猜。", generated=True)
        if not _valid_state(data):
            return Turn("这局数字炸弹的状态还不完整，点“再来一局”重新藏一颗炸弹吧。", generated=True)
        if data["status"] != "playing":
            return Turn("这一局已经结束了，点“再来一局”可以重新开始。", "relaxed", generated=True)
        if data["next"] != "ai":
            return Turn("轮到你猜了，在安全区里填一个整数吧。", generated=True)
        return self._apply_guess(data, self._ai_guess(data, rng))

    # ---------------------------------------------------------------- hint
    def hint(self, data):
        """Midpoint advice from the public range only; never mutates or leaks."""
        if not _valid_state(data):
            return Turn("现在还没有可以提示的对局，先开始一局数字炸弹吧。", generated=True)
        status = data["status"]
        if status in TERMINAL:
            if status == "stopped":
                return Turn("这一局已经收起来了，点“再来一局”重新开始后再要提示吧。", generated=True)
            return Turn("这一局已经结束了，不需要提示了；点“再来一局”可以重新开始。", generated=True)
        low, high = data["low"], data["high"]
        count = high - low + 1
        pvp = self._is_pvp(data)
        seat = 1 if data["next"] == "ai" else 0
        if low == high:
            if pvp:
                turn_name = f"轮到 {self._seat_names(data)[seat]}"
            else:
                turn_name = "轮到伙伴" if seat == 1 else "轮到你"
            return Turn(
                f"提示：安全区只剩 {low} 这一个数字了——它就是炸弹，{turn_name} 只能猜它并出局"
                "（认输也会由对方获胜）。这一步没有改动任何状态。",
                "curious", generated=True,
            )
        middle = (low + high) // 2
        target = f"{middle} 或 {middle + 1}" if count % 2 == 0 else str(middle)
        return Turn(
            f"提示：当前安全区是 {low}～{high}，共 {count} 个整数。可以优先考虑中点 {target}——"
            "即使没中，也能把范围一下缩掉近一半；当然它同样可能是炸弹，风险自担。"
            "这只是基于公开范围的建议，不会改动任何状态。",
            "curious", generated=True,
        )

    # -------------------------------------------------------------- concede
    def concede(self, data):
        """Forfeit: PvP hands the win to the other seat; solo stops the round."""
        if not _valid_state(data):
            return Turn("这一局的状态还不完整，先点“再来一局”重新开始吧。", generated=True)
        status = data["status"]
        if status in TERMINAL:
            if status == "stopped":
                return Turn("这一局已经收起来了，想继续可以点“再来一局”。",
                            "relaxed", True, "stopped", generated=True)
            return Turn("这一局已经结束了，不用再认输；想再玩可以点“再来一局”。",
                        "relaxed", True, status, generated=True)
        guess_count = _safe_count(data)
        if self._is_pvp(data):
            names = self._seat_names(data)
            loser = 1 if data["next"] == "ai" else 0
            winner = 1 - loser
            outcome = "bot_won" if loser == 0 else "user_won"
            data["status"] = outcome
            data["next"] = "ai" if winner == 1 else "human"
            existing_seq = data.get("seq")
            seq = (existing_seq if _is_plain_int(existing_seq) and existing_seq >= 0
                   else guess_count) + 1
            data["seq"] = seq
            data["last_event"] = {"seq": seq, "type": "concede", "seat": loser,
                                  "winner": winner, "outcome": outcome}
            tail = f"已经猜了 {guess_count} 次。" if guess_count else "还没开始猜。"
            return Turn(
                f"{names[loser]}认输了，这局由{names[winner]}拿下。{tail}点“再来一局”可以再战一盘。",
                "relaxed", True, outcome, generated=True,
            )
        data["status"] = "stopped"
        existing_seq = data.get("seq")
        seq = (existing_seq if _is_plain_int(existing_seq) and existing_seq >= 0
               else guess_count) + 1
        data["seq"] = seq
        data["last_event"] = {"seq": seq, "type": "stopped"}
        return Turn(
            "好，这局数字炸弹先收在这里。想再玩时点“再来一局”，我会重新藏一颗炸弹。",
            "relaxed", True, "stopped", generated=True,
        )

    # ------------------------------------------------------------- scene
    def scene_details(self, view):
        """Committed, chat-safe facts derived only from a public view."""
        if not isinstance(view, dict) or not view:
            return None
        low, high = _safe_range(view)
        status = view.get("status") if view.get("status") in STATUSES else "playing"
        next_turn = "ai" if view.get("next") == "ai" else "human"
        pvp = view.get("pvp") is True
        names = _seat_names(view) if pvp else ["用户", "AI伙伴"]
        raw_count = view.get("guess_count")
        count = raw_count if _is_plain_int(raw_count) and raw_count >= 0 else 0
        history = _history_view(view.get("history"))
        event = _event_view(view.get("last_event"))
        kind = event.get("type")
        event_seat = event.get("seat") if event.get("seat") in (0, 1) else 0
        event_guess = event.get("guess")
        event_result = event.get("result")

        if pvp:
            head = f"双人数字炸弹（{names[0]} 先手，{names[1]} 后手）"
        else:
            head = "数字炸弹"
        range_text = f"安全区 {low}～{high}"

        if status in ("user_won", "bot_won"):
            winner = 0 if status == "user_won" else 1
            loser = 1 - winner
            if pvp:
                winner_name, loser_name = names[winner], names[loser]
                if kind == "bomb":
                    ending = f"{loser_name} 猜中炸弹出局，{winner_name} 赢下这局。"
                elif kind == "concede":
                    ending = f"{loser_name} 认输，{winner_name} 赢下这局。"
                else:
                    ending = f"{winner_name} 赢下这局。"
            elif kind == "bomb":
                ending = ("伙伴猜中炸弹出局，用户赢下这局。" if winner == 0
                          else "用户猜中炸弹出局，AI伙伴赢下这局。")
            else:
                ending = ("用户赢下这局。" if winner == 0 else "AI伙伴赢下这局。")
            summary = f"{head}：{ending}共猜 {count} 次，{range_text}。"
        elif status == "stopped":
            summary = f"{head}：本局已收起，未分胜负，共猜 {count} 次，{range_text}。"
        else:
            if pvp:
                turn_text = f"轮到 {names[0 if next_turn == 'human' else 1]} 猜数"
            else:
                turn_text = "轮到用户猜数" if next_turn == "human" else "轮到AI伙伴猜数"
            summary = (f"{head}：{range_text}（共 {high - low + 1} 个整数），"
                       f"已猜 {count} 次，{turn_text}，尚未分胜负。")

        last_action = ""
        if kind == "safe" and _is_plain_int(event_guess):
            if pvp:
                who = names[event_seat]
            else:
                who = "用户" if event_seat == 0 else "AI伙伴"
            direction = "猜高了" if event_result == "safe-high" else "猜低了"
            last_action = f"{who}猜了 {event_guess}，{direction}，范围缩到 {low}～{high}。"
        elif kind == "bomb" and _is_plain_int(event_guess):
            who = names[event_seat] if pvp else ("用户" if event_seat == 0 else "AI伙伴")
            last_action = f"{who}猜了 {event_guess}，正中炸弹。"
        elif kind == "concede":
            who = names[event_seat] if pvp else "用户"
            last_action = f"{who}认输了。"
        elif kind == "stopped":
            last_action = "本局被主动收起。"
        if last_action and status == "playing":
            summary += f"最近一次：{last_action}"

        outcome = status if status in TERMINAL else ""
        details = {
            "summary": summary,
            "range": [low, high],
            "range_size": high - low + 1,
            "guess_count": count,
            "next": next_turn,
            "status": status,
            "outcome": outcome,
            "recent_guesses": history,
            "last_action": last_action,
        }
        if pvp:
            details["pvp"] = True
            details["seat_names"] = list(names)
        return details
