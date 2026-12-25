"""Multi-player party (co-op) tables: 2-4 friends share the solo human side.

Pure model tests plus real HTTP/worker tests against the aiohttp service.
PvP (test_multi.py) and solo (test_web.py) behaviour must stay unchanged.
"""

import asyncio
import copy
import importlib.util
import json
import sys
import time
import unittest
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_play_together.framework import (  # noqa: E402
    PVP_GAMES, committed_scene, model_game, pvp_turn_state,
)
from astrbot_plugin_play_together.games import GAMES  # noqa: E402
from astrbot_plugin_play_together.state import (  # noqa: E402
    PlayState, Room, Target, WebAccess, clean_seats, public_seats, seat_for_player,
)

AVAILABLE = all(importlib.util.find_spec(name) is not None for name in ("astrbot", "aiohttp"))
if AVAILABLE:
    import aiohttp  # noqa: E402
    import test_plugin as fixtures  # noqa: E402
    from astrbot_plugin_play_together.framework import ActionError  # noqa: E402


def seats(names=("阿青", "小白", "小禾", "阿远"), count=4):
    return [{"seat": index, "player_id": f"p{index}", "name": names[index]} for index in range(count)]


class PartyStateTests(unittest.TestCase):
    """Pure model: seat slots, records, finish/expire, scenes, legacy saves."""

    def test_four_seat_party_model_and_pvp_stays_two_seats(self):
        raw = seats()
        self.assertEqual(clean_seats(raw, 4), raw)
        self.assertEqual(clean_seats(raw), raw[:2])          # PvP default stays strict
        self.assertEqual(len(clean_seats(raw, 2)), 2)
        party = Room("s", "o", "number", "invite", 0, 0, mode="party", seats=raw)
        self.assertEqual(len(party.seats), 4)
        self.assertTrue(party.is_party and party.is_table and not party.is_pvp)
        self.assertEqual(party.seat_of("p3"), 3)
        self.assertTrue(party.is_member("p2"))
        self.assertFalse(party.is_member("p9"))
        self.assertEqual(party.ticket_id, party.uid)
        self.assertEqual(public_seats(party.seats, 4),
                         [{"seat": i, "name": n} for i, n in enumerate(("阿青", "小白", "小禾", "阿远"))])
        self.assertNotIn("player_id", json.dumps(party.public_seats(), ensure_ascii=False))
        # Corrupt PvP saves cannot smuggle a third/fourth seat into PvP logic.
        pvp = Room("s", "o", "gomoku", "invite", 0, 0, mode="pvp", seats=raw)
        self.assertEqual([item["seat"] for item in pvp.seats], [0, 1])
        self.assertIsNone(pvp.seat_of("p3"))
        # A party room trims 5+ seats; a corrupt/idle room never gains seats.
        five = raw + [{"seat": 4, "player_id": "p4", "name": "第五"}]
        self.assertEqual([item["seat"] for item in Room("s", "o", "gomoku", "invite", 0, 0,
                                                        mode="party", seats=five).seats], [0, 1, 2, 3])
        legacy = Room("s", "o", "gomoku", "playing", 0, 0)
        self.assertEqual((legacy.mode, legacy.seats, legacy.ticket), ("solo", [], ""))
        self.assertFalse(legacy.is_table)
        self.assertEqual(Room("s", "o", "gomoku", "invite", 0, 0, mode="weird").mode, "solo")

    def test_party_records_count_every_seat_with_the_same_solo_outcome(self):
        cases = {
            "user_won": "wins", "puzzle_win": "wins", "chain_complete": "wins",
            "bot_won": "losses", "puzzle_over": "losses", "adventure_loss": "losses",
            "draw": "draws",
            "story_finished": "completed", "adventure_end": "completed",
            "web_finished": "completed", "divination_finished": "completed", "tarot_finished": "completed",
        }
        for outcome, field in cases.items():
            with self.subTest(outcome=outcome):
                state = PlayState()
                target = state.targets.setdefault("origin", Target())
                room = Room("scope", "origin", "number", "ending", 1.0, 2.0,
                            mode="party", seats=seats(), outcome=outcome, player_id="p0")
                self.assertTrue(state.record_result(target, room))
                for index in range(4):
                    stats = target.game_records[f"p{index}"]["number"]
                    self.assertEqual(stats[field], 1, (outcome, index, stats))
                    self.assertEqual(stats["played"], 1)
                    # 0.32.0: flat party footprint mirrors the solo field for
                    # every seat; PvP-only counters are never written here.
                    self.assertEqual(stats["party_played"], 1)
                    self.assertEqual(stats[f"party_{field}"], 1)
                    self.assertFalse(any(key.startswith("pvp_") for key in stats))
                # One-shot: a repeated finish/record_result never double counts.
                self.assertFalse(state.record_result(target, room))
                self.assertFalse(state.record_result(target, room))
                for index in range(4):
                    self.assertEqual(target.game_records[f"p{index}"]["number"]["played"], 1)
                # Party never writes personal bests.
                state.finish(room, "结果", 5.0, GAMES)
                for index in range(4):
                    self.assertNotIn("number", target.game_bests.get(f"p{index}", {}))

    def test_party_stopped_unknown_and_corrupt_seats_count_nobody(self):
        for outcome in ("stopped", "", "something_else"):
            with self.subTest(outcome=outcome):
                state = PlayState()
                target = state.targets.setdefault("origin", Target())
                room = Room("scope", "origin", "gomoku", "ending", 1.0, 2.0,
                            mode="party", seats=seats(), outcome=outcome, player_id="p0")
                self.assertFalse(state.record_result(target, room))
                self.assertEqual(target.game_records, {})
                self.assertTrue(room.recorded)
        # A party room with no valid seat never falls back to the solo branch.
        state = PlayState()
        target = state.targets.setdefault("origin", Target())
        room = Room("scope", "origin", "gomoku", "ending", 1.0, 2.0, mode="party",
                    seats=[{"seat": 9, "player_id": "p9", "name": "坏"}],
                    outcome="user_won", player_id="p0")
        self.assertFalse(state.record_result(target, room))
        self.assertEqual(target.game_records, {})
        self.assertTrue(room.recorded)

    def test_finish_stores_party_previous_without_any_pvp_marker(self):
        state = PlayState()
        target = state.targets.setdefault("origin", Target())
        room = Room("scope", "origin", "gomoku", "ending", 1.0, 2.0, mode="party",
                    seats=seats(count=3), outcome="user_won", player_id="p0", ticket="ticket-party")
        state.finish(room, "好友队赢了。", 5.0, GAMES)
        last = target.last_room
        self.assertTrue(last["party"])
        self.assertFalse(last["pvp"])
        self.assertEqual(last["mode"], "party")
        self.assertEqual(last["ticket"], "ticket-party")
        self.assertEqual(last["seats"], seats(count=3))
        self.assertEqual(last["outcome"], "user_won")
        self.assertEqual(target.last_player, "p0")
        # PvP finish keeps its own shape (regression).
        state = PlayState()
        target = state.targets.setdefault("origin", Target())
        pvp_room = Room("scope", "origin", "gomoku", "ending", 1.0, 2.0, mode="pvp",
                        seats=seats(count=2), outcome="bot_won", player_id="p0", ticket="ticket-pvp")
        state.finish(pvp_room, "小白拿下了这局。", 5.0, GAMES)
        self.assertTrue(target.last_room["pvp"])
        self.assertFalse(target.last_room["party"])
        self.assertEqual(target.game_records["p0"]["gomoku"]["losses"], 1)
        self.assertEqual(target.game_records["p1"]["gomoku"]["wins"], 1)

    def test_expire_party_room_never_invents_a_winner_and_lobby_does_not_ignore_bot(self):
        state = PlayState()
        target = state.targets.setdefault("origin", Target())
        data = GAMES["gomoku"].start({}, __import__("random"))
        now = 1000.0
        room = Room("scope", "origin", "gomoku", "playing", now, now + 0.1,
                    player_id="p0", player_name="阿青", data=data, mode="party", seats=seats(),
                    ticket="ticket-exp", retention=50.0, outcome="")
        state.rooms["scope"] = room
        self.assertEqual(state.expire(now + 1.0, GAMES), ["scope"])
        self.assertEqual(room.phase, "paused")
        self.assertEqual(room.ai_due, 0)
        self.assertEqual(room.expires, now + 1.0 + 50.0)
        self.assertEqual(state.expire(now + 100.0, GAMES), ["scope"])
        self.assertNotIn("scope", state.rooms)
        last = target.last_room
        self.assertEqual(last["outcome"], "stopped")
        self.assertTrue(last["party"])
        self.assertFalse(last["pvp"])
        self.assertEqual(last["seats"], seats())
        # The board must not claim a winner after an idle stop.
        self.assertNotIn(last["view"].get("outcome"), {"user_won", "bot_won", "draw"})
        self.assertNotIn(last["view"].get("status"), {"user_won", "bot_won", "draw"})
        self.assertEqual(target.game_records, {})
        # A user-opened party lobby timing out does not "ignore" bot invites.
        state = PlayState()
        state.rooms["scope"] = Room("scope", "origin", "gomoku", "invite", 1.0, 1.5,
                                    mode="party", seats=seats(count=2), ticket="t")
        state.accesses["d"] = WebAccess("scope", "origin", "", "", 100.0, invitation="t", multi=True)
        self.assertEqual(state.expire(10.0, GAMES), ["scope"])
        self.assertNotIn("scope", state.rooms)
        self.assertFalse(state.targets.get("origin") and state.targets["origin"].ignored)
        self.assertTrue(state.accesses["d"].multi)

    def test_party_scene_reads_as_a_team_and_never_as_pvp_or_ai_roleplay(self):
        snap = {"game": "gomoku", "phase": "finished", "outcome": "user_won", "updated": 5.0,
                "party": True, "mode": "party", "pvp": False,
                "seats": seats(), "seat_names": ["阿青", "小白", "小禾", "阿远"],
                "view": {"pvp": False, "next": "human"}}
        scene = committed_scene(snap, GAMES)
        self.assertTrue(scene["party"])
        self.assertNotIn("pvp", scene)
        self.assertEqual(scene["seat_names"], ["阿青", "小白", "小禾", "阿远"])
        self.assertEqual(scene["player_roles"]["human"], "好友队（阿青、小白、小禾、阿远）")
        self.assertEqual(scene["result"], "好友队获胜")
        for outcome, expected in (("bot_won", "AI 伙伴获胜"), ("draw", "和棋"), ("stopped", "这局已收起"),
                                  ("puzzle_win", "好友队完成挑战"), ("puzzle_over", "挑战结束，未完成目标")):
            snap["outcome"] = outcome
            self.assertEqual(committed_scene(snap, GAMES)["result"], expected, outcome)
        text = json.dumps(scene, ensure_ascii=False)
        self.assertNotIn("席位 0", text)
        self.assertNotIn("AI伙伴获胜", text)
        # model_game strips the private seat ids / ticket before any LLM call.
        stripped = model_game({"game": "gomoku", "party": True, "ticket": "secret-ticket",
                               "seats": seats(), "view": {"pvp": False, "text": "ok"}})
        self.assertNotIn("ticket", stripped)
        self.assertNotIn("seats", stripped)
        self.assertNotIn("p0", json.dumps(stripped, ensure_ascii=False))
        self.assertTrue(stripped["party"])
        # PvP scenes keep their own seat-vs-seat wording.
        pvp_snap = {"game": "gomoku", "phase": "finished", "outcome": "user_won", "updated": 5.0,
                    "pvp": True, "mode": "pvp", "seats": seats(count=2), "winner_seat": 0}
        self.assertEqual(committed_scene(pvp_snap, GAMES)["result"], "阿青（席位 0）获胜")
        self.assertTrue(committed_scene(pvp_snap, GAMES)["pvp"])


