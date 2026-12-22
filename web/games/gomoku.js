import { boardButton, boardStage, line, svgNode } from "./board.js";

const coordinate = (x, y) => `${String.fromCharCode(65 + x)}${y + 1}`;
const soloPlayers = [
  { role: "human", name: "你", piece: "黑方", color: "black" },
  { role: "ai", name: "伙伴", piece: "白方", color: "white" },
];

function seatName(state, seat) {
  const seats = Array.isArray(state?.seats) ? state.seats : [];
  const entry = seats.find(item => item && Number(item.seat) === seat) || seats[seat];
  const name = typeof entry?.name === "string" ? entry.name.trim() : "";
  return name || `玩家 ${seat + 1}`;
}

function playerLabels(state) {
  return [seatName(state, 0), seatName(state, 1)];
}

export function render(root, room, api) {
  const initialView = room?.view || {};
  const initialPvp = Boolean(room?.pvp || initialView.pvp);
  const names = playerLabels(room);
  const players = initialPvp
    ? [{ role: "human", name: names[0], piece: "黑方", color: "black" },
       { role: "ai", name: names[1], piece: "白方", color: "white" }]
    : soloPlayers;
  const { svg, grid, updateStatus } = boardStage(root, 15, 15, players);
  for (let i = 0; i < 15; i++) {
    line(svg, .5, i + .5, 14.5, i + .5);
    line(svg, i + .5, .5, i + .5, 14.5);
  }
  for (const [x, y] of [[3, 3], [11, 3], [7, 7], [3, 11], [11, 11]]) {
    svg.append(svgNode("circle", { cx: x + .5, cy: y + .5, r: .085 }));
  }
  const points = initialView.board.map((row, y) => row.map((_, x) => {
    const node = boardButton(coordinate(x, y), false, () => api.move({ x, y }));
    grid.append(node);
    return node;
  }));

  function syncSeatNames(state) {
    if (!state?.pvp || !Array.isArray(state.seats) || !state.seats.length) return;
    const labels = playerLabels(state);
    root.querySelectorAll(".board-player strong").forEach((node, index) => {
      if (node.textContent !== labels[index]) node.textContent = labels[index];
    });
  }

  function update(state) {
    const { phase, view } = state;
    const pvp = Boolean(state?.pvp || view?.pvp);
    const spectator = Boolean(state?.spectator);
    const mySeat = pvp && Number.isInteger(state?.my_seat) ? state.my_seat : null;
    const myTurn = pvp ? state?.my_turn === true : (phase === "playing" && view.next === "human");
    const canMove = phase === "playing" && myTurn && !spectator;
    syncSeatNames(state);
    view.board.forEach((row, y) => row.forEach((color, x) => {
      const node = points[y][x];
      const label = color === 1 ? "黑子" : color === 2 ? "白子" : "落子";
      node.setAttribute("aria-label", `${coordinate(x, y)} ${label}`);
      node.classList.toggle("black-stone", color === 1);
      node.classList.toggle("white-stone", color === 2);
      node.classList.toggle("last-stone", view.last_move?.x === x && view.last_move?.y === y);
      node.classList.toggle("winning-stone", view.winning.some(([wx, wy]) => wx === x && wy === y));
      const disabled = !canMove || Boolean(color);
      node.dataset.gameDisabled = String(disabled);
      node.disabled = disabled;
    }));
    let status;
    if (phase === "playing") {
      if (pvp) {
        if (spectator || mySeat === null) status = "观战中";
        else if (canMove) status = "轮到你落子";
        else status = `等待 ${seatName(state, 1 - mySeat)} 落子…`;
      } else {
        status = canMove ? "轮到你落子" : "伙伴正在落子";
      }
    } else if (phase === "paused") {
      status = "对局已暂停";
    } else {
      status = "对局已结束";
    }
    const last = view.last_move;
    updateStatus({
      phase, next: view.next, status, moveCount: view.move_count,
      lastMove: last ? `${last.color === 1 ? "黑子" : "白子"}落在 ${coordinate(last.x, last.y)}` : "",
    });
  }

  update(room);
  return { update };
}
