import { button, el } from "../ui.js";

function field(label, input) {
  const wrapper = el("label", "", label);
  wrapper.append(input);
  return wrapper;
}

function setupForm(mode, move) {
  const form = el("form", "serial-setup");
  const roleplay = mode === "roleplay";
  const premise = el("textarea");
  premise.rows = 3;
  premise.maxLength = 500;
  premise.placeholder = roleplay ? "例如：一座城每天凌晨都会消失一条街。" : "例如：两位旧友重逢，共同寻找一封寄错的信。";
  const role = el("input");
  role.maxLength = 100;
  role.placeholder = "例如：刚接手旧书店的店主";
  const input = el("select");
  input.append(new Option("只点选项", "choices"), new Option("可点选，也可自己输入", "mixed"));
  const start = el("button", "primary", "写第一章");
  start.type = "submit";
  form.append(el("h2", "", roleplay ? "设定角色与场景" : "从一个题目开始"),
    field(roleplay ? "场景设定（可选）" : "故事题目（可选）", premise));
  if (roleplay) form.append(field("你扮演的角色（可选）", role));
  form.append(field("互动方式", input), start);
  form.addEventListener("submit", event => {
    event.preventDefault();
    move({ start: true, premise: premise.value, role: role.value, input: input.value });
  });
  return form;
}

function illustrationDialog(roomId, request) {
  const path = "games/story/illustration";
  const dialog = el("dialog", "serial-illustration");
  const body = el("div", "dialog-body");
  const header = el("header", "chat-heading");
  const title = el("h2");
  title.id = "story-illustration-title";
  dialog.setAttribute("aria-labelledby", title.id);
  const closeForm = el("form");
  closeForm.method = "dialog";
  closeForm.append(el("button", "secondary", "关闭"));
  const image = el("img", "serial-image");
  image.hidden = true;
  const status = el("p");
  status.setAttribute("role", "status");
  let chapter;
  let handle;
  const generate = button("生成本章插图", "primary", () => load(true));
  generate.hidden = true;
  header.append(title, closeForm);
  body.append(header, image, status, generate);
  dialog.append(body);

  async function load(create) {
    handle?.abort();
    const controller = new AbortController();
    handle = controller;
    generate.hidden = true;
    status.textContent = create ? "正在生成本章插图…" : "正在查看插图…";
    try {
      const payload = await request(path, create ? { room: roomId, chapter } : undefined, {
        query: create ? undefined : { room: roomId, chapter },
        signal: controller.signal,
      });
      if (controller.signal.aborted) return;
      if (payload.image) {
        image.src = payload.image;
        image.hidden = false;
        status.textContent = "";
      } else {
        status.textContent = payload.enabled ? "这一章还没有配图。" : "请在插件的「故事与成语图片生成」里配置后端。";
        generate.hidden = !payload.enabled;
      }
    } catch (error) {
      if (!controller.signal.aborted) {
        status.textContent = error.message;
        generate.hidden = false;
      }
    }
  }

  function cancel() { handle?.abort(); }
  dialog.addEventListener("close", cancel);
  return {
    dialog,
    show(index, name) {
      chapter = index;
      title.textContent = `第 ${index + 1} 章插图`;
      image.alt = `《${name}》插图`;
      image.hidden = true;
      image.removeAttribute("src");
      dialog.showModal();
      load(false);
    },
    cancel,
  };
}

