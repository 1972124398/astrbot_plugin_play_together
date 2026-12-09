import random
import sys
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_play_together.divination import cast_result, hexagram
from astrbot_plugin_play_together.games import GAMES, choose_game, game_key
from astrbot_plugin_play_together.idioms import WORDS
from astrbot_plugin_play_together.state import PlayState, Room, Store


class GameTests(unittest.TestCase):
    def test_number_guesses_and_hint_are_consistent(self):
        game = GAMES["number"]
        data = game.start({}, random.Random(1))
        data["answer"] = 17
        first = game.advance(data, "我猜12", random)
        self.assertIn("比 12 大", first.facts)
        self.assertEqual(data["low"], 13)
        self.assertEqual(data["left"], 5)
        self.assertIn("奇数", game.hint(data).facts)
        self.assertEqual(data["left"], 5)
        game.advance(data, "9", random)
        self.assertEqual(data["left"], 5)
        end = game.advance(data, "17", random)
        self.assertTrue(end.finished)
        self.assertEqual(end.outcome, "user_won")

    def test_number_losing_reveals_the_actual_answer(self):
        data = GAMES["number"].start({"number_attempts": 3}, random.Random(1))
        data["answer"] = 30
        for guess in (1, 2, 3):
            end = GAMES["number"].advance(data, str(guess), random)
        self.assertTrue(end.finished)
        self.assertIn("30", end.facts)

    def test_six_manual_casts_build_from_bottom_to_top_and_flip_old_lines(self):
        game = GAMES["coin_cast"]
        data = game.start({}, random)
        for invalid in ("[3, 3]", "[true, 2, 3]", "[3.0, 2, 3]", '"cast"', "blah"):
            self.assertFalse(game.advance(data, invalid, random).finished)
            self.assertEqual(data["casts"], [])
        for coins in ("[3,2,2]", "[3,3,3]", "[3,3,2]", "[3,2,2]", "[2,2,2]", "[3,3,2]"):
            turn = game.advance(data, coins, random)
            self.assertEqual(turn.finished, len(data["casts"]) == 6)
        self.assertEqual(turn.outcome, "divination_finished")
        view = game.public(data)
        self.assertEqual([line["value"] for line in view["lines"]], [7, 9, 8, 7, 6, 8])
        self.assertEqual(view["primary"]["number"], 54)
        self.assertEqual(view["changed"]["number"], 17)
        self.assertEqual(view["moving"], [2, 5])
        self.assertEqual(cast_result([[3, 2, 2]] * 6)["primary"]["name"], "乾")
        self.assertIsNone(cast_result([[3, 3, 2]] * 6)["changed"])

    def test_all_hexagrams_are_distinct(self):
        indices = {hexagram([(pattern >> index) & 1 for index in range(6)])["number"]
                   for pattern in range(64)}
        self.assertEqual(indices, set(range(1, 65)))
        self.assertEqual(hexagram([1, 0, 0, 0, 1, 0])["number"], 3)
        self.assertEqual(hexagram([0, 1, 0, 0, 0, 1])["number"], 4)

    def test_fortune_validates_topics_and_finishes_once(self):
        game = GAMES["fortune"]
        rng = random.Random(2)
        data = game.start({}, rng)
        self.assertFalse(game.advance(data, '{"topic":[]}', rng).finished)
        self.assertFalse(game.advance(data, '{"topic":"unknown"}', rng).finished)
        self.assertFalse(game.advance(data, '{"topic":"work","question":123}', rng).finished)
        self.assertEqual(data["picked"], [])
        self.assertNotIn("deck", game.public(data))
        turn = game.advance(data, '{"spread":"single","topic":"work","question":" 下周先做什么？ "}', rng)
        self.assertFalse(turn.finished)
        self.assertEqual(game.public(data)["cards"], [])
        self.assertFalse(game.advance(data, '{"slot":true}', rng).finished)
        turn = game.advance(data, '{"slot":0}', rng)
        view = game.public(data)
        self.assertTrue(turn.finished)
        self.assertEqual(view["topic"], "事业与合作")
        self.assertEqual(view["question"], "下周先做什么？")
        self.assertEqual(len(view["cards"]), 1)
        self.assertTrue(view["cards"][0]["interpretation"])
        game.advance(data, '{"topic":"general"}', rng)
        self.assertEqual(game.public(data), view)

    def test_story_leaves_room_for_the_next_sentence_and_finishes(self):
        game = GAMES["story"]
        data = game.start({"story_rounds": 2}, random.Random(2))
        self.assertFalse(game.accepts("今天的天气怎么样"))
        self.assertTrue(game.accepts("接：猫把钥匙吞了"))
        first = game.advance(data, "接：猫把钥匙吞了", random)
        self.assertTrue(first.story)
        self.assertFalse(first.finished)
        last = game.advance(data, "续：钥匙忽然唱起歌", random)
        self.assertTrue(last.finished)
        self.assertEqual(data["lines"][-1], "钥匙忽然唱起歌")

    def test_registered_games_and_aliases_allow_rotation(self):
        self.assertIsNone(game_key("猜拳"))
        self.assertEqual(game_key("三钱法"), "coin_cast")
        self.assertEqual(game_key("问卦"), "coin_cast")
        self.assertEqual(game_key("算命占卜"), "fortune")
        self.assertEqual(game_key("故事接龙"), "story")
        self.assertEqual(choose_game(["number", "fortune"], "number"), "fortune")

    def test_idiom_chain_enforces_exact_tail_membership_and_no_reuse(self):
        game = GAMES["idiom_chain"]
        data = {"chain": ["一心一意"], "rounds": 0}
        for word in ("", "心想事成", "意猫打鼓"):
            self.assertFalse(game.advance(data, word, random).finished)
        self.assertEqual(data, {"chain": ["一心一意"], "rounds": 0})
        game.advance(data, "「意气风发」", random.Random(2))
        self.assertEqual(data["chain"][1], "意气风发")
        self.assertEqual(data["chain"][2][0], "发")
        data = {"chain": ["心口如一", "一心一意", "意气风发", "发扬光大", "大快人心"], "rounds": 2}
        self.assertIn("已经接过", game.advance(data, "心口如一", random).facts)
        self.assertEqual(data["rounds"], 2)
        self.assertTrue(all(len(word) == 4 for word in WORDS))

    def test_picture_hints_guesses_and_reveal(self):
        game = GAMES["idiom_picture"]
        data = {"answer": "画蛇添足", "left": 5, "hints": 0, "revealed": False, "guesses": []}
        self.assertNotIn("answer", game.public(data))
        self.assertNotIn("画蛇添足", game.illustration_prompt(data))
        game.advance(data, "蛇", random)
        game.advance(data, "井底之蛙", random)
        game.advance(data, "井底之蛙", random)
        self.assertEqual(data["left"], 4)
        game.hint(data)
        self.assertIn("hint", game.public(data))
        self.assertNotIn("first", game.public(data))
        game.hint(data)
        self.assertEqual(game.public(data)["first"], "画")
        self.assertEqual(game.advance(data, "画蛇添足。", random).outcome, "user_won")
        self.assertEqual(game.public(data)["answer"], "画蛇添足")

    def test_ignored_invitation_is_silently_retired_until_return(self):
        state = PlayState()
        room = Room("scope", "origin", "number", "invite", 100, 200)
        state.rooms["scope"] = room
        self.assertEqual(state.expire(201), ["scope"])
        self.assertTrue(state.targets["origin"].ignored)
        state.touch(300, 100, "origin")
        self.assertFalse(state.targets["origin"].ignored)

    def test_game_state_can_resume_without_exposing_secret_as_status(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(folder)
            state = PlayState()
            room = Room("scope", "origin", "number", "playing", 100, 200, data={"answer": 17}, last_public="比12大")
            state.rooms["scope"] = room
            store.save(asdict(state))
            restored = store.load().rooms["scope"]
            self.assertEqual(restored.data["answer"], 17)
            self.assertNotIn("17", restored.last_public)

    def test_restored_game_never_displaces_another_active_room(self):
        state = PlayState()
        chess = Room("scope", "origin", "xiangqi", "paused", 100, 300)
        active = Room("scope", "origin", "number", "playing", 150, 300)
        state.retired_rooms[chess.uid] = chess
        state.rooms[active.scope] = active
        state.restore_available_rooms(GAMES, 200)
        self.assertIs(state.rooms[active.scope], active)
        self.assertIs(state.retired_rooms[chess.uid], chess)
        state.rooms.clear()
        state.restore_available_rooms(GAMES, 210)
        self.assertIs(state.rooms[chess.scope], chess)
        self.assertEqual(chess.phase, "paused")
        self.assertFalse(state.retired_rooms)

    def test_idle_room_pauses_then_expires_after_its_retention(self):
        state = PlayState()
        room = Room("scope", "origin", "number", "playing", 100, 200,
                    data={"answer": 17}, last_public="比12大", retention=1000)
        state.rooms["scope"] = room
        state.expire(201)
        self.assertEqual(room.phase, "paused")
        self.assertEqual(room.data["answer"], 17)
        self.assertEqual(room.expires, 1201)
        self.assertEqual(room.revision, 1)
        self.assertEqual(state.expire(1200), [])
        state.expire(1202)
        self.assertFalse(state.rooms)
        self.assertEqual(state.targets["origin"].last_room_id, room.uid)

    def test_bad_save_is_preserved_before_recovery(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(folder)
            original = '{"rooms":'
            store.path.write_text(original, encoding="utf-8")
            with self.assertRaises(ValueError):
                store.load()
            backups = list(Path(folder).glob("play.invalid-*.json"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_text(encoding="utf-8"), original)
