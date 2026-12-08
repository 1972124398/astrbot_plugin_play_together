import { el } from "./ui.js";

export function createChatFeed(feed, list, empty, latest, onLatest) {
  const messages = new Map();
  let following = true;

  function atLatest() {
    return feed.scrollHeight - feed.clientHeight - feed.scrollTop < 28;
  }

  function updateIndicator() {
    if (!feed.clientHeight) return;
    following = atLatest();
    latest.hidden = following;
    if (following) onLatest();
  }

  function show(id) {
    if (!feed.clientHeight) return;
    const message = messages.get(id)?.node;
    if (message && message !== list.lastElementChild) {
      const offset = message.getBoundingClientRect().top - feed.getBoundingClientRect().top;
      feed.scrollTop += offset - 12;
    } else feed.scrollTop = feed.scrollHeight;
    updateIndicator();
  }

  feed.addEventListener("scroll", updateIndicator);
  latest.addEventListener("click", () => {
    // The jump control disappears at the bottom.
    feed.focus({ preventScroll: true });
    show();
  });
  new ResizeObserver(() => {
    if (following) show();
    else updateIndicator();
  }).observe(feed);

  return {
    show,
    reveal() {
      if (following) show();
      else updateIndicator();
    },
    reset() {
      messages.clear();
      list.replaceChildren();
      following = true;
      empty.hidden = false;
      latest.hidden = true;
    },
    update(entries) {
      const ids = new Set(entries.map(entry => entry.id));
      const top = feed.getBoundingClientRect().top;
      const anchor = !following && feed.clientHeight && [...list.children]
        .find(node => ids.has(node.dataset.id) && node.getBoundingClientRect().bottom > top);
      const anchorTop = anchor && anchor.getBoundingClientRect().top;

      for (const [id, { node }] of messages) {
        if (!ids.has(id)) {
          node.remove();
          messages.delete(id);
        }
      }
      let next = list.firstChild;
      for (const entry of entries) {
        let message = messages.get(entry.id);
        if (!message) {
          const node = el("li", "chat-message");
          node.dataset.id = entry.id;
          const label = el("div", "chat-message-label");
          const text = el("p", "chat-message-text");
          node.append(label, text);
          message = { node, label, text };
          messages.set(entry.id, message);
        }
        const { node, label, text } = message;
        node.classList.toggle("is-own", entry.own);
        if (label.textContent !== entry.label) label.textContent = entry.label;
        if (text.textContent !== entry.text) text.textContent = entry.text;
        if (node !== next) list.insertBefore(node, next);
        next = node.nextSibling;
      }
      empty.hidden = Boolean(entries.length);
      if (!feed.clientHeight) return;
      if (following) {
        show();
      } else {
        if (anchor) feed.scrollTop += anchor.getBoundingClientRect().top - anchorTop;
        updateIndicator();
      }
    },
  };
}