@unittest.skipUnless(AVAILABLE, "Requires AstrBot SDK and aiohttp")
class PartyTableTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.fixture = fixtures.PluginTests()
        await self.fixture.asyncSetUp()
        self.plugin = self.fixture.plugin
        self.plugin.config.update(web_enabled=True, web_port=0, web_public_url="http://127.0.0.1:8765")
        await self.plugin.web.start()
        self.assertIsNotNone(self.plugin.web.site, self.plugin.web.error)
        port = self.plugin.web.site._server.sockets[0].getsockname()[1]
        self.base = f"http://127.0.0.1:{port}"
        self.plugin.web.base_url = self.base
        self.addAsyncCleanup(self.fixture.asyncTearDown)
        self.scope = "test:FriendMessage:person"
        self.origin = self.scope

    # -------------------------------------------------------------- helpers
    async def new_client(self):
        client = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True))
        self.addAsyncCleanup(client.close)
        return client

    async def new_lobby(self, game="gomoku", group="", user="person"):
        event = self.fixture.event(f"/play_party {game}".strip(), group=group, user=user)
        message = await self.plugin.room_link_party(event, game)
        token = message.split("/#", 1)[1].split()[0].strip()
        scope = self.plugin.runtime.event_scope(event)
        room = self.plugin.state.rooms[scope]
        return message, token, room

    async def login(self, client, token, client_id=None, expected=200):
        payload = {"token": token}
        if client_id is not None:
            payload["client"] = client_id
        async with client.post(self.base + "/api/session", json=payload) as response:
            data = await response.json()
            self.assertEqual(response.status, expected, data)
            if expected == 200:
                self.assertTrue(response.cookies["play_room"]["httponly"])
            return data

    async def raw_login(self, token, client_id=None, expected=200):
        async with aiohttp.ClientSession() as session:
            payload = {"token": token}
            if client_id is not None:
                payload["client"] = client_id
            async with session.post(self.base + "/api/session", json=payload) as response:
                data = await response.json()
                self.assertEqual(response.status, expected, data)
                return data

    async def state(self, client):
        async with client.get(self.base + "/api/state") as response:
            data = await response.json()
            self.assertEqual(response.status, 200, data)
            return data

    async def action(self, client, action, value="", *, expected=200, body=None):
        # The room worker can still be finishing the previous step for a few
        # milliseconds after a snapshot already shows the new turn ("busy" true).
        # A normal (expected 200) action therefore waits for the snapshot to
        # report idle and retries the short "我还在接上一步" window, exactly like
        # the UI (which disables buttons while busy).  Expected-error actions
        # are sent immediately, without any waiting: "AI is thinking / paused /
        # wrong seat" checks must hit that exact state.
        if body is None:
            for attempt in range(30):
                current = await self.state(client)
                if expected == 200 and current.get("busy"):
                    await asyncio.sleep(0.05)
                    continue
                room = current["room"] or current["previous"]
                body = {"action": action, "value": value, "id": uuid.uuid4().hex,
                        "room_id": room["id"] if room else None,
                        "revision": current["room"]["revision"] if current["room"] else None}
                data, status = await self._post_action(client, body)
                if (expected == 200 and status == 409
                        and "我还在接上一步" in data.get("error", "") and attempt < 29):
                    await asyncio.sleep(0.06)
                    continue
                self.assertEqual(status, expected, data)
                return data, body
            self.fail(f"action {action} never became idle")
        data, status = await self._post_action(client, body)
        self.assertEqual(status, expected, data)
        return data, body

    async def _post_action(self, client, body):
        async with client.post(self.base + "/api/action", json=body) as response:
            return await response.json(), response.status

    async def wait_for(self, client, predicate, timeout=6.0):
        """Wait until *predicate* holds on an idle snapshot (busy == false).

        Waiting for the new turn alone is not enough: the room worker may still
        be exiting the previous job (perform would answer "我还在接上一步").
        """
        end = time.monotonic() + timeout
        last = None
        while time.monotonic() < end:
            last = await self.state(client)
            if not last.get("busy") and predicate(last):
                return last
            await asyncio.sleep(0.05)
        self.fail("condition not met: " + json.dumps(last, ensure_ascii=False)[:400])

    async def open_party(self, game="gomoku", count=4, watcher=True):
        """Open a party lobby, seat the test browsers and (optionally) a watcher.

        A watcher only exists as the 5th opener, so when ``watcher`` is wanted
        the remaining seats up to four are filled with dummy browsers.  The
        returned c0..c3 include those fillers; ``count`` just says how many are
        the "active" test seats.
        """
        message, token, lobby = await self.new_lobby(game)
        total = 4 if watcher else count
        clients = [await self.new_client() for _ in range(total + (1 if watcher else 0))]
        states = []
        for index in range(total):
            states.append(await self.login(clients[index], token, f"party-browser-{index}-aaa"))
        watcher_client = watcher_state = None
        if watcher:
            watcher_client = clients[total]
            watcher_state = await self.login(watcher_client, token, f"party-watch-{total}-zzz")
        scope = self.plugin.runtime.event_scope(self.fixture.event(f"/play_party {game}", user="person"))
        self.seat_ids = [seat["player_id"] for seat in self.plugin.state.rooms[scope].seats]
        return {"message": message, "token": token, "lobby": lobby, "clients": clients[:total],
                "states": states[:count], "watcher": watcher_client, "watcher_state": watcher_state,
                "c0": clients[0], "c1": clients[1] if total > 1 else None,
                "c2": clients[2] if total > 2 else None, "c3": clients[3] if total > 3 else None,
                "watch": watcher_client}

    def room(self, scope=None):
        return self.plugin.state.rooms[scope or self.scope]

    def assert_error(self, data, fragment):
        self.assertIn(fragment, data.get("error", ""), data)

    def records(self):
        target = self.plugin.state.targets.get(self.origin)
        return target.game_records if target else {}

    def assert_count(self, field, expected, game="gomoku", count=4):
        records = self.records()
        for index in range(count):
            stats = records.get(self.seat_ids[index], {}).get(game)
            self.assertIsNotNone(stats, (index, records))
            self.assertEqual(stats[field], expected, (field, index, stats))
            self.assertEqual(stats["played"], sum(stats[k] for k in ("wins", "losses", "draws", "completed")))

    # --------------------------------------------------- shared ticket seats
    async def test_four_seats_fifth_spectator_reopen_and_shared_ticket_guard(self):
        message, token, lobby = await self.new_lobby("gomoku")
        self.assertEqual((lobby.mode, lobby.phase, lobby.game), ("party", "invite", "gomoku"))
        self.assertEqual(lobby.ticket, lobby.uid)
        shared = [a for a in self.plugin.state.accesses.values() if a.multi]
        self.assertEqual(len(shared), 1)
        self.assertEqual(shared[0].invitation, lobby.uid)
        self.assertEqual(shared[0].player_id, "")
        clients = [await self.new_client() for _ in range(6)]
        states = []
        for index in range(4):
            state = await self.login(clients[index], token, f"seat-browser-{index}-aaa")
            states.append(state)
            self.assertEqual(state["room"]["my_seat"], index)
            self.assertEqual(state["player"], f"玩家 {index + 1}")
            self.assertEqual(len(state["room"]["seats"]), index + 1)
            self.assertEqual(state["room"]["pvp"], False)
            self.assertEqual(state["room"]["party"], True)
            self.assertEqual(state["room"]["mode"], "party")
            self.assertFalse(state["room"]["spectator"])
            self.assertNotIn("my_turn", state["room"])
            self.assertNotIn("turn_seat", state["room"])
            self.assertEqual(state["occupied"], False)
            self.assertTrue(state["can_chat"])
            if index == 0:
                self.assertFalse(state["can_start"])  # one seat: cannot start yet
        self.assertEqual(states[3]["room"]["seats"],
                         [{"seat": 0, "name": "玩家 1"}, {"seat": 1, "name": "玩家 2"},
                          {"seat": 2, "name": "玩家 3"}, {"seat": 3, "name": "玩家 4"}])
        self.assertTrue(states[1]["can_start"] and states[3]["can_start"])
        # Reopening in the same browser (cookie or client id) never burns a seat.
        again = await self.login(clients[1], token, "seat-browser-1-aaa")
        self.assertEqual(again["room"]["my_seat"], 1)
        self.assertEqual(len(again["room"]["seats"]), 4)
        self.assertEqual(len(self.room().seats), 4)
        # The shared ticket stays reusable; the fifth and later openers watch.
        watcher = await self.login(clients[4], token, "watch-browser-5-www")
        self.assertTrue(watcher["room"]["spectator"])
        self.assertEqual(watcher["player"], "旁观者")
        self.assertIsNone(watcher["room"]["my_seat"])
        self.assertFalse(watcher["can_start"])
        self.assertFalse(watcher["can_chat"])
        self.assertFalse(watcher["can_voice"])
        self.assertFalse(watcher["occupied"])
        self.assertEqual(watcher["messages"], [])
        self.assertEqual(watcher["room"]["party"], True)
        self.assertEqual(len(watcher["room"]["seats"]), 4)
        sixth = await self.login(clients[5], token, "watch-browser-6-www")
        self.assertTrue(sixth["room"]["spectator"])
        self.assertEqual(len(self.room().seats), 4)
        # A watcher can never start / control the table.
        data, _ = await self.action(clients[4], "start", "gomoku", expected=403)
        self.assert_error(data, "先观战")
        data, _ = await self.action(clients[5], "chat", "旁观", expected=403)
        self.assert_error(data, "先观战")
        self.assertEqual(self.room().phase, "invite")
        # The shared ticket itself is never an acting identity.
        async with aiohttp.ClientSession() as raw:
            async with raw.get(self.base + "/api/state", cookies={"play_room": token}) as response:
                self.assertEqual(response.status, 403)
            body = {"action": "start", "value": "gomoku", "id": uuid.uuid4().hex,
                    "room_id": lobby.uid, "revision": self.room().revision}
            async with raw.post(self.base + "/api/action", json=body, cookies={"play_room": token}) as response:
                self.assertEqual(response.status, 403)
        self.assertEqual(self.room().phase, "invite")

    async def test_concurrent_same_browser_claims_one_seat_and_two_browsers_get_two(self):
        _, token, _lobby = await self.new_lobby("gomoku")
        results = await asyncio.gather(*[self.raw_login(token, "same-party-browser") for _ in range(6)])
        self.assertEqual(len(self.room().seats), 1)
        self.assertEqual(self.room().revision, 1)
        for result in results:
            self.assertEqual(result["room"]["my_seat"], 0)
            self.assertEqual(len(result["room"]["seats"]), 1)
        # More different browsers fill seats 1..3; a fifth becomes spectator.
        self.assertEqual((await self.raw_login(token, "party-browser-two"))["room"]["my_seat"], 1)
        self.assertEqual((await self.raw_login(token, "party-browser-three"))["room"]["my_seat"], 2)
        self.assertEqual((await self.raw_login(token, "party-browser-four"))["room"]["my_seat"], 3)
        again = await self.raw_login(token, "party-browser-two")
        self.assertEqual(again["room"]["my_seat"], 1)
        self.assertEqual(len(self.room().seats), 4)
        watcher = await self.raw_login(token, "party-browser-five")
        self.assertTrue(watcher["room"]["spectator"])
        self.assertEqual(len(self.room().seats), 4)
        # Two different browsers joining at the same moment get distinct seats.
        _, token2, _ = await self.new_lobby("gomoku", group="party-simultaneous")
        first, second = await asyncio.gather(
            self.raw_login(token2, "simultaneous-browser-one"),
            self.raw_login(token2, "simultaneous-browser-two"),
        )
        room = self.room("test:group:party-simultaneous")
        self.assertEqual(sorted(item["seat"] for item in room.seats), [0, 1])
        self.assertNotEqual(first["room"]["my_seat"], second["room"]["my_seat"])
        self.assertEqual(room.player_id, room.seats[0]["player_id"])

    async def test_lobby_one_seat_cannot_start_and_two_seats_start_by_any_seat(self):
        table = await self.open_party("gomoku", count=1, watcher=False)
        c0 = table["c0"]
        lobby = self.room()
        data, _ = await self.action(c0, "start", "gomoku", expected=409)
        self.assert_error(data, "还差一位朋友")
        for action in ("switch", "pause", "stop", "hint", "resume", "concede", "again"):
            data, _ = await self.action(c0, action, "xiangqi" if action == "switch" else "", expected=409)
            self.assertTrue(data.get("error"), action)
        self.assertEqual(self.room().uid, lobby.uid)
        self.assertEqual(self.room().phase, "invite")
        # Second friend joins; the seat may not switch games, but may start.
        c1 = table["clients"][1] if len(table["clients"]) > 1 else await self.new_client()
        if c1 is not table["c1"]:
            await self.login(c1, table["token"], "party-browser-second")
        self.assertIsNotNone(self.room().seat_of(self.room().seats[1]["player_id"]))
        before = self.room().uid
        started, _ = await self.action(c1, "start", "xiangqi", expected=409)
        self.assert_error(started, "玩法已经定")
        self.assertEqual(self.room().uid, before)
        started, _ = await self.action(c1, "start", "gomoku")
        await self.wait_for(c1, lambda s: s.get("room") and s["room"]["phase"] == "playing")
        room = started["room"]
        self.assertNotEqual(room["id"], lobby.uid)
        self.assertEqual(room["phase"], "playing")
        self.assertEqual(room["party"], True)
        self.assertFalse(room["pvp"])
        self.assertEqual(room["mode"], "party")
        self.assertEqual(room["my_seat"], 1)
        self.assertEqual(room["seats"], [{"seat": 0, "name": "玩家 1"}, {"seat": 1, "name": "玩家 2"}])
        self.assertEqual(room["view"]["next"], "human")
        self.assertNotIn("pvp", room["view"])
        self.assertNotIn("seat_names", room["view"])
        self.assertTrue(started["can_start"])
        self.assertFalse(started["occupied"])
        stored = self.room()
        self.assertEqual((stored.mode, stored.game), ("party", "gomoku"))
        self.assertEqual(stored.player_id, stored.seats[0]["player_id"])
        self.assertEqual(stored.player_name, "玩家 1")
        self.assertEqual(stored.ticket, lobby.ticket)
        self.assertNotIn("pvp", stored.data)
        self.assertNotIn("seat_names", stored.data)
        self.assertEqual(stored.revision, 1)
        target = self.plugin.state.targets.get(self.origin)
        self.assertTrue(target is None or not target.recent)
        # Mid-game join: the shared ticket still seats friends while <4 seats;
        # the re-send message says so, and only the 5th opener becomes a watcher.
        token = table["token"]
        relink = await self.plugin.room_link_party(self.fixture.event("再发一次共享链接"), "gomoku")
        self.assertIn("4 席未满", relink)
        self.assertIn("仍可入座", relink)
        third = await self.new_client()
        third_state = await self.login(third, token, "party-browser-third")
        self.assertEqual((third_state["room"]["phase"], third_state["room"]["my_seat"]), ("playing", 2))
        self.assertEqual(third_state["room"]["seats"][2]["name"], "玩家 3")
        fourth = await self.new_client()
        fourth_state = await self.login(fourth, token, "party-browser-fourth")
        self.assertEqual(fourth_state["room"]["my_seat"], 3)
        fifth = await self.new_client()
        fifth_state = await self.login(fifth, token, "party-browser-fifth")
        self.assertTrue(fifth_state["room"]["spectator"])
        relink_full = await self.plugin.room_link_party(self.fixture.event("再发一次共享链接"), "gomoku")
        self.assertIn("4 席已满", relink_full)
        self.assertIn("旁观席", relink_full)
        # Playing party: no start/switch/again replacement; lobby switch blocked.
        for action in ("again", "start", "switch"):
            data, _ = await self.action(c1, action, "number", expected=409)
            self.assert_error(data, "还在进行")
        self.assertEqual(len(self.plugin.state.rooms), 1)
        self.assertIs(self.room(), stored)

    # ------------------------------------------------------ AI + any member
    async def test_gomoku_party_ai_still_runs_and_any_member_can_act(self):
        table = await self.open_party("gomoku", count=4, watcher=True)
        c0, c1, c2, c3, watch = table["c0"], table["c1"], table["c2"], table["c3"], table["watch"]
        await self.action(c2, "start", "gomoku")
        self.assertTrue((await self.state(c3))["can_start"])
        self.assertTrue((await self.state(watch))["room"]["spectator"])

        # Seat 3 (not seat 0) makes the human move: accepted, AI gets scheduled.
        moved, _ = await self.action(c3, "move", json.dumps({"x": 7, "y": 7}))
        # Wait until the move worker has finished (busy == false) while the AI
        # companion is still thinking; the 409 checks below need that window.
        moved = await self.wait_for(c0, lambda s: s.get("room") and s["room"]["view"]["move_count"] == 1
                                    and s["room"]["view"]["next"] == "ai")
        self.assertEqual(moved["room"]["view"]["next"], "ai")
        self.assertEqual(moved["room"]["view"]["move_count"], 1)
        self.assertGreater(self.room().ai_due, 0)
        self.assertTrue(any(not task.done() for task in self.plugin.ai_tasks.values()))
        # While the companion is thinking no member may move/hint/concede.
        for client in (c0, c1, c2):
            data, _ = await self.action(client, "move", json.dumps({"x": 0, "y": 0}), expected=409)
            self.assert_error(data, "等伙伴应手")
        data, _ = await self.action(c0, "hint", expected=409)
        self.assert_error(data, "等伙伴应手")
        data, _ = await self.action(c1, "concede", expected=409)
        self.assert_error(data, "等伙伴应手")
        before = self.room().revision
        # Spectator / shared ticket / non-member cannot act at any point.
        data, _ = await self.action(watch, "move", json.dumps({"x": 0, "y": 0}), expected=403)
        self.assert_error(data, "先观战")

        # The AI really takes its turn (solo pipeline, model_voice off -> facts).
        after_ai = await self.wait_for(c0, lambda s: s.get("room") and s["room"]["view"]["move_count"] == 2
                                       and s["room"]["view"]["next"] == "human" and not s.get("busy"))
        self.assertEqual(after_ai["room"]["phase"], "playing")
        self.assertGreaterEqual(self.plugin.runtime.view.call_count, 1)
        self.assertTrue(self.plugin.views)  # solo-style view cache runs for party

        # Another member (seat 1) may act for the shared human side now.
        hinted, _ = await self.action(c1, "hint")
        self.assertTrue(hinted["room"]["last_reply"])
        self.assertEqual(hinted["room"]["view"]["move_count"], 2)  # hint never moves
        # Pause by one member, resume by another; paused blocks hint/concede/move.
        paused, _ = await self.action(c2, "pause")
        self.assertEqual(paused["room"]["phase"], "paused")
        self.assertTrue(paused["can_start"])
        data, _ = await self.action(c0, "move", json.dumps({"x": 8, "y": 7}), expected=409)
        self.assert_error(data, "先放着")
        for action in ("hint", "concede"):
            data, _ = await self.action(c0, action, expected=409)
            self.assert_error(data, "先放着")
        self.assertEqual(self.room().phase, "paused")
        resumed, _ = await self.action(c3, "resume")
        self.assertEqual(resumed["room"]["phase"], "playing")
        # Seat 0 acts next (any member can), then the AI answers again.
        acted, _ = await self.action(c0, "move", json.dumps({"x": 8, "y": 7}))
        self.assertEqual(acted["room"]["view"]["move_count"], 3)
        after_ai = await self.wait_for(c1, lambda s: s.get("room") and s["room"]["view"]["move_count"] == 4
                                       and s["room"]["view"]["next"] == "human" and not s.get("busy"))
        self.assertEqual(len(after_ai["room"]["seats"]), 4)
        # Concede by seat 2 (not seat 0): the whole team loses, solo semantics.
        done, _ = await self.action(c2, "concede")
        self.assertIsNone(done["room"])
        previous = done["previous"]
        self.assertEqual(previous["outcome"], "bot_won")
        self.assertTrue(previous["party"])
        self.assertFalse(previous["pvp"])
        self.assertEqual(previous["seats"], [{"seat": 0, "name": "玩家 1"}, {"seat": 1, "name": "玩家 2"},
                                             {"seat": 2, "name": "玩家 3"}, {"seat": 3, "name": "玩家 4"}])
        self.assertEqual(previous["my_seat"], 2)
        # No seat-vs-seat mirroring: every viewer sees the team's same outcome.
        for index, client in enumerate((c0, c1, c2, c3)):
            state = await self.state(client)
            self.assertEqual(state["previous"]["outcome"], "bot_won", index)
            self.assertEqual(state["previous"]["party"], True)
            self.assertFalse(state["previous"]["pvp"])
            self.assertEqual(state["previous"]["my_seat"], index)
            self.assertNotIn("winner_seat", state["previous"])
            self.assertTrue(state["can_start"])
            self.assertFalse(state["previous"].get("spectator"))
        watch_state = await self.state(watch)
        self.assertEqual(watch_state["previous"]["outcome"], "bot_won")
        self.assertIsNone(watch_state["previous"]["my_seat"])
        self.assertTrue(watch_state["previous"]["spectator"])
        self.assertFalse(watch_state["can_start"])
        # Each of the four seats got the same team result exactly once; no bests.
        self.assert_count("losses", 1, count=4)
        self.assert_count("wins", 0, count=4)
        target = self.plugin.state.targets[self.origin]
        for seat_id in self.seat_ids:
            self.assertNotIn("gomoku", target.game_bests.get(seat_id, {}))
        # Spectator / shared ticket / non-member are read-only afterwards too.
        for action in ("again", "start", "chat", "pause", "stop", "clear_records"):
            data, _ = await self.action(watch, action, "x" if action == "chat" else "", expected=403)
            self.assert_error(data, "先观战")

    async def test_pure_engine_number_any_member_guesses_and_team_records(self):
        table = await self.open_party("number", count=3, watcher=True)
        c0, c1, c2, watch = table["c0"], table["c1"], table["c2"], table["watch"]
        await self.action(c0, "start", "number")
        room = self.room()
        self.assertEqual((room.mode, room.game, room.phase), ("party", "number", "playing"))
        self.assertGreaterEqual(room.data["attempts"], 3)
        # A hint from another member works like solo (the AI does not move in number).
        hinted, _ = await self.action(c2, "hint")
        self.assertTrue(self.room().data["hinted"])
        self.assertIn("线索", hinted["room"]["last_reply"])
        # Seat 1 (not seat 0) guesses the hidden number: the whole team wins.
        answer = self.room().data["answer"]
        won, _ = await self.action(c1, "move", str(answer))
        previous = won["previous"]
        self.assertEqual(previous["outcome"], "user_won")
        self.assertTrue(previous["party"])
        self.assertFalse(previous["pvp"])
        self.assertEqual(previous["my_seat"], 1)
        self.assertEqual(len(previous["seats"]), 4)
        self.assert_count("wins", 1, game="number", count=4)
        target = self.plugin.state.targets[self.origin]
        for seat_id in self.seat_ids:
            self.assertEqual(target.game_records[seat_id]["number"], {"wins": 1, "losses": 0, "draws": 0,
                                                                    "completed": 0, "played": 1,
                                                                    "party_played": 1, "party_wins": 1,
                                                                    "party_losses": 0, "party_draws": 0,
                                                                    "party_completed": 0})
            self.assertNotIn("number", target.game_bests.get(seat_id, {}))
        self.assertNotIn("not-a-seat", target.game_records)
        # Spectator saw the result but has no record.
        watch_state = await self.state(watch)
        self.assertEqual(watch_state["previous"]["outcome"], "user_won")
        self.assertTrue(watch_state["previous"]["spectator"])
        self.assertEqual(watch_state["game_records"], {})
        self.assertFalse(watch_state["can_start"])
        # Any seat can rematch; same seats/game/ticket, fresh secret, records intact.
        old_ticket = previous["ticket"]
        again, _ = await self.action(c2, "again", "number")
        fresh = again["room"]
        self.assertEqual((fresh["party"], fresh["pvp"], fresh["phase"], fresh["game"]),
                         (True, False, "playing", "number"))
        self.assertEqual(fresh["seats"], previous["seats"])
        self.assertEqual(fresh["my_seat"], 2)
        self.assertNotEqual(fresh["id"], previous["id"])
        self.assertEqual(fresh["ticket"], old_ticket)
        fresh_data = self.room().data
        self.assertEqual((fresh_data["low"], fresh_data["high"], fresh_data["left"]),
                         (1, fresh_data["upper"], fresh_data["attempts"]))
        self.assertEqual(target.game_records[self.seat_ids[0]]["number"]["played"], 1)
        self.assertEqual(target.game_records[self.seat_ids[2]]["number"]["played"], 1)
        # Another seat's "again" prepared from the finished screen is idempotent.
        old_body = {"action": "again", "value": "number", "id": uuid.uuid4().hex,
                    "room_id": previous["id"], "revision": None}
        idem, _ = await self.action(c0, "again", "number", body=old_body)
        self.assertEqual(idem["room"]["id"], fresh["id"])
        self.assertEqual(len(self.plugin.state.rooms), 1)
        # Losing the second round (team concedes) counts losses for every seat.
        lost, _ = await self.action(c1, "concede")
        self.assertEqual(lost["previous"]["outcome"], "bot_won")
        for seat_id in self.seat_ids:
            self.assertEqual(target.game_records[seat_id]["number"],
                             {"wins": 1, "losses": 1, "draws": 0, "completed": 0, "played": 2,
                              "party_played": 2, "party_wins": 1, "party_losses": 1,
                              "party_draws": 0, "party_completed": 0})
            self.assertNotIn("number", target.game_bests.get(seat_id, {}))

    # ---------------------------------------------------- stop / expire / again
    async def test_stop_and_expire_party_no_fake_winner_no_records_and_again(self):
        table = await self.open_party("gomoku", count=2, watcher=True)
        c0, c1, watch = table["c0"], table["c1"], table["watch"]
        await self.action(c0, "start", "gomoku")
        old_ticket = self.room().ticket
        await self.action(c1, "move", json.dumps({"x": 7, "y": 7}))
        self.assertEqual(self.room().data["next"], "ai")
        # Stop while the AI is still thinking: cancels AI, no forfeit/winner.
        stopped, _ = await self.action(c1, "stop")
        previous = stopped["previous"]
        self.assertEqual(previous["outcome"], "stopped")
        self.assertTrue(previous["party"])
        self.assertNotIn(previous["view"].get("outcome"), {"user_won", "bot_won", "draw"})
        self.assertNotIn(previous["view"].get("status"), {"user_won", "bot_won", "draw"})
        self.assertNotIn("winner_seat", previous)
        self.assertEqual(self.plugin.state.targets.get(self.origin, Target()).game_records, {})
        self.assertEqual(self.plugin.ai_tasks, {})
        s0, s1 = await self.state(c0), await self.state(c1)
        self.assertEqual((s0["previous"]["outcome"], s1["previous"]["outcome"]), ("stopped", "stopped"))
        self.assertTrue(s0["can_start"] and s1["can_start"])
        watch_state = await self.state(watch)
        self.assertEqual(watch_state["previous"]["outcome"], "stopped")
        self.assertTrue(watch_state["previous"]["spectator"])
        self.assertFalse(watch_state["can_start"])

        # Any seat can rematch; the ticket lineage is kept.
        again, _ = await self.action(c0, "again", "gomoku")
        self.assertEqual(again["room"]["ticket"], old_ticket)
        self.assertEqual((again["room"]["party"], again["room"]["game"]), (True, "gomoku"))
        self.assertEqual(again["room"]["seats"], previous["seats"])
        self.assertEqual(len(self.room().seats), 4)
        # Idle expire: playing -> paused, seats kept, no records/winner, no crash.
        room = self.room()
        room.expires = time.time() - 1
        self.assertIn(self.origin, self.plugin.state.expire(time.time(), self.plugin.game_registry))
        self.assertEqual(self.room().phase, "paused")
        self.assertEqual(len(self.room().seats), 4)
        self.assertEqual(self.room().ai_due, 0)
        paused_state = await self.state(c0)
        self.assertEqual(paused_state["room"]["phase"], "paused")
        self.assertTrue(paused_state["can_start"])
        # Retention over: stopped, no invented winner, no counts.
        room.expires = time.time() - 1
        self.assertIn(self.origin, self.plugin.state.expire(time.time(), self.plugin.game_registry))
        self.assertNotIn(self.origin, self.plugin.state.rooms)
        target = self.plugin.state.targets[self.origin]
        self.assertEqual(target.last_room["outcome"], "stopped")
        self.assertTrue(target.last_room["party"])
        self.assertNotIn(target.last_room["view"].get("outcome"), {"user_won", "bot_won", "draw"})
        self.assertEqual(target.game_records, {})
        final_state = await self.state(c1)
        self.assertEqual(final_state["previous"]["outcome"], "stopped")
        self.assertNotIn("winner_seat", final_state["previous"])
        # A fresh /play_party after the end opens a NEW table with a new ticket.
        fresh_message, fresh_token, fresh_lobby = await self.new_lobby("gomoku")
        self.assertNotEqual(fresh_lobby.ticket, old_ticket)
        self.assertEqual(fresh_lobby.uid, fresh_lobby.ticket)
        self.assertEqual(fresh_lobby.mode, "party")
        self.assertEqual(fresh_lobby.seats, [])
        self.assertEqual((await self.state(c0))["room"], None)
        self.assertTrue((await self.state(c0))["occupied"])
        data = await self.raw_login(table["token"], expected=401)
        self.assertIn("多人", data["error"])

    # ------------------------------------------------------- chat & attribution
    async def test_party_chat_step_attribution_shared_context_and_previous(self):
        table = await self.open_party("gomoku", count=4, watcher=True)
        c0, c1, c2, c3, watch = table["c0"], table["c1"], table["c2"], table["c3"], table["watch"]
        await self.action(c0, "start", "gomoku")
        # Table chat by all four seats; every message carries its seat and name.
        texts = ["我是队友一", "我是队友二", "我是队友三", "我是队友四"]
        for index, client in enumerate((c0, c1, c2, c3)):
            data, _ = await self.action(client, "chat", texts[index])
            message = next(m for m in data["messages"] if m.get("text") == texts[index])
            self.assertEqual(message["seat"], index)
            self.assertEqual(message["name"], f"玩家 {index + 1}")
            self.assertEqual(message["role"], "human")
        self.assertEqual(self.plugin.runtime.generate.call_count, 4)
        latest = self.plugin.runtime.generate.call_args.args[2]
        chat_texts = [str(item.get("text", "")) for item in latest["recent_chat"]]
        # Seat 4's companion sees the whole table chat with speaker names, not
        # just its own (empty) half of history.
        for index in range(3):
            self.assertTrue(any(f"玩家 {index + 1}: {texts[index]}" in text for text in chat_texts), chat_texts)
        self.assertTrue(latest["play_scene"]["party"])
        self.assertNotIn("pvp", latest["play_scene"])
        self.assertIn("好友队", latest["player_roles"]["human"])
        self.assertEqual(latest["game"]["party"], True)
        self.assertFalse(latest["game"]["pvp"])
        # Both other seats and the watcher: shared table feed vs empty watcher feed.
        shared = await self.state(c1)
        self.assertTrue(all(any(m.get("text") == text for m in shared["messages"]) for text in texts))
        self.assertEqual((await self.state(watch))["messages"], [])
        self.assertFalse((await self.state(watch))["can_chat"])
        data, _ = await self.action(watch, "chat", "旁观者想说话", expected=403)
        self.assert_error(data, "先观战")

        # Step records are attributed to the acting seat; party keeps solo-like
        # AI narration (role ai, not the PvP "system" narration).
        await self.action(c3, "move", json.dumps({"x": 7, "y": 7}))
        after_ai = await self.wait_for(c0, lambda s: s.get("room") and s["room"]["view"]["move_count"] == 2
                                       and s["room"]["view"]["next"] == "human")
        steps = [m for m in after_ai["messages"] if m.get("kind") == "game"]
        human_steps = [m for m in steps if m.get("role") == "human"]
        self.assertEqual((human_steps[-1]["seat"], human_steps[-1]["name"]), (3, "玩家 4"))
        self.assertTrue(any(m.get("role") == "ai" for m in steps))
        self.assertFalse(any(m.get("role") == "system" for m in steps))

        # Finish: previous is visible to every seat and the watcher with the same
        # outcome; the transcript keeps attribution; post-finish chat merges.
        done, _ = await self.action(c2, "concede")
        previous = done["previous"]
        self.assertEqual(previous["outcome"], "bot_won")
        self.assertTrue(previous["party"])
        for index, client in enumerate((c0, c1, c2, c3)):
            state = await self.state(client)
            self.assertEqual(state["previous"]["outcome"], "bot_won", index)
            self.assertEqual(state["previous"]["my_seat"], index)
            self.assertTrue(state["can_chat"])
            self.assertTrue(state["can_dialogue"])
            self.assertTrue(state["can_voice"])
            self.assertEqual(state["previous"]["seats"], previous["seats"])
        watcher_state = await self.state(watch)
        self.assertEqual(watcher_state["previous"]["outcome"], "bot_won")
        self.assertIsNone(watcher_state["previous"]["my_seat"])
        self.assertTrue(watcher_state["previous"]["spectator"])
        self.assertFalse(watcher_state["can_voice"])
        self.assertFalse(watcher_state["can_dialogue"])
        after, _ = await self.action(c1, "chat", "下局继续")
        after_messages = after["messages"]
        self.assertTrue(any(m.get("text") == "下局继续" and m.get("seat") == 1 for m in after_messages))
        self.assertTrue(any(m.get("text") == texts[3] and m.get("seat") == 3 for m in after_messages))
        after_data = self.plugin.runtime.generate.call_args.args[2]
        after_chat = [str(item.get("text", "")) for item in after_data["recent_chat"]]
        self.assertTrue(any("玩家 1: 我是队友一" in text for text in after_chat), after_chat)
        self.assertTrue(any("玩家 4: 我是队友四" in text for text in after_chat), after_chat)
        self.assertEqual((await self.state(watch))["messages"], [])
        self.assertEqual(self.plugin.state.targets[self.origin].game_records[self.seat_ids[0]]["gomoku"]["losses"], 1)

    async def test_old_ticket_old_spectator_and_old_seats_cannot_see_a_new_party_table(self):
        table = await self.open_party("gomoku", count=2, watcher=True)
        c0, c1, watch = table["c0"], table["c1"], table["watch"]
        await self.action(c0, "start", "gomoku")
        stopped, _ = await self.action(c0, "stop")
        old_previous = stopped["previous"]
        old_ticket = old_previous["ticket"]
        # Old spectator sees its own stopped table while no new table exists.
        watcher_state = await self.state(watch)
        self.assertEqual(watcher_state["previous"]["id"], old_previous["id"])
        # A new table in the same chat: new ticket, new lobby.
        _, token2, lobby2 = await self.new_lobby("gomoku")
        self.assertNotEqual(lobby2.ticket, old_ticket)
        # Old shared ticket cannot join the new table.
        data = await self.raw_login(table["token"], expected=401)
        self.assertIn("多人", data["error"])
        # Old spectator/old seats cannot see or act on the new lobby; they still
        # only see their own old result (same ticket), never the new table.
        for client in (watch, c0, c1):
            state = await self.state(client)
            self.assertIsNone(state["room"])
            self.assertTrue(state["occupied"])
            self.assertFalse(state["can_start"], state["player"])
            self.assertFalse(state["can_chat"])
            self.assertEqual(state["previous"]["id"], old_previous["id"])
        for action in ("start", "pause", "stop", "chat", "clear_records"):
            data, _ = await self.action(watch, action, "x" if action == "chat" else "", expected=403)
            self.assert_error(data, "先观战")
        for action in ("start", "pause", "stop", "chat", "concede", "hint"):
            data, _ = await self.action(c0, action, "x" if action == "chat" else "", expected=403)
            self.assertTrue(data.get("error"), action)
        self.assertEqual(self.room().phase, "invite")
        self.assertEqual(self.room().seats, [])
        # New seats finish a new table; old participants must not see its result.
        n0, n1 = await self.new_client(), await self.new_client()
        await self.login(n0, token2, "new-party-browser-one")
        await self.login(n1, token2, "new-party-browser-two")
        await self.action(n0, "start", "gomoku")
        await self.action(n1, "concede")
        new_previous = (await self.state(n1))["previous"]
        self.assertEqual(new_previous["outcome"], "bot_won")
        self.assertEqual(new_previous["ticket"], lobby2.ticket)
        self.assertNotEqual(new_previous["ticket"], old_previous["ticket"])
        for client in (watch, c0, c1):
            state = await self.state(client)
            self.assertIsNone(state["room"])
            self.assertIsNone(state["previous"])
        # Old seats' old result was overwritten as the conversation's latest
        # previous (it now belongs to the new lineup/ticket) => no leak.
        watcher_state = await self.state(watch)
        self.assertIsNone(watcher_state["previous"])
        # A stale "again" carrying the old previous id from an old seat is refused.
        old_body = {"action": "again", "value": "gomoku", "id": uuid.uuid4().hex,
                    "room_id": old_previous["id"], "revision": None}
        data, _ = await self.action(c0, "again", "gomoku", body=old_body, expected=409)
        self.assertTrue(data.get("error"))

    async def test_party_accepts_new_pvp_games_and_pvp_list_has_eleven(self):
        expected_pvp = {"gomoku", "xiangqi", "connect_four", "reversi", "jungle_chess",
                        "number_bomb", "memory_duel", "dots_boxes", "checkers", "ultimate_ttt", "nine_morris"}
        self.assertTrue(expected_pvp.issubset(set(self.plugin.pvp_games())), self.plugin.pvp_games())
        self.assertEqual(len(self.plugin.pvp_games()), 11)
        # Every PvP-facing message is dynamic: 10 names, never the old nine.
        with self.assertRaises(ActionError) as ctx:
            await self.plugin.room_link_multi(self.fixture.event("/play_multi 不存在"), "不存在")
        message = str(ctx.exception)
        for name in ("五子棋", "中国象棋", "四子棋", "黑白棋", "斗兽棋", "数字炸弹", "记忆对决", "点格棋", "西洋跳棋", "终极井字棋", "九子棋"):
            self.assertIn(name, message)
        for game, name in (("number_bomb", "数字炸弹"), ("memory_duel", "记忆对决"),
                           ("dots_boxes", "点格棋"), ("checkers", "西洋跳棋"), ("ultimate_ttt", "终极井字棋"), ("nine_morris", "九子棋")):
            with self.subTest(game=game):
                message, token, lobby = await self.new_lobby(name)
                self.assertEqual((lobby.mode, lobby.game, lobby.phase), ("party", game, "invite"))
                self.assertIn(name, message)
                c0, c1 = await self.new_client(), await self.new_client()
                await self.login(c0, token, f"new-game-seat0-{game}")
                await self.login(c1, token, f"new-game-seat1-{game}")
                started, _ = await self.action(c0, "start", name)
                room = started["room"]
                self.assertEqual((room["party"], room["pvp"], room["phase"], room["game"]),
                                 (True, False, "playing", game))
                self.assertEqual(len(room["seats"]), 2)
                self.assertEqual(len(self.room().seats), 2)
                self.assertNotIn("pvp", self.room().data)
                stopped, _ = await self.action(c1, "stop")
                self.assertEqual(stopped["previous"]["outcome"], "stopped")
                self.assertTrue(stopped["previous"]["party"])
                self.assertNotIn("winner_seat", stopped["previous"])

    # ---------------------------------------------- command / tool / lobby rules
    async def test_play_party_command_tool_and_cross_mode_guards(self):
        event = self.fixture.event("/play_party")
        with self.assertRaises(ActionError) as ctx:
            await self.plugin.room_link_party(event)
        text = str(ctx.exception)
        for fragment in ("多人同乐", "猜数字", "五子棋", "故事接龙", "用法"):
            self.assertIn(fragment, text, fragment)
        results = [result async for result in self.plugin.play_party(self.fixture.event("/play_party"), "")]
        self.assertTrue(results)
        with self.assertRaises(ActionError) as ctx:
            await self.plugin.room_link_party(self.fixture.event("/play_party"), "不存在的玩法")
        self.assertIn("多人同乐可以选", str(ctx.exception))
        self.assertEqual(self.plugin.state.rooms, {})

        message = await self.plugin.room_link_party(self.fixture.event("/play_party 五子棋"), "五子棋")
        self.assertIn("多人同乐", message)
        self.assertIn("好友协作", message)
        self.assertIn("前 4 位", message)
        url = message.split("/#", 1)[1].split()[0].strip()
        lobby = self.room()
        self.assertEqual((lobby.mode, lobby.phase, lobby.game), ("party", "invite", "gomoku"))
        self.assertEqual((lobby.seats, lobby.player_id, lobby.player_name), ([], "", ""))
        access = next(a for a in self.plugin.state.accesses.values()
                      if a.multi and a.invitation == lobby.uid)
        self.assertEqual((access.game, access.player_id), ("gomoku", ""))
        # Same game re-sent: reuses the table, extra shared ticket, renewed lobby window.
        lobby.expires = time.time() + 2
        tool_reply = await self.plugin.model_turn(self.fixture.event("大家一起玩五子棋"), "party", "五子棋")
        self.assertIn("还开着", tool_reply)
        self.assertIn("/#", tool_reply)
        self.assertEqual(len(self.plugin.state.rooms), 1)
        self.assertEqual(self.room().uid, lobby.uid)
        self.assertGreater(self.room().expires, time.time() + 120)
        tickets = [a for a in self.plugin.state.accesses.values() if a.multi and a.invitation == lobby.ticket]
        self.assertEqual(len(tickets), 2)
        self.assertTrue(all(not a.player_id for a in tickets))
        # Other modes are refused while a party table is open.
        with self.assertRaises(ActionError) as ctx:
            await self.plugin.room_link(self.fixture.event("/play"))
        self.assertIn("多人同乐", str(ctx.exception))
        with self.assertRaises(ActionError) as ctx:
            await self.plugin.room_link_multi(self.fixture.event("/play_multi"), "gomoku")
        self.assertIn("多人同乐", str(ctx.exception))
        tool_bad = await self.plugin.model_turn(self.fixture.event("开一个不存在的玩法"), "party", "不存在的玩法")
        self.assertIn("多人同乐可以选", tool_bad)
        tool_existing = await self.plugin.model_turn(self.fixture.event("大家一起玩"), "party", "")
        self.assertIn("/#", tool_existing)
        self.assertIn("party", self.plugin.model_turn.__doc__ or "")

        # Different game in an invite lobby replaces the lobby with a NEW ticket.
        old_uid, old_ticket = self.room().uid, self.room().ticket
        old_token = url
        switched = await self.plugin.room_link_party(self.fixture.event("换成猜数字一起玩"), "猜数字")
        self.assertIn("多人同乐", switched)
        self.assertIn("猜数字", switched)
        self.assertEqual(self.room().game, "number")
        self.assertNotEqual(self.room().uid, old_uid)
        self.assertNotEqual(self.room().ticket, old_ticket)
        self.assertEqual(self.room().seats, [])
        self.assertEqual(self.room().phase, "invite")
        self.assertFalse(self.plugin.state.targets.get(self.origin) and self.plugin.state.targets[self.origin].ignored)
        data = await self.raw_login(old_token, expected=401)
        self.assertIn("多人", data["error"])

        # Once the party is playing, a different-game /play_party is refused and
        # nothing about the active room changes.
        c0, c1 = await self.new_client(), await self.new_client()
        token = switched.split("/#", 1)[1].split()[0].strip()
        await self.login(c0, token, "guard-browser-one")
        await self.login(c1, token, "guard-browser-two")
        await self.action(c0, "start", "number")
        active = self.room()
        before = (active.uid, active.game, active.expires, copy.deepcopy(active.seats))
        with self.assertRaises(ActionError) as ctx:
            await self.plugin.room_link_party(self.fixture.event("/play_party 五子棋"), "五子棋")
        self.assertIn("还在进行", str(ctx.exception))
        self.assertEqual((self.room().uid, self.room().game, self.room().expires, self.room().seats), before)

        # A solo or PvP room blocks /play_party, and /play_multi still works with PvP.
        self.plugin.state.rooms.clear()
        self.plugin.create_room(self.origin, self.origin, "number", "person", "person")
        self.assertEqual(self.room().mode, "solo")
        with self.assertRaises(ActionError) as ctx:
            await self.plugin.room_link_party(self.fixture.event("/play_party"), "gomoku")
        self.assertIn("不能同时", str(ctx.exception))
        self.plugin.state.rooms.clear()
        await self.plugin.room_link_multi(self.fixture.event("/play_multi"), "gomoku")
        with self.assertRaises(ActionError) as ctx:
            await self.plugin.room_link_party(self.fixture.event("/play_party"), "gomoku")
        self.assertIn("多人大桌", str(ctx.exception))
        self.assertEqual(self.room().mode, "pvp")

        # A fresh chat can open a party table through the model tool.
        other = self.fixture.event("大家一起玩猜数字", group="party-fresh")
        reply = await self.plugin.model_turn(other, "party", "猜数字")
        self.assertIn("多人同乐", reply)
        self.assertIn("/#", reply)
        fresh = self.plugin.state.rooms["test:group:party-fresh"]
        self.assertEqual((fresh.mode, fresh.phase, fresh.game), ("party", "invite", "number"))

    # ------------------------------------------ persistence, voice, permissions
    async def test_party_state_roundtrips_legacy_saves_and_voice_permissions(self):
        table = await self.open_party("gomoku", count=3, watcher=True)
        c0, c1, c2, watch = table["c0"], table["c1"], table["c2"], table["watch"]
        await self.action(c0, "start", "gomoku")
        await self.action(c2, "move", json.dumps({"x": 7, "y": 7}))
        await self.wait_for(c0, lambda s: s.get("room") and s["room"]["view"]["move_count"] == 2)

        # Voice flags: every party member can talk; watchers cannot.
        for client in (c0, c1, c2):
            state = await self.state(client)
            self.assertTrue(state["can_voice"], state["player"])
            self.assertTrue(state["can_dialogue"])
        watch_state = await self.state(watch)
        self.assertFalse(watch_state["can_voice"])
        self.assertFalse(watch_state["can_dialogue"])
        # Voice access control: seat members pass, watcher/shared ticket/non-member fail.
        party_state = self.plugin.state
        member_access = next(a for a in party_state.accesses.values()
                             if a.player_id == self.seat_ids[2] and not a.multi and not a.spectator)
        watcher_access = next(a for a in party_state.accesses.values() if a.spectator)
        ticket_access = next(a for a in party_state.accesses.values() if a.multi)
        self.plugin.web.voice.check_player(member_access, False)     # seat 3 in-game mic: allowed
        self.plugin.web.voice.check_player(member_access, True)      # standalone voice: allowed
        for forbidden in (watcher_access, ticket_access):
            with self.assertRaises(ActionError):
                self.plugin.web.voice.check_player(forbidden, False)
        stranger_url = self.plugin.web.issue(self.origin, self.origin, "stranger", "路人")
        _, stranger = self.plugin.web.access(stranger_url.rsplit("/#", 1)[1])
        with self.assertRaises(ActionError):
            self.plugin.web.voice.check_player(stranger, False)
        # A non-member personal access cannot see or act on the live party table.
        stranger_client = await self.new_client()
        stranger_state = await self.login(stranger_client, stranger_url.rsplit("/#", 1)[1])
        self.assertIsNone(stranger_state["room"])
        self.assertIsNone(stranger_state["previous"])
        self.assertTrue(stranger_state["occupied"])
        self.assertFalse(stranger_state["can_start"])
        self.assertFalse(stranger_state["can_chat"])
        data, _ = await self.action(stranger_client, "move", json.dumps({"x": 0, "y": 0}), expected=403)
        self.assert_error(data, "先观战")

        # Persistence round trip: four-seat party room + access flags survive.
        await self.plugin.persist()
        saved = json.loads(self.plugin.store.path.read_text(encoding="utf-8"))
        room_data = saved["rooms"][self.origin]
        self.assertEqual((room_data["mode"], room_data["game"]), ("party", "gomoku"))
        self.assertEqual(room_data["seats"], self.room().seats)
        self.assertEqual(room_data["ticket"], table["lobby"].ticket)
        self.assertNotIn("pvp", room_data["data"])
        reloaded = PlayState.from_dict(saved)
        loaded = reloaded.rooms[self.origin]
        self.assertEqual((loaded.mode, loaded.seats, loaded.ticket),
                         ("party", self.room().seats, table["lobby"].ticket))
        self.assertEqual(len(loaded.seats), 4)
        self.plugin.state = reloaded
        for index, client in enumerate((c0, c1, c2)):
            state = await self.state(client)
            self.assertEqual(state["room"]["my_seat"], index)
            self.assertEqual(state["room"]["party"], True)
        self.assertTrue((await self.state(watch))["room"]["spectator"])
        # The game keeps working after the reload (seat 1 moves once AI is done).
        await self.wait_for(c0, lambda s: s.get("room") and s["room"]["view"]["next"] == "human")
        moved, _ = await self.action(c1, "move", json.dumps({"x": 9, "y": 9}))
        self.assertEqual(moved["room"]["view"]["move_count"], 3)

        # Legacy save (new keys stripped) loads as solo with flags off, 5+ seats trimmed.
        legacy = copy.deepcopy(saved)
        for key in ("mode", "seats", "ticket"):
            legacy["rooms"][self.origin].pop(key, None)
        for access in legacy["accesses"].values():
            access.pop("multi", None)
            access.pop("spectator", None)
        old = PlayState.from_dict(legacy)
        self.assertEqual(old.rooms[self.origin].mode, "solo")
        self.assertEqual(old.rooms[self.origin].seats, [])
        self.assertFalse(any(a.multi or a.spectator for a in old.accesses.values()))
        legacy["rooms"][self.origin]["mode"] = "party"
        legacy["rooms"][self.origin]["seats"] = seats(count=4) + [{"seat": 4, "player_id": "p4", "name": "第五"}]
        trimmed = PlayState.from_dict(legacy).rooms[self.origin]
        self.assertEqual([item["seat"] for item in trimmed.seats], [0, 1, 2, 3])


if __name__ == "__main__":
    unittest.main()
