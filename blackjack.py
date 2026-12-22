"""Server-side rules for 21 点 (Blackjack): one player against a local dealer.

Only :meth:`BlackjackGame.public` crosses the browser/model boundary.  The
private rule state keeps the ordered deck and both hands.  While the player is
still acting, the dealer's second card (the hole card) never appears in a
public view, a message, or a ``last_event`` payload; the deck itself is never
published at all.  Web moves are tiny JSON objects -- ``{"action": "hit"}`` or
``{"action": "stand"}`` -- accepted as a JSON string or an already-decoded
dict.  Anything else leaves the table untouched and gets a friendly reply.

Rules in one place:

* a standard 52-card deck (4 suits x A, 2..10, J, Q, K) shuffled with
  ``rng.shuffle``;
* aces count 1 or 11 (the largest total that does not exceed 21); J/Q/K = 10;
* the player is dealt two cards first, then the dealer gets two (up, hole);
* a two-card 21 is a natural blackjack.  Any natural is revealed and settled
  immediately: a player natural beats an ordinary 21, two naturals push, and a
  dealer natural beats every non-natural hand;
* a player bust loses at once and the dealer does not draw; reaching exactly
  21 after a hit stands automatically;
* after a stand the dealer draws while its total is below 17 and stands on
  every 17 or more, including soft 17 (S17); then the totals are compared
  (higher wins, equal totals push, a dealer bust wins for the player);
* multi-card hands, including five-card hands ("五龙"), simply count their
  total with no extra bonus or penalty.
"""

import json

from .game_api import CASUAL_GAMES, Game, Turn

SUITS = ("spades", "hearts", "diamonds", "clubs")
SUIT_SYMBOLS = {"spades": "♠", "hearts": "♥", "diamonds": "♦", "clubs": "♣"}
SUIT_NAMES = {"spades": "黑桃", "hearts": "红桃", "diamonds": "方块", "clubs": "梅花"}
RED_SUITS = ("hearts", "diamonds")
RANKS = ("A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K")
RANK_VALUES = {
    "A": 11, "2": 2, "3": 3, "4": 4, "5": 5, "6": 6, "7": 7,
    "8": 8, "9": 9, "10": 10, "J": 10, "Q": 10, "K": 10,
}

BLACKJACK = 21
DEALER_STAND_TOTAL = 17
DECK_SIZE = 52
ACTIONS = ("hit", "stand")
# Private ``status`` values and the framework outcomes they map to.
STATUS_OUTCOMES = {"won": "user_won", "lost": "bot_won", "draw": "draw", "stopped": "stopped"}
OUTCOME_STATUS = {outcome: status for status, outcome in STATUS_OUTCOMES.items()}
STATUSES = ("playing", "won", "lost", "draw", "stopped")
RESULT_TEXT = {"won": "你赢了", "lost": "庄家赢了", "draw": "平局", "stopped": "本局已收起"}
EVENT_TYPES = ("start", "hit", "stand", "natural", "bust", "concede")
FEELINGS = {"user_won": "impressed", "bot_won": "nervous", "draw": "playful", "stopped": "relaxed"}

MAX_PAYLOAD_LENGTH = 240
MAX_MESSAGE_LENGTH = 600
MAX_ROUNDS = 9999
CORRUPT_MESSAGE = (
    "这一局的数据有点问题，暂时没法继续操作；可以在“更多”里结束本局，"
    "再点“再来一局”重新发牌。"
)

CARD_VIEW_KEYS = frozenset({"rank", "suit", "symbol", "value", "red", "label", "name"})
PUBLIC_KEYS = frozenset({
    "player_hand", "dealer_hand", "dealer_hidden", "dealer_revealed",
    "player_total", "player_soft", "dealer_total", "dealer_soft",
    "status", "outcome", "finished", "result_text", "message",
    "can_hit", "can_stand", "actions", "last_event", "round_count",
})
DATA_KEYS = frozenset({
    "deck", "player_hand", "dealer_hand", "status", "message",
    "last_event", "event_seq", "round_count",
})


# --------------------------------------------------------------------- cards
def build_deck():
    """Return a fresh, ordered 52-card deck; each card is ``{rank, suit}``."""
    return [{"rank": rank, "suit": suit} for suit in SUITS for rank in RANKS]


def is_card(card):
    """True only for a well-formed ``{"rank": ..., "suit": ...}`` card."""
    if not isinstance(card, dict):
        return False
    rank = card.get("rank")
    suit = card.get("suit")
    return (isinstance(rank, str) and rank in RANK_VALUES
            and isinstance(suit, str) and suit in SUIT_SYMBOLS)


def card_value(card):
    """Face value of one card (an ace is 11 here); malformed cards count 0."""
    if not is_card(card):
        return 0
    return RANK_VALUES[card["rank"]]


