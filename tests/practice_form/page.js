// Behaves as the application pages of Greenhouse did on 2026-12-27, with the same ids and classes.
const MONTHS = [..."JFMAMJJASOND"].map((_, month) =>
  new Date(2000, month).toLocaleString("en", { month: "long" }),
);
const DIAL_CODES = ["+1", "+44", "+91"];
const form = document.getElementById("application-form");

const build = (tag, properties = {}, ...children) => {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(properties)) {
    if (name in node && name !== "role") node[name] = value;
    else node.setAttribute(name, value);
  }
  node.append(...children);
  return node;
};

const labelled = (id, text, required, ...rest) =>
  build("div", {}, build("label", { id: `${id}-label`, htmlFor: id }, text + (required ? "*" : "")), ...rest);

const textField = ({ id, label, required, maxlength = 255, long, lossy }) => {
  const input = build(long ? "textarea" : "input", { id, "aria-required": String(Boolean(required)) });
  if (!long) input.setAttribute("maxlength", maxlength);
  if (lossy) input.addEventListener("input", () => { input.value = input.value.slice(0, 3); });
  return labelled(id, label, required, input);
};

const menu = ({ id, label, required, options = [], many, search, silent, onPick = () => {} }) => {
  const input = build("input", {
    id, className: "select__input", role: "combobox", "aria-expanded": "false",
    "aria-required": String(Boolean(required)),
  });
  const values = build("div", { className: "select__value-container" }, input);
  const control = build("div", { className: "select__control" }, values);
  const shell = build("div", { className: "select-shell" }, control);
  const chosen = [];
  let open = false;
  let shown = options;
  let loading = false;
  let waiting;
  let latest;

  const draw = () => {
    shell.querySelector(".select__menu")?.remove();
    input.setAttribute("aria-expanded", String(open));
    if (!open) return;
    const left = shown.filter((option) => !(many && chosen.includes(option)));
    const list = build("div", { role: "listbox", id: `react-select-${id}-listbox` });
    if (loading) list.append(build("div", { className: "select__menu-notice select__menu-notice--loading" }, "Loading..."));
    else if (!left.length && !silent) list.append(build("div", { className: "select__menu-notice select__menu-notice--no-options" }, "No options"));
    else for (const option of left) {
      const node = build("div", { role: "option" }, option);
      node.addEventListener("mouseup", (event) => { event.stopPropagation(); pick(option); });
      list.append(node);
    }
    const drawn = build("div", { className: "select__menu" }, list);
    drawn.addEventListener("mousedown", (event) => event.preventDefault());
    shell.append(drawn);
  };
  const show = () => {
    for (const old of control.querySelectorAll(".select__single-value, .select__multi-value")) old.remove();
    for (const option of chosen) {
      values.prepend(many
        ? build("div", { className: "select__multi-value" }, build("div", { className: "select__multi-value__label" }, option))
        : build("div", { className: "select__single-value" }, option));
    }
  };
  const pick = (option) => {
    if (!many) chosen.length = 0;
    chosen.push(option);
    input.value = "";
    open = false;
    draw();
    show();
    onPick(option);
  };
  const look = (term) => {
    clearTimeout(waiting);
    latest = term;
    if (silent && !term) return;
    loading = true;
    draw();
    waiting = setTimeout(async () => {
      const answer = await fetch(`${search}?term=${encodeURIComponent(term)}&page=1`);
      const found = await answer.json();
      setTimeout(() => {
        if (term !== latest) return;
        shown = found;
        loading = false;
        draw();
      }, 50);
    }, 100);
  };
  control.addEventListener("mouseup", () => {
    if (input.disabled) return;
    open = !open;
    draw();
    if (open && search) look("");
  });
  input.addEventListener("input", () => { if (search) look(input.value); });
  input.addEventListener("keyup", (event) => { if (event.key === "Escape") { open = false; draw(); } });
  input.addEventListener("blur", () => { open = false; draw(); });
  const field = labelled(id, label, required, shell);
  field.choose = pick;
  field.input = input;
  return field;
};

const boxes = ({ id, label, required, options }) => build("fieldset", { id, "aria-required": String(Boolean(required)) },
  build("legend", {}, label + (required ? "*" : "")),
  ...options.map(({ id: value, label: words }) => build("div", {},
    build("input", { type: "checkbox", id: `${id}_${value}`, name: id, value }),
    build("label", { htmlFor: `${id}_${value}` }, words))));

const box = ({ id, label, required }) => build("div", { id },
  build("input", { type: "checkbox", id: `${id}_1`, name: id, value: "1", required: Boolean(required) }),
  build("label", { htmlFor: `${id}_1` }, label));

const phone = ({ id, label, required }) => {
  const country = menu({ id: "country", label: "Country", required, options: DIAL_CODES });
  const input = build("input", { id, type: "tel", maxlength: "255", "aria-required": String(Boolean(required)) });
  input.addEventListener("input", () => {
    const code = DIAL_CODES.find((known) => input.value.startsWith(known));
    if (!code) return;
    input.value = `${code} ${input.value.slice(code.length).trim().replace(/^(\d{5})(\d+)$/, "$1 $2")}`;
    setTimeout(() => country.choose(code), 100);
  });
  return build("fieldset", {}, country, labelled(id, label, required, input),
    build("input", { type: "search", id: "iti-0__search-input", role: "combobox" }));
};

