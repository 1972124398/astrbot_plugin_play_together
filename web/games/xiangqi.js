import { el } from "../ui.js";
import { boardButton, boardShell, line, svgNode } from "./board.js";

const labels = { rK: "帅", rR: "车", rH: "马", rE: "相", rA: "仕", rC: "炮", rP: "兵", bK: "将", bR: "车", bH: "马", bE: "象", bA: "士", bC: "炮", bP: "卒" };
const point = (x, y) => y * 9 + x;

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
  const view = room.view;
  const { frame, shell, svg, grid } = boardShell(root, 9, 10);
  shell.classList.add("xiangqi-board");
  drawBoard(svg);

  const destinations = new Map();
  if (room.phase === "playing" && view.next === "human") {
    for (const [x, y, toX, toY] of view.legal_moves) {
      const from = point(x, y);
      if (!destinations.has(from)) destinations.set(from, new Set());
      destinations.get(from).add(point(toX, toY));
    }
  }
  let selected = null;
  const buttons = [];

  function refreshSelection() {
    const legalTargets = destinations.get(selected);
    for (const [index, node] of buttons.entries()) {
      const allowed = legalTargets?.has(index) ?? false;
      const enabled = destinations.has(index) || allowed;
      node.classList.toggle("selected-piece", selected === index);
      node.classList.toggle("legal-point", allowed);
      if (destinations.has(index)) node.setAttribute("aria-pressed", String(selected === index));
      node.dataset.gameDisabled = String(!enabled);
      node.disabled = !enabled;
    }
  }

  view.board.forEach((row, y) => row.forEach((piece, x) => {
    const index = point(x, y);
    const coordinate = `${String.fromCharCode(65 + x)}${y + 1}`;
    const label = piece ? `${coordinate} ${piece[0] === "r" ? "红方" : "黑方"}${labels[piece]}` : `${coordinate} 空位`;
    const node = boardButton(label, false, () => {
      if (destinations.get(selected)?.has(index)) {
        api.move({ from: [selected % 9, Math.floor(selected / 9)], to: [x, y] });
      } else if (destinations.has(index)) {
        selected = selected === index ? null : index;
        refreshSelection();
      }
    });
    if (piece) node.append(el("span", `chess-piece${piece[0] === "r" ? " red-piece" : ""}`, labels[piece]));
    if (view.last_move?.to[0] === x && view.last_move.to[1] === y) node.classList.add("last-piece");
    if (view.last_move?.from[0] === x && view.last_move.from[1] === y) node.classList.add("last-origin");
    buttons.push(node);
    grid.append(node);
  }));
  refreshSelection();

  let status = "你执红，伙伴执黑";
  if (room.phase === "playing") status = view.next === "ai" ? "黑方正在走棋" : view.checked ? "红方被将军，请应将" : "轮到你执红";
  const summary = el("p", "board-caption", `${status} · ${view.move_count} 手`);
  if (view.captured.length) summary.append(el("span", "captured-summary", ` · 离盘 ${view.captured.length} 子`));
  frame.append(summary);
}
