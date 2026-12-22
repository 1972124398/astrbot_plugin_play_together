"""Tests for 21 点 (Blackjack): deck, scoring, hidden cards, dealer rules, hints.

Run from the repository root:
    python -m unittest discover -s tests -p "test_blackjack.py" -q
"""

import copy
import itertools
import json
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_play_together.blackjack import (
    BLACKJACK,
    CARD_VIEW_KEYS,
    CORRUPT_MESSAGE,
    DATA_KEYS,
    DEALER_STAND_TOTAL,
    DECK_SIZE,
    MAX_MESSAGE_LENGTH,
    MAX_PAYLOAD_LENGTH,
    MAX_ROUNDS,
    PUBLIC_KEYS,
    RANK_VALUES,
    RANKS,
    RESULT_TEXT,
    STATUS_OUTCOMES,
    SUIT_SYMBOLS,
    SUITS,
    BlackjackGame,
    build_deck,
    card_label,
    card_value,
    card_view,
    dealer_should_hit,
    hand_is_soft,
    hand_label,
    hand_total,
    is_card,
    is_natural,
    parse_action,
)
from astrbot_plugin_play_together.game_api import CASUAL_GAMES, Game

S, H, D, C = "spades", "hearts", "diamonds", "clubs"
CARD_KEYS = ("rank", "suit")
FORBIDDEN_PUBLIC_KEYS = {"deck", "hole", "hole_card", "dealer_hole", "rng", "event_seq", "internals"}


def raw(*specs):
    """Build fresh card dicts from ``(rank, suit)`` tuples."""
    return [{"rank": rank, "suit": suit} for rank, suit in specs]


class ScriptedRng:
    """Shuffle the full 52-card deck so cards come out in an exact deal order.

    ``specs`` lists the first cards in order (player 1, player 2, dealer up,
    dealer hole, then every card that will be drawn afterwards).  All other
    cards keep their original relative order behind them.  This mirrors the
    real shuffle API these rules rely on (``rng.shuffle``), so it also proves
    the game never cheats by peeking at or reordering the deck after dealing.
    """

    def __init__(self, *specs):
        keys = [(rank, suit) for rank, suit in specs]
        if len(keys) != len(set(keys)):
            raise AssertionError(f"scripted deal repeats a card: {keys}")
        for rank, suit in keys:
            if rank not in RANK_VALUES or suit not in SUIT_SYMBOLS:
                raise AssertionError(f"bad scripted card: {rank} of {suit}")
        self.order = raw(*specs)
        self.keys = keys
        self.calls = 0
        self.deck_sizes = []

    def shuffle(self, deck):
        self.calls += 1
        self.deck_sizes.append(len(deck))
        rank_of = {(card["rank"], card["suit"]): index for index, card in enumerate(self.order)}
        present = {(card["rank"], card["suit"]) for card in deck}
        missing = [key for key in self.keys if key not in present]
        if missing:
            raise AssertionError(f"scripted cards missing from the deck: {missing}")
        limit = len(self.order)
        deck.sort(key=lambda card: rank_of.get((card["rank"], card["suit"]), limit))


def state_for(player, dealer, tail=()):
    """Build a sound private playing state with exact hands plus a full deck.

    The remaining 52 - len(used) cards follow ``tail`` in the deck, so the
    state always contains the complete, unique standard deck.  Each call
    returns fresh dicts.
    """
    player_cards = raw(*player)
    dealer_cards = raw(*dealer)
    tail_cards = raw(*tail)
    used = [(card["rank"], card["suit"]) for card in player_cards + dealer_cards + tail_cards]
    if len(used) != len(set(used)):
        raise AssertionError(f"state_for repeats a card: {used}")
    known = {f"{rank}|{suit}" for rank, suit in used}
    rest = [card for card in build_deck() if f"{card['rank']}|{card['suit']}" not in known]
    return {
        "deck": tail_cards + rest,
        "player_hand": player_cards,
        "dealer_hand": dealer_cards,
        "status": "playing",
        "message": "",
        "last_event": {"seq": 1, "type": "start"},
        "event_seq": 1,
        "round_count": 1,
    }


def expected_outcome(state):
    """Independent restatement of the win/lose/push rules for a settled hand."""
    player, dealer = state["player_hand"], state["dealer_hand"]
    player_total, dealer_total = hand_total(player), hand_total(dealer)
    player_natural, dealer_natural = is_natural(player), is_natural(dealer)
    if dealer_total > BLACKJACK:
        return "user_won"
    if player_total > BLACKJACK:
        return "bot_won"
    if player_natural and dealer_natural:
        return "draw"
    if player_natural:
        return "user_won"
    if dealer_natural:
        return "bot_won"
    if player_total > dealer_total:
        return "user_won"
    if player_total < dealer_total:
        return "bot_won"
    return "draw"


def inventory(state):
    """All cards currently in the private state as ``(rank, suit)`` tuples."""
    return [(card["rank"], card["suit"])
            for card in state["deck"] + state["player_hand"] + state["dealer_hand"]]


def two_card_specs(total):
    """A non-natural two-card hand for totals 4..20 using fixed suits."""
    if total <= 10:
        return [(str(total - 2), H), ("2", C)]
    if total == 11:
        return [("9", H), ("2", C)]
    return [("10", H), (str(total - 10), C)]


# =============================================================== card basics
class CardAndScoreTests(unittest.TestCase):
    def test_deck_has_52_unique_cards_and_standard_ranks_and_suits(self):
        deck = build_deck()
        self.assertEqual(len(deck), 52)
        self.assertEqual(len(deck), DECK_SIZE)
        keys = [(card["rank"], card["suit"]) for card in deck]
        self.assertEqual(len(set(keys)), 52)
        self.assertEqual({rank for rank, _ in keys}, set(RANKS))
        self.assertEqual({suit for _, suit in keys}, set(SUITS))
        self.assertEqual(set(SUITS), {"spades", "hearts", "diamonds", "clubs"})
        self.assertEqual(set(RANKS), {"A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K"})
        for rank in RANKS:
            self.assertEqual(sum(1 for r, _ in keys if r == rank), 4, rank)
        for suit in SUITS:
            self.assertEqual(sum(1 for _, s in keys if s == suit), 13, suit)

    def test_build_deck_returns_independent_fresh_cards(self):
        first = build_deck()
        second = build_deck()
        self.assertIsNot(first, second)
        self.assertEqual(first, second)
        first[0]["rank"] = "2"  # the first card is normally A♠
        self.assertNotEqual(first, second)
        for left, right in zip(build_deck(), build_deck()):
            self.assertIsNot(left, right)

    def test_card_value_table_and_malformed_values(self):
        self.assertEqual(card_value({"rank": "A", "suit": S}), 11)
        for rank, value in RANK_VALUES.items():
            self.assertEqual(card_value({"rank": rank, "suit": H}), value, rank)
        for rank in ("J", "Q", "K"):
            self.assertEqual(card_value({"rank": rank, "suit": C}), 10)
        for bad in (None, "A", 2, [], {}, {"rank": "A"}, {"suit": S}, {"rank": "1", "suit": S},
                    {"rank": "A", "suit": "stars"}, {"rank": 11, "suit": S}, {"rank": True, "suit": S}):
            self.assertEqual(card_value(bad), 0, bad)

    def test_is_card_accepts_structured_cards_only(self):
        self.assertTrue(is_card({"rank": "10", "suit": D}))
        self.assertTrue(is_card({"rank": "A", "suit": S, "extra": True}))
        for bad in (None, "A♠", 7, True, [], ["A", S], {}, {"rank": "A"}, {"suit": S},
                    {"rank": "A", "suit": "SPADES"}, {"rank": "1", "suit": S},
                    {"rank": 10, "suit": S}, {"rank": "A", "suit": None}):
            self.assertFalse(is_card(bad), bad)

    def test_hand_total_handles_soft_and_hard_aces(self):
        cases = [
            ([], 0),
            ([("A", S)], 11),
            ([("A", S), ("6", H)], 17),             # soft 17
            ([("A", S), ("6", H), ("10", C)], 17),  # hard 17
            ([("A", S), ("K", H)], 21),             # soft 21 (natural)
            ([("A", S), ("10", H), ("10", C)], 21),  # hard 21, one ace counts 1
            ([("A", S), ("A", H), ("9", C)], 21),   # 11 + 1 + 9
            ([("A", S), ("A", H), ("A", C), ("A", D)], 14),  # 11 + 1 + 1 + 1
            ([("A", S), ("A", H), ("9", C), ("9", D)], 20),  # both aces count 1
            ([("K", S), ("Q", H), ("J", C)], 30),   # bust is returned as-is
            ([("10", S), ("9", H), ("2", C)], 21),
            ([("5", S), ("6", H), ("A", C), ("K", D)], 22),  # 5+6+11+10 would bust -> 5+6+1+10
        ]
        for specs, total in cases:
            with self.subTest(specs=specs):
                self.assertEqual(hand_total(raw(*specs)), total)

    def test_hand_total_for_multiple_aces_matches_bruteforce(self):
        deck = build_deck()
        picker = random.Random(20241221)
        for _ in range(300):
            hand = picker.sample(deck, picker.randint(1, 10))
            aces = [card for card in hand if card["rank"] == "A"]
            best = None
            for bits in itertools.product((1, 11), repeat=len(aces)):
                total = sum(card_value(card) for card in hand) - 11 * len(aces) + sum(bits)
                if total <= 21 and (best is None or total > best):
                    best = total
            if best is None:  # every ace must count 1 when every assignment busts
                best = sum(1 if card["rank"] == "A" else RANK_VALUES[card["rank"]] for card in hand)
            self.assertEqual(hand_total(hand), best, hand_label(hand))

    def test_hand_total_ignores_malformed_cards_and_containers(self):
        valid = raw(("10", H), ("A", C), ("5", D))
        self.assertEqual(hand_total(valid + [None, "x", {"rank": "A"}, {"rank": "A", "suit": "x"}]),
                         hand_total(valid))
        self.assertEqual(hand_total(raw(("10", H), ("A", C)) + [{"rank": "A", "suit": "??"}]), 21)
        for bad in (None, "10A", 21, True, {}, {"rank": "A", "suit": S}):
            self.assertEqual(hand_total(bad), 0, bad)
        self.assertEqual(hand_total(tuple(raw(("A", S), ("A", H)))), 12)

    def test_hand_is_soft_detects_soft_and_hard_totals(self):
        soft_cases = [
            [("A", S), ("6", H)],
            [("A", S), ("K", H)],
            [("A", S), ("5", H), ("5", C)],
            [("A", S), ("A", H)],
            [("A", S), ("A", H), ("A", C), ("A", D)],
            [("A", S), ("2", H), ("3", C), ("4", D)],
        ]
        for specs in soft_cases:
            with self.subTest(specs=specs):
                self.assertTrue(hand_is_soft(raw(*specs)), specs)
        hard_cases = [
            [("10", S), ("7", H)],
            [("A", S), ("6", H), ("10", C)],
            [("A", S), ("9", H), ("9", C)],
            [("A", S), ("10", H), ("K", C)],
            [("K", S), ("Q", H), ("J", C)],
            [("10", S), ("10", H), ("5", C)],
            [],
        ]
        for specs in hard_cases:
            with self.subTest(specs=specs):
                self.assertFalse(hand_is_soft(raw(*specs)), specs)
        for bad in (None, "A", 17, True, {}):
            self.assertFalse(hand_is_soft(bad), bad)

    def test_is_natural_requires_exactly_two_cards_totalling_21(self):
        for face in ("10", "J", "Q", "K"):
            for ace_suit in SUITS:
                for face_suit in SUITS:
                    hand = raw(("A", ace_suit), (face, face_suit))
                    self.assertTrue(is_natural(hand), hand)
        self.assertFalse(is_natural(raw(("A", S), ("A", H))))
        self.assertFalse(is_natural(raw(("10", S), ("9", H), ("2", C))))
        self.assertFalse(is_natural(raw(("10", S), ("9", H))))
        self.assertFalse(is_natural(raw(("J", S), ("Q", H), ("A", C))))
        for bad in (None, "A10", 21, True, {}, raw(("A", S)), raw(("A", S), ("K", H), ("2", C))):
            self.assertFalse(is_natural(bad), bad)

    def test_dealer_hits_below_17_and_stands_on_soft_17_and_higher(self):
        for total in range(0, 17):
            self.assertTrue(dealer_should_hit(total), total)
        for total in (17, 18, 19, 20, 21, 22, 30):
            self.assertFalse(dealer_should_hit(total), total)
        for bad in (True, False, None, 16.5, "16", []):
            self.assertFalse(dealer_should_hit(bad), bad)
        self.assertEqual(DEALER_STAND_TOTAL, 17)
        self.assertEqual(BLACKJACK, 21)

    def test_card_label_and_card_view_projection(self):
        self.assertEqual(card_label({"rank": "A", "suit": S}), "♠A")
        self.assertEqual(card_label({"rank": "10", "suit": H}), "♥10")
        self.assertEqual(card_label({"rank": "K", "suit": D}), "♦K")
        self.assertEqual(card_label({"rank": "Q", "suit": C}), "♣Q")
        self.assertEqual(card_label(None), "?")
        for bad in ("A♠", 1, {}, {"rank": "A", "suit": "bogus"}):
            self.assertEqual(card_label(bad), "?")
        self.assertEqual(hand_label(raw(("A", S), ("10", H), ("K", D))), "♠A、♥10、♦K")
        self.assertEqual(hand_label(raw(("A", S)) + ["junk"]), "♠A")
        self.assertEqual(hand_label(None), "")

        view = card_view({"rank": "A", "suit": H, "ignored": "secret"})
        self.assertEqual(set(view), set(CARD_VIEW_KEYS))
        self.assertEqual(view["rank"], "A")
        self.assertEqual(view["suit"], H)
        self.assertEqual(view["symbol"], "♥")
        self.assertEqual(view["value"], 11)
        self.assertIs(view["red"], True)
        self.assertEqual(view["label"], "♥A")
        self.assertEqual(view["name"], "红桃A")
        self.assertNotIn("ignored", view)
        black = card_view({"rank": "10", "suit": S})
        self.assertIs(black["red"], False)
        self.assertEqual(black["value"], 10)
        self.assertEqual(black["label"], "♠10")

    def test_card_view_rejects_malformed_cards(self):
        for bad in (None, "A♠", 7, {}, {"rank": "A"}, {"rank": "1", "suit": S}):
            self.assertIsNone(card_view(bad), bad)


