import { el } from "../ui.js";
import { createReader } from "../text-reader.js";

export function render(root, room) {
  const book = el("div", "story-book");
  const foot = el("p", "story-foot");
  root.append(book, foot);
  const reader = createReader(book, "故事正在开始。");
  function update(next) {
    reader.update(next.view.story.map((text, index) => ({
      id: String(index), label: index === 0 ? "故事开头" : index % 2 ? "你接" : "伙伴接", text,
    })));
    foot.textContent = `已一起写了 ${next.view.rounds} 轮`;
  }
  update(room);
  return { update, destroy: reader.destroy };
}
