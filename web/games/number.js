import { el } from "../ui.js";

export function render(root, room) {
  const view = room.view;
  root.append(el("div", "number-label", "答案就在这个范围里"));
  const range = el("div", "number-range");
  range.append(document.createTextNode(String(view.range[0])), el("span", "", "—"), document.createTextNode(String(view.range[1])));
  root.append(range);
  const track = el("div", "number-track");
  const remaining = el("span", "number-remaining");
  remaining.style.left = `${(view.range[0] - 1) / view.upper * 100}%`;
  remaining.style.width = `${(view.range[1] - view.range[0] + 1) / view.upper * 100}%`;
  track.append(remaining);
  track.setAttribute("aria-label", `范围已缩到 ${view.range[0]} 至 ${view.range[1]}`);
  root.append(track);
  const dots = el("div", "attempts");
  dots.setAttribute("aria-label", `剩余 ${view.chances_left} 次机会`);
  for (let i = 0; i < view.attempts; i++) dots.append(el("span", `attempt-dot${i < view.chances_left ? "" : " used"}`));
  root.append(dots, el("p", "number-tip", `还可以猜 ${view.chances_left} 次${view.hinted ? " · 小线索已经悄悄告诉你了" : " · 需要的话，可以要一点小线索"}`));
}
