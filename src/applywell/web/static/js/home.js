"use strict";

// What the person has entered is never taken away. Only this page knows whether they have.
const next = document.getElementById("home-next");

function isChanged(control) {
  if (control instanceof HTMLSelectElement) {
    const options = [...control.options];
    // Without one that was chosen by the server, the browser shows the first.
    return !(options.find((option) => option.defaultSelected) ?? options[0]).selected;
  }
  return control.checked !== control.defaultChecked || control.value !== control.defaultValue;
}

function hasTyped() {
  const controls = next.querySelectorAll("#next-form :is(input:not([type=hidden]), select, textarea)");
  return [...controls].some(isChanged);
}

next.addEventListener("htmx:configRequest", (event) => {
  if (event.detail.elt === next && hasTyped()) {
    event.detail.parameters.typed = "true";
  }
});

next.addEventListener("htmx:beforeSwap", (event) => {
  const { elt, parameters } = event.detail.requestConfig;
  // Something was entered while the server still answered for an untouched question.
  if (elt === next && !parameters.typed && hasTyped()) {
    event.detail.shouldSwap = false;
    setTimeout(() => htmx.trigger(next, "redraw"));
  }
});
