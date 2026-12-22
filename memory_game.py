"""Server-side rules for the 4x4 memory matching game.

The browser only ever sees :meth:`MemoryMatchGame.public`.  Card faces stay in
private rule state until a card is matched, currently open, part of the most
recent mismatch, or explicitly named by a hint.  Every web move is a small JSON
object ``{"flip": index}`` (``index`` from 0 to 15, row-major); a plain integer
is accepted as a convenience.
"""

import json

from .game_api import PUZZLE_GAMES, Game, Turn

ROWS = 4
COLS = 4
TOTAL_CARDS = ROWS * COLS
TOTAL_PAIRS = TOTAL_CARDS // 2
SYMBOLS = ("春", "夏", "秋", "冬", "梅", "兰", "竹", "菊")

# A finished game takes at least one move per pair (8) and the record we keep
# is intentionally bounded.  Values outside this range are ignored on restart.
MIN_BEST_MOVES = TOTAL_PAIRS
MAX_BEST_MOVES = 9999


def position(index):
    """Human-readable, one-based position for a row-major card index."""
    row, col = divmod(index, COLS)
    return f"第 {row + 1} 行第 {col + 1} 列"


def parse_flip(text):
    """Return a card index for a move payload, or ``None`` when malformed.

    Accepted forms: ``{"flip": 0..15}``, a bare integer ``0..15``, or a JSON
    string containing either of those.  Booleans, floats, strings inside the
    payload, out-of-range numbers and arbitrary objects are rejected without
    raising.
    """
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
    elif isinstance(text, int) and not isinstance(text, bool):
        payload = text
    else:
        return None

    if isinstance(payload, dict):
        if "flip" not in payload:
            return None
        value = payload["flip"]
    else:
        value = payload

    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if not 0 <= value < TOTAL_CARDS:
        return None
    return value


def _next_seq(data):
    data["event_seq"] = int(data.get("event_seq", 0)) + 1
    return data["event_seq"]


def _previous_best(previous_view):
    """Read only the safe, already-public best_moves field from a prior view."""
    if not isinstance(previous_view, dict):
        return None
    value = previous_view.get("best_moves")
    if type(value) is not int:
        return None
    if not MIN_BEST_MOVES <= value <= MAX_BEST_MOVES:
        return None
    return value


def _event_view(event):
    """Copy only allowlisted last_event fields.

    Every symbol they can contain is already public: a just-opened card, a
    matched pair, the most recent mismatch, or an explicit hint.
    """
    if not isinstance(event, dict):
        return {"seq": 0, "type": "start"}
    view = {"seq": event.get("seq", 0) if type(event.get("seq", 0)) is int else 0,
            "type": event.get("type", "start") if isinstance(event.get("type"), str) else "start"}
    if "index" in event and type(event["index"]) is int:
        view["index"] = event["index"]
    if isinstance(event.get("indices"), list):
        view["indices"] = [value for value in event["indices"] if type(value) is int]
    if isinstance(event.get("symbol"), str):
        view["symbol"] = event["symbol"]
    if isinstance(event.get("symbols"), list):
        view["symbols"] = [value for value in event["symbols"] if isinstance(value, str)]
    if "new_best" in event:
        view["new_best"] = bool(event["new_best"])
    return view


def _mismatch_view(mismatch):
    if not isinstance(mismatch, dict):
        return None
    indices = mismatch.get("indices")
    symbols = mismatch.get("symbols")
    seq = mismatch.get("seq")
    if (not isinstance(indices, list) or len(indices) != 2
            or any(type(value) is not int or not 0 <= value < TOTAL_CARDS for value in indices)
            or not isinstance(symbols, list) or len(symbols) != 2
            or any(not isinstance(value, str) for value in symbols)
            or type(seq) is not int):
        return None
    return {"seq": seq, "indices": list(indices), "symbols": list(symbols)}


def _hint_view(hint):
    if not isinstance(hint, dict):
        return None
    indices = hint.get("indices")
    symbol = hint.get("symbol")
    text = hint.get("text")
    if (not isinstance(indices, list) or len(indices) != 2
            or any(type(value) is not int or not 0 <= value < TOTAL_CARDS for value in indices)
            or not isinstance(symbol, str) or not isinstance(text, str)):
        return None
    return {"indices": list(indices), "symbol": symbol, "text": text}


