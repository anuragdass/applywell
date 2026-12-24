"use strict";

// Stopping a navigation raises no event, so a form is freed after this long whatever happened.
const RELEASE_AFTER_MS = 30000;
const forms = document.querySelectorAll("form[data-submit-once]");

function setBusy(form, busy) {
  form.classList.toggle("form--busy", busy);
  form.querySelector("button[type=submit]").ariaDisabled = busy ? "true" : null;
}

for (const form of forms) {
  let release;
  form.addEventListener("submit", (event) => {
    // A second submit would cancel the first, and the cookie in its response would be lost.
    if (form.classList.contains("form--busy")) {
      event.preventDefault();
      return;
    }
    setBusy(form, true);
    clearTimeout(release);
    release = setTimeout(setBusy, RELEASE_AFTER_MS, form, false);
  });
  window.addEventListener("pageshow", () => {
    clearTimeout(release);
    setBusy(form, false);
  });
}
