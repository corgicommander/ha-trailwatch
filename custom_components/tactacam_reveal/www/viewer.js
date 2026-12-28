/*
 * One photo or clip, as large as the screen allows, with everything that can be
 * done with it. The gallery opens it over its page; phone alerts open it as a
 * page of its own.
 */

import {
  BASE_STYLE,
  LabelPicker,
  PLATFORM,
  esc,
  fetchFile,
  icon,
  messageOf,
  setText,
  shareOrSave,
  whenText,
} from "./common.js";

const VIDEO_STATES = {
  available: { icon: "request", text: "Get video" },
  requested: { icon: "wait", text: "On its way" },
  waiting: { icon: "wait", text: "Queued" },
};

/**
 * Attributes: "page" (it is a page of its own) and "large" (opened only to see
 * the photo better).
 * Events: "viewer-close", "viewer-moved" (the photo got another label),
 * "viewer-video" (its video has arrived) and "viewer-all" (show all photos).
 */
class TrailwatchViewer extends HTMLElement {
  connectedCallback() {
    if (!this._root) this._build();
    this._timer = setInterval(() => this._whileWaiting(), 15000);
    this._onVisible = () => document.visibilityState === "visible" && this._whileWaiting();
    document.addEventListener("visibilitychange", this._onVisible);
  }

  disconnectedCallback() {
    clearInterval(this._timer);
    document.removeEventListener("visibilitychange", this._onVisible);
    this._stopVideo();
  }

  set hass(hass) {
    const back = hass.connected && this._hass && !this._hass.connected;
    this._hass = hass;
    if (back && this._failed) this.show(this._items, this._index, this._total);
  }

  /** `items` are {camera, file}; `total` can be more than are loaded yet. */
  show(items, index = 0, total = items.length) {
    if (!this._root) this._build(); // It may not be part of the page yet.
    this._items = items;
    this._total = total;
    this._go(index);
  }

  /** More items are known now. */
  grow(items, total) {
    this._items = items;
    this._total = total;
    this._place();
  }

  _part(name) {
    return this._root.querySelector(`[data-part="${name}"]`);
  }

  _act(name) {
    return this._root.querySelector(`[data-act="${name}"]`);
  }

  _build() {
    this._root = this.attachShadow({ mode: "open" });
    const action = (name, symbol, text) =>
      `<button class="action" data-act="${name}"><span data-icon>${icon(symbol)}</span>
        <span data-text>${text}</span></button>`;
    this._root.innerHTML = `<style>${BASE_STYLE}${STYLE}</style>
      <header>
        <button class="round" data-act="close" aria-label="Close">${icon("close")}</button>
        <div class="what"><div class="title" data-part="title">Trail camera photo</div>
          <div class="soft" data-part="when"></div></div>
        <div class="soft" data-part="place"></div>
      </header>
      <div class="stage" data-part="stage">
        <div class="pan" data-part="pan"><img data-part="photo" alt="" draggable="false"></div>
        <div class="message" data-part="message" role="status"></div>
        <button class="round side left" data-act="previous" aria-label="Newer">${icon("left")}</button>
        <button class="round side right" data-act="next" aria-label="Older">${icon("right")}</button>
      </div>
      <div class="note" role="status" data-part="note"></div>
      <footer data-part="actions">
        ${action("video", "play", "Play video")}
        ${action("save", "save", "Save photo")}
        ${action("saveVideo", "save", "Save video")}
        ${action("label", "label", "Label")}
        ${action("all", "grid", "All photos")}
      </footer>
      <div class="sheet" data-part="sheet" hidden><div class="sheet-head">
        <b>What is in it?</b><button class="round" data-act="label2" aria-label="Close">${icon("close")}</button>
        </div><div data-part="picker"></div></div>`;
    this._picker = new LabelPicker(this._part("picker"), (label) => this._sort(label));
    const acts = {
      close: () => this._emit("viewer-close"),
      all: () => this._emit("viewer-all"),
      previous: () => this._go(this._index - 1),
      next: () => this._go(this._index + 1),
      video: () => this._onVideo(),
      save: () => this._save("photo"),
      saveVideo: () => this._save("video"),
      label: () => this._toggleSheet(),
      label2: () => this._toggleSheet(false),
    };
    this._root.querySelectorAll("[data-act]").forEach((button) => {
      button.addEventListener("click", async () => {
        await acts[button.dataset.act]();
        this._keepFocus();
      });
    });
    this._act("all").hidden = !this.hasAttribute("page");
    this._part("photo").addEventListener("load", () => this._message(""));
    this._part("photo").addEventListener("error", () => this._onPhotoError());
    this._setUpTouch();
    this.tabIndex = -1;
    this.addEventListener("keydown", (ev) => this._onKey(ev));
  }

