"""Transport-independent room projections and operation errors."""

import copy

from .browser_game import BrowserGame
from .games import GAMES, game_category, game_terms
from .studio_games import Adventure


class ActionError(ValueError):
    def __init__(self, message, status=409):
        super().__init__(message)
        self.status = status


# Only these games can be seated at a multi-player table (contract v1).
# Games that support two-seat PvP.  ``PlayTogether.pvp_games()`` intersects
# this with the enabled/registered games, so names registered later (or not
# available in an older config) are simply skipped instead of crashing.
PVP_GAMES = ("gomoku", "xiangqi", "connect_four", "reversi", "jungle_chess",
  "number_bomb", "memory_duel", "dots_boxes", "checkers", "ultimate_ttt", "nine_morris")
PVP_RESULTS = {"user_won", "bot_won", "draw"}
PVP_DONE = PVP_RESULTS | {"stopped"}


def pvp_result_of(room, view=None):
    """Terminal outcome of a PvP room, read from the room or its game view.

    Games keep ``next`` differently once a game is over (some use "finished",
    some keep the next side after a win or a forfeit), so terminal state is
    always derived from phase/outcome/status first, never from ``next`` alone.
    """
    outcome = getattr(room, "outcome", "")
    if isinstance(outcome, str) and outcome in PVP_DONE:
        return outcome
    if isinstance(view, dict):
        for key in ("outcome", "status"):
            value = view.get(key)
            if value in PVP_DONE:
                return value
    return ""


def pvp_turn_state(room, view=None):
    """Return per-table turn/winner metadata for one PvP room.

    ``turn_seat`` is only set while the room is actively playing and the game
    is not over.  A paused, ending or finished table has no turn seat, so a
    stale ``next`` from a finished game can never hand out a move.
    """
    outcome = pvp_result_of(room, view)
    status = view.get("status") if isinstance(view, dict) else ""
    view_outcome = view.get("outcome") if isinstance(view, dict) else ""
    terminal = bool(
        getattr(room, "phase", "") in {"ending", "finished"}
        or outcome
        or status in PVP_DONE
        or view_outcome in PVP_DONE
        or (isinstance(view, dict) and view.get("next") == "finished")
    )
    turn_seat = None
    if getattr(room, "phase", "") == "playing" and not terminal and isinstance(view, dict):
        if view.get("next") == "human":
            turn_seat = 0
        elif view.get("next") == "ai":
            turn_seat = 1
    winner_seat = {"user_won": 0, "bot_won": 1}.get(outcome) if outcome in PVP_RESULTS else None
    return {"outcome": outcome, "terminal": terminal, "turn_seat": turn_seat, "winner_seat": winner_seat}


def catalog(enabled, registry=GAMES):
    entries = []
    for key in dict.fromkeys(enabled):
        game = registry.get(key)
        if game is None:
            continue
        category = game_category(game)
        entries.append({"key": key, "name": game.name, "short_name": game.short_name or game.name,
                        "description": game.description, "icon": game.icon, "script": game.web_script,
                        "category": category.label, "category_id": category.key, "category_order": category.order,
                        "aliases": sorted(game_terms(key, game)), "duration": game.duration,
                        "quick_messages": game.quick_messages})
        if getattr(game, "edition", 0):
            entries[-1].update(edition=game.edition, release_note=game.release_note)
    return entries


def room_game(room, registry):
    game = registry[room.game]
    if source := room.data.get("workshop_web"):
        return BrowserGame(source, room.data["version"])
    if isinstance(game, BrowserGame) and room.data:
        if room.game in GAMES:
            return GAMES[room.game]
        return Adventure(room.data["definition"], room.data["version"])
    if room.game not in GAMES and "definition" in room.data:
        # Keep an in-progress adventure on the definition it was opened with.
        return Adventure(room.data["definition"], room.data.get("version", 1))
    return game