# ============================================================== action parser
class ParseActionTests(unittest.TestCase):
    def test_parse_action_accepts_dict_json_and_bare_forms(self):
        valid = [
            {"action": "hit"},
            {"action": "stand"},
            {"action": "hit", "ignored": [1, 2, 3]},
            '{"action": "hit"}',
            '{"action":"stand"}',
            '  { "action" : "hit" }  ',
            '{"action":"hit","ignored":true}',
            "hit",
            "stand",
            "  hit  ",
            '"hit"',
            '"stand"',
        ]
        expected = ["hit", "stand", "hit", "hit", "stand", "hit", "hit", "hit", "stand", "hit", "hit", "stand"]
        for payload, want in zip(valid, expected):
            with self.subTest(payload=payload):
                self.assertEqual(parse_action(payload), want)

    def test_parse_action_rejects_unknown_or_malformed_payloads(self):
        invalid = [
            None, True, False, 0, 1, 21, 1.5, [], ["hit"], ("hit",), set(), b'{"action":"hit"}',
            {}, {"hit": "hit"}, {"action": None}, {"action": True}, {"action": 1},
            {"action": ["hit"]}, {"action": {"name": "hit"}}, {"action": "HIT"},
            {"action": "Hit"}, {"action": " hit "}, {"action": "hit "}, {"action": "stand\n"},
            {"action": "double"}, {"action": "surrender"}, {"action": "split"}, {"action": "hit!"},
            "", "   ", "hit me", "please stand", "hit.", "HIT", "Stand", "Hit",
            "{}", "[]", "null", "true", "21", '"double"', '"hit', '{"action":"hit"',
            '{"action":"hit"} trailing', '{"action":"double"}', '{"action":true}',
            '{"action":["hit"]}', '{"action":{"action":"hit"}}', '{"action":"hit" "x":1}',
            "[" * 40 + "hit" + "]" * 40, "x" * 500, "{" + '"a":' * 60 + "1" + "}" * 60,
        ]
        for payload in invalid:
            with self.subTest(payload=str(payload)[:60]):
                self.assertIsNone(parse_action(payload))

    def test_parse_action_ignores_extra_fields_without_mutating_input(self):
        payload = {"action": "hit", "bet": 999, "cards": ["A♠"]}
        before = copy.deepcopy(payload)
        self.assertEqual(parse_action(payload), "hit")
        self.assertEqual(payload, before)
        nested = {"action": "stand", "meta": {"nested": ["x"]}}
        self.assertEqual(parse_action(nested), "stand")
        self.assertEqual(parse_action('{"action":"hit","extra":1}'), "hit")
        # A decode-side JSON string that is itself just "hit" is accepted.
        self.assertEqual(parse_action('"hit"'), "hit")
        self.assertEqual(parse_action('"stand"'), "stand")
        self.assertEqual(MAX_PAYLOAD_LENGTH, 240)


# ================================================================ game contract
class ContractTests(unittest.TestCase):
    def setUp(self):
        self.game = BlackjackGame()

    def test_metadata_aliases_icon_and_duration(self):
        game = self.game
        self.assertIsInstance(game, Game)
        self.assertIsInstance(game, BlackjackGame)
        self.assertEqual(game.name, "21 点")
        self.assertEqual(game.short_name, "21点")
        self.assertEqual(game.category, CASUAL_GAMES)
        self.assertEqual(game.web_script, "games/blackjack.js")
        self.assertEqual(game.icon, "♠")
        self.assertEqual(len(game.icon), 1)
        self.assertEqual(game.duration, "1–3 分钟")
        low, high = (int(part) for part in game.duration.replace("分钟", "").split("–"))
        self.assertTrue(1 <= low <= high <= 3, game.duration)
        self.assertTrue(game.description.strip())
        self.assertIn("21", game.description)
        for alias in ("21点", "二十一点", "blackjack", "扑克21点", "black jack"):
            self.assertIn(alias, game.aliases, alias)
        self.assertEqual(len({alias.casefold() for alias in game.aliases}), len(game.aliases))

    def test_controls_and_quick_messages_contract(self):
        controls = self.game.controls(None)
        self.assertEqual(controls["type"], "custom")
        self.assertEqual(controls["again_label"], "再来一局")
        self.assertEqual(controls["concede_label"], "结束本局")
        self.assertIsNot(controls.get("hint"), False)
        self.assertIsInstance(self.game.quick_messages, (tuple, list))
        self.assertGreaterEqual(len(self.game.quick_messages), 3)
        for item in self.game.quick_messages:
            label, message = item
            self.assertTrue(label.strip())
            self.assertTrue(message.strip())
            self.assertNotIn("action", message)
        joined = "".join(label + message for label, message in self.game.quick_messages)
        self.assertIn("21", joined)
        self.assertTrue(any(word in joined for word in ("提示", "思路", "判断")))

    def test_opening_lists_player_hand_and_upcard_without_hole(self):
        state = state_for([("10", H), ("8", C)], [("6", S), ("A", D)])
        opening = self.game.opening(state)
        self.assertTrue(opening.generated)
        self.assertFalse(opening.finished)
        self.assertEqual(opening.outcome, "")
        self.assertEqual(opening.feeling, "playful")
        for token in ("21 点", "♥10", "♣8", "18 点", "♠6", "要牌", "停牌"):
            self.assertIn(token, opening.facts, token)
        self.assertNotIn("♦A", opening.facts)
        self.assertNotIn("diamonds", opening.facts)
        self.assertNotIn("17 点", opening.facts)

    def test_opening_mentions_soft_hand(self):
        state = state_for([("A", H), ("6", C)], [("10", S), ("7", D)])
        opening = self.game.opening(state)
        self.assertIn("17 点（软牌）", opening.facts)
        self.assertNotIn("♦7", opening.facts)

    def test_opening_is_immediately_finished_for_natural_blackjack(self):
        cases = [
            ([("A", S), ("Q", D)], [("10", H), ("9", C)], "user_won", "自然黑杰克", "你赢了"),
            ([("10", H), ("9", C)], [("A", S), ("K", D)], "bot_won", "自然黑杰克", "庄家赢"),
            ([("A", S), ("Q", D)], [("A", H), ("K", C)], "draw", "平局", "平局"),
        ]
        for player, dealer, outcome, token, _ in cases:
            with self.subTest(player=player, dealer=dealer):
                state = self.game.start({}, ScriptedRng(*player, *dealer))
                self.assertEqual(state["status"], STATUS_OUTCOMES_INVERSE[outcome])
                opening = self.game.opening(state)
                self.assertTrue(opening.generated)
                self.assertTrue(opening.finished)
                self.assertEqual(opening.outcome, outcome)
                self.assertIn(token, opening.facts)
                self.assertIn("再来一局", opening.facts)
                view = self.game.public(state)
                self.assertTrue(view["finished"])
                self.assertEqual(view["outcome"], outcome)
                self.assertFalse(view["can_hit"])
                self.assertFalse(view["can_stand"])
                self.assertEqual(view["actions"], [])

    def test_opening_and_instructions_tolerate_corrupt_private_data(self):
        for bad in (None, "bad", [], 7, {}, {"status": "playing"}, {"status": "playing", "player_hand": "x"}):
            with self.subTest(bad=str(bad)[:40]):
                opening = self.game.opening(bad)
                self.assertIsInstance(opening.facts, str)
                self.assertTrue(opening.facts.strip())
                self.assertTrue(opening.generated)
                self.assertNotIn("♠A", opening.facts)
        opening = self.game.opening({"status": "playing", "player_hand": [{"rank": "A", "suit": S}],
                                     "dealer_hand": [{"rank": "K", "suit": H}], "deck": []})
        self.assertTrue(opening.facts.strip())
        self.assertFalse(opening.finished)
        instructions = self.game.instructions(None)
        self.assertIsInstance(instructions, str)
        self.assertIn("52 张", instructions)

    def test_instructions_cover_rules_actions_outcomes_and_public_fields(self):
        state = state_for([("10", H), ("8", C)], [("6", S), ("A", D)])
        instructions = self.game.instructions(state)
        self.assertIsInstance(instructions, str)
        for token in (
            "52 张", "rng.shuffle", "A 可算 1 或 11", "J/Q/K", "发牌顺序", "玩家先手",
            "暗牌", "自然黑杰克", "平局", "21 点", "要牌", "停牌", "爆牌", "17 点", "软 17",
            "S17", "五龙", "user_won", "bot_won", "draw", "stopped", "status", "outcome",
            '{"action":"hit"}', '{"action":"stand"}', "JSON", "hint", "concede", "restart",
            "round_count", "player_hand", "dealer_hand", "dealer_hidden", "dealer_revealed",
            "player_total", "dealer_total", "can_hit", "can_stand", "actions", "last_event",
            "result_text", "message", "deck",
        ):
            self.assertIn(token, instructions, token)
        for key in PUBLIC_KEYS:
            self.assertIn(key, instructions, key)
        # The static rules text must not accidentally expose this hand's hole card.
        self.assertNotIn("♦A", instructions)
        self.assertNotIn("黑桃6", instructions)
        self.assertIn("不保证最优", instructions)


STATUS_OUTCOMES_INVERSE = {outcome: status for status, outcome in STATUS_OUTCOMES.items()}