def hand_total(cards):
    """Best blackjack total not above 21: aces are 11 when they fit, else 1.

    Invalid entries are ignored so a damaged save cannot raise.  Multiple aces
    are all reduced by ten one at a time until the total fits (e.g. four aces
    are 14, not 44 or 24).  A bust total is returned as-is (e.g. 23).
    """
    if not isinstance(cards, (list, tuple)):
        return 0
    total = 0
    aces = 0
    for card in cards:
        if not is_card(card):
            continue
        if card["rank"] == "A":
            aces += 1
            total += 11
        else:
            total += RANK_VALUES[card["rank"]]
    while total > BLACKJACK and aces:
        total -= 10
        aces -= 1
    return total


def hand_is_soft(cards):
    """True when a valid ace currently counts as 11 (a "soft" hand)."""
    if not isinstance(cards, (list, tuple)):
        return False
    base = 0
    aces = 0
    for card in cards:
        if not is_card(card):
            continue
        if card["rank"] == "A":
            aces += 1
            base += 1
        else:
            base += RANK_VALUES[card["rank"]]
    return aces > 0 and base + 10 <= BLACKJACK


def is_natural(cards):
    """A natural blackjack is exactly two cards totalling 21 (A + ten-value)."""
    return (isinstance(cards, (list, tuple)) and len(cards) == 2
            and all(is_card(card) for card in cards) and hand_total(cards) == BLACKJACK)


def dealer_should_hit(total):
    """S17: the dealer draws below 17 and stands on every 17 or more."""
    return type(total) is int and total < DEALER_STAND_TOTAL


def card_label(card):
    """Compact human label such as ``♠A``; malformed cards become ``?``."""
    if not is_card(card):
        return "?"
    return f"{SUIT_SYMBOLS[card['suit']]}{card['rank']}"


def hand_label(cards):
    if not isinstance(cards, (list, tuple)):
        return ""
    return "、".join(card_label(card) for card in cards if is_card(card))


def card_view(card):
    """Explicit public projection of one card, or ``None`` for a bad card."""
    if not is_card(card):
        return None
    rank = card["rank"]
    suit = card["suit"]
    symbol = SUIT_SYMBOLS[suit]
    return {
        "rank": rank,
        "suit": suit,
        "symbol": symbol,
        "value": RANK_VALUES[rank],
        "red": suit in RED_SUITS,
        "label": f"{symbol}{rank}",
        "name": f"{SUIT_NAMES[suit]}{rank}",
    }


def parse_action(text):
    """Return ``"hit"``/``"stand"`` for a valid payload, else ``None``.

    Accepted forms: ``{"action": "hit"}`` / ``{"action": "stand"}`` as a dict
    or a JSON string.  Bare ``hit`` / ``stand`` (and their JSON-string quoted
    forms) are accepted as a small convenience for typed chat input.  All
    other values -- unknown actions, wrong types, extra nesting, overlong or
    malformed JSON, numbers, booleans, lists, bytes -- are rejected without
    raising.  Extra keys beside ``action`` are ignored.
    """
    if isinstance(text, dict):
        payload = text
    elif isinstance(text, str):
        raw = text.strip()
        if not raw or len(raw) > MAX_PAYLOAD_LENGTH:
            return None
        if raw in ACTIONS:
            return raw
        try:
            payload = json.loads(raw)
        except (ValueError, RecursionError):
            return None
        if isinstance(payload, str):
            payload = payload.strip()
            return payload if payload in ACTIONS else None
    else:
        return None
    if not isinstance(payload, dict):
        return None
    action = payload.get("action")
    if isinstance(action, str) and action in ACTIONS:
        return action
    return None


# ----------------------------------------------------------------- internals
def _valid_table(data):
    """Return ``(player, dealer, deck)`` for a sound playing state, else None."""
    if not isinstance(data, dict) or data.get("status") != "playing":
        return None
    player = data.get("player_hand")
    dealer = data.get("dealer_hand")
    deck = data.get("deck")
    if not isinstance(player, list) or not isinstance(dealer, list) or not isinstance(deck, list):
        return None
    if len(player) < 2 or len(dealer) < 2:
        return None
    if len(player) + len(dealer) + len(deck) > DECK_SIZE:
        return None
    for card in player + dealer + deck:
        if not is_card(card):
            return None
    if hand_total(player) > BLACKJACK:
        # A live hand is never allowed to sit above 21: reaching a bust ends
        # the hand at once, so such a save is damaged rather than playable.
        return None
    return player, dealer, deck


def _next_seq(data):
    current = data.get("event_seq")
    seq = current + 1 if type(current) is int and current >= 0 else 1
    data["event_seq"] = seq
    return seq


