"use strict";

const APP_PATH = /^\/([A-Za-z0-9_.~?=&%-][A-Za-z0-9/_.~?=&%-]*)?$/;

const TITLE_MAX_LENGTH = 80;
const BODY_MAX_LENGTH = 200;
// Every push has to show something, or the browser may take the permission back.
const UNREADABLE = { title: "Applywell", body: "Open Applywell.", topic: "unknown", path: "/" };

function isText(value, maxLength = Infinity) {
  return typeof value === "string" && value.length > 0 && [...value].length <= maxLength;
}

function readMessage(data) {
  try {
    const { title, body, topic, path } = data.json();
    return isText(title, TITLE_MAX_LENGTH) &&
      isText(body, BODY_MAX_LENGTH) &&
      isText(topic) &&
      isText(path) &&
      APP_PATH.test(path)
      ? { title, body, topic, path }
      : null;
  } catch {
    return null;
  }
}

async function open(path) {
  const address = new URL(path, self.location.origin);
  if (address.origin !== self.location.origin) {
    return;
  }
  const pages = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
  const shown = pages.find((page) => page.url === address.href);
  await (shown ? shown.focus() : self.clients.openWindow(address.href));
}

self.addEventListener("push", (event) => {
  const { title, body, topic, path } = (event.data && readMessage(event.data)) || UNREADABLE;
  // A tag replaces the older alert, and without "renotify" it would do so in silence.
  const options = { body, tag: topic, renotify: true, data: { path } };
  event.waitUntil(self.registration.showNotification(title, options));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  event.waitUntil(open(event.notification.data.path));
});

self.addEventListener("pushsubscriptionchange", (event) => {
  if (event.oldSubscription) {
    event.waitUntil(self.registration.pushManager.subscribe(event.oldSubscription.options));
  }
});
