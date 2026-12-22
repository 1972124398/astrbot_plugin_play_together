"""Multi-player PvP tables: shared link joins, seats, turns, records, rematch.

Real HTTP requests against the aiohttp service and the actual room worker for
the end-to-end cases, plus pure state tests for the persisted model.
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

from astrbot_plugin_play_together.framework import PVP_GAMES, pvp_turn_state  # noqa: E402
from astrbot_plugin_play_together.games import GAMES  # noqa: E402
from astrbot_plugin_play_together.state import (  # noqa: E402
    MULTI_RECORD_FIELDS, PlayState, Room, Target, WebAccess, clean_seats, public_seats, seat_for_player,
)

AVAILABLE = all(importlib.util.find_spec(name) is not None for name in ("astrbot", "aiohttp"))
if AVAILABLE:
    import aiohttp  # noqa: E402
    import test_plugin as fixtures  # noqa: E402
    from astrbot_plugin_play_together.framework import ActionError  # noqa: E402


def seats(names=("阿青", "小白"), owners=("p0", "p1")):
    return [{"seat": 0, "player_id": owners[0], "name": names[0]},
            {"seat": 1, "player_id": owners[1], "name": names[1]}]


class PvpStateTests(unittest.TestCase):
    """Pure model tests: records, legacy saves, seat sanitising, expiry."""

    def test_room_and_access_new_fields_default_for_legacy_saves(self):
        room = Room("scope", "origin", "gomoku", "playing", 1.0, 2.0)
        self.assertEqual((room.mode, room.seats, room.ticket), ("solo", [], ""))
        self.assertFalse(room.is_pvp)
        access = WebAccess("scope", "origin", "p0", "甲", 9.0)
        self.assertFalse(access.multi)
        self.assertFalse(access.spectator)
        # A save written before 0.30.0 has neither the new Room nor WebAccess keys.
        state = PlayState.from_dict({
            "rooms": {"scope": {"scope": "scope", "origin": "origin", "game": "gomoku",
                                "phase": "playing", "updated": 1.0, "expires": 2.0,
                                "player_id": "p0", "player_name": "甲", "data": {}}},
            "accesses": {"digest": {"scope": "scope", "origin": "origin", "player_id": "p0",
                                    "player_name": "甲", "expires": 99.0}},
        })
        loaded = state.rooms["scope"]
        self.assertEqual((loaded.mode, loaded.seats, loaded.ticket), ("solo", [], ""))
        self.assertFalse(state.accesses["digest"].multi)
        self.assertFalse(state.accesses["digest"].spectator)

    def test_pvp_record_result_counts_both_seats_once_with_mirrored_outcomes(self):
        for outcome, expected in (
            ("user_won", ((1, 0, 0), (0, 1, 0))),
            ("bot_won", ((0, 1, 0), (1, 0, 0))),
            ("draw", ((0, 0, 1), (0, 0, 1))),
        ):
            with self.subTest(outcome=outcome):
                state = PlayState()
                target = state.targets.setdefault("origin", Target())
                room = Room("scope", "origin", "gomoku", "ending", 1.0, 2.0,
                            mode="pvp", seats=seats(), outcome=outcome, player_id="p0")
                self.assertTrue(state.record_result(target, room))
                pvp_fields = {"user_won": ("pvp_wins", "pvp_losses"),
                              "bot_won": ("pvp_losses", "pvp_wins"),
                              "draw": ("pvp_draws", "pvp_draws")}[outcome]
                for (owner, expect), pvp_field in zip(zip(("p0", "p1"), expected), pvp_fields):
                    stats = target.game_records[owner]["gomoku"]
                    self.assertEqual((stats["wins"], stats["losses"], stats["draws"]), expect)
                    self.assertEqual(stats["played"], 1)
                    # 0.32.0: the flat PvP footprint mirrors the per-seat result,
                    # is parallel to the totals and never counts "completed".
                    self.assertEqual(stats["pvp_played"], 1)
                    self.assertEqual(stats[pvp_field], 1)
                    self.assertNotIn("pvp_completed", stats)
                    self.assertFalse(any(key.startswith("party_") for key in stats))
                # Same finished room again: the recorded flag stops double counting.
                self.assertFalse(state.record_result(target, room))
                for owner in ("p0", "p1"):
                    self.assertEqual(target.game_records[owner]["gomoku"]["played"], 1)
                # PvP never records personal bests.
                state.finish(room, "结果", 5.0, GAMES)
                self.assertNotIn("gomoku", target.game_bests.get("p0", {}))
                self.assertNotIn("gomoku", target.game_bests.get("p1", {}))

    def test_pvp_stopped_or_unknown_outcome_counts_nobody(self):
        for outcome in ("stopped", "", "something_else"):
            with self.subTest(outcome=outcome):
                state = PlayState()
                target = state.targets.setdefault("origin", Target())
                room = Room("scope", "origin", "gomoku", "ending", 1.0, 2.0,
                            mode="pvp", seats=seats(), outcome=outcome, player_id="p0")
                self.assertFalse(state.record_result(target, room))
                self.assertEqual(target.game_records, {})
                self.assertTrue(room.recorded)

    def test_pvp_record_result_survives_corrupt_seats_without_counting_solo_branch(self):
        state = PlayState()
        target = state.targets.setdefault("origin", Target())
        # Only a valid seat 1 survives; it must still be counted from its own perspective.
        room = Room("scope", "origin", "gomoku", "ending", 1.0, 2.0, mode="pvp",
                    seats=[{"seat": 0, "player_id": "", "name": "坏"},
                           {"seat": 1, "player_id": "p1", "name": "小白"}],
                    outcome="bot_won", player_id="p0")
        self.assertTrue(state.record_result(target, room))
        self.assertNotIn("p0", target.game_records)
        self.assertEqual(target.game_records["p1"]["gomoku"]["wins"], 1)
        self.assertEqual(target.game_records["p1"]["gomoku"]["losses"], 0)

    def test_solo_record_result_is_unchanged_and_records_bests(self):
        state = PlayState()
        target = state.targets.setdefault("origin", Target())
        room = Room("scope", "origin", "gomoku", "ending", 1.0, 2.0, outcome="user_won", player_id="solo")
        room.data = {"board": [[0] * 15 for _ in range(15)], "next": "finished", "moves": [], "winning": []}
        self.assertTrue(state.record_result(target, room))
        self.assertEqual(target.game_records["solo"]["gomoku"]["wins"], 1)
        self.assertFalse(state.record_result(target, room))
        self.assertEqual(target.game_records["solo"]["gomoku"]["played"], 1)
        # Solo finishes never grow any multi-player footprint counters.
        for key in MULTI_RECORD_FIELDS:
            self.assertNotIn(key, target.game_records["solo"]["gomoku"])

    def test_clean_seats_rejects_bad_shapes_and_duplicate_players(self):
        raw = [{"seat": 0, "player_id": "p0", "name": "  阿青  "},
               {"seat": 0, "player_id": "p9", "name": "重复座位"},
               {"seat": 1, "player_id": "p0", "name": "同一个人"},
               {"seat": 1, "player_id": "p1", "name": 7},
               {"seat": 2, "player_id": "p2", "name": "越界"},
               "not-a-seat", None,
               {"seat": True, "player_id": "p3", "name": "布尔"}]
        cleaned = clean_seats(raw)
        self.assertEqual(cleaned, [{"seat": 0, "player_id": "p0", "name": "阿青"},
                                   {"seat": 1, "player_id": "p1", "name": "玩家 2"}])
        self.assertEqual(public_seats(cleaned), [{"seat": 0, "name": "阿青"}, {"seat": 1, "name": "玩家 2"}])
        self.assertEqual(seat_for_player(cleaned, "p1"), 1)
        self.assertIsNone(seat_for_player(cleaned, "p9"))
        self.assertEqual(clean_seats("corrupt"), [])
        self.assertEqual(clean_seats(None), [])
        room = Room("s", "o", "gomoku", "invite", 0, 0, mode="pvp", seats="corrupt")
        self.assertEqual(room.seats, [])
        self.assertEqual(Room("s", "o", "gomoku", "invite", 0, 0, mode="weird").mode, "solo")
        self.assertFalse(WebAccess("s", "o", "p", "n", 9, multi="yes").multi)

    def test_finish_stores_pvp_seats_top_level_and_previous_is_shared(self):
        state = PlayState()
        target = state.targets.setdefault("origin", Target())
        room = Room("scope", "origin", "gomoku", "ending", 1.0, 2.0, mode="pvp", seats=seats(),
                    outcome="user_won", player_id="p0", ticket="ticket-1")
        state.finish(room, "阿青拿下了这局。", 5.0, GAMES)
        last = target.last_room
        self.assertTrue(last["pvp"])
        self.assertEqual(last["mode"], "pvp")
        self.assertEqual(last["ticket"], "ticket-1")
        self.assertEqual(last["seats"], seats())
        self.assertEqual(target.last_player, "p0")
        self.assertEqual(last["outcome"], "user_won")
        # Mutating the stored previous must not rewrite the room's seats.
        last["seats"][0]["name"] = "改名"
        self.assertEqual(room.seats[0]["name"], "阿青")

    def test_expire_pvp_room_pauses_then_stops_without_inventing_a_winner(self):
        state = PlayState()
        target = state.targets.setdefault("origin", Target())
        data = GAMES["gomoku"].start({"pvp": True, "seat_names": ["阿青", "小白"]}, __import__("random"))
        now = 1000.0
        room = Room("scope", "origin", "gomoku", "playing", now, now + 0.1,
                    player_id="p0", player_name="阿青", data=data, mode="pvp", seats=seats(),
                    ticket="ticket-exp", retention=50.0, outcome="")
        state.rooms["scope"] = room
        self.assertEqual(state.expire(now + 1.0, GAMES), ["scope"])
        self.assertIs(state.rooms["scope"], room)
        self.assertEqual(room.phase, "paused")
        self.assertEqual(room.ai_due, 0)
        self.assertEqual(room.expires, now + 1.0 + 50.0)
        # Once the paused retention is over the room is closed as "stopped".
        self.assertEqual(state.expire(now + 100.0, GAMES), ["scope"])
        self.assertNotIn("scope", state.rooms)
        last = target.last_room
        self.assertEqual(last["outcome"], "stopped")
        self.assertTrue(last["pvp"])
        self.assertEqual(last["seats"], seats())
        # The saved board must not claim a winner after an idle stop.
        self.assertNotIn(last["view"].get("outcome"), {"user_won", "bot_won", "draw"})
        self.assertNotIn(last["view"].get("status"), {"user_won", "bot_won", "draw"})
        self.assertEqual(target.game_records, {})

    def test_expire_pvp_lobby_drops_invitation_without_crashing(self):
        state = PlayState()
        state.rooms["scope"] = Room("scope", "origin", "gomoku", "invite", 1.0, 1.5,
                                    mode="pvp", seats=seats(), ticket="t")
        state.accesses["d"] = WebAccess("scope", "origin", "", "", 100.0, invitation="t", multi=True)
        self.assertEqual(state.expire(10.0, GAMES), ["scope"])
        self.assertNotIn("scope", state.rooms)
        # A user-opened PvP lobby timing out is not "ignored the bot's invite":
        # it must not suppress later proactive invitations in this chat.
        target = state.targets.get("origin")
        self.assertTrue(target is None or not target.ignored)
        # The shared ticket is left to expire on its own; it just cannot join.
        self.assertTrue(state.accesses["d"].multi)

    def test_model_game_strips_private_pvp_fields(self):
        from astrbot_plugin_play_together.framework import model_game
        value = {"game": "gomoku", "pvp": True, "ticket": "secret-ticket",
                 "seats": [{"seat": 0, "name": "阿青", "player_id": "web:very-secret"}],
                 "view": {"pvp": True, "seat_names": ["阿青", "小白"], "next": "human"}}
        stripped = model_game(value)
        self.assertNotIn("ticket", stripped)
        self.assertNotIn("seats", stripped)
        self.assertEqual(stripped["pvp"], True)
        self.assertEqual(stripped["view"]["seat_names"], ["阿青", "小白"])
        self.assertNotIn("web:very-secret", json.dumps(stripped, ensure_ascii=False))

    def test_pvp_turn_state_ignores_terminal_next_values(self):
        seats_list = seats()
        # connect_four keeps next="ai"/"human" after a win, reported via status/outcome.
        room = Room("s", "o", "connect_four", "playing", 0, 1, mode="pvp", seats=seats_list)
        view = {"next": "ai", "status": "bot_won"}
        info = pvp_turn_state(room, view)
        self.assertTrue(info["terminal"])
        self.assertIsNone(info["turn_seat"])
        self.assertEqual(info["winner_seat"], 1)
        # A paused room has no turn even though next is still "human".
        room.phase = "paused"
        self.assertIsNone(pvp_turn_state(room, {"next": "human"})["turn_seat"])
        # A draw never names a winner.
        room.phase = "ending"
        self.assertIsNone(pvp_turn_state(room, {"next": "human", "status": "draw"})["winner_seat"])
        # Playing rooms map next to the seat that owns that side.
        room.phase = "playing"
        self.assertEqual(pvp_turn_state(room, {"next": "human", "status": "playing"})["turn_seat"], 0)
        self.assertEqual(pvp_turn_state(room, {"next": "ai", "status": "playing"})["turn_seat"], 1)


@unittest.skipUnless(AVAILABLE, "Requires AstrBot SDK and aiohttp")
class MultiTableTests(unittest.IsolatedAsyncioTestCase):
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
        event = self.fixture.event(f"/play_multi {game}".strip(), group=group, user=user)
        message = await self.plugin.room_link_multi(event, game)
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

    async def action(self, client, action, value="", *, expected=200, body=None, revision=None):
        if body is None:
            current = await self.state(client)
            room = current["room"] or current["previous"]
            body = {"action": action, "value": value, "id": uuid.uuid4().hex,
                    "room_id": room["id"] if room else None,
                    "revision": current["room"]["revision"] if current["room"] and revision is None else revision}
        async with client.post(self.base + "/api/action", json=body) as response:
            data = await response.json()
            self.assertEqual(response.status, expected, data)
            return data, body

    async def open_table(self, game="gomoku"):
        _, token, lobby = await self.new_lobby(game)
        c0, c1, c2 = [await self.new_client() for _ in range(3)]
        s0 = await self.login(c0, token, "browser-seat-zero")
        s1 = await self.login(c1, token, "browser-seat-one")
        s2 = await self.login(c2, token, "browser-watch-three")
        self.seat_ids = [seat["player_id"] for seat in self.room().seats]
        return {"token": token, "lobby": lobby, "c0": c0, "c1": c1, "c2": c2,
                "s0": s0, "s1": s1, "s2": s2}

    async def start_gomoku(self):
        table = await self.open_table("gomoku")
        started, _ = await self.action(table["c1"], "start", "gomoku")
        table["started"] = started
        table["room"] = started["room"]
        return table

    def room(self, scope=None):
        return self.plugin.state.rooms[scope or self.scope]

    def assert_error(self, data, fragment):
        self.assertIn(fragment, data.get("error", ""), data)

    # --------------------------------------------------- shared ticket joins
    async def test_shared_ticket_two_seats_third_spectator_reopen_and_cookie_guard(self):
        _, token, lobby = await self.new_lobby("gomoku")
        self.assertEqual(lobby.mode, "pvp")
        self.assertEqual(lobby.phase, "invite")
        self.assertEqual(lobby.seats, [])
        self.assertEqual(lobby.ticket, lobby.uid)
        shared = [a for a in self.plugin.state.accesses.values() if a.multi]
        self.assertEqual(len(shared), 1)
        self.assertEqual(shared[0].invitation, lobby.uid)
        self.assertEqual(shared[0].player_id, "")
        self.assertEqual(shared[0].game, "gomoku")

        c0, c1, c2 = [await self.new_client() for _ in range(3)]
        s0 = await self.login(c0, token, "browser-zero-aaaa")
        self.assertEqual(s0["player"], "玩家 1")
        self.assertEqual(s0["room"]["pvp"], True)
        self.assertEqual(s0["room"]["mode"], "pvp")
        self.assertEqual(s0["room"]["my_seat"], 0)
        self.assertEqual(s0["room"]["seats"], [{"seat": 0, "name": "玩家 1"}])
        self.assertFalse(s0["room"]["spectator"])
        self.assertFalse(s0["room"]["my_turn"])
        self.assertIsNone(s0["room"]["turn_seat"])
        self.assertIsNone(s0["room"]["winner_seat"])
        self.assertFalse(s0["can_start"])          # only one seat is filled
        self.assertFalse(s0["occupied"])
        self.assertTrue(s0["can_chat"])
        self.assertFalse(s0["can_voice"])
        revision = s0["room"]["revision"]

        # Reopening the shared link in the same browser must not burn a seat.
        again = await self.login(c0, token, "browser-zero-aaaa")
        self.assertEqual(again["room"]["my_seat"], 0)
        self.assertEqual(len(again["room"]["seats"]), 1)
        self.assertEqual(again["room"]["revision"], revision)
        self.assertEqual(len(self.room().seats), 1)
        # Same browser without a cookie (reload after the cookie was lost) is
        # still the same seat thanks to the stable client id.
        s0b = await self.raw_login(token, "browser-zero-aaaa")
        self.assertEqual(s0b["room"]["my_seat"], 0)
        self.assertEqual(len(self.room().seats), 1)

        s1 = await self.login(c1, token, "browser-one-bbbb")
        self.assertEqual(s1["player"], "玩家 2")
        self.assertEqual(s1["room"]["my_seat"], 1)
        self.assertEqual(s1["room"]["seats"], [{"seat": 0, "name": "玩家 1"}, {"seat": 1, "name": "玩家 2"}])
        self.assertTrue(s1["can_start"])
        self.assertFalse(s1["occupied"])
        # Seat 0's projection also updates to both seats.
        s0_live = await self.state(c0)
        self.assertEqual(len(s0_live["room"]["seats"]), 2)
        self.assertTrue(s0_live["can_start"])

        s2 = await self.login(c2, token, "browser-watch-ccc")
        self.assertEqual(s2["player"], "旁观者")
        self.assertTrue(s2["room"]["spectator"])
        self.assertIsNone(s2["room"]["my_seat"])
        self.assertFalse(s2["room"]["my_turn"])
        self.assertIsNone(s2["room"]["turn_seat"])
        self.assertFalse(s2["can_start"])
        self.assertFalse(s2["occupied"])
        self.assertFalse(s2["can_chat"])
        self.assertFalse(s2["can_voice"])
        self.assertEqual(s2["messages"], [])
        self.assertEqual(s2["room"]["seats"], s1["room"]["seats"])
        # The shared ticket stays reusable, but extra openers stay spectators.
        s3 = await self.login(await self.new_client(), token, "browser-watch-ddd")
        self.assertTrue(s3["room"]["spectator"])
        self.assertEqual(len(self.room().seats), 2)
        # Two anonymous openers (no client id) also become spectators, not seats.
        s4 = await self.raw_login(token)
        self.assertTrue(s4["room"]["spectator"])
        s5 = await self.raw_login(token)
        self.assertTrue(s5["room"]["spectator"])
        self.assertEqual(len(self.room().seats), 2)

        # The shared ticket itself is never an acting identity.
        async with aiohttp.ClientSession() as raw:
            async with raw.get(self.base + "/api/state", cookies={"play_room": token}) as response:
                self.assertEqual(response.status, 403)
            body = {"action": "start", "value": "gomoku", "id": uuid.uuid4().hex,
                    "room_id": lobby.uid, "revision": self.room().revision}
            async with raw.post(self.base + "/api/action", json=body, cookies={"play_room": token}) as response:
                self.assertEqual(response.status, 403)
        self.assertEqual(self.room().phase, "invite")

    async def test_concurrent_same_browser_sessions_claim_one_seat_only(self):
        _, token, lobby = await self.new_lobby("gomoku")
        results = await asyncio.gather(*[self.raw_login(token, "same-browser-cccc") for _ in range(5)])
        self.assertEqual(len(self.room().seats), 1)
        self.assertEqual(self.room().revision, 1)
        for result in results:
            self.assertEqual(result["room"]["my_seat"], 0)
            self.assertEqual(result["player"], "玩家 1")
            self.assertEqual(len(result["room"]["seats"]), 1)
        # A different browser becomes seat 1; a further concurrent same-browser
        # pair is still only seat 1's identity.
        s1 = await self.raw_login(token, "other-browser-dddd")
        self.assertEqual(s1["room"]["my_seat"], 1)
        repeats = await asyncio.gather(*[self.raw_login(token, "other-browser-dddd") for _ in range(3)])
        for result in repeats:
            self.assertEqual(result["room"]["my_seat"], 1)
        self.assertEqual(len(self.room().seats), 2)
        self.assertEqual(sorted(seat["seat"] for seat in self.room().seats), [0, 1])
        self.assertEqual(len({seat["player_id"] for seat in self.room().seats}), 2)
        watcher = await self.raw_login(token, "watcher-browser-eeee")
        self.assertTrue(watcher["room"]["spectator"])
        self.assertEqual(len(self.room().seats), 2)

    async def test_two_different_browsers_joining_at_once_get_distinct_seats(self):
        _, token, _lobby = await self.new_lobby("gomoku", group="simultaneous")
        first, second = await asyncio.gather(
            self.raw_login(token, "browser-alpha-1111"),
            self.raw_login(token, "browser-beta-2222"),
        )
        room = self.room("test:group:simultaneous")
        self.assertEqual(len(room.seats), 2)
        self.assertEqual(sorted(seat["seat"] for seat in room.seats), [0, 1])
        self.assertNotEqual(first["room"]["my_seat"], second["room"]["my_seat"])
        self.assertEqual(room.player_id, room.seats[0]["player_id"])
        self.assertEqual(room.player_name, room.seats[0]["name"])

    # ---------------------------------------------------- lobby and starting
    async def test_lobby_requires_two_seats_and_only_seats_start(self):
        _, token, lobby = await self.new_lobby("gomoku")
        c0 = await self.new_client()
        s0 = await self.login(c0, token, "browser-seat-zero")
        self.assertFalse(s0["can_start"])
        data, _ = await self.action(c0, "start", "gomoku", expected=409)
        self.assert_error(data, "还差一位朋友")
        # Lobby accepts only start / switch; no pause, hint, stop, again, move.
        for action in ("pause", "stop", "hint", "resume", "concede", "move"):
            data, _ = await self.action(c0, action, "", expected=409)
            self.assertTrue(data.get("error"))
        self.assertEqual(self.room().phase, "invite")
        self.assertEqual(self.room().uid, lobby.uid)
        # Seat 1 joins, then the second seat may start too (any seat may start).
        c1 = await self.new_client()
        await self.login(c1, token, "browser-seat-one")
        started, _ = await self.action(c1, "start", "gomoku")
        room = started["room"]
        self.assertNotEqual(room["id"], lobby.uid)
        self.assertEqual(room["phase"], "playing")
        self.assertEqual(room["pvp"], True)
        self.assertEqual(room["seats"], [{"seat": 0, "name": "玩家 1"}, {"seat": 1, "name": "玩家 2"}])
        self.assertEqual(room["my_seat"], 1)
        self.assertFalse(room["my_turn"])
        self.assertEqual(room["turn_seat"], 0)
        self.assertIsNone(room["winner_seat"])
        self.assertEqual(room["view"]["pvp"], True)
        self.assertEqual(room["view"]["seat_names"], ["玩家 1", "玩家 2"])
        self.assertEqual(room["view"]["next"], "human")
        self.assertIn("玩家 1", room["last_reply"])
        self.assertIn("玩家 2", room["last_reply"])
        self.assertNotIn("伙伴", room["last_reply"])
        self.assertTrue(started["can_start"])
        stored = self.room()
        self.assertEqual(stored.mode, "pvp")
        self.assertEqual(stored.player_id, stored.seats[0]["player_id"])
        self.assertEqual(stored.player_name, "玩家 1")
        self.assertEqual(stored.ticket, lobby.ticket)
        self.assertEqual(stored.data["pvp"], True)
        self.assertEqual(stored.data["seat_names"], ["玩家 1", "玩家 2"])
        self.assertEqual(stored.ai_due, 0)
        self.assertEqual(self.plugin.ai_tasks, {})
        self.assertEqual(self.plugin.speeches, {})
        self.assertEqual(self.plugin.runtime.generate.call_count, 0)
        self.assertEqual(self.plugin.runtime.view.call_count, 0)
        # A lobby is not a finished game: no record and no previous result yet.
        target = self.plugin.state.targets.get(self.origin)
        self.assertTrue(target is None or all(item["game"] != "gomoku" for item in target.recent))
        # The starting action is idempotent through the pending/seen receipt lane:
        # replaying the exact same action id does not create another room.
        self.assertEqual(len(self.plugin.state.rooms), 1)
        # Once playing, start/switch/again cannot replace the room.
        for action in ("again", "start", "switch"):
            data, _ = await self.action(c1, action, "xiangqi", expected=409)
            self.assert_error(data, "还在")
        self.assertIs(self.room(), stored)

    async def test_lobby_switch_uses_a_supported_pvp_game_and_rejects_others(self):
        _, token, _lobby = await self.new_lobby("gomoku", group="switch-table")
        c0, c1 = await self.new_client(), await self.new_client()
        await self.login(c0, token, "browser-seat-zero")
        await self.login(c1, token, "browser-seat-one")
        data, _ = await self.action(c0, "start", "number", expected=400)
        for name in ("五子棋", "中国象棋", "四子棋", "黑白棋", "斗兽棋"):
            self.assertIn(name, data["error"])
        self.assertEqual(self.room("test:group:switch-table").phase, "invite")
        data, _ = await self.action(c0, "start", "not_a_game", expected=400)
        self.assertIn("多人大桌", data["error"])
        started, _ = await self.action(c0, "switch", "xiangqi")
        room = started["room"]
        self.assertEqual(room["game"], "xiangqi")
        self.assertEqual(room["phase"], "playing")
        self.assertEqual(room["pvp"], True)
        self.assertEqual(room["view"]["seat_names"], ["玩家 1", "玩家 2"])
        stored = self.room("test:group:switch-table")
        self.assertEqual(stored.game, "xiangqi")
        self.assertEqual([seat["seat"] for seat in stored.seats], [0, 1])

    async def test_both_seats_click_start_at_once_creates_one_room(self):
        table = await self.open_table("gomoku")
        c0, c1 = table["c0"], table["c1"]
        lobby = self.room()
        bodies = [{"action": "start", "value": "gomoku", "id": uuid.uuid4().hex,
                   "room_id": lobby.uid, "revision": lobby.revision} for _ in range(2)]
        first, second = await asyncio.gather(
            self.action(c0, "start", "gomoku", body=bodies[0]),
            self.action(c1, "start", "gomoku", body=bodies[1]),
        )
        self.assertEqual(len(self.plugin.state.rooms), 1)
        self.assertEqual(first[0]["room"]["id"], second[0]["room"]["id"])
        self.assertNotEqual(first[0]["room"]["id"], lobby.uid)
        self.assertEqual(first[0]["room"]["phase"], "playing")
        self.assertEqual(second[0]["room"]["pvp"], True)
        self.assertEqual(second[0]["room"]["seats"],
                         [{"seat": 0, "name": "玩家 1"}, {"seat": 1, "name": "玩家 2"}])
        stored = self.room()
        self.assertEqual(len(stored.seats), 2)
        self.assertEqual(stored.phase, "playing")
        self.assertEqual(stored.data["seat_names"], ["玩家 1", "玩家 2"])
        self.assertEqual(stored.revision, 1)
        self.assertEqual(self.room().data["moves"], [])

    async def test_lobby_window_renews_on_join_and_relink_and_keeps_lobby_chat(self):
        _, token, lobby = await self.new_lobby("gomoku")
        c0, c1 = await self.new_client(), await self.new_client()
        # Put the lobby on its last seconds: each join renews a full window.
        lobby.expires = time.time() + 2
        await self.login(c0, token, "browser-seat-zero")
        self.assertGreater(self.room().expires, time.time() + 120)
        self.room().expires = time.time() + 2
        await self.login(c1, token, "browser-seat-one")
        self.assertGreater(self.room().expires, time.time() + 120)
        self.room().expires = time.time() + 2
        await self.plugin.room_link_multi(self.fixture.event("再发一次链接"), "gomoku")
        self.assertGreater(self.room().expires, time.time() + 120)

        # Lobby chat is attributed and carried into the match transcript.
        await self.action(c0, "chat", "准备好了吗")
        lobby_chat = next(m for m in self.room().messages if m.get("text") == "准备好了吗")
        self.assertEqual(lobby_chat["seat"], 0)
        self.assertEqual(lobby_chat["name"], "玩家 1")
        started, _ = await self.action(c1, "start", "gomoku")
        messages = started["room"]["messages"]
        kept = next(m for m in messages if m.get("text") == "准备好了吗")
        self.assertEqual((kept["seat"], kept["name"], kept["role"]), (0, "玩家 1", "human"))
        self.assertTrue(any(m.get("text") == "准备好了吗" for m in self.room().messages))
        self.assertTrue(any(m.get("kind") == "game" and m.get("role") == "system"
                            for m in self.room().messages))

    # ---------------------------------------------------- turns and authority
    async def test_turn_permissions_wrong_seat_and_spectator_read_only(self):
        table = await self.start_gomoku()
        c0, c1, c2 = table["c0"], table["c1"], table["c2"]
        stored = self.room()
        revision = stored.revision

        data, _ = await self.action(c2, "move", json.dumps({"x": 7, "y": 7}), expected=403)
        self.assert_error(data, "观战")
        for action in ("pause", "stop", "resume", "hint", "concede", "again", "start", "chat", "clear_records"):
            data, _ = await self.action(c2, action, "旁观者不能操作" if action == "chat" else "", expected=403)
            self.assert_error(data, "先观战")
        self.assertEqual(self.room().revision, revision)
        self.assertEqual(self.room().data["moves"], [])

        # Seat 1 is not on turn: rejected, and no state was touched.
        data, _ = await self.action(c1, "move", json.dumps({"x": 7, "y": 7}), expected=409)
        self.assert_error(data, "还没轮到你")
        self.assert_error(data, "玩家 1")
        self.assertEqual(self.room().revision, revision)
        self.assertEqual(self.room().data["moves"], [])
        data, _ = await self.action(c1, "hint", expected=409)
        self.assert_error(data, "还没轮到你")
        data, _ = await self.action(c1, "concede", expected=409)
        self.assert_error(data, "还没轮到你")

        # Seat 0 moves: accepted; the turn toggles to seat 1.
        moved, _ = await self.action(c0, "move", json.dumps({"x": 7, "y": 7}))
        self.assertEqual(moved["room"]["view"]["next"], "ai")
        self.assertEqual(moved["room"]["my_turn"], False)
        self.assertEqual(moved["room"]["turn_seat"], 1)
        s1 = await self.state(c1)
        self.assertEqual(s1["room"]["my_turn"], True)
        self.assertEqual(s1["room"]["turn_seat"], 1)
        self.assertEqual(s1["room"]["view"]["move_count"], 1)

        # Seat 0 cannot move twice; seat 1 now can.
        revision = self.room().revision
        data, _ = await self.action(c0, "move", json.dumps({"x": 8, "y": 7}), expected=409)
        self.assert_error(data, "还没轮到你")
        self.assert_error(data, "玩家 2")
        self.assertEqual(self.room().revision, revision)
        self.assertEqual(len(self.room().data["moves"]), 1)
        second, _ = await self.action(c1, "move", json.dumps({"x": 8, "y": 8}))
        self.assertEqual(second["room"]["view"]["next"], "human")
        self.assertEqual(second["room"]["my_turn"], False)
        self.assertEqual(second["room"]["turn_seat"], 0)
        s0 = await self.state(c0)
        self.assertEqual(s0["room"]["my_turn"], True)
        self.assertEqual(s0["room"]["turn_seat"], 0)

        # PvP never touches the companion AI or voice pipeline.
        self.assertEqual(self.plugin.runtime.generate.call_count, 0)
        self.assertEqual(self.plugin.runtime.view.call_count, 0)
        self.assertEqual(self.plugin.ai_tasks, {})
        self.assertEqual(self.plugin.speeches, {})
        self.assertEqual(self.room().ai_due, 0)
        self.assertEqual(self.plugin.views, {})
        target = self.plugin.state.targets.get(self.origin)
        self.assertTrue(target is None or not target.game_records)
        self.assertTrue(target is None or not target.recent)

    async def test_pause_resume_hint_concede_by_correct_seat(self):
        table = await self.start_gomoku()
        c0, c1, c2 = table["c0"], table["c1"], table["c2"]

        # Any seat may pause / resume.
        paused, _ = await self.action(c1, "pause")
        self.assertEqual(paused["room"]["phase"], "paused")
        self.assertEqual(paused["room"]["my_turn"], False)
        self.assertIsNone(paused["room"]["turn_seat"])
        self.assertFalse(paused["room"]["my_turn"])
        s0 = await self.state(c0)
        self.assertFalse(s0["room"]["my_turn"])
        self.assertIsNone(s0["room"]["turn_seat"])
        self.assertEqual(s0["room"]["phase"], "paused")
        self.assertTrue(s0["can_start"])
        # While paused no move / hint / concede is accepted, even from seat 0.
        data, _ = await self.action(c0, "move", json.dumps({"x": 7, "y": 7}), expected=409)
        self.assert_error(data, "先放着")
        data, _ = await self.action(c0, "hint", expected=409)
        self.assert_error(data, "先放着")
        data, _ = await self.action(c0, "concede", expected=409)
        self.assert_error(data, "先放着")
        self.assertEqual(self.room().data["moves"], [])
        self.assertEqual(self.room().phase, "paused")

        resumed, _ = await self.action(c0, "resume")
        self.assertEqual(resumed["room"]["phase"], "playing")
        self.assertEqual(resumed["room"]["my_turn"], True)
        self.assertEqual(resumed["room"]["turn_seat"], 0)
        self.assertEqual(self.room().data["moves"], [])

        # Hint: only the seat on turn; it never changes the board.
        before = copy.deepcopy(self.room().data)
        data, _ = await self.action(c1, "hint", expected=409)
        self.assert_error(data, "还没轮到你")
        hinted, _ = await self.action(c0, "hint")
        self.assertEqual(self.room().data, before)
        self.assertIn("提示", hinted["room"]["last_reply"])
        self.assertEqual(self.plugin.runtime.generate.call_count, 0)
        self.assertEqual(self.plugin.ai_tasks, {})
        self.assertEqual(self.room().ai_due, 0)

        # Concede: only the seat on turn. Seat 0 forfeits, so seat 1 wins.
        data, _ = await self.action(c1, "concede", expected=409)
        self.assert_error(data, "还没轮到你")
        done, _ = await self.action(c0, "concede")
        self.assertIsNone(done["room"])
        p0, p1, p2 = done["previous"], (await self.state(c1))["previous"], (await self.state(c2))["previous"]
        self.assertEqual(p0["outcome"], "bot_won")
        self.assertEqual(p0["winner_seat"], 1)
        self.assertEqual(p0["my_seat"], 0)
        self.assertEqual(p1["outcome"], "user_won")
        self.assertEqual(p1["winner_seat"], 1)
        self.assertEqual(p1["my_seat"], 1)
        self.assertEqual(p2["outcome"], "bot_won")
        self.assertIsNone(p2["my_seat"])
        self.assertTrue(p2["spectator"])
        self.assertEqual(p2["winner_seat"], 1)
        for previous in (p0, p1, p2):
            self.assertTrue(previous["pvp"])
            self.assertEqual(previous["seats"], [{"seat": 0, "name": "玩家 1"}, {"seat": 1, "name": "玩家 2"}])
            self.assertFalse(previous["my_turn"])
            self.assertIsNone(previous["turn_seat"])
        # Both personal records counted once, from each seat's perspective; no bests.
        target = self.plugin.state.targets[self.origin]
        seat0_id, seat1_id = self.seat_ids
        self.assertEqual(target.game_records[seat0_id]["gomoku"],
                         {"wins": 0, "losses": 1, "draws": 0, "completed": 0, "played": 1,
                          "pvp_played": 1, "pvp_wins": 0, "pvp_losses": 1, "pvp_draws": 0})
        self.assertEqual(target.game_records[seat1_id]["gomoku"],
                         {"wins": 1, "losses": 0, "draws": 0, "completed": 0, "played": 1,
                          "pvp_played": 1, "pvp_wins": 1, "pvp_losses": 0, "pvp_draws": 0})
        self.assertNotIn("gomoku", target.game_bests.get(seat0_id, {}))
        self.assertNotIn("gomoku", target.game_bests.get(seat1_id, {}))
        # The finished table is now read-only for spectators: no rematch button/route.
        data, _ = await self.action(c2, "again", "gomoku", expected=403)
        self.assert_error(data, "先观战")

    async def test_seat_one_concede_makes_seat_zero_win_and_stop_counts_nobody(self):
        table = await self.start_gomoku()
        c0, c1 = table["c0"], table["c1"]
        await self.action(c0, "move", json.dumps({"x": 7, "y": 7}))
        # Now it is seat 1's turn: seat 1 forfeits -> seat 0 wins (user_won).
        done, _ = await self.action(c1, "concede")
        # The snapshot is per viewer: seat 1 sees the mirrored outcome ("bot_won"
        # here means "the seat-1 side lost"), while winner_seat stays absolute.
        self.assertEqual(done["previous"]["outcome"], "bot_won")
        self.assertEqual(done["previous"]["winner_seat"], 0)
        self.assertEqual(done["previous"]["my_seat"], 1)
        p0 = (await self.state(c0))["previous"]
        self.assertEqual(p0["outcome"], "user_won")
        self.assertEqual(p0["winner_seat"], 0)
        self.assertEqual(p0["my_seat"], 0)
        p1 = (await self.state(c1))["previous"]
        self.assertEqual(p1["outcome"], "bot_won")
        self.assertEqual(p1["winner_seat"], 0)
        target = self.plugin.state.targets[self.origin]
        seat0_id, seat1_id = self.seat_ids
        self.assertEqual(target.game_records[seat0_id]["gomoku"]["wins"], 1)
        self.assertEqual(target.game_records[seat1_id]["gomoku"]["losses"], 1)

        # Rematch, then stop: "stopped" counts nobody and names no winner.
        again, _ = await self.action(c0, "again", "gomoku")
        self.assertEqual(again["room"]["game"], "gomoku")
        await self.action(c0, "move", json.dumps({"x": 3, "y": 3}))
        stopped, _ = await self.action(c1, "stop")
        previous = stopped["previous"]
        self.assertEqual(previous["outcome"], "stopped")
        self.assertIsNone(previous["winner_seat"])
        self.assertTrue(previous["pvp"])
        self.assertEqual(len(previous["seats"]), 2)
        self.assertNotIn(previous["view"].get("status"), {"user_won", "bot_won", "draw"})
        self.assertNotIn(previous["view"].get("outcome"), {"user_won", "bot_won", "draw"})
        self.assertEqual(target.game_records[seat0_id]["gomoku"]["played"], 1)
        self.assertEqual(target.game_records[seat1_id]["gomoku"]["played"], 1)
        self.assertEqual(target.game_records[seat0_id]["gomoku"]["wins"], 1)
        self.assertEqual(target.game_records[seat1_id]["gomoku"]["losses"], 1)
        s1 = await self.state(c1)
        self.assertTrue(s1["can_start"])
        self.assertFalse(s1["occupied"])

    # -------------------------------------- finish, previous and rematch flow
    async def test_finish_records_previous_perspective_and_again_for_both_seats(self):
        table = await self.start_gomoku()
        c0, c1, c2 = table["c0"], table["c1"], table["c2"]
        old_ticket = self.room().ticket
        # A personal access from the same chat that never joined the shared link
        # cannot read or touch the live PvP table.
        outsider = await self.new_client()
        outsider_url = self.plugin.web.issue(self.origin, self.origin, "outsider", "路人")
        outsider_token = outsider_url.rsplit("/#", 1)[1]
        outsider_state = await self.login(outsider, outsider_token)
        self.assertIsNone(outsider_state["room"])
        self.assertIsNone(outsider_state["previous"])
        self.assertTrue(outsider_state["occupied"])
        self.assertFalse(outsider_state["can_start"])
        self.assertFalse(outsider_state["can_chat"])
        self.assertEqual(outsider_state["messages"], [])
        for action in ("start", "move", "pause", "stop", "hint", "concede", "chat", "again"):
            data, _ = await self.action(outsider, action, "想加入" if action == "chat" else "", expected=403)
            self.assert_error(data, "先观战")
        self.assertEqual(len(self.room().seats), 2)
        winning = [(0, 7, 7), (1, 7, 8), (0, 8, 7), (1, 8, 8), (0, 9, 7),
                   (1, 9, 8), (0, 10, 7), (1, 10, 8), (0, 11, 7)]
        last = None
        for seat, x, y in winning:
            last, _ = await self.action(c0 if seat == 0 else c1, "move", json.dumps({"x": x, "y": y}))
        finished = last
        self.assertIsNone(finished["room"])
        previous = finished["previous"]
        self.assertEqual(previous["outcome"], "user_won")
        self.assertEqual(previous["winner_seat"], 0)
        self.assertEqual(previous["my_seat"], 0)
        self.assertEqual(previous["seats"], [{"seat": 0, "name": "玩家 1"}, {"seat": 1, "name": "玩家 2"}])
        self.assertEqual(previous["id"], table["room"]["id"])
        self.assertEqual(self.plugin.state.rooms, {})

        s0, s1, s2 = await self.state(c0), await self.state(c1), await self.state(c2)
        # Companion voice / standalone voice entry stay off for a finished PvP
        # table too (it is still a PvP table, not a solo chat).
        for state in (s0, s1, s2):
            self.assertFalse(state["can_voice"])
            self.assertFalse(state["can_dialogue"])
        self.assertEqual(s0["previous"]["outcome"], "user_won")
        self.assertEqual(s1["previous"]["outcome"], "bot_won")      # mirrored for seat 1
        self.assertEqual(s1["previous"]["winner_seat"], 0)          # but winner seat is absolute
        self.assertEqual(s1["previous"]["my_seat"], 1)
        self.assertEqual(s2["previous"]["outcome"], "user_won")     # spectator: seat 0 view
        self.assertIsNone(s2["previous"]["my_seat"])
        self.assertTrue(s2["previous"]["spectator"])
        self.assertEqual(s2["previous"]["winner_seat"], 0)
        self.assertTrue(s0["can_start"] and s1["can_start"])
        self.assertFalse(s2["can_start"])
        # A non-seat access in the same conversation never sees the table.
        outsider = await self.new_client()
        outsider_url = self.plugin.web.issue(self.origin, self.origin, "outsider", "路人")
        outsider_state = await self.login(outsider, outsider_url.rsplit("/#", 1)[1])
        self.assertIsNone(outsider_state["room"])
        self.assertIsNone(outsider_state["previous"])
        # The table is over: no live room is hidden from them, so they may start
        # their own solo game (or chat with the companion). The finished table
        # and its transcript stay hidden.
        self.assertFalse(outsider_state["occupied"])
        self.assertEqual(outsider_state["messages"], [])

        # Records: each participant counted once with mirrored win/loss.
        target = self.plugin.state.targets[self.origin]
        seat0_id, seat1_id = self.seat_ids
        self.assertEqual(target.game_records[seat0_id]["gomoku"],
                         {"wins": 1, "losses": 0, "draws": 0, "completed": 0, "played": 1,
                          "pvp_played": 1, "pvp_wins": 1, "pvp_losses": 0, "pvp_draws": 0})
        self.assertEqual(target.game_records[seat1_id]["gomoku"],
                         {"wins": 0, "losses": 1, "draws": 0, "completed": 0, "played": 1,
                          "pvp_played": 1, "pvp_wins": 0, "pvp_losses": 1, "pvp_draws": 0})
        self.assertNotIn("gomoku", target.game_bests.get(seat0_id, {}))
        self.assertNotIn("gomoku", target.game_bests.get(seat1_id, {}))
        self.assertEqual(target.last_player, seat0_id)

        # Seat 1 (not seat 0) starts the rematch: fresh room, same seats/game/ticket.
        again, _ = await self.action(c1, "again", "gomoku")
        new_room = again["room"]
        self.assertIsNotNone(new_room)
        self.assertEqual(new_room["phase"], "playing")
        self.assertEqual(new_room["pvp"], True)
        self.assertEqual(new_room["game"], "gomoku")
        self.assertEqual(new_room["my_seat"], 1)
        self.assertEqual(new_room["seats"], previous["seats"])
        self.assertNotEqual(new_room["id"], previous["id"])
        self.assertEqual(new_room["ticket"], old_ticket)
        self.assertEqual(self.room().ticket, old_ticket)
        self.assertEqual(self.room().seats, [{"seat": 0, "player_id": seat0_id, "name": "玩家 1"},
                                            {"seat": 1, "player_id": seat1_id, "name": "玩家 2"}])
        self.assertEqual(self.room().data["pvp"], True)
        self.assertEqual(self.room().data["seat_names"], ["玩家 1", "玩家 2"])
        self.assertEqual(self.room().data["moves"], [])
        self.assertEqual(self.room().data["next"], "human")
        self.assertEqual(self.plugin.runtime.generate.call_count, 0)
        self.assertEqual(self.plugin.ai_tasks, {})
        # Seat 0 immediately sees the rematch and is on turn; previous is still
        # their last finished result (and rematch did not add a record).
        s0 = await self.state(c0)
        self.assertEqual(s0["room"]["id"], new_room["id"])
        self.assertEqual(s0["room"]["my_seat"], 0)
        self.assertTrue(s0["room"]["my_turn"])
        self.assertEqual(s0["room"]["turn_seat"], 0)
        self.assertEqual(s0["previous"]["outcome"], "user_won")
        self.assertEqual(len(target.game_records[seat0_id]["gomoku"]), 9)
        self.assertEqual(target.game_records[seat0_id]["gomoku"]["played"], 1)

        # Seat 0's "again" that was prepared from the finished screen arrives
        # after seat 1 already started: idempotent success, not a second room.
        old_body = {"action": "again", "value": "gomoku", "id": uuid.uuid4().hex,
                    "room_id": previous["id"], "revision": None}
        idem, _ = await self.action(c0, "again", "gomoku", body=old_body)
        self.assertEqual(idem["room"]["id"], new_room["id"])
        self.assertEqual(len(self.plugin.state.rooms), 1)
        self.assertIs(self.room(), self.plugin.state.rooms[self.origin])
        # A retry with the same old request id is also fine.
        await self.action(c0, "again", "gomoku", body=old_body)
        # "start" from the finished screen is accepted as the same rematch path.
        s0 = await self.state(c0)
        self.assertEqual(s0["room"]["id"], new_room["id"])
        # Once a rematch is already playing, asking on the new room is refused.
        data, _ = await self.action(c0, "again", "gomoku", expected=409)
        self.assert_error(data, "还在")
        self.assertEqual(len(self.plugin.state.rooms), 1)

    # ---------------------------------------------------------- chat on a table
    async def test_table_chat_members_only_and_attributed_to_their_seat(self):
        table = await self.start_gomoku()
        c0, c1, c2 = table["c0"], table["c1"], table["c2"]
        seat0_id, seat1_id = self.seat_ids
        # Spectators cannot chat and get no message feed.
        data, _ = await self.action(c2, "chat", "我也想聊", expected=403)
        self.assert_error(data, "先观战")
        spectator = await self.state(c2)
        self.assertFalse(spectator["can_chat"])
        self.assertEqual(spectator["messages"], [])

        first, _ = await self.action(c0, "chat", "我先手，请多指教")
        self.assertIn("我先手，请多指教", [m["text"] for m in first["messages"]])
        human0 = next(m for m in first["messages"] if m["text"] == "我先手，请多指教")
        self.assertEqual(human0["seat"], 0)
        self.assertEqual(human0["name"], "玩家 1")
        self.assertEqual(human0["role"], "human")
        self.assertEqual(self.plugin.runtime.generate.call_count, 1)
        self.assertIn(seat0_id, self.plugin.runtime.view.call_args.args[1])

        second, _ = await self.action(c1, "chat", "后手也能赢")
        self.assertIn("后手也能赢", [m["text"] for m in second["messages"]])
        human1 = next(m for m in second["messages"] if m["text"] == "后手也能赢")
        self.assertEqual(human1["seat"], 1)
        self.assertEqual(human1["name"], "玩家 2")
        # Seat 1's chat was generated with seat 1's own view/persona identity.
        self.assertEqual(self.plugin.runtime.generate.call_count, 2)
        self.assertTrue(any(call.args[1] == seat1_id for call in self.plugin.runtime.view.call_args_list))
        # ...and with the shared table chat (both seats, speaker names), not
        # just seat 1's own empty half of history.
        seat1_data = self.plugin.runtime.generate.call_args.args[2]
        self.assertTrue(any("玩家 1: 我先手，请多指教" in str(item.get("text", ""))
                            for item in seat1_data["recent_chat"]), seat1_data["recent_chat"])

        # Both seats see the shared table transcript with both attributions.
        s0, s1 = await self.state(c0), await self.state(c1)
        for state in (s0, s1):
            texts = {m["text"]: m for m in state["messages"]}
            self.assertEqual(texts["我先手，请多指教"]["seat"], 0)
            self.assertEqual(texts["后手也能赢"]["seat"], 1)
            self.assertEqual(texts["后手也能赢"]["name"], "玩家 2")
            self.assertTrue(state["can_chat"])
            self.assertFalse(state["can_voice"])
            self.assertFalse(state["can_dialogue"])

        # PvP step records are attributed too, and facts are neutral narration
        # rather than "the companion" speaking (no AI role in a PvP game).
        await self.action(c0, "move", json.dumps({"x": 7, "y": 7}))
        s1 = await self.state(c1)
        game_messages = [m for m in s1["messages"] if m.get("kind") == "game"]
        human_moves = [m for m in game_messages if m.get("role") == "human"]
        self.assertTrue(human_moves)
        self.assertEqual(human_moves[-1]["seat"], 0)
        self.assertEqual(human_moves[-1]["name"], "玩家 1")
        narrations = [m for m in game_messages if m.get("role") not in {"human"}]
        self.assertTrue(narrations)
        self.assertTrue(all(m.get("role") == "system" for m in narrations))
        self.assertFalse(any(m.get("role") == "ai" for m in game_messages))

        # Finish the game: the transcript keeps the seat attribution, and seat 1
        # can still chat with the companion afterwards.
        await self.action(c1, "concede")
        s1 = await self.state(c1)
        self.assertTrue(s1["can_chat"])
        # Seat 1's own perspective: seat 0 won, so the seat-1 outcome is mirrored.
        self.assertEqual(s1["previous"]["outcome"], "bot_won")
        self.assertEqual(s1["previous"]["winner_seat"], 0)
        seat1_msgs = [m for m in s1["messages"] if isinstance(m, dict) and m.get("seat") == 1]
        self.assertTrue(any(m.get("text") == "后手也能赢" for m in seat1_msgs))
        after, _ = await self.action(c1, "chat", "再来一局")
        self.assertTrue(any(m.get("text") == "再来一局" for m in after["messages"]))
        self.assertIn("再来一局", [m["text"] for m in after["messages"]])
        after_data = self.plugin.runtime.generate.call_args.args[2]
        after_chat = [str(item.get("text", "")) for item in after_data["recent_chat"]]
        self.assertTrue(any("玩家 1: 我先手，请多指教" in text for text in after_chat), after_chat)
        self.assertTrue(any("玩家 2: 后手也能赢" in text for text in after_chat), after_chat)
        after_visit = await self.state(c1)
        self.assertEqual(after_visit["previous"]["outcome"], "bot_won")
        self.assertTrue(after_visit["can_chat"])
        # Spectator may read the table feed only through prior? No: read-only and
        # empty messages, even after the match ends.
        self.assertEqual((await self.state(c2))["messages"], [])

    # ------------------------------------------ scene and LLM chat context
    async def test_pvp_scene_and_llm_context_describe_two_human_seats(self):
        from astrbot.api.provider import ProviderRequest
        from astrbot_plugin_play_together.framework import committed_scene

        table = await self.start_gomoku()
        c0, c1 = table["c0"], table["c1"]
        # Live table context is neutral: two seats, the companion is not a player.
        live_chat, _ = await self.action(c0, "chat", "现在轮到谁了")
        generate_data = self.plugin.runtime.generate.call_args.args[2]
        self.assertEqual(generate_data["player_roles"], {"human": "玩家 1", "ai": "玩家 2"})
        self.assertTrue(generate_data["game"]["pvp"])
        self.assertEqual(generate_data["game"]["seats"],
                         [{"seat": 0, "name": "玩家 1"}, {"seat": 1, "name": "玩家 2"}])
        self.assertIsNone(generate_data.get("play_scene"))
        self.assertNotIn("AI伙伴", json.dumps(generate_data, ensure_ascii=False, default=str))

        event = self.fixture.event("现在轮到谁了")
        live = self.plugin.conversation_scene(event)
        self.assertIsNotNone(live)
        self.assertTrue(live["pvp"])
        self.assertEqual(live["seat_names"], ["玩家 1", "玩家 2"])
        self.assertEqual(live["result"], "尚未结束")
        self.assertIn("玩家 1", live["player_roles"]["human"])
        self.assertIn("玩家 2", live["player_roles"]["ai"])
        self.assertNotIn("AI伙伴", json.dumps(live, ensure_ascii=False))

        # Finish (seat 1 forfeits, seat 0 wins) and inspect both projections.
        await self.action(c0, "move", json.dumps({"x": 7, "y": 7}))
        done, _ = await self.action(c1, "concede")
        previous0 = done["previous"]
        self.assertEqual(previous0["outcome"], "bot_won")  # seat 1's own view
        scene0 = committed_scene(previous0, self.plugin.game_registry)
        self.assertTrue(scene0["pvp"])
        self.assertEqual(scene0["result"], "玩家 1（席位 0）获胜")
        self.assertNotIn("AI伙伴", json.dumps(scene0, ensure_ascii=False))
        s0 = await self.state(c0)
        scene_for_seat0 = committed_scene(s0["previous"], self.plugin.game_registry)
        self.assertEqual(scene_for_seat0["result"], "玩家 1（席位 0）获胜")
        self.assertTrue(scene_for_seat0["pvp"])

        # The platform-chat model gets the PvP note instead of "ai is you".
        request = ProviderRequest(prompt="刚才那局谁赢了")
        await self.plugin.normal_request(self.fixture.event("刚才那局谁赢了"), request)
        joined = "\n".join(str(getattr(part, "text", "")) for part in request.extra_user_content_parts)
        self.assertIn("<play_together_committed_scene>", joined)
        self.assertIn("两位真人", joined)
        self.assertIn("玩家 1（席位 0）获胜", joined)
        self.assertNotIn("ai 是你已执行的走子", joined)
        self.assertNotIn("你（AI伙伴）获胜", joined)

        # Chatting with the companion after the match uses the same neutral scene.
        await self.action(c1, "chat", "这局我输在哪")
        finish_data = self.plugin.runtime.generate.call_args.args[2]
        self.assertTrue(finish_data["play_scene"]["pvp"])
        self.assertEqual(finish_data["play_scene"]["result"], "玩家 1（席位 0）获胜")
        self.assertEqual(finish_data["play_scene"]["player_roles"]["human"], "席位 0 · 玩家 1（先手）")
        self.assertNotIn("AI伙伴", json.dumps(finish_data["play_scene"], ensure_ascii=False))

        # A draw / stopped scene never names a winner or an AI player.
        previous0["outcome"] = "draw"
        draw = committed_scene(previous0, self.plugin.game_registry)
        self.assertEqual(draw["result"], "和棋")
        previous0["outcome"] = "stopped"
        stopped = committed_scene(previous0, self.plugin.game_registry)
        self.assertEqual(stopped["result"], "这局已收起")
        self.assertNotIn("AI伙伴", json.dumps(stopped, ensure_ascii=False))

    # --------------------------------------------------- tickets and old tables
    async def test_expired_ticket_and_old_spectator_cannot_enter_or_read_a_new_table(self):
        table = await self.start_gomoku()
        c0, c1, c2, token1 = table["c0"], table["c1"], table["c2"], table["token"]
        # Stop the old table; its spectator can still read its own result.
        stopped, _ = await self.action(c0, "stop")
        old_previous = stopped["previous"]
        self.assertEqual(old_previous["outcome"], "stopped")
        old_ticket = old_previous["ticket"]
        s2 = await self.state(c2)
        self.assertEqual(s2["previous"]["id"], old_previous["id"])
        self.assertTrue(s2["previous"]["spectator"])

        # A brand new table in the same chat gets a new ticket.
        _, token2, lobby2 = await self.new_lobby("gomoku")
        self.assertNotEqual(lobby2.ticket, old_ticket)
        # Old shared ticket is stale now: session refuses it.
        data = await self.raw_login(token1, expected=401)
        self.assertIn("多人大桌", data["error"])
        # Old spectator cookie cannot see the new lobby or act on it.
        s2 = await self.state(c2)
        self.assertIsNone(s2["room"])
        self.assertTrue(s2["occupied"])
        self.assertFalse(s2["can_start"])
        self.assertFalse(s2["can_chat"])
        # It still only sees its own previously watched result (same ticket).
        self.assertEqual(s2["previous"]["id"], old_previous["id"])
        for action in ("start", "pause", "stop", "chat", "clear_records"):
            data, _ = await self.action(c2, action, "x" if action == "chat" else "", expected=403)
            self.assert_error(data, "先观战")
        # Old seats can't see or act on the new table either.
        s0 = await self.state(c0)
        self.assertIsNone(s0["room"])
        self.assertTrue(s0["occupied"])
        for action in ("start", "pause", "stop", "chat"):
            data, _ = await self.action(c0, action, "x" if action == "chat" else "", expected=403)
            self.assertTrue(data.get("error"))
        self.assertEqual(self.room().phase, "invite")
        self.assertEqual(len(self.room().seats), 0)

        # New table runs to a finish under new seats; old spectator / old seat
        # must not see this other table's previous result.
        n0, n1 = await self.new_client(), await self.new_client()
        await self.login(n0, token2, "new-browser-seat-zero")
        await self.login(n1, token2, "new-browser-seat-one")
        await self.action(n0, "start", "gomoku")
        await self.action(n1, "stop")
        s2 = await self.state(c2)
        self.assertIsNone(s2["room"])
        self.assertIsNone(s2["previous"])
        s0 = await self.state(c0)
        self.assertIsNone(s0["previous"])
        self.assertIsNone(s0["room"])
        # And the new table's seats do see their own previous.
        n1_state = await self.state(n1)
        self.assertEqual(n1_state["previous"]["outcome"], "stopped")

    # ---------------------------------------------- command / model tool entry
    async def test_play_multi_command_tool_and_solo_guards(self):
        event = self.fixture.event("/play_multi")
        with self.assertRaises(ActionError) as ctx:
            await self.plugin.room_link_multi(event)
        for name in ("五子棋", "中国象棋", "四子棋", "黑白棋", "斗兽棋", "用法"):
            self.assertIn(name, str(ctx.exception))

        results = [result async for result in self.plugin.play_multi(self.fixture.event("/play_multi"), "")]
        self.assertTrue(results)

        # Invalid / non-PvP games list the supported names and create nothing.
        with self.assertRaises(ActionError) as ctx:
            await self.plugin.room_link_multi(self.fixture.event("/play_multi"), "number")
        self.assertIn("多人大桌目前支持", str(ctx.exception))
        self.assertIn("斗兽棋", str(ctx.exception))
        self.assertEqual(self.plugin.state.rooms, {})

        # /play_multi gomoku (alias accepted) opens a lobby with a shared ticket.
        message = await self.plugin.room_link_multi(self.fixture.event("/play_multi gomoku"), "五子棋")
        self.assertIn("多人大桌", message)
        self.assertIn("共享链接", message)
        url = message.split("/#", 1)[1].split()[0].strip()
        lobby = self.room()
        self.assertEqual((lobby.mode, lobby.phase, lobby.game), ("pvp", "invite", "gomoku"))
        self.assertEqual(lobby.seats, [])
        self.assertEqual((lobby.player_id, lobby.player_name), ("", ""))
        multi_access = next(a for a in self.plugin.state.accesses.values()
                            if a.multi and a.invitation == lobby.uid)
        self.assertEqual(multi_access.game, "gomoku")

        # Calling again (command or model tool) reuses the table and issues
        # another shared ticket for the same lineage instead of a new room.
        tool_reply = await self.plugin.model_turn(self.fixture.event("叫上朋友一起玩五子棋"), "multi", "gomoku")
        self.assertIn("还开着", tool_reply)
        self.assertIn("/#", tool_reply)
        self.assertEqual(len(self.plugin.state.rooms), 1)
        self.assertEqual(self.room().uid, lobby.uid)
        tickets = [a for a in self.plugin.state.accesses.values()
                   if a.multi and a.invitation == lobby.ticket]
        self.assertEqual(len(tickets), 2)
        self.assertTrue(all(not a.player_id for a in tickets))

        # While a PvP table exists, /play (solo) is refused; /play_multi with a
        # bad game is still a friendly supported-list error.
        with self.assertRaises(ActionError) as ctx:
            await self.plugin.room_link(self.fixture.event("/play"))
        self.assertIn("多人大桌", str(ctx.exception))
        tool_bad = await self.plugin.model_turn(self.fixture.event("开多人麻将"), "multi", "mahjong")
        self.assertIn("多人大桌目前支持", tool_bad)
        # Multi with no game still returns the existing table link.
        tool_existing = await self.plugin.model_turn(self.fixture.event("开大桌"), "multi", "")
        self.assertIn("/#", tool_existing)
        self.assertEqual(len(self.plugin.state.rooms), 1)
        self.assertIn("multi", self.plugin.model_turn.__doc__ or "")

        # A solo room in the same chat blocks /play_multi, and /play still works.
        self.plugin.state.rooms.clear()
        solo_client = await self.new_client()
        solo_url = await self.plugin.room_link(self.fixture.event("/play"), "number")
        self.assertIn("/#", solo_url)
        solo_token = solo_url.split("/#", 1)[1]
        self.assertIsNone((await self.login(solo_client, solo_token, "solo-browser-ffff"))["room"])
        started_solo, _ = await self.action(solo_client, "start", "number")
        self.assertEqual(started_solo["room"]["game"], "number")
        self.assertFalse(started_solo["room"].get("pvp", False))
        solo_room = self.room()
        self.assertEqual(solo_room.mode, "solo")
        with self.assertRaises(ActionError) as ctx:
            await self.plugin.room_link_multi(self.fixture.event("/play_multi"), "gomoku")
        self.assertIn("其他玩法", str(ctx.exception))
        self.assertIs(self.room(), solo_room)
        # The solo path still works exactly as before via /play_web.
        results = [result async for result in self.plugin.web_room(self.fixture.event("/play_web"))]
        self.assertTrue(results)

        # A fresh chat (no room) can open a multi table through the model tool.
        other = self.fixture.event("来一桌好友五子棋", group="fresh-table")
        reply = await self.plugin.model_turn(other, "multi", "gomoku")
        self.assertIn("多人大桌", reply)
        self.assertIn("/#", reply)
        fresh = self.plugin.state.rooms["test:group:fresh-table"]
        self.assertEqual((fresh.mode, fresh.phase, fresh.game), ("pvp", "invite", "gomoku"))

        # With no PvP game enabled, the error dynamically lists the known PvP games
        # (8 in 0.32: 5 board games + number_bomb + memory_duel + dots_boxes).
        self.plugin.state.rooms.clear()
        original_games = self.plugin.config.get("games")
        self.plugin.config["games"] = ["number"]
        try:
            with self.assertRaises(ActionError) as ctx:
                await self.plugin.room_link_multi(self.fixture.event("/play_multi"), "gomoku")
            message = str(ctx.exception)
            self.assertIn("没有开放可多人对战", message)
            for name in ("五子棋", "中国象棋", "四子棋", "黑白棋", "斗兽棋", "数字炸弹", "记忆对决", "点格棋"):
                self.assertIn(name, message)
        finally:
            if original_games is None:
                self.plugin.config.pop("games", None)
            else:
                self.plugin.config["games"] = original_games

    # ---------------------------------------------------- persistence / reload
    async def test_pvp_state_roundtrips_and_legacy_saves_stay_solo(self):
        table = await self.start_gomoku()
        c0, c1, c2 = table["c0"], table["c1"], table["c2"]
        await self.action(c0, "move", json.dumps({"x": 7, "y": 7}))
        await self.plugin.persist()
        saved = json.loads(self.plugin.store.path.read_text(encoding="utf-8"))
        room_data = saved["rooms"][self.origin]
        self.assertEqual(room_data["mode"], "pvp")
        self.assertEqual(room_data["seats"], self.room().seats)
        self.assertEqual(room_data["ticket"], table["lobby"].ticket)
        # Access flags are persisted: shared ticket vs seats vs spectator.
        flags = [(a["multi"], a["spectator"], a["invitation"]) for a in saved["accesses"].values()]
        self.assertIn((True, False, table["lobby"].ticket), flags)
        self.assertIn((False, True, table["lobby"].ticket), flags)
        self.assertGreaterEqual(sum(1 for item in flags if item[:2] == (False, False)), 2)

        reloaded = PlayState.from_dict(saved)
        loaded_room = reloaded.rooms[self.origin]
        self.assertEqual(loaded_room.mode, "pvp")
        self.assertEqual(loaded_room.seats, self.room().seats)
        self.assertEqual(loaded_room.ticket, table["lobby"].ticket)
        self.assertTrue(any(a.multi for a in reloaded.accesses.values()))
        self.assertTrue(any(a.spectator for a in reloaded.accesses.values()))
        # Swapping in the reloaded state keeps every existing cookie working.
        self.plugin.state = reloaded
        s0, s1, s2 = await self.state(c0), await self.state(c1), await self.state(c2)
        self.assertEqual(s0["room"]["my_seat"], 0)
        self.assertEqual(s1["room"]["my_seat"], 1)
        self.assertTrue(s2["room"]["spectator"])
        self.assertEqual(s1["room"]["view"]["move_count"], 1)
        self.assertEqual(s1["room"]["my_turn"], True)
        # The moved game keeps working after the reload (seat 1 moves now).
        moved, _ = await self.action(c1, "move", json.dumps({"x": 8, "y": 8}))
        self.assertEqual(moved["room"]["view"]["move_count"], 2)

        # Legacy save (all new keys stripped) loads as solo with flags off.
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

    async def test_pvp_expiry_pauses_and_keeps_both_seats_and_access_working(self):
        table = await self.start_gomoku()
        c0, c1, c2 = table["c0"], table["c1"], table["c2"]
        room = self.room()
        # Expire the idle clock: a PvP playing room is parked as paused, seats stay.
        room.expires = time.time() - 1
        self.assertIn(self.origin, self.plugin.state.expire(time.time(), self.plugin.game_registry))
        self.assertEqual(room.phase, "paused")
        self.assertEqual(len(room.seats), 2)
        self.assertEqual(room.ai_due, 0)
        self.assertEqual(self.plugin.ai_tasks, {})
        s0, s1, s2 = await self.state(c0), await self.state(c1), await self.state(c2)
        self.assertEqual(s0["room"]["phase"], "paused")
        self.assertFalse(s0["room"]["my_turn"])
        self.assertIsNone(s0["room"]["turn_seat"])
        self.assertEqual(s1["room"]["my_seat"], 1)
        self.assertFalse(s1["room"]["my_turn"])
        self.assertTrue(s2["room"]["spectator"])
        # Either seat can resume the parked table.
        resumed, _ = await self.action(c1, "resume")
        self.assertEqual(resumed["room"]["phase"], "playing")
        self.assertEqual(resumed["room"]["turn_seat"], 0)
        self.assertTrue((await self.state(c0))["room"]["my_turn"])
        await self.action(c0, "move", json.dumps({"x": 7, "y": 7}))
        self.assertEqual(self.room().data["moves"], [{"x": 7, "y": 7, "color": 1}])


if __name__ == "__main__":
    unittest.main()