def _previous_round(previous_view):
    """Carry over only a strictly validated, already-public round counter."""
    if not isinstance(previous_view, dict):
        return 1
    value = previous_view.get("round_count")
    if type(value) is int and 1 <= value < MAX_ROUNDS:
        return value + 1
    return 1


def _same_card(left, right):
    return (is_card(left) and is_card(right)
            and left["rank"] == right["rank"] and left["suit"] == right["suit"])


def _default_message(status):
    if status == "playing":
        return "轮到你行动：要牌还是停牌？"
    return f"{RESULT_TEXT.get(status, '本局已结束')}。想再玩可以点“再来一局”。"


def _event_view(event, *, revealed, player):
    """Explicit allowlist for the last event; strips hole-card data while playing."""
    view = {"seq": 0, "type": "start"}
    if not isinstance(event, dict):
        return view
    seq = event.get("seq")
    if type(seq) is int and seq >= 0:
        view["seq"] = seq
    kind = event.get("type")
    if isinstance(kind, str) and kind in EVENT_TYPES:
        view["type"] = kind
    card = event.get("card")
    if isinstance(card, dict) and is_card(card):
        view["card"] = card_view(card)
    drew = event.get("dealer_drew")
    if isinstance(drew, list):
        view["dealer_drew"] = [card_view(item) for item in drew if is_card(item)]
    winner = event.get("winner")
    if isinstance(winner, str) and winner in ("player", "dealer", "both"):
        view["winner"] = winner
    outcome = event.get("outcome")
    if isinstance(outcome, str) and outcome in OUTCOME_STATUS:
        view["outcome"] = outcome
    if type(event.get("auto")) is bool:
        view["auto"] = event["auto"]
    if revealed:
        return view

    # While the player is acting, only "start" or the player's own "hit" may be
    # public.  A hit card must actually sit in the player's visible hand, so a
    # forged event can never smuggle the hole card or the still-hidden deck.
    if view["type"] not in ("start", "hit"):
        return {"seq": view["seq"], "type": "start"}
    if "dealer_drew" in view or "winner" in view or "outcome" in view:
        return {"seq": view["seq"], "type": "start"}
    if view["type"] == "start":
        return {"seq": view["seq"], "type": "start"}
    if "card" in view:
        raw = event.get("card")
        if not any(_same_card(raw, held) for held in player):
            return {"seq": view["seq"], "type": "start"}
        return {"seq": view["seq"], "type": "hit", "card": view["card"]}
    return {"seq": view["seq"], "type": "hit"}


def _safe_int(value, low=0, high=10 ** 6, default=0):
    return value if type(value) is int and low <= value <= high else default


