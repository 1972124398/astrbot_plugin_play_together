import { el } from "../ui.js";

export function render(root, room) {
  const panel = el("article", "adventure");
  const title = el("h3", "adventure-title");
  const story = el("p", "adventure-story");
  const note = el("p", "adventure-note");
  const hint = el("p", "adventure-note");
  hint.setAttribute("role", "status");
  const stats = el("ul", "adventure-stats");
  stats.setAttribute("aria-label", "当前资源");
  panel.append(title, story, note, hint, stats);
  root.append(panel);

  function update(next) {
    const view = next.view || {};
    title.textContent = view.title || next.name;
    story.textContent = view.text || next.last_reply;
    note.textContent = view.note || "";
    note.hidden = !view.note;
    hint.textContent = view.hint || "";
    hint.hidden = !view.hint;
    stats.replaceChildren(...(view.stats || []).map(stat => el("li", "", `${stat.label} ${stat.value}`)));
    stats.hidden = !stats.childElementCount;
  }

  update(room);
  return { update };
}
