self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));

self.addEventListener("push", (event) => {
  const message = event.data ? event.data.json() : {};
  const root = self.registration.scope;
  const icon = new URL("static/icon.png", root).href;
  event.waitUntil(self.registration.showNotification(message.title || "EJ's Diary", {
    body: message.body || "你有一条新的照护提醒。",
    tag: message.tag || "ej-reminder",
    icon,
    data: { url: message.url || new URL("reminders/", root).href },
  }));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const scope = self.registration.scope;
  const location = new URL(event.notification.data.url, scope).href;
  const target = location.startsWith(scope) ? location : scope;
  event.waitUntil((async () => {
    const clients = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    const existing = clients.find((client) => client.url.startsWith(scope));
    if (existing) {
      const navigated = await existing.navigate(target);
      if (navigated) return navigated.focus();
    }
    return self.clients.openWindow(target);
  })());
});
