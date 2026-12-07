/* Optional Web Push bridge. No auth tokens, API calls, asset caching or startup
 * permission prompt. The authenticated Dart controller owns server enrollment. */
(function (root) {
  'use strict';
  const DB = 'tydes-push-v1';
  const STORE = 'state';
  const SCRIPT = '/tydes-push-sw.js';
  const LOCK = 'tydes-push-enrollment-v1';
  const VERSION = 'tydes-push-open-v5';
  const OPEN_TTL = 120000;
  const validId = (v) => typeof v === 'string' && /^[A-Za-z0-9_-]{1,160}$/.test(v);
  const validGeneration = (v) => typeof v === 'string' && /^[A-Za-z0-9_-]{16,128}$/.test(v);
  let preparation;
  let verifiedWorker = null;
  let epoch = 0;
  let pending = null;

  const failure = (code) => new Error(code);
  function publicFailure(error) {
    throw failure(/^push_[a-z_]+$/.test(error?.message || '') ? error.message : 'push_setup_failed');
  }

  function assertCurrent(operation) {
    if (operation !== epoch) throw failure('push_account_changed');
  }

  function exclusive(operation) {
    // PushManager has one subscription per registration, shared by all tabs.
    // Keep its unsubscription/subscription operations serialized across tabs,
    // including after a UI deadline: those browser operations cannot be
    // cancelled and a late result must never tear down a newer subscription.
    return root.navigator.locks.request(LOCK, {mode: 'exclusive'}, operation);
  }

  function support() {
    const installed = root.matchMedia('(display-mode: standalone)').matches || root.navigator.standalone === true;
    const appleMobile = /iPad|iPhone|iPod/.test(root.navigator.userAgent) ||
      (root.navigator.platform === 'MacIntel' && root.navigator.maxTouchPoints > 1);
    return {
      supported: root.isSecureContext === true && 'serviceWorker' in root.navigator &&
        'PushManager' in root && 'Notification' in root && 'indexedDB' in root &&
        typeof root.navigator.locks?.request === 'function' &&
        typeof root.crypto?.randomUUID === 'function' && (!appleMobile || installed),
      installed,
      needs_install: appleMobile && !installed,
      permission: 'Notification' in root ? root.Notification.permission : 'unsupported',
    };
  }

  function state(update, guard) {
    return new Promise((resolve, reject) => {
      let finished = false;
      let db;
      let tx;
      const timer = root.setTimeout(() => fail(failure('push_storage_unavailable')), 2500);
      function fail(error) {
        if (finished) return;
        finished = true;
        root.clearTimeout(timer);
        try { tx?.abort(); } catch (_) { /* It may already have aborted. */ }
        db?.close();
        reject(error);
      }
      function complete(value) {
        if (finished) return;
        finished = true;
        root.clearTimeout(timer);
        db?.close();
        resolve(value);
      }
      let open;
      try { open = root.indexedDB.open(DB, 1); }
      catch (_) { fail(failure('push_storage_unavailable')); return; }
      open.onupgradeneeded = () => open.result.createObjectStore(STORE);
      open.onerror = open.onblocked = () => fail(failure('push_storage_unavailable'));
      open.onsuccess = () => {
        db = open.result;
        // A blocked/open request can eventually succeed after its caller has
        // timed out. Never let that abandoned request write a stale binding.
        if (finished) { db.close(); return; }
        try {
          guard?.();
          tx = db.transaction(STORE, update ? 'readwrite' : 'readonly');
          const store = tx.objectStore(STORE);
          const request = store.get('binding');
          let value = null;
          let error = null;
          request.onsuccess = () => {
            if (finished) return;
            try {
              guard?.();
              value = request.result || null;
              if (update) {
                value = update(value);
                const write = value ? store.put(value, 'binding') : store.delete('binding');
                write.onsuccess = () => {
                  try { guard?.(); } catch (changed) { fail(changed); }
                };
              }
            } catch (changed) { error = changed; fail(changed); }
          };
          tx.oncomplete = () => complete(value);
          tx.onerror = tx.onabort = () => fail(error || failure('push_storage_unavailable'));
        } catch (error) {
          fail(error?.message === 'push_account_changed' ? error : failure('push_storage_unavailable'));
        }
      };
    });
  }

  function deadline(promise, milliseconds = 15000, expire) {
    let timer;
    return Promise.race([
      promise,
      new Promise((_, reject) => { timer = root.setTimeout(() => { expire?.(); reject(failure('push_setup_timeout')); }, milliseconds); }),
    ]).finally(() => root.clearTimeout(timer));
  }

  function workerVersion(worker) {
    return new Promise((resolve, reject) => {
      if (typeof root.MessageChannel !== 'function' || !worker?.postMessage || !ownedWorker(worker)) {
        reject(failure('push_worker_unavailable'));
        return;
      }
      const channel = new root.MessageChannel();
      const requestId = root.crypto.randomUUID();
      let done = false;
      const timer = root.setTimeout(() => finish(null), 1500);
      function finish(version) {
        if (done) return;
        done = true;
        root.clearTimeout(timer);
        channel.port1.close();
        channel.port2.close();
        if (version === VERSION) resolve(version);
        else reject(failure('push_worker_outdated'));
      }
      channel.port1.onmessage = (event) => {
        const data = event.data;
        if (data?.type !== 'tydes-push-version' || data.request_id !== requestId) return;
        finish(data.worker_version);
      };
      channel.port1.start?.();
      try { worker.postMessage({type: 'tydes-push-version', request_id: requestId}, [channel.port2]); }
      catch (_) { finish(null); }
    });
  }

  function verifyActiveWorker(registration) {
    if (verifiedWorker && registration.active === verifiedWorker && verifiedWorker.state === 'activated') {
      return Promise.resolve(registration);
    }
    return new Promise((resolve, reject) => {
      let finished = false;
      let updateRequested = false;
      const checked = new Set();
      const watched = new Set();
      const timer = root.setTimeout(() => finish(null), 6000);
      function finish(worker) {
        if (finished) return;
        finished = true;
        root.clearTimeout(timer);
        registration.removeEventListener?.('updatefound', inspect);
        for (const item of watched) item.removeEventListener?.('statechange', inspect);
        if (worker && registration.active === worker) {
          verifiedWorker = worker;
          resolve(registration);
        } else {
          verifiedWorker = null;
          reject(failure('push_worker_outdated'));
        }
      }
      function update() {
        if (finished || updateRequested) return;
        updateRequested = true;
        if (typeof registration.update !== 'function') { finish(null); return; }
        Promise.resolve().then(() => registration.update()).then(inspect).catch(() => finish(null));
      }
      function inspect() {
        if (finished) return;
        for (const item of [registration.installing, registration.waiting, registration.active]) {
          if (item && !watched.has(item)) {
            watched.add(item);
            item.addEventListener?.('statechange', inspect);
          }
        }
        const active = registration.active;
        if (!active || active.state !== 'activated') {
          if (!registration.installing && !registration.waiting) update();
          return;
        }
        if (checked.has(active)) return;
        checked.add(active);
        workerVersion(active).then(() => {
          if (registration.active === active) finish(active);
          else inspect();
        }).catch(update);
      }
      registration.addEventListener?.('updatefound', inspect);
      inspect();
    });
  }

  function prepare() {
    if (!support().supported) return Promise.reject(new Error('push_unsupported'));
    preparation ||= deadline((async () => {
      const registration = await root.navigator.serviceWorker.register(SCRIPT, {scope: '/', updateViaCache: 'none'});
      return verifyActiveWorker(registration);
    })()).catch((error) => { preparation = null; verifiedWorker = null; return publicFailure(error); });
    // A different worker can become active after the first check. Never cache
    // readiness solely because the public script URL was registered earlier.
    return preparation.then((registration) => verifyActiveWorker(registration)).catch((error) => {
      preparation = null;
      verifiedWorker = null;
      return publicFailure(error);
    });
  }

  async function status() {
    const result = {...support(), enabled: false, generation: null,
      bridge_version: VERSION, worker_version: null, worker_ready: false};
    if (!result.supported) return JSON.stringify(result);
    let registration;
    try { registration = await prepare(); }
    catch (_) { return JSON.stringify(result); }
    result.worker_version = VERSION;
    result.worker_ready = true;
    const [binding, subscription] = await Promise.all([state(), registration.pushManager.getSubscription()]);
    result.enabled = result.permission === 'granted' && !!subscription && binding?.phase === 'active' && validGeneration(binding.generation);
    result.generation = result.enabled ? binding.generation : null;
    return JSON.stringify(result);
  }

  function pendingPayload(binding) {
    const data = binding?.pending_open;
    if (binding?.phase !== 'active' || !data || !validGeneration(data.generation) || binding.generation !== data.generation ||
        !validGeneration(data.installation_id) || !['surf_alert', 'push_test', 'social_activity'].includes(data.type) ||
        !validId(data.user_id) || !validId(data.event_id) || !Number.isSafeInteger(data.stored_at) ||
        data.stored_at > Date.now() || Date.now() - data.stored_at > OPEN_TTL) return null;
    if (data.type === 'surf_alert' && (!validId(data.alert_id) || !validId(data.spot_id))) return null;
    if (data.type === 'social_activity' && !['like', 'repost', 'event', 'follow', 'comment', 'reply', 'message'].includes(data.activity)) return null;
    return {type: data.type, user_id: data.user_id, event_id: data.event_id,
      installation_id: data.installation_id, generation: data.generation, stored_at: String(data.stored_at),
      ...(data.type === 'surf_alert' ? {alert_id: data.alert_id, spot_id: data.spot_id} : {}),
      ...(data.type === 'social_activity' ? {activity: data.activity} : {})};
  }

  async function takePendingOpen() {
    if (!('serviceWorker' in root.navigator) || !('indexedDB' in root)) return 'null';
    const operation = epoch;
    let value = null;
    await state((binding) => {
      value = pendingPayload(binding);
      if (binding?.pending_open && !value) {
        const {pending_open: ignored, ...current} = binding;
        return current;
      }
      return binding;
    }, () => assertCurrent(operation));
    assertCurrent(operation);
    return JSON.stringify(value);
  }

  async function acknowledgeOpen(eventId, generation) {
    if (!validId(eventId) || !validGeneration(generation)) throw failure('push_binding_invalid');
    const operation = epoch;
    await state((binding) => {
      if (binding?.phase !== 'active' || binding.generation !== generation ||
          binding.pending_open?.event_id !== eventId || binding.pending_open?.generation !== generation) return binding;
      const {pending_open: ignored, ...current} = binding;
      return current;
    }, () => assertCurrent(operation));
  }

  function wakePendingOpen() {
    if (typeof root.dispatchEvent === 'function' && typeof root.CustomEvent === 'function') {
      root.dispatchEvent(new root.CustomEvent('tydes-push-open'));
    }
  }

  function ownedWorker(source) {
    try {
      const url = new URL(source?.scriptURL);
      return url.origin === root.location.origin && url.pathname === SCRIPT;
    } catch (_) { return false; }
  }

  root.navigator.serviceWorker?.addEventListener?.('message', (event) => {
    if (event.data?.type === 'tydes-push-open' && event.origin === root.location.origin && ownedWorker(event.source)) wakePendingOpen();
  });
  root.addEventListener('pageshow', wakePendingOpen);
  root.addEventListener('focus', wakePendingOpen);
  root.document?.addEventListener('visibilitychange', () => {
    if (root.document.visibilityState === 'visible') wakePendingOpen();
  });

  function keyBytes(value) {
    if (typeof value !== 'string' || !/^[A-Za-z0-9_-]{86,90}$/.test(value)) throw new Error('push_key_unavailable');
    const binary = root.atob(value.replace(/-/g, '+').replace(/_/g, '/') + '='.repeat((4 - value.length % 4) % 4));
    const bytes = Uint8Array.from(binary, (c) => c.charCodeAt(0));
    if (bytes.length !== 65 || bytes[0] !== 4) throw new Error('push_key_unavailable');
    return bytes;
  }

  function matchesApplicationKey(subscription, expected) {
    const value = subscription?.options?.applicationServerKey;
    if (value == null || typeof value !== 'object' || value.byteLength !== expected.byteLength) return false;
    try {
      const actual = ArrayBuffer.isView(value)
        ? new Uint8Array(value.buffer, value.byteOffset, value.byteLength) : new Uint8Array(value);
      return actual.length === expected.length && actual.every((byte, index) => byte === expected[index]);
    } catch (_) { return false; }
  }

  async function restore(publicKey, generation) {
    if (!support().supported || root.Notification.permission !== 'granted') return 'null';
    if (!validGeneration(generation)) throw failure('push_binding_invalid');
    const expectedKey = keyBytes(publicKey);
    const operation = epoch;
    return exclusive(async () => {
      const guard = () => assertCurrent(operation);
      guard();
      const registration = await prepare();
      guard();
      const binding = await state();
      guard();
      if (binding?.phase !== 'active' || binding.generation !== generation || root.Notification.permission !== 'granted') return 'null';
      const subscription = await registration.pushManager.getSubscription();
      guard();
      if (!subscription || !matchesApplicationKey(subscription, expectedKey)) return 'null';
      const value = subscription.toJSON();
      if (!value.endpoint || !value.keys?.p256dh || !value.keys?.auth) throw failure('push_subscription_unavailable');
      const current = await state();
      guard();
      if (current?.phase !== 'active' || current.generation !== generation || current.attempt !== binding.attempt ||
          registration.active !== verifiedWorker || root.Notification.permission !== 'granted') return 'null';
      // Dart reconfirms these existing routing details with an authenticated
      // server PUT. No new bind is needed: this exact binding stays active.
      return JSON.stringify({endpoint: value.endpoint, keys: value.keys, generation});
    }).catch(publicFailure);
  }

  // Deliberately NOT async: requestPermission runs synchronously in the user's
  // click, before any IndexedDB, worker or network await can lose activation.
  function enable(publicKey, generation, mayPrompt = true) {
    if (!support().supported) return Promise.reject(new Error('push_unsupported'));
    if (!validGeneration(generation)) return Promise.reject(new Error('push_binding_invalid'));
    // Permission can change after the controller's asynchronous status check.
    // Automatic restoration must never turn that race into a permission prompt.
    if (mayPrompt !== true && root.Notification.permission !== 'granted') {
      return Promise.reject(new Error('push_permission_denied'));
    }
    const key = keyBytes(publicKey);
    const operation = ++epoch;
    pending = null;
    const attempt = root.crypto.randomUUID();
    const permission = root.Notification.permission === 'default'
      ? root.Notification.requestPermission() : Promise.resolve(root.Notification.permission);
    const enrollment = (async () => {
      if (await permission !== 'granted') throw new Error('push_permission_denied');
      assertCurrent(operation);
      return exclusive(async () => {
        assertCurrent(operation);
        const guard = () => assertCurrent(operation);
        // Pending is deliberately not an active binding: a premature push
        // cannot display before authenticated server enrollment is confirmed.
        await state(() => ({attempt, generation, phase: 'pending'}), guard);
        guard();
        let subscription = null;
        try {
          const registration = await prepare();
          guard();
          const old = await registration.pushManager.getSubscription();
          guard();
          if (old && !await old.unsubscribe()) throw failure('push_unsubscribe_failed');
          guard();
          subscription = await registration.pushManager.subscribe({userVisibleOnly: true, applicationServerKey: key});
          guard();
          const value = subscription.toJSON();
          if (!value.endpoint || !value.keys?.p256dh || !value.keys?.auth) throw failure('push_subscription_unavailable');
          pending = {attempt, operation, generation, endpoint: value.endpoint};
          return JSON.stringify({endpoint: value.endpoint, keys: value.keys, generation});
        } catch (error) {
          // The global lock remains held until a late browser subscription is
          // disposed. No subsequent tab/account can enroll into this window.
          if (subscription) await subscription.unsubscribe().catch(() => false);
          await state((binding) => binding?.attempt === attempt ? null : binding).catch(() => {});
          throw error;
        }
      });
    })();
    return deadline(enrollment, 15000, () => {
      if (operation === epoch) { ++epoch; pending = null; }
    }).catch(publicFailure);
  }

  async function bind(generation) {
    const expected = pending;
    if (!validGeneration(generation) || root.Notification.permission !== 'granted' ||
        !expected || expected.generation !== generation) throw failure('push_binding_invalid');
    return exclusive(async () => {
      const guard = () => {
        assertCurrent(expected.operation);
        if (pending !== expected) throw failure('push_account_changed');
      };
      guard();
      const registration = await prepare();
      guard();
      const subscription = await registration.pushManager.getSubscription();
      guard();
      if (subscription?.endpoint !== expected.endpoint) throw failure('push_binding_invalid');
      await state((binding) => {
        if (binding?.phase !== 'pending' || binding.attempt !== expected.attempt || binding.generation !== generation) {
          throw failure('push_account_changed');
        }
        return {...binding, phase: 'active'};
      }, guard);
      guard();
      pending = null;
    }).catch(publicFailure);
  }

  async function disable() {
    ++epoch;
    pending = null;
    preparation = null;
    verifiedWorker = null;
    // A browser without service workers cannot hold an earlier Web Push
    // registration. Do not require IndexedDB merely to sign in or out there.
    if (!('serviceWorker' in root.navigator)) return;
    const cleanup = async () => {
      let firstError;
      // A storage error must never skip browser unsubscription or dismissal.
      try { await state(() => null); } catch (_) { firstError = failure('push_storage_unavailable'); }
      if ('serviceWorker' in root.navigator) {
        let registration;
        try { registration = await root.navigator.serviceWorker.getRegistration('/'); }
        catch (_) { firstError ||= failure('push_unsubscribe_failed'); }
        if (registration) {
          try {
            const notifications = await registration.getNotifications();
            for (const notification of notifications) notification.close();
          } catch (_) { firstError ||= failure('push_unsubscribe_failed'); }
          let unsubscribed = false;
          try {
            const subscription = await registration.pushManager?.getSubscription();
            unsubscribed = !subscription || await subscription.unsubscribe();
          } catch (_) { /* Fall back to unregistering only our own worker. */ }
          if (!unsubscribed) {
            try {
              const worker = registration.active || registration.waiting || registration.installing;
              if (worker?.scriptURL !== new URL(SCRIPT, root.location.origin).href || !await registration.unregister()) {
                throw failure('push_unsubscribe_failed');
              }
            } catch (_) { firstError ||= failure('push_unsubscribe_failed'); }
          }
        }
      }
      if (firstError) throw firstError;
    };
    return (typeof root.navigator.locks?.request === 'function' ? exclusive(cleanup) : cleanup()).catch(publicFailure);
  }

  root.addEventListener('storage', (event) => {
    // Only observe that the account boundary changed; never read/copy its
    // token. Disable across tabs even if a stale tab never repaints Flutter.
    if (event.key === 'tydes_access_token' || event.key === null) {
      disable().catch(() => {});
    }
  });
  root.TydesPush = Object.freeze({status, enable, restore, bind, disable, takePendingOpen, acknowledgeOpen});
})(window);
