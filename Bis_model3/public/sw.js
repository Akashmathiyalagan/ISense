/* ISense Service Worker for Background Web Push Notifications */
self.addEventListener('push', (event) => {
  let data = {};
  try {
    data = event.data ? event.data.json() : {};
  } catch {
    data = { title: 'ISense Notification', body: event.data ? event.data.text() : '' };
  }

  const title = data.title || 'ISense BIS Compliance';
  const options = {
    body: data.body || 'You have a new compliance update.',
    icon: '/favicon.svg',
    badge: '/favicon.svg',
    tag: data.notificationId ? `isense-${data.notificationId}` : 'isense-notification',
    data: {
      linkUrl: data.linkUrl || '/dashboard',
    },
  };

  event.waitUntil(self.registration.showNotification(title, options));
});

self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  const targetUrl = (event.notification && event.notification.data && event.notification.data.linkUrl) || '/dashboard';

  event.waitUntil(
    self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then((clientList) => {
      for (const client of clientList) {
        if ('focus' in client) {
          client.navigate(targetUrl);
          return client.focus();
        }
      }
      if (self.clients.openWindow) {
        return self.clients.openWindow(targetUrl);
      }
      return undefined;
    })
  );
});
