/*
 * The page that phone alerts open: /tactacam-photo?camera=<folder>&file=<name>.
 * Registered by the integration as a panel without a sidebar entry.
 */

import "./viewer.js";

function navigate(path) {
  window.history.replaceState(null, "", path);
  window.dispatchEvent(new CustomEvent("location-changed", { detail: { replace: true } }));
}

/**
 * How many alerts were opened in a row, which are the pages that Close has to leave.
 * The app may open each one as a new document, so this is kept outside of it.
 */
function countAlerts(query, back) {
  const { length } = window.history;
  const last = JSON.parse(window.sessionStorage.getItem("trailwatch-alerts")) || {};
  let count = 1;
  if (back) count = Math.max((last.count || 1) - 1, 1);
  else if (last.length === length && last.query === query) count = last.count; // Reloaded.
  else if (last.length === length - 1) count = last.count + 1;
  window.sessionStorage.setItem("trailwatch-alerts", JSON.stringify({ length, query, count }));
  return count;
}

class TactacamPhotoPanel extends HTMLElement {
  connectedCallback() {
    this._onLocation = (ev) => this._checkLocation(ev);
    window.addEventListener("location-changed", this._onLocation);
    window.addEventListener("popstate", this._onLocation);
  }

  disconnectedCallback() {
    window.removeEventListener("location-changed", this._onLocation);
    window.removeEventListener("popstate", this._onLocation);
  }

  set hass(hass) {
    this._hass = hass;
    if (!this._viewer) {
      const root = this.attachShadow({ mode: "open" });
      root.innerHTML = `<style>:host { display: block; height: 100vh; height: 100dvh; }</style>
        <trailwatch-viewer page></trailwatch-viewer>`;
      this._viewer = root.querySelector("trailwatch-viewer");
      this._viewer.addEventListener("viewer-close", () => this._close());
      this._viewer.addEventListener("viewer-all", () => navigate("/trailwatch"));
    }
    this._viewer.hass = hass;
    this._checkLocation();
  }

  set narrow(value) {}
  set route(value) {}
  set panel(value) {}

  /** Another alert can be opened while this page is still there. */
  _checkLocation(ev) {
    const { pathname, search: query } = window.location;
    if (!this._hass || query === this._query || pathname !== "/tactacam-photo") return;
    this._opened = countAlerts(query, ev?.type === "popstate");
    this._query = query;
    const params = new URLSearchParams(query);
    this._viewer.show([{ camera: params.get("camera") || "", file: params.get("file") || "" }]);
  }

  _close() {
    if (window.history.length > this._opened) window.history.go(-this._opened);
    else navigate("/");
  }
}

if (!customElements.get("tactacam-photo-panel")) {
  customElements.define("tactacam-photo-panel", TactacamPhotoPanel);
}
