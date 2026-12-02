"""Transport-independent room projections and operation errors."""

import copy

from .games import GAMES


class ActionError(ValueError):
    def __init__(self, message, status=409):
        super().__init__(message)
        self.status = status


def catalog(enabled):
    return [{"key": key, "name": GAMES[key].name, "description": GAMES[key].description,
             "icon": GAMES[key].icon, "script": GAMES[key].web_script,
             "category": GAMES[key].category, "duration": GAMES[key].duration} for key in enabled if key in GAMES]


def public_room(room):
    game = GAMES[room.game]
    ready = room.phase != "invite" and bool(room.data)
    return {"id": room.uid, "game": room.game, "name": game.name, "phase": room.phase,
            "revision": room.revision, "player": room.player_name or "你", "updated": room.updated,
            "participants": [{"id": "human", "name": room.player_name or "你", "role": "human"},
                             {"id": "ai", "name": "伙伴", "role": "ai"}],
            "last_reply": room.last_public, "outcome": room.outcome,
            "view": copy.deepcopy(game.public(room.data, "human")) if ready else {},
            "controls": game.controls(room.data) if ready else {},
            "messages": copy.deepcopy(room.messages), "script": game.web_script}


def model_game(value):
    """Keep the position and result, without UI controls or duplicate transcripts."""
    if not isinstance(value, dict):
        return value
    value = {key: item for key, item in value.items()
             if key not in {"messages", "controls", "participants", "script", "legal_moves"}}
    if "view" in value:
        value["view"] = model_game(value["view"])
    board = value.get("board")
    if isinstance(board, list):
        value = {**value, "board": [" ".join(str(cell) if cell else "." for cell in row) for row in board],
                 "coordinates": "列A起，行1起；.=空位；五子棋1=用户黑子,2=AI白子；象棋r=用户红方,b=AI黑方"}
    return value


def committed_scene(snapshot):
    """Small factual bridge for both transports, including pre-upgrade saves."""
    key = snapshot.get("game", "")
    game = GAMES.get(key)
    view = snapshot.get("view", snapshot)
    moves = list(view.get("recent_moves", []))[-6:]
    last = view.get("last_move")
    if not moves and last:
        if key == "gomoku":
            moves = [{"actor": "ai" if last["color"] == 2 else "human",
                      "piece": "白子" if last["color"] == 2 else "黑子",
                      "to": f"{chr(65 + last['x'])}{last['y'] + 1}"}]
        elif key == "xiangqi":
            moves = [{"actor": "ai" if last["piece"].startswith("b") else "human",
                      "piece": game.labels[last["piece"]],
                      "from": f"{chr(65 + last['from'][0])}{last['from'][1] + 1}",
                      "to": f"{chr(65 + last['to'][0])}{last['to'][1] + 1}",
                      "captured": game.labels.get(last.get("captured"), "")}]
    scene = {"game": game.name if game else key, "phase": snapshot.get("phase", ""),
             "outcome": snapshot.get("outcome", ""), "updated": snapshot.get("updated", 0),
             "player_roles": game.player_roles if game else {},
             "move_count": view.get("move_count", 0), "next": view.get("next", ""),
             "recent_moves": moves}
    scene["result"] = {"bot_won": "你（AI伙伴）获胜", "user_won": "用户获胜", "draw": "和棋",
                       "stopped": "这局已收起"}.get(scene["outcome"], "尚未结束")
    if view.get("winning"):
        scene["winning_line"] = [f"{chr(65 + x)}{y + 1}" for x, y in view["winning"]]
    return scene