# ====================================================================== deals
class DealTests(unittest.TestCase):
    def setUp(self):
        self.game = BlackjackGame()

    def test_start_deals_in_documented_order_and_keeps_full_inventory(self):
        rng = ScriptedRng(("10", H), ("8", C), ("6", S), ("A", D))
        state = self.game.start({}, rng)
        self.assertEqual(set(state), set(DATA_KEYS))
        self.assertEqual(state["player_hand"], raw(("10", H), ("8", C)))
        self.assertEqual(state["dealer_hand"], raw(("6", S), ("A", D)))
        self.assertEqual(len(state["deck"]), 48)
        self.assertEqual(len(state["deck"]) + len(state["player_hand"]) + len(state["dealer_hand"]), 52)
        cards = inventory(state)
        self.assertEqual(len(cards), 52)
        self.assertEqual(len(set(cards)), 52)
        self.assertEqual({(card["rank"], card["suit"]) for card in state["deck"] + state["player_hand"] + state["dealer_hand"]},
                         {(card["rank"], card["suit"]) for card in build_deck()})
        self.assertNotIn(state["player_hand"][0], state["deck"])
        self.assertEqual(state["status"], "playing")
        self.assertEqual(state["round_count"], 1)
        self.assertEqual(state["event_seq"], 1)
        self.assertEqual(state["last_event"], {"seq": 1, "type": "start"})
        self.assertTrue(state["message"].strip())
        self.assertNotIn("♦A", state["message"])
        self.assertNotIn("17 点", state["message"])
        self.assertEqual(rng.calls, 1)
        self.assertEqual(rng.deck_sizes, [52])

    def test_start_is_reproducible_for_same_seed_and_varies(self):
        first = self.game.start({}, random.Random(2025))
        second = self.game.start({}, random.Random(2025))
        self.assertEqual(first, second)
        hands = set()
        for seed in range(40):
            state = self.game.start({}, random.Random(seed))
            hands.add((hand_label(state["player_hand"]), hand_label(state["dealer_hand"])
                       + f"|deck0={card_label(state['deck'][0])}" if state["deck"] else ""))
            self.assertEqual(len(inventory(state)), 52)
            self.assertEqual(len(set(inventory(state))), 52)
        self.assertGreater(len(hands), 30)

    def test_start_uses_rng_shuffle_and_config_is_optional(self):
        class ShuffleSpy:
            def __init__(self, seed):
                self.inner = random.Random(seed)
                self.calls = 0
                self.sizes = []

            def shuffle(self, deck):
                self.calls += 1
                self.sizes.append(len(deck))
                self.inner.shuffle(deck)

        rng = ShuffleSpy(5)
        state = self.game.start({"unknown": True}, rng)
        self.assertEqual(rng.calls, 1)
        self.assertEqual(rng.sizes, [52])
        self.assertEqual(len(state["deck"]), 48)

    def test_restart_uses_fresh_shuffle_and_does_not_alias_old_cards(self):
        first = self.game.start({}, ScriptedRng(("10", H), ("8", C), ("6", S), ("A", D)))
        first_view = self.game.public(first)
        self.game.concede(first)
        first_view = self.game.public(first)
        self.assertEqual(first_view["status"], "stopped")
        rng = ScriptedRng(("5", C), ("6", D), ("9", S), ("7", H), ("2", S), ("3", D))
        second = self.game.restart({}, rng, first_view)
        self.assertEqual(rng.calls, 1)
        self.assertEqual(rng.deck_sizes, [52])
        self.assertEqual(second["player_hand"], raw(("5", C), ("6", D)))
        self.assertEqual(second["dealer_hand"], raw(("9", S), ("7", H)))
        self.assertEqual(second["status"], "playing")
        self.assertEqual(second["round_count"], 2)
        self.assertEqual(len(second["deck"]), 48)
        self.assertEqual(len(set(inventory(second))), 52)
        self.assertNotIn(first, (second,))
        self.assertIsNot(second["player_hand"], first["player_hand"])
        self.assertIsNot(second["deck"], first["deck"])
        self.assertEqual(self.game.public(second)["outcome"], "")
        self.assertEqual(self.game.public(second)["round_count"], 2)
        view = self.game.public(second)
        self.assertTrue(view["can_hit"])
        self.assertTrue(view["can_stand"])

    def test_restart_ignores_forged_previous_view_cards(self):
        forged = {
            "deck": [{"rank": "A", "suit": S}] * 48,
            "player_hand": [{"rank": "A", "suit": S}, {"rank": "K", "suit": H}],
            "dealer_hand": [{"rank": "A", "suit": H}, {"rank": "K", "suit": C}],
            "status": "won", "outcome": "user_won", "can_hit": True, "can_stand": True,
            "round_count": 3, "winner": "player", "last_event": {"type": "natural"},
        }
        before = copy.deepcopy(forged)
        rng = ScriptedRng(("7", H), ("8", H), ("9", C), ("4", D))
        state = self.game.restart({}, rng, forged)
        self.assertEqual(forged, before)
        self.assertEqual(state["player_hand"], raw(("7", H), ("8", H)))
        self.assertEqual(state["dealer_hand"], raw(("9", C), ("4", D)))
        self.assertEqual(state["status"], "playing")
        self.assertEqual(state["round_count"], 4)
        self.assertEqual(len(state["deck"]), 48)
        self.assertEqual(len(set(inventory(state))), 52)
        self.assertEqual(state["deck"].count({"rank": "A", "suit": S}), 1)
        view = self.game.public(state)
        self.assertEqual(view["status"], "playing")
        self.assertEqual(view["outcome"], "")
        self.assertEqual(view["last_event"], {"seq": 1, "type": "start"})

    def test_restart_round_count_is_validated_and_incremented(self):
        for previous, expected in ((1, 2), (5, 6), (9998, MAX_ROUNDS)):
            with self.subTest(previous=previous):
                state = self.game.restart({}, random.Random(previous), {"round_count": previous})
                self.assertEqual(state["round_count"], expected)
        for bad in (True, False, 0, -3, "2", 2.0, MAX_ROUNDS, MAX_ROUNDS + 1, None, [1], {"n": 1}):
            with self.subTest(bad=bad):
                state = self.game.restart({}, random.Random(1), {"round_count": bad})
                self.assertEqual(state["round_count"], 1)
        for bad_view in (None, "bad", [], 7, {}):
            with self.subTest(bad_view=bad_view):
                state = self.game.restart({}, random.Random(1), bad_view)
                self.assertEqual(state["round_count"], 1)
                self.assertEqual(state["status"], "playing")
                self.assertEqual(len(inventory(state)), 52)
                self.assertEqual(len(set(inventory(state))), 52)

    def test_restart_does_not_mutate_previous_view(self):
        previous = {"round_count": 2, "status": "stopped", "message": "x", "player_hand": [{"rank": "A", "suit": S}]}
        before = copy.deepcopy(previous)
        state = self.game.restart({}, random.Random(9), previous)
        self.assertEqual(previous, before)
        self.assertEqual(state["round_count"], 3)
        self.assertIsNot(state.get("round_count"), previous.get("round_count"))

    def test_natural_player_blackjack_settles_at_deal(self):
        state = self.game.start({}, ScriptedRng(("A", S), ("Q", D), ("10", H), ("9", C), ("5", C)))
        self.assertEqual(state["status"], "won")
        self.assertEqual(len(state["player_hand"]), 2)
        self.assertEqual(len(state["dealer_hand"]), 2)
        # Dealer must not draw after a natural player blackjack.
        self.assertEqual(state["dealer_hand"], raw(("10", H), ("9", C)))
        self.assertEqual(state["last_event"]["type"], "natural")
        self.assertEqual(state["last_event"]["winner"], "player")
        self.assertEqual(state["last_event"]["outcome"], "user_won")
        self.assertEqual(state["event_seq"], 2)
        view = self.game.public(state)
        self.assertEqual(view["status"], "won")
        self.assertEqual(view["outcome"], "user_won")
        self.assertEqual(view["result_text"], RESULT_TEXT["won"])
        self.assertEqual(view["dealer_hidden"], 0)
        self.assertTrue(view["dealer_revealed"])
        self.assertEqual(view["dealer_total"], 19)
        self.assertIn("自然黑杰克", view["message"])
        self.assertIn("再来一局", view["message"])

    def test_natural_dealer_blackjack_settles_at_deal(self):
        state = self.game.start({}, ScriptedRng(("10", H), ("9", C), ("A", S), ("K", D), ("5", C)))
        self.assertEqual(state["status"], "lost")
        self.assertEqual(state["last_event"]["type"], "natural")
        self.assertEqual(state["last_event"]["winner"], "dealer")
        self.assertEqual(state["last_event"]["outcome"], "bot_won")
        view = self.game.public(state)
        self.assertEqual(view["outcome"], "bot_won")
        self.assertEqual(view["result_text"], "庄家赢了")
        self.assertEqual(view["dealer_hidden"], 0)
        self.assertEqual([card["label"] for card in view["dealer_hand"]], ["♠A", "♦K"])
        self.assertEqual(view["dealer_total"], 21)
        self.assertIn("♦K", view["message"])
        self.assertIn("自然黑杰克", view["message"])
        opening = self.game.opening(state)
        self.assertTrue(opening.finished)
        self.assertEqual(opening.outcome, "bot_won")

    def test_both_natural_blackjacks_push(self):
        state = self.game.start({}, ScriptedRng(("A", S), ("Q", D), ("A", H), ("K", C)))
        self.assertEqual(state["status"], "draw")
        self.assertEqual(state["last_event"]["winner"], "both")
        self.assertEqual(state["last_event"]["outcome"], "draw")
        view = self.game.public(state)
        self.assertEqual(view["outcome"], "draw")
        self.assertEqual(view["result_text"], "平局")
        self.assertEqual(view["player_total"], 21)
        self.assertEqual(view["dealer_total"], 21)
        self.assertEqual(view["dealer_hidden"], 0)
        self.assertIn("平局", view["message"])
        opening = self.game.opening(state)
        self.assertTrue(opening.finished)
        self.assertEqual(opening.outcome, "draw")