# --------------------------------------------------------------------- game
class BlackjackGame(Game):
    name = "21 点"
    short_name = "21点"
    aliases = ("21点", "二十一点", "blackjack", "扑克21点", "black jack", "blackjack21")
    description = "经典单人 21 点（Blackjack）：你和庄家各拿两张牌，要牌或停牌，把点数贴近 21 又不爆牌。"
    icon = "♠"
    category = CASUAL_GAMES
    web_script = "games/blackjack.js"
    duration = "1–3 分钟"
    quick_messages = (
        ("给我点思路", "现在这手牌该要还是该停？说说你的判断思路就好，别替我操作，也别猜庄家的暗牌。"),
        ("有点紧张", "这手牌看得我有点紧张，帮我稳稳心态，顺便说说现在最该留意什么。"),
        ("A 怎么算", "能讲讲我现在这手牌的点数是怎么算的吗？特别是 A 算 1 还是算 11。"),
        ("夸夸我", "夸夸我在 21 点牌桌上的表现吧，赢也好输也好都算数。"),
    )

    # ------------------------------------------------------------ lifecycle
    def start(self, config, rng):
        return self._new_round(rng, 1)

    def restart(self, config, rng, previous_view):
        """Shuffle a brand-new deck; never reuse hands or hole cards from a view."""
        return self._new_round(rng, _previous_round(previous_view))

    def _new_round(self, rng, round_count):
        deck = build_deck()
        rng.shuffle(deck)
        # Deal order: player's first card, player's second card, dealer's
        # up-card, dealer's hole card.  ``deck`` keeps the remaining order.
        player = [deck.pop(0), deck.pop(0)]
        dealer = [deck.pop(0), deck.pop(0)]
        data = {
            "deck": deck,
            "player_hand": player,
            "dealer_hand": dealer,
            "status": "playing",
            "message": self._opening_table_message(player, dealer[0]),
            "last_event": {"seq": 1, "type": "start"},
            "event_seq": 1,
            "round_count": round_count,
        }
        if is_natural(player) or is_natural(dealer):
            self._settle_natural(data)
        return data

    def _opening_table_message(self, player, upcard):
        soft = "（软牌）" if hand_is_soft(player) else ""
        return (f"21 点开局：你拿到 {hand_label(player)}（{hand_total(player)} 点{soft}），"
                f"庄家明牌 {card_label(upcard)}。轮到你，要牌还是停牌？")

    def controls(self, data):
        # The custom renderer draws the table and its two big buttons; the
        # shared “更多” menu still offers 提示 / 暂停 / 结束本局, and the shared
        # result area offers 再来一局 once the room is finished.
        return {"type": "custom", "again_label": "再来一局", "concede_label": "结束本局", "hint": True}

    # ----------------------------------------------------------------- views
    def public(self, data, viewer="human"):
        """Explicit allowlist of client-safe state; never the deck or hole card."""
        source = data if isinstance(data, dict) else {}
        raw_status = source.get("status")
        ended = isinstance(raw_status, str) and raw_status in STATUS_OUTCOMES
        known = ended or raw_status == "playing"
        status = raw_status if known else "playing"

        player_raw = source.get("player_hand")
        dealer_raw = source.get("dealer_hand")
        player = [card for card in player_raw[:DECK_SIZE] if is_card(card)] if isinstance(player_raw, list) else []
        dealer = [card for card in dealer_raw[:DECK_SIZE] if is_card(card)] if isinstance(dealer_raw, list) else []

        playable = bool(known and status == "playing" and _valid_table(source) is not None)
        revealed = bool(ended)
        shown_dealer = dealer if revealed else dealer[:1]
        hidden = 0 if revealed else max(len(dealer) - 1, 0)

        player_total = hand_total(player)
        dealer_total = hand_total(shown_dealer)
        player_soft = hand_is_soft(player)
        dealer_soft = hand_is_soft(shown_dealer)
        deck = source.get("deck")
        can_hit = bool(playable and player_total < BLACKJACK and isinstance(deck, list) and bool(deck))
        can_stand = bool(playable and player_total <= BLACKJACK)
        actions = [name for name, allowed in (("hit", can_hit), ("stand", can_stand)) if allowed]

        outcome = STATUS_OUTCOMES.get(status, "") if ended else ""
        finished = bool(ended)
        result_text = RESULT_TEXT.get(status, "") if ended else ""

        if not known or (status == "playing" and not playable):
            message = CORRUPT_MESSAGE
        else:
            message = source.get("message")
            if not isinstance(message, str) or not message.strip():
                message = _default_message(status)
            message = message.strip()
            if len(message) > MAX_MESSAGE_LENGTH:
                message = message[:MAX_MESSAGE_LENGTH - 1].rstrip() + "…"

        return {
            "player_hand": [card_view(card) for card in player],
            "dealer_hand": [card_view(card) for card in shown_dealer],
            "dealer_hidden": hidden,
            "dealer_revealed": revealed,
            "player_total": player_total,
            "player_soft": bool(player_soft),
            "dealer_total": dealer_total,
            "dealer_soft": bool(dealer_soft),
            "status": status if known else "playing",
            "outcome": outcome,
            "finished": finished,
            "result_text": result_text,
            "message": message,
            "can_hit": can_hit,
            "can_stand": can_stand,
            "actions": actions,
            "last_event": _event_view(source.get("last_event"), revealed=revealed, player=player),
            "round_count": _safe_int(source.get("round_count"), 1, MAX_ROUNDS, 1),
        }

    def opening(self, data):
        """Opening line; returns a finished Turn when the deal itself is a natural."""
        view = self.public(data)
        outcome = view["outcome"]
        if view["finished"]:
            return Turn(view["message"] or _default_message(view["status"]),
                        FEELINGS.get(outcome, "playful"), True, outcome, generated=True)
        if (not view["player_hand"] or not view["dealer_hand"]
                or not (view["can_hit"] or view["can_stand"])):
            return Turn(CORRUPT_MESSAGE, "nervous", generated=True)
        hand = "、".join(card["label"] for card in view["player_hand"])
        soft = "（软牌）" if view["player_soft"] else ""
        up = view["dealer_hand"][0]["label"]
        return Turn(
            f"21 点开局！你的手牌：{hand}，共 {view['player_total']} 点{soft}；"
            f"庄家明牌 {up}，暗牌先盖着。轮到你：要牌再拿一张，或停牌交给庄家。"
            "超过 21 点就爆牌；首两张 21 点是自然黑杰克，双方都是则平局。",
            "playful", generated=True)

    def instructions(self, data):
        return (
            "21 点（Blackjack）是玩家与本地庄家对战的单人纸牌游戏，庄家按固定规则补牌，不是模型调用，也没有 AI 延时。"
            "牌组为去掉大小王的标准 52 张牌：4 种花色各含 A、2、3、4、5、6、7、8、9、10、J、Q、K，"
            "每局开始时由服务端用 rng.shuffle 洗牌。A 可算 1 或 11（取不超过 21 点的最大值），J/Q/K 各算 10 点。"
            "发牌顺序：先给玩家 2 张，再给庄家 2 张（第一张明牌、第二张暗牌），玩家先手。"
            "若玩家或庄家首两张就是 21 点，称为自然黑杰克：立即亮牌结算；玩家自然黑杰克胜过普通 21 点；"
            "双方都是自然黑杰克则为平局；只有庄家是自然黑杰克时庄家直接获胜。自然黑杰克结算后本局结束。"
            '玩家动作只有两种：{"action":"hit"} 要牌、{"action":"stand"} 停牌；可提交 JSON 字符串或已解码的 dict，'
            "也接受裸字符串 hit / stand 作为便捷写法。其它动作、错误格式和未知类型都不会改变牌局状态，只会收到提示；"
            "额外字段会被忽略，只看 action 是否为白名单里的 hit 或 stand。"
            "要牌后若玩家总点数超过 21 立即爆牌（status=lost，outcome=bot_won），庄家不必补牌；"
            "要牌后恰好 21 点会自动停牌并进入庄家回合。"
            "停牌后庄家自动补牌：只要总点数小于 17 就继续要牌，达到 17 点或以上即停；"
            "软 17（A 按 11 点计的 17 点）也停牌（S17），庄家不会因为“软”而继续要牌。"
            "庄家爆牌则玩家胜（user_won）；否则比较双方总点数，大者胜，相同为平局（draw）。"
            "多张牌（包括五龙）不设额外奖励或自动获胜，只要总点数不超过 21 就按实际点数与庄家比较；庄家同样可以补到多张牌。"
            "终局 status 与 outcome 的对应：won→user_won、lost→bot_won、draw→draw、stopped→stopped；"
            "“更多”菜单里的结束本局（concede）会把进行中的牌局记为 stopped，已经分出胜负的牌局不会被降级。"
            "提示（hint）不改变任何状态，只按简化基础策略给参考：总点数 ≤11 建议要牌；≥17 建议停牌；"
            "12–16 时看庄家明牌，明牌为 2–6 建议停牌，明牌为 7、8、9、10 或 A 建议要牌；"
            "这只是参考，不保证最优，也不会透露暗牌。"
            '网页按钮通过 api.move 提交 {"action":"hit"} / {"action":"stand"}；也可以直接发送同样的 JSON 文本。'
            "公开视图 public 采用显式白名单，只包含 player_hand、dealer_hand、dealer_hidden、dealer_revealed、"
            "player_total、player_soft、dealer_total、dealer_soft、status、outcome、finished、result_text、message、"
            "can_hit、can_stand、actions、last_event、round_count。玩家回合中 dealer_hand 只含庄家第一张明牌，"
            "暗牌数量用 dealer_hidden 表示；dealer_total 此时只统计明牌，结束后才显示完整点数与全部手牌。"
            "public 永远不会包含牌堆 deck、暗牌内容、rng 或其它内部字段。"
            "重开（restart）会重新洗出全新的 52 张牌并重新发牌，只沿用上一局公开且经校验的 round_count 并加 1，"
            "不会复用上一局的牌面、暗牌或牌堆。"
        )

    # ----------------------------------------------------------------- moves
    def advance(self, data, text, rng):
        """Apply a whitelisted hit/stand; illegal payloads never mutate state."""
        if not isinstance(data, dict):
            return Turn(CORRUPT_MESSAGE, "nervous", generated=True)
        status = data.get("status")
        if isinstance(status, str) and status in STATUS_OUTCOMES:
            view = self.public(data)
            return Turn(view["message"] or _default_message(view["status"]),
                        FEELINGS.get(view["outcome"], "playful"), True, view["outcome"], generated=True)
        if status != "playing" or _valid_table(data) is None:
            return Turn(CORRUPT_MESSAGE, "nervous", generated=True)
        action = parse_action(text)
        if action is None:
            return Turn("没认出这个动作。可以点“要牌”或“停牌”；这一步没有改变牌局。",
                        generated=True)
        if action == "hit":
            return self._hit(data)
        return self._stand(data)

    def _hit(self, data):
        player = data["player_hand"]
        deck = data["deck"]
        dealer = data["dealer_hand"]
        if not deck:
            # Only reachable from a hand-edited save; settle at the current
            # totals rather than crashing or looping forever.
            return self._stand(data, lead="牌堆已经见底，自动按停牌结算。", auto=True)
        card = deck.pop(0)
        player.append(card)
        total = hand_total(player)
        if total > BLACKJACK:
            dealer_total = hand_total(dealer)
            message = (
                f"要牌拿到 {card_label(card)}，你的手牌 {hand_label(player)}，共 {total} 点，超过 21 点，爆牌了！"
                f"庄家 {dealer_total} 点，本局庄家赢。想再玩可以点“再来一局”。"
            )
            data["status"] = "lost"
            data["message"] = message
            data["last_event"] = {"seq": _next_seq(data), "type": "bust", "card": card_view(card)}
            return Turn(message, "nervous", True, "bot_won", generated=True)
        if total == BLACKJACK:
            return self._stand(data, lead=f"要牌拿到 {card_label(card)}，你正好 21 点，自动停牌。", auto=True)
        soft = "（软牌）" if hand_is_soft(player) else ""
        message = (f"要牌拿到 {card_label(card)}，你的手牌 {hand_label(player)}，现在 {total} 点{soft}。"
                   "继续要牌，还是停牌？")
        data["message"] = message
        data["last_event"] = {"seq": _next_seq(data), "type": "hit", "card": card_view(card)}
        return Turn(message, "playful", generated=True)

    def _stand(self, data, lead="", auto=False):
        """Let the dealer draw to 17+ (S17), compare totals and settle the hand."""
        player = data["player_hand"]
        dealer = data["dealer_hand"]
        deck = data["deck"]
        drew = []
        while dealer_should_hit(hand_total(dealer)) and deck:
            card = deck.pop(0)
            dealer.append(card)
            drew.append(card)

        player_total = hand_total(player)
        dealer_total = hand_total(dealer)
        player_natural = is_natural(player)
        dealer_natural = is_natural(dealer)
        dealer_soft = hand_is_soft(dealer)

        if dealer_total > BLACKJACK:
            outcome = "user_won"
        elif player_total > BLACKJACK:
            outcome = "bot_won"
        elif player_natural and dealer_natural:
            outcome = "draw"
        elif player_natural:
            outcome = "user_won"
        elif dealer_natural:
            outcome = "bot_won"
        elif player_total > dealer_total:
            outcome = "user_won"
        elif player_total < dealer_total:
            outcome = "bot_won"
        else:
            outcome = "draw"
        status = OUTCOME_STATUS[outcome]

        if lead:
            opening = lead
        else:
            soft = "（软牌）" if hand_is_soft(player) else ""
            opening = f"你停牌，保持 {player_total} 点{soft}。"

        if drew:
            drew_text = "、".join(card_label(card) for card in drew)
            if dealer_total > BLACKJACK:
                dealer_line = f"庄家补牌 {drew_text}，涨到 {dealer_total} 点，爆牌。"
            elif dealer_natural:
                dealer_line = f"庄家补牌 {drew_text}，最终 {dealer_total} 点（自然黑杰克）。"
            else:
                soft = "（软牌，按软 17 停牌）" if dealer_total == DEALER_STAND_TOTAL and dealer_soft else ""
                dealer_line = f"庄家补牌 {drew_text}，最终 {dealer_total} 点{soft}。"
        elif dealer_natural:
            dealer_line = f"庄家亮出暗牌 {card_label(dealer[1])}，首两张是自然黑杰克。"
        elif dealer_total >= DEALER_STAND_TOTAL:
            hole = card_label(dealer[1]) if len(dealer) > 1 else "暗牌"
            if dealer_total == DEALER_STAND_TOTAL and dealer_soft:
                dealer_line = (f"庄家亮出暗牌 {hole}：{hand_label(dealer)}，{dealer_total} 点（软牌）；"
                               "按软 17 停牌规则，不再补牌。")
            else:
                dealer_line = (f"庄家亮出暗牌 {hole}：{hand_label(dealer)}，"
                               f"{dealer_total} 点，达到 17 点，不再补牌。")
        else:
            dealer_line = f"牌堆见底，庄家停在 {dealer_total} 点。"

        if outcome == "user_won":
            if dealer_total > BLACKJACK:
                verdict = "庄家爆牌，你赢了！"
            elif player_natural:
                verdict = "你以自然黑杰克获胜！"
            else:
                verdict = f"你 {player_total} 点，庄家 {dealer_total} 点，你赢了！"
        elif outcome == "bot_won":
            if dealer_natural:
                verdict = "庄家以自然黑杰克获胜。"
            else:
                verdict = f"你 {player_total} 点，庄家 {dealer_total} 点，庄家赢。"
        else:
            verdict = f"双方都是 {player_total} 点，平局。"

        message = f"{opening}{dealer_line}{verdict}想再玩可以点“再来一局”。"
        data["status"] = status
        data["message"] = message
        event = {
            "seq": _next_seq(data),
            "type": "stand",
            "dealer_drew": [card_view(card) for card in drew],
            "outcome": outcome,
        }
        if auto:
            event["auto"] = True
        data["last_event"] = event
        return Turn(message, FEELINGS.get(outcome, "playful"), True, outcome, generated=True)

    def _settle_natural(self, data):
        """Reveal and settle two-card 21s immediately (natural beats ordinary 21)."""
        player = data["player_hand"]
        dealer = data["dealer_hand"]
        player_natural = is_natural(player)
        dealer_natural = is_natural(dealer)
        if player_natural and dealer_natural:
            status, winner, outcome = "draw", "both", "draw"
            message = "双方首两张都是自然黑杰克（21 点），平局。想再玩可以点“再来一局”。"
        elif player_natural:
            status, winner, outcome = "won", "player", "user_won"
            message = (f"自然黑杰克！你的 {hand_label(player)} 首两张就凑成 21 点，胜过普通 21 点，你赢了！"
                       "想再玩可以点“再来一局”。")
        else:
            status, winner, outcome = "lost", "dealer", "bot_won"
            message = (f"庄家亮出暗牌 {card_label(dealer[1])}：{hand_label(dealer)} 是自然黑杰克，"
                       "胜过普通点数，庄家赢。想再玩可以点“再来一局”。")
        data["status"] = status
        data["message"] = message
        data["last_event"] = {"seq": _next_seq(data), "type": "natural", "winner": winner, "outcome": outcome}
        return Turn(message, FEELINGS.get(outcome, "playful"), True, outcome, generated=True)

    # ------------------------------------------------------------------ hint
    def hint(self, data):
        """Simplified basic-strategy advice; never mutates state or peeks at the hole."""
        view = self.public(data)
        if view["finished"]:
            return Turn("这一局已经结束了，不用再提示啦。想再玩可以点“再来一局”。", "relaxed", generated=True)
        if (not view["player_hand"] or not view["dealer_hand"]
                or not (view["can_hit"] or view["can_stand"])):
            return Turn(CORRUPT_MESSAGE, generated=True)
        total = view["player_total"]
        up = view["dealer_hand"][0]
        up_value = up["value"]
        soft_note = "（A 目前按 11 点计，是软牌）" if view["player_soft"] else ""
        if total <= 11:
            advice = "要牌"
            reason = f"你只有 {total} 点（≤11 点），再补一张最多只有 10 点，不会超过 21 点，可以放心要牌。"
        elif total >= 17:
            advice = "停牌"
            if view["player_soft"]:
                reason = f"你已经 {total} 点（≥17 点）{soft_note}；按这里的简化策略建议停牌，见好就收。"
            else:
                reason = f"你已经 {total} 点（≥17 点），再要牌容易爆牌，建议停牌，把压力交给庄家。"
        elif 2 <= up_value <= 6:
            advice = "停牌"
            reason = (f"你 {total} 点（12–16 点）{soft_note}，庄家明牌是 {up['label']}（2–6 点弱牌），"
                      "建议停牌，让庄家先补牌冒险。")
        else:
            advice = "要牌"
            reason = (f"你 {total} 点（12–16 点）{soft_note}，庄家明牌是 {up['label']}（7 点或以上强牌），"
                      "建议要牌，争取把点数提上来。")
        return Turn(
            f"提示（仅供参考）：建议{advice}。{reason}"
            "这只是基础策略的简化参考，不保证最优，也不会改变牌局或透露庄家暗牌。",
            "playful", generated=True)

    # ------------------------------------------------------------- lifecycle
    def concede(self, data):
        """Fold an in-progress hand as ``stopped``; never downgrade a result."""
        if not isinstance(data, dict):
            return Turn("好，这一局先收在这里，记为已收起（stopped）。想再玩可以点“再来一局”，会重新洗牌。",
                        "relaxed", True, "stopped", generated=True)
        status = data.get("status")
        if isinstance(status, str) and status in STATUS_OUTCOMES:
            view = self.public(data)
            return Turn(view["message"] or _default_message(view["status"]),
                        FEELINGS.get(view["outcome"], "relaxed"), True, view["outcome"], generated=True)
        view = self.public(data)
        if view["player_hand"]:
            hand = "、".join(card["label"] for card in view["player_hand"])
            score = f"{view['player_total']} 点"
            soft = "（软牌）" if view["player_soft"] else ""
            message = (f"好，这一局先收在这里：你的手牌 {hand}（{score}{soft}），本局记为已收起（stopped），不算输赢。"
                       "想再玩可以点“再来一局”，会重新洗牌。")
        else:
            message = "好，这一局先收在这里，记为已收起（stopped）。想再玩可以点“再来一局”，会重新洗牌。"
        data["status"] = "stopped"
        data["message"] = message
        data["last_event"] = {"seq": _next_seq(data), "type": "concede"}
        return Turn(message, "relaxed", True, "stopped", generated=True)

    # ---------------------------------------------------------------- bridge
    def describe_action(self, data, text):
        """Readable activity for shared conversation; never echoes the raw payload."""
        action = parse_action(text)
        total = None
        if isinstance(data, dict):
            view = self.public(data)
            if view["player_hand"]:
                total = view["player_total"]
        suffix = f"（当前 {total} 点）" if type(total) is int else ""
        if action == "hit":
            return f"在 21 点牌桌要牌{suffix}"
        if action == "stand":
            return f"在 21 点牌桌停牌{suffix}"
        return "尝试在 21 点牌桌操作（动作无效）"

    def scene_details(self, view):
        """Compact public facts about a committed view; tolerant of bad fields."""
        if not isinstance(view, dict) or not view:
            return None
        raw_status = view.get("status")
        known_status = isinstance(raw_status, str) and raw_status in STATUSES
        given_player = view.get("player_hand") if isinstance(view.get("player_hand"), list) else []
        given_dealer = view.get("dealer_hand") if isinstance(view.get("dealer_hand"), list) else []
        has_cards = any(is_card(card) for card in given_player + given_dealer)
        has_totals = any(type(view.get(key)) is int and 0 <= view.get(key) <= DECK_SIZE * 11
                         for key in ("player_total", "dealer_total"))
        if not (known_status or has_cards or has_totals):
            return None
        status = raw_status if known_status else "playing"
        ended = status in STATUS_OUTCOMES
        outcome = STATUS_OUTCOMES.get(status, "") if ended else ""
        result_text = RESULT_TEXT.get(status, "") if ended else ""

        def _hand(value):
            if not isinstance(value, list):
                return []
            return [card for card in value[:DECK_SIZE] if is_card(card)]

        player = _hand(view.get("player_hand"))
        dealer = _hand(view.get("dealer_hand"))
        player_total = _safe_int(view.get("player_total"), 0, DECK_SIZE * 11, -1)
        if player_total < 0:
            player_total = hand_total(player)
        dealer_total = _safe_int(view.get("dealer_total"), 0, DECK_SIZE * 11, -1)
        if dealer_total < 0:
            dealer_total = hand_total(dealer if ended else dealer[:1])
        hidden = 0 if ended else max(len(dealer) - 1, 0)
        if not ended:
            given_hidden = view.get("dealer_hidden")
            if type(given_hidden) is int and 0 <= given_hidden <= DECK_SIZE:
                hidden = given_hidden
            dealer = dealer[:1]
        player_soft = view.get("player_soft") is True
        dealer_soft = view.get("dealer_soft") is True
        round_count = _safe_int(view.get("round_count"), 1, MAX_ROUNDS, 1)

        player_text = "、".join(card_label(card) for card in player) or "—"
        dealer_text = "、".join(card_label(card) for card in dealer) or "—"
        if ended:
            summary = (f"21 点对局已结束：你 {player_total} 点（{player_text}），"
                       f"庄家 {dealer_total} 点（{dealer_text}），{result_text}（{outcome}）。")
        else:
            soft = "（软牌）" if player_soft else ""
            summary = (f"21 点牌局：你 {player_total} 点{soft}（{player_text}），"
                       f"庄家明牌 {dealer_total} 点（{dealer_text}），另有 {hidden} 张暗牌。")

        event = view.get("last_event")
        last_event = self._event_summary(event, player_total)
        return {
            "summary": summary,
            "player_total": player_total,
            "dealer_total": dealer_total,
            "dealer_hidden": hidden,
            "player_soft": player_soft,
            "dealer_soft": dealer_soft,
            "player_cards": player_text,
            "dealer_cards": dealer_text,
            "status": status,
            "result_text": result_text,
            "last_event": last_event,
            "round_count": round_count,
        }

    @staticmethod
    def _event_summary(event, player_total):
        kind = event.get("type") if isinstance(event, dict) else ""
        card = event.get("card") if isinstance(event, dict) else None
        label = card_label(card) if isinstance(card, dict) else ""
        if kind == "start":
            return "刚刚开局，玩家先手"
        if kind == "hit":
            return f"你要牌拿到 {label}，现在 {player_total} 点" if label else "你要了一张牌"
        if kind == "bust":
            return f"你要牌拿到 {label}，超过 21 点爆牌" if label else "你要牌后爆牌"
        if kind == "stand":
            left = {"user_won": "你赢了", "bot_won": "庄家赢了", "draw": "平局"}.get(event.get("outcome"), "结束")
            return f"你停牌，庄家补牌并结算：{left}"
        if kind == "natural":
            return "首两张自然黑杰克，立即亮牌结算"
        if kind == "concede":
            return "你主动结束了本局"
        return ""
