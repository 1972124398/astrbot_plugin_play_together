import { el } from "../ui.js";
import { boardButton, boardStage, line, svgNode } from "./board.js";

const labels = { rK: "帅", rR: "车", rH: "马", rE: "相", rA: "仕", rC: "炮", rP: "兵", bK: "将", bR: "车", bH: "马", bE: "象", bA: "士", bC: "炮", bP: "卒" };
const point = (x, y) => y * 9 + x;
const coordinate = (x, y) => `${String.fromCharCode(65 + x)}${y + 1}`;
const soloPlayers = [
  { role: "human", name: "你", piece: "红方", color: "red" },
  { role: "ai", name: "伙伴", piece: "黑方", color: "black" },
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

function drawBoard(svg) {
  for (let y = 0; y < 10; y++) line(svg, .5, y + .5, 8.5, y + .5);
  for (let x = 0; x < 9; x++) {
    if (x === 0 || x === 8) line(svg, x + .5, .5, x + .5, 9.5);
    else {
      line(svg, x + .5, .5, x + .5, 4.5);
      line(svg, x + .5, 5.5, x + .5, 9.5);
    }
  }
  for (const y of [0, 7]) {
    line(svg, 3.5, y + .5, 5.5, y + 2.5);
    line(svg, 5.5, y + .5, 3.5, y + 2.5);
  }
  for (const [x, label] of [[2.3, "楚河"], [6.7, "汉界"]]) {
    const river = svgNode("text", { x, y: 5.15, "text-anchor": "middle", class: "river-label" });
    river.textContent = label;
    svg.append(river);
  }
}

export function render(root, room, api) {
  const initialView = room?.view || {};
  const initialPvp = Boolean(room?.pvp || initialView.pvp);
  const names = playerLabels(room);
  const players = initialPvp
    ? [{ role: "human", name: names[0], piece: "红方", color: "red" },
       { role: "ai", name: names[1], piece: "黑方", color: "black" }]
    : soloPlayers;
  const { shell, svg, grid, updateStatus } = boardStage(root, 9, 10, players);
  shell.classList.add("xiangqi-board");
  drawBoard(svg);

  const destinations = new Map();
  let selected = null;
  let moveCount;
  let active = false;
  const buttons = [];

  function refreshSelection() {
    const legalTargets = active ? destinations.get(selected) : null;
    for (const [index, node] of buttons.entries()) {
      const allowed = Boolean(legalTargets?.has(index));
      const enabled = active && (destinations.has(index) || allowed);
      node.classList.toggle("selected-piece", selected === index);
      node.classList.toggle("legal-point", allowed);
      if (destinations.has(index)) node.setAttribute("aria-pressed", String(selected === index));
      else node.removeAttribute("aria-pressed");
      node.dataset.gameDisabled = String(!enabled);
      node.disabled = !enabled;
    }
  }

  initialView.board.forEach((row, y) => row.forEach((_, x) => {
    const index = point(x, y);
    const node = boardButton(coordinate(x, y), false, () => {
      if (!active) return;
      if (destinations.get(selected)?.has(index)) {
        api.move({ from: [selected % 9, Math.floor(selected / 9)], to: [x, y] });
      } else if (destinations.has(index)) {
        selected = selected === index ? null : index;
        refreshSelection();
      }
    });
    buttons.push(node);
    grid.append(node);
  }));

  function syncSeatNames(state) {
    if (!state?.pvp || !Array.isArray(state.seats) || !state.seats.length) return;
    const seatLabels = playerLabels(state);
    root.querySelectorAll(".board-player strong").forEach((node, index) => {
      if (node.textContent !== seatLabels[index]) node.textContent = seatLabels[index];
    });
  }

  function update(state) {
    const { phase, view } = state;
    const pvp = Boolean(state?.pvp || view?.pvp);
    const spectator = Boolean(state?.spectator);
    const mySeat = pvp && Number.isInteger(state?.my_seat) ? state.my_seat : null;
    const myTurn = pvp ? state?.my_turn === true : (phase === "playing" && view.next === "human");
    active = phase === "playing" && myTurn && !spectator;
    syncSeatNames(state);

    destinations.clear();
    if (active) {
      for (const [x, y, toX, toY] of view.legal_moves || []) {
        const from = point(x, y);
        if (!destinations.has(from)) destinations.set(from, new Set());
        destinations.get(from).add(point(toX, toY));
      }
    }
    if (moveCount !== view.move_count || !destinations.has(selected)) selected = null;
    moveCount = view.move_count;
    const last = view.last_move;
    view.board.forEach((row, y) => row.forEach((piece, x) => {
      const node = buttons[point(x, y)];
      const code = piece || "";
      if (node.dataset.piece !== code) {
        node.dataset.piece = code;
        const red = piece?.[0] === "r";
        const label = piece ? `${red ? "红方" : "黑方"}${labels[piece]}` : "空位";
        node.setAttribute("aria-label", `${coordinate(x, y)} ${label}`);
        node.replaceChildren(...(piece ? [el("span", `chess-piece${red ? " red-piece" : ""}`, labels[piece])] : []));
      }
      node.classList.toggle("last-piece", last?.to[0] === x && last.to[1] === y);
      node.classList.toggle("last-origin", last?.from[0] === x && last.from[1] === y);
    }));
    refreshSelection();

    let status;
    if (phase === "playing") {
      if (pvp) {
        if (spectator || mySeat === null) status = "观战中";
        else if (active) {
          if (view.checked) status = mySeat === 0 ? "红方被将军，请应将" : "黑方被将军，请应将";
          else status = "轮到你走棋";
        } else {
          status = `等待 ${seatName(state, 1 - mySeat)} 走棋…`;
        }
      } else {
        status = view.next === "ai" ? "伙伴正在走棋" : view.checked ? "红方被将军，请应将" : "轮到你走棋";
      }
    } else if (phase === "paused") {
      status = "对局已暂停";
    } else {
      status = "对局已结束";
    }
    updateStatus({
      phase, next: view.next, status, moveCount, captured: view.captured.length,
      lastMove: last ? `${labels[last.piece]} ${coordinate(...last.from)} → ${coordinate(...last.to)}` : "",
    });
  }

  update(room);
  return { update };
}
