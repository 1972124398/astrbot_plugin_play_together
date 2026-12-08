from __future__ import annotations

import json
import os
import shutil
import tempfile
import uuid
from dataclasses import dataclass, field, fields
from datetime import datetime
from pathlib import Path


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
    story_config_migrated: bool = False

    @classmethod
    def from_dict(cls, data):
        state = cls()
        for key in ("last_active", "next_invite", "revision", "invite_day", "invites_today", "story_config_migrated"):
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
                room.expires = now + room.retention
                self.retired_rooms[room.uid] = room
                if room.player_id and room.messages:
                    target = self.targets.setdefault(room.origin, Target())
                    if not target.chats.get(room.player_id):
                        target.chats[room.player_id] = list(room.messages)
            del self.rooms[scope]
        for access in self.accesses.values():
            if not access.player_id and (access.scope, access.invitation) in invitations:
                access.player_id = "web:" + uuid.uuid4().hex
                access.player_name = "你"
                access.invitation = ""

    def restore_available_rooms(self, available, now):
        for room in sorted(self.retired_rooms.values(), key=lambda item: item.updated, reverse=True):
            if room.game not in available or room.expires <= now or room.scope in self.rooms:
                continue
            if room.phase not in {"playing", "paused"}:
                continue
            room.phase = "paused"
            room.paused_public = room.paused_public or room.last_public
            room.revision += 1
            room.ai_due = 0
            self.rooms[room.scope] = self.retired_rooms.pop(room.uid)

    def expire(self, now):
        self.accesses = {key: access for key, access in self.accesses.items() if access.expires > now}
        self.retired_rooms = {uid: room for uid, room in self.retired_rooms.items() if room.expires > now}
        expired = []
        for scope, room in list(self.rooms.items()):
            if room.expires <= now:
                expired.append(scope)
                if room.phase == "playing":
                    room.phase = "paused"
                    room.revision += 1
                    room.paused_public = room.last_public
                    room.expires = now + room.retention
                    room.ai_due = 0
                    room.record("system", "先帮你留着这一局，回来接着玩。")
                elif room.phase == "invite":
                    self.rooms.pop(scope)
                    self.targets.setdefault(room.origin, Target()).ignored = True
                else:
                    self.rooms.pop(scope)
                    self.finish(room, "这局已收好，想玩时可以再来一局。", now)
        return expired

    def finish(self, room, result, now, snapshot=None):
        target = self.targets.setdefault(room.origin, Target())
        target.last_game = room.game
        target.last_player = room.player_id
        target.last_result = result
        target.last_room_id = room.uid
        target.last_room = snapshot or {"id": room.uid, "game": room.game, "phase": "finished",
                                        "revision": room.revision, "last_reply": result,
                                        "messages": room.messages, "outcome": room.outcome}
        target.recent.append({"game": room.game, "result": result[:500], "time": now})
        target.recent = target.recent[-4:]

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
        descriptor, temporary = tempfile.mkstemp(prefix="play-", suffix=".tmp", dir=self.path.parent)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(data, stream, ensure_ascii=False, allow_nan=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
