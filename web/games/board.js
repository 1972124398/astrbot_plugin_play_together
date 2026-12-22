import { el } from "../ui.js";

export function svgNode(tag, attrs = {}) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
  return node;
}

export function line(svg, x1, y1, x2, y2) {
  svg.append(svgNode("line", { x1, y1, x2, y2 }));
}

export function boardShell(root, columns, rows) {
  const viewport = el("div", "board-container");
  viewport.setAttribute("aria-label", "棋盘");
  const frame = el("div", "board-frame");
  frame.style.setProperty("--board-ratio", columns / rows);
  const files = el("div", "board-files");
  files.style.gridTemplateColumns = `repeat(${columns}, minmax(0, 1fr))`;
  for (let x = 0; x < columns; x++) files.append(el("span", "", String.fromCharCode(65 + x)));
  const ranks = el("div", "board-ranks");
  ranks.style.gridTemplateRows = `repeat(${rows}, minmax(0, 1fr))`;
  for (let y = 1; y <= rows; y++) ranks.append(el("span", "", y));
  const shell = el("div", "board-shell");
  const svg = svgNode("svg", { viewBox: `0 0 ${columns} ${rows}`, "aria-hidden": "true" });
  const grid = el("div", "board-grid");
  grid.style.gridTemplateColumns = `repeat(${columns}, minmax(0, 1fr))`;
  grid.style.gridTemplateRows = `repeat(${rows}, minmax(0, 1fr))`;
  shell.style.aspectRatio = `${columns} / ${rows}`;
  shell.append(svg, grid);
  frame.append(files, ranks, shell);
  viewport.append(frame);
  root.append(viewport);
  return { frame, shell, svg, grid };
}

export function boardButton(label, enabled, onClick) {
  const node = el("button", "board-point");
  node.type = "button";
  node.setAttribute("aria-label", label);
  node.dataset.gameDisabled = String(!enabled);
  node.disabled = !enabled;
  node.addEventListener("click", onClick);
  return node;
}

export function boardStage(root, columns, rows, players) {
  const stage = el("div", "board-layout");
  stage.style.setProperty("--board-ratio", columns / rows);
  const table = el("div", "board-table");
  const info = el("div", "board-info");
  const turn = el("p", "board-turn");
  turn.setAttribute("role", "status");
  const sides = el("ul", "board-sides");
  const last = el("p", "board-latest");
  const stats = el("p", "board-stats");
  const playerNodes = players.map(({ role, name, piece, color }) => {
    const item = el("li", "board-player");
    const pieceMark = el("span", "board-player-mark");
    pieceMark.dataset.color = color;
    pieceMark.setAttribute("aria-hidden", "true");
    const playerName = el("strong", "", name);
    playerName.title = name;
    item.append(pieceMark, playerName, el("span", "board-player-piece", piece));
    sides.append(item);
    return { role, item };
  });
  info.append(turn, sides, last, stats);
  table.append(info);
  const board = boardShell(table, columns, rows);
  stage.append(table);
  root.append(stage);

  return {
    ...board,
    updateStatus({ phase, next, status, moveCount, lastMove, captured }) {
      if (turn.textContent !== status) turn.textContent = status;
      for (const { role, item } of playerNodes) {
        item.classList.toggle("is-turn", phase === "playing" && role === next);
      }
      last.textContent = lastMove || "";
      last.hidden = !lastMove;
      stats.textContent = `${moveCount} 手${captured ? ` · 离盘 ${captured} 子` : ""}`;
    },
  };
}
