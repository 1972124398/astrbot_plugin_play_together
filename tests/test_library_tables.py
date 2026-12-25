"""0.33.0 core: create_table from the web library + snapshot.games[].pvp.

Covers the new `create_table` action end-to-end over real HTTP: PvP and party
lobby creation with the caller as seat 0, the issued shared ticket / invite_url,
joining/filling/watching, start/again/rename/records, validation and permissions,
active-room conflicts, idempotent replay/concurrency, old-ticket isolation and
clearing an older `previous` on the new table.  Also checks the per-item `pvp`
flag of the web snapshot catalog while framework.catalog() stays unchanged.
"""

import asyncio
import importlib.util
import json
import sys
import time
import unittest
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_play_together.framework import PVP_GAMES, catalog  # noqa: E402
from astrbot_plugin_play_together.state import PlayState  # noqa: E402

AVAILABLE = all(importlib.util.find_spec(name) is not None for name in ("astrbot", "aiohttp"))
if AVAILABLE:
    import aiohttp  # noqa: E402
    import test_plugin as fixtures  # noqa: E402
    from astrbot_plugin_play_together.framework import ActionError  # noqa: E402


def token_of(url):
    return url.split("/#", 1)[1].split()[0].strip()


@unittest.skipUnless(AVAILABLE, "Requires AstrBot SDK and aiohttp")
class LibraryTableTests(unittest.IsolatedAsyncioTestCase):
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
        self.default_scope = "test:FriendMessage:person"
        self.origin = self.default_scope

    # -------------------------------------------------------------- helpers
    async def new_client(self):
        client = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True))
        self.addAsyncCleanup(client.close)
        return client

    async def post_json(self, client, path, body, cookies=None):
        async with client.post(self.base + path, json=body, cookies=cookies) as response:
            return response.status, await response.json()

    async def login(self, client, token, client_id=None, expected=200):
        payload = {"token": token}
        if client_id is not None:
            payload["client"] = client_id
        status, data = await self.post_json(client, "/api/session", payload)
        self.assertEqual(status, expected, data)
        return data

    async def raw_login(self, token, client_id=None, expected=200):
        async with aiohttp.ClientSession() as session:
            payload = {"token": token}
            if client_id is not None:
                payload["client"] = client_id
            status, data = await self.post_json(session, "/api/session", payload)
            self.assertEqual(status, expected, data)
            return data

    async def state(self, client):
        async with client.get(self.base + "/api/state") as response:
            data = await response.json()
            self.assertEqual(response.status, 200, data)
            return data

    async def action(self, client, action, value="", *, expected=200, body=None):
        """Normal actions wait for an idle snapshot; expected errors are instant."""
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
                status, data = await self.post_json(client, "/api/action", body)
                if expected == 200 and status == 409 and "我还在接上一步" in data.get("error", "") and attempt < 29:
                    await asyncio.sleep(0.06)
                    continue
                self.assertEqual(status, expected, data)
                return data, body
            self.fail(f"action {action} never became idle")
        status, data = await self.post_json(client, "/api/action", body)
        self.assertEqual(status, expected, data)
        return data, body

    def room(self, scope=None):
        return self.plugin.state.rooms[scope or self.default_scope]

    def assert_error(self, data, fragment):
        self.assertIn(fragment, data.get("error", ""), data)

    async def personal(self, group="", client_id=None):
        """Personal (non-multi) access from a /play link, with no room created."""
        event = self.fixture.event("/play", group=group)
        url = await self.plugin.room_link(event, "number")
        client = await self.new_client()
        state = await self.login(client, token_of(url))
        scope = self.plugin.runtime.event_scope(event)
        self.assertIsNone(state["room"])
        return client, scope, state

    # ================================================ create_table: PvP flow
    async def test_create_table_pvp_full_flow_with_rename_start_records_again(self):
        c0, scope, before = await self.personal()
        self.assertIsNone(before["room"])
        created, create_body = await self.action(c0, "create_table", json.dumps({"mode": "pvp", "game": "gomoku"}))
        room = created["room"]
        self.assertEqual((room["pvp"], room.get("party", False), room["mode"], room["phase"], room["game"]),
                         (True, False, "pvp", "invite", "gomoku"))
        self.assertEqual(room["my_seat"], 0)
        self.assertEqual(room["seats"], [{"seat": 0, "name": "玩家 1"}])
        self.assertEqual(room["ticket"], room["id"])
        self.assertEqual(self.room(scope).ticket, self.room(scope).uid)
        self.assertEqual(self.room(scope).seats,
                         [{"seat": 0, "player_id": self.room(scope).seats[0]["player_id"], "name": "玩家 1"}])
        creator_pid = self.room(scope).seats[0]["player_id"]
        self.assertTrue(creator_pid)
        self.assertEqual(self.room(scope).player_id, creator_pid)
        self.assertEqual(self.room(scope).player_name, "玩家 1")
        self.assertEqual(self.room(scope).revision, 0)
        url = created["invite_url"]
        self.assertTrue(url.startswith(self.base + "/#"), url)
        _, ticket = self.plugin.web.access(token_of(url))
        self.assertTrue(ticket.multi)
        self.assertEqual((ticket.invitation, ticket.game, ticket.player_id), (self.room(scope).uid, "gomoku", ""))
        self.assertEqual((ticket.scope, ticket.origin), (scope, self.origin))
        # A new table is NOT a finished room: no records/bests/AI are touched.
        target0 = self.plugin.state.targets.get(self.origin)
        self.assertTrue(target0 is None or target0.game_records == {})
        self.assertEqual(self.plugin.ai_tasks, {})

        # One seat is not enough to start (existing friendly 409).
        data, _ = await self.action(c0, "start", "gomoku", expected=409)
        self.assert_error(data, "还差一位")
        # Creator may rename in the lobby before friends join.
        renamed, _ = await self.action(c0, "rename_seat", "阿青")
        self.assertEqual(renamed["room"]["seats"], [{"seat": 0, "name": "阿青"}])
        self.assertEqual(self.room(scope).player_name, "阿青")

        # A new browser opens the invite_url -> seat 1; another -> watcher.
        c1, c2 = await self.new_client(), await self.new_client()
        seat1 = await self.login(c1, token_of(url), "library-pvp-seat-one")
        self.assertEqual((seat1["room"]["my_seat"], seat1["player"]), (1, "玩家 2"))
        self.assertTrue(seat1["can_start"])
        watch = await self.login(c2, token_of(url), "library-pvp-watcher")
        self.assertTrue(watch["room"]["spectator"])
        self.assertIsNone(watch["room"]["my_seat"])
        self.assertFalse(watch["can_start"])

        # Any seat starts: seat 1 (not the creator) clicks 开始游戏.
        started, _ = await self.action(c1, "start", "gomoku")
        self.assertEqual((started["room"]["pvp"], started["room"]["phase"]), (True, "playing"))
        self.assertEqual(started["room"]["view"]["seat_names"], ["阿青", "玩家 2"])
        self.assertIn("阿青", started["room"]["last_reply"])
        self.assertIn("玩家 2", started["room"]["last_reply"])
        self.assertEqual(self.room(scope).data["seat_names"], ["阿青", "玩家 2"])
        self.assertEqual(self.room(scope).ticket, room["ticket"])

        # Play a real turn: seat 0 moves, seat 1 concedes -> seat 0 wins.
        await self.action(c0, "move", json.dumps({"x": 7, "y": 7}))
        done, _ = await self.action(c1, "concede")
        self.assertEqual(done["previous"]["outcome"], "bot_won")     # mirrored for seat 1
        s0, s1, sw = await self.state(c0), await self.state(c1), await self.state(c2)
        self.assertIsNone(s0["room"])
        self.assertEqual(s0["previous"]["outcome"], "user_won")
        self.assertEqual(s0["previous"]["seats"], [{"seat": 0, "name": "阿青"}, {"seat": 1, "name": "玩家 2"}])
        self.assertEqual(s1["previous"]["outcome"], "bot_won")     # mirrored for seat 1
        zero_party = {"party_played": 0, "party_wins": 0, "party_losses": 0, "party_draws": 0, "party_completed": 0}
        self.assertEqual(s0["game_records"]["gomoku"],
                         {"played": 1, "wins": 1, "losses": 0, "draws": 0, "completed": 0,
                          "pvp_played": 1, "pvp_wins": 1, "pvp_losses": 0, "pvp_draws": 0, **zero_party})
        self.assertEqual(s1["game_records"]["gomoku"],
                         {"played": 1, "wins": 0, "losses": 1, "draws": 0, "completed": 0,
                          "pvp_played": 1, "pvp_wins": 0, "pvp_losses": 1, "pvp_draws": 0, **zero_party})
        self.assertEqual(sw["game_records"], {})
        self.assertTrue(sw["previous"]["spectator"])
        self.assertEqual(sw["previous"]["outcome"], "user_won")

        # Watcher cannot "again"; seat 1 can and the same two seats/names/ticket stay.
        data, _ = await self.action(c2, "again", "gomoku", expected=403)
        self.assert_error(data, "先观战")
        again, _ = await self.action(c1, "again", "gomoku")
        self.assertEqual((again["room"]["pvp"], again["room"]["phase"], again["room"]["game"]),
                         (True, "playing", "gomoku"))
        self.assertEqual(again["room"]["seats"], [{"seat": 0, "name": "阿青"}, {"seat": 1, "name": "玩家 2"}])
        self.assertEqual(again["room"]["ticket"], room["ticket"])
        self.assertNotEqual(again["room"]["id"], room["id"])
        self.assertEqual(self.room(scope).data["seat_names"], ["阿青", "玩家 2"])
        # Stop the rematch: no extra record, no winner_seat.
        stopped, _ = await self.action(c0, "stop")
        self.assertEqual(stopped["previous"]["outcome"], "stopped")
        self.assertIsNone(stopped["previous"]["winner_seat"])
        s0 = await self.state(c0)
        self.assertEqual(s0["game_records"]["gomoku"]["pvp_played"], 1)
        self.assertEqual(s0["game_records"]["gomoku"]["pvp_wins"], 1)

    # ================================================ create_table: party flow
    async def test_create_table_party_full_flow_dict_value_fill_spectate_records(self):
        c0, scope, _ = await self.personal()
        c1, c2, c3, c4 = [await self.new_client() for _ in range(4)]
        # value may be a real JSON object (dict) as well as a JSON string.
        body = {"action": "create_table", "value": {"mode": "party", "game": "gumoku"}, "id": uuid.uuid4().hex,
                "room_id": None, "revision": None}
        status, data = await self.post_json(c0, "/api/action", body)
        self.assertEqual(status, 400, data)          # typo/unknown game: no room created
        self.assertNotIn(scope, self.plugin.state.rooms)
        body["value"] = {"mode": "party", "game": "number"}
        body["id"] = uuid.uuid4().hex
        status, created = await self.post_json(c0, "/api/action", body)
        self.assertEqual(status, 200, created)
        room = created["room"]
        self.assertEqual((room["party"], room["pvp"], room["mode"], room["phase"], room["game"]),
                         (True, False, "party", "invite", "number"))
        self.assertEqual(room["my_seat"], 0)
        self.assertEqual(room["seats"], [{"seat": 0, "name": "玩家 1"}])
        url = created["invite_url"]
        self.assertTrue(url.startswith(self.base + "/#"))
        ticket = token_of(url)
        self.assertEqual(self.room(scope).ticket, self.room(scope).uid)

        # Three friends join via the fresh shared ticket -> seats 1..3; 5th+ watch.
        s1 = await self.login(c1, ticket, "library-party-seat-one")
        s2 = await self.login(c2, ticket, "library-party-seat-two")
        s3 = await self.login(c3, ticket, "library-party-seat-three")
        self.assertEqual([s1["room"]["my_seat"], s2["room"]["my_seat"], s3["room"]["my_seat"]], [1, 2, 3])
        self.assertEqual([s1["player"], s2["player"], s3["player"]], ["玩家 2", "玩家 3", "玩家 4"])
        watcher = await self.login(c4, ticket, "library-party-watcher")
        self.assertTrue(watcher["room"]["spectator"])
        self.assertIsNone(watcher["room"]["my_seat"])
        self.assertEqual(len(self.room(scope).seats), 4)

        # Non-seat0 starts; any member can act for the team.
        started, _ = await self.action(c2, "start", "number")
        self.assertEqual((started["room"]["party"], started["room"]["phase"]), (True, "playing"))
        self.assertTrue(started["room"]["my_seat"] == 2)
        self.room(scope).data["answer"] = 9
        finished, _ = await self.action(c1, "move", "9")      # seat 1 guesses the answer
        self.assertEqual(finished["previous"]["outcome"], "user_won")
        self.assertTrue(finished["previous"]["party"])
        self.assertEqual(finished["previous"]["seats"],
                         [{"seat": 0, "name": "玩家 1"}, {"seat": 1, "name": "玩家 2"},
                          {"seat": 2, "name": "玩家 3"}, {"seat": 3, "name": "玩家 4"}])
        for client in (c0, c1, c2, c3):
            state = await self.state(client)
            self.assertEqual(state["game_records"]["number"],
                             {"played": 1, "wins": 1, "losses": 0, "draws": 0, "completed": 0,
                              "pvp_played": 0, "pvp_wins": 0, "pvp_losses": 0, "pvp_draws": 0,
                              "party_played": 1, "party_wins": 1, "party_losses": 0, "party_draws": 0,
                              "party_completed": 0})
            self.assertTrue(state["previous"]["party"])
        self.assertEqual((await self.state(c4))["game_records"], {})
        self.assertTrue((await self.state(c4))["previous"]["spectator"])

        # Any seat rematches: 4 seats/game/ticket preserved, records not double-counted.
        again, _ = await self.action(c3, "again", "number")
        self.assertEqual((again["room"]["party"], again["room"]["phase"], again["room"]["game"]),
                         (True, "playing", "number"))
        self.assertEqual(len(again["room"]["seats"]), 4)
        self.assertEqual(again["room"]["ticket"], room["ticket"])
        self.assertNotEqual(again["room"]["id"], room["id"])
        self.assertEqual((await self.state(c0))["game_records"]["number"]["party_played"], 1)
        self.room(scope).data["answer"] = 4
        lost, _ = await self.action(c0, "concede")            # any member may concede the team
        self.assertEqual(lost["previous"]["outcome"], "bot_won")
        for client in (c0, c1, c2, c3):
            stats = (await self.state(client))["game_records"]["number"]
            self.assertEqual((stats["played"], stats["wins"], stats["losses"]), (2, 1, 1))
            self.assertEqual((stats["party_played"], stats["party_wins"], stats["party_losses"]), (2, 1, 1))
            self.assertEqual(stats["pvp_played"], 0)
        # stop/expire never counts.
        again2, _ = await self.action(c1, "again", "number")
        self.assertEqual(again2["room"]["party"], True)
        await self.action(c0, "stop")
        self.assertEqual((await self.state(c1))["game_records"]["number"]["party_played"], 2)
        self.assertEqual((await self.state(c1))["previous"]["outcome"], "stopped")

    # ====================================== validation / permission / 409s
    async def test_create_table_validation_permissions_and_active_room_conflicts(self):
        c0, scope, _ = await self.personal()
        before_accesses = len(self.plugin.state.accesses)
        invalid = [
            "", "{", "[]", "123", "true", "null", json.dumps({"mode": "solo", "game": "gomoku"}),
            json.dumps({"mode": "PVP", "game": "gomoku"}), json.dumps({"mode": "pvp", "game": "number"}),
            json.dumps({"mode": "pvp", "game": "不存在"}), json.dumps({"mode": "party"}),
            json.dumps({"mode": "party", "game": ""}), json.dumps({"mode": "pvp", "game": ["gomoku"]}),
        ]
        for value in invalid:
            data, _ = await self.action(c0, "create_table", value, expected=400)
            self.assertTrue(data.get("error"), (value, data))
            self.assertNotIn(scope, self.plugin.state.rooms)
            self.assertEqual(len(self.plugin.state.accesses), before_accesses, value)
        # A non-string, non-dict JSON value (int/bool/list) is refused by the type guard.
        for value in (123, True, ["pvp", "gomoku"]):
            body = {"action": "create_table", "value": value, "id": uuid.uuid4().hex,
                    "room_id": None, "revision": None}
            status, data = await self.post_json(c0, "/api/action", body)
            self.assertEqual(status, 400, (value, data))
            self.assertNotIn(scope, self.plugin.state.rooms)
        # A disabled game cannot be opened as either mode.
        original_games = self.plugin.config.get("games")
        self.plugin.config["games"] = ["number"]
        try:
            for mode in ("pvp", "party"):
                data, _ = await self.action(c0, "create_table", json.dumps({"mode": mode, "game": "gomoku"}), expected=400)
                self.assertTrue(data.get("error"))
                self.assertNotIn(scope, self.plugin.state.rooms)
        finally:
            if original_games is None:
                self.plugin.config.pop("games", None)
            else:
                self.plugin.config["games"] = original_games

        # No player_id personal access -> 403 (construct the access directly: the
        # normal /api/session login refuses an empty player_id personal access).
        import hashlib
        import secrets
        from astrbot_plugin_play_together.state import WebAccess
        guest_token = secrets.token_urlsafe(32)
        self.plugin.state.accesses[hashlib.sha256(guest_token.encode()).hexdigest()] = WebAccess(
            self.origin, self.origin, "", "游客", time.time() + 3600)
        async with aiohttp.ClientSession() as raw:
            status, data = await self.post_json(
                raw, "/api/action",
                {"action": "create_table", "value": json.dumps({"mode": "party", "game": "number"}),
                 "id": uuid.uuid4().hex, "room_id": None, "revision": None},
                cookies={"play_room": guest_token})
        self.assertEqual(status, 403, data)
        self.assertTrue(data.get("error"))
        self.assertNotIn(scope, self.plugin.state.rooms)

        # Existing active SOLO room -> 409.
        solo = await self.new_client()
        solo_url = await self.plugin.room_link(self.fixture.event("/play"), "number")
        await self.login(solo, token_of(solo_url))
        await self.action(solo, "start", "number")
        data, _ = await self.action(c0, "create_table", json.dumps({"mode": "party", "game": "gomoku"}), expected=409)
        self.assertTrue(data.get("error"))
        self.assertEqual(self.room(scope).mode, "solo")
        self.plugin.state.rooms.clear()

        # Existing active PvP lobby -> 409 for the creator AND for any other access.
        created, _ = await self.action(c0, "create_table", json.dumps({"mode": "pvp", "game": "gomoku"}))
        url = created["invite_url"]
        first_uid = self.room(scope).uid
        data, _ = await self.action(c0, "create_table", json.dumps({"mode": "party", "game": "number"}), expected=409)
        self.assertIn("进行", data["error"])
        peer_url = self.plugin.web.issue(self.origin, self.origin, "peer-player", "朋友")
        peer = await self.new_client()
        await self.login(peer, token_of(peer_url))
        data, _ = await self.action(peer, "create_table", json.dumps({"mode": "pvp", "game": "gomoku"}), expected=409)
        self.assertTrue(data.get("error"))
        self.assertEqual(self.room(scope).uid, first_uid)
        self.assertEqual(self.room(scope).mode, "pvp")

        # Shared ticket is never an acting identity (403 before any create logic).
        async with aiohttp.ClientSession() as raw:
            status, data = await self.post_json(
                raw, "/api/action",
                {"action": "create_table", "value": json.dumps({"mode": "party", "game": "number"}),
                 "id": uuid.uuid4().hex, "room_id": None, "revision": None},
                cookies={"play_room": token_of(url)})
            self.assertEqual(status, 403, data)
        self.assertEqual(self.room(scope).uid, first_uid)

        # Fill the PvP table and start: a spectator cannot create a table either.
        c1, c2 = await self.new_client(), await self.new_client()
        await self.login(c1, token_of(url), "library-guard-seat-one")
        watcher = await self.login(c2, token_of(url), "library-guard-watcher")
        self.assertTrue(watcher["room"]["spectator"])
        await self.action(c0, "start", "gomoku")
        playing_uid = self.room(scope).uid
        self.assertNotEqual(playing_uid, first_uid)              # start creates a new playing room
        self.assertEqual(self.room(scope).ticket, first_uid)      # ticket lineage = lobby uid
        data, _ = await self.action(c2, "create_table", json.dumps({"mode": "party", "game": "number"}), expected=403)
        self.assertIn("先观战", data["error"])
        self.assertEqual(self.room(scope).uid, playing_uid)
        # A seated member also cannot open a second table while this one is live.
        data, _ = await self.action(c1, "create_table", json.dumps({"mode": "pvp", "game": "gomoku"}), expected=409)
        self.assertIn("进行", data["error"])
        self.assertEqual(self.room(scope).uid, playing_uid)

    # ============================ idempotency / concurrency / replay / tickets
    async def test_create_table_idempotent_concurrent_replay_and_old_ticket_isolation(self):
        c0, scope, _ = await self.personal()
        c1, watcher_client = await self.new_client(), await self.new_client()
        body = {"action": "create_table", "value": json.dumps({"mode": "pvp", "game": "gomoku"}),
                "id": uuid.uuid4().hex, "room_id": None, "revision": None}
        accesses = len(self.plugin.state.accesses)
        status, first = await self.post_json(c0, "/api/action", body)
        self.assertEqual(status, 200, first)
        uid, url = first["room"]["id"], first["invite_url"]
        self.assertEqual(len(self.plugin.state.accesses), accesses + 1)      # one shared ticket
        self.assertEqual(self.room(scope).uid, uid)
        # Replay same id: same room, same URL, no new ticket/room.
        status, replay = await self.post_json(c0, "/api/action", body)
        self.assertEqual(status, 200, replay)
        self.assertEqual((replay["room"]["id"], replay["invite_url"]), (uid, url))
        self.assertEqual(len(self.plugin.state.accesses), accesses + 1)
        self.assertEqual(len(self.plugin.state.rooms), 1)
        # Same id with a DIFFERENT payload must not create a new room (receipt wins).
        different = {**body, "value": json.dumps({"mode": "party", "game": "number"})}
        status, same_id = await self.post_json(c0, "/api/action", different)
        self.assertEqual(status, 200, same_id)
        self.assertEqual((same_id["room"]["id"], same_id["room"]["mode"], same_id["room"]["game"]), (uid, "pvp", "gomoku"))
        self.assertEqual(len(self.plugin.state.rooms), 1)
        self.assertEqual(len(self.plugin.state.accesses), accesses + 1)

        # Fill + start, then replay the original create body: same URL (same ticket), no new ticket.
        await self.login(c1, token_of(url), "library-replay-seat-one")
        watcher = await self.login(watcher_client, token_of(url), "library-replay-watcher")
        self.assertTrue(watcher["room"]["spectator"])
        await self.action(c0, "start", "gomoku")
        status, replay_playing = await self.post_json(c0, "/api/action", body)
        self.assertEqual(status, 200, replay_playing)
        self.assertTrue(replay_playing["room"]["pvp"])
        # start replaces the lobby with a new playing room (new uid) on the SAME
        # ticket lineage (ticket == lobby uid); the replay still returns the URL.
        self.assertEqual(replay_playing["room"]["ticket"], uid)
        self.assertNotEqual(replay_playing["room"]["id"], uid)
        self.assertEqual(replay_playing.get("invite_url"), url)
        # +1 shared ticket, +1 for seat 1's browser, +1 for the watcher's browser.
        self.assertEqual(len(self.plugin.state.accesses), accesses + 3)

        # Finish: the old room is gone; replay returns no stale URL and creates nothing.
        await self.action(c0, "concede")
        status, replay_done = await self.post_json(c0, "/api/action", body)
        self.assertEqual(status, 200, replay_done)
        self.assertIsNone(replay_done["room"])
        self.assertNotIn("invite_url", replay_done)
        self.assertEqual(len(self.plugin.state.rooms), 0)
        self.assertEqual(len(self.plugin.state.accesses), accesses + 3)

        # A new table (new id, new ticket) hides the old result and isolates old ticket/seats.
        new_body = {"action": "create_table", "value": json.dumps({"mode": "party", "game": "number"}),
                    "id": uuid.uuid4().hex, "room_id": None, "revision": None}
        status, fresh = await self.post_json(c0, "/api/action", new_body)
        self.assertEqual(status, 200, fresh)
        fresh_uid, fresh_url = fresh["room"]["id"], fresh["invite_url"]
        self.assertNotEqual(fresh_uid, uid)
        self.assertNotEqual(fresh["room"]["ticket"], uid)        # new table = new ticket lineage
        self.assertEqual(self.room(scope).ticket, fresh["room"]["ticket"])
        old_ticket = token_of(url)
        data = await self.raw_login(old_ticket, "library-old-ticket-after-new-table", expected=401)
        self.assertIn("多人", data["error"])
        # Old watcher cookie and old seat cookie must not see the new lobby/old previous.
        for client in (watcher_client, c1):
            state = await self.state(client)
            self.assertIsNone(state["room"])
            self.assertIsNone(state["previous"])
            self.assertEqual(state["game_records"].get("gomoku", {}).get("pvp_played"), 1 if client is c1 else None)
        # Replaying the OLD create body on the new table: no new room, no old URL.
        status, old_replay = await self.post_json(c0, "/api/action", body)
        self.assertEqual(status, 200, old_replay)
        self.assertEqual(old_replay["room"]["id"], fresh_uid)
        self.assertEqual(old_replay["room"]["mode"], "party")
        self.assertNotIn("invite_url", old_replay)
        self.assertEqual(len(self.plugin.state.rooms), 1)
        # The fresh table's own URL still works.
        joined = await self.raw_login(token_of(fresh_url), "library-fresh-table-friend")
        self.assertEqual((joined["room"]["id"], joined["room"]["my_seat"], joined["player"]), (fresh_uid, 1, "玩家 2"))
        self.plugin.state.rooms.clear()

        # ---- concurrency: same action id -> exactly one room / one URL / one ticket
        g1 = self.fixture.event("/play", group="conc-same")
        g1_scope = self.plugin.runtime.event_scope(g1)
        g1_url = await self.plugin.room_link(g1, "number")
        ca = await self.new_client()
        await self.login(ca, token_of(g1_url))
        access_before = len(self.plugin.state.accesses)
        shared_body = {"action": "create_table", "value": json.dumps({"mode": "pvp", "game": "gomoku"}),
                       "id": uuid.uuid4().hex, "room_id": None, "revision": None}
        (sa, da), (sb, db) = await asyncio.gather(
            self.post_json(ca, "/api/action", shared_body), self.post_json(ca, "/api/action", shared_body))
        self.assertEqual((sa, sb), (200, 200), (da, db))
        self.assertEqual(da["invite_url"], db["invite_url"])
        self.assertEqual(da["room"]["id"], db["room"]["id"])
        self.assertEqual(len(self.plugin.state.rooms), 1)
        self.assertEqual(self.room(g1_scope).uid, da["room"]["id"])
        self.assertEqual(len(self.plugin.state.accesses), access_before + 1)
        self.plugin.state.rooms.clear()

        # ---- concurrency: different action ids -> one 200, the other 409, one room.
        g2 = self.fixture.event("/play", group="conc-diff")
        g2_scope = self.plugin.runtime.event_scope(g2)
        g2_url = await self.plugin.room_link(g2, "number")
        cb = await self.new_client()
        await self.login(cb, token_of(g2_url))
        bodies = [{"action": "create_table", "value": json.dumps({"mode": "party", "game": "number"}),
                   "id": uuid.uuid4().hex, "room_id": None, "revision": None} for _ in range(2)]
        (sx, dx), (sy, dy) = await asyncio.gather(
            self.post_json(cb, "/api/action", bodies[0]), self.post_json(cb, "/api/action", bodies[1]))
        self.assertEqual(sorted([sx, sy]), [200, 409], (dx, dy))
        self.assertEqual(len(self.plugin.state.rooms), 1)
        self.assertEqual(self.room(g2_scope).mode, "party")
        self.assertEqual(self.room(g2_scope).seats[0]["player_id"], self.room(g2_scope).seats[0]["player_id"])
        self.assertEqual(len(self.room(g2_scope).seats), 1)

    # ====================== previous / expiry behaviour + snapshot games pvp
    async def test_create_table_clears_previous_and_expired_lobby_does_not_resurrect_it(self):
        c0, scope, _ = await self.personal()
        # First finish a solo game: previous + records exist.
        await self.action(c0, "start", "number")
        self.room(scope).data["answer"] = 7
        done, _ = await self.action(c0, "move", "7")
        self.assertEqual(done["previous"]["outcome"], "user_won")
        self.assertEqual(done["game_records"]["number"]["wins"], 1)
        target = self.plugin.state.targets[self.origin]
        old_prev_id = target.last_room_id
        records_before = json.loads(json.dumps(target.game_records))
        bests_before = json.loads(json.dumps(target.game_bests))
        self.assertTrue(target.last_room)

        # create_table is allowed when the only "previous" is a finished solo game.
        created, _ = await self.action(c0, "create_table", json.dumps({"mode": "party", "game": "gomoku"}))
        self.assertEqual((created["room"]["party"], created["room"]["phase"]), (True, "invite"))
        self.assertIsNone(created.get("previous"))              # old result hidden by new lobby
        self.assertEqual(target.last_room, {})
        self.assertEqual(target.last_room_id, "")
        self.assertEqual(target.last_player, "")
        self.assertEqual(target.game_records, records_before)   # records untouched
        self.assertEqual(target.game_bests, bests_before)
        self.assertEqual((await self.state(c0))["game_records"]["number"]["wins"], 1)
        self.assertEqual((await self.state(c0))["game_records"]["number"]["party_played"], 0)

        # Lobby expires (nothing started): old previous must NOT resurrect.
        self.room(scope).expires = time.time() - 1
        removed = self.plugin.state.expire(time.time(), self.plugin.game_registry)
        self.assertIn(scope, removed)
        state = await self.state(c0)
        self.assertIsNone(state["room"])
        self.assertIsNone(state["previous"])
        self.assertEqual(state["game_records"]["number"]["wins"], 1)
        self.assertTrue(state["can_start"])
        self.assertEqual(self.plugin.state.targets[self.origin].last_room, {})

        # The creator can immediately open another table after the lobby expired.
        again, _ = await self.action(c0, "create_table", json.dumps({"mode": "pvp", "game": "gomoku"}))
        self.assertEqual((again["room"]["pvp"], again["room"]["phase"], again["room"]["game"]),
                         (True, "invite", "gomoku"))
        self.assertIsNone(again.get("previous"))

    async def test_snapshot_games_pvp_flag_and_old_command_paths_unchanged(self):
        c0, scope, state = await self.personal()
        games = state["games"]
        pvp_keys = {item["key"] for item in games if item.get("pvp") is True}
        self.assertEqual(pvp_keys, set(self.plugin.pvp_games()))
        self.assertEqual(len(pvp_keys), 11)
        self.assertTrue({"gomoku", "xiangqi", "connect_four", "reversi", "jungle_chess",
                         "number_bomb", "memory_duel", "dots_boxes", "checkers", "ultimate_ttt", "nine_morris"} <= pvp_keys)
        self.assertTrue(all(isinstance(item.get("pvp"), bool) for item in games))
        by_key = {item["key"]: item for item in games}
        self.assertFalse(by_key["number"]["pvp"])
        self.assertFalse(by_key["story"]["pvp"])
        # framework.catalog() (other callers) stays exactly as before: no pvp key.
        plain = catalog(self.plugin.games(), self.plugin.game_registry)
        self.assertTrue(plain)
        self.assertTrue(all("pvp" not in item for item in plain))
        # Disabled games disappear from the catalog/pvp set together.
        original_games = self.plugin.config.get("games")
        self.plugin.config["games"] = ["number", "dots_boxes"]
        try:
            restricted = await self.state(c0)
            self.assertEqual([item["key"] for item in restricted["games"]], ["number", "dots_boxes"])
            self.assertEqual({item["key"] for item in restricted["games"] if item["pvp"]}, {"dots_boxes"})
        finally:
            if original_games is None:
                self.plugin.config.pop("games", None)
            else:
                self.plugin.config["games"] = original_games

        # Old /play_multi and /play_party paths are unchanged: the command-issued
        # shared ticket seats the first opener as 玩家 1; no top-level invite_url.
        multi = await self.plugin.room_link_multi(self.fixture.event("/play_multi gomoku"), "gomoku")
        multi_token = multi.split("/#", 1)[1].split()[0].strip()
        c_multi = await self.new_client()
        s_multi = await self.login(c_multi, multi_token, "library-old-multi-path")
        self.assertEqual((s_multi["room"]["pvp"], s_multi["room"].get("party", False),
                          s_multi["room"]["phase"], s_multi["room"]["seats"]),
                         (True, False, "invite", [{"seat": 0, "name": "玩家 1"}]))
        self.assertNotIn("invite_url", s_multi)
        self.assertEqual(self.plugin.state.rooms[scope].ticket, self.plugin.state.rooms[scope].uid)
        self.plugin.state.rooms.clear()

        party = await self.plugin.room_link_party(self.fixture.event("/play_party gomoku"), "gomoku")
        party_token = party.split("/#", 1)[1].split()[0].strip()
        c_party = await self.new_client()
        s_party = await self.login(c_party, party_token, "library-old-party-path")
        self.assertEqual((s_party["room"]["party"], s_party["room"]["phase"], s_party["room"]["seats"]),
                         (True, "invite", [{"seat": 0, "name": "玩家 1"}]))
        self.assertNotIn("invite_url", s_party)


if __name__ == "__main__":
    unittest.main()