class MemoryMatchGame(Game):
    name = "记忆翻牌"
    short_name = "翻牌"
    aliases = ("翻牌", "翻翻乐", "记忆配对", "memory", "memory match")
    description = "翻开两张牌，把藏起来的八对图案都找出来。记性好的你，几步能全部配对？"
    icon = "❖"
    category = PUZZLE_GAMES
    web_script = "games/memory-match.js"
    duration = "2–5 分钟"
    quick_messages = (
        ("记住啦", "我已经记住刚才翻开的牌了，继续下一对。"),
        ("帮我记牌", "到目前为止翻到过哪些图案？帮我回忆一下它们的位置和图案，别透露还没翻开的牌。"),
        ("夸夸我", "夸夸我刚才的配对表现吧。"),
        ("慢慢来", "我想慢慢记这一局，不着急，你陪我看着就好。"),
    )

    # ---------------------------------------------------------------- lifecycle
    def start(self, config, rng):
        return self.restart(config, rng, {})

    def restart(self, config, rng, previous_view):
        deck = [symbol for symbol in SYMBOLS for _ in range(2)]
        rng.shuffle(deck)
        return {
            "cards": deck,
            "matched": [False] * TOTAL_CARDS,
            "open": None,
            "moves": 0,
            "flips": 0,
            "pairs_found": 0,
            "best_moves": _previous_best(previous_view),
            "hint": None,
            "hint_count": 0,
            "last_event": {"seq": 0, "type": "start"},
            "last_mismatch": None,
            "event_seq": 0,
        }

    def controls(self, data):
        return {"type": "custom", "again_label": "再翻一局", "concede_label": "结束本局"}

    # ------------------------------------------------------------------- views
    def public(self, data, viewer="human"):
        """Explicit allowlist of public state.

        A card's symbol is exposed only while it is permanently matched, is the
        single currently open card, or is part of the most recent mismatch (so
        the UI can show both mismatched faces for its short local hold).  Every
        other card has ``symbol: None``.
        """
        matched = data["matched"]
        open_index = data["open"]
        mismatch = _mismatch_view(data.get("last_mismatch"))
        mismatch_indices = set(mismatch["indices"]) if mismatch else set()
        cards = []
        for index, symbol in enumerate(data["cards"]):
            if matched[index]:
                state, shown = "matched", symbol
            elif index == open_index:
                state, shown = "open", symbol
            elif index in mismatch_indices:
                state, shown = "mismatch", symbol
            else:
                state, shown = "hidden", None
            cards.append({"index": index, "row": index // COLS, "col": index % COLS,
                          "state": state, "symbol": shown})
        return {
            "total_pairs": TOTAL_PAIRS,
            "pairs_found": data["pairs_found"],
            "moves": data["moves"],
            "flips": data["flips"],
            "best_moves": data["best_moves"],
            "open": open_index,
            "cards": cards,
            "hint": _hint_view(data.get("hint")),
            "last_event": _event_view(data.get("last_event")),
            "last_mismatch": mismatch,
        }

    def opening(self, data):
        best = data.get("best_moves")
        record = f"你之前的最好成绩是 {best} 步，这次看看能不能刷新它。" if best else "把八对全部配对后，会记下你用的步数。"
        return Turn(
            "记忆翻牌开始啦：16 张牌背面朝上，藏着 8 对图案。每次翻开两张，一样就配对成功，"
            "不一样就记住位置，它们会先亮一小会儿再盖回去。翻第二张才算 1 步。"
            f"{record}先点一张牌翻开吧。",
            "playful", generated=True)

    def instructions(self, data):
        best = data.get("best_moves")
        record = f"跨局最佳纪录是 {best} 步。" if best else "还没有跨局最佳纪录。"
        return (
            "记忆翻牌是单人益智配对游戏：4×4 共 16 张牌、8 对图案，开局由服务端随机洗牌，全部背面朝上。"
            "每回合依次翻开两张牌：翻第一张后它保持可见；再翻第二张，若两张图案相同就永久配对成功，"
            "若不同则两张短暂显示后自动盖回；只有翻第二张才记 1 步，翻牌次数单独计入 flips。"
            "已配对或当前已经翻开的牌不能重复选择，越界、重复或格式错误的输入不会改变任何状态。"
            "把 8 对全部配对即完成挑战，outcome 为 puzzle_win；在“更多”中可主动结束本局（outcome 为 stopped）、"
            "查看提示或重开。提示会点名一对尚未配对的牌的位置和图案，不翻牌、不计步、不改变棋盘。"
            "公开视图只展示已配对、当前翻开、最近一次不匹配以及提示明确点名的牌面，其余暗牌不公开。"
            "网页点击卡牌会提交 {\"flip\": 0-15}（行优先，0 是左上角）；也可直接发送 0-15 的整数。"
            f"公开字段包括 pairs_found、total_pairs、moves、flips、best_moves、open、cards、hint、last_event、last_mismatch。{record}"
        )

    # ------------------------------------------------------------------- moves
    def advance(self, data, text, rng):
        if data["pairs_found"] >= TOTAL_PAIRS:
            return Turn("八对都已经配对完成啦，这局挑战已经结束。想再玩可以点“再翻一局”。",
                        "impressed", True, "puzzle_win", generated=True)
        index = parse_flip(text)
        if index is None:
            return Turn("没认出这一步。在棋盘上点一张还没翻开的牌就行，这一步不算数。",
                        generated=True)
        if data["matched"][index]:
            return Turn(f"{position(index)}的牌已经配对成功了，换一张还没配对的牌吧。",
                        generated=True)
        first = data["open"]
        if first == index:
            return Turn(f"{position(index)}的牌已经翻开了，再翻另一张来配对。",
                        generated=True)

        symbol = data["cards"][index]
        data["last_mismatch"] = None
        data["flips"] += 1
        if first is None:
            data["open"] = index
            seq = _next_seq(data)
            data["last_event"] = {"seq": seq, "type": "first_flip", "index": index,
                                  "indices": [index], "symbol": symbol}
            return Turn(f"翻开了{position(index)}的「{symbol}」。记住它，再翻一张看看能不能配上。",
                        "curious", generated=True)

        first_symbol = data["cards"][first]
        data["open"] = None
        data["moves"] += 1
        seq = _next_seq(data)
        if first_symbol == symbol:
            data["matched"][first] = True
            data["matched"][index] = True
            data["pairs_found"] += 1
            hint = data.get("hint")
            if isinstance(hint, dict) and set(hint.get("indices", ())) & {first, index}:
                data["hint"] = None
            if data["pairs_found"] >= TOTAL_PAIRS:
                previous_best = data.get("best_moves")
                new_best = False
                if MIN_BEST_MOVES <= data["moves"] <= MAX_BEST_MOVES and (
                        previous_best is None or data["moves"] < previous_best):
                    data["best_moves"] = data["moves"]
                    new_best = True
                data["last_event"] = {"seq": seq, "type": "win", "indices": [first, index],
                                      "symbol": symbol, "new_best": new_best}
                best = data.get("best_moves")
                record = (f"新的最佳纪录：{best} 步！" if new_best
                          else f"目前的最佳纪录是 {best} 步。" if best else "")
                return Turn(
                    f"配对成功！{position(first)}和{position(index)}都是「{symbol}」。"
                    f"八对全部找齐，用了 {data['moves']} 步、翻牌 {data['flips']} 次。{record}"
                    "这局挑战完成，想再玩可以点“再翻一局”。",
                    "impressed", True, "puzzle_win", generated=True)
            data["last_event"] = {"seq": seq, "type": "match", "indices": [first, index],
                                  "symbol": symbol}
            return Turn(
                f"配对成功！{position(first)}和{position(index)}都是「{symbol}」，"
                f"已经找到 {data['pairs_found']}/{TOTAL_PAIRS} 对。继续翻两张吧。",
                "playful", generated=True)

        data["last_mismatch"] = {"seq": seq, "indices": [first, index],
                                 "symbols": [first_symbol, symbol]}
        data["last_event"] = {"seq": seq, "type": "mismatch", "indices": [first, index],
                              "symbols": [first_symbol, symbol]}
        return Turn(
            f"不是一对：{position(first)}是「{first_symbol}」，{position(index)}是「{symbol}」。"
            "记住它们的位置，牌马上盖回去；下一次从新的一张开始。",
            "playful", generated=True)

    # -------------------------------------------------------------------- hint
    def hint(self, data):
        """Point at one pairable pair without touching cards, moves or flips."""
        if data["pairs_found"] >= TOTAL_PAIRS:
            return Turn("八对都已经配对完成，这一局不需要提示啦。", "impressed", generated=True)
        open_index = data["open"]
        unmatched = [index for index in range(TOTAL_CARDS) if not data["matched"][index]]
        pairs = []
        for symbol in SYMBOLS:
            positions = [index for index in unmatched if data["cards"][index] == symbol]
            if len(positions) == 2:
                pairs.append(tuple(positions))
        pairs.sort()
        if not pairs:
            return Turn("现在没有可以提示的未配对牌。", generated=True)

        current = data.get("hint")
        current_pair = None
        if isinstance(current, dict) and isinstance(current.get("indices"), list):
            candidate = tuple(sorted(value for value in current["indices"] if type(value) is int))
            if candidate in pairs:
                current_pair = candidate

        chosen = None
        if open_index is not None:
            chosen = next((pair for pair in pairs if open_index in pair), None)
        if chosen is None:
            if current_pair is not None:
                chosen = pairs[(pairs.index(current_pair) + 1) % len(pairs)]
            else:
                chosen = pairs[int(data.get("hint_count", 0)) % len(pairs)]

        first, second = chosen
        symbol = data["cards"][first]
        if open_index in chosen:
            text = (f"刚翻开的牌和另一张是一对：{position(first)}、{position(second)}"
                    f"都是「{symbol}」。")
        else:
            text = f"{position(first)}和{position(second)}是一对，图案是「{symbol}」。"
        data["hint_count"] = int(data.get("hint_count", 0)) + 1
        data["hint"] = {"indices": [first, second], "symbol": symbol, "text": text}
        seq = _next_seq(data)
        data["last_event"] = {"seq": seq, "type": "hint", "indices": [first, second],
                              "symbol": symbol}
        return Turn(f"给你一点提示：{text}这一步不计步数，棋盘也不会变。", "playful", generated=True)

    def concede(self, data):
        return Turn(
            f"这一局先收在这里：已经找到 {data['pairs_found']}/{TOTAL_PAIRS} 对，"
            f"用了 {data['moves']} 步、翻牌 {data['flips']} 次。想继续时点“再翻一局”，下一局会重新洗牌。",
            "relaxed", True, "stopped", generated=True)

    # ------------------------------------------------------------------ bridge
    def describe_action(self, data, text):
        index = parse_flip(text)
        if index is None:
            return "尝试翻牌（位置无效）"
        if data["matched"][index]:
            return f"点了{position(index)}（已经配对）"
        if data.get("open") == index:
            return f"又点了已经翻开的{position(index)}"
        return f"翻开{position(index)}的牌"

    def scene_details(self, view):
        if not isinstance(view, dict):
            return None
        pairs = view.get("pairs_found", 0)
        total = view.get("total_pairs", TOTAL_PAIRS)
        moves = view.get("moves", 0)
        flips = view.get("flips", 0)
        best = view.get("best_moves")
        if type(pairs) is not int:
            pairs = 0
        if type(total) is not int:
            total = TOTAL_PAIRS
        if type(moves) is not int:
            moves = 0
        if type(flips) is not int:
            flips = 0
        if type(best) is not int:
            best = None
        summary = (f"记忆翻牌：已配对 {pairs}/{total} 对，步数 {moves}，翻牌 {flips} 次"
                   + (f"，最佳纪录 {best} 步" if best else ""))
        event = view.get("last_event") if isinstance(view.get("last_event"), dict) else {}
        hint = _hint_view(view.get("hint"))
        return {
            "summary": summary + "。",
            "progress": f"{pairs}/{total}",
            "pairs_found": pairs,
            "total_pairs": total,
            "moves": moves,
            "flips": flips,
            "best_moves": best,
            "last_event": self._event_summary(event),
            "hint": hint["text"] if hint else "",
        }

    @staticmethod
    def _event_summary(event):
        kind = event.get("type") if isinstance(event, dict) else ""
        indices = event.get("indices") if isinstance(event, dict) else None
        if not isinstance(indices, list):
            indices = []
        if kind == "start":
            return "刚刚开局，牌都还盖着"
        if kind == "first_flip" and len(indices) == 1 and 0 <= indices[0] < TOTAL_CARDS:
            return f"翻开了{position(indices[0])}的牌"
        if kind in {"match", "win"} and len(indices) == 2 and all(
                0 <= value < TOTAL_CARDS for value in indices):
            symbol = event.get("symbol", "")
            if kind == "win":
                return f"全部 {TOTAL_PAIRS} 对配对完成，最后一对是{position(indices[0])}和{position(indices[1])}的「{symbol}」"
            return f"配对成功：{position(indices[0])}和{position(indices[1])}都是「{symbol}」"
        if kind == "mismatch":
            return "翻出两张不同的牌，已经盖回去了"
        if kind == "hint" and len(indices) == 2 and all(
                0 <= value < TOTAL_CARDS for value in indices):
            return f"提示了{position(indices[0])}和{position(indices[1])}是一对"
        return ""
