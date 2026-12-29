const MOST_MOVES = 50;
const LONGEST_TYPING = 1000;
// A finger that moves less than this presses, and one that moves further scrolls.
const PRESS_PIXELS = 10;
const SHARE_OF_SCREEN = 0.75;
const RESIZED_MS = 300;
const KEYS = new Set([
  "Enter", "Tab", "Backspace", "Delete", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight",
  "Home", "End", "PageUp", "PageDown",
]);
const CONTROL_CHARACTERS = /\p{Cc}+/gu;

const area = document.getElementById("live");
const page = document.getElementById("live-page");
const lost = document.getElementById("live-lost");
const state = document.getElementById("live-state");
const typing = document.getElementById("live-typing");
const typed = typing.elements.namedItem("typed");
const context = page.getContext("2d");
const waiting = [];
let isSending = false;
let source = null;
let shownWidth = null;
let newest = 0;
let touch = null;
let isPressed = false;
let resized = null;
let wasOutdated = state.querySelector(".live__outdated") !== null;

function show(isLost) {
  lost.hidden = !isLost;
}

async function send() {
  if (isSending || waiting.length === 0) {
    return;
  }
  isSending = true;
  const moves = waiting.splice(0, MOST_MOVES);
  const body = new URLSearchParams({
    csrf_token: area.dataset.csrf,
    moves: JSON.stringify({ moves }),
  });
  try {
    // Without a page to act on the server says so, and what it shows next tells the person.
    await fetch(`${area.dataset.path}/hand`, { method: "POST", body });
  } catch {
    show(true);
  }
  isSending = false;
  send();
}

function act(move) {
  const last = waiting.at(-1);
  if (move.kind === "pointer" && move.action === "move" && last?.action === "move") {
    waiting.pop();
  }
  if (move.kind === "wheel" && last?.kind === "wheel") {
    waiting.pop();
    move = { ...move, across: move.across + last.across, down: move.down + last.down };
  }
  waiting.push(move);
  send();
}

function type(text) {
  // Whole letters, since half of one cannot be sent.
  const letters = [...text.replace(CONTROL_CHARACTERS, " ")];
  while (letters.length > 0) {
    act({ kind: "typing", text: letters.splice(0, LONGEST_TYPING / 2).join("") });
  }
}

function look() {
  const height = Math.round(window.innerHeight * SHARE_OF_SCREEN);
  act({ kind: "look", width: Math.max(area.clientWidth, 1), height: Math.max(height, 1) });
}

async function draw(event) {
  const number = ++newest;
  const { width, picture } = JSON.parse(event.data);
  const bytes = Uint8Array.from(atob(picture), (letter) => letter.charCodeAt(0));
  const image = await createImageBitmap(new Blob([bytes], { type: "image/jpeg" }));
  if (number < newest) {
    return;
  }
  // The page may have been opened after this screen had said how much room it has.
  if (shownWidth === null) {
    look();
  }
  shownWidth = width;
  page.width = image.width;
  page.height = image.height;
  context.drawImage(image, 0, 0);
  area.classList.add("live--shown");
  show(false);
}

function connect() {
  if (source || document.hidden) {
    return;
  }
  source = new EventSource(`${area.dataset.path}/view`);
  source.addEventListener("open", look);
  source.addEventListener("frame", draw);
  source.addEventListener("error", () => {
    if (source.readyState === EventSource.CLOSED) {
      show(true);
    }
  });
}

function disconnect() {
  source?.close();
  source = null;
}

function place(event) {
  const { left, top, width, height } = page.getBoundingClientRect();
  const share = (distance, whole) => Math.min(Math.max(distance / whole, 0), 1);
  return { x: share(event.clientX - left, width), y: share(event.clientY - top, height) };
}

function point(action, event) {
  act({ kind: "pointer", action, ...place(event) });
}

function release(event) {
  if (isPressed) {
    isPressed = false;
    point("up", event);
  }
}

page.addEventListener("pointerdown", (event) => {
  if (event.pointerType === "touch") {
    touch = event.isPrimary ? { x: event.clientX, y: event.clientY, scrolls: false } : null;
  } else if (event.button === 0) {
    page.setPointerCapture(event.pointerId);
    isPressed = true;
    point("down", event);
  }
});

page.addEventListener("pointermove", (event) => {
  if (event.pointerType !== "touch") {
    point("move", event);
    return;
  }
  if (!touch || !event.isPrimary) {
    return;
  }
  const across = touch.x - event.clientX;
  const down = touch.y - event.clientY;
  if (touch.scrolls || Math.hypot(across, down) > PRESS_PIXELS) {
    act({ kind: "wheel", ...place(event), across, down });
    touch = { x: event.clientX, y: event.clientY, scrolls: true };
  }
});

page.addEventListener("pointerup", (event) => {
  if (event.pointerType !== "touch") {
    release(event);
  } else if (touch && !touch.scrolls) {
    point("down", event);
    point("up", event);
  }
  touch = null;
});

page.addEventListener("pointercancel", (event) => {
  release(event);
  touch = null;
});

// Until the person has gone into the page, the wheel scrolls the screen around it.
page.addEventListener(
  "wheel",
  (event) => {
    if (document.activeElement === page && !event.ctrlKey) {
      event.preventDefault();
      act({ kind: "wheel", ...place(event), across: event.deltaX, down: event.deltaY });
    }
  },
  { passive: false },
);

page.addEventListener("keydown", (event) => {
  const isShortcut = event.metaKey || (event.ctrlKey && !event.getModifierState("AltGraph"));
  if (event.key === "Escape") {
    typed.focus();
  } else if (isShortcut) {
    return;
  } else if (KEYS.has(event.key)) {
    event.preventDefault();
    const key = event.key === "Tab" && event.shiftKey ? "Shift+Tab" : event.key;
    act({ kind: "key", key });
  } else if ([...event.key].length === 1) {
    event.preventDefault();
    type(event.key);
  }
});

document.addEventListener("paste", (event) => {
  if (document.activeElement === page) {
    event.preventDefault();
    type(event.clipboardData.getData("text/plain"));
  }
});

typing.addEventListener("submit", (event) => {
  event.preventDefault();
  type(typed.value);
  typed.value = "";
  typed.focus();
});

typing.addEventListener("click", (event) => {
  const button = event.target.closest("[data-key]");
  if (button) {
    act({ kind: "key", key: button.dataset.key });
  }
});

// It takes the place of the page, which the person may have scrolled far down.
state.addEventListener("htmx:afterSwap", () => {
  const outdated = state.querySelector(".live__outdated");
  if (!wasOutdated && area.classList.contains("live--shown")) {
    outdated?.scrollIntoView();
  }
  wasOutdated = outdated !== null;
});

document.addEventListener("visibilitychange", () => (document.hidden ? disconnect() : connect()));
window.addEventListener("pagehide", disconnect);
window.addEventListener("pageshow", connect);
window.addEventListener("resize", () => {
  clearTimeout(resized);
  resized = setTimeout(look, RESIZED_MS);
});
connect();
