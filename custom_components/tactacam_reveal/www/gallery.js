/*
 * The "Trail cameras" page in the sidebar: every archived photo and clip, by
 * day, with filters, a viewer, and downloads of one or many.
 */

import {
  BASE_STYLE,
  PLATFORM,
  THEME,
  dayText,
  download,
  esc,
  fetchFile,
  findEntities,
  icon,
  messageOf,
  plural,
  pretty,
  setText,
  shareOrSave,
  timeText,
} from "./common.js";
import "./viewer.js";

const GROUPS = {
  sightings: "All sightings",
  uncertain: "Needs review",
  falsepositives: "Empty photos",
  unsorted: "Not sorted yet",
  everything: "Everything",
};
const FILTERS = { camera: "", what: "sightings", videos: false, until: "" };
// Entities that show what the integration is doing, and buttons to start more.
const ENTITIES = {
  processing: "photo_processing",
  model: "built_in_model",
  sort: "process_backlog",
  stop: "process_stop",
  older: "fetch_older",
};
// Phones can take this many files into their photo library in one go.
const SHARE_FILES = 30;
const SHARE_BYTES = 150e6;

function megabytes(bytes) {
  return bytes < 1e9 ? `${Math.max(1, Math.round(bytes / 1e6))} MB` : `${(bytes / 1e9).toFixed(1)} GB`;
}

class TrailwatchGallery extends HTMLElement {
  constructor() {
    super();
    this._filter = { ...FILTERS };
    this._items = [];
    this._selected = new Map();
  }

  connectedCallback() {
    this._timer = setInterval(() => this._lookForNew(), 60000);
    this._onVisible = () => document.visibilityState === "visible" && this._lookForNew();
    document.addEventListener("visibilitychange", this._onVisible);
    // The phone's back gesture closes the viewer instead of leaving the page.
    this._onPop = () => this._viewer?.isConnected && this._closeViewer(false);
    window.addEventListener("popstate", this._onPop);
    if (this._root) this._lookForNew();
  }

  disconnectedCallback() {
    clearInterval(this._timer);
    document.removeEventListener("visibilitychange", this._onVisible);
    window.removeEventListener("popstate", this._onPop);
    this._closeViewer(false);
  }

  set hass(hass) {
    if (hass.entities !== this._hass?.entities) this._ids = findEntities(hass, ENTITIES);
    this._hass = hass;
    if (!this._root) {
      this._build();
      this._readAddress();
      this._load();
    }
    if (this._viewer) this._viewer.hass = hass;
    this._part("menu").hidden = !this._narrow && hass.dockedSidebar !== "always_hidden";
    this._showStatus();
  }

  set narrow(value) {
    this._narrow = value;
    if (this._root) this._part("menu").hidden = !value;
  }

  set route(value) {}
  set panel(value) {}

  _part(name) {
    return this._root.querySelector(`[data-part="${name}"]`);
  }