  /** A button that was hidden or disabled loses the focus, and with it the keys. */
  _keepFocus() {
    const button = this._root.activeElement;
    const usable = button && !button.disabled && button.getClientRects().length;
    if (!usable) this.focus({ preventScroll: true });
  }

  _emit(name, detail = {}) {
    this.dispatchEvent(new CustomEvent(name, { detail }));
  }

  _command(type, data) {
    const { camera, file } = this._items[this._index];
    return this._hass.callWS({ type: `${PLATFORM}/${type}`, camera, file, ...data });
  }

  // ---------------------------------------------------------------- showing

  async _go(index) {
    if (index < 0 || index >= this._items.length) return;
    this._index = index;
    this._photo = null;
    this._failed = false;
    this._asked = false;
    this._stopVideo();
    this._zoom(false);
    this._toggleSheet(false);
    this._picker.clear();
    this._note("");
    this._place();
    // These buttons are hidden until it is known what can be done.
    if (this._root.activeElement?.closest("footer, .sheet")) this.focus({ preventScroll: true });
    this._part("actions").classList.add("empty");
    const item = this._items[index];
    // The small picture is there at once and makes the wait for the big one short.
    const image = this._part("photo");
    image.classList.toggle("preview", Boolean(item.thumbnail));
    if (item.thumbnail) image.src = item.thumbnail;
    else image.removeAttribute("src");
    if (item.category) this._title(item);
    this._message(item.thumbnail ? "" : "Loading…");
    this._emit("viewer-shown", { index });
    await this._load();
    this._preload(index + 1);
  }

  _place() {
    setText(this._part("place"), this._total > 1 ? `${this._index + 1} of ${this._total}` : "");
    this._act("previous").hidden = this._index === 0;
    this._act("next").hidden = this._index >= this._items.length - 1;
  }

  _title(photo) {
    setText(this._part("title"), photo.category);
    const camera = photo.camera_name || photo.camera.replaceAll("_", " ");
    setText(this._part("when"), [whenText(this._hass, photo.taken), camera].filter(Boolean).join(" · "));
  }

  async _load() {
    const index = this._index;
    const ready = this._ready;
    this._ready = null;
    let photo;
    try {
      const usable = ready?.item === this._items[index] && Date.now() - ready.at < 60000;
      photo = (usable && (await ready.photo)) || (await this._command("photo"));
    } catch (err) {
      if (index !== this._index) return;
      this._failed = true;
      this._message(messageOf(err));
      return;
    }
    if (index !== this._index) return;
    const first = !this._photo;
    this._photo = photo;
    this._title(photo);
    const image = this._part("photo");
    if (photo.photo_url && (first || image.classList.contains("preview"))) {
      image.src = photo.photo_url;
      image.alt = `${photo.category}, ${photo.camera_name}`;
      image.addEventListener("load", () => image.classList.remove("preview"), { once: true });
    }
    if (first && !photo.photo_url && photo.video_url) this._play();
    this._update();
    // Ready to be answered, unless that would leave no room for the photo.
    const ask = first && photo.folder === "uncertain" && photo.can_edit;
    if (ask && !this.hasAttribute("large") && this.clientHeight > 600) this._toggleSheet(true);
  }

  _update() {
    const p = this._photo;
    const item = this._items[this._index];
    if (p.video_url && item.video === false) {
      item.video = true;
      this._emit("viewer-video", { index: this._index });
    }
    const video = this._act("video");
    const state = p.video_url
      ? this._video
        ? { icon: "photo", text: "Show photo" }
        : { icon: "play", text: "Play video" }
      : VIDEO_STATES[p.video];
    video.hidden =
      !state || (p.video === "available" && !p.can_edit) || (Boolean(this._video) && !p.photo_url);
    video.disabled = ["requested", "waiting"].includes(p.video);
    if (state) {
      video.querySelector("[data-icon]").innerHTML = icon(state.icon);
      setText(video.querySelector("[data-text]"), state.text);
    }
    this._act("save").hidden = !p.photo_url;
    this._act("saveVideo").hidden = !p.video_url;
    this._act("label").hidden = !p.can_edit;
    this._picker.update(p.labels, p.folder);
    this._part("actions").classList.remove("empty");
  }

