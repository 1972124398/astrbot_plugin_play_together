import { el } from "../ui.js";

export function render(root, room) {
  const layout = el("div", "word-stage chain-stage");
  const focus = el("div", "chain-focus");
  const label = el("p", "word-eyebrow");
  const tiles = el("div", "idiom-tiles");
  const status = el("p", "word-status");
  status.setAttribute("role", "status");
  const history = el("section", "chain-record");
  const heading = el("h2", "", "接龙记录");
  const list = el("ol", "chain-history");
  list.tabIndex = 0;
  list.setAttribute("aria-label", "接龙记录");
  focus.append(label, tiles, status);
  history.append(heading, list);
  layout.append(focus, history);
  root.append(layout);

  let recorded = 0;
  function update({ view, phase }) {
    const { chain, required, turns } = view;
    const last = chain.at(-1);
    const playing = phase === "playing";
    label.textContent = playing ? "轮到你接" : phase === "paused" ? "接龙已暂停" : "最后一个成语";
    status.textContent = playing ? `从「${required}」开始 · 已接 ${turns} 轮` : `已接 ${turns} 轮`;
    if (recorded !== chain.length) {
      tiles.replaceChildren(...[...last].map((character, index) =>
        el("span", index === last.length - 1 ? "is-tail" : "", character)));
      list.append(...chain.slice(recorded).map((word, index) => {
        const item = el("li");
        item.append(el("span", "chain-speaker", (index + recorded) % 2 ? "你" : "伙伴"),
          el("span", "chain-entry", word));
        return item;
      }));
      recorded = chain.length;
      list.scrollTop = list.scrollHeight;
    }
  }
  update(room);
  return { update };
}