def public_room(room, registry=GAMES):
    game = room_game(room, registry)
    ready = room.phase != "invite" and bool(room.data)
    view = copy.deepcopy(game.public(room.data, "human")) if ready else {}
    body = {"id": room.uid, "game": room.game, "name": view.get("game_name", game.name), "phase": room.phase,
            "revision": room.revision, "player": room.player_name or "你", "updated": room.updated,
            "participants": [{"id": "human", "name": room.player_name or "你", "role": "human"},
                             {"id": "ai", "name": "伙伴", "role": "ai"}],
            "last_reply": "" if room.phase == "invite" else room.last_public, "outcome": room.outcome,
            "view": view,
            "controls": game.controls(room.data) if ready else {},
            "messages": copy.deepcopy(room.messages), "script": game.web_script}
    mode = getattr(room, "mode", "solo")
    if mode in {"pvp", "party"}:
        seats = room.public_seats()
        names = {seat["seat"]: seat["name"] for seat in seats}
        first, second = names.get(0, "玩家 1"), names.get(1, "玩家 2")
        if mode == "pvp":
            body.update({"pvp": True, "mode": "pvp", "seats": seats, "ticket": room.ticket_id,
                         "player": room.player_name or first,
                         "participants": [{"id": "human", "name": first, "role": "human"},
                                          {"id": "ai", "name": second, "role": "ai"}]})
        else:
            # Party members all play the same human side.  ``pvp`` must never be
            # true here: every game's JS takes its solo branch for party rooms.
            body.update({"party": True, "pvp": False, "mode": "party", "seats": seats,
                         "ticket": room.ticket_id, "player": room.player_name or first,
                         "participants": [*({"id": f"seat-{seat['seat']}", "name": seat["name"],
                                             "role": "human"} for seat in seats),
                                          {"id": "ai", "name": "伙伴", "role": "ai"}]})
    return body


def finished_room(room, result, registry=GAMES):
    try:
        snapshot = public_room(room, registry)
    except (KeyError, TypeError, ValueError):
        # Older saves may have a game that was removed or an incomplete ruleset.
        snapshot = {"id": room.uid, "game": room.game, "revision": room.revision,
                    "updated": room.updated, "messages": copy.deepcopy(room.messages),
                    "view": {}, "controls": {}, "script": ""}
    if source := room.data.get("workshop_web"):
        snapshot["workshop_web"] = source
    return {**snapshot, "phase": "finished", "last_reply": result,
            "outcome": room.outcome or "stopped", "requests": list(room.seen)}


def model_game(value):
    """Keep the position and result, without UI controls or duplicate transcripts."""
    if not isinstance(value, dict):
        return value
    value = {key: item for key, item in value.items()
             if key not in {"messages", "controls", "participants", "script", "legal_moves", "workshop_web",
                            "workshop_checkpoint", "seats", "ticket"}}
    if "view" in value:
        value["view"] = model_game(value["view"])
    if isinstance(value.get("chapters"), list):
        value["chapters"] = value["chapters"][-2:]
    board = value.get("board")
    if isinstance(board, list) and all(isinstance(row, list) for row in board):
        value["board"] = [" ".join(str(cell) if cell else "." for cell in row) for row in board]
    return value


