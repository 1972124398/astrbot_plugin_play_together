import { button, el } from "./ui.js";

export function gamePicker(get, onSelect, canChoose) {
  const dialog = get("library-dialog");
  const content = get("library-content");
  const results = get("library-results");
  const count = get("library-count");
  const category = get("library-category");
  const search = get("library-search");
  const empty = get("library-empty");
  const launchers = [get("open-library"), get("welcome-library")];
  let games = [];
  let categories = [];
  let room = null;
  let catalogSignature;

  function updateCategories() {
    const current = category.value;
    const byId = new Map(games.map(game => [game.category_id, game]));
    categories = [...byId.values()].sort((a, b) =>
      a.category_order - b.category_order || a.category.localeCompare(b.category, "zh-CN"));
    category.replaceChildren(new Option("全部分类", ""), ...categories.map(game => new Option(game.category, game.category_id)));
    if (byId.has(current)) category.value = current;
    category.hidden = categories.length < 2;
  }

  function card(game) {
    const active = room?.game === game.key;
    const item = button("", "library-game", () => {
      if (!canChoose()) return;
      dialog.close();
      onSelect(game.key);
    });
    item.dataset.key = game.key;
    if (active) item.setAttribute("aria-current", "true");

    const symbol = el("span", "library-icon", game.icon || "✦");
    symbol.setAttribute("aria-hidden", "true");
    const title = el("strong", "library-game-title", game.name);
    if (active) {
      const label = { invite: "已邀请", paused: "继续对局" }[room.phase] || "当前对局";
      title.append(el("span", "library-current", label));
    }
    const copy = el("span", "library-game-copy");
    copy.append(title);
    if (game.description) copy.append(el("span", "library-description", game.description));
    if (game.duration) copy.append(el("small", "library-meta", game.duration));
    item.append(symbol, copy, el("span", "chevron"));
    return item;
  }

  function syncAvailability() {
    if (!dialog.open) return;
    const enabled = canChoose();
    for (const item of results.querySelectorAll(".library-game")) item.disabled = !enabled;
  }

  function render(resetScroll = false) {
    if (!dialog.open) return;
    const query = search.value.trim().toLocaleLowerCase();
    const filtered = games.filter(game => (!category.value || game.category_id === category.value) &&
      (!query || [game.name, game.short_name, game.category, ...game.aliases]
        .some(value => value.toLocaleLowerCase().includes(query))));
    const focused = results.contains(document.activeElement) ? document.activeElement.dataset.key : null;
    const scroll = resetScroll ? 0 : content.scrollTop;
    const grouped = new Map();
    for (const game of filtered) {
      if (!grouped.has(game.category_id)) grouped.set(game.category_id, []);
      grouped.get(game.category_id).push(game);
    }
    const sections = [];
    for (const definition of categories) {
      const entries = grouped.get(definition.category_id);
      if (!entries) continue;
      const section = el("div", "library-group");
      if (!category.value && categories.length > 1) section.append(el("h3", "", definition.category));
      const grid = el("div", "library-grid");
      grid.append(...entries.map(card));
      section.append(grid);
      sections.push(section);
    }
    results.replaceChildren(...sections);
    const summary = filtered.length ? `${query ? "找到 " : "共 "}${filtered.length} 款游戏` : "";
    if (count.textContent !== summary) count.textContent = summary;
    count.hidden = !summary;
    empty.textContent = games.length ? "没有找到符合条件的游戏。" : "暂无开放的游戏。";
    empty.hidden = Boolean(filtered.length);
    syncAvailability();
    if (focused) {
      const item = [...results.querySelectorAll(".library-game")].find(node => node.dataset.key === focused && !node.disabled);
      (item || search).focus({ preventScroll: true });
    }
    content.scrollTop = scroll;
  }

  for (const launcher of launchers) {
    launcher.addEventListener("click", () => { dialog.showModal(); render(); });
  }
  category.addEventListener("change", () => render(true));
  search.addEventListener("input", () => render(true));
  search.addEventListener("keydown", event => {
    if (event.isComposing) return;
    if (event.key === "Enter") search.blur();
    if (event.key === "Escape") {
      event.preventDefault();
      dialog.close();
    }
  });

  return {
    update(nextGames, nextRoom) {
      const signature = JSON.stringify(nextGames);
      const catalogChanged = signature !== catalogSignature;
      const selectionChanged = room?.game !== nextRoom?.game || room?.phase !== nextRoom?.phase;
      if (catalogChanged) {
        catalogSignature = signature;
        games = nextGames;
        updateCategories();
      }
      room = nextRoom;
      if (catalogChanged || selectionChanged) render();
    },
    syncAvailability,
  };
}