# ======================================================================= play
class PlayTests(unittest.TestCase):
    def setUp(self):
        self.game = BlackjackGame()

    def test_hit_adds_card_and_continues_below_21(self):
        state = state_for([("10", H), ("8", C)], [("6", S), ("10", D)],
                          [("2", C), ("9", H), ("5", S)])
        before_deck = copy.deepcopy(state["deck"])
        turn = self.game.advance(state, {"action": "hit"}, None)
        self.assertFalse(turn.finished)
        self.assertEqual(turn.outcome, "")
        self.assertEqual(turn.feeling, "playful")
        self.assertTrue(turn.generated)
        self.assertEqual(state["status"], "playing")
        self.assertEqual(hand_label(state["player_hand"]), "♥10、♣8、♣2")
        self.assertEqual(hand_total(state["player_hand"]), 20)
        self.assertEqual(hand_total(state["dealer_hand"]), 16)
        self.assertEqual(len(state["dealer_hand"]), 2)
        self.assertEqual(state["deck"], before_deck[1:])
        self.assertEqual(state["event_seq"], 2)
        event = state["last_event"]
        self.assertEqual(event["type"], "hit")
        self.assertEqual(event["seq"], 2)
        self.assertEqual(event["card"], card_view({"rank": "2", "suit": C}))
        for token in ("♣2", "20 点", "继续要牌", "停牌"):
            self.assertIn(token, turn.facts, token)
        view = self.game.public(state)
        self.assertEqual(view["player_total"], 20)
        self.assertTrue(view["can_hit"])
        self.assertTrue(view["can_stand"])
        self.assertEqual(view["status"], "playing")
        self.assertEqual(view["last_event"]["type"], "hit")
        self.assertEqual(view["last_event"]["card"]["label"], "♣2")

    def test_hit_to_exactly_21_auto_stands_and_settles(self):
        state = state_for([("10", H), ("8", C)], [("6", S), ("10", D)], [("3", H), ("8", S)])
        turn = self.game.advance(state, {"action": "hit"}, None)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(turn.feeling, "impressed")
        self.assertEqual(state["status"], "won")
        self.assertFalse(is_natural(state["player_hand"]))  # three cards, ordinary 21
        self.assertEqual(hand_total(state["player_hand"]), 21)
        self.assertFalse(hand_is_soft(state["player_hand"]))  # 10 + 8 + 3 is a hard 21
        self.assertEqual([card_label(card) for card in state["dealer_hand"]], ["♠6", "♦10", "♠8"])
        self.assertEqual(hand_total(state["dealer_hand"]), 24)
        event = state["last_event"]
        self.assertEqual(event["type"], "stand")
        self.assertIs(event["auto"], True)
        self.assertEqual(event["outcome"], "user_won")
        self.assertEqual([card["label"] for card in event["dealer_drew"]], ["♠8"])
        self.assertEqual(event["seq"], 2)  # hit + automatic stand settle as one public event
        for token in ("自动停牌", "21 点", "爆牌", "你赢了"):
            self.assertIn(token, turn.facts, token)
        view = self.game.public(state)
        self.assertEqual(view["outcome"], "user_won")
        self.assertEqual(view["result_text"], "你赢了")
        self.assertEqual(view["dealer_hidden"], 0)
        self.assertEqual(view["dealer_total"], 24)
        self.assertFalse(view["can_hit"])
        self.assertFalse(view["can_stand"])
        self.assertEqual(view["actions"], [])

    def test_hit_bust_ends_at_once_without_dealer_draw(self):
        state = state_for([("10", H), ("8", C)], [("6", S), ("10", D)], [("5", H), ("2", S), ("3", C)])
        deck_before = copy.deepcopy(state["deck"])
        dealer_before = copy.deepcopy(state["dealer_hand"])
        turn = self.game.advance(state, {"action": "hit"}, None)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(turn.feeling, "nervous")
        self.assertEqual(state["status"], "lost")
        self.assertEqual(hand_total(state["player_hand"]), 23)
        self.assertEqual(state["dealer_hand"], dealer_before)
        self.assertEqual(len(state["dealer_hand"]), 2)
        self.assertEqual(state["deck"], deck_before[1:])
        self.assertEqual(state["last_event"]["type"], "bust")
        self.assertEqual(state["last_event"]["card"]["label"], "♥5")
        for token in ("♥5", "23 点", "爆牌", "庄家 16 点", "庄家赢", "再来一局"):
            self.assertIn(token, turn.facts, token)
        view = self.game.public(state)
        self.assertEqual(view["outcome"], "bot_won")
        self.assertEqual(view["result_text"], "庄家赢了")
        self.assertEqual(view["dealer_hidden"], 0)
        self.assertTrue(view["dealer_revealed"])
        self.assertEqual([card["label"] for card in view["dealer_hand"]], ["♠6", "♦10"])
        self.assertEqual(view["dealer_total"], 16)
        self.assertEqual(view["last_event"]["type"], "bust")
        self.assertFalse(view["can_hit"])
        self.assertFalse(view["can_stand"])

    def test_stand_lets_dealer_draw_to_17_plus_and_player_wins(self):
        state = state_for([("10", H), ("10", C)], [("6", S), ("10", D)], [("3", C), ("9", H), ("4", S)])
        turn = self.game.advance(state, '{"action":"stand"}', None)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(state["status"], "won")
        self.assertEqual([card_label(card) for card in state["dealer_hand"]], ["♠6", "♦10", "♣3"])
        self.assertEqual(hand_total(state["dealer_hand"]), 19)
        self.assertEqual(state["deck"][0], raw(("9", H))[0])
        self.assertEqual([card_label(card) for card in state["last_event"]["dealer_drew"]], ["♣3"])
        self.assertEqual(state["last_event"]["outcome"], "user_won")
        self.assertNotIn("auto", state["last_event"])
        for token in ("你停牌", "20 点", "♣3", "19 点", "你赢了"):
            self.assertIn(token, turn.facts, token)
        view = self.game.public(state)
        self.assertEqual(view["dealer_total"], 19)
        self.assertEqual(view["player_total"], 20)
        self.assertEqual(view["outcome"], "user_won")
        self.assertFalse(view["dealer_soft"])

    def test_stand_dealer_bust_wins_for_player(self):
        state = state_for([("10", H), ("8", C)], [("10", S), ("6", D)], [("9", C), ("2", H)])
        turn = self.game.advance(state, {"action": "stand"}, None)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(state["status"], "won")
        self.assertEqual(hand_total(state["dealer_hand"]), 25)
        self.assertEqual(len(state["dealer_hand"]), 3)
        self.assertEqual(state["last_event"]["dealer_drew"][0]["label"], "♣9")
        for token in ("18 点", "♣9", "25 点", "爆牌", "庄家爆牌，你赢了"):
            self.assertIn(token, turn.facts, token)
        view = self.game.public(state)
        self.assertEqual(view["dealer_total"], 25)
        self.assertEqual(view["dealer_hand"][-1]["label"], "♣9")
        self.assertEqual(view["outcome"], "user_won")

    def test_stand_equal_totals_push(self):
        state = state_for([("10", H), ("8", C)], [("10", S), ("8", D)], [("5", C), ("2", H)])
        deck_before = copy.deepcopy(state["deck"])
        turn = self.game.advance(state, {"action": "stand"}, None)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "draw")
        self.assertEqual(turn.feeling, "playful")
        self.assertEqual(state["status"], "draw")
        self.assertEqual(state["dealer_hand"], raw(("10", S), ("8", D)))
        self.assertEqual(state["deck"], deck_before)  # dealer stood at 18, drew nothing
        self.assertEqual(state["last_event"]["dealer_drew"], [])
        self.assertEqual(state["last_event"]["outcome"], "draw")
        for token in ("18 点", "平局", "再来一局"):
            self.assertIn(token, turn.facts, token)
        view = self.game.public(state)
        self.assertEqual(view["outcome"], "draw")
        self.assertEqual(view["result_text"], "平局")
        self.assertEqual(view["status"], "draw")

    def test_stand_lower_total_loses_to_dealer(self):
        state = state_for([("10", H), ("8", C)], [("10", S), ("9", D)], [("5", C), ("2", H)])
        turn = self.game.advance(state, {"action": "stand"}, None)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(turn.feeling, "nervous")
        self.assertEqual(state["status"], "lost")
        self.assertEqual(state["dealer_hand"], raw(("10", S), ("9", D)))
        for token in ("18 点", "19 点", "庄家赢", "再来一局"):
            self.assertIn(token, turn.facts, token)
        view = self.game.public(state)
        self.assertEqual(view["outcome"], "bot_won")
        self.assertEqual(view["result_text"], "庄家赢了")

    def test_dealer_keeps_drawing_below_17(self):
        state = state_for([("10", H), ("7", C)], [("2", S), ("9", D)],
                          [("3", H), ("2", C), ("5", S), ("7", D)])
        turn = self.game.advance(state, {"action": "stand"}, None)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual([card_label(card) for card in state["dealer_hand"]], ["♠2", "♦9", "♥3", "♣2", "♠5"])
        self.assertEqual(hand_total(state["dealer_hand"]), 21)
        self.assertEqual([card["label"] for card in state["last_event"]["dealer_drew"]], ["♥3", "♣2", "♠5"])
        self.assertEqual(state["deck"][0], raw(("7", D))[0])
        self.assertEqual(len(state["dealer_hand"]), 5)
        self.assertIn("最终 21 点", turn.facts)

    def test_dealer_stands_on_soft_17_without_drawing(self):
        state = state_for([("10", H), ("7", C)], [("6", S), ("A", D)], [("5", C), ("2", H)])
        deck_before = copy.deepcopy(state["deck"])
        self.assertTrue(hand_is_soft(state["dealer_hand"]))
        turn = self.game.advance(state, {"action": "stand"}, None)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "draw")  # 17 vs soft 17
        self.assertEqual(state["dealer_hand"], raw(("6", S), ("A", D)))
        self.assertEqual(state["deck"], deck_before)
        self.assertEqual(state["last_event"]["dealer_drew"], [])
        self.assertEqual(hand_total(state["dealer_hand"]), 17)
        self.assertTrue(hand_is_soft(state["dealer_hand"]))
        for token in ("软 17", "不再补牌", "平局"):
            self.assertIn(token, turn.facts, token)
        view = self.game.public(state)
        self.assertEqual(view["dealer_soft"], True)
        self.assertEqual(view["dealer_total"], 17)

    def test_dealer_stands_on_hard_17_without_drawing(self):
        state = state_for([("10", H), ("9", C)], [("10", S), ("7", D)], [("8", C), ("2", H)])
        deck_before = copy.deepcopy(state["deck"])
        turn = self.game.advance(state, {"action": "stand"}, None)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")  # 19 vs 17
        self.assertFalse(hand_is_soft(state["dealer_hand"]))
        self.assertEqual(state["dealer_hand"], raw(("10", S), ("7", D)))
        self.assertEqual(state["deck"], deck_before)
        self.assertEqual(state["last_event"]["dealer_drew"], [])
        self.assertIn("不再补牌", turn.facts)
        self.assertNotIn("软牌", turn.facts)

    def test_dealer_hits_soft_16_and_stops_on_soft_17(self):
        state = state_for([("10", H), ("7", C)], [("A", S), ("5", D)], [("A", C), ("9", H), ("2", S)])
        self.assertTrue(hand_is_soft(state["dealer_hand"]))
        self.assertEqual(hand_total(state["dealer_hand"]), 16)
        turn = self.game.advance(state, {"action": "stand"}, None)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "draw")  # 17 vs soft 17
        self.assertEqual([card_label(card) for card in state["dealer_hand"]], ["♠A", "♦5", "♣A"])
        self.assertEqual(hand_total(state["dealer_hand"]), 17)
        self.assertTrue(hand_is_soft(state["dealer_hand"]))
        self.assertEqual([card["label"] for card in state["last_event"]["dealer_drew"]], ["♣A"])
        self.assertEqual(state["deck"][0], raw(("9", H))[0])
        for token in ("软牌", "软 17", "停牌", "平局"):
            self.assertIn(token, turn.facts, token)

    def test_five_card_hand_counts_normally_and_wins(self):
        state = state_for([("2", S), ("3", H)], [("10", C), ("7", D)],
                          [("4", S), ("5", C), ("6", H), ("9", D)])
        for expected_total in (9, 14, 20):
            turn = self.game.advance(state, {"action": "hit"}, None)
            self.assertFalse(turn.finished)
            self.assertEqual(hand_total(state["player_hand"]), expected_total)
        self.assertEqual(len(state["player_hand"]), 5)
        self.assertFalse(is_natural(state["player_hand"]))
        turn = self.game.advance(state, {"action": "stand"}, None)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")  # 20 vs 17
        self.assertEqual(hand_total(state["player_hand"]), 20)
        self.assertEqual(hand_total(state["dealer_hand"]), 17)
        for token in ("20 点", "17 点", "你赢了"):
            self.assertIn(token, turn.facts, token)

    def test_multiple_aces_in_play_are_counted_as_soft_total(self):
        state = state_for([("A", S), ("A", H)], [("10", C), ("7", D)], [("9", C), ("4", H), ("2", S)])
        view = self.game.public(state)
        self.assertEqual(view["player_total"], 12)
        self.assertTrue(view["player_soft"])
        turn = self.game.advance(state, {"action": "hit"}, None)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "user_won")  # 21 (soft) vs 17
        self.assertEqual(hand_total(state["player_hand"]), 21)
        self.assertTrue(hand_is_soft(state["player_hand"]))
        self.assertFalse(is_natural(state["player_hand"]))
        self.assertIs(state["last_event"].get("auto"), True)
        view = self.game.public(state)
        self.assertEqual(view["player_total"], 21)
        self.assertTrue(view["player_soft"])
        self.assertEqual(view["dealer_total"], 17)
        self.assertIn("自动停牌", turn.facts)

    def test_hit_with_empty_deck_settles_gracefully(self):
        state = state_for([("10", H), ("8", C)], [("10", S), ("8", D)])
        state["deck"] = []
        turn = self.game.advance(state, {"action": "hit"}, None)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "draw")  # 18 vs 18, no card left to draw
        self.assertIn("牌堆已经见底", turn.facts)
        self.assertEqual(state["status"], "draw")
        self.assertEqual(len(state["player_hand"]), 2)
        self.assertEqual(len(state["dealer_hand"]), 2)
        self.assertIs(state["last_event"].get("auto"), True)

    def test_illegal_actions_leave_state_untouched_and_game_continues(self):
        state = state_for([("10", H), ("8", C)], [("6", S), ("10", D)], [("2", C), ("9", H), ("5", S)])
        before = copy.deepcopy(state)
        bad_payloads = [
            None, True, False, 0, 7, 1.5, [], ["hit"], {}, {"action": "double"},
            {"action": "HIT"}, {"action": " hit "}, {"action": 1}, {"action": None},
            {"action": ["hit"]}, {"hit": "hit"}, '{"action":"double"}', '{"action": true}',
            '{"action":"hit"', "hit me", "", "   ", '"hit', "[]", b'{"action":"hit"}',
            "x" * 1000, "{" + '"a":' * 50 + "1" + "}" * 50,
        ]
        for payload in bad_payloads:
            with self.subTest(payload=str(payload)[:50]):
                turn = self.game.advance(state, payload, None)
                self.assertEqual(state, before)
                self.assertFalse(turn.finished)
                self.assertEqual(turn.outcome, "")
                self.assertIn("要牌", turn.facts)
                self.assertIn("停牌", turn.facts)
                self.assertIn("没有改变牌局", turn.facts)
        # The table is still fully playable after all those rejected payloads.
        turn = self.game.advance(state, '{"action":"hit"}', None)
        self.assertFalse(turn.finished)
        self.assertEqual(hand_total(state["player_hand"]), 20)
        self.assertEqual(len(state["player_hand"]), 3)

    def test_terminal_hands_reject_further_actions_without_mutation(self):
        cases = []
        won = state_for([("10", H), ("9", C)], [("10", S), ("7", D)], [("8", C)])
        self.game.advance(won, {"action": "stand"}, None)
        cases.append(("won", "user_won", won))
        lost = state_for([("10", H), ("8", C)], [("10", S), ("9", D)], [("5", C)])
        self.game.advance(lost, {"action": "stand"}, None)
        cases.append(("lost", "bot_won", lost))
        draw = state_for([("10", H), ("8", C)], [("10", S), ("8", D)], [("5", C)])
        self.game.advance(draw, {"action": "stand"}, None)
        cases.append(("draw", "draw", draw))
        stopped = state_for([("10", H), ("8", C)], [("6", S), ("A", D)])
        self.game.concede(stopped)
        cases.append(("stopped", "stopped", stopped))
        for status, outcome, state in cases:
            before = copy.deepcopy(state)
            for payload in ({"action": "hit"}, {"action": "stand"}, None, "bad", {"action": "double"}):
                with self.subTest(status=status, payload=payload):
                    turn = self.game.advance(state, payload, None)
                    self.assertEqual(state, before)
                    self.assertTrue(turn.finished)
                    self.assertEqual(turn.outcome, outcome)
                    self.assertEqual(state["status"], status)
                    self.assertEqual(turn.generated, True)
                    self.assertTrue(turn.facts.strip())

    def test_outcome_always_maps_to_status_result_text_and_feeling(self):
        cases = []

        player_win = state_for([("10", H), ("9", C)], [("10", S), ("7", D)])
        turn = self.game.advance(player_win, {"action": "stand"}, None)
        cases.append((player_win, turn, "won", "user_won", "你赢了", "impressed"))

        dealer_win = state_for([("10", H), ("8", C)], [("10", S), ("9", D)])
        turn = self.game.advance(dealer_win, {"action": "stand"}, None)
        cases.append((dealer_win, turn, "lost", "bot_won", "庄家赢了", "nervous"))

        tie = state_for([("10", H), ("8", C)], [("10", S), ("8", D)])
        turn = self.game.advance(tie, {"action": "stand"}, None)
        cases.append((tie, turn, "draw", "draw", "平局", "playful"))

        stopped = state_for([("10", H), ("8", C)], [("6", S), ("A", D)])
        turn = self.game.concede(stopped)
        cases.append((stopped, turn, "stopped", "stopped", "本局已收起", "relaxed"))

        for state, turn, status, outcome, text, feeling in cases:
            with self.subTest(status=status):
                view = self.game.public(state)
                self.assertEqual(view["status"], status)
                self.assertEqual(view["outcome"], outcome)
                self.assertEqual(view["finished"], True)
                self.assertEqual(view["result_text"], text)
                self.assertEqual(turn.outcome, outcome)
                self.assertEqual(turn.feeling, feeling)
                self.assertEqual(STATUS_OUTCOMES[status], outcome)


