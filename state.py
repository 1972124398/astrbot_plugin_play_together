from __future__ import annotations

import copy
import json
import logging
import math
import os
import re
import shutil
import tempfile
import time
import uuid
from dataclasses import dataclass, field, fields
from datetime import datetime
from pathlib import Path

from .framework import PVP_GAMES, PVP_RESULTS, finished_room, room_game
from .games import GAMES

logger = logging.getLogger(__name__)

# A finished room updates exactly one personal counter.  Games the player put
# away (``stopped``), rooms that never really ended (empty outcome) and outcome
# names this version does not know yet are not counted: a footprint should
# never turn an abandoned or unknown ending into a "completion".
RECORD_KEYS = ("played", "wins", "losses", "draws", "completed")
RECORD_FIELDS = RECORD_KEYS[1:]
RECORD_OUTCOMES = {
    "user_won": "wins", "puzzle_win": "wins", "chain_complete": "wins",
    "bot_won": "losses", "puzzle_over": "losses", "adventure_loss": "losses",
    "draw": "draws",
    "story_finished": "completed", "adventure_end": "completed", "web_finished": "completed",
    "divination_finished": "completed", "tarot_finished": "completed",
}

# 0.32.0 multi-player footprint counters (flat, per player per game).  They sit
# next to the total fields above: the totals keep counting every finished round
# regardless of mode; these split PvP / party participation for achievements.
# PvP has no "completed" (it always ends with a win/loss/draw); party maps the
# same total field a solo finish would use (wins/losses/draws/completed).
PVP_RECORD_FIELDS = ("pvp_played", "pvp_wins", "pvp_losses", "pvp_draws")
PARTY_RECORD_FIELDS = ("party_played", "party_wins", "party_losses", "party_draws", "party_completed")
MULTI_RECORD_FIELDS = PVP_RECORD_FIELDS + PARTY_RECORD_FIELDS
RECORD_COUNT_LIMIT = 10 ** 9
SEAT_NAME_LIMIT = 16
HISTORY_LIMIT = 30
HISTORY_MODES = ("solo", "pvp", "party")
HISTORY_RESULTS = ("win", "loss", "draw", "completed")
_FIELD_HISTORY_RESULTS = {"wins": "win", "losses": "loss", "draws": "draw", "completed": "completed"}


def normalize_seat_name(value):
    """Validate and normalize a lobby nickname.

    Returns ``(name, error)``; exactly one is truthy.  Rules (contract A2):
    a string, no control characters/newlines anywhere, trimmed, inner runs of
    whitespace collapsed to one space, 1-16 Python characters after trimming.
    Emoji / Chinese / punctuation are kept as-is (the UI renders textContent).
    """
    if not isinstance(value, str):
        return "", "昵称需要是一段文字。"
    if re.search(r"[\x00-\x1f\x7f]", value):
        return "", "昵称里不能有换行或控制字符。"
    # JSON can carry lone UTF-16 surrogates ("\ud800"); they pass a string
    # check but can never be encoded into the UTF-8 save file.  Reject them
    # here so a nickname can never make persistence fail.
    if any(0xD800 <= ord(char) <= 0xDFFF for char in value):
        return "", "昵称里有无法保存的字符，换一个写法吧。"
    name = re.sub(r"\s+", " ", value).strip()
    if not name:
        return "", "昵称不能是空的，写一个 1–16 个字的称呼吧。"
    if len(name) > SEAT_NAME_LIMIT:
        return "", f"昵称最长 {SEAT_NAME_LIMIT} 个字，短一点更好记。"
    return name, ""

def clean_seats(value, limit=2):
    """Return well-formed, ordered seat entries for a multi-player table.

    Seats come from persisted or joined state; corrupt hand-edited entries must
    never crash a join, a finish or a snapshot.  PvP is strictly two seats
    (``limit=2``); a party table allows up to four (``limit=4``).  Only seats in
    ``range(limit)`` with a non-empty string player id survive, and one player
    can never hold two seats.
    """
    if not isinstance(value, (list, tuple)):
        return []
    seats = {}
    players = set()
    for item in value:
        if not isinstance(item, dict):
            continue
        seat = item.get("seat")
        if type(seat) is not int or not 0 <= seat < limit or seat in seats:
            continue
        player = item.get("player_id")
        if not isinstance(player, str) or not player or len(player) > 128 or player in players:
            continue
        name = item.get("name")
        name = name.strip()[:40] if isinstance(name, str) else ""
        seats[seat] = {"seat": seat, "player_id": player, "name": name or f"玩家 {seat + 1}"}
        players.add(player)
    return [seats[key] for key in sorted(seats)]


