import { button, el } from "./ui.js";

export function gamePicker(get, onSelect, canChoose) {
  const list = get("games");
  const previous = get("game-prev");
  const next = get("game-next");
  const library = libraryPicker(get, onSelect, canChoose);
  let signature;

  function refreshArrows() {
    const limit = list.scrollWidth - list.clientWidth;
    const available = list.clientWidth + (next.hidden ? 0 : previous.offsetWidth + next.offsetWidth + 8);
    const overflowing = list.scrollWidth > available + 2;
    previous.hidden = next.hidden = !overflowing;
    previous.disabled = list.scrollLeft < 2;
    next.disabled = list.scrollLeft >= limit - 2;
  }

  function layout() {
    refreshArrows();
    const selected = list.querySelector(".active, .suggested");
    if (!selected) return;
    const visible = list.getBoundingClientRect();
    const item = selected.getBoundingClientRect();
    if (item.left < visible.left) list.scrollLeft += item.left - visible.left;
    else if (item.right > visible.right) list.scrollLeft += item.right - visible.right;
    refreshArrows();
  }

  for (const [arrow, direction] of [[previous, -1], [next, 1]]) {
    arrow.addEventListener("click", () => list.scrollBy({ left: direction * list.clientWidth * .75 }));
  }
  list.addEventListener("scroll", refreshArrows);
  new ResizeObserver(layout).observe(list);

  return (games, active, suggested) => {
    const keys = JSON.stringify([games, active, suggested]);
    if (signature === keys) return;
    signature = keys;
    library.update(games, active);
    list.replaceChildren();
    const shortcuts = games.slice(0, 5);
    const preferred = games.find(game => game.key === (active || suggested));
    if (preferred && !shortcuts.includes(preferred)) shortcuts[shortcuts.length - 1] = preferred;
    for (const game of shortcuts) {
      const node = button("", `game-choice${game.key === active ? " active" : game.key === suggested ? " suggested" : ""}`,
        () => onSelect(game.key));
      node.setAttribute("aria-label", game.name);
      if (game.key === active) node.setAttribute("aria-current", "true");
      const symbol = el("span", "game-symbol", game.icon);
      symbol.setAttribute("aria-hidden", "true");
      node.append(symbol, el("span", "game-choice-name", game.short_name || game.name));
      list.append(node);
    }
    layout();
  };
}

function libraryPicker(get, onSelect, canChoose) {
  const dialog = get("library-dialog");
  const results = get("library-results");
  const category = get("library-category");
  const search = get("library-search");
  const empty = get("library-empty");
  const previous = get("library-prev");
  const next = get("library-next");
  let games = [];
  let active = "";
  let first = 0;
  let pageSize = 1;

  function updateCategories() {
    const current = category.value;
    const categories = new Map(games.map(game => [game.category_id, game]));
    const options = [...categories.values()].sort((a, b) => a.category_order - b.category_order || a.category.localeCompare(b.category, "zh-CN"));
    category.replaceChildren(new Option("全部分类", ""), ...options.map(game => new Option(game.category, game.category_id)));
    if (categories.has(current)) category.value = current;
  }

  function card(game) {
    const item = button("", `library-game${active === game.key ? " active" : ""}`, () => {
      if (!canChoose()) return;
      dialog.close();
      get("open-library").focus({ preventScroll: true });
      onSelect(game.key);
    });
    item.disabled = !canChoose();
    item.setAttribute("aria-label", game.name);
    if (active === game.key) item.setAttribute("aria-current", "true");
    const symbol = el("span", "library-icon", game.icon);
    symbol.setAttribute("aria-hidden", "true");
    const copy = el("span", "library-game-copy");
    copy.append(el("strong", "", game.name), el("small", "", game.category));
    item.append(symbol, copy);
    return item;
  }

  function render() {
    if (!dialog.open) return;
    const query = search.value.trim().toLocaleLowerCase();
    const filtered = games.filter(game => (!category.value || game.category_id === category.value) &&
      (!query || [game.name, game.short_name, game.category, ...game.aliases].some(value => value.toLocaleLowerCase().includes(query))));
    const style = getComputedStyle(results);
    const columns = style.gridTemplateColumns.split(" ").length;
    const gap = parseFloat(style.rowGap);
    const rows = Math.floor((results.clientHeight + gap) / (parseFloat(style.gridAutoRows) + gap));
    pageSize = Math.max(1, rows) * columns;
    const pages = Math.ceil(filtered.length / pageSize);
    const page = Math.min(Math.floor(first / pageSize), Math.max(0, pages - 1));
    first = page * pageSize;
    results.replaceChildren(...filtered.slice(first, first + pageSize).map(card));
    empty.textContent = games.length ? "没有符合条件的游戏。" : "暂无开放的游戏。";
    empty.hidden = Boolean(filtered.length);
    get("library-pages").style.visibility = pages > 1 ? "visible" : "hidden";
    get("library-page").textContent = `${page + 1} / ${pages}`;
    previous.disabled = page === 0;
    next.disabled = page + 1 >= pages;
  }

  get("open-library").addEventListener("click", () => {
    dialog.showModal();
    render();
  });
  for (const [control, event] of [[category, "change"], [search, "input"]]) {
    control.addEventListener(event, () => { first = 0; render(); });
  }
  search.addEventListener("keydown", event => {
    if (event.key === "Enter" && !event.isComposing) search.blur();
  });
  previous.addEventListener("click", () => { first -= pageSize; render(); });
  next.addEventListener("click", () => { first += pageSize; render(); });
  new ResizeObserver(render).observe(results);

  return {
    update(nextGames, nextActive) {
      if (JSON.stringify(games) !== JSON.stringify(nextGames)) {
        games = nextGames;
        updateCategories();
      }
      active = nextActive;
      render();
    },
  };
}