# ======================================================================= hint
class HintTests(unittest.TestCase):
    def setUp(self):
        self.game = BlackjackGame()

    def hint_for(self, player, dealer, hole=("7", D)):
        state = state_for(player, [dealer, hole])
        before = copy.deepcopy(state)
        turn = self.game.hint(state)
        self.assertEqual(state, before)
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        self.assertEqual(turn.outcome, "")
        self.assertIn("仅供参考", turn.facts)
        self.assertIn("不保证最优", turn.facts)
        return turn.facts

    def test_hint_advises_hit_at_11_or_less(self):
        for total in range(4, 12):
            with self.subTest(total=total):
                facts = self.hint_for(two_card_specs(total), ("10", S))
                self.assertIn("建议要牌", facts)
                self.assertIn(f"{total} 点", facts)
                self.assertIn("≤11 点", facts)
                self.assertNotIn("建议停牌", facts)

    def test_hint_advises_stand_at_17_or_more(self):
        for total in range(17, 21):
            with self.subTest(total=total):
                facts = self.hint_for(two_card_specs(total), ("10", S))
                self.assertIn("建议停牌", facts)
                self.assertIn(f"{total} 点", facts)
                self.assertIn("≥17 点", facts)
                self.assertNotIn("建议要牌", facts)
        # A three-card 21 that somehow is still marked playing also stands.
        facts = self.hint_for([("7", H), ("7", C), ("7", S)], ("10", S), hole=("9", D))
        self.assertIn("21 点", facts)
        self.assertIn("建议停牌", facts)

    def test_hint_uses_stand_for_12_to_16_against_dealer_2_to_6(self):
        for total in range(12, 17):
            for up in ("2", "3", "4", "5", "6"):
                with self.subTest(total=total, up=up):
                    facts = self.hint_for(two_card_specs(total), (up, S))
                    self.assertIn("建议停牌", facts)
                    self.assertIn(f"{total} 点", facts)
                    self.assertIn("弱牌", facts)
                    self.assertIn("2–6", facts)
                    self.assertNotIn("建议要牌", facts)

    def test_hint_uses_hit_for_12_to_16_against_dealer_7_to_ace(self):
        for total in range(12, 17):
            for up in ("7", "8", "9", "10", "A"):
                with self.subTest(total=total, up=up):
                    facts = self.hint_for(two_card_specs(total), (up, S))
                    self.assertIn("建议要牌", facts)
                    self.assertIn(f"{total} 点", facts)
                    self.assertIn("强牌", facts)
                    self.assertIn("7 点或以上", facts)
                    self.assertNotIn("建议停牌", facts)

    def test_hint_treats_soft_17_as_stand_and_mentions_soft(self):
        facts = self.hint_for([("A", H), ("6", C)], ("10", S))
        self.assertIn("建议停牌", facts)
        self.assertIn("17 点", facts)
        self.assertIn("软牌", facts)
        self.assertIn("A 目前按 11 点计", facts)

    def test_hint_does_not_depend_on_dealer_hole_card(self):
        player = [("10", H), ("4", C)]  # 14
        for up in [("2", S), ("6", S), ("10", S), ("A", S)]:
            texts = []
            for hole in (("2", D), ("9", D), ("A", D), ("K", D)):
                state = state_for(player, [up, hole])
                turn = self.game.hint(state)
                texts.append(turn.facts)
                self.assertNotIn("♦", turn.facts)
                self.assertNotIn("diamonds", turn.facts)
            self.assertEqual(len(set(texts)), 1, (up, texts))
        # Same hand and up-card must give the same advice whichever hole is hidden.
        for up, total, advice in ((("6", S), 14, "建议停牌"), (("10", S), 14, "建议要牌"),
                                   (("A", S), 14, "建议要牌")):
            facts = self.hint_for([("10", H), (str(total - 10), C)], up)
            self.assertIn(advice, facts)

    def test_hint_never_changes_state_or_reveals_hole(self):
        state = state_for([("10", H), ("8", C)], [("6", S), ("A", D)], [("2", C), ("9", H)])
        before = copy.deepcopy(state)
        first = self.game.hint(state)
        second = self.game.hint(state)
        third = self.game.hint(state)
        self.assertEqual(state, before)
        self.assertEqual(first.facts, second.facts)
        self.assertEqual(second.facts, third.facts)
        self.assertNotIn("♦A", first.facts)
        self.assertNotIn("diamonds", first.facts)
        self.assertNotIn("♠6", first.facts)  # a 18-point hand needs no dealer-up-card advice
        self.assertNotIn("软牌", first.facts)  # player's 18 is hard; only the hole is soft
        # After a hit the hint still reflects the new total and never mutates.
        self.game.advance(state, {"action": "hit"}, None)  # 10 + 8 + 2 = 20
        before = copy.deepcopy(state)
        facts = self.game.hint(state).facts
        self.assertEqual(state, before)
        self.assertIn("20 点", facts)
        self.assertIn("建议停牌", facts)
        self.assertNotIn("♦A", facts)

    def test_hint_on_terminal_or_corrupt_state_is_safe_and_pure(self):
        terminal = []
        won = state_for([("10", H), ("9", C)], [("10", S), ("7", D)])
        self.game.advance(won, {"action": "stand"}, None)
        terminal.append(won)
        lost = state_for([("10", H), ("8", C)], [("10", S), ("9", D)])
        self.game.advance(lost, {"action": "stand"}, None)
        terminal.append(lost)
        draw = state_for([("10", H), ("8", C)], [("10", S), ("8", D)])
        self.game.advance(draw, {"action": "stand"}, None)
        terminal.append(draw)
        stopped = state_for([("10", H), ("8", C)], [("6", S), ("A", D)])
        self.game.concede(stopped)
        terminal.append(stopped)
        for state in terminal:
            before = copy.deepcopy(state)
            turn = self.game.hint(state)
            self.assertEqual(state, before)
            self.assertFalse(turn.finished)
            self.assertTrue(turn.generated)
            self.assertIn("结束", turn.facts)
            self.assertIn("再来一局", turn.facts)
            self.assertNotIn("♦", turn.facts)
        corrupt_states = [None, "bad", [], 7, {}, {"status": "playing"},
                          {"status": "playing", "player_hand": "x", "dealer_hand": [], "deck": []},
                          {"status": "weird", "player_hand": raw(("10", H), ("8", C)),
                           "dealer_hand": raw(("6", S), ("A", D)), "deck": []}]
        for bad in corrupt_states:
            before = copy.deepcopy(bad)
            turn = self.game.hint(bad)
            self.assertEqual(bad, before)
            self.assertIsInstance(turn.facts, str)
            self.assertTrue(turn.facts.strip())
            self.assertFalse(turn.finished)
            self.assertNotIn("♦A", turn.facts)

    def test_hint_is_json_serialisable_text(self):
        state = state_for([("10", H), ("8", C)], [("6", S), ("A", D)])
        turn = self.game.hint(state)
        blob = json.dumps({"facts": turn.facts, "feeling": turn.feeling, "finished": turn.finished,
                           "outcome": turn.outcome, "generated": turn.generated}, ensure_ascii=False)
        self.assertIn("建议停牌", json.loads(blob)["facts"])


# ==================================================================== concede
class ConcedeTests(unittest.TestCase):
    def setUp(self):
        self.game = BlackjackGame()

    def test_concede_during_play_ends_as_stopped_and_reveals_table(self):
        state = state_for([("10", H), ("8", C)], [("6", S), ("A", D)], [("2", C), ("9", H)])
        before = copy.deepcopy(state)
        turn = self.game.concede(state)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(turn.feeling, "relaxed")
        self.assertTrue(turn.generated)
        for token in ("♥10", "♣8", "18 点", "stopped", "不算输赢", "再来一局"):
            self.assertIn(token, turn.facts, token)
        self.assertEqual(state["status"], "stopped")
        self.assertEqual(state["player_hand"], before["player_hand"])
        self.assertEqual(state["dealer_hand"], before["dealer_hand"])
        self.assertEqual(state["deck"], before["deck"])
        self.assertEqual(state["last_event"]["type"], "concede")
        self.assertEqual(state["event_seq"], before["event_seq"] + 1)
        view = self.game.public(state)
        self.assertEqual(view["status"], "stopped")
        self.assertEqual(view["outcome"], "stopped")
        self.assertEqual(view["result_text"], "本局已收起")
        self.assertTrue(view["finished"])
        self.assertEqual(view["dealer_hidden"], 0)
        self.assertTrue(view["dealer_revealed"])
        self.assertEqual([card["label"] for card in view["dealer_hand"]], ["♠6", "♦A"])
        self.assertEqual(view["dealer_total"], 17)
        self.assertFalse(view["can_hit"])
        self.assertFalse(view["can_stand"])
        self.assertEqual(view["actions"], [])
        self.assertEqual(view["last_event"]["type"], "concede")

    def test_concede_does_not_downgrade_decided_hands(self):
        cases = []
        won = state_for([("10", H), ("9", C)], [("10", S), ("7", D)])
        self.game.advance(won, {"action": "stand"}, None)
        cases.append((won, "user_won", "won"))
        lost = state_for([("10", H), ("8", C)], [("10", S), ("9", D)])
        self.game.advance(lost, {"action": "stand"}, None)
        cases.append((lost, "bot_won", "lost"))
        draw = state_for([("10", H), ("8", C)], [("10", S), ("8", D)])
        self.game.advance(draw, {"action": "stand"}, None)
        cases.append((draw, "draw", "draw"))
        for state, outcome, status in cases:
            before = copy.deepcopy(state)
            turn = self.game.concede(state)
            self.assertEqual(state, before)
            self.assertTrue(turn.finished)
            self.assertEqual(turn.outcome, outcome)
            self.assertEqual(state["status"], status)
            self.assertNotIn("不算输赢", turn.facts)
            self.assertIn("再来一局", turn.facts)
            self.assertEqual(self.game.public(state)["outcome"], outcome)

    def test_concede_is_idempotent(self):
        state = state_for([("10", H), ("8", C)], [("6", S), ("A", D)])
        first = self.game.concede(state)
        before = copy.deepcopy(state)
        second = self.game.concede(state)
        self.assertEqual(state, before)
        self.assertEqual(first.outcome, "stopped")
        self.assertEqual(second.outcome, "stopped")
        self.assertTrue(second.finished)
        self.assertEqual(second.feeling, "relaxed")
        self.assertEqual(second.facts, first.facts)
        self.assertIn("再来一局", second.facts)

    def test_advance_after_concede_is_terminal_noop(self):
        state = state_for([("10", H), ("8", C)], [("6", S), ("A", D)])
        self.game.concede(state)
        before = copy.deepcopy(state)
        for payload in ({"action": "hit"}, {"action": "stand"}, None, "bad"):
            with self.subTest(payload=payload):
                turn = self.game.advance(state, payload, None)
                self.assertEqual(state, before)
                self.assertTrue(turn.finished)
                self.assertEqual(turn.outcome, "stopped")
                self.assertEqual(turn.feeling, "relaxed")
                self.assertIn("再来一局", turn.facts)

    def test_concede_handles_corrupt_data_without_raising(self):
        for bad in (None, "bad", [], 7, True):
            turn = self.game.concede(bad)
            self.assertTrue(turn.finished)
            self.assertEqual(turn.outcome, "stopped")
            self.assertTrue(turn.facts.strip())
        empty = {}
        turn = self.game.concede(empty)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(empty["status"], "stopped")
        self.assertEqual(empty["last_event"]["type"], "concede")
        view = self.game.public(empty)
        self.assertEqual(view["status"], "stopped")
        self.assertEqual(view["outcome"], "stopped")
        for bad in ({"status": "playing"}, {"status": "weird", "player_hand": "x"},
                    {"status": "playing", "player_hand": [{"rank": "A", "suit": S}],
                     "dealer_hand": [{"rank": "K", "suit": H}], "deck": []}):
            before = copy.deepcopy(bad)
            turn = self.game.concede(bad)
            self.assertTrue(turn.finished)
            self.assertEqual(turn.outcome, "stopped")
            self.assertEqual(bad["status"], "stopped")
            self.assertTrue(turn.facts.strip())
            self.assertNotIn("♥K", turn.facts)  # never mention the dealer's unrevealed card
            if bad.get("player_hand") == before.get("player_hand"):
                self.assertEqual(bad.get("player_hand"), before.get("player_hand"))


