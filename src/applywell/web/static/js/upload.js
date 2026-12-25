"use strict";

const KIBIBYTE = 1024;
const INVISIBLE = /[\p{Cc}\p{Bidi_Control}]/gu;
const BUSY_VIEWS = ["sending", "reading"];
// The last bytes can wait in the phone long after the browser has counted them as sent.
const ANSWER_LIMIT_MS = 120000;
const sentByTheServer = new WeakMap();
let dropTarget = null;

function inputOf(box) {
  return box.querySelector(".file__input");
}

function shownName(file) {
  return file.name.replace(INVISIBLE, "");
}

function sizeOf(file) {
  const kilobytes = Math.max(1, Math.round(file.size / KIBIBYTE));
  return kilobytes < KIBIBYTE
    ? `${kilobytes} KB`
    : `${Number((file.size / KIBIBYTE ** 2).toFixed(1))} MB`;
}

function currentView(box) {
  return {
    view: box.dataset.view,
    name: box.querySelector(".file__name bdi").textContent,
    note: box.querySelector(".file__note").textContent,
    choose: box.querySelector(".file__choose").textContent,
  };
}

function describe(box) {
  const { id } = inputOf(box);
  const notes = [`${id}-hint`, `${id}-error`].filter((note) => document.getElementById(note));
  if (box.dataset.view !== "empty") {
    notes.push(`${id}-file`);
  }
  inputOf(box).setAttribute("aria-describedby", notes.join(" "));
}

function submitButton(box) {
  return box.closest("form").querySelector("button[type=submit]");
}

function nameBusyButton(box, reading) {
  const words = submitButton(box).querySelector(".button__busy > :last-child");
  if (!words) {
    return;
  }
  words.dataset.sending ??= words.textContent;
  words.textContent = reading ? "Reading" : words.dataset.sending;
}

function show(box, { view, name, note, choose = "Change" }) {
  if (!sentByTheServer.has(box)) {
    sentByTheServer.set(box, currentView(box));
  }
  const input = inputOf(box);
  const busy = BUSY_VIEWS.includes(view);
  box.dataset.view = view;
  box.classList.toggle("on-accent", busy);
  input.disabled = busy;
  box.querySelector(".file__name bdi").textContent = name;
  box.querySelector(".file__note").textContent = note;
  box.querySelector(".file__choose").textContent = choose;
  describe(box);
  nameBusyButton(box, view === "reading");
}

function showChoice(box, note = "not sent yet") {
  const [file] = inputOf(box).files;
  if (file) {
    show(box, {
      view: "chosen",
      name: shownName(file),
      note: [sizeOf(file), note].filter(Boolean).join(", "),
    });
  } else {
    show(box, sentByTheServer.get(box) ?? currentView(box));
  }
}

// A phone may know a file by its type alone, or by nothing at all, which the server then judges.
function isAccepted(file, input) {
  const kinds = input.accept.split(",");
  const name = file.name.toLowerCase();
  const unknown = !file.type && !name.includes(".");
  const ending = kinds.some((kind) => kind.startsWith(".") && name.endsWith(kind));
  return unknown || ending || kinds.includes(file.type);
}

function problemWith(file, input) {
  if (!isAccepted(file, input)) {
    return input.dataset.wrongKind;
  }
  if (file.size === 0) {
    return input.dataset.empty;
  }
  return file.size > Number(input.dataset.maxBytes) ? input.dataset.tooLarge : null;
}

function complain(box, lines) {
  const input = inputOf(box);
  withdrawError(box.closest(".field"));
  const error = box.querySelector("template").content.firstElementChild.cloneNode(true);
  error.id = `${input.id}-error`;
  error.lastElementChild.append(
    ...lines.map((line) => Object.assign(document.createElement("p"), { textContent: line })),
  );
  box.before(error);
  input.setAttribute("aria-invalid", "true");
  describe(box);
  announce(lines.join(" "));
}

function refuse(box, file, problem) {
  inputOf(box).value = "";
  showChoice(box);
  complain(box, [problem, `“${shownName(file)}” was not kept. Choose a file again.`]);
}

function onChosen(box) {
  const input = inputOf(box);
  const [file] = input.files;
  const problem = file && problemWith(file, input);
  if (problem) {
    refuse(box, file, problem);
    return;
  }
  showChoice(box);
  const { name, note } = currentView(box);
  announce([name, note].filter(Boolean).join(", "));
}

function removeFile(box) {
  const input = inputOf(box);
  input.value = "";
  showChoice(box);
  input.focus();
  announce("The file was removed.");
}

async function isReadable(file) {
  try {
    await file.slice(0, 1).arrayBuffer();
    return true;
  } catch {
    return false;
  }
}

async function reportFailure(box, file, arrived) {
  if (file && !(await isReadable(file))) {
    refuse(box, file, "The file was changed or moved after you chose it.");
    return;
  }
  if (arrived) {
    showChoice(box, null);
    complain(box, [
      "The file was sent, but no answer came back.",
      "Reload this page and check before you send it again.",
    ]);
    return;
  }
  const button = submitButton(box).querySelector(".button__content").textContent.trim();
  const retry = `Choose “${button}” to try again.`;
  showChoice(box);
  complain(
    box,
    file
      ? ["The connection was lost before the file arrived.", `The file is still here. ${retry}`]
      : ["The connection was lost.", retry],
  );
}

