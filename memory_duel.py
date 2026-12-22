"""Server-side rules for 记忆对决 (Memory Duel), a two-player memory matching game.

The board is the classic 4x4 memory layout (16 cards, 8 pairs).  Two sides take
turns flipping two cards:

* the first flip stays face up and the same side flips again;
* a matching second card scores one point and the same side keeps the turn;
* a mismatching second card is shown briefly (``last_mismatch``) and then
  covered again; the other side moves next.

The eight pairs are dealt and shuffled by the supplied ``rng``.  In a solo room
the human plays against a local, honest AI that only remembers cards that have
already been revealed in the round; in a PvP room two people share the table
(``data["next"] == "human"`` is seat 0 / first player, ``"ai"`` is seat 1 /
second player).  There is no local AI in PvP.

A web move is a tiny JSON object ``{"index": 0..15}`` (row-major, 0 is the top
left card).  ``{"action": "pick", "index": n}``, ``{"row": r, "col": c}``, a
bare integer and any of those serialized as a JSON string are accepted too.
Booleans, floats, strings, out-of-range numbers, extra keys and broken JSON are
rejected without changing the state.

The browser only sees :meth:`MemoryDuelGame.public`, an explicit allowlist.  A
card's symbol is exposed only while it is matched, currently open, or part of
the most recent mismatch; every other card carries ``symbol: null``.
"""

import json

from .game_api import PUZZLE_GAMES, Game, Turn

ROWS = 4
COLS = 4
TOTAL_CARDS = ROWS * COLS
TOTAL_PAIRS = TOTAL_CARDS // 2
SYMBOLS = ("春", "夏", "秋", "冬", "梅", "兰", "竹", "菊")

SIDES = ("human", "ai")
STATUSES = ("playing", "user_won", "bot_won", "draw", "stopped")
RESULT_OUTCOMES = ("user_won", "bot_won", "draw")

#: Seconds between two solo AI flips (also the pause after a human mismatch).
AI_DELAY = 1.0

# Public view keys.  PvP views add the three seat-related fields below.
PUBLIC_KEYS = frozenset({
    "status", "finished", "outcome", "next", "turn", "scores", "pairs_found",
    "pairs_left", "total_pairs", "moves", "flips", "open", "open_index", "cards",
    "matched", "last_mismatch", "last_event", "hint", "rules",
})
PVP_PUBLIC_KEYS = PUBLIC_KEYS | {"pvp", "seat_names", "seat_scores"}


def position(index):
    """Human-readable, one-based position for a row-major card index."""
    row, col = divmod(index, COLS)
    return f"第 {row + 1} 行第 {col + 1} 列"


def parse_pick(text):
    """Return a card index (0..15) for a move payload, or ``None`` if malformed.

    Accepted forms: ``{"index": 0..15}``, ``{"action": "pick", "index": n}``,
    ``{"row": 0..3, "col": 0..3}``, a bare integer ``0..15`` and a JSON string
    containing one of those.  No other keys are tolerated.  Booleans, floats,
    numeric strings, out-of-range values and broken/oversized JSON return
    ``None`` without raising.
    """
    if isinstance(text, bool):
        return None
    if isinstance(text, int):
        return text if 0 <= text < TOTAL_CARDS else None

    if isinstance(text, dict):
        payload = text
    elif isinstance(text, str):
        raw = text.strip()
        if not raw or len(raw) > 240:
            return None
        try:
            payload = json.loads(raw)
        except (ValueError, RecursionError):
            return None
    else:
        return None

    if isinstance(payload, bool):
        return None
    if isinstance(payload, int):
        return payload if 0 <= payload < TOTAL_CARDS else None
    if not isinstance(payload, dict) or not payload or len(payload) > 8:
        return None

    keys = frozenset(payload)
    if keys == {"index"}:
        value = payload["index"]
    elif keys == {"action", "index"}:
        if payload.get("action") != "pick":
            return None
        value = payload["index"]
    elif keys == {"row", "col"}:
        row, col = payload["row"], payload["col"]
        if type(row) is not int or type(col) is not int:
            return None
        if not (0 <= row < ROWS and 0 <= col < COLS):
            return None
        return row * COLS + col
    else:
        return None

    if type(value) is not int or not 0 <= value < TOTAL_CARDS:
        return None
    return value


# --------------------------------------------------------------------- helpers
def _next_seq(data):
    value = data.get("event_seq")
    seq = value + 1 if type(value) is int and value >= 0 else 1
    data["event_seq"] = seq
    return seq


def _pvp_names(data):
    """Seat names injected by the multi-player core, with safe fallbacks."""
    raw = data.get("seat_names") if isinstance(data, dict) else None
    names = ["玩家 1", "玩家 2"]
    if isinstance(raw, (list, tuple)):
        for index in (0, 1):
            if index < len(raw) and isinstance(raw[index], str) and raw[index].strip():
                names[index] = raw[index].strip()[:24]
    return names


def _outcome_from_scores(scores):
    human = scores.get("human", 0) if isinstance(scores, dict) else 0
    ai = scores.get("ai", 0) if isinstance(scores, dict) else 0
    if type(human) is not int:
        human = 0
    if type(ai) is not int:
        ai = 0
    if human > ai:
        return "user_won"
    if human < ai:
        return "bot_won"
    return "draw"


def _safe_deck(data):
    """Return a 16-symbol deck copy, or blank symbols when the state is broken."""
    raw = data.get("cards") if isinstance(data, dict) else None
    if (isinstance(raw, list) and len(raw) == TOTAL_CARDS
            and all(isinstance(value, str) and value and len(value) <= 8 for value in raw)):
        return list(raw)
    return [""] * TOTAL_CARDS


def _safe_flags(data, key):
    raw = data.get(key) if isinstance(data, dict) else None
    if isinstance(raw, list) and len(raw) == TOTAL_CARDS:
        return [value is True for value in raw]
    return [False] * TOTAL_CARDS


