const WORKER = "/service-worker.js";
// The browser's own calls can hang; a first subscription was seen to take over half a minute.
const BROWSER_ANSWER_MS = 60000;
const UNSUBSCRIBE_MS = 3000;

const panel = document.querySelector("[data-alerts]");
const renewal = document.getElementById("alerts-renewal");

function isSupported() {
  return "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
}

function isAppleHandheld() {
  return (
    /iPad|iPhone|iPod/.test(navigator.userAgent) ||
    (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1)
  );
}

function within(milliseconds, work) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(reject, milliseconds, new Error("the browser did not answer"));
    work.then(resolve, reject).finally(() => clearTimeout(timer));
  });
}

async function currentSubscription() {
  const registration = await navigator.serviceWorker.getRegistration("/");
  return registration ? registration.pushManager.getSubscription() : null;
}

function base64url(buffer) {
  return btoa(String.fromCharCode(...new Uint8Array(buffer)))
    .replaceAll("+", "-")
    .replaceAll("/", "_")
    .replaceAll("=", "");
}

function fill(form, subscription) {
  const { endpoint, keys } = subscription.toJSON();
  form.elements.endpoint.value = endpoint;
  form.elements.p256dh.value = keys.p256dh;
  form.elements.auth.value = keys.auth;
}

async function subscribe(form) {
  await navigator.serviceWorker.register(WORKER);
  const registration = await navigator.serviceWorker.ready;
  // One left from another account or another key would be handed back as it is.
  await (await registration.pushManager.getSubscription())?.unsubscribe();
  const subscription = await registration.pushManager.subscribe({
    userVisibleOnly: true,
    applicationServerKey: form.elements.server_key.value,
  });
  fill(form, subscription);
}

async function unsubscribe() {
  await (await currentSubscription())?.unsubscribe();
}

async function stateOfThisBrowser() {
  if (!window.isSecureContext) {
    return "insecure";
  }
  if (isAppleHandheld() && !navigator.standalone) {
    return "home-screen";
  }
  if (!isSupported()) {
    return "unsupported";
  }
  if (Notification.permission === "denied") {
    return "blocked";
  }
  const kept = "alertsKept" in panel.dataset && Notification.permission === "granted";
  return kept && (await currentSubscription()) ? "on" : "off";
}

function show(state) {
  for (const part of panel.querySelectorAll("[data-alerts-state]")) {
    part.hidden = part.dataset.alertsState !== state;
  }
}

function setBusy(button, busy) {
  button.classList.toggle("button--busy", busy);
  button.ariaDisabled = busy ? "true" : null;
}

function prepareThenSend(form, prepare) {
  let prepared = false;
  form.addEventListener("submit", async (event) => {
    if (prepared) {
      prepared = false;
      return;
    }
    event.preventDefault();
    const button = event.submitter ?? form.querySelector("button[type=submit]");
    setBusy(button, true);
    const send = await prepare(form);
    setBusy(button, false);
    if (send) {
      prepared = true;
      form.requestSubmit(button);
    }
  });
}

async function turnOn(form) {
  const failed = panel.querySelector("[data-alerts-failed]");
  const declined = panel.querySelector("[data-alerts-declined]");
  failed.hidden = true;
  declined.hidden = true;
  try {
    // Asked first, while the press still counts as one; the person may take as long as they like.
    const answer = await Notification.requestPermission();
    if (answer !== "granted") {
      declined.hidden = answer !== "default";
      show(await stateOfThisBrowser());
      return false;
    }
    await within(BROWSER_ANSWER_MS, subscribe(form));
    return true;
  } catch {
    failed.hidden = false;
    return false;
  }
}

async function turnOff() {
  try {
    await within(UNSUBSCRIBE_MS, unsubscribe());
  } catch {
    // The server forgets this browser either way, so nothing more is sent to it.
  }
  return true;
}

// The browser can change its subscription by itself; the server is told on the next page.
async function renew() {
  const subscription = await currentSubscription();
  if (subscription) {
    fill(renewal, subscription);
    renewal.elements.server_key.value = base64url(subscription.options.applicationServerKey);
    await fetch(renewal.action, { method: "POST", body: new URLSearchParams(new FormData(renewal)) });
  }
}

if (panel) {
  // What was done is said once: a reload of the page does not say it again.
  history.replaceState(null, "", location.pathname);
  if (isSupported()) {
    prepareThenSend(panel.querySelector("[data-alerts-on]"), turnOn);
    prepareThenSend(panel.querySelector("[data-alerts-off]"), turnOff);
  }
  stateOfThisBrowser().then(show, () => show("unsupported"));
}

const row = document.querySelector("[data-if-blocked]");
if (row && isSupported() && Notification.permission === "denied") {
  row.textContent = row.dataset.ifBlocked;
}

if (renewal && isSupported() && Notification.permission === "granted") {
  // Leaving the page breaks the request off; the next page sends it again.
  renew().catch(() => {});
}
