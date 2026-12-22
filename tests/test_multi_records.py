"""0.32.0 multi-player core: invite_link, rename_seat and multi-mode records.

Pure state tests for the new flat pvp_*/party_* counters plus real HTTP tests
for the two new lobby actions (fresh shared ticket after a reload, nickname
editing) and for the snapshot records shape / accumulation / clearing.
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

from astrbot_plugin_play_together.state import (  # noqa: E402
    MULTI_RECORD_FIELDS, PARTY_RECORD_FIELDS, PVP_RECORD_FIELDS, PlayState, Room, Target,
    normalize_seat_name, record_count,
)

AVAILABLE = all(importlib.util.find_spec(name) is not None for name in ("astrbot", "aiohttp"))
if AVAILABLE:
    import aiohttp  # noqa: E402
    import test_plugin as fixtures  # noqa: E402
    from astrbot_plugin_play_together.framework import ActionError  # noqa: E402


def pvp_seats():
    return [{"seat": 0, "player_id": "p0", "name": "阿青"}, {"seat": 1, "player_id": "p1", "name": "小白"}]


def party_seats(count=4):
    names = ("阿青", "小白", "小禾", "阿远")
    return [{"seat": index, "player_id": f"p{index}", "name": names[index]} for index in range(count)]


def zero_multi():
    return {key: 0 for key in MULTI_RECORD_FIELDS}


class MultiRecordStateTests(unittest.TestCase):
    """Pure model: new footprint counters, mapping, normalisation, solo rules."""

    def test_pvp_footprint_mirrors_totals_and_has_no_completed(self):
        cases = {
            "user_won": ((("wins", 1), ("losses", 0), ("draws", 0), ("pvp_wins", 1), ("pvp_losses", 0), ("pvp_draws", 0)),
                         (("wins", 0), ("losses", 1), ("draws", 0), ("pvp_wins", 0), ("pvp_losses", 1), ("pvp_draws", 0))),
            "bot_won": ((("wins", 0), ("losses", 1), ("draws", 0), ("pvp_wins", 0), ("pvp_losses", 1), ("pvp_draws", 0)),
                        (("wins", 1), ("losses", 0), ("draws", 0), ("pvp_wins", 1), ("pvp_losses", 0), ("pvp_draws", 0))),
            "draw": ((("wins", 0), ("losses", 0), ("draws", 1), ("pvp_wins", 0), ("pvp_losses", 0), ("pvp_draws", 1)),
                     (("wins", 0), ("losses", 0), ("draws", 1), ("pvp_wins", 0), ("pvp_losses", 0), ("pvp_draws", 1))),
        }
        for outcome, (seat0, seat1) in cases.items():
            with self.subTest(outcome=outcome):
                state = PlayState()
                target = state.targets.setdefault("origin", Target())
                room = Room("scope", "origin", "gomoku", "ending", 1.0, 2.0,
                            mode="pvp", seats=pvp_seats(), outcome=outcome, player_id="p0")
                self.assertTrue(state.record_result(target, room))
                for owner, expectations in (("p0", seat0), ("p1", seat1)):
                    stats = target.game_records[owner]["gomoku"]
                    for key, value in expectations:
                        self.assertEqual(stats[key], value, (outcome, owner, key))
                    self.assertEqual(stats["played"], 1)
                    self.assertEqual(stats["completed"], 0)
                    self.assertEqual(stats["pvp_played"], 1)
                    self.assertNotIn("pvp_completed", stats)
                    self.assertFalse(any(key.startswith("party_") for key in stats))
                # Idempotent: room.recorded stops a repeated finish.
                self.assertFalse(state.record_result(target, room))
                self.assertFalse(state.record_result(target, room))
                for owner in ("p0", "p1"):
                    self.assertEqual(target.game_records[owner]["gomoku"]["pvp_played"], 1)
                    self.assertEqual(target.game_records[owner]["gomoku"]["played"], 1)
                state.finish(room, "结果", 5.0)
                for owner in ("p0", "p1"):
                    self.assertNotIn("gomoku", target.game_bests.get(owner, {}))

    def test_party_footprint_maps_every_solo_outcome_for_each_seat(self):
        cases = {
            "user_won": ("wins", "party_wins"), "puzzle_win": ("wins", "party_wins"),
            "chain_complete": ("wins", "party_wins"),
            "bot_won": ("losses", "party_losses"), "puzzle_over": ("losses", "party_losses"),
            "adventure_loss": ("losses", "party_losses"),
            "draw": ("draws", "party_draws"),
            "story_finished": ("completed", "party_completed"), "adventure_end": ("completed", "party_completed"),
            "web_finished": ("completed", "party_completed"), "divination_finished": ("completed", "party_completed"),
            "tarot_finished": ("completed", "party_completed"),
        }
        for outcome, (field, party_field) in cases.items():
            with self.subTest(outcome=outcome):
                state = PlayState()
                target = state.targets.setdefault("origin", Target())
                room = Room("scope", "origin", "story", "ending", 1.0, 2.0,
                            mode="party", seats=party_seats(), outcome=outcome, player_id="p0")
                self.assertTrue(state.record_result(target, room))
                for index in range(4):
                    stats = target.game_records[f"p{index}"]["story"]
                    self.assertEqual(stats[field], 1, (outcome, index, stats))
                    self.assertEqual(stats[party_field], 1, (outcome, index, stats))
                    self.assertEqual(stats["played"], 1)
                    self.assertEqual(stats["party_played"], 1)
                    self.assertFalse(any(key.startswith("pvp_") for key in stats))
                self.assertFalse(state.record_result(target, room))
                for index in range(4):
                    self.assertEqual(target.game_records[f"p{index}"]["story"]["party_played"], 1)

    def test_solo_and_unfinished_never_grow_multi_counters(self):
        state = PlayState()
        target = state.targets.setdefault("origin", Target())
        solo = Room("scope", "origin", "number", "ending", 1.0, 2.0, outcome="user_won", player_id="solo")
        self.assertTrue(state.record_result(target, solo))
        stats = target.game_records["solo"]["number"]
        self.assertEqual((stats["played"], stats["wins"]), (1, 1))
        for key in MULTI_RECORD_FIELDS:
            self.assertNotIn(key, stats)
        for outcome in ("stopped", "", "weird"):
            with self.subTest(mode="pvp", outcome=outcome):
                state = PlayState()
                target = state.targets.setdefault("origin", Target())
                room = Room("scope", "origin", "gomoku", "ending", 1.0, 2.0,
                            mode="pvp", seats=pvp_seats(), outcome=outcome, player_id="p0")
                self.assertFalse(state.record_result(target, room))
                self.assertEqual(target.game_records, {})
                self.assertTrue(room.recorded)
            with self.subTest(mode="party", outcome=outcome):
                state = PlayState()
                target = state.targets.setdefault("origin", Target())
                room = Room("scope", "origin", "gomoku", "ending", 1.0, 2.0,
                            mode="party", seats=party_seats(), outcome=outcome, player_id="p0")
                self.assertFalse(state.record_result(target, room))
                self.assertEqual(target.game_records, {})
                self.assertTrue(room.recorded)
        # Expire (idle stop) never counts either.
        state = PlayState()
        target = state.targets.setdefault("origin", Target())
        room = Room("scope", "origin", "gomoku", "paused", 1.0, 1.5, player_id="p0",
                    mode="pvp", seats=pvp_seats(), ticket="t", outcome="")
        state.rooms["scope"] = room
        state.expire(10.0)
        self.assertEqual(target.last_room["outcome"], "stopped")
        self.assertEqual(target.game_records, {})

    def test_record_count_clamps_and_corrupt_footprints_are_normalized(self):
        for bad in (True, False, "3", -2, 0, 1.5, None, [], {}):
            self.assertEqual(record_count(bad), 0, repr(bad))
        self.assertEqual(record_count(7), 7)
        self.assertEqual(record_count(10 ** 20), 10 ** 9)
        state = PlayState()
        target = state.targets.setdefault("origin", Target())
        target.game_records["p0"] = {"gomoku": {
            "played": 99, "wins": "x", "losses": -2, "draws": True, "completed": 1,
            "pvp_played": True, "pvp_wins": -4, "pvp_losses": "9", "pvp_draws": 2.5,
            "party_played": "5", "party_wins": 10 ** 20, "party_losses": None,
            "party_draws": True, "party_completed": 8,
        }}
        room = Room("scope", "origin", "gomoku", "ending", 1.0, 2.0,
                    mode="pvp", seats=[{"seat": 0, "player_id": "p0", "name": "甲"},
                                       {"seat": 1, "player_id": "p9", "name": "乙"}],
                    outcome="user_won", player_id="p0")
        self.assertTrue(state.record_result(target, room))
        stats = target.game_records["p0"]["gomoku"]
        # Totals: wins "x"->0 then +1; losses/draws 0; completed 1 => played 2.
        self.assertEqual((stats["wins"], stats["losses"], stats["draws"], stats["completed"]), (1, 0, 0, 1))
        self.assertEqual(stats["played"], 2)
        # Corrupt counters were normalised, then the PvP footprint was bumped.
        self.assertEqual((stats["pvp_played"], stats["pvp_wins"], stats["pvp_losses"], stats["pvp_draws"]),
                         (1, 1, 0, 0))
        self.assertEqual((stats["party_played"], stats["party_wins"], stats["party_losses"],
                          stats["party_draws"], stats["party_completed"]),
                         (0, 10 ** 9, 0, 0, 8))

    def test_normalize_seat_name_rules(self):
        self.assertEqual(normalize_seat_name("  阿青  "), ("阿青", ""))
        self.assertEqual(normalize_seat_name("阿   青"), ("阿 青", ""))
        self.assertEqual(normalize_seat_name("  A\tB  "), ("", "昵称里不能有换行或控制字符。"))
        self.assertEqual(normalize_seat_name("a\nb"), ("", "昵称里不能有换行或控制字符。"))
        self.assertEqual(normalize_seat_name("\x00x"), ("", "昵称里不能有换行或控制字符。"))
        self.assertEqual(normalize_seat_name("x\x7f"), ("", "昵称里不能有换行或控制字符。"))
        self.assertEqual(normalize_seat_name(""), ("", "昵称不能是空的，写一个 1–16 个字的称呼吧。"))
        self.assertEqual(normalize_seat_name("   "), ("", "昵称不能是空的，写一个 1–16 个字的称呼吧。"))
        self.assertEqual(normalize_seat_name(123), ("", "昵称需要是一段文字。"))
        self.assertEqual(normalize_seat_name(None), ("", "昵称需要是一段文字。"))
        ok16 = "一二三四五六七八九十一二三四五六"
        self.assertEqual(len(ok16), 16)
        self.assertEqual(normalize_seat_name(f"  {ok16}  "), (ok16, ""))
        too_long, error = normalize_seat_name("啊" * 17)
        self.assertEqual(too_long, "")
        self.assertIn("16", error)
        # Emoji / Chinese / punctuation / literal HTML are all accepted as text.
        self.assertEqual(normalize_seat_name("阿青🎯"), ("阿青🎯", ""))
        self.assertEqual(normalize_seat_name("🎯" * 16), ("🎯" * 16, ""))
        self.assertEqual(normalize_seat_name("<b>阿青</b>"), ("<b>阿青</b>", ""))
        self.assertEqual(normalize_seat_name("，。！？"), ("，。！？", ""))
        # JSON can carry lone surrogates, which would break the UTF-8 save file.
        for bad in ("\ud800", "阿\udc00青", "\ud83d"):
            name, err = normalize_seat_name(bad)
            self.assertEqual(name, "", repr(bad))
            self.assertIn("无法保存", err)


@unittest.skipUnless(AVAILABLE, "Requires AstrBot SDK and aiohttp")
class MultiV2Tests(unittest.IsolatedAsyncioTestCase):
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

    async def post_json(self, client, path, body, cookies=None):
        async with client.post(self.base + path, json=body, cookies=cookies) as response:
            return response.status, await response.json()

    async def login(self, client, token, client_id=None, expected=200):
        payload = {"token": token}
        if client_id is not None:
            payload["client"] = client_id
        status, data = await self.post_json(client, "/api/session", payload)
        self.assertEqual(status, expected, data)
        if expected == 200:
            self.assertTrue(data.get("room") is not None or data.get("previous") is not None or "games" in data)
        return data

    async def raw_login(self, token, client_id=None, expected=200):
        async with aiohttp.ClientSession() as session:
            status, data = await self.post_json(session, "/api/session", {"token": token, **({"client": client_id} if client_id else {})})
            self.assertEqual(status, expected, data)
            return data

    async def state(self, client):
        async with client.get(self.base + "/api/state") as response:
            data = await response.json()
            self.assertEqual(response.status, 200, data)
            return data

    async def wait_idle(self, client, timeout=6.0):
        """Wait until the room worker finished its last job (busy == false)."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            current = await self.state(client)
            if not current.get("busy"):
                return current
            await asyncio.sleep(0.05)
        self.fail("room worker never became idle")

    async def action(self, client, action, value="", *, expected=200, body=None):
        """Like a user/UI: normal actions wait for idle; expected errors are instant."""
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
        return self.plugin.state.rooms[scope or self.scope]

    async def new_pvp(self, game="gomoku", group="", clients=None):
        event = self.fixture.event(f"/play_multi {game}".strip(), group=group)
        message = await self.plugin.room_link_multi(event, game)
        token = message.split("/#", 1)[1].split()[0].strip()
        scope = self.plugin.runtime.event_scope(event)
        clients = clients or [await self.new_client() for _ in range(4)]
        return {"token": token, "scope": scope, "clients": clients, "lobby": self.plugin.state.rooms[scope]}

    async def new_party(self, game="gomoku", group="", count=4, watcher=True):
        event = self.fixture.event(f"/play_party {game}".strip(), group=group)
        message = await self.plugin.room_link_party(event, game)
        token = message.split("/#", 1)[1].split()[0].strip()
        scope = self.plugin.runtime.event_scope(event)
        # A watcher only exists as the 5th opener, so fill the remaining seats
        # up to four with dummy browsers first (active seats are clients[:count]).
        total = 4 if watcher else count
        clients = [await self.new_client() for _ in range(total + (1 if watcher else 0))]
        for index in range(total):
            await self.login(clients[index], token, f"v2-party-{game}-{index}-aaa")
        watch = None
        if watcher:
            watch = clients[total]
            await self.login(watch, token, f"v2-party-watch-{game}-zzz")
        room = self.plugin.state.rooms[scope]
        return {"token": token, "scope": scope, "clients": clients[:count], "watch": watch,
                "lobby": room, "seat_ids": [seat["player_id"] for seat in room.seats]}

    def token_of(self, url):
        return url.split("/#", 1)[1]

    # ======================================================= A1: invite_link
    async def test_invite_link_lobby_after_refresh_mints_reusable_ticket_and_spectator(self):
        table = await self.new_pvp("gomoku")
        c0, c1, c2, c3 = table["clients"]
        scope = table["scope"]
        s0 = await self.login(c0, table["token"], "v2-invite-seat-zero")
        s1 = await self.login(c1, table["token"], "v2-invite-seat-one")
        self.assertEqual(self.room().revision, 2)
        original_token = table["token"]
        # Simulate a refreshed lobby member: the page has no sharedLink in memory,
        # so it asks the server for a fresh ticket on the current table lineage.
        self.room().expires = time.time() + 2
        minted, first_body = await self.action(c1, "invite_link", "")
        url = minted.get("invite_url", "")
        self.assertTrue(url.startswith(self.base + "/#"), url)
        self.assertEqual(self.room().revision, 2)              # game state untouched
        self.assertEqual(len(self.room().seats), 2)
        self.assertGreater(self.room().expires, time.time() + 120)  # lobby window renewed
        self.assertIsNone(minted["room"].get("invite_url"))    # top-level only
        _, ticket = self.plugin.web.access(self.token_of(url))
        self.assertTrue(ticket.multi)
        self.assertEqual((ticket.invitation, ticket.game, ticket.player_id), (self.room().uid, "gomoku", ""))
        self.assertEqual((ticket.scope, ticket.origin), (scope, self.room().origin))
        shared_tickets = [a for a in self.plugin.state.accesses.values()
                          if a.multi and a.invitation == self.room().ticket]
        self.assertEqual(len(shared_tickets), 2)               # original /play_multi ticket + new one
        target = self.plugin.state.targets.get(self.origin)
        self.assertTrue(target is None or not target.recent)

        # A brand-new browser opening the freshly minted URL: both seats are full
        # (PvP) -> read-only watcher, and it can start watching immediately.
        third = await self.raw_login(self.token_of(url), "v2-invite-new-friend")
        self.assertEqual(third["room"]["id"], self.room().uid)
        self.assertTrue(third["room"]["spectator"])
        self.assertIsNone(third["room"]["my_seat"])
        self.assertFalse(third["can_start"])
        self.assertEqual(len(self.room().seats), 2)
        # The fresh link stays reusable after the refresh and keeps working later.
        fourth = await self.raw_login(self.token_of(url), "v2-invite-other-friend")
        self.assertTrue(fourth["room"]["spectator"])
        # The original ticket is still valid as well.
        old_join = await self.raw_login(original_token, "v2-invite-old-ticket-friend")
        self.assertTrue(old_join["room"]["spectator"])

        # Replaying the SAME action id returns the SAME URL and mints no extra ticket.
        before = len(self.plugin.state.accesses)
        replay, _ = await self.action(c1, "invite_link", "", body=first_body)
        self.assertEqual(replay.get("invite_url"), url)
        self.assertEqual(len(self.plugin.state.accesses), before)
        # A second call with a new id mints a different, valid ticket.
        second, _ = await self.action(c0, "invite_link", "")
        self.assertNotEqual(second["invite_url"], url)
        self.assertEqual(len(self.plugin.state.accesses), before + 1)
        self.assertTrue((await self.raw_login(self.token_of(second["invite_url"]), "v2-invite-second-ticket"))["room"]["spectator"])

        # Stale room_id / revision are refused and mint nothing.
        count = len(self.plugin.state.accesses)
        stale = {"action": "invite_link", "value": "", "id": uuid.uuid4().hex,
                 "room_id": self.room().uid, "revision": self.room().revision - 1}
        status, data = await self.post_json(c0, "/api/action", stale)
        self.assertEqual(status, 409, data)
        stale["revision"] = self.room().revision
        stale["room_id"] = "not-this-room"
        stale["id"] = uuid.uuid4().hex
        status, data = await self.post_json(c0, "/api/action", stale)
        self.assertEqual(status, 409, data)
        self.assertEqual(len(self.plugin.state.accesses), count)

        # Concurrent requests with the same action id share one result + one ticket.
        body = {"action": "invite_link", "value": "", "id": uuid.uuid4().hex,
                "room_id": self.room().uid, "revision": self.room().revision}
        count = len(self.plugin.state.accesses)
        (status_a, data_a), (status_b, data_b) = await asyncio.gather(
            self.post_json(c0, "/api/action", body), self.post_json(c0, "/api/action", body))
        self.assertEqual((status_a, status_b), (200, 200), (data_a, data_b))
        self.assertEqual(data_a.get("invite_url"), data_b.get("invite_url"))
        self.assertTrue(data_a.get("invite_url", "").startswith(self.base + "/#"))
        self.assertEqual(len(self.plugin.state.accesses), count + 1)

        # The new ticket is persisted and survives a state reload.
        await self.plugin.persist()
        saved = json.loads(self.plugin.store.path.read_text(encoding="utf-8"))
        reloaded = PlayState.from_dict(saved)
        self.assertTrue(any(a.multi and a.invitation == self.room().ticket for a in reloaded.accesses.values()))
        self.plugin.state = reloaded
        replay_after_reload, _ = await self.action(c1, "invite_link", "", body=first_body)
        self.assertEqual(replay_after_reload.get("invite_url"), url)
        after_reload_join = await self.raw_login(self.token_of(url), "v2-invite-after-reload")
        self.assertTrue(after_reload_join["room"]["spectator"])

    async def test_invite_link_party_playing_fills_free_seats_and_never_extends_idle(self):
        table = await self.new_party("gomoku", count=2, watcher=False)
        c0, c1 = table["clients"]
        lobby = table["lobby"]
        # Lobby: seat 1 asks for a fresh shared link -> lobby window renewed.
        lobby.expires = time.time() + 2
        minted, lobby_invite_body = await self.action(c1, "invite_link", "")
        url = minted["invite_url"]
        self.assertGreater(self.room().expires, time.time() + 120)
        self.assertEqual(self.room().revision, 2)
        # Party with 2/4 seats: a new browser opening the fresh ticket still gets a seat.
        third = await self.raw_login(self.token_of(url), "v2-party-new-third")
        self.assertEqual((third["room"]["my_seat"], third["player"]), (2, "玩家 3"))
        fourth = await self.raw_login(self.token_of(url), "v2-party-new-fourth")
        self.assertEqual(fourth["room"]["my_seat"], 3)
        fifth = await self.raw_login(self.token_of(url), "v2-party-new-fifth")
        self.assertTrue(fifth["room"]["spectator"])
        self.assertEqual(len(self.room().seats), 4)
        # A non-member personal access and a watcher cannot mint tickets.
        watcher = await self.new_client()
        await self.login(watcher, self.token_of(url), "v2-party-watcher-access")
        data, _ = await self.action(watcher, "invite_link", "", expected=403)
        self.assertIn("先观战", data["error"])
        stranger_url = self.plugin.web.issue(self.origin, self.origin, "v2-stranger", "路人")
        stranger = await self.new_client()
        await self.login(stranger, stranger_url.rsplit("/#", 1)[1])
        data, _ = await self.action(stranger, "invite_link", "", expected=403)
        self.assertTrue(data.get("error"))
        # Start with 4 seats; sharing while playing/paused must NOT extend idle expiry.
        await self.action(c0, "start", "gomoku")
        await self.wait_idle(c0)
        self.assertEqual(self.room().phase, "playing")
        idle_before = self.room().expires
        revision_before = self.room().revision
        playing_link, _ = await self.action(c0, "invite_link", "")
        self.assertTrue(playing_link["invite_url"].startswith(self.base + "/#"))
        self.assertEqual(self.room().expires, idle_before)
        self.assertEqual(self.room().revision, revision_before)
        # The ticket follows the table lineage: replaying the lobby-minted action
        # after start still returns the SAME URL (same ticket, no new ticket).
        replay_started, _ = await self.action(c1, "invite_link", "", body=lobby_invite_body)
        self.assertEqual(replay_started.get("invite_url"), url)
        ticket_links = len([a for a in self.plugin.state.accesses.values()
                            if a.multi and a.invitation == self.room().ticket])
        self.assertEqual(ticket_links, 3)  # original + lobby invite + playing invite; replay adds none
        self.assertEqual(len([a for a in self.plugin.state.accesses.values()
                              if a.multi and a.invitation == self.room().ticket]), ticket_links)
        # 4 seats are full now: the fresh ticket only yields a watcher.
        late = await self.raw_login(self.token_of(playing_link["invite_url"]), "v2-party-late-friend")
        self.assertTrue(late["room"]["spectator"])
        self.assertEqual(len(self.room().seats), 4)
        await self.action(c1, "pause")
        await self.wait_idle(c1)
        paused_before = self.room().expires       # pause switches to the retention window
        paused_link, _ = await self.action(c1, "invite_link", "")
        self.assertEqual(self.room().phase, "paused")
        self.assertEqual(self.room().expires, paused_before)
        paused_join = await self.raw_login(self.token_of(paused_link["invite_url"]), "v2-party-paused-friend")
        self.assertTrue(paused_join["room"]["spectator"])
        # Once finished, no room -> invite_link is refused (403) for everyone.
        await self.action(c0, "stop")
        data, _ = await self.action(c0, "invite_link", "", expected=403)
        self.assertTrue(data.get("error"))

    async def test_invite_link_denied_for_solo_no_room_other_conversation_and_stale_receipt(self):
        # (a) No room / personal access / another conversation.
        empty_client = await self.new_client()
        personal_url = self.plugin.web.issue(self.origin, self.origin, "v2-person", "朋友")
        await self.login(empty_client, personal_url.rsplit("/#", 1)[1])
        data, _ = await self.action(empty_client, "invite_link", "", expected=403)
        self.assertTrue(data.get("error"))
        elsewhere_url = self.plugin.web.issue("test:FriendMessage:elsewhere", "test:FriendMessage:elsewhere", "v2-elsewhere", "别处")
        elsewhere = await self.new_client()
        await self.login(elsewhere, elsewhere_url.rsplit("/#", 1)[1])

        # (b) Solo room in this chat: neither member action works for solo.
        solo_client = await self.new_client()
        solo_url = await self.plugin.room_link(self.fixture.event("/play"), "number")
        await self.login(solo_client, solo_url.rsplit("/#", 1)[1])
        await self.action(solo_client, "start", "number")
        self.assertEqual(self.room().mode, "solo")
        data, _ = await self.action(solo_client, "invite_link", "", expected=403)
        self.assertTrue(data.get("error"))
        data, _ = await self.action(solo_client, "rename_seat", "不该生效", expected=403)
        self.assertTrue(data.get("error"))
        self.assertEqual(self.room().mode, "solo")
        self.plugin.state.rooms.clear()

        # (c) PvP lobby: non-member/other-conversation access and shared ticket denied.
        table = await self.new_pvp("gomoku")
        c0, c1, c2, _ = table["clients"]
        await self.login(c0, table["token"], "v2-guard-seat-zero")
        await self.login(c1, table["token"], "v2-guard-seat-one")
        for client in (empty_client, elsewhere):
            data, _ = await self.action(client, "invite_link", "", expected=403)
            self.assertTrue(data.get("error"))
            data, _ = await self.action(client, "rename_seat", "不该生效", expected=403)
            self.assertTrue(data.get("error"))
        shared_access = next(a for a in self.plugin.state.accesses.values() if a.multi and a.invitation == self.room().ticket)
        self.assertEqual(shared_access.player_id, "")
        # Shared ticket itself is not an identity (403 before any action logic).
        async with aiohttp.ClientSession() as raw:
            status, data = await self.post_json(
                raw, "/api/action",
                {"action": "invite_link", "value": "", "id": uuid.uuid4().hex,
                 "room_id": self.room().uid, "revision": self.room().revision},
                cookies={"play_room": self.token_of(self.plugin.web.issue(self.origin, self.origin, "x", "x"))})
            self.assertEqual(status, 403, data)
        # An active receipt for an OLD table lineage is not replayed for a new table.
        old_link, old_body = await self.action(c0, "invite_link", "")
        old_url = old_link["invite_url"]
        await self.action(c0, "start", "gomoku")
        await self.action(c1, "stop")
        self.assertNotIn(self.scope, self.plugin.state.rooms)
        replay_finished, _ = await self.action(c0, "invite_link", "", body=old_body)
        self.assertNotIn("invite_url", replay_finished)
        # New table (new ticket): replaying the old invite_link body yields no old URL.
        _, new_token, _ = await self._new_pvp_lobby_only()
        replay_new, _ = await self.action(c0, "invite_link", "", body=old_body)
        self.assertNotIn("invite_url", replay_new)
        # And the old URL still only belongs to the old (dead) table.
        data = await self.raw_login(self.token_of(old_url), "v2-old-link-after-end", expected=401)
        self.assertIn("多人", data["error"])

    async def _new_pvp_lobby_only(self, game="gomoku", group=""):
        event = self.fixture.event(f"/play_multi {game}".strip(), group=group)
        message = await self.plugin.room_link_multi(event, game)
        token = message.split("/#", 1)[1].split()[0].strip()
        scope = self.plugin.runtime.event_scope(event)
        return message, token, self.plugin.state.rooms[scope]

    # ========================================================= A2: rename_seat
    async def test_rename_seat_rules_all_seats_persistence_and_chat_name(self):
        table = await self.new_party("gomoku", count=4, watcher=True)
        c0, c1, c2, c3, watch = table["clients"][0], table["clients"][1], table["clients"][2], table["clients"][3], table["watch"]
        scope = table["scope"]
        initial_revision = self.room().revision
        renamed, _ = await self.action(c0, "rename_seat", "阿青")
        self.assertEqual(self.room().revision, initial_revision + 1)
        self.assertEqual([s["name"] for s in renamed["room"]["seats"]], ["阿青", "玩家 2", "玩家 3", "玩家 4"])
        self.assertEqual(renamed["player"], "阿青")
        self.assertEqual(self.room().player_name, "阿青")
        self.assertEqual(self.room().seats[0]["name"], "阿青")
        await self.action(c1, "rename_seat", "小白")
        await self.action(c2, "rename_seat", "小禾")
        renamed3, _ = await self.action(c3, "rename_seat", "阿远🎯")
        self.assertEqual([s["name"] for s in renamed3["room"]["seats"]], ["阿青", "小白", "小禾", "阿远🎯"])
        # Other seats see the new names; nobody else's own "player" label changed.
        s0 = await self.state(c0)
        self.assertEqual([s["name"] for s in s0["room"]["seats"]], ["阿青", "小白", "小禾", "阿远🎯"])
        self.assertEqual(s0["player"], "阿青")
        self.assertEqual((await self.state(c1))["player"], "小白")
        # HTML-ish nicknames are stored as literal text, never interpreted.
        html_name, _ = await self.action(c0, "rename_seat", "<b>阿青</b>")
        self.assertEqual(self.room().seats[0]["name"], "<b>阿青</b>")
        self.assertEqual((await self.state(c1))["room"]["seats"][0]["name"], "<b>阿青</b>")
        await self.action(c0, "rename_seat", "阿青")  # back to a normal name

        # Validation: nothing below changes the seat or bumps revision.
        rev = self.room().revision
        valid_16 = "一二三四五六七八九十一二三四五六"
        cases = [
            ("", 400, "空的"), ("   ", 400, "空的"), ("a\nb", 400, "控制"), ("a\tb", 400, "控制"),
            ("a\x00b", 400, "控制"), ("a\x7fb", 400, "控制"), ("啊" * 17, 400, "16"),
        ]
        for value, status, fragment in cases:
            data, _ = await self.action(c0, "rename_seat", value, expected=status)
            self.assertIn(fragment, data.get("error", ""), (value, data))
            self.assertEqual(self.room().seats[0]["name"], "阿青")
            self.assertEqual(self.room().revision, rev)
        # Non-string value in JSON is rejected, not coerced.
        body = {"action": "rename_seat", "value": 123, "id": uuid.uuid4().hex,
                "room_id": self.room().uid, "revision": rev}
        status, data = await self.post_json(c0, "/api/action", body)
        self.assertEqual(status, 400, data)
        self.assertEqual(self.room().seats[0]["name"], "阿青")
        # Whitespace is trimmed/collapsed, 16 chars are accepted.
        trimmed, _ = await self.action(c0, "rename_seat", "  阿   青  ")
        self.assertEqual(trimmed["room"]["seats"][0]["name"], "阿 青")
        ok16, _ = await self.action(c0, "rename_seat", valid_16)
        self.assertEqual(ok16["room"]["seats"][0]["name"], valid_16)
        # Same-name call is an idempotent no-op (no revision bump).
        rev = self.room().revision
        same, _ = await self.action(c0, "rename_seat", valid_16)
        self.assertEqual(self.room().revision, rev)
        self.assertEqual(same["room"]["seats"][0]["name"], valid_16)
        await self.action(c0, "rename_seat", "阿青")
        # Body fields seat/player_id are never trusted: seat 0 still only renames itself.
        spoof = {"action": "rename_seat", "value": "想改别人", "id": uuid.uuid4().hex,
                 "room_id": self.room().uid, "revision": self.room().revision,
                 "seat": 1, "player_id": self.room().seats[1]["player_id"], "sender": self.room().seats[1]["player_id"]}
        status, data = await self.post_json(c0, "/api/action", spoof)
        self.assertEqual(status, 200, data)
        self.assertEqual([s["name"] for s in self.room().seats], ["想改别人", "小白", "小禾", "阿远🎯"])
        await self.action(c0, "rename_seat", "阿青")
        # Stale revision -> 409, no change.
        stale = {"action": "rename_seat", "value": "旧版本", "id": uuid.uuid4().hex,
                 "room_id": self.room().uid, "revision": self.room().revision - 1}
        status, data = await self.post_json(c1, "/api/action", stale)
        self.assertEqual(status, 409, data)
        self.assertEqual(self.room().seats[1]["name"], "小白")
        # Watcher cannot rename; c1's name is unchanged when c0 tries with c1's seat in body.
        data, _ = await self.action(watch, "rename_seat", "旁观改名", expected=403)
        self.assertIn("先观战", data["error"])
        shared_token = table["token"]
        async with aiohttp.ClientSession() as raw:
            status, data = await self.post_json(
                raw, "/api/action",
                {"action": "rename_seat", "value": "共享票改名", "id": uuid.uuid4().hex,
                 "room_id": self.room().uid, "revision": self.room().revision},
                cookies={"play_room": shared_token})
            self.assertEqual(status, 403, data)
        self.assertEqual([s["name"] for s in self.room().seats], ["阿青", "小白", "小禾", "阿远🎯"])

        # Persisted: reload keeps the nicknames; renaming still works afterwards.
        await self.plugin.persist()
        saved = json.loads(self.plugin.store.path.read_text(encoding="utf-8"))
        reloaded = PlayState.from_dict(saved)
        self.assertEqual([s["name"] for s in reloaded.rooms[scope].seats], ["阿青", "小白", "小禾", "阿远🎯"])
        self.plugin.state = reloaded
        c1_again, _ = await self.action(c1, "rename_seat", "小白二号")
        self.assertEqual(self.room().seats[1]["name"], "小白二号")

        # Start -> chat/previous/rematch all use the current nicknames.
        started, _ = await self.action(c0, "start", "gomoku")
        self.assertEqual([s["name"] for s in started["room"]["seats"]], ["阿青", "小白二号", "小禾", "阿远🎯"])
        chat, _ = await self.action(c1, "chat", "大家好")
        human = next(m for m in chat["messages"] if m.get("text") == "大家好")
        self.assertEqual((human["seat"], human["name"]), (1, "小白二号"))
        # Rename after the game started (or finished) is refused.
        data, _ = await self.action(c0, "rename_seat", "开局后改名", expected=409)
        self.assertIn("开局后", data["error"])
        self.assertEqual(self.room().seats[0]["name"], "阿青")
        await self.action(c0, "pause")
        data, _ = await self.action(c1, "rename_seat", "暂停改名", expected=409)
        self.assertIn("开局后", data["error"])
        await self.action(c0, "resume")
        await self.action(c2, "concede")
        data, _ = await self.action(c0, "rename_seat", "结束后改名", expected=409)
        self.assertIn("开局后", data["error"])
        previous = (await self.state(c0))["previous"]
        self.assertEqual([s["name"] for s in previous["seats"]], ["阿青", "小白二号", "小禾", "阿远🎯"])
        # Rematch keeps the nicknames.
        again, _ = await self.action(c1, "again", "gomoku")
        self.assertEqual([s["name"] for s in again["room"]["seats"]], ["阿青", "小白二号", "小禾", "阿远🎯"])

    async def test_rename_pvp_seat_names_start_opening_chat_previous_and_old_messages(self):
        table = await self.new_pvp("gomoku")
        c0, c1, c2, _ = table["clients"]
        await self.login(c0, table["token"], "v2-rename-seat-zero")
        await self.login(c1, table["token"], "v2-rename-seat-one")
        # Lobby chat before renaming keeps the old name in old messages.
        old_chat, _ = await self.action(c0, "chat", "我还没改名")
        old_message = next(m for m in old_chat["messages"] if m.get("text") == "我还没改名")
        self.assertEqual((old_message["seat"], old_message["name"]), (0, "玩家 1"))
        renamed0, _ = await self.action(c0, "rename_seat", "阿青")
        self.assertEqual(renamed0["player"], "阿青")
        await self.action(c1, "rename_seat", "小白🌙")
        self.assertEqual([s["name"] for s in self.room().seats], ["阿青", "小白🌙"])
        # Start uses the nicknames in data, opening text, view.seat_names and bar data.
        started, _ = await self.action(c1, "start", "gomoku")
        room = started["room"]
        self.assertEqual(room["view"]["seat_names"], ["阿青", "小白🌙"])
        self.assertEqual(self.room().data["seat_names"], ["阿青", "小白🌙"])
        self.assertIn("阿青", room["last_reply"])
        self.assertIn("小白🌙", room["last_reply"])
        self.assertNotIn("玩家 1", room["last_reply"])
        self.assertEqual(room["seats"], [{"seat": 0, "name": "阿青"}, {"seat": 1, "name": "小白🌙"}])
        self.assertEqual(self.room().player_name, "阿青")
        # A new chat message carries the new nickname; the earlier lobby message
        # still carries the old one (history is not rewritten).
        chatted, _ = await self.action(c1, "chat", "我改名了")
        messages = chatted["messages"]
        old = next(m for m in messages if m.get("text") == "我还没改名")
        new = next(m for m in messages if m.get("text") == "我改名了")
        self.assertEqual((old["seat"], old["name"]), (0, "玩家 1"))
        self.assertEqual((new["seat"], new["name"]), (1, "小白🌙"))
        # Renaming in the lobby after start / during pause is refused.
        data, _ = await self.action(c1, "rename_seat", "中途改名", expected=409)
        self.assertIn("开局后", data["error"])
        self.assertEqual(self.room().seats[1]["name"], "小白🌙")
        # Finish (seat 0 concedes -> seat 1 wins); previous keeps the nicknames.
        await self.action(c0, "concede")
        prev0, prev1 = (await self.state(c0))["previous"], (await self.state(c1))["previous"]
        self.assertEqual(prev0["seats"], [{"seat": 0, "name": "阿青"}, {"seat": 1, "name": "小白🌙"}])
        self.assertEqual(prev1["seats"], prev0["seats"])
        self.assertEqual(prev1["outcome"], "user_won")
        # Rematch: fresh opening uses the nicknames again.
        again, _ = await self.action(c1, "again", "gomoku")
        self.assertEqual(again["room"]["view"]["seat_names"], ["阿青", "小白🌙"])
        self.assertEqual(self.room().data["seat_names"], ["阿青", "小白🌙"])
        self.assertIn("阿青", again["room"]["last_reply"])
        self.assertIn("小白🌙", again["room"]["last_reply"])
        self.assertEqual([s["name"] for s in again["room"]["seats"]], ["阿青", "小白🌙"])

    # ============================================== B: multi-mode footprints
    async def test_snapshot_records_expose_all_new_fields_and_normalize_corrupt(self):
        self.assertEqual((await self.state(await self._logged_in_client())).get("game_records") or {}, {})
        # Solo win: snapshot always exposes all 9 new keys as 0; raw state has none.
        client = await self.new_client()
        solo_url = await self.plugin.room_link(self.fixture.event("/play"), "number")
        await self.login(client, solo_url.rsplit("/#", 1)[1])
        await self.action(client, "start", "number")
        self.room().data["answer"] = 17
        finished, _ = await self.action(client, "move", "17")
        stats = finished["game_records"]["number"]
        self.assertEqual({key: stats[key] for key in ("played", "wins", "losses", "draws", "completed")},
                         {"played": 1, "wins": 1, "losses": 0, "draws": 0, "completed": 0})
        for key in MULTI_RECORD_FIELDS:
            self.assertEqual(stats.get(key), 0, key)
        raw = self.plugin.state.targets[self.origin].game_records
        solo_raw = next(iter(raw.values()))["number"]
        for key in MULTI_RECORD_FIELDS:
            self.assertNotIn(key, solo_raw)
        self.plugin.state.rooms.clear()

        # records_for cleans hand-edited / corrupt counters (bool/str/neg/float/huge).
        token = self.plugin.web.issue(self.origin, self.origin, "v2-corrupt-player", "数据").rsplit("/#", 1)[1]
        access = self.plugin.web.access(token)[1]
        target = self.plugin.state.targets.setdefault(self.origin, Target())
        target.game_records[access.player_id] = {
            "gomoku": {
                "played": 5, "wins": 2, "losses": 3, "draws": 0, "completed": 0,
                "pvp_played": True, "pvp_wins": -4, "pvp_losses": "9", "pvp_draws": 2.5,
                "party_played": 3, "party_wins": 10 ** 20, "party_losses": None,
                "party_draws": True, "party_completed": "8",
            },
            "number": {"played": 1, "wins": 1, "losses": 0, "draws": 0, "completed": 0},
            "only_multi": {"pvp_played": 2, "pvp_wins": 1},
            "not-a-dict": "junk",
        }
        records = self.plugin.web.records_for(access)
        self.assertEqual(set(records), {"gomoku", "number"})           # zero-total junk dropped
        self.assertEqual(records["number"]["pvp_played"], 0)
        self.assertEqual(records["number"]["party_completed"], 0)
        self.assertEqual(records["gomoku"],
                         {"played": 5, "wins": 2, "losses": 3, "draws": 0, "completed": 0,
                          "pvp_played": 0, "pvp_wins": 0, "pvp_losses": 0, "pvp_draws": 0,
                          "party_played": 3, "party_wins": 10 ** 9, "party_losses": 0,
                          "party_draws": 0, "party_completed": 0})
        # Same cleaned shape through the real snapshot.
        corrupt_client = await self.new_client()
        state = await self.login(corrupt_client, token)
        self.assertEqual(state["game_records"]["gomoku"]["party_wins"], 10 ** 9)
        self.assertNotIn("only_multi", state["game_records"])
        self.assertNotIn("not-a-dict", state["game_records"])

    async def _logged_in_client(self):
        client = await self.new_client()
        url = self.plugin.web.issue(self.origin, self.origin, "v2-empty", "空")
        await self.login(client, url.rsplit("/#", 1)[1])
        return client

    async def test_pvp_records_accumulate_new_fields_across_rematch_and_clear(self):
        table = await self.new_pvp("gomoku")
        c0, c1, c2, _ = table["clients"]
        await self.login(c0, table["token"], "v2-rec-pvp-zero")
        await self.login(c1, table["token"], "v2-rec-pvp-one")
        watcher = await self.new_client()
        await self.login(watcher, table["token"], "v2-rec-pvp-watch")
        await self.action(c0, "start", "gomoku")
        # Round 1: seat 0 concedes -> bot_won (seat0 loss, seat1 win).
        done, _ = await self.action(c0, "concede")
        s0, s1, sw = await self.state(c0), await self.state(c1), await self.state(watcher)
        zero = {"party_played": 0, "party_wins": 0, "party_losses": 0, "party_draws": 0, "party_completed": 0}
        self.assertEqual(s0["game_records"]["gomoku"],
                         {"played": 1, "wins": 0, "losses": 1, "draws": 0, "completed": 0,
                          "pvp_played": 1, "pvp_wins": 0, "pvp_losses": 1, "pvp_draws": 0, **zero})
        self.assertEqual(s1["game_records"]["gomoku"],
                         {"played": 1, "wins": 1, "losses": 0, "draws": 0, "completed": 0,
                          "pvp_played": 1, "pvp_wins": 1, "pvp_losses": 0, "pvp_draws": 0, **zero})
        self.assertEqual(sw["game_records"], {})
        # Round 2 (rematch): seat 0 moves, seat 1 concedes -> seat 0 wins.
        await self.action(c1, "again", "gomoku")
        await self.action(c0, "move", json.dumps({"x": 7, "y": 7}))
        await self.action(c1, "concede")
        s0, s1 = await self.state(c0), await self.state(c1)
        self.assertEqual(s0["game_records"]["gomoku"],
                         {"played": 2, "wins": 1, "losses": 1, "draws": 0, "completed": 0,
                          "pvp_played": 2, "pvp_wins": 1, "pvp_losses": 1, "pvp_draws": 0, **zero})
        self.assertEqual(s1["game_records"]["gomoku"],
                         {"played": 2, "wins": 1, "losses": 1, "draws": 0, "completed": 0,
                          "pvp_played": 2, "pvp_wins": 1, "pvp_losses": 1, "pvp_draws": 0, **zero})
        for client in (c0, c1):
            state = await self.state(client)
            self.assertNotIn("gomoku", state.get("previous", {}).get("game_bests", {}))
        target = self.plugin.state.targets[self.origin]
        self.assertEqual(target.game_bests, {})
        # Round 3: rematch then stop -> no counts, no fake winner.
        await self.action(c0, "again", "gomoku")
        await self.action(c0, "move", json.dumps({"x": 3, "y": 3}))
        await self.action(c1, "stop")
        s0, s1 = await self.state(c0), await self.state(c1)
        self.assertEqual(s0["previous"]["outcome"], "stopped")
        self.assertEqual(s0["game_records"]["gomoku"]["pvp_played"], 2)
        self.assertEqual(s1["game_records"]["gomoku"]["pvp_played"], 2)
        self.assertEqual(s0["game_records"]["gomoku"]["played"], 2)
        # clear_records removes only the caller's counters (including the new keys).
        cleared, _ = await self.action(c0, "clear_records", "")
        self.assertEqual(cleared["game_records"], {})
        s0, s1 = await self.state(c0), await self.state(c1)
        self.assertEqual(s0["game_records"], {})
        self.assertEqual(s1["game_records"]["gomoku"]["pvp_played"], 2)
        self.assertEqual(s1["game_records"]["gomoku"]["party_played"], 0)

    async def test_party_records_accumulate_cross_ticket_games_and_clear(self):
        # A stable browser identity plays two DIFFERENT games at two DIFFERENT
        # tables (new ticket each) in the same chat: both footprints accumulate,
        # which is what the new multi-versatile achievements rely on.
        first_event = self.fixture.event("/play_party number")
        first_msg = await self.plugin.room_link_party(first_event, "number")
        first_token = first_msg.split("/#", 1)[1].split()[0].strip()
        first_scope = self.plugin.runtime.event_scope(first_event)
        ach = await self.new_client()
        other = await self.new_client()
        ach_client = "v2-achiever-browser-aaa"
        await self.login(ach, first_token, ach_client)
        await self.login(other, first_token, "v2-other-browser-bbb")
        first_ticket = self.plugin.state.rooms[first_scope].ticket
        first_pid = self.plugin.state.rooms[first_scope].seats[0]["player_id"]
        await self.action(ach, "start", "number")
        self.plugin.state.rooms[first_scope].data["answer"] = 9
        await self.action(other, "move", "9")
        records = (await self.state(ach))["game_records"]
        self.assertEqual(records["number"],
                         {"played": 1, "wins": 1, "losses": 0, "draws": 0, "completed": 0,
                          "pvp_played": 0, "pvp_wins": 0, "pvp_losses": 0, "pvp_draws": 0,
                          "party_played": 1, "party_wins": 1, "party_losses": 0, "party_draws": 0,
                          "party_completed": 0})
        other_records = (await self.state(other))["game_records"]
        self.assertEqual(other_records["number"]["party_wins"], 1)
        self.assertEqual(other_records["number"]["party_played"], 1)
        self.plugin.state.rooms.clear()

        # New table, different game, new ticket; the SAME browser (same stable
        # client id) joins it and plays a second game.
        second_event = self.fixture.event("/play_party gomoku")
        second_msg = await self.plugin.room_link_party(second_event, "gomoku")
        second_token = second_msg.split("/#", 1)[1].split()[0].strip()
        second_scope = self.plugin.runtime.event_scope(second_event)
        self.assertNotEqual(self.plugin.state.rooms[second_scope].ticket, first_ticket)
        second_state = await self.login(ach, second_token, ach_client)
        self.assertEqual(second_state["room"]["my_seat"], 0)
        second_pid = self.plugin.state.rooms[second_scope].seats[0]["player_id"]
        self.assertEqual(second_pid, first_pid)                  # stable across tickets
        second_friend = await self.new_client()
        await self.login(second_friend, second_token, "v2-second-friend-ccc")
        await self.action(ach, "start", "gomoku")
        await self.action(ach, "move", json.dumps({"x": 7, "y": 7}))
        for _ in range(100):
            st = await self.state(ach)
            if st.get("room") and st["room"]["view"]["next"] == "human" and not st.get("busy"):
                break
            await asyncio.sleep(0.05)
        await self.action(ach, "concede")
        records = (await self.state(ach))["game_records"]
        self.assertEqual(set(records), {"number", "gomoku"})     # multi-versatile: 2 games
        self.assertEqual(records["number"]["party_played"], 1)
        self.assertEqual(records["number"]["party_wins"], 1)
        self.assertEqual(records["gomoku"]["party_played"], 1)
        self.assertEqual(records["gomoku"]["party_losses"], 1)
        self.assertEqual(records["gomoku"]["party_wins"], 0)
        self.assertEqual(records["gomoku"]["pvp_played"], 0)
        self.assertEqual(records["gomoku"]["played"], 1)
        self.assertEqual(records["number"]["played"], 1)
        self.assertEqual((records["number"]["party_wins"] + records["number"]["party_completed"]
                          + records["gomoku"]["party_wins"] + records["gomoku"]["party_completed"]), 1)
        # The other browser's records never include the game it did not play, and
        # never merge with the achiever's identity.
        sibling = await self.state(other)
        self.assertEqual(set(sibling["game_records"]), {"number"})
        self.assertEqual(sibling["game_records"]["number"]["party_played"], 1)
        # clear_records clears both games for this player only.
        cleared, _ = await self.action(ach, "clear_records", "")
        self.assertEqual(cleared["game_records"], {})
        self.assertEqual(set((await self.state(other))["game_records"]), {"number"})
        self.assertEqual((await self.state(other))["game_records"]["number"]["party_wins"], 1)
    async def test_party_stop_and_expire_do_not_grow_new_fields_and_bests_untouched(self):
        table = await self.new_party("gomoku", count=2, watcher=True)
        c0, c1, watch = table["clients"][0], table["clients"][1], table["watch"]
        await self.action(c0, "start", "gomoku")
        await self.action(c1, "move", json.dumps({"x": 7, "y": 7}))
        await self.action(c0, "stop")
        s0, s1, sw = await self.state(c0), await self.state(c1), await self.state(watch)
        for state in (s0, s1, sw):
            self.assertEqual(state["game_records"], {})
            self.assertNotIn("winner_seat", state["previous"])
        # Rematch then expire: paused retention elapses -> stopped, zero counters.
        await self.action(c0, "again", "gomoku")
        room = self.room()
        room.expires = time.time() - 1
        self.plugin.state.expire(time.time(), self.plugin.game_registry)
        self.assertEqual(self.room().phase, "paused")
        self.room().expires = time.time() - 1
        self.plugin.state.expire(time.time(), self.plugin.game_registry)
        self.assertNotIn(self.scope, self.plugin.state.rooms)
        for client in (c0, c1, watch):
            state = await self.state(client)
            self.assertEqual(state["game_records"], {})
            self.assertEqual(state["previous"]["outcome"], "stopped")
            self.assertNotIn("winner_seat", state["previous"])
        self.assertEqual(self.plugin.state.targets[self.origin].game_bests, {})


    async def test_surrogate_text_is_rejected_without_500_or_dirty_persist(self):
        table = await self.new_pvp("gomoku")
        c0, c1 = table["clients"][0], table["clients"][1]
        await self.login(c0, table["token"], "v2-surrogate-zero")
        await self.login(c1, table["token"], "v2-surrogate-one")
        valid, _ = await self.action(c0, "rename_seat", "阿青")
        self.assertEqual(valid["room"]["seats"][0]["name"], "阿青")
        revision = self.room().revision
        for bad in ("\ud800", "阿\udc00青", "x\ud83d"):
            body = {"action": "rename_seat", "value": bad, "id": uuid.uuid4().hex,
                    "room_id": self.room().uid, "revision": revision}
            status, data = await self.post_json(c0, "/api/action", body)
            self.assertEqual(status, 400, (bad, data))
            self.assertTrue(data.get("error"))
            self.assertEqual(self.room().seats[0]["name"], "阿青", bad)   # state not dirty
        self.assertEqual(self.room().revision, revision)
        # Persistence still works after the rejected requests, and a reload keeps the room.
        await self.plugin.persist()
        saved = json.loads(self.plugin.store.path.read_text(encoding="utf-8"))
        reloaded = PlayState.from_dict(saved)
        self.assertEqual(reloaded.rooms[self.scope].seats[0]["name"], "阿青")
        self.assertEqual((await self.state(c0))["room"]["seats"][0]["name"], "阿青")
        # Chat with a lone surrogate is refused too (no 500, state unchanged).
        body = {"action": "chat", "value": "\ud800", "id": uuid.uuid4().hex,
                "room_id": self.room().uid, "revision": self.room().revision}
        status, data = await self.post_json(c0, "/api/action", body)
        self.assertEqual(status, 400, data)
        # A surrogate action id is rejected before any receipt could be persisted.
        body = {"action": "chat", "value": "正常的话", "id": "\ud800",
                "room_id": self.room().uid, "revision": self.room().revision}
        status, data = await self.post_json(c0, "/api/action", body)
        self.assertEqual(status, 400, data)
        await self.plugin.persist()
        self.assertIn("阿青", self.plugin.store.path.read_text(encoding="utf-8"))
        self.plugin.state.rooms.clear()

        # Solo engine move text with a lone surrogate: 400, answer/phase unchanged, persist OK.
        solo = await self.new_client()
        solo_url = await self.plugin.room_link(self.fixture.event("/play"), "number")
        await self.login(solo, solo_url.rsplit("/#", 1)[1])
        await self.action(solo, "start", "number")
        answer = self.room().data["answer"]
        body = {"action": "move", "value": "\ud800", "id": uuid.uuid4().hex,
                "room_id": self.room().uid, "revision": self.room().revision}
        status, data = await self.post_json(solo, "/api/action", body)
        self.assertEqual(status, 400, data)
        self.assertEqual(self.room().data["answer"], answer)
        self.assertEqual(self.room().phase, "playing")
        await self.plugin.persist()
        self.assertIn("number", self.plugin.store.path.read_text(encoding="utf-8"))
        self.assertEqual((await self.state(solo))["room"]["phase"], "playing")

    async def test_invite_link_refuses_the_ending_window(self):
        table = await self.new_pvp("gomoku")
        c0, c1 = table["clients"][0], table["clients"][1]
        await self.login(c0, table["token"], "v2-ending-zero")
        await self.login(c1, table["token"], "v2-ending-one")
        room = self.room()
        before = len(self.plugin.state.accesses)
        room.phase = "ending"       # the short finishing window: no tickets may be minted
        body = {"action": "invite_link", "value": "", "id": uuid.uuid4().hex,
                "room_id": room.uid, "revision": room.revision}
        status, data = await self.post_json(c0, "/api/action", body)
        self.assertEqual(status, 409, data)
        self.assertIn("收尾", data["error"])
        self.assertEqual(len(self.plugin.state.accesses), before)
        self.assertEqual(room.phase, "ending")
        self.assertFalse(any(a.invitation == room.ticket and a.multi and a.player_id == ""
                             for a in list(self.plugin.state.accesses.values())[before:]))
        room.phase = "invite"

    async def test_finished_pvp_library_start_leaves_for_solo_while_again_rematches(self):
        table = await self.new_pvp("gomoku")
        c0, c1, c2, _ = table["clients"]
        await self.login(c0, table["token"], "v2-leave-pvp-zero")
        await self.login(c1, table["token"], "v2-leave-pvp-one")
        watcher = await self.new_client()
        await self.login(watcher, table["token"], "v2-leave-pvp-watch")
        seat1_pid = self.room().seats[1]["player_id"]
        await self.action(c0, "start", "gomoku")
        await self.action(c0, "concede")            # bot_won: seat0 loss, seat1 win
        first_prev = (await self.state(c0))["previous"]
        self.assertEqual(first_prev["outcome"], "bot_won")
        self.assertEqual((await self.state(c1))["game_records"]["gomoku"]["pvp_played"], 1)
        self.assertEqual((await self.state(watcher))["game_records"], {})
        # A watcher cannot leave the table / start anything from the result.
        data, _ = await self.action(watcher, "start", "number", expected=403)
        self.assertIn("先观战", data["error"])
        self.assertNotIn(self.scope, self.plugin.state.rooms)
        # A different conversation's access is not a seat member of this table.
        outsider_url = self.plugin.web.issue("test:FriendMessage:elsewhere", "test:FriendMessage:elsewhere",
                                             "v2-leave-outsider", "别的")
        outsider = await self.new_client()
        await self.login(outsider, outsider_url.rsplit("/#", 1)[1])
        body = {"action": "start", "value": "number", "id": uuid.uuid4().hex,
                "room_id": first_prev["id"], "revision": None}
        status, data = await self.post_json(outsider, "/api/action", body)
        self.assertNotEqual(status, 200, data)
        self.assertIn("过期", data.get("error", "") + "过期")
        self.assertNotIn(self.scope, self.plugin.state.rooms)
        # An unknown game key from a seat is refused and leaves the result intact.
        data, _ = await self.action(c1, "start", "不存在的游戏", expected=400)
        self.assertIn("没有找到", data["error"])
        self.assertNotIn(self.scope, self.plugin.state.rooms)
        self.assertEqual((await self.state(c1))["previous"]["id"], first_prev["id"])
        # seat1 (not the starter) picks 数字炸弹 from the library -> SOLO room for c1.
        solo_start, _ = await self.action(c1, "start", "number")
        self.assertEqual(self.room().mode, "solo")
        self.assertEqual(self.room().player_id, seat1_pid)
        self.assertEqual(solo_start["room"]["game"], "number")
        self.assertEqual(solo_start["room"]["phase"], "playing")
        self.assertFalse(solo_start["room"].get("pvp"))
        self.assertFalse(solo_start["room"].get("party"))
        self.assertNotIn("seats", solo_start["room"])
        self.assertNotIn("my_seat", solo_start["room"])
        # c0 is not part of c1's solo room; the old PvP record is untouched so far.
        c0_state = await self.state(c0)
        self.assertFalse(c0_state.get("room"))
        self.assertEqual(c0_state["game_records"]["gomoku"]["pvp_played"], 1)
        # Finish the solo round: it counts only the legacy totals, never PvP/party.
        self.room().data["answer"] = 6
        solo_done, _ = await self.action(c1, "move", "6")
        self.assertEqual(solo_done["previous"]["outcome"], "user_won")
        records1 = (await self.state(c1))["game_records"]
        self.assertEqual(records1["number"],
                         {"played": 1, "wins": 1, "losses": 0, "draws": 0, "completed": 0,
                          "pvp_played": 0, "pvp_wins": 0, "pvp_losses": 0, "pvp_draws": 0,
                          "party_played": 0, "party_wins": 0, "party_losses": 0, "party_draws": 0,
                          "party_completed": 0})
        self.assertEqual(records1["gomoku"]["pvp_played"], 1)
        self.assertEqual(records1["gomoku"]["pvp_wins"], 1)

        # Fresh PvP table: `again` still rematches the old seats; `start` with the
        # SAME game key afterwards is a solo round (leaving), not a rematch.
        message = await self.plugin.room_link_multi(self.fixture.event("/play_multi gomoku"), "gomoku")
        token2 = message.split("/#", 1)[1].split()[0].strip()
        await self.login(c0, token2, "v2-leave-pvp-zero")
        await self.login(c1, token2, "v2-leave-pvp-one")
        await self.action(c0, "start", "gomoku")
        await self.action(c0, "concede")
        old_prev = (await self.state(c0))["previous"]
        again, _ = await self.action(c1, "again", "gomoku")
        self.assertTrue(again["room"]["pvp"])
        self.assertEqual(again["room"]["game"], "gomoku")
        self.assertEqual([s["name"] for s in again["room"]["seats"]], ["玩家 1", "玩家 2"])
        self.assertEqual(self.room().mode, "pvp")
        # While the rematch is in flight, a stale `start` for a DIFFERENT game
        # must be refused (409), never mistaken for an idempotent rematch/leave.
        stale = {"action": "start", "value": "number", "id": uuid.uuid4().hex,
                 "room_id": old_prev["id"], "revision": None}
        status, data = await self.post_json(c0, "/api/action", stale)
        self.assertEqual(status, 409, data)
        self.assertEqual(self.room().mode, "pvp")
        self.assertEqual(self.room().game, "gomoku")
        await self.action(c0, "concede")            # seat 0's turn in the rematch
        same_game_solo, _ = await self.action(c0, "start", "gomoku")
        self.assertEqual(self.room().mode, "solo")
        self.assertEqual(same_game_solo["room"]["game"], "gomoku")
        self.assertFalse(same_game_solo["room"].get("pvp"))
        self.assertNotIn("seats", same_game_solo["room"])

    async def test_finished_party_library_start_leaves_for_solo_and_again_keeps_party(self):
        table = await self.new_party("gomoku", group="party-leave", count=2, watcher=True)
        c0, c1, watch = table["clients"][0], table["clients"][1], table["watch"]
        scope = table["scope"]
        def room():
            return self.plugin.state.rooms[scope]
        await self.action(c0, "start", "gomoku")
        await self.action(c1, "move", json.dumps({"x": 7, "y": 7}))
        for _ in range(100):
            st = await self.state(c0)
            if st.get("room") and st["room"]["view"]["next"] == "human" and not st.get("busy"):
                break
            await asyncio.sleep(0.05)
        await self.action(c0, "concede")
        prev = (await self.state(c1))["previous"]
        self.assertTrue(prev["party"])
        # Watcher cannot leave/start.
        data, _ = await self.action(watch, "start", "number", expected=403)
        self.assertIn("先观战", data["error"])
        # `again` from any seat still rematches the same 2-seat party lineup.
        again, _ = await self.action(c1, "again", "gomoku")
        self.assertTrue(again["room"]["party"])
        self.assertEqual(room().mode, "party")
        self.assertEqual(room().game, "gomoku")
        self.assertEqual(len(room().seats), 4)   # 2 active + 2 fillers (watcher is 5th)
        # Finish the rematch (c0 concedes on the human turn), then a seat picks
        # another game from the library -> SOLO number room for that seat.
        await self.action(c0, "concede")
        solo_start, _ = await self.action(c1, "start", "number")
        self.assertEqual(room().mode, "solo")
        self.assertEqual(room().game, "number")
        self.assertEqual(solo_start["room"]["game"], "number")
        self.assertFalse(solo_start["room"].get("party"))
        self.assertNotIn("seats", solo_start["room"])
        self.assertNotIn("my_seat", solo_start["room"])
        # Party records already written are unchanged by leaving (2 party matches).
        rec = (await self.state(c1))["game_records"]
        self.assertEqual(rec["gomoku"]["party_played"], 2)
        self.assertEqual(rec["gomoku"]["pvp_played"], 0)
if __name__ == "__main__":
    unittest.main()