  _build() {
    this._root = this.attachShadow({ mode: "open" });
    const pill = (name, symbol, control) =>
      `<label class="pill" data-part="${name}-pill">${icon(symbol)}
        <span data-part="${name}-text"></span>${control}</label>`;
    this._root.innerHTML = `<style>${BASE_STYLE}${STYLE}</style>
      <div class="bar">
        <button class="round" data-part="menu" aria-label="Menu">${icon("menu")}</button>
        <h1>Trail cameras</h1>
        <button class="text" data-part="select">Select</button>
      </div>
      <div class="bar selecting" data-part="selecting" hidden>
        <button class="round" data-part="cancel" aria-label="Cancel">${icon("close")}</button>
        <h1 data-part="chosen" role="status"></h1>
        <button class="text" data-part="all"></button>
        <button class="text main" data-part="download">${icon("save")}<span>Download</span></button>
      </div>
      <div class="scroll" data-part="scroll">
        <div class="filters">
          ${pill("what", "paw", `<select aria-label="What to show"></select>${icon("down")}`)}
          <button class="pill" data-part="videos" aria-pressed="false">${icon("video")}<span>Videos</span></button>
          ${pill("camera", "camera", `<select aria-label="Camera"></select>${icon("down")}`)}
          ${pill("until", "date", `<input type="date" aria-label="Show from this day back">`)}
          <button class="text" data-part="clear">Clear</button>
        </div>
        <div class="status" data-part="status" role="status" hidden>
          <span data-part="status-text"></span><button class="text" data-part="status-act"></button></div>
        <div class="soft total" data-part="total" role="status"></div>
        <div data-part="days"></div>
        <div class="empty" data-part="empty" hidden></div>
        <div class="soft end" data-part="end"></div>
        <div class="older" data-part="older" hidden><span>There are no older ones in the archive.</span>
          <button class="text">Look for older photos in Reveal</button></div>
      </div>
      <dialog class="ask" data-part="ask"></dialog>`;
    const camera = this._part("camera-pill").querySelector("select");
    const what = this._part("what-pill").querySelector("select");
    const until = this._part("until-pill").querySelector("input");
    camera.addEventListener("change", () => this._set({ camera: camera.value }));
    what.addEventListener("change", () => this._set({ what: what.value }));
    until.addEventListener("change", () => this._set({ until: until.value }));
    until.addEventListener("click", () => until.showPicker?.());
    this._part("videos").addEventListener("click", () => this._set({ videos: !this._filter.videos }));
    this._part("clear").addEventListener("click", () => this._set(FILTERS));
    this._part("menu").addEventListener("click", () =>
      this.dispatchEvent(new CustomEvent("hass-toggle-menu", { bubbles: true, composed: true })),
    );
    this._part("select").addEventListener("click", () => this._select(true));
    this._part("cancel").addEventListener("click", () => this._select(false));
    this._part("all").addEventListener("click", () => this._chooseAll());
    this._part("download").addEventListener("click", () => this._askDownload());
    this._part("days").addEventListener("click", (ev) => this._onTap(ev));
    this._part("status-act").addEventListener("click", () => this._press(this._statusAct));
    this._part("older")
      .querySelector("button")
      .addEventListener("click", () => this._press("older"));
    this._setUpLongPress();
    new IntersectionObserver((entries) => entries[0].isIntersecting && this._more(), {
      root: this._part("scroll"),
      rootMargin: "800px",
    }).observe(this._part("end"));
    this.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape" && this._selecting) this._select(false);
    });
  }

  // ---------------------------------------------------------------- filters

  /** The filter is part of the address, so that going back keeps it. */
  _readAddress() {
    const params = new URLSearchParams(window.location.search);
    for (const key of ["camera", "what", "until"]) {
      if (params.get(key)) this._filter[key] = params.get(key);
    }
    this._filter.videos = params.get("videos") === "1";
  }

  _set(change) {
    this._filter = { ...this._filter, ...change };
    const params = new URLSearchParams();
    for (const [key, value] of Object.entries(this._filter)) {
      if (value !== FILTERS[key]) params.set(key, value === true ? "1" : value);
    }
    const query = params.toString();
    window.history.replaceState(window.history.state, "", `/trailwatch${query ? `?${query}` : ""}`);
    this._part("scroll").scrollTop = 0;
    this._load();
  }

  _query() {
    const { camera, what, videos, until } = this._filter;
    return { camera: camera || null, what, videos, until: until || null };
  }

  _showFilters() {
    const { camera, what, until, videos } = this._filter;
    const { labels, groups, cameras } = this._counts;
    const option = (value, text, count) =>
      `<option value="${esc(value)}">${esc(text)}${count === undefined ? "" : ` (${count})`}</option>`;
    const cameraSelect = this._part("camera-pill").querySelector("select");
    cameraSelect.innerHTML =
      option("", "All cameras") +
      Object.entries(this._titles)
        .concat(
          Object.keys(cameras)
            .filter((key) => !(key in this._titles))
            .map((key) => [key, key.replaceAll("_", " ")]),
        )
        .map(([key, title]) => option(key, title, cameras[key] || 0))
        .join("");
    cameraSelect.value = camera;
    this._part("camera-pill").hidden = cameraSelect.options.length < 3 && !camera;
    setText(this._part("camera-text"), camera ? this._cameraName(camera) : "All cameras");

    const whatSelect = this._part("what-pill").querySelector("select");
    const animals = Object.entries(labels).sort((a, b) => b[1] - a[1]);
    if (!(what in GROUPS) && !(what in labels)) animals.push([what, 0]);
    whatSelect.innerHTML =
      option("sightings", GROUPS.sightings, groups.sightings) +
      `<optgroup label="Animals">${animals.map(([l, n]) => option(l, pretty(l), n)).join("")}</optgroup>
       <optgroup label="Other">${["uncertain", "falsepositives", "unsorted", "everything"]
         .map((group) => option(group, GROUPS[group], groups[group]))
         .join("")}</optgroup>`;
    whatSelect.value = what;
    setText(this._part("what-text"), GROUPS[what] || pretty(what));

    this._part("until-pill").querySelector("input").value = until;
    setText(this._part("until-text"), until ? dayText(this._hass, until, true) : "Any day");
    this._part("videos").setAttribute("aria-pressed", String(videos));
    for (const [name, active] of [
      ["camera-pill", camera],
      ["what-pill", what !== "sightings"],
      ["until-pill", until],
      ["videos", videos],
    ]) {
      this._part(name).classList.toggle("active", Boolean(active));
    }
    this._part("clear").hidden = JSON.stringify(this._filter) === JSON.stringify(FILTERS);
  }

  _cameraName(folder) {
    return this._titles[folder] || folder.replaceAll("_", " ");
  }

  // ----------------------------------------------------------------- status

  /** One line about what is going on, or what could be done. */
  _showStatus() {
    const state = (name) => this._hass.states[this._ids[name]];
    const model = state("model");
    const work = state("processing");
    const found = work?.attributes.older_photos;
    const progress = model?.attributes.download_progress;
    let text = "";
    let act = "";
    let label = "";
    if (model?.state === "failed") {
      text = `The wildlife model does not work yet: ${model.attributes.problem || "unknown problem"}`;
    } else if (["starting", "downloading", "preparing"].includes(model?.state)) {
      const step = { downloading: `downloading, ${progress ?? 0} %`, preparing: "nearly done" };
      text = `The wildlife model is being set up (${step[model.state] || "starting"}). New photos are sorted after that.`;
    } else if (work && !["idle", "unavailable", "unknown"].includes(work.state)) {
      const { processed, total } = work.attributes;
      text = `Sorting photos: ${processed.toLocaleString()} of ${total.toLocaleString()}`;
      [act, label] = ["stop", "Stop"];
    } else if (typeof found === "number") {
      text = `Fetching older photos from Reveal: ${found.toLocaleString()} so far`;
    } else if (this._sortable) {
      text = `${plural(this._sortable, "photo")} ${this._sortable === 1 ? "is" : "are"} not sorted yet.`;
      [act, label] = ["sort", "Sort now"];
    }
    this._part("status").hidden = !text;
    setText(this._part("status-text"), text);
    this._statusAct = act;
    this._part("status-act").hidden = !act || !this._ids[act];
    setText(this._part("status-act"), label);
    this._part("older").hidden = !this._older || Boolean(this._after) || !this._total;
    // Show the result once it is done.
    const busy = Boolean(act === "stop" || typeof found === "number");
    if (this._wasBusy && !busy) this._lookForNew(true);
    this._wasBusy = busy;
  }

  async _press(name) {
    try {
      await this._hass.callService("button", "press", { entity_id: this._ids[name] });
      if (name === "sort") this._sortable = 0;
      if (name === "older") this._older = false;
      this._showStatus();
    } catch (err) {
      setText(this._part("status-text"), messageOf(err));
      this._part("status").hidden = false;
    }
  }

  // ---------------------------------------------------------------- listing

  async _load() {
    const run = (this._run = {});
    this._loading = true;
    try {
      const result = await this._hass.callWS({ type: `${PLATFORM}/gallery`, ...this._query() });
      if (run !== this._run) return;
      this._counts = result.counts;
      this._titles = result.titles;
      this._sortable = result.sortable || 0;
      this._older = result.older || false;
      this._items = [];
      this._part("days").innerHTML = "";
      this._add(result);
      this._showFilters();
      this._showEmpty();
      this._showStatus();
    } catch (err) {
      if (run !== this._run) return;
      this._part("empty").hidden = false;
      this._part("empty").innerHTML = `<p>${esc(messageOf(err))}</p><button class="text">Try again</button>`;
      this._part("empty").querySelector("button").addEventListener("click", () => this._load());
    } finally {
      if (run === this._run) this._loading = false;
    }
  }

  async _more() {
    if (this._loading || !this._after) return;
    const run = this._run;
    this._loading = true;
    try {
      const result = await this._hass.callWS({
        type: `${PLATFORM}/gallery`,
        ...this._query(),
        after: this._after,
      });
      if (run !== this._run) return;
      this._add(result);
      this._viewer?.grow(this._items, this._total);
      this._showStatus();
    } catch {
      setTimeout(() => run === this._run && this._more(), 3000);
      return;
    } finally {
      if (run === this._run) this._loading = false;
    }
    // A tall screen may still not be full.
    if (this._after && this._part("end").getBoundingClientRect().top < window.innerHeight + 800) {
      this._more();
    }
  }

  /** New photos appear by themselves while the page shows the top. */
  async _lookForNew(always = false) {
    if (!this._hass || this._loading || this._selecting || this._viewer) return;
    if (document.visibilityState !== "visible" || this._part("scroll").scrollTop > 200) return;
    try {
      const result = await this._hass.callWS({
        type: `${PLATFORM}/gallery`,
        ...this._query(),
        limit: 1,
      });
      const [newest] = result.items;
      const same = result.total === this._total && newest?.file === this._items[0]?.file;
      if (always || !same) this._load();
    } catch {
      // Next time.
    }
  }

  _add({ items, after, total }) {
    this._after = after;
    this._total = total;
    setText(this._part("end"), after ? "Loading…" : "");
    const { videos } = this._filter;
    setText(this._part("total"), total ? plural(total, videos ? "video" : "photo") : "");
    const days = this._part("days");
    for (const item of items) {
      const index = this._items.push({ ...item, camera_name: this._cameraName(item.camera) }) - 1;
      const day = item.taken?.slice(0, 10) || "";
      let section = days.lastElementChild;
      if (section?.dataset.day !== day) {
        section = document.createElement("section");
        section.dataset.day = day;
        section.innerHTML = `<div class="day"><h2>${esc(dayText(this._hass, item.taken))}</h2>
          <button class="text" data-day>Select day</button></div><div class="grid"></div>`;
        days.append(section);
      }
      section.lastElementChild.append(this._tile(index));
    }
    if (this._selecting) this._showSelection();
  }

  _tile(index) {
    const item = this._items[index];
    const tile = document.createElement("button");
    tile.className = "tile";
    tile.dataset.index = index;
    const several = Object.keys(this._titles).length > 1 && !this._filter.camera;
    const time = timeText(this._hass, item.taken);
    tile.setAttribute(
      "aria-label",
      [item.category, item.camera_name, time, item.video ? "with video" : ""].filter(Boolean).join(", "),
    );
    tile.innerHTML = `<img loading="lazy" decoding="async" alt="" src="${esc(item.thumbnail)}">
      <span class="tick">${icon("check")}</span>
      ${item.video ? `<span class="clip">${icon("play")}</span>` : ""}
      <span class="caption"><b>${esc(item.category)}</b>
        <span>${esc([several ? item.camera_name : "", time].filter(Boolean).join(" · "))}</span></span>`;
    tile.querySelector("img").addEventListener("error", (ev) => ev.target.remove());
    return tile;
  }

  _showEmpty() {
    const empty = this._part("empty");
    empty.hidden = this._total > 0;
    if (this._total) return;
    const everything = this._counts.groups.everything;
    const filtered = !this._part("clear").hidden;
    empty.innerHTML = `${icon("paw")}<p>${
      filtered
        ? "Nothing matches these filters."
        : everything
          ? "No sightings yet. Photos without an animal, or not sorted yet, are under “All sightings”."
          : "No photos yet. New ones appear here by themselves."
    }</p>${filtered || everything ? `<button class="text">Show everything</button>` : ""}`;
    empty
      .querySelector("button")
      ?.addEventListener("click", () => this._set({ ...FILTERS, what: "everything" }));
  }

  // ----------------------------------------------------------------- viewer

  _onTap(ev) {
    if (this._pressed) return; // The end of a long press.
    const day = ev.target.closest("[data-day]");
    if (day?.tagName === "BUTTON") {
      const tiles = [...day.closest("section").querySelectorAll(".tile")];
      const on = tiles.some((tile) => !this._selected.has(tile.dataset.index));
      if (!this._selecting) this._select(true);
      tiles.forEach((tile) => this._choose(tile, on));
      this._showSelection();
      return;
    }
    const tile = ev.target.closest(".tile");
    if (!tile) return;
    if (this._selecting) {
      this._choose(tile);
      this._showSelection();
    } else {
      this._openViewer(Number(tile.dataset.index));
    }
  }

  _openViewer(index) {
    this._viewer = document.createElement("trailwatch-viewer");
    this._viewer.addEventListener("viewer-close", () => this._closeViewer(true));
    this._viewer.addEventListener("viewer-shown", ({ detail }) => {
      // Load the next page in time, and show the same place when it is closed.
      if (detail.index > this._items.length - 5) this._more();
      this._tileAt(detail.index)?.scrollIntoView({ block: "nearest" });
      this._lastIndex = detail.index;
    });
    this._viewer.addEventListener("viewer-moved", ({ detail }) => {
      const caption = this._tileAt(detail.index)?.querySelector(".caption b");
      if (caption) setText(caption, detail.category);
      this._stale = true;
    });
    this._viewer.hass = this._hass;
    this._root.append(this._viewer);
    window.history.pushState({ trailwatch: true }, "");
    this._viewer.show(this._items, index, this._total);
    this._viewer.focus();
  }

  _closeViewer(goBack) {
    if (!this._viewer) return;
    this._viewer.remove();
    this._viewer = null;
    if (goBack && window.history.state?.trailwatch) window.history.back();
    this._tileAt(this._lastIndex)?.focus({ preventScroll: true });
    if (this._stale) {
      this._stale = false;
      if (this._part("scroll").scrollTop < 200) this._load();
    }
  }

  _tileAt(index) {
    return this._root.querySelector(`.tile[data-index="${index}"]`);
  }

  // -------------------------------------------------------------- selecting

  _setUpLongPress() {
    const days = this._part("days");
    let timer;
    const stop = () => clearTimeout(timer);
    days.addEventListener("pointerdown", (ev) => {
      const tile = ev.target.closest(".tile");
      this._pressed = false;
      if (!tile || ev.pointerType === "mouse" || this._selecting) return;
      timer = setTimeout(() => {
        this._pressed = true;
        navigator.vibrate?.(10);
        this._select(true);
        this._choose(tile, true);
        this._showSelection();
      }, 450);
    });
    for (const name of ["pointerup", "pointercancel", "pointermove", "scroll"]) {
      days.addEventListener(name, stop, { passive: true });
    }
    days.addEventListener("contextmenu", (ev) => this._selecting && ev.preventDefault());
    // The click that follows a long press comes before this.
    days.addEventListener("pointerup", () => setTimeout(() => (this._pressed = false), 50));
  }

  _select(on) {
    this._selecting = on;
    this._everything = false;
    this._selected.clear();
    this._root.querySelectorAll(".tile.chosen").forEach((tile) => tile.classList.remove("chosen"));
    this.toggleAttribute("selecting", on);
    this._part("selecting").hidden = !on;
    this._showSelection();
  }

  _choose(tile, on = !this._selected.has(tile.dataset.index)) {
    const item = this._items[tile.dataset.index];
    if (on) this._selected.set(tile.dataset.index, [item.camera, item.file]);
    else this._selected.delete(tile.dataset.index);
    this._everything = false;
    tile.classList.toggle("chosen", on);
    tile.setAttribute("aria-pressed", String(on));
  }

  /** Everything the filter shows, also what is not loaded yet. */
  _chooseAll() {
    const on = !this._everything;
    this._root.querySelectorAll(".tile").forEach((tile) => this._choose(tile, on));
    this._everything = on;
    this._showSelection();
  }

  _showSelection() {
    if (this._everything) {
      // Tiles that were loaded since belong to it as well.
      this._root.querySelectorAll(".tile:not(.chosen)").forEach((tile) => this._choose(tile, true));
      this._everything = true;
    }
    const count = this._everything ? this._total : this._selected.size;
    setText(this._part("chosen"), count ? `${count.toLocaleString()} selected` : "Select photos");
    setText(this._part("all"), this._everything ? "None" : "All");
    this._part("download").disabled = !count;
  }

  // ------------------------------------------------------------ downloading

  async _askDownload() {
    const what = this._everything
      ? { filter: this._query() }
      : { items: [...this._selected.values()] };
    const ask = this._part("ask");
    let count;
    try {
      count = await this._hass.callWS({ type: `${PLATFORM}/download`, ...what, dry_run: true });
    } catch (err) {
      ask.innerHTML = `<p>${esc(messageOf(err))}</p><div class="answers"><button class="text">Close</button></div>`;
      ask.querySelector("button").addEventListener("click", () => ask.close());
      ask.showModal();
      return;
    }
    const { photos, videos } = count;
    const choices = [];
    if (photos && videos) choices.push(["both", "Photos and videos", true, true]);
    if (photos) choices.push(["photos", plural(photos, "photo"), true, false]);
    if (videos) choices.push(["videos", plural(videos, "video"), false, true]);
    ask.innerHTML = `<h2>Download</h2>
      <p class="soft">${esc([photos && plural(photos, "photo"), videos && plural(videos, "video")].filter(Boolean).join(" and "))},
        about ${megabytes(count.bytes)}. Several files arrive as one zip file.</p>
      <div class="choices">${choices
        .map(([key, text], i) => `<button class="${i ? "" : "main"}" data-key="${key}">${esc(text)}</button>`)
        .join("")}</div>
      <p class="soft" role="status"></p>
      <div class="answers"><button class="text" data-key="">Cancel</button></div>`;
    ask.querySelectorAll("button").forEach((button) => {
      button.addEventListener("click", async () => {
        const choice = choices.find(([key]) => key === button.dataset.key);
        if (!choice) {
          ask.close();
          return;
        }
        ask.querySelectorAll(".choices button").forEach((b) => (b.disabled = true));
        const status = ask.querySelector("[role=status]");
        setText(status, "Preparing…");
        try {
          await this._download(what, choice[2], choice[3]);
          ask.close();
          this._select(false);
        } catch (err) {
          setText(status, messageOf(err));
          ask.querySelectorAll(".choices button").forEach((b) => (b.disabled = false));
        }
      });
    });
    ask.showModal();
  }

  async _download(what, photos, videos) {
    const result = await this._hass.callWS({
      type: `${PLATFORM}/download`,
      ...what,
      photos,
      videos,
    });
    const files = result.photos + result.videos;
    if (what.items && files <= SHARE_FILES && result.bytes <= SHARE_BYTES && this._canShareFiles()) {
      // Straight into the phone's photo library instead of a zip file.
      await shareOrSave(await this._fetchAll(what.items, photos, videos), "Trail cameras");
      return;
    }
    if (files === 1) {
      await shareOrSave(await this._fetchAll(what.items, photos, videos), "Trail cameras");
      return;
    }
    download(result.url, result.name);
  }

  _canShareFiles() {
    const probe = new File(["x"], "x.jpg", { type: "image/jpeg" });
    return matchMedia("(pointer: coarse)").matches && navigator.canShare?.({ files: [probe] });
  }

  async _fetchAll(items, photos, videos) {
    const files = [];
    for (const [camera, file] of items) {
      const photo = await this._hass.callWS({ type: `${PLATFORM}/photo`, camera, file });
      if (photos && photo.photo_url) {
        files.push(await fetchFile(photo.photo_url, `${photo.download_name}.jpg`));
      }
      if (videos && photo.video_url) {
        files.push(await fetchFile(photo.video_url, `${photo.download_name}.mp4`));
      }
    }
    return files;
  }
}

