import { el } from "../ui.js";

export function render(root, room) {
  const book = el("div", "story-book");
  room.view.story.forEach((text, index) => {
    const line = el("div", `story-line${index % 2 ? " human" : ""}`);
    line.append(el("small", "", index === 0 ? "故事从这里开始" : index % 2 ? "你接" : "我接"), el("p", "", text));
    book.append(line);
  });
  root.append(book, el("p", "story-foot", `已经一起编了 ${room.view.rounds} 轮${room.phase === "finished" ? " · 故事先收藏在这里" : " · 想象力慢慢来"}`));
  requestAnimationFrame(() => { book.scrollTop = book.scrollHeight; });
}