def _safe_scores(data):
    raw = data.get("scores") if isinstance(data, dict) else None
    scores = {"human": 0, "ai": 0}
    if isinstance(raw, dict):
        for side in SIDES:
            value = raw.get(side)
            if type(value) is int and 0 <= value <= TOTAL_PAIRS:
                scores[side] = value
    return scores


def _safe_int(value, default=0, low=0, high=1_000_000):
    if type(value) is not int:
        return default
    return max(low, min(high, value))


def _safe_status(value):
    return value if value in STATUSES else "playing"


def _safe_side(value, default="human"):
    return value if value in SIDES else default


def _event_view(event):
    """Copy only allowlisted last_event fields with strict type checks."""
    if not isinstance(event, dict):
        return {"seq": 0, "type": "start"}
    seq = event.get("seq")
    kind = event.get("type")
    view = {"seq": seq if type(seq) is int and seq >= 0 else 0,
            "type": kind if isinstance(kind, str) and len(kind) <= 24 else "start"}
    index = event.get("index")
    if type(index) is int and 0 <= index < TOTAL_CARDS:
        view["index"] = index
    indices = event.get("indices")
    if isinstance(indices, (list, tuple)):
        kept = [value for value in indices if type(value) is int and 0 <= value < TOTAL_CARDS]
        if kept:
            view["indices"] = kept[:2]
    symbol = event.get("symbol")
    if isinstance(symbol, str) and 0 < len(symbol) <= 8:
        view["symbol"] = symbol
    symbols = event.get("symbols")
    if isinstance(symbols, (list, tuple)):
        kept = [value for value in symbols if isinstance(value, str) and 0 < len(value) <= 8]
        if kept:
            view["symbols"] = kept[:2]
    if event.get("actor") in SIDES:
        view["actor"] = event["actor"]
    if event.get("outcome") in STATUSES:
        view["outcome"] = event["outcome"]
    return view


def _mismatch_view(data, matched, deck, open_index, seen):
    """Validated copy of the most recent mismatch, or ``None``.

    Symbols always come from the actual deck at the two indices (never from the
    raw mismatch record), and the pair is only shown when it can legitimately be
    face up: both cards were revealed, are unmatched, have different symbols and
    neither is the single currently open card.
    """
    raw = data.get("last_mismatch")
    if not isinstance(raw, dict):
        return None
    indices = raw.get("indices")
    if not isinstance(indices, (list, tuple)) or len(indices) != 2:
        return None
    if any(type(value) is not int or not 0 <= value < TOTAL_CARDS for value in indices):
        return None
    first, second = indices
    if first == second:
        return None
    if not (seen[first] and seen[second]):
        return None
    if matched[first] or matched[second]:
        return None
    if open_index in (first, second):
        return None
    if not deck[first] or not deck[second] or deck[first] == deck[second]:
        return None
    seq = raw.get("seq")
    view = {"seq": seq if type(seq) is int and seq >= 0 else 0,
            "indices": [first, second], "symbols": [deck[first], deck[second]]}
    if raw.get("actor") in SIDES:
        view["actor"] = raw["actor"]
    return view


def _hint_view(data, matched, deck, seen, open_index):
    """Validated hint copy.  Only indices already public / revealed are kept."""
    raw = data.get("hint")
    if not isinstance(raw, dict):
        return None
    text = raw.get("text")
    if not isinstance(text, str) or not text.strip():
        return None
    indices = raw.get("indices")
    if not isinstance(indices, (list, tuple)) or not 1 <= len(indices) <= 2:
        return None
    if any(type(value) is not int or not 0 <= value < TOTAL_CARDS for value in indices):
        return None
    if len(set(indices)) != len(indices):
        return None
    symbols = set()
    for index in indices:
        if not deck[index]:
            return None
        if not (seen[index] or matched[index] or index == open_index):
            return None
        symbols.add(deck[index])
    if len(symbols) != 1:
        return None
    return {"indices": list(indices), "symbol": deck[indices[0]], "text": text.strip()[:240]}