def clean_pvp_seats(value):
    """PvP tables are always exactly the two seats 0 and 1."""
    return clean_seats(value, 2)


def public_seats(seats, limit=2):
    """Names only: player ids are private seat credentials and never leave."""
    return [{"seat": seat["seat"], "name": seat["name"]} for seat in clean_seats(seats, limit)]


def seat_for_player(seats, player, limit=2):
    """Return the seat index (0..3) when *player* sits at this table, else None."""
    if not isinstance(player, str) or not player:
        return None
    for seat in clean_seats(seats, limit):
        if seat["player_id"] == player:
            return seat["seat"]
    return None


def record_count(value):
    """Counters in old or hand-edited saves must never break a finish.

    Booleans, strings, floats, negatives and zero all normalize to 0; absurd
    hand-edited values are capped at a sane upper bound.
    """
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        return 0
    return min(value, RECORD_COUNT_LIMIT)


def normalize_history_entry(item):
    """Keep only a safe, well-shaped personal history row (or None)."""
    if not isinstance(item, dict):
        return None
    game = item.get("game")
    mode = item.get("mode")
    result = item.get("result")
    if not (isinstance(game, str) and game and len(game) <= 80
            and mode in HISTORY_MODES and result in HISTORY_RESULTS):
        return None
    outcome = item.get("outcome") if isinstance(item.get("outcome"), str) else ""
    raw_time = item.get("time", 0)
    stamp = 0
    if type(raw_time) in (int, float) and math.isfinite(raw_time) and raw_time > 0:
        stamp = min(int(raw_time), 10 ** 12)
    players = item.get("players")
    if type(players) is not int or not 1 <= players <= 4:
        players = {"solo": 1, "pvp": 2, "party": 2}.get(mode, 1)
    return {"game": game, "mode": mode, "result": result, "outcome": outcome[:48],
            "time": stamp, "players": players}


def history_for(target, player):
    """Return a player's history from one target, newest first (safe copy)."""
    if not isinstance(target, Target) or not (isinstance(player, str) and player):
        return []
    raw = target.game_history.get(player) if isinstance(target.game_history, dict) else []
    if not isinstance(raw, list):
        return []
    pairs = []
    for index, item in enumerate(raw):
        clean = normalize_history_entry(item)
        if clean is not None:
            pairs.append((clean, index))
    pairs.sort(key=lambda pair: (pair[0]["time"], pair[1]), reverse=True)
    return [item for item, _ in pairs[:HISTORY_LIMIT]]


# The only view fields a game's ``restart`` reads back for a fresh round.  They
# are already public (difficulty and personal records); private state such as
# boards, answers, cards or timers must never be persisted as a "best".
BEST_FIELDS = (
    "difficulty", "best_score", "best_moves", "best_attempts", "best_time",
    "best_times", "best_moves_by_difficulty", "difficulties", "best_shots",
)
_DROP = object()


def _json_safe(value, depth=0, active=None):
    """Return a JSON-safe deep copy of *value*, or ``_DROP`` when nothing is left.

    A finished view comes from a game (or an old, hand-edited save), so keep
    only plain JSON scalars and recursively rebuilt dict/list containers.
    Unknown objects, non-string mapping keys, non-finite floats and cyclic
    references are dropped instead of breaking ``finish`` or the next save
    (``json.dump(..., allow_nan=False)``).
    """
    kind = type(value)
    if value is None or kind in (bool, int, str):
        return value
    if kind is float:
        return value if math.isfinite(value) else _DROP
    if depth >= 16 or kind not in (list, tuple, dict):
        return _DROP
    if active is None:
        active = set()
    marker = id(value)
    if marker in active:
        return _DROP
    active.add(marker)
    try:
        if kind is dict:
            safe = {}
            for key, item in value.items():
                if type(key) is not str:
                    continue
                clean = _json_safe(item, depth + 1, active)
                if clean is not _DROP:
                    safe[key] = clean
            return safe
        items = []
        for item in value:
            clean = _json_safe(item, depth + 1, active)
            if clean is not _DROP:
                items.append(clean)
        return items
    finally:
        active.discard(marker)


