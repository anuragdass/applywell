const PART = "ashby-application-form";
const API = "/api/non-user-graphql";
const saving = new Set();
const toasts = new Set();
let posting;

const make = (tag, properties = {}, ...children) => {
  const { data = {}, ...plain } = properties;
  const node = Object.assign(document.createElement(tag), plain);
  for (const [name, value] of Object.entries(data)) node.setAttribute(name, value);
  node.append(...children);
  return node;
};
const ask = async (operationName, variables) => {
  const answer = await fetch(`${API}?op=${operationName}`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ operationName, variables }),
  });
  return answer.json();
};
const toast = (words) => {
  const shown = make("p", { textContent: words });
  document.body.append(make("section", {}, shown));
  return shown;
};

const takeAway = (shown) => {
  if (PAGE.hidesNotices === "class") shown.parentElement.className = "hidden";
  else if (PAGE.hidesNotices === "style") shown.parentElement.style.display = "none";
  else shown.remove();
};

// A value that could not be saved stays on the page, and nothing is said about it.
const keep = async (path, operation, variables) => {
  saving.add(path);
  try {
    await ask(operation, variables);
  } finally {
    saving.delete(path);
    for (const shown of toasts) takeAway(shown);
    toasts.clear();
  }
};
const save = (path, value) => keep(path, "ApiSetFormValue", { path, value });

const textField = (entry, kind) => {
  const { path } = entry.field;
  const isLong = kind === "LongText";
  const types = { Email: "email", Phone: "tel", Url: "url", Number: "number" };
  const input = make(isLong ? "textarea" : "input", {
    id: path,
    name: path,
    required: entry.isRequired,
    className: `_input_x ${PART}-input-text${isLong ? "area" : ""}`,
  });
  if (!isLong) input.type = types[kind] ?? "text";
  const error = make("div", { className: "_validationError_x", textContent: "Not a valid URL" });
  let waiting;
  input.addEventListener("input", () => {
    clearTimeout(waiting);
    error.remove();
    if (kind === "Url" && !input.value.includes(".")) input.after(error);
    else waiting = setTimeout(() => save(path, input.value), 60);
  });
  // Theirs saves it once more when it is left, also for the press on the button to send.
  input.addEventListener("blur", () => {
    clearTimeout(waiting);
    if (input.value && !error.isConnected) save(path, input.value);
  });
  return [input];
};

const dateField = (entry) => {
  const input = make("input", { type: "text", className: `_input_x ${PART}-input-date` });
  const calendar = make("div", { className: "calendar" });
  input.addEventListener("focus", () => input.after(calendar));
  input.addEventListener("input", () => {
    const [month, day, year] = input.value.split("/");
    if (year?.length === 4) save(entry.field.path, `${year}-${month}-${day}`);
  });
  input.addEventListener("keydown", (event) => {
    if (event.key === "Escape") calendar.remove();
  });
  return [make("div", {}, input)];
};

const yesNoField = (entry) => {
  const group = make("div", { className: `${PART}-input-yesno`, data: { role: "group" } });
  for (const option of ["Yes", "No"]) {
    const button = make("button", {
      type: "button",
      textContent: option,
      className: `${PART}-input-yesno-option`,
      data: { "aria-pressed": "false", "data-option": option.toLowerCase() },
    });
    button.addEventListener("click", () => {
      for (const one of group.querySelectorAll("button")) {
        one.setAttribute("aria-pressed", String(one === button));
      }
      save(entry.field.path, option === "Yes");
    });
    group.append(button);
  }
  group.append(make("input", { type: "checkbox", className: "hidden", tabIndex: -1 }));
  return [group];
};

const boxes = (entry, isMany) => {
  const kind = isMany ? "checkbox" : "radio";
  const chosen = new Set();
  return entry.field.selectableValues.map(({ label, value }, position) => {
    const id = `${entry.id}-labeled-${kind}-${position}`;
    const box = make("input", { type: kind, id, name: isMany ? label : entry.id });
    box.addEventListener("change", () => {
      if (!isMany) chosen.clear();
      if (box.checked) chosen.add(value);
      else chosen.delete(value);
      save(entry.field.path, isMany ? [...chosen] : value);
    });
    const className = `${PART}-input-${kind}-group-option-label`;
    const words = make("label", { htmlFor: id, className, textContent: label });
    return make("div", {}, box, words);
  });
};

const searchField = (entry, search, isRemote) => {
  let chosen = "";
  const input = make("input", {
    className: `_input_x ${PART}-input-autocomplete`,
    data: { role: "combobox", "aria-expanded": "false" },
  });
  const toggle = make("button", { type: "button", textContent: "v" });
  const popup = make("div", { className: `${PART}-input-autocomplete-popup` });
  const close = () => popup.remove();
  const show = (found) => {
    popup.replaceChildren(
      ...found.map((one) => {
        const className = `_result_x ${PART}-input-autocomplete-popup-result`;
        const option = make("div", { className, textContent: one.label, data: { role: "option" } });
        option.addEventListener("click", () => {
          chosen = PAGE.forgetsChoices ? "" : one.label;
          input.value = chosen;
          close();
          save(entry.field.path, one.value);
        });
        return option;
      }),
    );
    document.body.append(popup);
  };
  let waiting;
  const load = async () => {
    const className = `${PART}-input-autocomplete-popup-loading`;
    popup.replaceChildren(make("p", { className, textContent: "Loading..." }));
    document.body.append(popup);
    const text = input.value;
    clearTimeout(waiting);
    waiting = setTimeout(async () => show(await search(text)), isRemote ? 60 : 0);
  };
  input.addEventListener("input", load);
  input.addEventListener("keydown", (event) => {
    if (event.key === "Escape") close();
  });
  input.addEventListener("blur", () => {
    input.value = chosen;
  });
  toggle.addEventListener("click", async () => {
    show(await search(""));
    input.focus();
  });
  return [make("div", {}, input, toggle)];
};