  /** Follow a requested clip until it is there. */
  async _whileWaiting() {
    if (!["requested", "waiting"].includes(this._photo?.video)) return;
    const index = this._index;
    try {
      const photo = await this._command("photo");
      if (index !== this._index) return;
      this._photo = photo;
      this._title(photo);
      this._update();
      if (photo.video_url) this._note("The video is here.");
      // Until then the note already says that it is on its way.
      else if (this._asked && photo.video !== "requested") this._note(photo.video_message);
    } catch {
      // The next attempt comes by itself.
    }
  }

  /** The next photo is there before the swipe. Its link has to be used then, too: to
      the browser, another one is another photo. */
  _preload(index) {
    const item = this._items[index];
    if (!item) return;
    const { camera, file } = item;
    const photo = this._hass.callWS({ type: `${PLATFORM}/photo`, camera, file }).then(
      (answer) => {
        if (answer.photo_url) new Image().src = answer.photo_url;
        return answer;
      },
      () => null, // It is loaded, or explained, when it is opened.
    );
    this._ready = { item, photo, at: Date.now() };
  }

  async _onPhotoError() {
    const image = this._part("photo");
    if (!image.src || this._retried === this._index) {
      if (image.src) this._message("The photo could not be loaded.");
      return;
    }
    // The link may be too old, or the photo was moved: ask again once.
    this._retried = this._index;
    this._photo = null;
    this._ready = null;
    await this._load();
  }

  _message(text) {
    setText(this._part("message"), text);
  }

  _note(text) {
    setText(this._part("note"), text || "");
  }

  // ---------------------------------------------------------------- actions

  async _onVideo() {
    if (this._video) {
      this._stopVideo();
    } else if (this._photo.video_url) {
      this._play();
    } else {
      const button = this._act("video");
      const index = this._index;
      button.disabled = true;
      setText(button.querySelector("[data-text]"), "Asking…");
      this._asked = true;
      try {
        const { video, message } = await this._command("request_video");
        if (index !== this._index) return; // It is about another photo by now.
        this._photo.video = video;
        const next = {
          requested: "The camera was asked for the video. It usually takes a few minutes and then shows up here.",
          waiting: "It is in the queue: Reveal sends one video at a time. It will show up here.",
        }[video];
        this._note(video === "requested" ? next : message || next);
      } catch (err) {
        if (index !== this._index) return;
        this._note(messageOf(err));
      }
    }
    this._update();
  }

  _play(again = false) {
    this._stopVideo();
    this._zoom(false);
    this._video = document.createElement("video");
    this._video.addEventListener("error", () => this._onVideoError(again));
    Object.assign(this._video, { src: this._photo.video_url, controls: true, autoplay: true });
    this._video.setAttribute("playsinline", "");
    if (this._photo.photo_url) this._video.poster = this._photo.photo_url;
    this._part("pan").after(this._video);
    this.toggleAttribute("playing", true);
    this._message("");
  }

  /** The link may be from before a restart: ask for a new one once. */
  async _onVideoError(again) {
    const index = this._index;
    if (!this._video) return;
    if (!again) {
      const photo = await this._command("photo").catch(() => null);
      if (index !== this._index || !this._video) return;
      if (photo?.video_url) {
        this._photo = photo;
        this._play(true);
        return;
      }
    }
    this._note("The video could not be played.");
  }

  _stopVideo() {
    this._video?.remove();
    this._video = null;
    this.toggleAttribute("playing", false);
  }

  /** Goes on with this photo when another one is looked at meanwhile. */
  async _save(kind) {
    const index = this._index;
    const photo = this._photo;
    const { camera, file } = this._items[index];
    if (this._saving || !photo) return;
    this._saving = true;
    const button = this._act(kind === "video" ? "saveVideo" : "save");
    button.disabled = true;
    const note = (text) => index === this._index && this._note(text);
    if (kind === "video") note("Getting the video ready…");
    const name = `${photo.download_name}${kind === "video" ? ".mp4" : ".jpg"}`;
    try {
      let content;
      try {
        content = await fetchFile(photo[`${kind}_url`], name);
      } catch {
        // The link was too old.
        const fresh = await this._hass.callWS({ type: `${PLATFORM}/photo`, camera, file });
        content = await fetchFile(fresh[`${kind}_url`], name);
      }
      note("");
      await shareOrSave(content, photo.download_name);
    } catch (err) {
      note(messageOf(err));
    }
    button.disabled = false;
    this._saving = false;
  }