const upload = ({ id, label, required }) => {
  const title = `upload-label-${id}`;
  const wrapper = build("div", { className: "file-upload__wrapper" });
  const group = build("div", { role: "group", className: "file-upload", "aria-labelledby": title, "aria-required": String(Boolean(required)) },
    build("div", { id: title }, label + (required ? "*" : "")), wrapper);
  const file = build("input", { type: "file", id });
  const typed = build("button", { type: "button", "data-testid": `${id}-text` }, "Enter manually");
  file.addEventListener("change", async () => {
    const name = file.files[0].name;
    wrapper.replaceChildren(build("div", { role: "progressbar" }));
    const answer = await fetch("https://uploads.practice.test/", { method: "POST", body: file.files[0] });
    if (answer.ok) wrapper.replaceChildren(build("div", { className: "file-upload__filename" }, name));
  });
  typed.addEventListener("click", () => {
    if (!group.querySelector("textarea")) group.append(build("textarea", { id: `${id}_text` }));
  });
  wrapper.append(file, typed);
  return group;
};

const rows = (container, addRow) => {
  let number = 0;
  const more = build("button", { type: "button", className: "add-another-button" }, "Add another");
  const list = build("div", { className: container }, ...addRow(number), more);
  more.addEventListener("click", () => more.before(...addRow(++number)));
  return list;
};

const jobs = ({ required }) => rows("employment--container", (number) => {
  const months = (id, label) => menu({ id: `${id}-${number}`, label, required, options: MONTHS });
  const words = (id, label, maxlength = 255) => textField({ id: `${id}-${number}`, label, required, maxlength });
  const endMonth = months("end-date-month", "End date month");
  const endYear = words("end-date-year", "End date year", 4);
  const current = box({ id: `current-role-${number}`, label: "Current role" });
  current.querySelector("input").addEventListener("change", (event) => {
    endMonth.input.disabled = endYear.querySelector("input").disabled = event.target.checked;
  });
  return [words("company-name", "Company name"), words("title", "Title"),
    months("start-date-month", "Start date month"), words("start-date-year", "Start date year", 4), endMonth, endYear, current];
});

const studies = ({ required, asks }) => rows("education--container", (number) => {
  const list = (id, label, kind) => menu({ id: `${id}--${number}`, label, required, search: `https://lists.practice.test/${kind}` });
  const parts = {
    school: () => list("school", "School", "schools"),
    degree: () => list("degree", "Degree", "degrees"),
    discipline: () => list("discipline", "Discipline", "disciplines"),
    start: () => menu({ id: `start-month--${number}`, label: "Start date month", required, options: MONTHS }),
    startYear: () => textField({ id: `start-year--${number}`, label: "Start date year", required, maxlength: 4 }),
    end: () => menu({ id: `end-month--${number}`, label: "End date month", required, options: MONTHS }),
    endYear: () => textField({ id: `end-year--${number}`, label: "End date year", required, maxlength: 4 }),
  };
  return asks.map((part) => parts[part]());
});

const place = ({ required }) => menu({
  id: "candidate-location", label: "Location (City)", required, search: "https://lists.practice.test/places", silent: true,
});

// Shows its second question only after one answer to the first, and a text field after another.
const depending = ({ first, answer, then }) => {
  const holder = build("div");
  holder.append(menu({ ...first, onPick: (option) => {
    holder.querySelector(".more")?.remove();
    if (option === answer) holder.append(build("div", { className: "more" }, KINDS[then.kind](then)));
  } }));
  return holder;
};

const KINDS = { textField, menu, boxes, box, phone, upload, jobs, studies, place, depending };

const submit = build("button", { type: "submit", "aria-disabled": String(SENDS.disabled) }, "Submit application");
const missing = () => [...form.querySelectorAll("input[aria-required=true], textarea[aria-required=true]")]
  .filter((input) => !input.value && !input.closest(".select__control")?.querySelector(".select__single-value, .select__multi-value"));
// One letter a field, and each letter moves on to the next.
const askForCode = () => {
  if (document.getElementById("email-verification")) return;
  const fields = [...Array(8).keys()].map((number) => build("input", { id: `security-input-${number}`, maxlength: "1", size: 1 }));
  fields.forEach((field, number) => field.addEventListener("input", () => fields[number + 1]?.focus()));
  submit.before(build("fieldset", { id: "email-verification" }, build("legend", {}, "Security code"), ...fields));
  fields[0].focus();
};
// Sends by script, as the real one: what is missing is marked, and only the answer moves the page on.
form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (SENDS.disabled) return;
  const wrong = missing();
  for (const input of wrong) input.setAttribute("aria-invalid", "true");
  if (wrong.length || SENDS.silent) return;
  const application = Object.fromEntries([...form.querySelectorAll("input[id], textarea[id]")].map(({ id, value }) => [id, value]));
  const body = SENDS.unknown ? new URLSearchParams({ "job_application[first_name]": "Asha" }) : JSON.stringify({ job_application: application, fingerprint: "f" });
  for (let time = 0; time < SENDS.times; time += 1) {
    fetch("https://boards.greenhouse.io/embed/acme/jobs/42", { method: "POST", body, headers: SENDS.unknown ? {} : { "Content-Type": "application/json" } })
      .then(async (answer) => {
        if (answer.ok) window.location.assign("https://job-boards.greenhouse.io/embed/job_app/confirmation?for=acme&token=42");
        else if ((await answer.json())?.security_code_recipient) askForCode();
      });
  }
});

const draw = () => form.replaceChildren(...FORM.map((part) => KINDS[part.kind](part)), submit);
draw();
// What is entered before the page has come to life is lost, as on the real one.
setTimeout(() => { draw(); form.__reactProps$practice = {}; }, 300);
