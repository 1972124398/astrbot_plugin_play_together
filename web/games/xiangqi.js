import { el } from "../ui.js";
import { boardButton, boardStage, line, svgNode } from "./board.js";

const labels = { rK: "帅", rR: "车", rH: "马", rE: "相", rA: "仕", rC: "炮", rP: "兵", bK: "将", bR: "车", bH: "马", bE: "象", bA: "士", bC: "炮", bP: "卒" };
const point = (x, y) => y * 9 + x;
const coordinate = (x, y) => `${String.fromCharCode(65 + x)}${y + 1}`;
const players = [
  { role: "human", name: "你", piece: "红方", color: "red" },
  { role: "ai", name: "伙伴", piece: "黑方", color: "black" },
];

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
  const { shell, svg, grid, updateStatus } = boardStage(root, 9, 10, players);
  shell.classList.add("xiangqi-board");
  drawBoard(svg);

  const destinations = new Map();
  let selected = null;
  let moveCount;
  const buttons = [];

  function refreshSelection(applyDisabled = false) {
    const legalTargets = destinations.get(selected);
    for (const [index, node] of buttons.entries()) {
      const allowed = legalTargets?.has(index) ?? false;
      const enabled = destinations.has(index) || allowed;
      node.classList.toggle("selected-piece", selected === index);
      node.classList.toggle("legal-point", allowed);
      if (destinations.has(index)) node.setAttribute("aria-pressed", String(selected === index));
      else node.removeAttribute("aria-pressed");
      node.dataset.gameDisabled = String(!enabled);
      if (applyDisabled) node.disabled = !enabled;
    }
  }

  room.view.board.forEach((row, y) => row.forEach((_, x) => {
    const index = point(x, y);
    const node = boardButton(coordinate(x, y), false, () => {
      if (destinations.get(selected)?.has(index)) {
        api.move({ from: [selected % 9, Math.floor(selected / 9)], to: [x, y] });
      } else if (destinations.has(index)) {
        selected = selected === index ? null : index;
        refreshSelection(true);
      }
    });
    buttons.push(node);
    grid.append(node);
  }));

  function update({ phase, view }) {
    destinations.clear();
    if (phase === "playing" && view.next === "human") {
      for (const [x, y, toX, toY] of view.legal_moves) {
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

    let status = phase === "paused" ? "对局已暂停" : "对局已结束";
    if (phase === "playing") status = view.next === "ai" ? "伙伴正在走棋" : view.checked ? "红方被将军，请应将" : "轮到你走棋";
    updateStatus({
      phase, next: view.next, status, moveCount, captured: view.captured.length,
      lastMove: last ? `${labels[last.piece]} ${coordinate(...last.from)} → ${coordinate(...last.to)}` : "",
    });
  }

  update(room);
  return { update };
}
