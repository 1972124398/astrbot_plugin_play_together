import { button, el } from "../ui.js";
import { render as renderLegacy } from "./divination.js";

function selectField(text, options) {
  const label = el("label", "", text);
  const select = el("select");
  select.append(...options.map(([key, name]) => new Option(name, key)));
  label.append(select);
  return [label, select];
}

export function render(root, room, api) {
  if (room.view.mode === "fortune") return renderLegacy(root, room, api);

  const layout = el("div", "tarot-layout");
  const form = el("form", "divination-panel fortune-form tarot-form");
  const [spreadLabel, spread] = selectField("牌阵", [["three", "三牌 · 现状、阻碍、建议"], ["single", "单牌 · 今日提示"]]);
  const [topicLabel, topic] = selectField("占卜方向", room.view.topics.map(({ key, label }) => [key, label]));
  const questionLabel = el("label", "", "想问的问题（可选）");
  const question = el("textarea");
  question.rows = 2;
  question.maxLength = 120;
  question.placeholder = "例如：现在值得先关注什么？";
  questionLabel.append(question);
  const submit = el("button", "primary", "洗牌，开始抽牌");
  submit.type = "submit";
  form.append(spreadLabel, topicLabel, questionLabel, submit,
    el("p", "divination-note", "使用 22 张大阿尔卡那，解读作为自我反思的提示。"));
  form.addEventListener("submit", event => {
    event.preventDefault();
    api.move({ spread: spread.value, topic: topic.value, question: question.value.trim() });
  });

  const reading = el("div", "tarot-reading");
  const idle = el("p", "tarot-idle");
  const header = el("header", "tarot-header");
  const title = el("h2", "tarot-topic");
  title.tabIndex = -1;
  const prompt = el("p", "tarot-question");
  const progress = el("p", "tarot-progress");
  progress.setAttribute("role", "status");
  header.append(title, progress, prompt);
  const deck = el("div", "tarot-deck");
  deck.setAttribute("aria-label", "待翻开的牌");
  const selectors = Array.from({ length: room.view.slots }, (_, index) => {
    const card = button("", "tarot-back", () => api.move({ slot: index }));
    const symbol = el("span", "tarot-star", "✧");
    symbol.setAttribute("aria-hidden", "true");
    const number = el("small", "", index + 1);
    number.setAttribute("aria-hidden", "true");
    card.append(symbol, number);
    card.setAttribute("aria-label", `翻开第 ${index + 1} 张牌`);
    deck.append(card);
    return card;
  });
  const results = el("div", "tarot-results");
  reading.append(header, deck, results);
  layout.append(form, reading, idle);
  root.append(layout);
  let drawn = 0;
  let complete = false;

  function update({ phase, view }) {
    const playing = phase === "playing";
    const focused = document.activeElement;
    const switchingView = form.contains(focused) || deck.contains(focused);
    const allDrawn = Boolean(view.size && view.cards.length === view.size);
    form.hidden = !playing || Boolean(view.spread);
    reading.hidden = !view.spread;
    idle.hidden = playing || Boolean(view.spread);
    idle.textContent = phase === "paused" ? "继续这局后可选择牌阵。" : "这次尚未开始抽牌。";
    deck.hidden = !playing || view.cards.length >= view.size;
    title.textContent = allDrawn ? "牌阵解读" : "选择要翻开的牌";
    prompt.textContent = [view.topic, view.question].filter(Boolean).join(" · ");
    prompt.hidden = !prompt.textContent;
    progress.textContent = allDrawn ? `${view.size} 张已翻开` :
      playing ? `已翻开 ${view.cards.length} / ${view.size} 张` : "已保留翻开的牌。";
    while (drawn < view.cards.length) {
      const card = view.cards[drawn++];
      const entry = el("article", "tarot-card");
      const label = el("div", "tarot-card-label");
      label.append(el("p", "tarot-position", card.position),
        el("span", card.reverse ? "tarot-orientation is-reversed" : "tarot-orientation", card.reverse ? "逆位" : "正位"));
      entry.append(label, el("h3", "", card.name), el("p", "tarot-theme", card.theme),
        el("p", "tarot-meaning", card.interpretation));
      results.append(entry);
      selectors[card.slot].dataset.gameDisabled = "true";
      selectors[card.slot].disabled = true;
      selectors[card.slot].classList.add("is-drawn");
      selectors[card.slot].setAttribute("aria-label", `第 ${card.slot + 1} 张牌已翻开`);
    }
    if (allDrawn && !complete && switchingView) title.focus({ preventScroll: true });
    complete = allDrawn;
  }
  update(room);
  return { update };
}
