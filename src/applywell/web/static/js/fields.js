"use strict";

const REVEAL_STATES = {
  shown: { type: "text", verb: "Hide", said: "The password is shown." },
  hidden: { type: "password", verb: "Show", said: "The password is hidden." },
};
let mouseHeld = false;
let afterRelease = [];

function setRevealed(button, { type, verb }) {
  document.getElementById(button.getAttribute("aria-controls")).type = type;
  button.querySelector(".button__content span").textContent = verb;
  button.ariaLabel = `${verb} ${button.dataset.reveal}`;
}

function toggleRevealed(button) {
  const input = document.getElementById(button.getAttribute("aria-controls"));
  const state = input.type === "password" ? REVEAL_STATES.shown : REVEAL_STATES.hidden;
  setRevealed(button, state);
  document.getElementById("announcer").replaceChildren(state.said);
}

function errorOf(field) {
  return field.querySelector(".field__error");
}

function withdrawError(field, error = errorOf(field)) {
  if (!error?.isConnected) {
    return;
  }
  for (const item of [field, ...field.querySelectorAll("[aria-describedby], [aria-invalid]")]) {
    const notes = item.getAttribute("aria-describedby")?.split(" ") ?? [];
    const kept = notes.filter((id) => id !== error.id).join(" ");
    item.removeAttribute("aria-invalid");
    if (kept) {
      item.setAttribute("aria-describedby", kept);
    } else {
      item.removeAttribute("aria-describedby");
    }
  }
  error.remove();
  markChanged(field.querySelector("input, select, textarea").id);
}

function markChanged(id) {
  const items = [...document.querySelectorAll(".summary li")];
  const item = items.find((entry) => entry.querySelector("a").hash === `#${id}`);
  if (!item) {
    return;
  }
  item.classList.add("summary__changed");
  item.querySelector("[hidden]").hidden = false;
  const left = items.filter((entry) => !entry.matches(".summary__changed")).length;
  const summary = item.closest(".summary");
  const title = summary.querySelector(".notice__title");
  title.textContent = left
    ? `${left} ${left === 1 ? "thing" : "things"} left to correct`
    : title.dataset.allChanged;
  summary.classList.toggle("notice--danger", left > 0);
}

// A change elsewhere does not fill in an empty field, so its message then stays.
function judgedWith(control) {
  const partners = document.querySelectorAll(`[data-checked-with="${CSS.escape(control.name)}"]`);
  return [...partners].filter((partner) => !partner.validity.valueMissing);
}

// Taking a message away moves what is below it, which must not happen under a pressed mouse.
function onceReleased(action) {
  if (mouseHeld) {
    afterRelease.push(action);
  } else {
    action();
  }
}

function releaseMouse() {
  mouseHeld = false;
  afterRelease.forEach((action) => setTimeout(action));
  afterRelease = [];
}

// Only the server can say that a value is right, so a changed field is no longer called wrong.
function onChanged(event) {
  const changed = [event.target, ...judgedWith(event.target)];
  const fields = changed.map((control) => control.closest(".field")).filter(Boolean);
  const stale = fields.map((field) => [field, errorOf(field)]);
  onceReleased(() => stale.forEach(([field, error]) => withdrawError(field, error)));
}

document.documentElement.classList.add("can-reveal");
document.addEventListener("change", onChanged);
document.addEventListener("fill", onChanged);
document.addEventListener("mousedown", () => (mouseHeld = true), true);
// A drag, or a release in another window, ends without a mouseup.
for (const ending of ["mouseup", "dragend", "pointercancel"]) {
  document.addEventListener(ending, releaseMouse, true);
}
window.addEventListener("blur", releaseMouse);

document.addEventListener("click", (event) => {
  const button = event.target.closest("[data-reveal]");
  if (button) {
    toggleRevealed(button);
  }
  const link = event.target.closest(".summary a");
  if (link) {
    event.preventDefault();
    const control = document.querySelector(link.hash);
    control.focus({ preventScroll: true, focusVisible: true });
    control.closest(".field").scrollIntoView();
  }
});

// A browser only offers to save a password from a password field.
document.addEventListener("submit", (event) => {
  for (const button of event.target.querySelectorAll("[data-reveal]")) {
    setRevealed(button, REVEAL_STATES.hidden);
  }
});