def _lifecycle_hook(room, hook, now, registry):
    """Call an optional handler ``on_pause``/``on_resume`` hook, best effort.

    Pause bookkeeping happens outside the room worker (idle expiry, startup
    restore), so a broken game hook must never stop a room from being paused.
    """
    handler = registry.get(room.game) if hasattr(registry, "get") else None
    callback = getattr(handler, hook, None)
    if not callable(callback):
        return
    try:
        callback(room.data, now)
    except Exception as error:  # noqa: BLE001 - hooks are best-effort bookkeeping
        logger.warning("Play Together %s hook for %s failed (%s)", hook, room.game, type(error).__name__)


def _settle_stopped_room(room, registry):
    """Let a game record its own stopped state when the shell ends the room.

    Shared stop actions and idle expiry finish small games without an explicit
    resign.  A game that separates "认输" (a counted loss via ``concede``) from
    "放弃本局" can provide ``abandon(data)``; it is preferred here so an
    abandoned table is never rendered as a victory/defeat.  Older games without
    the hook keep the previous ``concede`` fallback, while their saved rule
    state still stops saying "playing".
    Best effort only: a corrupt or removed game must not prevent expiry.
    """
    try:
        game = room_game(room, registry)
        abandon = getattr(game, "abandon", None)
        if callable(abandon):
            abandon(room.data)
        else:
            game.concede(room.data)
    except Exception as error:  # noqa: BLE001 - stopping bookkeeping is best effort
        logger.warning("Play Together could not settle stopped game %s (%s)", room.game, type(error).__name__)


@dataclass
class Room:
    scope: str
    origin: str
    game: str
    phase: str
    updated: float
    expires: float
    uid: str = field(default_factory=lambda: uuid.uuid4().hex)
    player_id: str = ""
    player_name: str = ""
    data: dict = field(default_factory=dict)
    revision: int = 0
    last_public: str = ""
    seen: list[str] = field(default_factory=list)
    paused_public: str = ""
    messages: list[dict] = field(default_factory=list)
    outcome: str = ""
    retention: float = 7 * 86400
    ai_due: float = 0
    channel: str = "web"
    chat_focus: bool = False  # legacy saves
    recorded: bool = False  # this room's finished result is already in game_records
    mode: str = "solo"  # "solo", "pvp" or "party"; legacy saves default to solo
    seats: list[dict] = field(default_factory=list)  # pvp 0..1 / party 0..3: [{seat, player_id, name}, ...]
    ticket: str = ""  # multi-player: shared-link lineage (the lobby uid), kept across start/rematch

    def __post_init__(self):
        if self.mode not in {"solo", "pvp", "party"}:
            self.mode = "solo"
        # PvP is strictly two seats; a party table can hold up to four.  This
        # keeps corrupt saves from smuggling a third seat into PvP logic.
        self.seats = clean_seats(self.seats, 2 if self.mode == "pvp" else 4)
        if not isinstance(self.ticket, str):
            self.ticket = ""

    @property
    def is_pvp(self):
        return self.mode == "pvp"

    @property
    def is_party(self):
        return self.mode == "party"

    @property
    def is_table(self):
        """True for either multi-player table mode (PvP or party)."""
        return self.mode in {"pvp", "party"}

    @property
    def ticket_id(self):
        """The shared-link identifier this table belongs to."""
        return self.ticket or self.uid

    def seat_of(self, player_id):
        if self.mode not in {"pvp", "party"}:
            return None
        return seat_for_player(self.seats, player_id, 2 if self.mode == "pvp" else 4)

    def is_member(self, player_id):
        return self.seat_of(player_id) is not None

    def seat_name(self, seat):
        for item in self.seats:
            if item["seat"] == seat:
                return item["name"]
        return f"玩家 {seat + 1}"

    def public_seats(self):
        return public_seats(self.seats, 2 if self.mode == "pvp" else 4)

    def record(self, role, text, kind="game", now=None):
        if text:
            message = {"id": uuid.uuid4().hex, "role": role, "text": text,
                       "kind": kind, "time": self.updated if now is None else now}
            self.messages.append(message)
            self.messages = self.messages[-120:]
            return message


