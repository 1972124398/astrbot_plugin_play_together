import { button, el } from "../ui.js";

const path = "games/idiom-picture/illustration";

export function render(root, room, api) {
  const stage = el("div", "word-stage picture-stage");
  const figure = el("figure", "idiom-figure");
  const placeholder = el("div", "puzzle-placeholder");
  const placeholderText = el("p", "", "题图尚未生成");
  placeholder.append(placeholderText);
  const image = el("img");
  image.alt = "本题生成的成语线索插画";
  image.hidden = true;
  const preview = el("dialog", "puzzle-preview");
  preview.setAttribute("aria-label", "成语题图大图");
  const previewForm = el("form", "puzzle-preview-body");
  previewForm.method = "dialog";
  const close = el("button", "secondary", "关闭大图");
  const previewImage = el("img");
  previewImage.alt = image.alt;
  previewForm.append(close, previewImage);
  preview.append(previewForm);
  const panel = el("div", "idiom-panel");
  const progress = el("p", "word-eyebrow");
  const headline = el("h2");
  const hint = el("p", "puzzle-hint");
  const attempts = el("p", "puzzle-attempts");
  const chances = el("div", "puzzle-chances");
  chances.setAttribute("aria-hidden", "true");
  const markers = Array.from({ length: 5 }, () => el("span"));
  chances.append(...markers);
  const mediaStatus = el("p", "puzzle-media-status");
  mediaStatus.setAttribute("role", "status");
  const makeImage = button("生成题图", "primary", () => load(!current.view.picture_ready));
  const enlarge = button("查看大图", "secondary", () => {
    previewImage.src = image.src;
    preview.showModal();
  });
  enlarge.setAttribute("aria-haspopup", "dialog");
  figure.append(placeholder, image);
  panel.append(progress, headline, chances, hint, attempts, makeImage, enlarge, mediaStatus);
  stage.append(figure, panel);
  root.append(stage, preview);

  let pending;
  let error = "";
  let loading = "";
  let current = room;
  function renderStatus() {
    const { phase, view } = current;
    const painted = !image.hidden;
    const playing = phase === "playing";
    const problem = view.picture_problem || "";
    const finished = phase === "finished";
    placeholder.hidden = painted;
    figure.dataset.loading = String(Boolean(loading));
    figure.setAttribute("aria-busy", String(Boolean(loading)));
    placeholderText.textContent = loading || (finished ? "当前没有可查看的题图" : "题图尚未生成");
    progress.textContent = view.answer ? "本题答案" : phase === "paused" ? "已暂停" :
      finished ? "本题已收起" : painted ? `还有 ${view.chances_left} 次机会` : "生成后开始答题";
    headline.textContent = view.answer || "猜一个四字成语";
    chances.hidden = !painted || !playing;
    markers.forEach((marker, index) => marker.classList.toggle("is-used", index >= view.chances_left));
    hint.textContent = [view.hint, view.first && `首字是「${view.first}」。`].filter(Boolean).join(" ");
    hint.hidden = !hint.textContent;
    attempts.textContent = view.guesses?.length ? `已猜过 · ${view.guesses.join("、")}` : "";
    mediaStatus.textContent = error || (!painted && playing && !loading ? problem : "");
    makeImage.hidden = painted || (view.picture_ready ? !error : !playing || !view.can_illustrate);
    enlarge.hidden = !painted;
    makeImage.textContent = view.picture_ready ? "重新读取题图" : error ? "重新生图" : "生成题图";
    makeImage.dataset.gameDisabled = String(Boolean(loading));
    makeImage.disabled = Boolean(loading);
  }

  async function load(create) {
    if (pending) return;
    const controller = pending = new AbortController();
    loading = create ? "正在生成题图…" : "正在读取题图…";
    error = "";
    renderStatus();
    try {
      const value = await api.request(path, create ? { room: room.id } : undefined, {
        query: create ? undefined : { room: room.id }, signal: controller.signal,
      });
      if (controller.signal.aborted) return;
      if (value.image) {
        image.src = value.image;
        await image.decode();
        if (!controller.signal.aborted) {
          image.hidden = false;
          api.pictureLoaded(true);
        }
      } else if (current.view.picture_ready) {
        error = "题图暂时无法读取，请重试。";
      }
    } catch (failure) {
      if (!controller.signal.aborted) error = failure.message || "题图无法显示，请重试。";
    } finally {
      if (!controller.signal.aborted) {
        pending = null;
        loading = "";
        renderStatus();
      }
    }
  }

  function update(next) {
    const wasReady = current.view.picture_ready;
    current = next;
    if (wasReady && !next.view.picture_ready && next.phase === "playing") {
      image.hidden = true;
      image.removeAttribute("src");
      api.pictureLoaded(false);
    }
    if (!wasReady && next.view.picture_ready && image.hidden) load(false);
    renderStatus();
  }
  update(room);
  if (room.view.picture_ready) load(false);
  return { update, destroy() { pending?.abort(); preview.close(); } };
}
