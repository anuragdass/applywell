"use strict";

// Stopping a navigation raises no event, so a form is freed after this long whatever happened.
const RELEASE_AFTER_MS = 30000;
const COPIED_SHOWN_MS = 4000;
// Longer than a double press, which systems allow 500 ms, and shorter than reading what changed.
const QUIET_AFTER_SWAP_MS = 700;
const HTMX_ACTION = /^hx-(get|post|put|patch|delete)$/;
const announcer = document.getElementById("announcer");
// A live refresh can replace a form while its request is open, so requests are kept by name.
const openRequests = new Map();
// By id, so that a live refresh that draws a form again does not end its quiet moment.
const quietUntil = new Map();
let formsBeforeSwap = new Set();
let copied = { id: null, state: null, timer: null };
let areaWithFocus = null;
let nextPageNotice = null;

function announce(message) {
  announcer.replaceChildren(message);
}

function keyOf(form) {
  const action = form.getAttributeNames().find((name) => HTMX_ACTION.test(name)) ?? "action";
  const id = form.getAttribute("id");
  return id ? `${id} ${form.getAttribute(action)}` : form;
}

function submitButtons(form) {
  return [...form.elements].filter((control) => control.matches("button[type=submit]"));
}

function busyLabel(button) {
  return button.querySelector(".button__busy")?.textContent.trim();
}

function findPressed(buttons, request) {
  return buttons.includes(request?.button)
    ? request.button
    : buttons.find((button) => busyLabel(button) === request?.label);
}

function showRequest(form) {
  const request = openRequests.get(keyOf(form));
  const buttons = submitButtons(form).filter((button) => !button.disabled);
  const pressed = request && findPressed(buttons, request);
  for (const button of buttons) {
    button.ariaDisabled = request ? "true" : null;
    button.classList.toggle("button--busy", button === pressed);
  }
}

function showRequests(key) {
  [...document.forms].filter((form) => keyOf(form) === key).forEach(showRequest);
}

function startRequest(form, submitter, release = null) {
  const button = submitter ?? submitButtons(form)[0];
  const label = button && busyLabel(button);
  // Reloading, as it says to, would now break off this request.
  nextPageNotice?.remove();
  openRequests.set(keyOf(form), { button, label, release });
  showRequest(form);
  if (label) {
    announce(label);
  }
}

function endRequest(key) {
  clearTimeout(openRequests.get(key)?.release);
  openRequests.delete(key);
  showRequests(key);
}

function isBusy(form) {
  return openRequests.has(keyOf(form)) || form.querySelector(".button--busy") !== null;
}

function isUnavailable(form, submitter) {
  return !submitter && Boolean(submitButtons(form)[0]?.disabled);
}

function isSubmission(requestConfig) {
  return requestConfig.triggeringEvent?.type === "submit";
}

function sendsFile(form) {
  return form.enctype === "multipart/form-data";
}

function formIds() {
  return new Set([...document.forms].map((form) => form.getAttribute("id")));
}

// A button that a swap has just put here must not take the press meant for the one before it.
function quietNewForms(area, answersPress) {
  const forms = area.matches("form") ? [area] : area.querySelectorAll("form");
  for (const form of forms) {
    const id = form.getAttribute("id");
    if (answersPress || !formsBeforeSwap.has(id)) {
      quietUntil.set(id, performance.now() + QUIET_AFTER_SWAP_MS);
    }
  }
}

function isQuiet(form, event) {
  return event.timeStamp < quietUntil.get(form.getAttribute("id"));
}

function showNotice(id) {
  const notice = document.getElementById(id).content.firstElementChild.cloneNode(true);
  document.getElementById("notices").replaceChildren(notice);
  return notice;
}

function showNoAnswer() {
  showNotice("no-answer");
}

// A page that is asked for and never opens raises no event either.
function waitForNextPage(form) {
  const key = keyOf(form);
  openRequests.get(key).release = setTimeout(() => {
    endRequest(key);
    if (openRequests.size === 0) {
      nextPageNotice = showNotice("no-next-page");
    }
    form.dispatchEvent(new CustomEvent("release"));
  }, RELEASE_AFTER_MS);
}