class MemoryDuelGame(Game):
    name = "记忆对决"
    short_name = "翻牌对决"
    aliases = ("记忆对决", "memory duel", "memoryduel", "翻牌对决", "记忆对战")
    description = ("16 张牌藏着 8 对图案，两人轮流翻牌配对。配对成功得 1 分并继续翻，"
                   "配错就把机会让给对方；八对翻完，分数高的一方胜出。")
    icon = "忆"
    category = PUZZLE_GAMES
    web_script = "games/memory-duel.js"
    duration = "3–8 分钟"
    quick_messages = (
        ("记住啦", "我已经记住刚才翻开的牌了，继续下一对。"),
        ("帮我记牌", "到目前为止翻到过哪些图案？帮我回忆一下它们的位置和图案，别透露还没翻开的牌。"),
        ("夸夸我", "夸夸我刚才的配对表现吧。"),
        ("慢慢来", "我想慢慢记这一局，不着急，你陪我看着就好。"),
    )

    AI_DELAY = AI_DELAY

    # ---------------------------------------------------------------- lifecycle
    def start(self, config, rng):
        deck = [symbol for symbol in SYMBOLS for _ in range(2)]
        rng.shuffle(deck)
        return {
            "cards": deck,
            "matched": [False] * TOTAL_CARDS,
            "seen": [False] * TOTAL_CARDS,
            "open": None,
            "scores": {"human": 0, "ai": 0},
            "next": "human",
            "status": "playing",
            "moves": 0,
            "flips": 0,
            "pairs_found": 0,
            "last_mismatch": None,
            "last_event": {"seq": 0, "type": "start"},
            "event_seq": 0,
            "hint": None,
            "hint_count": 0,
        }

    def restart(self, config, rng, previous_view):
        """Deal a fresh round.  A previous PvP view keeps its seat identity.

        Solo rounds have no cross-round record to carry.  The multi-player core
        normally calls :meth:`start` and injects ``pvp`` / ``seat_names`` itself;
        accepting them from a previous view keeps direct PvP restarts safe too.
        """
        data = self.start(config, rng)
        if isinstance(previous_view, dict) and previous_view.get("pvp") is True:
            data["pvp"] = True
            names = previous_view.get("seat_names")
            if (isinstance(names, (list, tuple)) and len(names) == 2
                    and all(isinstance(value, str) and value.strip() for value in names)):
                data["seat_names"] = [names[0].strip()[:24], names[1].strip()[:24]]
        return data

    def controls(self, data):
        if isinstance(data, dict) and data.get("pvp"):
            return {"type": "custom", "again_label": "再来一局", "concede_label": "认输"}
        return {"type": "custom", "again_label": "再翻一局", "concede_label": "结束本局"}

    # -------------------------------------------------------------------- copy
    @staticmethod
    def _actor_name(data, actor, pvp=None):
        """Display name for a rule side (human/ai) in the current mode."""
        pvp = bool(data.get("pvp")) if pvp is None else pvp
        if pvp:
            names = _pvp_names(data)
            return names[0] if actor == "human" else names[1]
        return "你" if actor == "human" else "伙伴"

    @staticmethod
    def _actor_seat(actor):
        return 0 if actor == "human" else 1

    def opening(self, data):
        if isinstance(data, dict) and data.get("pvp"):
            first, second = _pvp_names(data)
            return Turn(
                f"记忆对决开始：{first} 先手（席 0），{second} 后手（席 1）。"
                "16 张牌背面朝上，藏着 8 对图案；每回合翻开两张，"
                "配对成功得 1 分并继续翻，配错就把机会让给对方。"
                f"八对全部翻完后分数高的一方获胜，同分为平局。由 {first} 先翻第一张牌。",
                "playful", generated=True)
        return Turn(
            "记忆对决开始啦：你与伙伴轮流翻牌，16 张牌背面朝上，藏着 8 对图案。"
            "每回合翻开两张，配对成功得 1 分并继续翻，配错就换对方翻；"
            "八对全部翻完后分数高的一方获胜，同分为平局。你先手，点一张牌翻开吧。",
            "playful", generated=True)

    def instructions(self, data):
        if isinstance(data, dict) and data.get("pvp"):
            first, second = _pvp_names(data)
            return (
                f"记忆对决双人对战：4×4 共 16 张牌、8 对图案，{first} 先手（席 0），{second} 后手（席 1）。"
                "轮到自己时一次翻两张：第一张保持可见；再翻第二张，若两张图案相同就配对成功、得 1 分并继续翻，"
                "若不同则两张短暂展示后盖回，并轮到对方。已配对或当前已翻开的牌不能重复选择。"
                '点击卡牌提交 {"index": 0-15}（行优先，0 是左上角）；也接受 {"action": "pick", "index": n}、'
                '{"row": r, "col": c}（0-3）、0-15 的整数或它们的 JSON 字符串。越界、重复、格式错误不会改变状态。'
                "八对全部配完后比较得分：席 0 分高为 user_won，席 1 分高为 bot_won，相同为 draw。"
                "提示只基于已经公开过的牌、不改变棋盘；认输由当前行动方发起，对方获胜。"
                "公开视图只展示已配对、当前翻开或最近一次不匹配的牌面，其余牌面为 null，不会暴露牌堆与未翻开的图案。"
            )
        return (
            "记忆对决是双人轮流翻牌的益智配对游戏：4×4 共 16 张牌、8 对图案，开局由服务端随机洗牌，全部背面朝上。"
            "你与本地伙伴轮流行动，轮到自己时连续翻两张牌：翻第一张后它保持可见；再翻第二张，"
            "若两张图案相同就配对成功、得 1 分并继续翻下一对；若不同则两张短暂显示后自动盖回，并轮到对方。"
            "已配对或当前已经翻开的牌不能重复选择，越界、重复或格式错误的输入不会改变任何状态。"
            "全部 8 对配对完成后比较双方得分：你的分数高为 user_won，伙伴分数高为 bot_won，相同为 draw。"
            "伙伴只根据已经公开过的牌记牌，不会偷看还没翻开的牌。"
            "在“更多”中可主动结束本局（outcome 为 stopped）、查看提示或重开；"
            "提示只点名已经公开过的牌，不翻牌、不计分、不改变棋盘。"
            '网页点击卡牌会提交 {"index": 0-15}（行优先，0 是左上角）；也接受 {"action": "pick", "index": n}、'
            '{"row": r, "col": c}（0-3）或直接发送 0-15 的整数。'
            "公开字段包括 status、finished、outcome、next、turn、scores、pairs_found、pairs_left、total_pairs、"
            "moves、flips、open、open_index、cards、matched、last_mismatch、last_event、hint、rules；"
            "多人局另含 pvp、seat_names、seat_scores。"
        )

    # ------------------------------------------------------------------- views
    def public(self, data, viewer="human"):
        """Explicit allowlist of client-safe state; everything is copied.

        Hidden/unmatched cards always expose ``symbol: None``.  ``open`` lists
        the indices currently face up and unmatched (the single open card, or
        the two mismatched cards while ``last_mismatch`` is shown; at most 2).
        """
        if not isinstance(data, dict):
            data = {}
        pvp = bool(data.get("pvp"))
        deck = _safe_deck(data)
        matched = _safe_flags(data, "matched")
        seen = _safe_flags(data, "seen")
        scores = _safe_scores(data)
        pairs_found = sum(1 for value in matched if value) // 2
        status = _safe_status(data.get("status"))
        if status == "playing" and pairs_found >= TOTAL_PAIRS:
            status = _outcome_from_scores(scores)
        finished = status != "playing"
        outcome = status if finished else ""
        next_side = _safe_side(data.get("next"))

        raw_open = data.get("open")
        open_index = None
        if (type(raw_open) is int and 0 <= raw_open < TOTAL_CARDS
                and not matched[raw_open] and deck[raw_open]):
            open_index = raw_open
        if status != "playing":
            open_index = None

        mismatch = (_mismatch_view(data, matched, deck, open_index, seen)
                    if status == "playing" else None)
        mismatch_indices = mismatch["indices"] if mismatch else []
        open_list = ([open_index] if open_index is not None else [])
        open_list += [index for index in mismatch_indices if index != open_index]

        cards = []
        for index in range(TOTAL_CARDS):
            symbol = deck[index]
            if symbol and matched[index]:
                state, shown = "matched", symbol
            elif symbol and index == open_index:
                state, shown = "open", symbol
            elif symbol and index in mismatch_indices:
                state, shown = "mismatch", symbol
            else:
                state, shown = "hidden", None
            cards.append({"index": index, "row": index // COLS, "col": index % COLS,
                          "state": state, "symbol": shown})

        view = {
            "status": status,
            "finished": finished,
            "outcome": outcome,
            "next": next_side,
            "turn": next_side,
            "scores": {"human": scores["human"], "ai": scores["ai"]},
            "pairs_found": pairs_found,
            "pairs_left": TOTAL_PAIRS - pairs_found,
            "total_pairs": TOTAL_PAIRS,
            "moves": _safe_int(data.get("moves"), 0, 0, 1_000_000),
            "flips": _safe_int(data.get("flips"), 0, 0, 1_000_000),
            "open": open_list,
            "open_index": open_index,
            "cards": cards,
            "matched": list(matched),
            "last_mismatch": mismatch,
            "last_event": _event_view(data.get("last_event")),
            "hint": _hint_view(data, matched, deck, seen, open_index),
            "rules": self._public_rules(data, pvp),
        }
        if pvp:
            view["pvp"] = True
            view["seat_names"] = _pvp_names(data)
            view["seat_scores"] = [scores["human"], scores["ai"]]
        return view

    @staticmethod
    def _public_rules(data, pvp):
        if pvp:
            first, second = _pvp_names(data)
            return ("4×4 共 16 张牌、8 对图案；"
                    f"{first}（先手，席 0）与 {second}（后手，席 1）轮流翻牌。"
                    "轮到自己时连续翻两张：同对得 1 分并继续翻，不同则短暂展示后盖回并换手。"
                    "八对全部配完后分数高者获胜，同分为平局。点击牌面翻牌，提示只基于已公开的牌。")
        return ("4×4 共 16 张牌、8 对图案；你与伙伴轮流翻牌。"
                "轮到自己时连续翻两张：同对得 1 分并继续翻，不同则短暂展示后盖回并换手。"
                "八对全部配完后分数高者获胜，同分为平局。点击牌面翻牌。")

    # ------------------------------------------------------------------ shared
    def _settle(self, data, outcome):
        """Mark a round finished and settle turn/next from the absolute outcome."""
        data["status"] = outcome
        data["next"] = "ai" if outcome == "bot_won" else "human"
        data["hint"] = None

    @staticmethod
    def _finished_text(data):
        pvp = bool(data.get("pvp"))
        if pvp:
            return "这一局已经结束了，想继续可以点“再来一局”重新开始。"
        return "这一局已经结束了，想继续可以点“再翻一局”重新洗牌。"

    def _bad_payload_text(self, data):
        return ("没认出这一步。点击一张还没翻开的牌就行（第 1–4 行、第 1–4 列），"
                "也可以提交 {\"index\": 0-15}；这一步不算数。")

    def _flip(self, data, index, actor):
        """Reveal one legal card for *actor*; return ``(kind, seq, outcome)``.

        ``kind`` is one of ``first``, ``match``, ``mismatch`` or ``win``.  The
        caller has already checked that *index* is an unmatched, not-open card.
        Every revealed card (whoever flipped it) is recorded in ``data["seen"]``
        so hints and the solo AI can rely on public information only.
        """
        cards = data["cards"]
        matched = data["matched"]
        seen = data.get("seen")
        if not isinstance(seen, list) or len(seen) != TOTAL_CARDS:
            seen = data["seen"] = [False] * TOTAL_CARDS
        seen[index] = True
        symbol = cards[index]
        data["flips"] = _safe_int(data.get("flips"), 0, 0, 1_000_000) + 1
        data["last_mismatch"] = None
        data["hint"] = None

        first = data.get("open")
        if (type(first) is not int or not 0 <= first < TOTAL_CARDS
                or matched[first] or first == index):
            first = None

        seq = _next_seq(data)
        if first is None:
            data["open"] = index
            data["next"] = actor
            data["last_event"] = {"seq": seq, "type": "first_flip", "index": index,
                                  "indices": [index], "symbol": symbol, "actor": actor}
            return "first", seq, None

        first_symbol = cards[first]
        data["open"] = None
        data["moves"] = _safe_int(data.get("moves"), 0, 0, 1_000_000) + 1

        if first_symbol == symbol:
            matched[first] = True
            matched[index] = True
            scores = data.get("scores")
            if not isinstance(scores, dict):
                scores = data["scores"] = {"human": 0, "ai": 0}
            scores[actor] = _safe_int(scores.get(actor), 0, 0, TOTAL_PAIRS) + 1
            pairs_found = sum(1 for value in matched if value) // 2
            data["pairs_found"] = pairs_found
            if pairs_found >= TOTAL_PAIRS:
                outcome = _outcome_from_scores(scores)
                data["last_event"] = {"seq": seq, "type": "win", "indices": [first, index],
                                      "symbol": symbol, "actor": actor, "outcome": outcome}
                self._settle(data, outcome)
                return "win", seq, outcome
            data["next"] = actor
            data["last_event"] = {"seq": seq, "type": "match", "indices": [first, index],
                                  "symbol": symbol, "actor": actor}
            return "match", seq, None

        other = "ai" if actor == "human" else "human"
        data["next"] = other
        data["last_mismatch"] = {"seq": seq, "indices": [first, index],
                                 "symbols": [first_symbol, symbol], "actor": actor}
        data["last_event"] = {"seq": seq, "type": "mismatch", "indices": [first, index],
                              "symbols": [first_symbol, symbol], "actor": actor}
        return "mismatch", seq, None

    # ------------------------------------------------------------------- moves
    def advance(self, data, text, rng):
        """Apply one flip for the side named by ``data["next"]``.

        In PvP either side may be to move, so the payload is judged for whoever
        ``next`` names (seat 0 / human or seat 1 / ai).  In a solo room the web
        move belongs to the human only; the local AI acts in :meth:`ai_turn`.
        Invalid payloads and illegal card choices never change any state.
        """
        if not isinstance(data, dict):
            return Turn("这一局的状态有点问题，请刷新后再试。", "relaxed", generated=True)
        pvp = bool(data.get("pvp"))
        status = _safe_status(data.get("status"))
        if status != "playing":
            return Turn(self._finished_text(data), "relaxed", generated=True)
        side = _safe_side(data.get("next"))
        if not pvp and side != "human":
            return Turn("伙伴正在翻牌，等它翻完就轮到你。", generated=True)
        actor = side

        index = parse_pick(text)
        if index is None:
            return Turn(self._bad_payload_text(data), generated=True)

        matched = data.get("matched")
        if not isinstance(matched, list) or len(matched) != TOTAL_CARDS:
            return Turn("这一局的牌面状态有点问题，点“再翻一局”重新洗牌吧。", "relaxed", generated=True)
        if matched[index] is True:
            return Turn(f"{position(index)}的牌已经配对成功了，换一张还没配对的牌吧。", generated=True)
        first = data.get("open")
        if type(first) is int and first == index:
            return Turn(f"{position(index)}的牌已经翻开了，再翻另一张来配对。", generated=True)
        cards = data.get("cards")
        if (not isinstance(cards, list) or len(cards) != TOTAL_CARDS
                or not all(isinstance(value, str) and value for value in cards)):
            return Turn("这一局的牌面状态有点问题，点“再翻一局”重新洗牌吧。", "relaxed", generated=True)

        kind, _seq, outcome = self._flip(data, index, actor)
        event = data["last_event"]
        if kind == "first":
            symbol = event["symbol"]
            if pvp:
                return Turn(
                    f"{self._actor_name(data, actor)}翻开了{position(index)}的「{symbol}」，"
                    "再翻一张看看能不能配上。", "curious", generated=True)
            return Turn(
                f"你翻开了{position(index)}的「{symbol}」。记住它，再翻一张看看能不能配上。",
                "curious", generated=True)

        first_index, second_index = event["indices"]
        if kind == "match":
            symbol = event["symbol"]
            if pvp:
                name = self._actor_name(data, actor)
                return Turn(
                    f"{name}配对成功！{position(first_index)}和{position(second_index)}都是「{symbol}」，"
                    f"{name}再得 1 分，继续翻下一对。", "playful", generated=True)
            return Turn(
                f"配对成功！{position(first_index)}和{position(second_index)}都是「{symbol}」，"
                "你得 1 分，继续翻下一对。", "playful", generated=True)

        if kind == "win":
            return self._win_turn(data, event, pvp)

        # mismatch: the other side moves next.
        first_symbol, second_symbol = event["symbols"]
        if pvp:
            name = self._actor_name(data, actor)
            other_name = self._actor_name(data, "ai" if actor == "human" else "human")
            return Turn(
                f"不是一对：{position(first_index)}是「{first_symbol}」，{position(second_index)}是「{second_symbol}」。"
                f"{name}记住位置，牌马上盖回；轮到{other_name}翻牌。", "playful", generated=True)
        return Turn(
            f"不是一对：{position(first_index)}是「{first_symbol}」，{position(second_index)}是「{second_symbol}」。"
            "记住它们的位置，牌马上盖回去；轮到伙伴翻牌。", "playful", generated=True)

    def _win_turn(self, data, event, pvp):
        first_index, second_index = event["indices"]
        symbol = event["symbol"]
        outcome = event.get("outcome") or _outcome_from_scores(data.get("scores", {}))
        scores = _safe_scores(data)
        human, ai = scores["human"], scores["ai"]
        if pvp:
            first, second = _pvp_names(data)
            base = (f"{self._actor_name(data, event.get('actor'), True)}配对成功！"
                    f"{position(first_index)}和{position(second_index)}都是「{symbol}」。"
                    f"八对全部找齐：{first} {human} 分，{second} {ai} 分，")
            if outcome == "draw":
                tail = "双方打成平手！"
            else:
                winner = first if outcome == "user_won" else second
                tail = f"{winner}获胜！"
        else:
            base = (f"配对成功！{position(first_index)}和{position(second_index)}都是「{symbol}」。"
                    f"八对全部找齐：你 {human} 分，伙伴 {ai} 分，")
            if outcome == "user_won":
                tail = "你赢了这局！"
            elif outcome == "bot_won":
                tail = "伙伴赢下了这局。"
            else:
                tail = "双方打成平手！"
        return Turn(base + tail + "想再玩可以点“再来一局”。",
                    "impressed", True, outcome, generated=True)

    # -------------------------------------------------------------------- hint
    def _known_pairs(self, data):
        """Unmatched pairs both of whose cards have already been revealed."""
        cards = _safe_deck(data)
        matched = _safe_flags(data, "matched")
        seen = _safe_flags(data, "seen")
        pairs = []
        for symbol in SYMBOLS:
            found = [index for index in range(TOTAL_CARDS)
                     if not matched[index] and cards[index] == symbol and seen[index]]
            if len(found) == 2:
                pairs.append((found[0], found[1]))
        # Tolerate hand-built decks that use symbols outside SYMBOLS.
        extra = {}
        known = set(SYMBOLS)
        for index in range(TOTAL_CARDS):
            if not matched[index] and cards[index] and seen[index] and cards[index] not in known:
                extra.setdefault(cards[index], []).append(index)
        for found in extra.values():
            if len(found) == 2:
                pairs.append((found[0], found[1]))
        pairs.sort(key=lambda pair: (pair[0], pair[1]))
        return cards, matched, seen, pairs

    def _valid_open(self, data, cards, matched):
        first = data.get("open")
        if (type(first) is int and 0 <= first < TOTAL_CARDS
                and not matched[first] and cards[first]):
            return first
        return None

    def _open_hint(self, data, cards, matched, seen):
        """Hint for the currently open first card, or ``None`` when none is open."""
        open_index = self._valid_open(data, cards, matched)
        if open_index is None:
            return None
        symbol = cards[open_index]
        mate = next((index for index in range(TOTAL_CARDS)
                     if index != open_index and not matched[index]
                     and cards[index] == symbol and seen[index]), None)
        return open_index, symbol, mate

    def hint(self, data):
        """Give a memory-based hint without touching the board.

        PvP hints are strictly read-only (they only use cards already public);
        solo hints also highlight the suggestion via ``data["hint"]`` but never
        flip, score or advance a turn.
        """
        if not isinstance(data, dict):
            return Turn("现在没有可以提示的牌。", "relaxed", generated=True)
        if data.get("pvp"):
            return self._pvp_hint(data)
        status = _safe_status(data.get("status"))
        if status != "playing":
            return Turn("这一局已经结束了，想继续可以点“再翻一局”。", "relaxed", generated=True)

        cards, matched, seen, pairs = self._known_pairs(data)
        hint_count = _safe_int(data.get("hint_count"), 0, 0, 1_000_000)
        open_info = self._open_hint(data, cards, matched, seen)
        if open_info is not None:
            open_index, symbol, mate = open_info
            if mate is not None:
                indices = [open_index, mate]
                text = (f"刚翻开的{position(open_index)}是「{symbol}」，"
                        f"{position(mate)}也是「{symbol}」，再翻开它就能配对。")
            else:
                indices = [open_index]
                text = (f"刚翻开的{position(open_index)}是「{symbol}」，另一张还没露过面；"
                        "从没翻过的牌里挑一张试试。")
        elif pairs:
            first, second = pairs[hint_count % len(pairs)]
            indices = [first, second]
            text = f"{position(first)}和{position(second)}都是「{cards[first]}」，可以翻开它们配对。"
        else:
            known = [index for index in range(TOTAL_CARDS)
                     if not matched[index] and cards[index] and seen[index]]
            if not known:
                return Turn("现在还没有能提示的牌：先随便翻一张没见过的牌，记住它的图案和位置。",
                            generated=True)
            index = known[hint_count % len(known)]
            indices = [index]
            text = (f"{position(index)}的「{cards[index]}」已经见过了，它的搭档还没露过面；"
                    "可以翻一张新牌找找。")

        data["hint_count"] = hint_count + 1
        data["hint"] = {"indices": indices, "symbol": cards[indices[0]], "text": text}
        return Turn(f"给你一点提示：{text}这一步不计分，棋盘也不会变。",
                    "playful", generated=True)

    def _pvp_hint(self, data):
        """Read-only suggestion for the seat to move; never reveals hidden cards."""
        status = _safe_status(data.get("status"))
        if status != "playing":
            return Turn("这一局已经结束了，想继续可以点“再来一局”。", "relaxed", generated=True)
        side = _safe_side(data.get("next"))
        names = _pvp_names(data)
        name = names[0] if side == "human" else names[1]
        cards, matched, seen, pairs = self._known_pairs(data)
        open_info = self._open_hint(data, cards, matched, seen)

        if open_info is not None:
            open_index, symbol, mate = open_info
            if mate is not None:
                text = (f"提示：{name}刚才翻开的{position(open_index)}是「{symbol}」，"
                        f"{position(mate)}也是「{symbol}」，可以翻开它配对。")
            else:
                text = (f"提示：{name}刚才翻开的{position(open_index)}是「{symbol}」，"
                        "另一张还没露过面，可以从没翻过的牌里挑一张。")
        elif pairs:
            first, second = pairs[0]
            text = (f"提示：{position(first)}和{position(second)}都是「{cards[first]}」，"
                    f"{name}可以翻开它们配对。")
        else:
            known = [index for index in range(TOTAL_CARDS)
                     if not matched[index] and cards[index] and seen[index]]
            if known:
                index = known[0]
                text = (f"提示：{position(index)}的「{cards[index]}」已经露过面，"
                        f"{name}可以留意它的搭档；也可以先翻一张没见过的牌。")
            else:
                text = (f"提示：牌还没翻过几张，{name}先翻一张没见过的牌，"
                        "记住它的位置和图案吧。")
        return Turn(text, "playful", generated=True)

    # ----------------------------------------------------------------- concede
    def concede(self, data):
        """Concede the round.  PvP: the side to move forfeits, the other wins.

        An already finished round (whatever the result) is never overwritten.
        """
        if not isinstance(data, dict):
            return Turn("这一局已经结束了，想继续可以点“再来一局”。", "relaxed", generated=True)
        pvp = bool(data.get("pvp"))
        status = _safe_status(data.get("status"))
        if status != "playing":
            return Turn(self._finished_text(data), "relaxed", generated=True)
        side = _safe_side(data.get("next"))
        scores = _safe_scores(data)
        seq = _next_seq(data)
        if pvp:
            names = _pvp_names(data)
            if side == "human":
                outcome = "bot_won"
                loser, winner = names[0], names[1]
            else:
                outcome = "user_won"
                loser, winner = names[1], names[0]
            self._settle(data, outcome)
            data["last_event"] = {"seq": seq, "type": "concede", "actor": side, "outcome": outcome}
            facts = (f"{loser} 认输了，这局由 {winner} 拿下。"
                     f"最终比分：{names[0]} {scores['human']} : {scores['ai']} {names[1]}。"
                     "想再战可以点“再来一局”。")
            return Turn(facts, "relaxed", True, outcome, generated=True)

        self._settle(data, "stopped")
        data["last_event"] = {"seq": seq, "type": "concede", "actor": side, "outcome": "stopped"}
        facts = (f"好，这一局先收在这里：你配对了 {scores['human']} 对，伙伴配对了 {scores['ai']} 对。"
                 "想继续时点“再翻一局”，下一局会重新洗牌。")
        return Turn(facts, "relaxed", True, "stopped", generated=True)

    # ---------------------------------------------------------------------- AI
    def ai_delay(self, data):
        """Seconds until the next solo AI flip; never anything in PvP."""
        if not isinstance(data, dict) or data.get("pvp"):
            return None
        if _safe_status(data.get("status")) != "playing" or data.get("next") != "ai":
            return None
        return self.AI_DELAY

    def _ai_pick_first(self, data, rng):
        """Pick a first card using public memory only (never peeks at hidden cards)."""
        cards = data["cards"]
        matched = data["matched"]
        seen = data["seen"]
        unmatched = [index for index in range(TOTAL_CARDS) if not matched[index]]
        if not unmatched:
            return None
        known = {}
        for index in unmatched:
            if seen[index]:
                known.setdefault(cards[index], []).append(index)
        for found in known.values():
            if len(found) >= 2:
                return found[0]
        unknown = [index for index in unmatched if not seen[index]]
        pool = unknown or unmatched
        return pool[int(rng.randrange(len(pool)))]

    def _ai_pick_second(self, data, rng):
        """Pick the second card: known mate first, otherwise an unseen card at random."""
        cards = data["cards"]
        matched = data["matched"]
        seen = data["seen"]
        first = data["open"]
        others = [index for index in range(TOTAL_CARDS)
                  if index != first and not matched[index]]
        if not others:
            return None
        symbol = cards[first]
        mates = [index for index in others if seen[index] and cards[index] == symbol]
        if mates:
            return mates[0]
        unknown = [index for index in others if not seen[index]]
        pool = unknown or others
        return pool[int(rng.randrange(len(pool)))]

    async def ai_turn(self, data, rng, speak):
        """Flip exactly one card for the solo AI (bounded, always makes progress).

        The scheduler calls this again after :meth:`ai_delay` while ``next`` is
        still ``"ai"``: first the opening card, then the matching attempt.  A
        matched pair keeps ``next == "ai"`` for another pair; a miss hands the
        turn back to the human.  PvP rooms never reach here and stay harmless.
        """
        if not isinstance(data, dict):
            return Turn("这一局的状态有点问题。", "relaxed", generated=True)
        if data.get("pvp"):
            return Turn("双人对战由两位玩家轮流翻牌，不需要 AI 代翻。", "relaxed", generated=True)
        status = _safe_status(data.get("status"))
        if status != "playing":
            return Turn(self._finished_text(data), "relaxed", generated=True)
        if _safe_side(data.get("next")) != "ai":
            return Turn("轮到你了，点一张还没翻开的牌吧。", generated=True)

        cards = _safe_deck(data)
        matched = _safe_flags(data, "matched")
        if not all(cards):
            return Turn("这一局的牌面状态有点问题，点“再翻一局”重新洗牌吧。", "relaxed", generated=True)
        if sum(1 for value in matched if value) >= TOTAL_CARDS:
            return Turn("八对都已经配对完成了。", "impressed", generated=True)
        if not isinstance(data.get("seen"), list) or len(data["seen"]) != TOTAL_CARDS:
            data["seen"] = list(_safe_flags(data, "seen"))
        if not isinstance(data.get("cards"), list) or len(data["cards"]) != TOTAL_CARDS:
            data["cards"] = cards

        first = data.get("open")
        if (type(first) is not int or not 0 <= first < TOTAL_CARDS
                or matched[first] or not cards[first]):
            first = None
            data["open"] = None
        if first is None:
            index = self._ai_pick_first(data, rng)
            if index is None:
                return Turn("现在没有可以翻的牌了。", "relaxed", generated=True)
            kind, _seq, _outcome = self._flip(data, index, "ai")
        else:
            second = self._ai_pick_second(data, rng)
            if second is None:
                return Turn("现在没有可以翻的牌了。", "relaxed", generated=True)
            kind, _seq, _outcome = self._flip(data, second, "ai")

        event = data.get("last_event", {})
        if kind == "win":
            return self._win_turn(data, event, False)
        if kind == "first":
            return Turn(self._event_facts(data, event), "curious", generated=True)
        facts = self._event_facts(data, event)
        return Turn(facts, "impressed" if kind == "match" else "playful", generated=True)

    def _event_facts(self, data, event):
        """Solo AI narration for the last flip event."""
        kind = event.get("type")
        indices = event.get("indices") if isinstance(event.get("indices"), list) else []
        indices = [index for index in indices if type(index) is int and 0 <= index < TOTAL_CARDS]
        if kind == "first_flip" and len(indices) == 1:
            return (f"伙伴翻开了{position(indices[0])}的「{event.get('symbol', '?')}」，"
                    "再翻一张看看能不能配上。")
        if kind == "match" and len(indices) == 2:
            symbol = event.get("symbol", "?")
            return (f"伙伴翻开了{position(indices[0])}的「{symbol}」和{position(indices[1])}的「{symbol}」，"
                    "配对成功！伙伴得 1 分，继续翻下一对。")
        if kind == "mismatch" and len(indices) == 2:
            symbols = event.get("symbols") if isinstance(event.get("symbols"), list) else []
            one = symbols[0] if len(symbols) > 0 else "?"
            two = symbols[1] if len(symbols) > 1 else "?"
            return (f"伙伴翻开了{position(indices[0])}的「{one}」和{position(indices[1])}的「{two}」，"
                    "不是一对，牌马上盖回去。轮到你翻牌。")
        return "伙伴翻了一张牌。"

    # ------------------------------------------------------------------ bridge
    def describe_action(self, data, text):
        data = data if isinstance(data, dict) else {}
        pvp = bool(data.get("pvp"))
        index = parse_pick(text)
        if index is None:
            return "想翻一张牌（位置无效）"
        side = _safe_side(data.get("next"))
        who = self._actor_name(data, side, pvp) if pvp else ""
        prefix = f"{who}" if pvp else ""
        matched = data.get("matched")
        if isinstance(matched, list) and len(matched) == TOTAL_CARDS and matched[index] is True:
            return f"{prefix}点了{position(index)}（已经配对）"
        first = data.get("open")
        if type(first) is int and first == index:
            return f"{prefix}又点了已经翻开的{position(index)}"
        return f"{prefix}翻开{position(index)}的牌"

    def scene_details(self, view):
        """Committed facts about scores, turn and the last event for chat."""
        if not isinstance(view, dict) or not view:
            return None
        pvp = bool(view.get("pvp"))
        status = _safe_status(view.get("status"))
        next_side = _safe_side(view.get("next"))
        raw_scores = view.get("scores") if isinstance(view.get("scores"), dict) else {}
        human = raw_scores.get("human")
        ai = raw_scores.get("ai")
        human = human if type(human) is int and 0 <= human <= TOTAL_PAIRS else 0
        ai = ai if type(ai) is int and 0 <= ai <= TOTAL_PAIRS else 0
        pairs_found = _safe_int(view.get("pairs_found"), 0, 0, TOTAL_PAIRS)
        moves = _safe_int(view.get("moves"), 0, 0, 1_000_000)
        flips = _safe_int(view.get("flips"), 0, 0, 1_000_000)
        event = view.get("last_event") if isinstance(view.get("last_event"), dict) else {}
        raw_hint = view.get("hint")
        hint_text = ""
        if isinstance(raw_hint, dict) and isinstance(raw_hint.get("text"), str):
            hint_text = raw_hint["text"][:240]
        names = None
        if pvp:
            stored = view.get("seat_names")
            names = ["玩家 1", "玩家 2"]
            if isinstance(stored, (list, tuple)):
                for index in (0, 1):
                    if index < len(stored) and isinstance(stored[index], str) and stored[index].strip():
                        names[index] = stored[index].strip()[:24]
            first, second = names
            if status == "user_won":
                summary = f"记忆对决：{first}以 {human} 比 {ai} 战胜{second}。"
            elif status == "bot_won":
                summary = f"记忆对决：{second}以 {ai} 比 {human} 战胜{first}。"
            elif status == "draw":
                summary = f"记忆对决：{first}与{second} {human} 比 {ai} 打平。"
            elif status == "stopped":
                summary = f"记忆对决：已配对 {pairs_found}/{TOTAL_PAIRS} 对，这局已收起，未分胜负。"
            else:
                turn_name = first if next_side == "human" else second
                summary = (f"记忆对决：{first} {human} 分、{second} {ai} 分，"
                           f"已配对 {pairs_found}/{TOTAL_PAIRS} 对；轮到{turn_name}翻牌。")
        else:
            if status == "user_won":
                summary = f"记忆对决：你以 {human} 比 {ai} 战胜伙伴。"
            elif status == "bot_won":
                summary = f"记忆对决：伙伴以 {ai} 比 {human} 赢下这局。"
            elif status == "draw":
                summary = f"记忆对决：你与伙伴 {human} 比 {ai} 打平。"
            elif status == "stopped":
                summary = f"记忆对决：已配对 {pairs_found}/{TOTAL_PAIRS} 对，这局已收起，未分胜负。"
            else:
                turn_name = "你" if next_side == "human" else "伙伴"
                summary = (f"记忆对决：你 {human} 分、伙伴 {ai} 分，"
                           f"已配对 {pairs_found}/{TOTAL_PAIRS} 对；轮到{turn_name}翻牌。")
        details = {
            "summary": summary,
            "progress": f"{pairs_found}/{TOTAL_PAIRS}",
            "pairs_found": pairs_found,
            "total_pairs": TOTAL_PAIRS,
            "scores": {"human": human, "ai": ai},
            "moves": moves,
            "flips": flips,
            "next": next_side,
            "status": status,
            "last_event": self._event_summary(event, pvp, names),
            "hint": hint_text,
        }
        if pvp:
            details["pvp"] = True
            details["seat_names"] = list(names)
            details["seat_scores"] = [human, ai]
        return details

    @staticmethod
    def _event_summary(event, pvp=False, names=None):
        if not isinstance(event, dict):
            return ""
        kind = event.get("type")
        actor = event.get("actor") if event.get("actor") in SIDES else "human"
        if pvp:
            if names is None:
                names = ["玩家 1", "玩家 2"]
            who = names[0] if actor == "human" else names[1]
        else:
            who = "你" if actor == "human" else "伙伴"
        indices = event.get("indices")
        indices = indices if isinstance(indices, list) else []
        indices = [index for index in indices if type(index) is int and 0 <= index < TOTAL_CARDS]
        if kind == "start":
            return "刚刚开局，16 张牌都还盖着"
        if kind == "first_flip" and len(indices) == 1:
            where = position(indices[0])
            return f"{who}翻开了{where}的牌" if pvp else (f"你翻开了{where}的牌" if actor == "human"
                                                       else f"伙伴翻开了{where}的牌")
        if kind == "match" and len(indices) == 2:
            symbol = event.get("symbol", "?")
            return (f"{who}配对成功：{position(indices[0])}和{position(indices[1])}都是「{symbol}」")
        if kind == "win" and len(indices) == 2:
            symbol = event.get("symbol", "?")
            return (f"{who}配完最后一对{position(indices[0])}和{position(indices[1])}的「{symbol}」，"
                    "八对全部找齐")
        if kind == "mismatch":
            return f"{who}翻出两张不同的牌，牌已经盖回去了"
        if kind == "concede":
            return f"{who}认输了" if pvp else "这一局先收在这里"
        return ""
