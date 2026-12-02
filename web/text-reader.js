import { button, el } from "./ui.js";

const segmenter = typeof Intl.Segmenter === "function" ? new Intl.Segmenter(undefined, { granularity: "grapheme" }) : null;

function characters(text) {
  return segmenter ? Array.from(segmenter.segment(text), ({ segment }) => segment) : Array.from(text);
}

// Keep long text readable without letting the reader move the surrounding layout.
export function createReader(root, emptyText, onLatest = () => {}) {
  const title = el("div", "reader-title");
  const content = el("div", "reader-content");
  content.setAttribute("aria-live", "polite");
  const controls = el("div", "reader-controls");
  const earlier = button("上一页", "secondary reader-prev", () => move(-1));
  const later = button("下一页", "secondary reader-next", () => move(1));
  const count = el("span", "reader-count");
  const latest = button("最新", "secondary reader-latest", () => show());
  controls.append(earlier, count, later, latest);
  root.classList.add("text-reader");
  root.replaceChildren(title, content, controls);

  let entries = [];
  let index = 0;
  let offset = 0;
  let end = 0;
  let parts = [];

  function fit(start, stop, backwards = false) {
    let low = 0;
    let high = stop - start;
    while (low < high) {
      const length = Math.ceil((low + high) / 2);
      content.textContent = (backwards ? parts.slice(stop - length, stop) : parts.slice(start, start + length)).join("");
      if (content.scrollHeight <= content.clientHeight) low = length;
      else high = length - 1;
    }
    return Math.max(1, low);
  }

  function render() {
    const entry = entries[index];
    title.textContent = entry?.label || "";
    content.classList.toggle("empty", !entry);
    if (!content.clientHeight) return;
    if (entry) {
      end = Math.min(parts.length, offset + fit(offset, parts.length));
      content.textContent = parts.slice(offset, end).join("");
    } else content.textContent = emptyText;
    controls.hidden = !entry;
    earlier.disabled = index === 0 && offset === 0;
    later.disabled = index >= entries.length - 1 && end >= parts.length;
    latest.hidden = index >= entries.length - 1;
    count.textContent = entry ? `${index + 1} / ${entries.length}` : "";
    if (entry && later.disabled) onLatest();
  }

  function select(next, start = 0) {
    index = next;
    parts = characters(entries[index]?.text || "");
    offset = Math.min(start, Math.max(0, parts.length - 1));
  }

  function move(direction) {
    if (direction > 0) {
      if (end < parts.length) offset = end;
      else if (index < entries.length - 1) select(index + 1);
    } else if (offset > 0) offset -= fit(0, offset, true);
    else if (index > 0) {
      select(index - 1);
      if (parts.length) offset = parts.length - fit(0, parts.length, true);
    }
    render();
  }

  function show(id) {
    const match = id ? entries.findIndex(entry => entry.id === id) : -1;
    select(match < 0 ? Math.max(0, entries.length - 1) : match);
    render();
  }

  const observer = new ResizeObserver(render);
  observer.observe(content);
  return {
    show,
    destroy: () => observer.disconnect(),
    update(next) {
      const current = entries[index];
      const follow = !current || (index === entries.length - 1 && (end >= parts.length || !content.clientHeight));
      entries = next;
      const retained = entries.findIndex(entry => entry.id === current?.id);
      if (retained < 0 || (follow && entries[entries.length - 1]?.id !== current?.id)) show();
      else { select(retained, offset); render(); }
    },
  };
}