# ================================================================ public view
class PublicViewTests(unittest.TestCase):
    def setUp(self):
        self.game = BlackjackGame()
        self.state = state_for([("10", H), ("8", C)], [("6", S), ("A", D)],
                               [("2", C), ("9", H), ("3", S)])
        self.view = self.game.public(self.state)

    def test_public_playing_view_is_an_explicit_safe_allowlist(self):
        view = self.view
        self.assertEqual(set(view), set(PUBLIC_KEYS))
        self.assertFalse(FORBIDDEN_PUBLIC_KEYS & set(view))
        self.assertEqual([card["label"] for card in view["player_hand"]], ["♥10", "♣8"])
        self.assertEqual(len(view["player_hand"]), 2)
        self.assertEqual([card["label"] for card in view["dealer_hand"]], ["♠6"])
        self.assertEqual(view["dealer_hidden"], 1)
        self.assertIs(view["dealer_revealed"], False)
        self.assertEqual(view["player_total"], 18)
        self.assertIs(view["player_soft"], False)
        self.assertEqual(view["dealer_total"], 6)  # visible up-card only
        self.assertIs(view["dealer_soft"], False)
        self.assertEqual(view["status"], "playing")
        self.assertEqual(view["outcome"], "")
        self.assertIs(view["finished"], False)
        self.assertEqual(view["result_text"], "")
        self.assertTrue(view["message"].strip())
        self.assertIs(view["can_hit"], True)
        self.assertIs(view["can_stand"], True)
        self.assertEqual(view["actions"], ["hit", "stand"])
        self.assertEqual(view["last_event"], {"seq": 1, "type": "start"})
        self.assertEqual(view["round_count"], 1)
        for hand in (view["player_hand"], view["dealer_hand"]):
            for card in hand:
                self.assertEqual(set(card), set(CARD_VIEW_KEYS))
        self.assertNotIn("deck", view)
        json.dumps(view, ensure_ascii=False, allow_nan=False)

    def test_public_playing_view_hides_hole_card_and_deck(self):
        blob = json.dumps(self.view, ensure_ascii=False)
        hole = self.state["dealer_hand"][1]
        self.assertEqual((hole["rank"], hole["suit"]), ("A", "diamonds"))
        self.assertNotIn("♦", blob)
        self.assertNotIn("diamonds", blob)
        self.assertNotIn("diamonds", self.view["message"])
        self.assertNotIn(card_label(hole), blob)
        # No hidden deck card leaks either: every remaining diamond is secret.
        for card in self.state["deck"]:
            if card["suit"] == D:
                self.assertNotIn(card_label(card), blob)
        self.assertNotIn("deck", self.view)
        self.assertEqual(len(self.state["dealer_hand"]), 2)
        self.assertNotEqual(self.view["dealer_total"], hand_total(self.state["dealer_hand"]))
        self.assertEqual(self.view["dealer_total"], hand_total(self.state["dealer_hand"][:1]))
        self.assertEqual(self.state["dealer_hand"][1]["suit"], D)

    def test_public_hides_hole_card_after_hit_until_stand(self):
        turn = self.game.advance(self.state, {"action": "hit"}, None)
        self.assertFalse(turn.finished)
        view = self.game.public(self.state)
        self.assertEqual(view["status"], "playing")
        self.assertEqual([card["label"] for card in view["player_hand"]], ["♥10", "♣8", "♣2"])
        self.assertEqual(view["player_total"], 20)
        self.assertEqual(len(view["dealer_hand"]), 1)
        self.assertEqual(view["dealer_hidden"], 1)
        self.assertEqual(view["dealer_total"], 6)
        self.assertIs(view["dealer_revealed"], False)
        blob = json.dumps(view, ensure_ascii=False)
        self.assertNotIn("♦", blob)
        self.assertNotIn("diamonds", blob)
        self.assertEqual(view["last_event"]["type"], "hit")
        self.assertEqual(view["last_event"]["seq"], 2)
        self.assertEqual(view["last_event"]["card"]["label"], "♣2")
        self.assertEqual(set(view["last_event"]), {"seq", "type", "card"})
        self.assertTrue(view["can_hit"])
        self.assertTrue(view["can_stand"])
        self.assertEqual(view["actions"], ["hit", "stand"])
        # Standing reveals the hole and settles normally.
        turn = self.game.advance(self.state, {"action": "stand"}, None)
        self.assertTrue(turn.finished)
        view = self.game.public(self.state)
        self.assertEqual(view["player_total"], 20)
        self.assertEqual(view["dealer_total"], 17)
        self.assertEqual([card["label"] for card in view["dealer_hand"]], ["♠6", "♦A"])
        self.assertEqual(view["dealer_hidden"], 0)
        self.assertIs(view["dealer_revealed"], True)
        self.assertIs(view["dealer_soft"], True)
        self.assertEqual(view["outcome"], "user_won")
        self.assertEqual(view["result_text"], "你赢了")
        self.assertEqual(view["last_event"]["type"], "stand")
        self.assertEqual(view["last_event"]["outcome"], "user_won")
        self.assertEqual(view["last_event"]["dealer_drew"], [])
        self.assertNotIn("auto", view["last_event"])

    def test_public_reveals_table_on_concede(self):
        self.game.concede(self.state)
        view = self.game.public(self.state)
        self.assertEqual(view["status"], "stopped")
        self.assertEqual(view["outcome"], "stopped")
        self.assertEqual(view["result_text"], "本局已收起")
        self.assertIs(view["finished"], True)
        self.assertEqual(view["dealer_hidden"], 0)
        self.assertIs(view["dealer_revealed"], True)
        self.assertEqual([card["label"] for card in view["dealer_hand"]], ["♠6", "♦A"])
        self.assertEqual(view["dealer_total"], 17)
        self.assertIs(view["dealer_soft"], True)
        self.assertFalse(view["can_hit"])
        self.assertFalse(view["can_stand"])
        self.assertEqual(view["actions"], [])
        self.assertEqual(view["last_event"]["type"], "concede")
        self.assertTrue(view["message"].strip())

    def test_public_terminal_fields_after_stand(self):
        turn = self.game.advance(self.state, {"action": "stand"}, None)
        self.assertTrue(turn.finished)
        view = self.game.public(self.state)
        self.assertEqual(view["status"], "won")
        self.assertEqual(view["outcome"], "user_won")
        self.assertIs(view["finished"], True)
        self.assertEqual(view["result_text"], "你赢了")
        self.assertEqual(view["player_total"], 18)
        self.assertEqual(view["dealer_total"], 17)
        self.assertEqual(view["dealer_hidden"], 0)
        self.assertIs(view["dealer_revealed"], True)
        self.assertEqual(view["actions"], [])
        self.assertFalse(view["can_hit"])
        self.assertFalse(view["can_stand"])
        self.assertEqual(view["last_event"]["type"], "stand")
        self.assertEqual(view["last_event"]["seq"], 2)
        self.assertEqual(view["last_event"]["outcome"], "user_won")
        self.assertEqual(view["last_event"]["dealer_drew"], [])
        self.assertIs(view["dealer_soft"], True)
        self.assertIn("软 17", view["message"])
        self.assertIn("♦A", view["message"])
        self.assertNotIn("deck", view)

    def test_public_reveals_dealer_cards_on_player_bust_without_extra_draws(self):
        state = state_for([("10", H), ("8", C)], [("6", S), ("10", D)], [("5", H), ("2", C), ("3", S)])
        turn = self.game.advance(state, {"action": "hit"}, None)
        self.assertTrue(turn.finished)
        view = self.game.public(state)
        self.assertEqual(view["status"], "lost")
        self.assertEqual(view["outcome"], "bot_won")
        self.assertEqual(view["result_text"], "庄家赢了")
        self.assertEqual(view["player_total"], 23)
        self.assertEqual(view["dealer_total"], 16)
        self.assertEqual(view["dealer_hidden"], 0)
        self.assertIs(view["dealer_revealed"], True)
        self.assertEqual([card["label"] for card in view["dealer_hand"]], ["♠6", "♦10"])
        self.assertEqual(len(state["dealer_hand"]), 2)  # dealer did not draw
        self.assertEqual(view["last_event"]["type"], "bust")
        self.assertEqual(view["last_event"]["card"]["label"], "♥5")
        self.assertEqual(view["actions"], [])
        self.assertIn("庄家 16 点", view["message"])
        self.assertNotIn("♦10", view["message"])

    def test_public_is_a_deep_copy_and_private_state_survives_mutation(self):
        before = copy.deepcopy(self.state)
        view = self.game.public(self.state)
        snapshot = copy.deepcopy(view)
        self.assertIsNot(view["player_hand"], self.state["player_hand"])
        self.assertIsNot(view["player_hand"][0], self.state["player_hand"][0])
        self.assertIsNot(view["dealer_hand"], self.state["dealer_hand"])
        self.assertIsNot(view["last_event"], self.state["last_event"])
        self.assertIsNot(view["actions"], self.state["deck"])
        view["player_hand"][0]["rank"] = "A"
        view["player_hand"][0]["label"] = "hacked"
        view["player_hand"].append("junk")
        view["dealer_hand"][0]["label"] = "hacked"
        view["actions"].append("double")
        view["last_event"]["type"] = "hacked"
        view["last_event"]["seq"] = 999
        view["message"] = "hacked"
        view["status"] = "won"
        fresh = self.game.public(self.state)
        self.assertEqual(fresh, snapshot)
        self.assertEqual(self.state, before)
        self.assertNotEqual(view["player_hand"], snapshot["player_hand"])
        self.assertNotEqual(view["status"], snapshot["status"])

    def test_public_tolerates_missing_or_malformed_private_data(self):
        corrupt = [
            None, "bad", [], 42, 3.5, True,
            {}, {"status": "weird"}, {"status": "playing"},
            {"status": "playing", "player_hand": [], "dealer_hand": [], "deck": []},
            {"status": "playing", "player_hand": [{"rank": "A", "suit": S}, "junk"],
             "dealer_hand": raw(("K", H), ("Q", C)), "deck": []},
            {"status": "playing", "player_hand": raw(("10", H), ("8", C)),
             "dealer_hand": raw(("6", S), ("A", D)), "deck": [{"rank": "A"}]},
            {"status": "playing", "player_hand": "not-a-list", "dealer_hand": raw(("6", S), ("A", D)),
             "deck": []},
            {"status": "playing", "player_hand": raw(("10", H), ("8", C)),
             "dealer_hand": raw(("6", S), ("A", D)), "deck": "not-a-list"},
            {"status": "playing", "player_hand": raw(("10", H), ("8", C)),
             "dealer_hand": raw(("6", S), ("A", D)), "deck": ["bad"] * 52},
            {"status": "playing", "player_hand": raw(("10", H), ("8", C)) + [None],
             "dealer_hand": raw(("6", S), ("A", D)), "deck": []},
            {"status": "playing", "player_hand": raw(("10", H), ("8", C)),
             "dealer_hand": raw(("6", S), ("A", D)), "deck": [{"rank": "A"}] * 52},
        ]
        for bad in corrupt:
            with self.subTest(bad=str(bad)[:70]):
                view = self.game.public(bad)
                self.assertEqual(set(view), set(PUBLIC_KEYS))
                self.assertEqual(view["status"], "playing")
                self.assertEqual(view["outcome"], "")
                self.assertIs(view["finished"], False)
                self.assertEqual(view["result_text"], "")
                self.assertFalse(view["can_hit"])
                self.assertFalse(view["can_stand"])
                self.assertEqual(view["actions"], [])
                self.assertTrue(view["message"].strip())
                self.assertEqual(view["round_count"], 1)
                self.assertIsInstance(view["player_hand"], list)
                self.assertIsInstance(view["dealer_hand"], list)
                self.assertIsInstance(view["last_event"], dict)
                json.dumps(view, ensure_ascii=False, allow_nan=False)
        for bad in (None, "bad", [], 42, {}, {"status": "weird"}, {"status": "playing"},
                    {"status": "playing", "player_hand": "x"}):
            self.assertEqual(self.game.public(bad)["message"], CORRUPT_MESSAGE)
        # Corrupt terminal saves stay terminal, safe and non-actionable.
        for raw_status, outcome, text in (("won", "user_won", "你赢了"), ("lost", "bot_won", "庄家赢了"),
                                          ("draw", "draw", "平局"), ("stopped", "stopped", "本局已收起")):
            with self.subTest(raw_status=raw_status):
                view = self.game.public({"status": raw_status, "player_hand": "bad"})
                self.assertEqual(view["status"], raw_status)
                self.assertEqual(view["outcome"], outcome)
                self.assertEqual(view["result_text"], text)
                self.assertIs(view["finished"], True)
                self.assertFalse(view["can_hit"])
                self.assertFalse(view["can_stand"])
                self.assertEqual(view["actions"], [])
                self.assertTrue(view["message"].strip())
                json.dumps(view, ensure_ascii=False)

    def test_public_clamps_message_round_count_and_sanitises_last_event(self):
        state = state_for([("10", H), ("8", C)], [("6", S), ("A", D)])
        for bad_count in (0, -1, True, False, "2", 2.0, MAX_ROUNDS + 1, None, [], {}):
            with self.subTest(bad_count=bad_count):
                state["round_count"] = bad_count
                self.assertEqual(self.game.public(state)["round_count"], 1)
        state["round_count"] = 17
        self.assertEqual(self.game.public(state)["round_count"], 17)
        state["message"] = "x" * 5000
        view = self.game.public(state)
        self.assertLessEqual(len(view["message"]), MAX_MESSAGE_LENGTH)
        self.assertTrue(view["message"].endswith("…"))
        state["message"] = 77
        self.assertEqual(self.game.public(state)["message"], "轮到你行动：要牌还是停牌？")
        state["message"] = "   "
        self.assertEqual(self.game.public(state)["message"], "轮到你行动：要牌还是停牌？")
        state["last_event"] = {"seq": "x", "type": "hacked", "card": {"rank": "A", "suit": S}}
        self.assertEqual(self.game.public(state)["last_event"], {"seq": 0, "type": "start"})
        state["last_event"] = {"seq": -5, "type": "start"}
        self.assertEqual(self.game.public(state)["last_event"], {"seq": 0, "type": "start"})
        state["last_event"] = "not-a-dict"
        self.assertEqual(self.game.public(state)["last_event"], {"seq": 0, "type": "start"})

    def test_public_strips_forged_hole_card_from_last_event_while_playing(self):
        hole_view = card_view(self.state["dealer_hand"][1])
        player_view = [card_view(card) for card in self.state["player_hand"]]
        forged = [
            ({"seq": 7, "type": "stand", "dealer_drew": [hole_view], "winner": "dealer", "outcome": "bot_won"},
             {"seq": 7, "type": "start"}),
            ({"seq": 8, "type": "hit", "card": hole_view}, {"seq": 8, "type": "start"}),
            ({"seq": 9, "type": "hit", "card": hole_view, "dealer_drew": [hole_view]},
             {"seq": 9, "type": "start"}),
            ({"seq": 10, "type": "hit", "card": hole_view, "winner": "player", "outcome": "user_won"},
             {"seq": 10, "type": "start"}),
            ({"seq": 11, "type": "hit", "card": player_view[1]},
             {"seq": 11, "type": "hit", "card": player_view[1]}),
            # A start/hacked event never becomes a hit, even with a real player card.
            ({"seq": 12, "type": "hacked", "card": player_view[0]},
             {"seq": 12, "type": "start"}),
            ({"seq": 13, "type": "start", "card": player_view[0]},
             {"seq": 13, "type": "start"}),
        ]
        for event, expected in forged:
            with self.subTest(event=event):
                self.state["last_event"] = event
                view = self.game.public(self.state)
                self.assertEqual(view["last_event"], expected)
                blob = json.dumps(view, ensure_ascii=False)
                self.assertNotIn("♦", blob)
                self.assertNotIn("diamonds", blob)
        # Once the hand is over the real dealer-draw event is allowed through.
        turn = self.game.advance(self.state, {"action": "stand"}, None)
        self.assertTrue(turn.finished)
        self.assertEqual(self.game.public(self.state)["last_event"]["dealer_drew"], [])
        real_state = state_for([("10", H), ("10", C)], [("10", S), ("6", D)], [("3", C), ("9", H)])
        self.game.advance(real_state, {"action": "stand"}, None)
        view = self.game.public(real_state)
        self.assertEqual([card["label"] for card in view["last_event"]["dealer_drew"]], ["♣3"])

    def test_public_with_empty_deck_keeps_only_stand_available(self):
        self.state["deck"] = []
        view = self.game.public(self.state)
        self.assertEqual(view["status"], "playing")
        self.assertEqual(view["player_total"], 18)
        self.assertIs(view["can_hit"], False)
        self.assertIs(view["can_stand"], True)
        self.assertEqual(view["actions"], ["stand"])
        self.assertEqual(view["last_event"], {"seq": 1, "type": "start"})
        self.assertEqual(view["dealer_hidden"], 1)

    def test_public_unknown_status_is_safe_and_not_actionable(self):
        self.state["status"] = "cheating"
        self.state["message"] = "I am definitely not hiding ♦A"
        view = self.game.public(self.state)
        self.assertEqual(view["status"], "playing")
        self.assertEqual(view["outcome"], "")
        self.assertIs(view["finished"], False)
        self.assertFalse(view["can_hit"])
        self.assertFalse(view["can_stand"])
        self.assertEqual(view["actions"], [])
        self.assertEqual(view["message"], CORRUPT_MESSAGE)
        self.assertEqual(len(view["dealer_hand"]), 1)
        self.assertEqual(view["dealer_hidden"], 1)
        self.assertNotIn("♦", json.dumps(view, ensure_ascii=False))

    def test_public_treats_a_busted_live_hand_as_damaged_state(self):
        self.state = state_for([("10", H), ("8", C), ("5", S)], [("6", S), ("A", D)],
                               [("2", C), ("9", H)])  # 23 in a "playing" save
        self.assertEqual(len(self.state["deck"]) + len(self.state["player_hand"])
                         + len(self.state["dealer_hand"]), 52)
        self.assertEqual(hand_total(self.state["player_hand"]), 23)
        view = self.game.public(self.state)
        self.assertEqual(view["status"], "playing")
        self.assertEqual(view["player_total"], 23)
        self.assertEqual(view["message"], CORRUPT_MESSAGE)
        self.assertIs(view["finished"], False)
        self.assertIs(view["can_hit"], False)
        self.assertIs(view["can_stand"], False)
        self.assertEqual(view["actions"], [])
        # The same damaged save is not playable, and the hint/opening paths agree.
        before = copy.deepcopy(self.state)
        turn = self.game.advance(self.state, {"action": "stand"}, None)
        self.assertEqual(self.state, before)
        self.assertFalse(turn.finished)
        self.assertEqual(turn.facts, CORRUPT_MESSAGE)
        self.assertEqual(self.game.hint(self.state).facts, CORRUPT_MESSAGE)
        self.assertEqual(self.game.opening(self.state).facts, CORRUPT_MESSAGE)
        self.assertEqual(len(view["dealer_hand"]), 1)  # still no hole card disclosure

    def test_public_soft_flags_for_player_and_visible_dealer(self):
        soft_player = state_for([("A", H), ("6", C)], [("A", S), ("7", D)])
        view = self.game.public(soft_player)
        self.assertEqual(view["player_total"], 17)
        self.assertIs(view["player_soft"], True)
        self.assertEqual(view["dealer_total"], 11)
        self.assertIs(view["dealer_soft"], True)
        soft_player["round_count"] = 3
        self.assertEqual(self.game.public(soft_player)["round_count"], 3)
        # Dealer's hole card must not affect the currently visible soft flag.
        other_hole = state_for([("A", H), ("6", C)], [("A", S), ("10", D)])
        self.assertEqual(self.game.public(other_hole)["dealer_total"], 11)
        self.assertIs(self.game.public(other_hole)["dealer_soft"], True)
        self.assertEqual(self.game.public(other_hole)["dealer_hidden"], 1)


