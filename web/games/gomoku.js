import { boardButton, boardStage, line, svgNode } from "./board.js";

const coordinate = (x, y) => `${String.fromCharCode(65 + x)}${y + 1}`;
const players = [
  { role: "human", name: "你", piece: "黑方", color: "black" },
  { role: "ai", name: "伙伴", piece: "白方", color: "white" },
];

export function render(root, room, api) {
  const { svg, grid, updateStatus } = boardStage(root, 15, 15, players);
  for (let i = 0; i < 15; i++) {
    line(svg, .5, i + .5, 14.5, i + .5);
    line(svg, i + .5, .5, i + .5, 14.5);
  }
  for (const [x, y] of [[3, 3], [11, 3], [7, 7], [3, 11], [11, 11]]) {
    svg.append(svgNode("circle", { cx: x + .5, cy: y + .5, r: .085 }));
  }
  const points = room.view.board.map((row, y) => row.map((_, x) => {
    const node = boardButton(coordinate(x, y), false, () => api.move({ x, y }));
    grid.append(node);
    return node;
  }));

  function update({ phase, view }) {
    const playing = phase === "playing" && view.next === "human";
    view.board.forEach((row, y) => row.forEach((color, x) => {
      const node = points[y][x];
      const label = color === 1 ? "黑子" : color === 2 ? "白子" : "落子";
      node.setAttribute("aria-label", `${coordinate(x, y)} ${label}`);
      node.classList.toggle("black-stone", color === 1);
      node.classList.toggle("white-stone", color === 2);
      node.classList.toggle("last-stone", view.last_move?.x === x && view.last_move?.y === y);
      node.classList.toggle("winning-stone", view.winning.some(([wx, wy]) => wx === x && wy === y));
      node.dataset.gameDisabled = String(!playing || Boolean(color));
    }));
    const status = phase === "playing" ? (playing ? "轮到你落子" : "伙伴正在落子")
      : phase === "paused" ? "对局已暂停" : "对局已结束";
    const last = view.last_move;
    updateStatus({
      phase, next: view.next, status, moveCount: view.move_count,
      lastMove: last ? `${last.color === 1 ? "黑子" : "白子"}落在 ${coordinate(last.x, last.y)}` : "",
    });
  }

  update(room);
  return { update };
}