@dataclass
class Target:
    last_invited: float = 0
    ignored: bool = False
    last_game: str = ""
    last_player: str = ""
    last_result: str = ""
    recent: list[dict] = field(default_factory=list)
    last_room_id: str = ""
    last_room: dict = field(default_factory=dict)
    chats: dict[str, list[dict]] = field(default_factory=dict)
    # {player_id: {game_key: {"played", "wins", "losses", "draws", "completed"}}}
    # Personal results only; a Target can be shared by several players of one
    # conversation, so counters are always looked up by player_id.
    game_records: dict = field(default_factory=dict)
    # {player_id: {game_key: {"difficulty", "best_attempts", ...}}}
    # Restart-safe personal bests per game; unlike last_room they survive
    # playing another game in between.  Written only by record_bests().
    game_bests: dict = field(default_factory=dict)
    # {player_id: [{"game", "mode", "result", "outcome", "time", "players"}]}
    # A bounded, newest-last personal match ledger.  Unlike ``game_records``
    # (aggregate counters) it lets the library show a 对局手账 without keeping
    # every room forever; only counted outcomes are appended, and each seat
    # gets its own perspective (PvP results are mirrored, party results shared).
    game_history: dict = field(default_factory=dict)


@dataclass
class WebAccess:
    scope: str
    origin: str
    player_id: str
    player_name: str
    expires: float
    invitation: str = ""
    receipts: list[dict] = field(default_factory=list)
    game: str = ""
    multi: bool = False  # shared join ticket: only /api/session may use it
    spectator: bool = False  # read-only watcher of a pvp table
    # action id -> {"url", "room_id", "ticket"}: the invite_link receipts so a
    # replayed action id returns the same shared URL instead of minting tickets.
    invite_urls: dict = field(default_factory=dict)

    def __post_init__(self):
        if not isinstance(self.multi, bool):
            self.multi = False
        if not isinstance(self.spectator, bool):
            self.spectator = False
        if not isinstance(self.invite_urls, dict):
            self.invite_urls = {}


@dataclass
class NovelChapter:
    chapter_id: str
    chapter_title: str
    sections: list[str]
    chapter: int = 1
    position: int = 0
    listened_at: float = 0
    last_section: int = -1
    narrations: dict[str, dict] = field(default_factory=dict)
    heard: dict[str, dict] = field(default_factory=dict)


@dataclass
class Novel(NovelChapter):
    title: str = ""
    premise: str = ""
    continuity: str = ""
    previous_listening: dict = field(default_factory=dict)
    chapters: dict[str, NovelChapter] = field(default_factory=dict)
    last_played: str = ""

    def find_chapter(self, chapter_id):
        return self if chapter_id == self.chapter_id else self.chapters.get(chapter_id)

    def next_chapter(self, chapter_id, chapter_title, sections, *, continuity=""):
        archived = NovelChapter(**{item.name: getattr(self, item.name) for item in fields(NovelChapter)})
        return Novel(chapter_id, chapter_title, sections, chapter=self.chapter + 1,
                     title=self.title, premise=self.premise, continuity=continuity,
                     previous_listening=self.previous_listening,
                     chapters={**self.chapters, self.chapter_id: archived})

    @classmethod
    def from_dict(cls, data):
        chapters = {key: NovelChapter(**chapter) for key, chapter in data.get("chapters", {}).items()}
        return cls(**{**data, "chapters": chapters})


