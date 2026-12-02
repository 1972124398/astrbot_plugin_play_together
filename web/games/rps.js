import { el } from "../ui.js";

export function render(root, room) {
  const view = room.view;
  const panel = el("div", "rps-panel");
  root.append(panel);
  const score = el("div", "rps-score");
  for (const [index, label, wins] of [[0, "你", view.user_wins], [1, "伙伴", view.your_wins]]) {
    if (index) score.append(el("span", "rps-divider", ":"));
    const side = el("div", "rps-side");
    side.append(el("small", "", label), el("strong", "", wins));
    score.append(side);
  }
  panel.append(score, el("div", "number-tip", `先赢 ${Math.floor(view.best_of / 2) + 1} 轮就获胜，平局重来`));
  if (view.last_round) {
    const hands = { 石头: "✊", 剪刀: "✌️", 布: "✋" };
    const reveal = el("div", "rps-reveal");
    reveal.append(el("span", "hand-human", hands[view.last_round.human] || "✊"), el("small", "", "对 招"),
      el("span", "hand-ai", hands[view.last_round.ai] || "✊"));
    panel.append(reveal, el("p", "rps-last", `上一拳 · 你出${view.last_round.human}，我出${view.last_round.ai}`));
  } else {
    panel.append(el("p", "rps-last", "伙伴已出拳，轮到你选。"));
  }
}