  _toggleSheet(open = this._part("sheet").hidden) {
    this._part("sheet").hidden = !open;
    this._act("label").classList.toggle("on", open);
  }

  async _sort(label) {
    if (this._busy || !this._photo) return;
    this._busy = true;
    const index = this._index;
    try {
      const result = await this._command("sort", { label });
      this._items[index].category = result.category;
      this._emit("viewer-moved", { index, ...result });
      if (index === this._index) {
        this._picker.clear();
        this._toggleSheet(false);
        this._keepFocus();
        await this._load();
        this._note(`Saved as ${result.category}.`);
      }
    } catch (err) {
      this._note(messageOf(err));
    }
    this._busy = false;
  }

  // ------------------------------------------------------- touch, zoom, keys

  _zoom(large, x = 0.5, y = 0.5) {
    const pan = this._part("pan");
    pan.classList.toggle("large", large);
    this.toggleAttribute("zoomed", large);
    this._large = large;
    if (!large) return;
    const image = this._part("photo");
    pan.scrollLeft = x * image.offsetWidth - pan.clientWidth / 2;
    pan.scrollTop = y * image.offsetHeight - pan.clientHeight / 2;
  }

  _setUpTouch() {
    const pan = this._part("pan");
    const image = this._part("photo");
    const share = (x, y) => {
      const box = image.getBoundingClientRect();
      return [(x - box.left) / box.width, (y - box.top) / box.height];
    };
    // Two fingers: apart is larger, together is smaller.
    const fingers = new Map();
    let spread = 0;
    const apart = ([a, b]) => Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY);
    const middle = ([a, b]) => [(a.clientX + b.clientX) / 2, (a.clientY + b.clientY) / 2];
    let start = null;
    pan.addEventListener("pointerdown", (ev) => {
      if (ev.isPrimary) fingers.clear();
      fingers.set(ev.pointerId, ev);
      start = ev.isPrimary ? { x: ev.clientX, y: ev.clientY, type: ev.pointerType } : null;
      image.style.transform = "";
      spread = fingers.size === 2 ? apart([...fingers.values()]) : 0;
    });
    pan.addEventListener("pointermove", (ev) => {
      if (spread && fingers.has(ev.pointerId)) {
        fingers.set(ev.pointerId, ev);
        const both = [...fingers.values()];
        const change = apart(both) / spread;
        if (this._photo && (this._large ? change < 0.8 : change > 1.2)) {
          this._zoom(!this._large, ...share(...middle(both)));
          spread = 0;
        }
        return;
      }
      if (!start || this._large || start.type === "mouse") return;
      const dx = ev.clientX - start.x;
      if (Math.abs(dx) > 8) image.style.transform = `translateX(${dx}px)`;
    });
    const end = (ev) => {
      fingers.delete(ev.pointerId);
      if (!start) return;
      const dx = ev.clientX - start.x;
      const dy = ev.clientY - start.y;
      const swiped = start.type !== "mouse" && Math.abs(dx) > 60 && Math.abs(dx) > Math.abs(dy);
      const tapped = Math.abs(dx) < 8 && Math.abs(dy) < 8;
      start = null;
      image.style.transform = "";
      if (ev.type === "pointercancel") return;
      if (swiped && !this._large) {
        this._go(this._index + (dx < 0 ? 1 : -1));
      } else if (tapped && this._photo) {
        this._zoom(!this._large, ...share(ev.clientX, ev.clientY));
      }
    };
    pan.addEventListener("pointerup", end);
    pan.addEventListener("pointercancel", end);
  }

  _onKey(ev) {
    if (ev.ctrlKey || ev.metaKey || ev.altKey) return;
    const inVideo = ev.composedPath()[0] instanceof HTMLVideoElement;
    const action = {
      ArrowLeft: () => !inVideo && this._go(this._index - 1),
      ArrowRight: () => !inVideo && this._go(this._index + 1),
      Escape: () => {
        if (this._large) this._zoom(false);
        else if (!this._part("sheet").hidden) this._toggleSheet(false);
        else this._emit("viewer-close");
      },
    }[ev.key];
    // Home Assistant has shortcuts of its own on single letters.
    ev.stopPropagation();
    if (action) {
      ev.preventDefault();
      action();
    }
  }
}

