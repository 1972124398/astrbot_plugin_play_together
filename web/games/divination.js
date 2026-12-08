import { button, el } from "../ui.js";

const positions = ["初爻", "二爻", "三爻", "四爻", "五爻", "上爻"];

function figure(title, label, lines, changed = false) {
  const card = el("section", "hexagram-card");
  card.append(el("p", "hexagram-label", label), el("h2", "", title));
  const chart = el("ol", "hexagram-lines");
  chart.setAttribute("role", "list");
  for (let index = 5; index >= 0; index--) {
    const line = lines[index];
    const row = el("li", "hexagram-line");
    const mark = el("span", "hexagram-mark");
    mark.setAttribute("aria-hidden", "true");
    const yang = line && (changed && line.moving ? !line.yang : line.yang);
    mark.dataset.kind = !line ? "empty" : yang ? "yang" : "yin";
    if (line?.moving) row.classList.add("is-moving");
    const name = !line ? "待定" : changed ? (yang ? "阳爻" : "阴爻") : line.name;
    row.append(el("span", "hexagram-position", positions[index]), mark,
      el("span", "hexagram-line-type", name));
    chart.append(row);
  }
  card.append(chart);
  return card;
}

function castControls(api) {
  const panel = el("div", "divination-panel cast-panel");
  const progress = el("p", "cast-progress");
  const last = el("p", "cast-last");
  last.setAttribute("role", "status");
  const coins = el("div", "cast-coins");
  coins.setAttribute("aria-hidden", "true");
  const faces = [0, 1, 2].map(() => el("span", "cast-coin", "錢"));
  coins.append(...faces);
  const roll = button("掷三枚铜钱", "primary", () => api.move("cast"));
  const manual = el("details", "cast-manual");
  manual.append(el("summary", "", "录入实掷结果"));
  const form = el("form", "cast-form");
  const selects = faces.map((_, index) => {
    const label = el("label", "", `第 ${index + 1} 枚`);
    const select = el("select");
    select.required = true;
    select.append(new Option("选正反", ""), new Option("正面 · 3", "3"), new Option("反面 · 2", "2"));
    label.append(select);
    form.append(label);
    return select;
  });
  const submit = el("button", "secondary", "记下这一爻");
  submit.type = "submit";
  form.append(submit);
  form.addEventListener("submit", event => {
    event.preventDefault();
    api.move(selects.map(select => Number(select.value)));
  });
  manual.append(form);
  panel.append(progress, coins, last, roll, manual);
  let recorded = 0;
  return {
    node: panel,
    update(lines, playing) {
      const count = lines.length;
      const latest = lines.at(-1);
      panel.hidden = !playing;
      progress.textContent = `已记 ${count} / 6 爻`;
      last.textContent = latest ? `${positions[count - 1]} · 合计 ${latest.value} · ${latest.name}` : "从初爻开始，由下往上记录。";
      faces.forEach((face, index) => {
        const value = latest?.coins[index];
        face.textContent = value === 3 ? "正" : value === 2 ? "反" : "錢";
        face.dataset.face = value || "";
      });
      if (count > recorded) form.reset();
      recorded = count;
    },
  };
}

function fortuneControls(topics, api) {
  const form = el("form", "divination-panel fortune-form");
  const label = el("label", "", "想问的方向");
  const topic = el("select");
  topic.append(...topics.map(({ key, label }) => new Option(label, key)));
  label.append(topic);
  const questionLabel = el("label", "", "想问的问题（可选）");
  const question = el("textarea");
  question.maxLength = 120;
  question.rows = 2;
  question.placeholder = "例如：这件事我可以从哪一步开始？";
  questionLabel.append(question);
  const submit = el("button", "primary", "起卦看解读");
  submit.type = "submit";
  form.append(label, questionLabel, submit, el("p", "divination-note", "民俗体验，可作为换个角度思考的提示。"));
  form.addEventListener("submit", event => {
    event.preventDefault();
    api.move({ topic: topic.value, question: question.value.trim() });
  });
  return form;
}

function interpretation(view) {
  const panel = el("section", "divination-panel interpretation");
  const { primary, changed, moving, topic, question, reflection } = view;
  if (topic) {
    panel.append(el("p", "hexagram-label", topic));
    if (question) panel.append(el("p", "fortune-question", question));
  }
  panel.append(el("h2", "", primary.theme), el("p", "", primary.guidance));
  if (changed) {
    const change = el("div", "hexagram-change");
    change.append(el("strong", "", `${moving.map(index => positions[index - 1]).join("、")}动`),
      el("p", "", `${changed.name} · ${changed.theme}。 ${changed.guidance}`));
    panel.append(change);
  } else panel.append(el("p", "hexagram-change", "无动爻"));
  if (reflection) panel.append(el("p", "fortune-reflection", reflection));
  if (topic) panel.append(el("p", "divination-note", "民俗体验，可作为换个角度思考的提示。"));
  return panel;
}

export function render(root, room, api) {
  const layout = el("div", "divination-layout");
  const figures = el("div", "hexagram-figures");
  const result = el("div", "divination-result");
  const cast = room.view.mode === "coins" ? castControls(api) : null;
  const controls = cast?.node || fortuneControls(room.view.topics, api);
  layout.append(figures, controls, result);
  root.append(layout);

  function update({ phase, view }) {
    const { primary, changed, lines } = view;
    const playing = phase === "playing" && !primary;
    if (cast) cast.update(lines, playing);
    else controls.hidden = !playing;
    figures.hidden = !cast && !primary && playing;
    figures.replaceChildren(figure(primary ? `第 ${primary.number} 卦 · ${primary.name}` : "六爻卦图",
      primary ? `本卦 · 上${primary.upper}下${primary.lower}` : "由下向上起卦", lines));
    if (changed) figures.append(figure(`第 ${changed.number} 卦 · ${changed.name}`,
      `变卦 · 上${changed.upper}下${changed.lower}`, lines, true));
    result.replaceChildren(...(primary ? [interpretation(view)] : []));
    result.hidden = !primary;
  }

  update(room);
  return { update };
}
