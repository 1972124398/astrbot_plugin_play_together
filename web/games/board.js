import { el } from "../ui.js";

export function svgNode(tag, attrs = {}) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
  return node;
}

export function line(svg, x1, y1, x2, y2) {
  svg.append(svgNode("line", { x1, y1, x2, y2 }));
}

export function boardShell(root, columns, rows, kind) {
  const viewport = el("div", "board-scroll");
  viewport.setAttribute("aria-label", "棋盘，自动适应可用空间");
  const frame = el("div", `board-frame ${kind}-frame`);
  const files = el("div", "board-files");
  files.style.gridTemplateColumns = `repeat(${columns}, minmax(0, 1fr))`;
  for (let x = 0; x < columns; x++) files.append(el("span", "", String.fromCharCode(65 + x)));
  const surface = el("div", "board-surface");
  const ranks = el("div", "board-ranks");
  ranks.style.gridTemplateRows = `repeat(${rows}, minmax(0, 1fr))`;
  for (let y = 1; y <= rows; y++) ranks.append(el("span", "", y));
  const shell = el("div", `board-shell ${kind}`);
  const svg = svgNode("svg", { viewBox: `0 0 ${columns} ${rows}`, "aria-hidden": "true" });
  const grid = el("div", "board-grid");
  grid.style.gridTemplateColumns = `repeat(${columns}, minmax(0, 1fr))`;
  grid.style.gridTemplateRows = `repeat(${rows}, minmax(0, 1fr))`;
  shell.style.aspectRatio = `${columns} / ${rows}`;
  shell.append(svg, grid);
  surface.append(ranks, shell);
  frame.append(files, surface);
  viewport.append(frame);
  root.append(viewport);
  return { shell, svg, grid };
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

export function banner(root, room, label) {
  root.append(el("div", `board-turn${room.view.checked ? " in-check" : ""}`, label));
}