# ============================================================= bridge / JSON
class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.game = BlackjackGame()

    def test_json_and_dict_payloads_are_equivalent(self):
        specs = ([("10", H), ("8", C)], [("6", S), ("10", D)], [("2", C), ("9", H)])
        left = state_for(*specs)
        right = state_for(*specs)
        turn_left = self.game.advance(left, '{"action":"hit"}', None)
        turn_right = self.game.advance(right, {"action": "hit"}, None)
        self.assertEqual(left, right)
        self.assertEqual(turn_left.facts, turn_right.facts)
        self.assertEqual((turn_left.finished, turn_left.outcome), (turn_right.finished, turn_right.outcome))
        turn_left = self.game.advance(left, '{"action": "stand"}', None)
        turn_right = self.game.advance(right, {"action": "stand"}, None)
        self.assertEqual(left, right)
        self.assertEqual(turn_left.facts, turn_right.facts)
        self.assertEqual(turn_left.outcome, turn_right.outcome)
        # Bare strings are accepted as the same action as the JSON form.
        bare = state_for(*specs)
        self.game.advance(bare, "hit", None)
        explicit = state_for(*specs)
        self.game.advance(explicit, {"action": "hit"}, None)
        self.assertEqual(bare, explicit)

    def test_public_and_turns_are_json_serialisable_and_round_trip(self):
        paths = []
        paths.append(("start", state_for([("10", H), ("8", C)], [("6", S), ("A", D)]), None))
        paths.append(("hit", state_for([("10", H), ("8", C)], [("6", S), ("10", D)],
                                       [("2", C), ("9", H)]), {"action": "hit"}))
        stand_state = state_for([("10", H), ("10", C)], [("6", S), ("10", D)], [("3", C), ("9", H)])
        paths.append(("stand", stand_state, {"action": "stand"}))
        bust_state = state_for([("10", H), ("8", C)], [("6", S), ("10", D)], [("5", H)])
        paths.append(("bust", bust_state, {"action": "hit"}))
        stopped_state = state_for([("10", H), ("8", C)], [("6", S), ("A", D)])
        paths.append(("stopped", stopped_state, "concede"))
        natural_state = self.game.start({}, ScriptedRng(("A", S), ("Q", D), ("10", H), ("9", C)))
        paths.append(("natural", natural_state, None))
        for label, state, move in paths:
            with self.subTest(label=label):
                turn = None
                if move == "concede":
                    turn = self.game.concede(state)
                elif move is not None:
                    turn = self.game.advance(state, move, None)
                for snapshot in (state, self.game.public(state)):
                    blob = json.dumps(snapshot, ensure_ascii=False, allow_nan=False)
                    self.assertEqual(json.loads(blob), snapshot)
                view = self.game.public(state)
                blob = json.dumps(view, ensure_ascii=False, allow_nan=False)
                self.assertEqual(json.loads(blob), view)
                scene = self.game.scene_details(view)
                if scene is not None:
                    self.assertEqual(json.loads(json.dumps(scene, ensure_ascii=False, allow_nan=False)), scene)
                if turn is not None:
                    payload = {"facts": turn.facts, "feeling": turn.feeling, "finished": turn.finished,
                               "outcome": turn.outcome, "generated": turn.generated}
                    self.assertEqual(json.loads(json.dumps(payload, ensure_ascii=False)), payload)

    def test_describe_action_is_readable_and_never_raises(self):
        state = state_for([("10", H), ("8", C)], [("6", S), ("A", D)])
        for payload in ({"action": "hit"}, '{"action":"hit"}', '{"action": "hit"}', "hit"):
            with self.subTest(payload=payload):
                text = self.game.describe_action(state, payload)
                self.assertIn("要牌", text)
                self.assertIn("当前 18 点", text)
                self.assertIn("21 点", text)
        for payload in ({"action": "stand"}, '{"action":"stand"}', "stand"):
            with self.subTest(payload=payload):
                text = self.game.describe_action(state, payload)
                self.assertIn("停牌", text)
                self.assertIn("当前 18 点", text)
        bad_payloads = (None, True, False, 1, 1.5, [], {}, "", "   ", "hit me", "{bad",
                        '{"action":"double"}', {"action": "double"}, {"action": "HIT"},
                        b'{"action":"hit"}', "SECRET marker", "x" * 1000)
        for payload in bad_payloads:
            with self.subTest(payload=str(payload)[:50]):
                text = self.game.describe_action(state, payload)
                self.assertIsInstance(text, str)
                self.assertTrue(text.strip())
                self.assertIn("21 点", text)
                self.assertIn("动作无效", text)
                self.assertNotIn("SECRET", text)
                self.assertNotIn("double", text)
        for bad_data in (None, "bad", [], 7, {}, {"status": "playing"}, {"player_hand": "x"}):
            with self.subTest(bad_data=str(bad_data)[:40]):
                text = self.game.describe_action(bad_data, {"action": "hit"})
                self.assertIsInstance(text, str)
                self.assertTrue(text.strip())
                self.assertIn("要牌", text)
                text = self.game.describe_action(bad_data, "nonsense")
                self.assertTrue(text.strip())

    def test_describe_action_never_leaks_hole_or_echoes_raw_payload(self):
        state = state_for([("10", H), ("8", C)], [("6", S), ("A", D)])
        for payload in ({"action": "hit"}, {"action": "stand"}, "SECRET-HOLE-♦A", "diamonds",
                        '{"action":"hit","hole":"A♦"}', None, {"action": "x"}):
            with self.subTest(payload=str(payload)[:50]):
                text = self.game.describe_action(state, payload)
                self.assertNotIn("♦", text)
                self.assertNotIn("diamonds", text)
                self.assertNotIn("SECRET-HOLE", text)
                self.assertNotIn("hole", text)

    def test_scene_details_playing_uses_only_public_cards(self):
        state = state_for([("10", H), ("8", C)], [("6", S), ("A", D)], [("2", C), ("9", H)])
        view = self.game.public(state)
        scene = self.game.scene_details(view)
        expected_keys = {"summary", "player_total", "dealer_total", "dealer_hidden", "player_soft",
                         "dealer_soft", "player_cards", "dealer_cards", "status",
                         "result_text", "last_event", "round_count"}
        self.assertEqual(set(scene), expected_keys)
        self.assertEqual(scene["player_total"], 18)
        self.assertEqual(scene["dealer_total"], 6)
        self.assertEqual(scene["dealer_hidden"], 1)
        self.assertIs(scene["player_soft"], False)
        self.assertIs(scene["dealer_soft"], False)
        self.assertEqual(scene["player_cards"], "♥10、♣8")
        self.assertEqual(scene["dealer_cards"], "♠6")
        self.assertEqual(scene["status"], "playing")
        # The framework adds the room's authoritative outcome; scene_details
        # deliberately does not echo (or let a forged view override) it.
        self.assertNotIn("outcome", scene)
        self.assertEqual(scene["result_text"], "")
        self.assertEqual(scene["last_event"], "刚刚开局，玩家先手")
        self.assertEqual(scene["round_count"], 1)
        for token in ("21 点", "牌局", "18 点", "明牌 6 点", "1 张暗牌"):
            self.assertIn(token, scene["summary"], token)
        blob = json.dumps(scene, ensure_ascii=False)
        self.assertNotIn("♦", blob)
        self.assertNotIn("diamonds", blob)

        turn = self.game.advance(state, {"action": "hit"}, None)
        self.assertFalse(turn.finished)
        scene = self.game.scene_details(self.game.public(state))
        self.assertEqual(scene["player_total"], 20)
        self.assertEqual(scene["player_cards"], "♥10、♣8、♣2")
        self.assertEqual(scene["dealer_total"], 6)
        self.assertEqual(scene["dealer_hidden"], 1)
        self.assertIn("你要牌拿到 ♣2，现在 20 点", scene["last_event"])
        self.assertIn("20 点", scene["summary"])
        self.assertNotIn("♦", json.dumps(scene, ensure_ascii=False))

    def test_scene_details_terminal_states(self):
        won_state = state_for([("10", H), ("8", C)], [("6", S), ("A", D)])
        self.game.advance(won_state, {"action": "stand"}, None)
        scene = self.game.scene_details(self.game.public(won_state))
        self.assertEqual(scene["status"], "won")
        self.assertEqual(scene["result_text"], "你赢了")
        self.assertEqual(scene["player_total"], 18)
        self.assertEqual(scene["dealer_total"], 17)
        self.assertEqual(scene["dealer_hidden"], 0)
        self.assertEqual(scene["player_cards"], "♥10、♣8")
        self.assertEqual(scene["dealer_cards"], "♠6、♦A")
        self.assertEqual(scene["last_event"], "你停牌，庄家补牌并结算：你赢了")
        for token in ("21 点", "已结束", "18 点", "17 点", "你赢了", "user_won"):
            self.assertIn(token, scene["summary"], token)
        self.assertIn("♦", json.dumps(scene, ensure_ascii=False))

        bust_state = state_for([("10", H), ("8", C)], [("6", S), ("10", D)], [("5", H)])
        self.game.advance(bust_state, {"action": "hit"}, None)
        scene = self.game.scene_details(self.game.public(bust_state))
        self.assertEqual(scene["status"], "lost")
        self.assertEqual(scene["result_text"], "庄家赢了")
        self.assertEqual(scene["player_total"], 23)
        self.assertEqual(scene["dealer_total"], 16)
        self.assertEqual(scene["dealer_hidden"], 0)
        self.assertIn("爆牌", scene["last_event"])
        self.assertIn("♥5", scene["last_event"])
        self.assertIn("bot_won", scene["summary"])

        draw_state = state_for([("10", H), ("8", C)], [("10", S), ("8", D)])
        self.game.advance(draw_state, {"action": "stand"}, None)
        scene = self.game.scene_details(self.game.public(draw_state))
        self.assertEqual(scene["status"], "draw")
        self.assertEqual(scene["result_text"], "平局")
        self.assertIn("平局", scene["summary"])

        stopped_state = state_for([("10", H), ("8", C)], [("6", S), ("A", D)])
        self.game.concede(stopped_state)
        scene = self.game.scene_details(self.game.public(stopped_state))
        self.assertEqual(scene["status"], "stopped")
        self.assertEqual(scene["result_text"], "本局已收起")
        self.assertEqual(scene["last_event"], "你主动结束了本局")
        for token in ("已结束", "本局已收起", "stopped"):
            self.assertIn(token, scene["summary"], token)

    def test_scene_details_handles_draws_and_round_count(self):
        state = state_for([("10", H), ("10", C)], [("6", S), ("10", D)], [("3", C), ("9", H)])
        state["round_count"] = 3
        self.game.advance(state, {"action": "stand"}, None)
        scene = self.game.scene_details(self.game.public(state))
        self.assertEqual(scene["round_count"], 3)
        self.assertEqual(scene["player_total"], 20)
        self.assertEqual(scene["dealer_total"], 19)
        self.assertEqual(scene["dealer_cards"], "♠6、♦10、♣3")
        self.assertEqual(scene["last_event"], "你停牌，庄家补牌并结算：你赢了")

    def test_scene_details_tolerates_malformed_views(self):
        for bad in (None, "", "view", 24, 3.5, True, [], {}, {"status": "weird"}, {"foo": "bar"},
                    {"player_hand": "no"}, {"dealer_hidden": 1}):
            with self.subTest(bad=str(bad)[:40]):
                self.assertIsNone(self.game.scene_details(bad))
        view = {
            "status": "weird",
            "player_hand": "bad",
            "dealer_hand": [{"rank": "A", "suit": S}, None, "junk"],
            "player_total": "x",
            "dealer_total": True,
            "dealer_hidden": "7",
            "player_soft": "yes",
            "dealer_soft": 1,
            "round_count": True,
            "last_event": 5,
            "outcome": "bot_won",
        }
        scene = self.game.scene_details(view)
        self.assertIsInstance(scene, dict)
        self.assertEqual(scene["status"], "playing")
        self.assertEqual(scene["player_total"], 0)
        self.assertEqual(scene["dealer_total"], 11)
        self.assertEqual(scene["dealer_hidden"], 0)
        self.assertIs(scene["player_soft"], False)
        self.assertIs(scene["dealer_soft"], False)
        self.assertEqual(scene["player_cards"], "—")
        self.assertEqual(scene["dealer_cards"], "♠A")
        self.assertEqual(scene["round_count"], 1)
        self.assertEqual(scene["last_event"], "")
        self.assertTrue(scene["summary"].strip())
        json.dumps(scene, ensure_ascii=False)
        # Public card-view dicts with extra fields and just a tuple of cards still work.
        partial = {"player_hand": [card_view({"rank": "10", "suit": H}), card_view({"rank": "8", "suit": C})],
                   "dealer_hand": [card_view({"rank": "6", "suit": S})], "status": "playing"}
        scene = self.game.scene_details(partial)
        self.assertEqual(scene["player_total"], 18)
        self.assertEqual(scene["dealer_total"], 6)
        self.assertEqual(scene["dealer_hidden"], 0)
        self.assertEqual(scene["player_cards"], "♥10、♣8")
        self.assertEqual(scene["dealer_cards"], "♠6")
        # A malformed "playing" view with a full dealer hand still shows only its first card.
        sneaky = {"status": "playing", "dealer_hand": raw(("6", S), ("A", D)), "dealer_hidden": 1,
                  "player_hand": raw(("10", H), ("8", C)), "player_total": 18, "dealer_total": 6}
        scene = self.game.scene_details(sneaky)
        self.assertEqual(scene["dealer_cards"], "♠6")
        self.assertEqual(scene["dealer_total"], 6)
        self.assertNotIn("♦", json.dumps(scene, ensure_ascii=False))

    def test_scene_details_is_pure(self):
        state = state_for([("10", H), ("8", C)], [("6", S), ("A", D)], [("2", C), ("9", H)])
        view = self.game.public(state)
        before_state = copy.deepcopy(state)
        before_view = copy.deepcopy(view)
        self.game.scene_details(view)
        self.assertEqual(state, before_state)
        self.assertEqual(view, before_view)
        scene = self.game.scene_details(view)
        scene["summary"] = "hacked"
        scene["player_total"] = 999
        self.assertEqual(self.game.scene_details(view)["player_total"], 18)


