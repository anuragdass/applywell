"use strict";

for (const control of document.querySelectorAll("[data-reveal]")) {
  const input = document.getElementById(control.dataset.reveal);
  const checkbox = control.querySelector("input");
  const apply = () => {
    input.type = checkbox.checked ? "text" : "password";
  };
  checkbox.addEventListener("change", apply);
  input.form.addEventListener("submit", () => {
    input.type = "password";
  });
  window.addEventListener("pageshow", apply);
  apply();
  control.hidden = false;
}