const STYLE = `
  :host { ${THEME} display: flex; flex-direction: column; height: 100vh; height: 100dvh;
    background: var(--primary-background-color); color: var(--primary-text-color);
    font-family: var(--ha-font-family-body, Roboto, system-ui, sans-serif); position: relative; }
  h1, h2, p { margin: 0; font-weight: 500; }
  .soft { color: var(--tw-soft); font-weight: 400; }
  .bar { display: flex; align-items: center; gap: 8px; height: var(--header-height, 56px);
    padding: 0 12px; box-sizing: border-box; flex: none;
    background: var(--app-header-background-color, var(--primary-color));
    color: var(--app-header-text-color, var(--text-primary-color, #fff));
    border-bottom: var(--app-header-border-bottom, none); }
  .bar h1 { flex: 1; font-size: 20px; font-weight: 400; padding-left: 4px; white-space: nowrap;
    overflow: hidden; text-overflow: ellipsis; }
  :host([selecting]) .bar:not(.selecting) { display: none; }
  .round { width: 44px; height: 44px; border: none; border-radius: 50%; background: none;
    display: flex; align-items: center; justify-content: center; flex: none; padding: 0; }
  .text { border: none; background: none; min-height: 40px; padding: 0 12px; border-radius: 20px;
    color: var(--primary-color); font-weight: 500; display: inline-flex; align-items: center;
    gap: 6px; }
  .bar .text { color: inherit; }
  .bar .text.main { background: var(--primary-color); color: var(--text-primary-color, #fff); }
  .text:hover { background: rgba(127, 127, 127, 0.15); }
  .scroll { flex: 1; overflow-y: auto; padding: 0 16px max(24px, env(safe-area-inset-bottom)); }
  .filters { display: flex; flex-wrap: wrap; gap: 8px; padding: 16px 0 8px; max-width: 1600px;
    margin: 0 auto; }
  .pill { position: relative; display: inline-flex; align-items: center; gap: 6px; height: 40px;
    padding: 0 12px; border-radius: 20px; border: 1px solid var(--tw-line);
    background: var(--tw-chip); font-weight: 500; box-sizing: border-box; cursor: pointer; }
  .pill > svg { width: 20px; height: 20px; opacity: 0.8; }
  .pill select, .pill input { position: absolute; inset: 0; width: 100%; height: 100%; opacity: 0;
    cursor: pointer; font-size: 16px; }
  /* The whole field opens the calendar, not only its small symbol. */
  .pill input::-webkit-calendar-picker-indicator { position: absolute; inset: 0; width: 100%;
    height: 100%; }
  .pill:hover { border-color: var(--primary-color); }
  .pill:focus-within { outline: 2px solid var(--primary-color); outline-offset: 2px; }
  .pill.active { border-color: var(--primary-color); color: var(--primary-color);
    background: color-mix(in srgb, var(--primary-color) 12%, var(--tw-chip)); }
  .total, .status, .older, section, .empty { max-width: 1600px; margin: 0 auto; }
  .status { display: flex; align-items: center; gap: 8px; min-height: 48px; margin-bottom: 8px;
    padding: 0 4px 0 16px; border-radius: 12px; background: var(--tw-chip);
    border: 1px solid var(--tw-line); box-sizing: border-box; line-height: 1.35; }
  .status span { flex: 1; padding: 8px 0; }
  .status .text { flex: none; }
  .end { text-align: center; padding: 16px 0; min-height: 20px; }
  .older { text-align: center; color: var(--tw-soft); padding: 0 16px 16px; }
  .older span { display: block; margin-bottom: 4px; }
  .total { font-size: 14px; min-height: 20px; }
  .day { position: sticky; top: 0; z-index: 2; display: flex; align-items: center; gap: 8px;
    background: var(--primary-background-color); padding: 12px 0 8px; min-height: 40px; }
  .day h2 { font-size: 16px; flex: 1; }
  .day .text { opacity: 0; font-size: 14px; }
  :host([selecting]) .day .text, .day:hover .text, .day .text:focus-visible { opacity: 1; }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(240px, 1fr)); gap: 8px; }
  .tile { position: relative; aspect-ratio: 16 / 9; border: none; padding: 0; overflow: hidden;
    border-radius: 12px; background: var(--secondary-background-color); text-align: left;
    user-select: none; -webkit-user-select: none; -webkit-touch-callout: none; }
  .tile img { width: 100%; height: 100%; object-fit: cover; display: block;
    transition: transform 0.2s; }
  .tile:hover img { transform: scale(1.03); }
  .caption { position: absolute; inset: auto 0 0 0; padding: 24px 10px 8px; color: #fff;
    background: linear-gradient(transparent, rgba(0, 0, 0, 0.75)); font-size: 13px;
    line-height: 1.3; display: flex; justify-content: space-between; align-items: baseline;
    gap: 8px; }
  .caption b { font-size: 14px; font-weight: 500; }
  .caption > * { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .caption span { flex: none; max-width: 65%; }
  .clip { position: absolute; right: 8px; top: 8px; width: 28px; height: 28px; border-radius: 50%;
    background: rgba(0, 0, 0, 0.6); color: #fff; display: flex; align-items: center;
    justify-content: center; }
  .clip svg { width: 18px; height: 18px; }
  .tick { position: absolute; left: 8px; top: 8px; width: 26px; height: 26px; border-radius: 50%;
    border: 2px solid #fff; box-sizing: border-box; background: rgba(0, 0, 0, 0.35); color: #fff;
    display: none; align-items: center; justify-content: center; }
  .tick svg { width: 16px; height: 16px; visibility: hidden; }
  :host([selecting]) .tick { display: flex; }
  .tile.chosen { outline: 3px solid var(--primary-color); outline-offset: -3px; }
  .tile.chosen img { opacity: 0.75; }
  .tile.chosen .tick { background: var(--primary-color); }
  .tile.chosen .tick svg { visibility: visible; }
  .empty { text-align: center; padding: 15vh 24px; color: var(--tw-soft); }
  .empty svg { width: 56px; height: 56px; margin: 0 auto 16px; opacity: 0.4; }
  .empty p { font-weight: 400; margin-bottom: 12px; }
  trailwatch-viewer { position: fixed; inset: 0; z-index: 10; height: auto; }
  .ask { border: none; border-radius: 24px; padding: 24px; width: min(400px, calc(100vw - 32px));
    box-sizing: border-box; background: var(--card-background-color, #fff);
    color: var(--primary-text-color); }
  .ask::backdrop { background: rgba(0, 0, 0, 0.5); }
  .ask h2 { font-size: 20px; margin-bottom: 8px; }
  .choices { display: grid; gap: 8px; margin: 16px 0; }
  .choices button { min-height: 48px; border-radius: 24px; border: 1px solid var(--tw-line);
    background: none; font-weight: 500; }
  .choices .main { background: var(--primary-color); border-color: var(--primary-color);
    color: var(--text-primary-color, #fff); }
  .answers { display: flex; justify-content: flex-end; }
  @media (max-width: 600px) {
    .scroll { padding: 0 8px max(24px, env(safe-area-inset-bottom)); }
    .filters { gap: 6px; padding: 12px 0 8px; }
    .pill { padding: 0 10px; gap: 5px; }
    /* All filters fit in one row; a filter in use says what it is set to. */
    [data-part="camera-pill"]:not(.active) span, [data-part="until-pill"]:not(.active) span {
      display: none; }
    .total, .day { padding-left: 4px; padding-right: 4px; }
    .grid { grid-template-columns: repeat(2, 1fr); gap: 4px; }
    .tile { border-radius: 8px; }
    .caption { flex-direction: column; gap: 0; padding: 20px 8px 6px; font-size: 12px; }
    .caption span { max-width: 100%; }
  }
`;

if (!customElements.get("trailwatch-gallery")) {
  customElements.define("trailwatch-gallery", TrailwatchGallery);
}
