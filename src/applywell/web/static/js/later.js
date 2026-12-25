"use strict";

// Answers and "later" for the same questions cannot both stand, so the newest choice wins.
for (const later of document.querySelectorAll("[data-instead-of]")) {
  const names = later.dataset.insteadOf.split(" ");
  const answers = names.flatMap((name) => [...document.getElementsByName(name)]);

  const clear = (control) => {
    control.checked = false;
    control.dispatchEvent(new CustomEvent("fill", { bubbles: true }));
  };

  later.addEventListener("change", () => {
    if (later.checked) {
      answers.forEach(clear);
    }
  });
  for (const answer of answers) {
    answer.addEventListener("change", () => {
      if (later.checked) {
        clear(later);
      }
    });
  }
}
