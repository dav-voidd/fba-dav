// Push messages arrive empty: ask the laptop what happened, then show it.
self.addEventListener('push', (e) => e.waitUntil((async () => {
  let n = { title: 'fba-dav', message: 'Open fba-dav to see your posts.' };
  try { const r = await fetch('/api/note', { credentials: 'same-origin' }); if (r.ok) n = await r.json(); } catch (x) { /* laptop offline */ }
  await self.registration.showNotification(n.title, { body: n.message, icon: '/icon-192.png', tag: 'fba-dav', renotify: true });
})()));
self.addEventListener('notificationclick', (e) => { e.notification.close();
  e.waitUntil(clients.matchAll({ type: 'window' }).then((c) => (c[0] ? c[0].focus() : clients.openWindow('/')))); });
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (e) => e.waitUntil(clients.claim()));