const findPlaces = async (text) => {
  const found = await ask("ApiAutocompleteGeoLocation", { text, locationTypes: [] });
  return found.data.result.suggestions.map(({ name }) => ({ label: name, value: { text: name } }));
};
const findListed = (entry) => async (text) =>
  entry.field.selectableValues.filter(({ label }) =>
    label.toLowerCase().includes(text.toLowerCase()),
  );

const fileField = (entry) => {
  const { path } = entry.field;
  const input = make("input", { type: "file", id: path, className: "unseen" });
  const root = make("div", {}, input);
  input.addEventListener("change", async () => {
    const [file] = input.files;
    const item = make("div", { className: `${PART}-input-file-item`, textContent: file.name });
    root.append(item);
    saving.add(path);
    const made = await ask("ApiCreateFileUploadHandle", { filename: file.name });
    const { url, handle } = made.data.fileUploadHandle;
    const body = new FormData();
    body.append("file", file);
    await fetch(url, { method: "POST", body });
    await keep(path, "ApiSetFormValueToFile", { path, fileHandle: handle });
  });
  return [root];
};

const consentFields = () => {
  const asked = [
    [posting.shouldAskForTextingConsent, "smsConsent", "ApiSubmitCandidateTextingConsent"],
    [posting.shouldAskForWhatsAppConsent, "whatsAppConsent", "ApiSubmitCandidateWhatsAppConsent"],
  ].filter(([isAsked]) => isAsked);
  if (!asked.length) return [];
  const groups = asked.map(([, name, operation]) =>
    make(
      "ul",
      {},
      ...["given", "notGiven"].map((value) => {
        const box = make("input", { type: "radio", value });
        if (asked.length > 1) box.name = name;
        box.addEventListener("change", () => keep(name, operation, { consent: value }));
        return make("label", {}, box, value === "given" ? "Yes" : "No");
      }),
    ),
  );
  return [make("div", { className: `${PART}-texting-consent-description` }, ...groups)];
};

const controls = (entry) => {
  const { type, selectableValues = [] } = entry.field;
  switch (type) {
    case "Date":
      return dateField(entry);
    case "Boolean":
      return yesNoField(entry);
    case "MultiValueSelect":
      return boxes(entry, true);
    case "ValueSelect":
      return selectableValues.length > 8
        ? searchField(entry, findListed(entry), false)
        : boxes(entry, false);
    case "Location":
      return searchField(entry, findPlaces, true);
    case "File":
      return fileField(entry);
    case "Phone":
      return [...textField(entry, type), ...consentFields()];
    default:
      return textField(entry, type);
  }
};

const drawForm = (form) =>
  form.sections
    .filter((section) => !section.isHidden)
    .flatMap((section) => section.fieldEntries)
    .filter((entry) => !entry.isHidden)
    .map((entry) => {
      const mark = entry.isRequired ? " _required_x" : "";
      const className = `_heading_x ${PART}-question-title${mark}`;
      const title = make("label", { className, textContent: entry.field.title });
      const data = { "data-field-path": entry.field.path, "data-field-entry-id": entry.id };
      return make("div", { data }, title, ...controls(entry));
    });

const challenge = make("div", {});
challenge.style.visibility = "hidden";
challenge.append(
  make("iframe", { src: "https://www.recaptcha.net/recaptcha/enterprise/bframe?hl=en" }),
);

const submit = async () => {
  if (PAGE.captcha === "fails") {
    toast(
      "There was a problem verifying this submission with CAPTCHA. Please try again later.",
    );
    return;
  }
  if (PAGE.captcha === "silent") return;
  if (PAGE.captcha === "waits" || PAGE.captcha === "challenges") {
    document.querySelector(`.${PART}-submit-button`).disabled = true;
    challenge.style.visibility = PAGE.captcha === "challenges" ? "visible" : "hidden";
    return;
  }
  if (saving.size) {
    const words = "We're updating your application, please try again when they're finished.";
    toasts.add(toast(words));
    document.querySelector(`.${PART}-submit-button`).disabled = PAGE.locksWhileSaving;
    return;
  }
  const operation = posting.surveyForms.length
    ? "ApiSubmitMultipleFormsAction"
    : "ApiSubmitSingleApplicationFormAction";
  for (let sent = 0; sent < PAGE.times; sent += 1) {
    ask(operation, { recaptchaToken: "a-token" }).catch(() => {});
  }
};

const draw = async () => {
  document.body.append(challenge);
  await ask("ApiOrganizationFromHostedJobsPageName", { organizationHostedJobsPageName: "acme" });
  const answer = await ask("ApiJobPosting", { jobPostingId: PAGE.jobId });
  posting = answer.data.jobPosting;
  if (!posting) {
    document.body.append(make("h1", { textContent: "Job not found" }));
    return;
  }
  const button = make("button", { className: `_button_x ${PART}-submit-button` });
  button.append(make("span", { textContent: "Submit Application" }));
  button.addEventListener("click", submit);
  const autofill = make("input", { type: "file", className: "unseen" });
  autofill.addEventListener("change", () => ask("ApiAutofillApplicationFormWithUploadedResume", {}));
  document.body.append(
    make(
      "div",
      { id: "form", data: { role: "tabpanel" } },
      autofill,
      ...[posting.applicationForm, ...posting.surveyForms].flatMap(drawForm),
      button,
    ),
  );
};
draw();
