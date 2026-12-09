self.addEventListener("push", (event) => {
  event.waitUntil(self.registration.showNotification("SureSight"));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  event.waitUntil(self.clients.openWindow("/"));
});
