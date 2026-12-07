/* Push-only worker: deliberately no fetch handler or private API cache. */
'use strict';
const PUSH_DB = 'tydes-push-v1';
const PUSH_STORE = 'state';
const PUSH_VERSION = 'tydes-push-open-v5';
const idValid = (value) => typeof value === 'string' && /^[A-Za-z0-9_-]{1,160}$/.test(value);
const generationValid = (value) => typeof value === 'string' && /^[A-Za-z0-9_-]{16,128}$/.test(value);
const socialActivities = new Set(['like', 'repost', 'event', 'follow', 'comment', 'reply', 'message']);

function pushData(value) {
  const data = value?.data;
  if (!['surf_alert', 'push_test', 'social_activity'].includes(data?.type) || !generationValid(data.generation) || !generationValid(data.installation_id)) return null;
  if (!['user_id', 'event_id'].every((key) => idValid(data[key]))) return null;
  if (data.type === 'surf_alert' && !['alert_id', 'spot_id'].every((key) => idValid(data[key]))) return null;
  if (data.type === 'social_activity' && !socialActivities.has(data.activity)) return null;
  return {type: data.type, generation: data.generation, installation_id: data.installation_id,
    user_id: data.user_id, event_id: data.event_id,
    ...(data.type === 'surf_alert' ? {alert_id: data.alert_id, spot_id: data.spot_id} : {}),
    ...(data.type === 'social_activity' ? {activity: data.activity} : {})};
}

function notificationOptions(data, presentation) {
  const testing = data.type === 'push_test';
  const social = data.type === 'social_activity';
  return {
    body: testing ? 'This is a test notification. No surf conditions were evaluated.' : social ? socialBody(presentation) : 'Conditions match one of your surf alerts. Open TYDES to review.',
    icon: '/icons/tydes-app-192.png', badge: '/icons/tydes-app-192.png',
    tag: `tydes-${testing ? 'test' : social ? 'activity' : 'surf'}-${data.event_id}`, renotify: false,
    // Only typed identifiers accompany the notification. No provider URL,
    // actor name, post preview or message content is retained here.
    data: {...data},
  };
}

function socialBody(value) {
  const body = value?.body;
  return typeof body === 'string' && /^(?:@[A-Za-z0-9_.]{1,30}|Someone) (?:liked your (?:event|post)|reposted your (?:event|post)|joined your event|started following you|commented on your (?:event|post)|replied to your comment|sent you a message)\.$/.test(body)
    ? body : 'You have new activity in TYDES. Open Notifications to review.';
}

function pushBinding(update) {
  return new Promise((resolve, reject) => {
    let finished = false;
    let db;
    let tx;
    const timer = setTimeout(() => fail(), 1500);
    function fail() {
      if (finished) return;
      finished = true;
      clearTimeout(timer);
      try { tx?.abort(); } catch (_) {}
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
        tx = db.transaction(PUSH_STORE, update ? 'readwrite' : 'readonly');
        const store = tx.objectStore(PUSH_STORE);
        const request = store.get('binding');
        let value = null;
        request.onsuccess = () => {
          if (finished) return;
          try {
            value = request.result || null;
            if (update) {
              value = update(value);
              if (value) store.put(value, 'binding');
              else store.delete('binding');
            }
          } catch (_) { fail(); }
        };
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
  self.addEventListener('message', (event) => {
    if (event.data?.type !== 'tydes-push-version' || !generationValid(event.data.request_id) || !event.ports?.[0]) return;
    event.ports[0].postMessage({type: 'tydes-push-version', request_id: event.data.request_id, worker_version: PUSH_VERSION});
  });
  self.addEventListener('push', (event) => event.waitUntil((async () => {
    // No remote fetch before showing: Safari requires a visible notification
    // promptly. Reject malformed/stale bindings instead of leaking old-account
    // activity. A browser may revoke a repeatedly silent invalid subscription;
    // the next explicit opt-in safely re-enrolls it.
    let payload, presentation;
    try {
      if (!event.data || event.data.text().length > 4096) return;
      presentation = event.data.json();
      payload = pushData(presentation);
    } catch (_) { return; }
    if (!payload) return;
    const binding = await pushBinding().catch(() => null);
    if (binding?.phase !== 'active' || binding.generation !== payload.generation) return;
    const title = payload.type === 'push_test' ? 'TYDES notification test' : payload.type === 'social_activity' ? 'TYDES activity' : 'TYDES surf alert';
    await self.registration.showNotification(title, notificationOptions(payload, presentation));
  })()));
  self.addEventListener('notificationclick', (event) => {
    event.notification.close();
    event.waitUntil((async () => {
      const payload = pushData({data: event.notification.data});
      if (!payload) return;
      let persisted = false;
      // Commit the intent before waking/opening any client. Safari can restore
      // a standalone window without applying WindowClient.navigate(). Flutter
      // therefore reads this authenticated binding on resume/cold start too.
      await pushBinding((binding) => {
        if (binding?.phase !== 'active' || binding.generation !== payload.generation) return binding;
        persisted = true;
        return {...binding, pending_open: {...payload, stored_at: Date.now()}};
      }).catch(() => { persisted = false; });
      if (!persisted) return;
      const type = payload.type;
      const eventId = payload.event_id;
      // Never open a URL from a payload. Authentication and the selected tab
      // are resolved normally by TYDES after this fixed same-origin route.
      // A hash-only navigation can preserve an open Flutter dialog and an
      // internally selected Profile tab. The opaque server event ID changes
      // the document URL so this explicit tap cold-opens the intended inbox.
      // It is not a user/post ID and carries no private notification content.
      const targetUrl = new URL('/', self.location.origin);
      targetUrl.searchParams.set('tydes_push_open', eventId);
      targetUrl.hash = type === 'social_activity' ? payload.activity === 'message' ? '/messages' : '/notifications' : '/alerts';
      const target = targetUrl.href;
      const windows = await self.clients.matchAll({type: 'window', includeUncontrolled: true});
      const sameOrigin = windows.filter((client) => {
        try { return new URL(client.url).origin === self.location.origin; }
        catch (_) { return false; }
      });
      const existing = sameOrigin[0];
      if (existing) {
        // Wake only the window selected for this tap. Broadcasting would let
        // another same-origin tab consume/ack the shared intent before the
        // selected standalone window resumes. This signal carries no data;
        // the selected app still verifies its account and persisted binding.
        // Do not acknowledge the durable intent in the outgoing document.
        // Safari can restore that document after navigate(), undoing its route
        // while leaving the already-consumed intent empty. Wake the destination
        // only after navigation/focus has settled, including Safari's no-op
        // navigation case.
        let destination = existing;
        try { destination = await existing.navigate(target) || existing; } catch (_) { /* Read on resume. */ }
        try { await destination.focus(); } catch (_) {}
        try { destination.postMessage({type: 'tydes-push-open'}); } catch (_) {}
      } else {
        try { await self.clients.openWindow(target); } catch (_) { /* A later manual open may consume the fresh intent. */ }
      }
    })());
  });
}
if (typeof module !== 'undefined') module.exports = {pushData, notificationOptions};
