self.addEventListener("push", (event) => {
  let title = "SureSight";
  let body = "You have a new notification.";
  if (event.data) {
    try {
      const payload = event.data.json();
      if (typeof payload.title === "string" && payload.title.trim() !== "") title = payload.title;
      if (typeof payload.body === "string" && payload.body.trim() !== "") body = payload.body;
    } catch {
      body = event.data.text();
    }
  }
  event.waitUntil(self.registration.showNotification(title, { body }));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  event.waitUntil(self.clients.openWindow("/"));
});