# ===================================================================== stress
class StressTests(unittest.TestCase):
    def setUp(self):
        self.game = BlackjackGame()

    def test_random_hands_always_settle_with_consistent_outcomes(self):
        outcome_counts = {"user_won": 0, "bot_won": 0, "draw": 0}
        for seed in range(300):
            with self.subTest(seed=seed):
                rng = random.Random(seed)
                state = self.game.start({}, rng)
                self.assertEqual(len(inventory(state)), 52)
                self.assertEqual(len(set(inventory(state))), 52)
                picker = random.Random(seed * 7919 + 1)
                steps = 0
                while state["status"] == "playing":
                    steps += 1
                    self.assertLess(steps, 30, "hand failed to finish")
                    total = hand_total(state["player_hand"])
                    if total <= 11:
                        action = "hit"
                    elif total >= 17:
                        action = "stand"
                    else:
                        action = "hit" if picker.random() < 0.5 else "stand"
                    turn = self.game.advance(state, {"action": action}, None)
                    self.assertEqual(len(inventory(state)), 52)
                    self.assertEqual(len(set(inventory(state))), 52)
                    self.assertIn(turn.outcome if turn.finished else "", ("", "user_won", "bot_won", "draw"))
                view = self.game.public(state)
                self.assertTrue(view["finished"])
                self.assertIn(view["outcome"], outcome_counts)
                self.assertEqual(view["outcome"], expected_outcome(state))
                self.assertEqual(view["dealer_hidden"], 0)
                self.assertEqual(view["dealer_hand"], [card_view(card) for card in state["dealer_hand"]])
                self.assertFalse(view["can_hit"])
                self.assertFalse(view["can_stand"])
                self.assertEqual(view["actions"], [])
                self.assertEqual(set(view), set(PUBLIC_KEYS))
                json.dumps(view, ensure_ascii=False, allow_nan=False)
                player_total, dealer_total = hand_total(state["player_hand"]), hand_total(state["dealer_hand"])
                dealer_natural = is_natural(state["dealer_hand"])
                if player_total <= 21 and not is_natural(state["player_hand"]) and not dealer_natural:
                    # Dealer either reached 17+ or ran out of cards.
                    self.assertTrue(dealer_total >= 17 or not state["deck"],
                                    (player_total, dealer_total, hand_label(state["dealer_hand"])))
                outcome_counts[view["outcome"]] += 1
        self.assertGreater(outcome_counts["user_won"], 0)
        self.assertGreater(outcome_counts["bot_won"], 0)
        self.assertGreater(outcome_counts["draw"], 0)

    def test_inventory_stays_complete_while_hitting_to_six_cards_and_bust(self):
        state = state_for([("2", S), ("3", H)], [("10", C), ("7", D)],
                          [("4", S), ("5", C), ("6", H), ("2", D), ("9", H)])
        expected_totals = [9, 14, 20, 22]
        for step, expected_total in enumerate(expected_totals):
            turn = self.game.advance(state, {"action": "hit"}, None)
            self.assertEqual(len(inventory(state)), 52, step)
            self.assertEqual(len(set(inventory(state))), 52, step)
            self.assertEqual(hand_total(state["player_hand"]), expected_total)
            self.assertEqual(len(state["player_hand"]), 3 + step)
            if step < 3:
                self.assertFalse(turn.finished)
                self.assertEqual(self.game.public(state)["status"], "playing")
                self.assertEqual(len(self.game.public(state)["dealer_hand"]), 1)
            else:
                self.assertTrue(turn.finished)
                self.assertEqual(turn.outcome, "bot_won")
                self.assertEqual(state["status"], "lost")
                self.assertEqual(len(state["dealer_hand"]), 2)  # never drew after the bust
                self.assertEqual(hand_total(state["dealer_hand"]), 17)
                self.assertIn("22 点", turn.facts)
                self.assertIn("爆牌", turn.facts)

    def test_full_lifecycle_start_concede_restart_and_play(self):
        first = self.game.start({}, random.Random(2026))
        self.assertEqual(first["round_count"], 1)
        self.assertEqual(len(inventory(first)), 52)
        self.game.concede(first)
        stopped_view = self.game.public(first)
        self.assertEqual(stopped_view["status"], "stopped")
        self.assertEqual(stopped_view["round_count"], 1)
        second_rng = ScriptedRng(("9", H), ("7", C), ("10", S), ("8", D), ("2", C), ("5", S))
        second = self.game.restart({}, second_rng, stopped_view)
        self.assertEqual(second["round_count"], 2)
        self.assertEqual(second["status"], "playing")
        second_view = self.game.public(second)
        self.assertEqual(second_view["round_count"], 2)
        self.assertTrue(second_view["can_hit"])
        self.assertTrue(second_view["can_stand"])
        self.assertEqual([card["label"] for card in second_view["player_hand"]], ["♥9", "♣7"])
        self.assertEqual([card["label"] for card in second_view["dealer_hand"]], ["♠10"])
        # 9 + 7 = 16; hit a 2 for 18, then stand against 10 + 8 = 18 -> push.
        turn = self.game.advance(second, {"action": "hit"}, None)
        self.assertFalse(turn.finished)
        self.assertEqual(hand_total(second["player_hand"]), 18)
        turn = self.game.advance(second, {"action": "stand"}, None)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "draw")
        final_view = self.game.public(second)
        self.assertEqual(final_view["outcome"], "draw")
        self.assertEqual(final_view["dealer_total"], 18)
        self.assertEqual(final_view["player_total"], 18)
        self.assertEqual(final_view["round_count"], 2)
        # Restarting again after a decided hand carries the counter and ignores old results.
        third = self.game.restart({}, ScriptedRng(("2", C), ("4", D), ("9", H), ("7", S)), final_view)
        self.assertEqual(third["round_count"], 3)
        self.assertEqual(third["status"], "playing")
        third_view = self.game.public(third)
        self.assertEqual(third_view["outcome"], "")
        self.assertEqual(third_view["result_text"], "")
        self.assertTrue(third_view["can_hit"])
        self.assertEqual(len(inventory(third)), 52)
        self.assertEqual(len(set(inventory(third))), 52)

    def test_restart_after_stopped_hand_is_fresh_and_playable(self):
        first = state_for([("10", H), ("8", C)], [("6", S), ("A", D)])
        self.game.concede(first)
        previous = self.game.public(first)
        second = self.game.restart({}, random.Random(31), previous)
        self.assertEqual(second["round_count"], 2)
        self.assertEqual(second["status"], "playing" if not is_natural(second["player_hand"])
                         and not is_natural(second["dealer_hand"]) else second["status"])
        view = self.game.public(second)
        self.assertEqual(view["outcome"], "")
        self.assertEqual(view["dealer_hidden"], 1)
        self.assertEqual(len(inventory(second)), 52)
        self.assertEqual(len(set(inventory(second))), 52)
        if view["status"] == "playing":
            self.assertTrue(view["can_hit"])
            self.assertTrue(view["can_stand"])
            turn = self.game.advance(second, {"action": "stand"}, None)
            self.assertTrue(turn.finished)
            view = self.game.public(second)
            self.assertEqual(view["status"] in ("won", "lost", "draw"), True)
            self.assertIn(view["outcome"], ("user_won", "bot_won", "draw"))


if __name__ == "__main__":
    unittest.main()
