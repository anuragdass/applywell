"use strict";

// A select marked to follow another takes its value, until the person has a value of their own.
for (const follower of document.querySelectorAll("select[data-follows]")) {
  const leader = document.getElementById(follower.dataset.follows);
  let following = true;
  let filled = "";

  const follow = () => {
    const offered = [...follower.options].some((option) => option.value === leader.value);
    filled = offered ? leader.value : "";
    follower.value = filled;
    if (filled) {
      follower.dispatchEvent(new CustomEvent("fill", { bubbles: true }));
    }
  };
  // A choice made before now, or put back by the browser, comes without a change event.
  const catchUp = () => {
    following &&= follower.value === filled;
    // What the server sent stays as it came, so that a saved form is never altered.
    if (following && !leader.selectedOptions[0].defaultSelected) {
      follow();
    }
  };

  follower.addEventListener("change", () => {
    following = false;
  });
  leader.addEventListener("change", () => {
    if (following) {
      follow();
    }
  });
  window.addEventListener("pageshow", catchUp);
  catchUp();
}
