import { el } from "../ui.js";
import { boardButton, boardShell, line, svgNode } from "./board.js";

export function render(root, room, api) {
  const view = room.view;
  const playing = room.phase === "playing" && view.next === "human";
  const { frame, svg, grid } = boardShell(root, 15, 15);
  for (let i = 0; i < 15; i++) {
    line(svg, .5, i + .5, 14.5, i + .5);
    line(svg, i + .5, .5, i + .5, 14.5);
  }
  for (const [x, y] of [[3, 3], [11, 3], [7, 7], [3, 11], [11, 11]]) svg.append(svgNode("circle", { cx: x + .5, cy: y + .5, r: .085 }));
  view.board.forEach((row, y) => row.forEach((color, x) => {
    const position = `${String.fromCharCode(65 + x)}${y + 1}`;
    const node = boardButton(`${position}${color === 1 ? " 黑子" : color === 2 ? " 白子" : " 落子"}`, playing && !color, () => api.move({ x, y }));
    if (color) node.classList.add(color === 1 ? "black-stone" : "white-stone");
    if (view.last_move?.x === x && view.last_move?.y === y) node.classList.add("last-stone");
    if (view.winning.some(([wx, wy]) => wx === x && wy === y)) node.classList.add("winning-stone");
    grid.append(node);
  }));
  const status = room.phase === "playing" ? (playing ? "轮到你落黑子" : "伙伴正在想白棋") : "你执黑，伙伴执白";
  frame.append(el("p", "board-caption", `${status} · ${view.move_count} 手`));
}
