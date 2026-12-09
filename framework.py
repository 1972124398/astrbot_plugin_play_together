"""Transport-independent room projections and operation errors."""

import copy

from .games import GAMES, game_category, game_terms


class ActionError(ValueError):
    def __init__(self, message, status=409):
        super().__init__(message)
        self.status = status


def catalog(enabled):
    entries = []
    for key in dict.fromkeys(enabled):
        game = GAMES.get(key)
        if game is None:
            continue
        category = game_category(game)
        entries.append({"key": key, "name": game.name, "short_name": game.short_name or game.name,
                        "description": game.description, "icon": game.icon, "script": game.web_script,
                        "category": category.label, "category_id": category.key, "category_order": category.order,
                        "aliases": sorted(game_terms(key, game)), "duration": game.duration,
                        "quick_messages": game.quick_messages})
    return entries


def public_room(room):
    game = GAMES[room.game]
    ready = room.phase != "invite" and bool(room.data)
    return {"id": room.uid, "game": room.game, "name": game.name, "phase": room.phase,
            "revision": room.revision, "player": room.player_name or "你", "updated": room.updated,
            "participants": [{"id": "human", "name": room.player_name or "你", "role": "human"},
                             {"id": "ai", "name": "伙伴", "role": "ai"}],
            "last_reply": "" if room.phase == "invite" else room.last_public, "outcome": room.outcome,
            "view": copy.deepcopy(game.public(room.data, "human")) if ready else {},
            "controls": game.controls(room.data) if ready else {},
            "messages": copy.deepcopy(room.messages), "script": game.web_script}


def finished_room(room, result):
    try:
        snapshot = public_room(room)
    except (KeyError, TypeError, ValueError):
        # Older saves may have a game that was removed or an incomplete ruleset.
        snapshot = {"id": room.uid, "game": room.game, "revision": room.revision,
                    "updated": room.updated, "messages": copy.deepcopy(room.messages),
                    "view": {}, "controls": {}, "script": ""}
    return {**snapshot, "phase": "finished", "last_reply": result,
            "outcome": room.outcome or "stopped", "requests": list(room.seen)}


def model_game(value):
    """Keep the position and result, without UI controls or duplicate transcripts."""
    if not isinstance(value, dict):
        return value
    value = {key: item for key, item in value.items()
             if key not in {"messages", "controls", "participants", "script", "legal_moves"}}
    if "view" in value:
        value["view"] = model_game(value["view"])
    if isinstance(value.get("chapters"), list):
        value["chapters"] = value["chapters"][-2:]
    board = value.get("board")
    if isinstance(board, list) and all(isinstance(row, list) for row in board):
        value["board"] = [" ".join(str(cell) if cell else "." for cell in row) for row in board]
    return value


def committed_scene(snapshot):
    """Small factual bridge for both transports, including pre-upgrade saves."""
    game = GAMES.get(snapshot.get("game"))
    details = game.scene_details(snapshot.get("view", snapshot)) if game else None
    if details is None:
        return None
    scene = {"game": game.name, "phase": snapshot.get("phase", ""),
             "outcome": snapshot.get("outcome", ""), "updated": snapshot.get("updated", 0),
             "player_roles": game.player_roles, **details}
    scene["result"] = {"bot_won": "你（AI伙伴）获胜", "user_won": "用户获胜", "draw": "和棋",
                       "stopped": "这局已收起"}.get(scene["outcome"], "尚未结束")
    return scene
