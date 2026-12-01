/* Optional Web Push bridge. No auth tokens, API calls, asset caching or startup
 * permission prompt. The authenticated Dart controller owns server enrollment. */
(function (root) {
  'use strict';
  const DB = 'tydes-push-v1';
  const STORE = 'state';
  const SCRIPT = '/tydes-push-sw.js';
  const LOCK = 'tydes-push-enrollment-v1';
  const validGeneration = (v) => typeof v === 'string' && /^[A-Za-z0-9_-]{16,128}$/.test(v);
  let preparation;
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

  function prepare() {
    if (!support().supported) return Promise.reject(new Error('push_unsupported'));
    return preparation ||= deadline((async () => {
      const registration = await root.navigator.serviceWorker.register(SCRIPT, {scope: '/', updateViaCache: 'none'});
      const worker = registration.installing || registration.waiting || registration.active;
      if (!worker) throw new Error('push_worker_unavailable');
      if (worker.state !== 'activated') {
        await new Promise((resolve, reject) => {
          worker.addEventListener('statechange', () => {
            if (worker.state === 'activated') resolve();
            if (worker.state === 'redundant') reject(new Error('push_worker_unavailable'));
          });
        });
      }
      return registration;
    })()).catch((error) => { preparation = null; return publicFailure(error); });
  }

  async function status() {
    const result = {...support(), enabled: false, generation: null};
    if (!result.supported) return JSON.stringify(result);
    const registration = await prepare();
    const [binding, subscription] = await Promise.all([state(), registration.pushManager.getSubscription()]);
    result.enabled = result.permission === 'granted' && !!subscription && binding?.phase === 'active' && validGeneration(binding.generation);
    result.generation = result.enabled ? binding.generation : null;
    return JSON.stringify(result);
  }

  function keyBytes(value) {
    if (typeof value !== 'string' || !/^[A-Za-z0-9_-]{86,90}$/.test(value)) throw new Error('push_key_unavailable');
    const binary = root.atob(value.replace(/-/g, '+').replace(/_/g, '/') + '='.repeat((4 - value.length % 4) % 4));
    const bytes = Uint8Array.from(binary, (c) => c.charCodeAt(0));
    if (bytes.length !== 65 || bytes[0] !== 4) throw new Error('push_key_unavailable');
    return bytes;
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
  root.TydesPush = Object.freeze({status, enable, bind, disable});
})(window);