export function render(root, room, api) {
  const layout = el("div", "serial-layout");
  const setup = setupForm(room.view.mode, api.move);
  const directory = el("div", "reader-controls serial-directory");
  const select = el("select");
  select.setAttribute("aria-label", "跳转章节");
  const illustration = illustrationDialog(room.id, api.request);
  const tools = el("details", "disclosure serial-tools");
  const summary = el("summary", "", "章节工具");
  const menu = el("div", "actions-menu");
  const archiveStatus = el("p", "serial-archive-status");
  archiveStatus.setAttribute("role", "status");
  archiveStatus.hidden = true;
  let archiving = false;
  let archiveRequest;
  const imageButton = button("本章插图", "secondary", () => {
    tools.open = false;
    summary.focus();
    illustration.show(selected, view.chapters[selected].title);
  });
  imageButton.setAttribute("aria-haspopup", "dialog");
  const archive = button("存入文学艺术作品簿", "", async () => {
    if (archiving) return;
    tools.open = false;
    summary.focus();
    archiving = true;
    archive.disabled = true;
    archive.dataset.gameDisabled = "true";
    archiveStatus.hidden = false;
    archiveStatus.textContent = "正在存入作品簿…";
    const controller = archiveRequest = new AbortController();
    try {
      const result = await api.request("games/literary/workshop", { action: "archive", room: room.id },
        { signal: controller.signal });
      archiveStatus.textContent = result.added ? `已存入 ${result.added} 章，最新作品编号 #${result.id}。`
        : `这些章节已在作品簿，最新编号 #${result.id}。`;
    } catch (error) {
      if (!controller.signal.aborted) archiveStatus.textContent = error.message;
    } finally {
      archiving = false;
      archive.disabled = false;
      archive.dataset.gameDisabled = "false";
    }
  });
  menu.append(imageButton, archive);
  tools.append(summary, menu);
  directory.append(select, tools);
  const role = el("p", "serial-role");

  const book = el("article", "story-book serial-book");
  book.tabIndex = 0;
  const chapterTitle = el("h2", "serial-title");
  const chapterText = el("p", "serial-text");
  chapterTitle.id = "current-chapter-title";
  book.setAttribute("aria-labelledby", chapterTitle.id);
  book.append(chapterTitle, chapterText);
  const controls = el("div", "serial-controls");
  const choices = el("div", "serial-choices");
  choices.setAttribute("aria-label", "选择下一步行动");
  const custom = el("details", "serial-custom");
  const form = el("form", "game-form");
  const text = el("textarea");
  text.placeholder = "写下你想做的事…";
  text.setAttribute("aria-label", "自定义行动");
  text.rows = 1;
  text.maxLength = 400;
  text.required = true;
  const submit = el("button", "primary", "继续");
  submit.type = "submit";
  form.append(text, submit);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const value = text.value.trim();
    if (value && await api.move({ text: value }) && text.value.trim() === value) text.value = "";
  });
  custom.append(el("summary", "", "自己输入行动"), form);
  controls.append(choices, custom);
  layout.append(setup, directory, role, archiveStatus, book, controls, illustration.dialog);
  root.append(layout);
  let view = room.view;
  let selected = 0;
  let chapterCount = 0;
  let playing = false;

  function showChapter() {
    const chapter = view.chapters[selected];
    const label = chapter ? `第 ${selected + 1} 章 · ${chapter.title}` : "";
    if (chapterTitle.textContent !== label || chapterText.textContent !== chapter?.text) {
      chapterTitle.textContent = label;
      chapterText.textContent = chapter?.text || "";
      book.scrollTop = 0;
    }
    controls.hidden = !chapter || !playing || selected !== chapterCount - 1;
  }

  select.addEventListener("change", () => {
    selected = Number(select.value);
    showChapter();
  });

  function update(next) {
    view = next.view;
    const count = view.chapters.length;
    playing = next.phase === "playing";
    setup.hidden = Boolean(count) || !playing;
    directory.hidden = book.hidden = !count;
    role.hidden = !count || !view.role;
    role.textContent = view.role ? `你的角色 · ${view.role}` : "";
    imageButton.hidden = !view.can_illustrate;
    archive.hidden = !view.can_archive;
    tools.hidden = imageButton.hidden && archive.hidden;
    if (tools.hidden) tools.open = false;
    custom.hidden = view.choices_only;
    if (chapterCount !== count) {
      if (selected >= chapterCount - 1) selected = Math.max(0, count - 1);
      select.replaceChildren(...view.chapters.map((chapter, index) =>
        new Option(`第 ${index + 1} 章 · ${chapter.title}`, String(index))));
      select.value = String(selected);
      chapterCount = count;
    }
    showChapter();
    choices.replaceChildren(...view.choices.map((label, index) =>
      button(label, "secondary", () => api.move({ choice: index }))));
  }

  update(room);
  return { update, destroy() { illustration.cancel(); archiveRequest?.abort(); } };
}
