import { el } from "../ui.js";

export function render(root, room) {
  const view = room.view || {};
  const panel = el("div", "number-panel");
  root.append(panel);
  if (room.phase === "finished") {
    panel.classList.add("is-finished");
    panel.append(el("div", "number-label", "本局已结束"));
    const used = Number.isFinite(view.attempts) && Number.isFinite(view.chances_left)
      ? Math.max(0, Math.min(view.attempts, view.attempts - view.chances_left)) : 0;
    panel.append(el("p", "number-finish-note",
      used > 0 ? `这局用了 ${used} 次机会，点“再来一局”再玩一次吧。` : "点“再来一局”再玩一次吧。"));
    return;
  }
  panel.append(el("div", "number-label", "当前范围"));
  const range = el("div", "number-range");
  range.append(document.createTextNode(String(view.range[0])), el("span", "", "—"), document.createTextNode(String(view.range[1])));
  panel.append(range);
  const track = el("div", "number-track");
  const remaining = el("span", "number-remaining");
  remaining.style.left = `${(view.range[0] - 1) / view.upper * 100}%`;
  remaining.style.width = `${(view.range[1] - view.range[0] + 1) / view.upper * 100}%`;
  track.append(remaining);
  track.setAttribute("aria-label", `范围已缩到 ${view.range[0]} 至 ${view.range[1]}`);
  panel.append(track);
  const dots = el("div", "attempts");
  dots.setAttribute("aria-label", `剩余 ${view.chances_left} 次机会`);
  for (let i = 0; i < view.attempts; i++) dots.append(el("span", `attempt-dot${i < view.chances_left ? "" : " used"}`));
  panel.append(dots, el("p", "number-tip", `还可以猜 ${view.chances_left} 次`));
}