@dataclass
class PlayState:
    rooms: dict[str, Room] = field(default_factory=dict)
    targets: dict[str, Target] = field(default_factory=dict)
    last_active: float = 0
    next_invite: float = 0
    revision: int = 0
    invite_day: str = ""
    invites_today: int = 0
    accesses: dict[str, WebAccess] = field(default_factory=dict)
    retired_rooms: dict[str, Room] = field(default_factory=dict)
    novels: dict[str, dict[str, Novel]] = field(default_factory=dict)
    workshop_stats: dict[str, dict[str, int]] = field(default_factory=dict)
    story_config_migrated: bool = False
    word_games_config_migrated: bool = False
    puzzle_games_config_migrated: bool = False
    expansion_games_config_migrated: bool = False
    sokoban_games_config_migrated: bool = False
    reversi_games_config_migrated: bool = False
    slide_games_config_migrated: bool = False
    twentyfour_games_config_migrated: bool = False
    sudoku_games_config_migrated: bool = False
    link_games_config_migrated: bool = False
    jungle_games_config_migrated: bool = False
    blackjack_games_config_migrated: bool = False
    hanoi_games_config_migrated: bool = False
    number_bomb_games_config_migrated: bool = False
    memory_duel_games_config_migrated: bool = False
    dots_boxes_games_config_migrated: bool = False
    idiom_wordle_games_config_migrated: bool = False
    nonogram_games_config_migrated: bool = False
    checkers_games_config_migrated: bool = False
    battleship_games_config_migrated: bool = False
    mastermind_games_config_migrated: bool = False
    ultimate_ttt_games_config_migrated: bool = False
    nine_morris_games_config_migrated: bool = False

    @classmethod
    def from_dict(cls, data):
        state = cls()
        for key in ("last_active", "next_invite", "revision", "invite_day", "invites_today",
                    "story_config_migrated", "word_games_config_migrated", "puzzle_games_config_migrated",
                    "expansion_games_config_migrated", "sokoban_games_config_migrated",
                    "reversi_games_config_migrated", "slide_games_config_migrated",
                    "twentyfour_games_config_migrated", "sudoku_games_config_migrated",
                    "link_games_config_migrated", "jungle_games_config_migrated",
                    "blackjack_games_config_migrated", "hanoi_games_config_migrated",
                    "number_bomb_games_config_migrated", "memory_duel_games_config_migrated",
                    "dots_boxes_games_config_migrated",
                    "idiom_wordle_games_config_migrated",
                    "nonogram_games_config_migrated",
                    "checkers_games_config_migrated",
                    "battleship_games_config_migrated",
                    "mastermind_games_config_migrated",
                    "ultimate_ttt_games_config_migrated",
                    "nine_morris_games_config_migrated",
                    "workshop_stats"):
            if key in data:
                setattr(state, key, data[key])
        for scope, room in data.get("rooms", {}).items():
            state.rooms[scope] = Room(**room)
        for uid, room in data.get("retired_rooms", {}).items():
            state.retired_rooms[uid] = Room(**room)
        for origin, target in data.get("targets", {}).items():
            state.targets[origin] = Target(**target)
        for digest, access in data.get("accesses", {}).items():
            state.accesses[digest] = WebAccess(**access)
        for scope, books in data.get("novels", {}).items():
            state.novels[scope] = {player: Novel.from_dict(book) for player, book in books.items()}
        return state

    def touch(self, now, delay, origin="", human=True):
        self.last_active = now
        self.next_invite = now + delay
        self.revision += 1
        if origin and human:
            self.targets.setdefault(origin, Target()).ignored = False

    def retire_unavailable_games(self, available, now):
        invitations = set()
        for scope, room in list(self.rooms.items()):
            if room.game in available:
                continue
            if room.phase == "invite" and not room.player_id:
                invitations.add((scope, room.uid))
            else:
                if room.phase == "playing":
                    room.expires = now + room.retention
                self.retired_rooms[room.uid] = room
                if room.player_id and room.messages:
                    target = self.targets.setdefault(room.origin, Target())
                    if not target.chats.get(room.player_id):
                        target.chats[room.player_id] = list(room.messages)
            del self.rooms[scope]
        for access in self.accesses.values():
            if access.multi or access.spectator:
                continue
            if not access.player_id and (access.scope, access.invitation) in invitations:
                access.player_id = "web:" + uuid.uuid4().hex
                access.player_name = "你"
                access.invitation = ""

    def restore_available_rooms(self, available, now, registry=GAMES):
        for room in sorted(self.retired_rooms.values(), key=lambda item: item.updated, reverse=True):
            if room.game not in available or room.expires <= now or room.scope in self.rooms:
                continue
            if room.phase not in {"playing", "paused"}:
                continue
            if room.phase == "playing":
                _lifecycle_hook(room, "on_pause", now, registry)
            room.phase = "paused"
            room.paused_public = room.paused_public or room.last_public
            room.revision += 1
            room.ai_due = 0
            self.rooms[room.scope] = self.retired_rooms.pop(room.uid)

    def expire(self, now, registry=GAMES):
        self.accesses = {key: access for key, access in self.accesses.items() if access.expires > now}
        self.retired_rooms = {uid: room for uid, room in self.retired_rooms.items() if room.expires > now}
        expired = []
        for scope, room in list(self.rooms.items()):
            if room.expires <= now:
                expired.append(scope)
                if room.phase == "playing":
                    _lifecycle_hook(room, "on_pause", now, registry)
                    room.phase = "paused"
                    room.revision += 1
                    room.paused_public = room.last_public
                    room.expires = now + room.retention
                    room.ai_due = 0
                    room.record("system", "先帮你留着这一局，回来接着玩。")
                elif room.phase == "invite":
                    self.rooms.pop(scope)
                    # A shared PvP/party lobby is a table the user opened on
                    # purpose; its timeout must not suppress bot-initiated
                    # invitations in that conversation (only solo invites do).
                    if room.mode == "solo":
                        self.targets.setdefault(room.origin, Target()).ignored = True
                else:
                    self.rooms.pop(scope)
                    # PvP concede means "the side to move forfeits"; a party
                    # concede is the whole team losing.  Neither an idle stop is
                    # a forfeit.  Settling it would make the saved view name a
                    # winner while the top-level outcome/records say "stopped".
                    # Leave the board as it was for both table modes.
                    if room.mode not in {"pvp", "party"}:
                        _settle_stopped_room(room, registry)
                    self.finish(room, "这局已收好，想玩时可以再来一局。", now, registry)
        return expired

    def finish(self, room, result, now, registry=GAMES):
        target = self.targets.setdefault(room.origin, Target())
        target.last_game = room.game
        target.last_player = room.player_id
        target.last_result = result
        target.last_room_id = room.uid
        target.last_room = finished_room(room, result, registry)
        if room.mode in {"pvp", "party"}:
            # Both seats (and spectators) read the finished match from
            # target.last_room.  Seats are stored top-level so the web shell can
            # decide visibility and flip the outcome per viewer without ever
            # touching the shared stored snapshot.
            target.last_room["pvp"] = room.mode == "pvp"
            target.last_room["party"] = room.mode == "party"
            target.last_room["mode"] = room.mode
            target.last_room["seats"] = copy.deepcopy(room.seats)
            target.last_room["ticket"] = room.ticket_id
        target.recent.append({"game": room.game, "result": result[:500], "time": now})
        target.recent = target.recent[-4:]
        counted = self.record_result(target, room)
        if counted:
            self.record_history(target, room, now)
        view = target.last_room.get("view") if isinstance(target.last_room, dict) else None
        self.record_bests(target, room, view)

    def record_result(self, target, room):
        """Count a truly finished room once for its player, per game.

        ``Room.recorded`` (also persisted with the room) keeps repeated
        ``finish`` calls, e.g. from crash recovery and a later retry, from
        double counting.  Rooms without a claimed player are never counted.
        Hand-edited saves may hold lists/dicts where an id, game key or outcome
        name belongs; those rooms are settled without counting instead of
        raising ``TypeError`` from a mapping lookup.
        """
        if room.recorded:
            return False
        if room.mode == "pvp":
            return self._record_pvp_result(target, room)
        if room.mode == "party":
            return self._record_party_result(target, room)
        player = room.player_id
        if not (isinstance(player, str) and player):
            return False
        outcome = room.outcome
        game = room.game
        if not (isinstance(outcome, str) and isinstance(game, str) and game):
            # Nothing can be counted, but the claimed room is settled: a retry
            # or a later repaired value must not turn a broken save into a count.
            room.recorded = True
            return False
        room.recorded = True
        field = RECORD_OUTCOMES.get(outcome)
        if field is None:
            return False
        records = target.game_records
        if not isinstance(records, dict):
            records = target.game_records = {}
        players = records.get(player)
        if not isinstance(players, dict):
            players = records[player] = {}
        stats = players.get(game)
        if not isinstance(stats, dict):
            stats = players[game] = {}
        counts = {key: record_count(stats.get(key)) for key in RECORD_FIELDS}
        counts[field] += 1
        stats.update(counts)
        stats["played"] = sum(counts.values())
        return True

    def _record_pvp_result(self, target, room):
        """Count a finished two-seat table once for BOTH participants.

        ``room.outcome`` keeps the seat-0 perspective used by every game
        (``user_won`` = seat 0 wins, ``bot_won`` = seat 1 wins).  Each seat gets
        its own mirrored counters.  Abandoned/unknown endings count for nobody.
        """
        room.recorded = True
        outcome = room.outcome
        game = room.game
        seats = clean_pvp_seats(room.seats)
        if not (isinstance(outcome, str) and isinstance(game, str) and game):
            return False
        if outcome == "user_won":
            fields = ("wins", "losses")
        elif outcome == "bot_won":
            fields = ("losses", "wins")
        elif outcome == "draw":
            fields = ("draws", "draws")
        else:
            return False
        counted = False
        for seat in seats:
            field = fields[seat["seat"]]
            # Keep the legacy totals mirrored as before AND count this seat's
            # PvP footprint: pvp_played + the matching pvp_wins/losses/draws.
            self._bump_record(target, seat["player_id"], game, field,
                              extra=(("pvp_played", 1), (f"pvp_{field}", 1)),
                              family=PVP_RECORD_FIELDS)
            counted = True
        return counted

    def _record_party_result(self, target, room):
        """Count a finished party table once for EVERY seated teammate.

        The whole party played the same human side, so each seat gets the same
        solo outcome counter (``user_won`` -> wins, ``puzzle_win`` -> wins,
        ``bot_won`` -> losses, ``draw`` -> draws, ``story_finished`` ->
        completed, ...).  ``stopped``/unknown endings count for nobody.
        """
        room.recorded = True
        outcome = room.outcome
        game = room.game
        seats = clean_seats(room.seats, 4)
        if not (isinstance(outcome, str) and isinstance(game, str) and game):
            return False
        field = RECORD_OUTCOMES.get(outcome)
        if field is None:
            return False
        counted = False
        for seat in seats:
            # Same team outcome for every seat; party_* mirrors the solo field
            # (puzzle_win -> party_wins, puzzle_over -> party_losses,
            # story_finished -> party_completed, ...).
            self._bump_record(target, seat["player_id"], game, field,
                              extra=(("party_played", 1), (f"party_{field}", 1)),
                              family=PARTY_RECORD_FIELDS)
            counted = True
        return counted

    def record_history(self, target, room, now):
        """Append one counted result per seat to the personal 对局手账.

        Called only for outcomes that also update ``game_records`` (so
        abandoned/unknown endings never appear as played rounds).  PvP keeps
        each seat's own perspective; party shares the team's result.  The
        ledger is bounded to :data:`HISTORY_LIMIT` rows per player.
        """
        if not isinstance(room, Room) or not (isinstance(room.game, str) and room.game):
            return False
        stamp = 0
        if type(now) in (int, float) and math.isfinite(now) and now > 0:
            stamp = min(int(now), 10 ** 12)
        game = room.game
        entries = []
        if room.mode == "pvp":
            outcome = room.outcome
            if outcome not in {"user_won", "bot_won", "draw"}:
                return False
            seats = clean_pvp_seats(room.seats)
            if len(seats) != 2:
                return False
            for seat in seats:
                seat_index = seat["seat"]
                viewer = outcome if seat_index == 0 else {"user_won": "bot_won",
                                                         "bot_won": "user_won",
                                                         "draw": "draw"}[outcome]
                result = {"user_won": "win", "bot_won": "loss", "draw": "draw"}[viewer]
                entries.append((seat["player_id"], viewer, result, 2))
        elif room.mode == "party":
            outcome = room.outcome
            result = _FIELD_HISTORY_RESULTS.get(RECORD_OUTCOMES.get(outcome))
            if result is None:
                return False
            seats = clean_seats(room.seats, 4)
            if not seats:
                return False
            for seat in seats:
                entries.append((seat["player_id"], outcome if isinstance(outcome, str) else "",
                                result, len(seats)))
        else:
            outcome = room.outcome
            result = _FIELD_HISTORY_RESULTS.get(RECORD_OUTCOMES.get(outcome))
            if result is None or not (isinstance(room.player_id, str) and room.player_id):
                return False
            entries.append((room.player_id, outcome, result, 1))
        history = target.game_history if isinstance(target.game_history, dict) else None
        if history is None:
            history = target.game_history = {}
        wrote = False
        for player, viewer, result, players in entries:
            if not (isinstance(player, str) and player):
                continue
            old = history.get(player)
            clean = []
            if isinstance(old, list):
                for item in old:
                    normalized = normalize_history_entry(item)
                    if normalized is not None:
                        clean.append(normalized)
            clean.append({"game": game, "mode": room.mode if room.mode in HISTORY_MODES else "solo",
                          "result": result, "outcome": viewer, "time": stamp, "players": players})
            history[player] = clean[-HISTORY_LIMIT:]
            wrote = True
        return wrote

    @staticmethod
    def _bump_record(target, player, game, field, extra=(), family=()):
        records = target.game_records
        if not isinstance(records, dict):
            records = target.game_records = {}
        players = records.get(player)
        if not isinstance(players, dict):
            players = records[player] = {}
        stats = players.get(game)
        if not isinstance(stats, dict):
            stats = players[game] = {}
        counts = {key: record_count(stats.get(key)) for key in RECORD_FIELDS}
        counts[field] += 1
        stats.update(counts)
        stats["played"] = sum(counts.values())
        # Multi-player footprint counters are parallel to (not part of) the
        # totals above, so ``played`` is never recomputed from them.  Solo
        # finishes pass no extra fields and therefore never grow them.
        # First normalise any hand-edited existing footprint values (leaving
        # absent keys absent, so solo records stay legacy-shaped).
        for name in MULTI_RECORD_FIELDS:
            if name in stats:
                stats[name] = record_count(stats[name])
        # A PvP finish writes the whole PvP family (zeros included); a party
        # finish writes the whole party family.  Solo passes no family, so its
        # raw records stay legacy-shaped (readers still see 0 via records_for).
        for name in family or ():
            stats[name] = record_count(stats.get(name))
        for name, delta in extra or ():
            stats[name] = min(record_count(stats.get(name)) + delta, RECORD_COUNT_LIMIT)

    def record_bests(self, target, room, view):
        """Keep the restart-safe personal bests from a finished view.

        A game's ``restart`` only reads a small whitelist of already-public
        fields (difficulty and personal records).  Saving those per player and
        per game, instead of only keeping ``last_room`` for one game, lets a
        player switch games and still come back to their earlier bests.

        Only :data:`BEST_FIELDS` are copied, and only as JSON-safe primitives
        and rebuilt containers.  Corrupt views, field shapes or target mappings
        are ignored best-effort; they must never break a finish.
        """
        if room.mode in {"pvp", "party"} or not isinstance(view, dict):
            return False
        player = room.player_id
        game = room.game
        if not (isinstance(player, str) and player and isinstance(game, str) and game):
            return False
        safe = {}
        for key in BEST_FIELDS:
            if key not in view:
                continue
            clean = _json_safe(view[key])
            if clean is not _DROP:
                safe[key] = clean
        if not safe:
            return False
        bests = target.game_bests
        if not isinstance(bests, dict):
            bests = target.game_bests = {}
        players = bests.get(player)
        if not isinstance(players, dict):
            players = bests[player] = {}
        previous = players.get(game)
        # Merge over the old entry so a view that omits one record (or an old
        # save holding only part of the whitelist) never erases the others.
        merged = {}
        if isinstance(previous, dict):
            for key in BEST_FIELDS:
                if key in previous:
                    clean = _json_safe(previous[key])
                    if clean is not _DROP:
                        merged[key] = clean
        merged.update(safe)
        players[game] = merged
        return True

    def reserve_invite(self, origin, now):
        day = datetime.fromtimestamp(now).date().isoformat()
        if self.invite_day != day:
            self.invite_day, self.invites_today = day, 0
        self.invites_today += 1
        self.targets.setdefault(origin, Target()).last_invited = now


class Store:
    def __init__(self, directory):
        self.path = Path(directory) / "play.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def load(self):
        if not self.path.exists():
            return PlayState()
        try:
            return PlayState.from_dict(json.loads(self.path.read_text(encoding="utf-8")))
        except (ValueError, TypeError, AttributeError):
            # Preserve recoverable user data before the plugin starts fresh.
            backup = self.path.with_name("play.invalid-" + uuid.uuid4().hex[:8] + ".json")
            shutil.copyfile(self.path, backup)
            raise ValueError("Invalid game state; original saved as " + backup.name) from None

    def save(self, data):
        save_json(self.path, data)


def save_json(path, data):
    descriptor, temporary = tempfile.mkstemp(prefix=path.stem + "-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        # Windows scanners/indexers may briefly hold the freshly written file;
        # a short bounded retry beats surfacing a 500 after the action already
        # succeeded.  Any other error (or a persistent lock) still propagates.
        for attempt in range(4):
            try:
                os.replace(temporary, path)
                break
            except PermissionError:
                if attempt == 3:
                    raise
                time.sleep(0.05 * (2 ** attempt))
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
