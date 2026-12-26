"use strict";

function shownResume() {
  const status = document.querySelector("[data-announce]");
  const file = document.querySelector("[data-resume-id]");
  return {
    id: file?.dataset.resumeId ?? "",
    name: file?.querySelector("bdi").textContent ?? "",
    said: status ? status.dataset.announce || status.textContent.trim() : "",
  };
}

// The same answer comes again after a reconnection, and is not read out a second time.
function announceResumeNews() {
  const now = shownResume();
  if (now.id !== lastResume.id || now.said !== lastResume.said) {
    const replaced = now.id && lastResume.id && now.id !== lastResume.id;
    lastResume = now;
    announce(replaced ? `${now.name}. ${now.said}` : now.said);
  }
}

// The form is never replaced, so its words follow what is stored here.
function nameSendForm() {
  const words = document.getElementById("resume-shown").dataset;
  const form = document.getElementById("resume-form");
  if (form.querySelector(".file.on-accent, .button--busy")) {
    return;
  }
  const button = form.querySelector("button[type=submit]");
  form.querySelector(".field__label").textContent = words.label;
  button.querySelector(".button__content span").textContent = words.button;
  for (const variant of ["primary", "secondary"]) {
    button.classList.toggle(`button--${variant}`, variant === words.variant);
  }
}

function keepFocus() {
  if (focusWasOnResume && document.activeElement === document.body) {
    const heading = document.getElementById("stored-resume-heading");
    (heading ?? document.querySelector("#resume:enabled, #resume-file")).focus();
  }
}

let lastResume = shownResume();
let focusWasOnResume = false;

document.documentElement.classList.add("can-follow");

document.addEventListener("htmx:beforeSwap", () => {
  focusWasOnResume = Boolean(document.activeElement.closest("#stored-resume, #resume-skip"));
});

document.addEventListener("htmx:afterSwap", () => {
  keepFocus();
  nameSendForm();
  announceResumeNews();
});

// A send that fails leaves the form in place, which stops being busy only once it has said why.
new MutationObserver(nameSendForm).observe(document.getElementById("resume-form").parentElement, {
  subtree: true,
  attributeFilter: ["class"],
});

// The confirmation is about the file on screen when it is opened, not one that comes later.
document.addEventListener(
  "toggle",
  ({ target }) => {
    const form = target.open && target.querySelector("#resume-remove-form");
    if (form) {
      const { id, name } = shownResume();
      form.elements.resume_id.value = id;
      form.querySelector("[data-remove-name]").textContent = name;
    }
  },
  true,
);
