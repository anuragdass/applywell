const find = (selector) => document.querySelector(selector);
const show = (selector, shown) => {
  find(selector).style.display = shown ? "inline-block" : "none";
};

const touched = new Set();
for (const field of document.querySelectorAll("input[type=text], input[type=email]")) {
  field.addEventListener("change", () => touched.add(field));
}

find("#resume-upload-input").addEventListener("change", async (event) => {
  show(".resume-upload-working", true);
  const body = new FormData();
  body.append("resume", event.target.files[0]);
  const answer = await fetch("/parseResume", { method: "POST", body });
  show(".resume-upload-working", false);
  show(answer.ok ? ".resume-upload-success" : ".resume-upload-failure", true);
  if (!answer.ok) return;
  for (const [name, value] of Object.entries(await answer.json())) {
    const field = find(`[name="${name}"]`);
    if (field && !(touched.has(field) && field.value)) field.value = value;
  }
});

const box = find("#location-input");
const places = find(".dropdown-container");
const results = find(".dropdown-results");
let waiting;
box.addEventListener("input", () => {
  places.style.display = "block";
});
box.addEventListener("keydown", () => {
  clearTimeout(waiting);
  waiting = setTimeout(async () => {
    results.replaceChildren();
    show(".dropdown-loading-results", true);
    const answer = await fetch(`/searchLocations?text=${encodeURIComponent(box.value)}`);
    const found = await answer.json();
    show(".dropdown-loading-results", false);
    for (const { name } of found) {
      const option = document.createElement("div");
      option.className = "dropdown-location";
      option.textContent = name;
      option.addEventListener("mousedown", () => {
        if (SENDS.forgetsPlaces) return;
        places.style.display = "none";
        box.value = name;
        find("#selected-location").value = JSON.stringify({ name });
      });
      results.append(option);
    }
  }, 50);
});
box.addEventListener("blur", () => {
  if (places.style.display !== "block") return;
  places.style.display = "none";
  box.value = "";
  find("#selected-location").value = "";
});

const custom = find("#customPronounsOption");
custom?.addEventListener("change", () => {
  find("#customPronounsTextField").style.display = custom.checked ? "inline-block" : "none";
});

const syncRequired = () => {
  for (const group of document.querySelectorAll(".required-field")) {
    const boxes = [...group.querySelectorAll("[type=checkbox]")];
    const answered = boxes.some((one) => one.checked);
    for (const one of boxes) one.required = !answered;
  }
};
syncRequired();
document.addEventListener("change", syncRequired);

const token = find("#hcaptchaResponseInput");
const passed = () => {
  token.value = "a-token";
  for (let sent = 0; sent < SENDS.times; sent += 1) find("#hcaptchaSubmitBtn").click();
};
const challenge = () => {
  const frame = document.createElement("iframe");
  frame.src = "https://newassets.hcaptcha.com/captcha/v1/static/hcaptcha.html#frame=challenge";
  document.body.append(frame);
};
const examine = { passes: () => setTimeout(passed), challenges: challenge, silent: () => {} }[SENDS.captcha];
find("#btn-submit").addEventListener("click", () => (token.value ? passed() : examine()));
find("#application-form").addEventListener("submit", (event) => {
  if (token.value) return;
  event.preventDefault();
  examine();
});
