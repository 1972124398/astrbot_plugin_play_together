import { el } from "../ui.js";
import { banner, boardButton, boardShell, line, svgNode } from "./board.js";

const labels = { rK: "帅", rR: "车", rH: "马", rE: "相", rA: "仕", rC: "炮", rP: "兵", bK: "将", bR: "车", bH: "马", bE: "象", bA: "士", bC: "炮", bP: "卒" };

export function render(root, room, api) {
  const view = room.view;
  const canMove = room.phase === "playing" && view.next === "human";
  let selected = null;
  const buttons = [];
  const players = el("div", "chess-players");
  const you = el("div", `chess-player red-player${view.next === "human" && room.phase === "playing" ? " on-turn" : ""}`);
  you.append(el("span", "player-seal", "帅"), el("span", "", "你 · 红方"));
  const partner = el("div", `chess-player black-player${view.next === "ai" && room.phase === "playing" ? " on-turn" : ""}`);
  partner.append(el("span", "player-seal", "将"), el("span", "", "伙伴 · 黑方"));
  players.append(you, el("span", "chess-versus", "对 弈"), partner);
  root.append(players);
  banner(root, room, room.phase === "finished" ? "这一局已收好" : room.phase === "paused" ? "棋盘给你留着" : view.next === "ai" ? "伙伴正在走棋，你可以继续聊天" : view.checked ? "将军！请选合法着法应将" : "轮到你了 · 选一枚红子，再点亮起的落点");
  const { svg, grid } = boardShell(root, 9, 10, "xiangqi-board");
  for (let y = 0; y < 10; y++) line(svg, .5, y + .5, 8.5, y + .5);
  for (let x = 0; x < 9; x++) {
    if (x === 0 || x === 8) line(svg, x + .5, .5, x + .5, 9.5);
    else { line(svg, x + .5, .5, x + .5, 4.5); line(svg, x + .5, 5.5, x + .5, 9.5); }
  }
  for (const y of [0, 7]) { line(svg, 3.5, y + .5, 5.5, y + 2.5); line(svg, 5.5, y + .5, 3.5, y + 2.5); }
  const river = svgNode("text", { x: 4.5, y: 5.14, "text-anchor": "middle", class: "river-label" });
  river.textContent = "楚 河          汉 界";
  svg.append(river);

  function legalFrom(x, y) { return view.legal_moves.filter((move) => move[0] === x && move[1] === y); }
  function refreshSelection() {
    for (const { node, x, y, piece } of buttons) {
      const allowed = selected && view.legal_moves.some((move) => move[0] === selected[0] && move[1] === selected[1] && move[2] === x && move[3] === y);
      const selectable = canMove && ((piece.startsWith("r") && legalFrom(x, y).length > 0) || allowed);
      node.classList.toggle("selected-piece", Boolean(selected && selected[0] === x && selected[1] === y));
      node.classList.toggle("legal-point", Boolean(allowed));
      node.dataset.gameDisabled = String(!selectable);
      node.disabled = !selectable;
      node.setAttribute("aria-pressed", String(Boolean(selected && selected[0] === x && selected[1] === y)));
    }
  }
  view.board.forEach((row, y) => row.forEach((piece, x) => {
    const coordinate = `${String.fromCharCode(65 + x)}${y + 1}`;
    const label = piece ? `${coordinate} ${piece[0] === "r" ? "红方" : "黑方"}${labels[piece]}` : `${coordinate} 空位`;
    const node = boardButton(label, false, async () => {
      const move = selected && view.legal_moves.find((item) => item[0] === selected[0] && item[1] === selected[1] && item[2] === x && item[3] === y);
      if (move) { await api.move({ from: selected, to: [x, y] }); return; }
      if (piece.startsWith("r")) selected = selected && selected[0] === x && selected[1] === y ? null : [x, y];
      refreshSelection();
    });
    if (piece) {
      node.classList.add(piece[0] === "r" ? "red-piece" : "dark-piece");
      node.append(el("span", "chess-piece", labels[piece]));
    }
    if (view.last_move && (view.last_move.to[0] === x && view.last_move.to[1] === y)) node.classList.add("last-piece");
    if (view.last_move && (view.last_move.from[0] === x && view.last_move.from[1] === y)) node.classList.add("last-origin");
    buttons.push({ node, x, y, piece });
    grid.append(node);
  }));
  refreshSelection();
  root.append(el("p", "board-caption", `你执红 · 伙伴执黑 · 已走 ${view.move_count} 手`));
  if (view.captured.length) {
    const captured = el("div", "captured-row");
    captured.append(el("span", "captured-label", "已离盘"));
    for (const piece of view.captured) captured.append(el("span", `captured-piece ${piece[0] === "r" ? "red" : "black"}`, labels[piece]));
    root.append(captured);
  }
  const rules = el("details", "chess-rules");
  rules.append(el("summary", "", "休闲规则与 AI 棋力"), el("p", "", `${view.rules} AI 采用轻量本地搜索与可选模型选择，适合休闲陪玩。`));
  root.append(rules);
}
