/* Push-only worker: deliberately no fetch handler or private API cache. */
'use strict';
const PUSH_DB = 'tydes-push-v1';
const PUSH_STORE = 'state';
const idValid = (value) => typeof value === 'string' && /^[A-Za-z0-9_-]{1,160}$/.test(value);
const generationValid = (value) => typeof value === 'string' && /^[A-Za-z0-9_-]{16,128}$/.test(value);

function pushData(value) {
  const data = value?.data;
  if (!['surf_alert', 'push_test'].includes(data?.type) || !generationValid(data.generation) || !generationValid(data.installation_id)) return null;
  if (!['user_id', 'event_id'].every((key) => idValid(data[key]))) return null;
  if (data.type === 'surf_alert' && !['alert_id', 'spot_id'].every((key) => idValid(data[key]))) return null;
  return {type: data.type, generation: data.generation, installation_id: data.installation_id, event_id: data.event_id};
}

function notificationOptions(data) {
  const testing = data.type === 'push_test';
  return {
    body: testing ? 'This is a test notification. No surf conditions were evaluated.' : 'Conditions match one of your surf alerts. Open TYDES to review.',
    icon: '/icons/tydes-app-192.png', badge: '/icons/tydes-app-192.png',
    tag: `tydes-${testing ? 'test' : 'surf'}-${data.event_id}`, renotify: false,
    data: {type: data.type, generation: data.generation},
  };
}

function readPushBinding() {
  return new Promise((resolve, reject) => {
    let finished = false;
    let db;
    const timer = setTimeout(() => fail(), 1500);
    function fail() {
      if (finished) return;
      finished = true;
      clearTimeout(timer);
      db?.close();
      reject(new Error('push_storage_unavailable'));
    }
    function complete(value) {
      if (finished) return;
      finished = true;
      clearTimeout(timer);
      db?.close();
      resolve(value);
    }
    let open;
    try { open = indexedDB.open(PUSH_DB, 1); }
    catch (_) { fail(); return; }
    open.onupgradeneeded = () => open.result.createObjectStore(PUSH_STORE);
    open.onerror = open.onblocked = () => fail();
    open.onsuccess = () => {
      db = open.result;
      if (finished) { db.close(); return; }
      try {
        const tx = db.transaction(PUSH_STORE, 'readonly');
        const request = tx.objectStore(PUSH_STORE).get('binding');
        let value = null;
        request.onsuccess = () => { value = request.result || null; };
        tx.oncomplete = () => complete(value);
        tx.onerror = tx.onabort = () => fail();
      } catch (_) {
        fail();
      }
    };
  });
}

if (typeof self !== 'undefined' && self.addEventListener) {
  self.addEventListener('install', (event) => event.waitUntil(self.skipWaiting()));
  self.addEventListener('activate', (event) => event.waitUntil(self.clients.claim()));
  self.addEventListener('push', (event) => event.waitUntil((async () => {
    // No remote fetch before showing: Safari requires a visible notification
    // promptly. Reject malformed/stale bindings instead of leaking old-account
    // activity. A browser may revoke a repeatedly silent invalid subscription;
    // the next explicit opt-in safely re-enrolls it.
    let payload;
    try {
      if (!event.data || event.data.text().length > 4096) return;
      payload = pushData(event.data.json());
    } catch (_) { return; }
    if (!payload) return;
    const binding = await readPushBinding().catch(() => null);
    if (binding?.phase !== 'active' || binding.generation !== payload.generation) return;
    await self.registration.showNotification(payload.type === 'push_test' ? 'TYDES notification test' : 'TYDES surf alert', notificationOptions(payload));
  })()));
  self.addEventListener('notificationclick', (event) => {
    event.notification.close();
    event.waitUntil((async () => {
      const binding = await readPushBinding().catch(() => null);
      if (binding?.phase !== 'active' || binding.generation !== event.notification.data?.generation) return;
      // Never open a URL from a payload. Authentication and the selected tab
      // are resolved normally by TYDES after this fixed same-origin route.
      const target = new URL('/#/alerts', self.location.origin).href;
      const windows = await self.clients.matchAll({type: 'window', includeUncontrolled: true});
      const existing = windows.find((client) => new URL(client.url).origin === self.location.origin);
      if (existing) {
        await existing.navigate(target);
        await existing.focus();
      } else {
        await self.clients.openWindow(target);
      }
    })());
  });
}
if (typeof module !== 'undefined') module.exports = {pushData, notificationOptions};
