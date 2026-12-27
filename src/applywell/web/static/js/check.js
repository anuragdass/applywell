"use strict";

// A swap can take away what had the focus. It then goes where the answer says, without scrolling.
const area = document.getElementById("check-area");
let focusBefore = null;

document.addEventListener("htmx:beforeSwap", (event) => {
  if (!event.detail.shouldSwap) {
    return;
  }
  // An answer can arrive before the one that took the focus away has settled.
  const beingMoved = focusBefore?.isConnected === false && document.activeElement === document.body;
  if (!beingMoved) {
    focusBefore = area.contains(document.activeElement) ? document.activeElement : null;
  }
  for (const element of area.querySelectorAll("[data-focus]")) {
    element.removeAttribute("data-focus");
  }
});

document.addEventListener("htmx:afterSettle", () => {
  if (focusBefore && document.activeElement === document.body) {
    const place =
      document.getElementById(focusBefore.id) ??
      area.querySelector("[data-focus]") ??
      document.getElementById("check-summary-heading") ??
      document.getElementById("check-empty");
    place?.focus({ preventScroll: true });
  }
  focusBefore = null;
});