const STYLE = `
  :host { --tw-line: rgba(255, 255, 255, 0.25); --tw-chip: rgba(255, 255, 255, 0.08);
    --tw-soft: rgba(255, 255, 255, 0.7); display: flex; flex-direction: column; height: 100%;
    background: #0c0d0c; color: #fff; color-scheme: dark; outline: none; position: relative;
    font-family: var(--ha-font-family-body, Roboto, system-ui, sans-serif); overflow: hidden; }
  header { display: flex; align-items: center; gap: 4px; min-height: calc(56px + var(--tw-top));
    box-sizing: border-box; padding: calc(6px + var(--tw-top)) calc(16px + var(--tw-right)) 6px
      calc(6px + var(--tw-left)); }
  .what { flex: 1; min-width: 0; line-height: 1.3; }
  .title { font-size: 18px; font-weight: 500; }
  .title, .what .soft { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .soft { color: var(--tw-soft); font-size: 14px; white-space: nowrap; }
  .round { width: 44px; height: 44px; border: none; border-radius: 50%; background: none;
    display: flex; align-items: center; justify-content: center; flex: none; padding: 0; }
  .round:hover { background: rgba(255, 255, 255, 0.12); }
  .stage { flex: 1; position: relative; min-height: 0; }
  .pan { position: absolute; inset: 0; display: flex; overflow: hidden; touch-action: pan-y; }
  .pan img { margin: auto; width: 100%; height: 100%; object-fit: contain; cursor: zoom-in;
    user-select: none; -webkit-user-select: none; -webkit-touch-callout: default; }
  .pan img:not([src]) { visibility: hidden; }
  .pan img.preview { filter: blur(6px); }
  .pan.large { overflow: auto; touch-action: pan-x pan-y; }
  .pan.large img { width: max(1280px, 200vw); height: auto; object-fit: fill; cursor: zoom-out;
    flex: none; }
  video { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: contain;
    background: #0c0d0c; }
  .message { position: absolute; inset: 0; display: flex; align-items: center;
    justify-content: center; padding: 24px; text-align: center; color: var(--tw-soft);
    pointer-events: none; }
  .side { position: absolute; top: 50%; margin-top: -22px; background: rgba(0, 0, 0, 0.5); }
  .left { left: 12px; }
  .right { right: 12px; }
  /* Fingers swipe, but not over the controls of a video. */
  @media (pointer: coarse) { :host(:not([playing])) .side { display: none; } }
  .note { min-height: 20px; padding: 6px 16px; text-align: center; font-size: 14px;
    color: var(--tw-soft); }
  footer { display: flex; justify-content: center; gap: 4px; padding: 0 calc(8px + var(--tw-right))
    max(8px, var(--tw-bottom)) calc(8px + var(--tw-left)); }
  /* What can be done is only known with the photo. */
  footer.empty .action:not([data-act="all"]) { visibility: hidden; }
  .action { flex: 1; max-width: 120px; min-width: 0; min-height: 60px; padding: 8px 2px; border: none;
    border-radius: 12px; background: none; font-size: 13px; display: flex; flex-direction: column;
    align-items: center; justify-content: center; gap: 4px; line-height: 1.2; }
  .action:hover:not(:disabled), .action.on { background: rgba(255, 255, 255, 0.12); }
  .sheet { border-top: 1px solid var(--tw-line); background: #191b19; max-height: 45%;
    overflow: auto; padding: 8px calc(16px + var(--tw-right)) max(16px, var(--tw-bottom))
      calc(16px + var(--tw-left)); }
  /* A phone held sideways: over the photo instead of squeezing it. Zoomed in, there
     is only the photo; a video keeps its controls clear. */
  @media (max-height: 500px) {
    .sheet { position: absolute; inset: auto 0 0 0; max-height: 75%; }
    :host(:not([playing])) :is(header, .note, footer) { position: absolute; left: 0; right: 0;
      z-index: 1; }
    :host(:not([playing])) header { top: 0;
      background: linear-gradient(rgba(0, 0, 0, 0.7), transparent); }
    :host(:not([playing])) footer { bottom: 0;
      background: linear-gradient(transparent, rgba(0, 0, 0, 0.7)); }
    :host(:not([playing])) .note { bottom: calc(60px + max(8px, var(--tw-bottom)));
      text-shadow: 0 0 4px #000; }
    :host([zoomed]) :is(header, .note, footer) { display: none; }
    .sheet { z-index: 2; }
  }
  .sheet-head { display: flex; align-items: center; justify-content: space-between; }
  .sheet > div { max-width: 900px; margin: 0 auto; }
`;

if (!customElements.get("trailwatch-viewer")) {
  customElements.define("trailwatch-viewer", TrailwatchViewer);
}
