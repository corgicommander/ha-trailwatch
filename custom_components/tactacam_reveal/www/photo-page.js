/*
 * The page that phone alerts open: /tactacam-photo?camera=<folder>&file=<name>.
 * Registered by the integration as a panel without a sidebar entry.
 */

import "./viewer.js";

function navigate(path) {
  window.history.replaceState(null, "", path);
  window.dispatchEvent(new CustomEvent("location-changed", { detail: { replace: true } }));
}

class TactacamPhotoPanel extends HTMLElement {
  connectedCallback() {
    this._onLocation = () => this._checkLocation();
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
      // The Companion app already keeps the page below the status bar.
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
  _checkLocation() {
    const { pathname, search: query } = window.location;
    if (!this._hass || query === this._query || pathname !== "/tactacam-photo") return;
    this._query = query;
    const params = new URLSearchParams(query);
    this._viewer.show([{ camera: params.get("camera") || "", file: params.get("file") || "" }]);
  }

  _close() {
    if (window.history.length > 1) window.history.back();
    else navigate("/");
  }
}

if (!customElements.get("tactacam-photo-panel")) {
  customElements.define("tactacam-photo-panel", TactacamPhotoPanel);
}