def committed_scene(snapshot, registry=GAMES):
    """Small factual bridge for both transports, including pre-upgrade saves.

    PvP snapshots describe two human seats, never "the user vs the AI
    companion": the ``human``/``ai`` keys only name the rule sides (seat 0 first
    mover / seat 1 second mover), so the scene uses seat names and neutral
    results that read correctly from either player's perspective.
    """
    game = registry.get(snapshot.get("game"))
    view = snapshot.get("view", snapshot)
    details = game.scene_details(view) if game else None
    if details is None:
        return None
    pvp = bool(snapshot.get("pvp") or (isinstance(view, dict) and view.get("pvp"))
               or (isinstance(details, dict) and details.get("pvp")))
    party = bool(snapshot.get("party") or (isinstance(view, dict) and view.get("party"))
                 or (isinstance(details, dict) and details.get("party")))
    if party and not pvp:
        # A co-op table: several seated friends all played the SAME human side
        # against the companion / AI opponent.  No seat-vs-seat wording here.
        raw = snapshot.get("seats") or (view.get("seats") if isinstance(view, dict) else None) or []
        ordered = sorted(((item.get("seat"), item.get("name")) for item in raw
                          if isinstance(item, dict) and type(item.get("seat")) is int),
                         key=lambda pair: pair[0])
        names = [name for _, name in ordered if isinstance(name, str) and name] or ["玩家 1", "玩家 2"]
        team = "、".join(names)
        outcome = snapshot.get("outcome", "")
        scene = {"game": game.name, "phase": snapshot.get("phase", ""),
                 "outcome": outcome, "updated": snapshot.get("updated", 0),
                 "party": True, "seat_names": names,
                 "seats": [{"seat": index, "name": name} for index, name in enumerate(names)],
                 "player_roles": {"human": f"好友队（{team}）", "ai": "AI 伙伴"},
                 **details}
        scene["result"] = {
            "user_won": "好友队获胜", "bot_won": "AI 伙伴获胜", "draw": "和棋",
            "puzzle_win": "好友队完成挑战", "puzzle_over": "挑战结束，未完成目标",
            "chain_complete": "好友队完成接龙挑战", "story_finished": "故事写完了",
            "adventure_loss": "这次探索结束了", "adventure_end": "走到了故事的结局",
            "web_finished": "这局已结束", "divination_finished": "已成卦",
            "tarot_finished": "抽牌完成", "stopped": "这局已收起",
        }.get(outcome, "尚未结束")
        return scene
    if pvp:
        raw = snapshot.get("seats") or (view.get("seats") if isinstance(view, dict) else None)
        names = {seat.get("seat"): seat.get("name") for seat in raw or [] if isinstance(seat, dict)}
        stored = [item for item in ((view.get("seat_names") if isinstance(view, dict) else None)
                                    or (details.get("seat_names") if isinstance(details, dict) else None) or [])
                  if isinstance(item, str) and item]
        first = names.get(0) or (stored[0] if len(stored) > 0 and stored[0] else "玩家 1")
        second = names.get(1) or (stored[1] if len(stored) > 1 and stored[1] else "玩家 2")
        outcome = snapshot.get("outcome", "")
        # ``winner_seat`` is absolute and comes with per-view snapshots (where
        # seat 1's outcome is already mirrored). Live and stored snapshots keep
        # the seat-0 convention: user_won = seat 0 wins, bot_won = seat 1 wins.
        winner = snapshot.get("winner_seat")
        if type(winner) is not int or winner not in (0, 1):
            winner = None
        if winner is None and outcome in {"user_won", "bot_won"}:
            if snapshot.get("my_seat") == 1 and "winner_seat" in snapshot:
                outcome = "bot_won" if outcome == "user_won" else "user_won"
            winner = 0 if outcome == "user_won" else 1
        scene = {"game": game.name, "phase": snapshot.get("phase", ""),
                 "outcome": snapshot.get("outcome", ""), "updated": snapshot.get("updated", 0),
                 "pvp": True, "seat_names": [first, second], "winner_seat": winner,
                 "seats": [{"seat": 0, "name": first}, {"seat": 1, "name": second}],
                 "player_roles": {"human": f"席位 0 · {first}（先手）", "ai": f"席位 1 · {second}（后手）"},
                 **details}
        if scene["outcome"] == "draw":
            scene["result"] = "和棋"
        elif scene["outcome"] == "stopped":
            scene["result"] = "这局已收起"
        elif winner == 0:
            scene["result"] = f"{first}（席位 0）获胜"
        elif winner == 1:
            scene["result"] = f"{second}（席位 1）获胜"
        else:
            scene["result"] = "尚未结束"
        return scene
    scene = {"game": game.name, "phase": snapshot.get("phase", ""),
             "outcome": snapshot.get("outcome", ""), "updated": snapshot.get("updated", 0),
             "player_roles": game.player_roles, **details}
    scene["result"] = {"bot_won": "你（AI伙伴）获胜", "user_won": "用户获胜", "draw": "和棋",
                       "puzzle_win": "用户完成挑战", "puzzle_over": "挑战结束，未完成目标",
                       "stopped": "这局已收起"}.get(scene["outcome"], "尚未结束")
    return scene
