"use strict";

const liveSources = new Set();

// A browser allows six connections per host, so only a page on screen may hold its stream.
class PausableSource {
  #url;
  #source = null;
  #closed = false;
  #listeners = [];
  onopen = null;
  onerror = null;

  constructor(url) {
    this.#url = url;
    liveSources.add(this);
    if (!document.hidden) {
      this.connect();
    }
  }

  get readyState() {
    if (this.#closed) {
      return EventSource.CLOSED;
    }
    return this.#source ? this.#source.readyState : EventSource.CONNECTING;
  }

  addEventListener(name, listener) {
    this.#listeners.push({ name, listener });
    this.#source?.addEventListener(name, listener);
  }

  removeEventListener(name, listener) {
    this.#listeners = this.#listeners.filter(
      (entry) => entry.name !== name || entry.listener !== listener,
    );
    this.#source?.removeEventListener(name, listener);
  }

  connect() {
    if (this.#source || this.#closed) {
      return;
    }
    const source = new EventSource(this.#url, { withCredentials: true });
    source.onopen = (event) => this.onopen?.(event);
    source.onerror = (event) => {
      if (source.readyState === EventSource.CLOSED) {
        this.close();
      }
      this.onerror?.(event);
    };
    for (const { name, listener } of this.#listeners) {
      source.addEventListener(name, listener);
    }
    this.#source = source;
  }

  suspend() {
    this.#source?.close();
    this.#source = null;
  }

  close() {
    this.suspend();
    this.#closed = true;
    liveSources.delete(this);
  }
}

function followVisibility() {
  for (const source of liveSources) {
    if (document.hidden) {
      source.suspend();
    } else {
      source.connect();
    }
  }
}

function suspendAll() {
  for (const source of liveSources) {
    source.suspend();
  }
}

document.documentElement.classList.add("can-follow");
htmx.createEventSource = (url) => new PausableSource(url);
document.addEventListener("visibilitychange", followVisibility);
window.addEventListener("pageshow", followVisibility);
window.addEventListener("pagehide", suspendAll);
// The server ends the stream on sign-out, which htmx would report as an error.
document.addEventListener("submit", (event) => {
  if (event.target.matches("[data-ends-live-updates]")) {
    suspendAll();
  }
});

let leavingFor = null;

// Two pieces of news can lead to the same page, and going there twice breaks off the first visit.
// A person who presses again wants another try.
document.addEventListener("htmx:beforeOnLoad", (event) => {
  const { requestConfig, xhr } = event.detail;
  const destination = xhr.getResponseHeader("HX-Redirect");
  if (destination && destination === leavingFor && requestConfig.verb === "get") {
    event.preventDefault();
  }
  leavingFor = destination ?? leavingFor;
});
window.addEventListener("pageshow", () => {
  leavingFor = null;
});

const connectionNotice = document.getElementById("connection");

if (connectionNotice) {
  document.body.addEventListener("htmx:sseError", () => {
    connectionNotice.hidden = false;
  });
  document.body.addEventListener("htmx:sseOpen", () => {
    connectionNotice.hidden = true;
  });
}