function showProgress(box, { loaded, total }) {
  const progress = box.querySelector("progress");
  progress.max = total;
  progress.value = loaded;
  box.querySelector(".file__note").textContent = `${Math.floor((loaded / total) * 100)}% sent`;
}

function showReading(box, name) {
  const stopHadFocus = document.activeElement?.matches("[data-stop-sending]");
  show(box, { view: "reading", name, note: "Sent. Reading it now." });
  if (stopHadFocus) {
    box.querySelector(".file__body").focus();
  }
  announce("Sent. Reading it now.");
}

function followUpload(box, xhr) {
  const input = inputOf(box);
  const [file] = input.files;
  const name = file && shownName(file);
  const patience = xhr.timeout;
  const started = performance.now();
  let arrived = false;
  // The limit counts from the start, so it moves on as long as bytes do.
  const waitFor = (milliseconds) => {
    xhr.timeout = performance.now() - started + milliseconds;
  };
  const arrive = () => {
    if (arrived) {
      return;
    }
    arrived = true;
    waitFor(ANSWER_LIMIT_MS);
    if (file) {
      showReading(box, name);
    }
  };

  withdrawError(box.closest(".field"));
  if (file) {
    box.querySelector("progress").removeAttribute("value");
    show(box, { view: "sending", name, note: "Sending" });
    xhr.upload.addEventListener("progress", (event) => {
      // Firefox reports the end of an upload only when the answer comes.
      if (event.lengthComputable && event.loaded === event.total) {
        arrive();
        return;
      }
      waitFor(patience);
      if (event.lengthComputable) {
        showProgress(box, event);
      }
    });
  }
  xhr.upload.addEventListener("load", arrive);
  xhr.addEventListener("error", () => reportFailure(box, file, arrived));
  xhr.addEventListener("timeout", () => reportFailure(box, file, arrived));
  xhr.addEventListener("abort", () => {
    showChoice(box);
    input.focus();
    announce("Stopped. The file was not sent.");
  });
  xhr.addEventListener("load", () => {
    const showOutcome = () => showChoice(box, xhr.status < 400 ? "sent" : undefined);
    if (xhr.getResponseHeader("HX-Redirect")) {
      box.closest("form").addEventListener("release", showOutcome, { once: true });
    } else {
      showOutcome();
    }
  });
}

function filesIn({ items }) {
  return [...items].filter((item) => item.kind === "file");
}

function problemWithDrop(dataTransfer) {
  const files = filesIn(dataTransfer);
  if (files.length > 1) {
    return ["Only one file can be sent.", "Drop or choose one file."];
  }
  return files[0]?.webkitGetAsEntry()?.isDirectory
    ? ["A folder cannot be sent.", "Drop or choose the file that is in it."]
    : null;
}

function markDropTarget(box) {
  dropTarget?.classList.remove("file--dragging");
  box?.classList.add("file--dragging");
  dropTarget = box;
}

function carriesFiles(event) {
  return event.dataTransfer?.types.includes("Files");
}

document.documentElement.classList.add("can-upload");

document.addEventListener("change", (event) => {
  if (event.target.matches(".file__input")) {
    onChosen(event.target.closest(".file"));
  }
});

document.addEventListener("click", (event) => {
  const box = event.target.closest(".file");
  if (event.target.closest("[data-remove-file]")) {
    removeFile(box);
  }
  if (event.target.closest("[data-stop-sending]")) {
    htmx.trigger(box.closest("form"), "htmx:abort");
  }
});

document.addEventListener("htmx:beforeRequest", ({ detail: { elt, xhr } }) => {
  const box = elt.matches("form") && elt.querySelector(".file");
  if (box) {
    followUpload(box, xhr);
  }
});

document.addEventListener("dragover", (event) => {
  if (!carriesFiles(event)) {
    return;
  }
  const box = event.target.closest(".file");
  markDropTarget(box && !inputOf(box).disabled ? box : null);
  // A browser opens a file that is dropped beside the field, and the page would be lost.
  // On the field, it turns several files away without a word.
  const onField = event.target.matches(".file__input:enabled");
  if (!onField || filesIn(event.dataTransfer).length > 1) {
    event.preventDefault();
    event.dataTransfer.dropEffect = onField ? "copy" : "none";
  }
});

document.addEventListener("dragleave", (event) => {
  if (!event.relatedTarget) {
    markDropTarget(null);
  }
});

document.addEventListener("drop", (event) => {
  const box = dropTarget;
  markDropTarget(null);
  const problem = box && carriesFiles(event) && problemWithDrop(event.dataTransfer);
  if (problem) {
    event.preventDefault();
    complain(box, problem);
  }
});

// A file chosen before this script ran came without a change event that it could hear.
for (const box of document.querySelectorAll(".file")) {
  if (inputOf(box).files.length) {
    onChosen(box);
  }
}

window.addEventListener("pageshow", ({ persisted }) => {
  if (persisted) {
    for (const box of document.querySelectorAll(".file.on-accent")) {
      showChoice(box, null);
    }
  }
});