function showCopyState() {
  for (const command of document.querySelectorAll(".command")) {
    const state = command.id === copied.id ? copied.state : null;
    command.querySelector("[data-copy]").classList.toggle("button--done", state === "copied");
    command.querySelector(".command__hint").hidden = state !== "failed";
  }
}

function setCopyState(id, state) {
  clearTimeout(copied.timer);
  const timer =
    state === "copied" ? setTimeout(setCopyState, COPIED_SHOWN_MS, null, null) : null;
  copied = { id, state, timer };
  showCopyState();
}

async function copyCommand(button) {
  const command = button.closest(".command");
  const done = button.querySelector(".button__done").textContent.trim();
  const hint = command.querySelector(".command__hint").textContent.trim();
  try {
    await navigator.clipboard.writeText(button.dataset.copy);
    setCopyState(command.id, "copied");
    announce(done);
  } catch {
    setCopyState(command.id, "failed");
    announce(hint);
  }
}

function restoreStates() {
  [...openRequests.keys()].forEach(showRequests);
  showCopyState();
}

function stop(event) {
  event.preventDefault();
  event.stopImmediatePropagation();
}

document.documentElement.classList.toggle("can-copy", Boolean(navigator.clipboard));

document.addEventListener(
  "click",
  (event) => {
    if (event.target.closest(".button[aria-disabled=true]")) {
      stop(event);
    }
  },
  true,
);

// A second submit would cancel the first, and the cookie in its response would be lost.
document.addEventListener(
  "submit",
  (event) => {
    const { target, submitter } = event;
    if (isBusy(target) || isUnavailable(target, submitter) || isQuiet(target, event)) {
      stop(event);
    }
  },
  true,
);

// Refusing the press itself leaves the focus where it was.
document.addEventListener(
  "mousedown",
  (event) => {
    const form = event.target.closest("button[type=submit]")?.form;
    if (form && isQuiet(form, event)) {
      event.preventDefault();
    }
  },
  true,
);

// A key held down presses the button again and again, also the one that takes its place.
document.addEventListener(
  "keydown",
  (event) => {
    if (event.key === "Enter" && event.repeat && event.target.closest("button[type=submit]")) {
      event.preventDefault();
    }
  },
  true,
);

document.addEventListener("click", (event) => {
  const button = event.target.closest("[data-copy]");
  if (button) {
    copyCommand(button);
  }
});

document.addEventListener("submit", (event) => {
  if (event.defaultPrevented) {
    return;
  }
  // A file can take longer than that to send, and a second press would start it again.
  const release = sendsFile(event.target)
    ? null
    : setTimeout(endRequest, RELEASE_AFTER_MS, keyOf(event.target));
  startRequest(event.target, event.submitter, release);
});

window.addEventListener("pageshow", (event) => {
  if (event.persisted) {
    [...openRequests.keys()].forEach(endRequest);
  }
});

document.addEventListener("htmx:beforeRequest", (event) => {
  const { elt, requestConfig, xhr } = event.detail;
  if (isSubmission(requestConfig)) {
    const key = keyOf(elt);
    // htmx reports on the form that sent the request, which a live refresh may have removed.
    // A file that did not arrive is reported at its field.
    if (!sendsFile(elt)) {
      xhr.addEventListener("timeout", showNoAnswer);
      xhr.addEventListener("error", showNoAnswer);
    }
    xhr.addEventListener("loadend", () => {
      if (xhr.getResponseHeader("HX-Redirect")) {
        waitForNextPage(elt);
      } else {
        endRequest(key);
      }
    });
    startRequest(elt, requestConfig.triggeringEvent.submitter);
  }
});

document.addEventListener("htmx:beforeSwap", (event) => {
  const { target } = event.detail;
  formsBeforeSwap = formIds();
  areaWithFocus = target.contains(document.activeElement) ? target : null;
});

document.addEventListener("htmx:afterSwap", (event) => {
  quietNewForms(event.target, isSubmission(event.detail.requestConfig));
  if (document.activeElement === document.body) {
    areaWithFocus?.querySelector(".status__label")?.focus();
  }
  areaWithFocus = null;
  restoreStates();
});

// Settling gives a replaced button the classes it was sent with.
document.addEventListener("htmx:afterSettle", restoreStates);
