/* Dependency-free browser/worker safety tests; no provider or network calls. */
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {createECDH, randomUUID} = require('node:crypto');

const web = path.resolve(__dirname, '../web');
const bridgeSource = fs.readFileSync(path.join(web, 'tydes-push.js'), 'utf8');
const workerSource = fs.readFileSync(path.join(web, 'tydes-push-sw.js'), 'utf8');
const PUBLIC_KEY = createECDH('prime256v1').generateKeys().toString('base64url');
const GENERATION = 'generation_current_123456789';
const OLD_GENERATION = 'generation_previous_12345678';
const PUSH_VERSION = 'tydes-push-open-v5';

class LocalMessageChannel {
  constructor() {
    this.port1 = {onmessage: null, close() {}, start() {}};
    this.port2 = {close() {}, postMessage: (data) => setImmediate(() => this.port1.onmessage?.({data}))};
  }
}

function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return {promise, resolve, reject};
}
const tick = () => new Promise(setImmediate);
async function until(condition) {
  for (let i = 0; i < 50 && !condition(); i++) await tick();
  assert.ok(condition(), 'Expected asynchronous mock boundary was not reached');
}

function world() {
  const value = {
    data: new Map(), calls: [], logs: [], subscriptions: [], current: null,
    txTail: Promise.resolve(), lockTail: Promise.resolve(), idbError: false,
    transactionError: false, openGate: null, openBlocked: false, subscribeGate: null,
    subscribeError: null, getGate: null, unsubscribeFails: false,
    windows: [], shown: [], navigated: [], focused: [], opened: [], closed: 0,
  };
  value.indexedDB = {
    open() {
      value.calls.push('idb');
      const request = {};
      const gate = value.openGate;
      if (value.openBlocked) setImmediate(() => request.onblocked?.());
      Promise.resolve(gate?.promise).then(() => setImmediate(() => {
        if (value.idbError) { request.onerror?.(); return; }
        request.result = {
          createObjectStore() {}, close() {},
          transaction(_store, mode) {
            if (value.transactionError) throw new Error('private database failure');
            const operations = [];
            let aborted = false;
            const tx = {
              abort() { aborted = true; },
              objectStore() {
                return {
                  get(key) { const result = {}; operations.push({kind: 'get', key, result}); return result; },
                  put(item, key) { const result = {}; operations.push({kind: 'put', key, item, result}); return result; },
                  delete(key) { const result = {}; operations.push({kind: 'delete', key, result}); return result; },
                };
              },
            };
            const transactionGate = value.transactionGate;
            const work = value.txTail.then(() => transactionGate?.promise).then(() => new Promise((resolve) => setImmediate(() => {
              const snapshot = new Map(value.data);
              while (operations.length && !aborted) {
                const operation = operations.shift();
                if (operation.kind === 'get') operation.result.result = snapshot.get(operation.key);
                if (operation.kind === 'put') snapshot.set(operation.key, structuredClone(operation.item));
                if (operation.kind === 'delete') snapshot.delete(operation.key);
                operation.result.onsuccess?.();
              }
              if (aborted) tx.onabort?.();
              else {
                if (mode === 'readwrite') value.data = snapshot;
                tx.oncomplete?.();
              }
              resolve();
            })));
            value.txTail = work.catch(() => {});
            return tx;
          },
        };
        request.onsuccess?.();
      }));
      return request;
    },
  };
  value.locks = {
    request(name, options, callback) {
      assert.equal(name, 'tydes-push-enrollment-v1');
      assert.equal(options.mode, 'exclusive');
      const result = value.lockTail.then(callback);
      value.lockTail = result.catch(() => {});
      return result;
    },
  };
  const registrationEvents = new Map();
  value.worker = (version = PUSH_VERSION) => {
    const listeners = new Map();
    return {
      state: 'activated', scriptURL: 'https://tydes.io/tydes-push-sw.js', version,
      addEventListener(name, callback) { listeners.set(name, callback); },
      removeEventListener(name, callback) { if (listeners.get(name) === callback) listeners.delete(name); },
      changeState(state) { this.state = state; listeners.get('statechange')?.(); },
      postMessage(message, ports) {
        value.calls.push('workerVersion');
        if (value.silentWorker) return;
        ports[0].postMessage({type: 'tydes-push-version', request_id: message.request_id, worker_version: version});
      },
    };
  };
  value.registration = {
    active: value.worker(),
    addEventListener(name, callback) { registrationEvents.set(name, callback); },
    removeEventListener(name, callback) { if (registrationEvents.get(name) === callback) registrationEvents.delete(name); },
    async update() {
      value.calls.push('workerUpdate');
      if (value.updateVersion) {
        const next = value.worker(value.updateVersion);
        if (value.delayedUpdate) {
          next.state = 'installing';
          this.installing = next;
          value.activateUpdate = () => {
            this.installing = null;
            this.active = next;
            next.changeState('activated');
          };
        } else this.active = next;
        registrationEvents.get('updatefound')?.();
      } else throw new Error('No worker update available');
    },
    pushManager: {
      async getSubscription() {
        value.calls.push('getSubscription');
        if (value.getGate) await value.getGate.promise;
        if (value.getError) throw value.getError;
        return value.current;
      },
      async subscribe(options) {
        value.calls.push('subscribe');
        assert.equal(options.userVisibleOnly, true);
        assert.equal(options.applicationServerKey.length, 65);
        if (value.subscribeGate) await value.subscribeGate.promise;
        if (value.subscribeError) throw value.subscribeError;
        const number = value.subscriptions.length + 1;
        const subscription = {
          endpoint: `https://web.push.apple.com/test-only-${number}`,
          options: {applicationServerKey: new Uint8Array(options.applicationServerKey)},
          unsubscribed: false,
          async unsubscribe() {
            value.calls.push(`unsubscribe:${number}`);
            if (value.unsubscribeFails) return false;
            this.unsubscribed = true;
            if (value.current === this) value.current = null;
            return true;
          },
          toJSON() { return {endpoint: this.endpoint, keys: {p256dh: 'test-only-public-key', auth: 'test-only-auth'}}; },
        };
        value.current = subscription;
        value.subscriptions.push(subscription);
        return subscription;
      },
    },
    async getNotifications() { return [{close() { value.closed++; }}]; },
    async unregister() {
      value.calls.push('unregister');
      value.current = null;
      return true;
    },
  };
  return value;
}

function bridge(value = world(), options = {}) {
  const events = new Map();
  const serviceWorkerEvents = new Map();
  const documentEvents = new Map();
  const timers = new Map();
  let nextTimer = 0;
  const notification = {
    permission: options.permission ?? 'granted',
    requestPermission() {
      value.calls.push('permission');
      const permission = options.permissionGate?.promise ?? Promise.resolve(options.permissionResult ?? 'granted');
      return permission.then((result) => { notification.permission = result; return result; });
    },
  };
  const root = {
    isSecureContext: options.secure ?? true,
    matchMedia() { return {matches: options.installed ?? false}; },
    location: {origin: 'https://tydes.io'},
    navigator: {
      userAgent: options.userAgent ?? 'Desktop browser',
      platform: options.platform ?? 'Linux', maxTouchPoints: options.touchPoints ?? 0,
      standalone: options.standalone ?? false,
      locks: options.noLocks ? undefined : value.locks,
      serviceWorker: {
        addEventListener(name, callback) { serviceWorkerEvents.set(name, callback); },
        async register(script, config) {
          value.calls.push('register');
          assert.equal(script, '/tydes-push-sw.js');
          assert.equal(config.scope, '/');
          assert.equal(config.updateViaCache, 'none');
          return value.registration;
        },
        async getRegistration(scope) { assert.equal(scope, '/'); return value.registration; },
      },
    },
    indexedDB: value.indexedDB, PushManager: function () {}, Notification: notification,
    MessageChannel: LocalMessageChannel,
    CustomEvent: class { constructor(type) { this.type = type; } },
    dispatchEvent(event) { value.calls.push('wake:' + event.type); },
    document: {visibilityState: 'visible', addEventListener(name, callback) { documentEvents.set(name, callback); }},
    crypto: {randomUUID}, atob: (input) => Buffer.from(input, 'base64').toString('latin1'),
    addEventListener(name, callback) { events.set(name, callback); },
    setTimeout(callback) { timers.set(++nextTimer, callback); return nextTimer; },
    clearTimeout(id) { timers.delete(id); },
  };
  Object.defineProperty(root, 'localStorage', {get() { throw new Error('Credential store must not be read'); }});
  const context = vm.createContext({window: root, URL, console: new Proxy({}, {get: () => (...args) => value.logs.push(args)})});
  vm.runInContext(bridgeSource, context, {filename: 'tydes-push.js'});
  return {
    api: root.TydesPush, root, value, events, serviceWorkerEvents, documentEvents,
    expire() { const active = [...timers.values()]; timers.clear(); active.forEach((callback) => callback()); },
  };
}

function worker(value = world()) {
  const events = new Map();
  const timers = new Map();
  let nextTimer = 0;
  const self = {
    addEventListener(name, callback) { events.set(name, callback); },
    location: {origin: 'https://tydes.io'},
    async skipWaiting() {},
    registration: {async showNotification(title, options) { value.shown.push({title, options}); }},
    clients: {
      async claim() {}, async matchAll() { return value.windows; },
      async openWindow(url) { value.opened.push(url); },
    },
  };
  const forbidden = () => { throw new Error('Worker must not access network, cache, or credentials'); };
  const context = vm.createContext({self, indexedDB: value.indexedDB, URL, fetch: forbidden,
    caches: new Proxy({}, {get: forbidden}), console: new Proxy({}, {get: () => (...args) => value.logs.push(args)}),
    setTimeout(callback) { timers.set(++nextTimer, callback); return nextTimer; },
    clearTimeout(id) { timers.delete(id); }});
  vm.runInContext(workerSource, context, {filename: 'tydes-push-sw.js'});
  return {
    events, value,
    expire() { const active = [...timers.values()]; timers.clear(); active.forEach((callback) => callback()); },
    async push(payload, text) {
      let task;
      events.get('push')({data: {text: () => text ?? JSON.stringify(payload), json: () => payload}, waitUntil(promise) { task = promise; }});
      await task;
    },
    async click(data, {raw = false} = {}) {
      let task;
      const typed = raw ? data : {user_id: 'user_test', installation_id: 'installation_123456789',
        alert_id: 'alert_test', spot_id: 'spot_test', activity: 'like', ...data};
      events.get('notificationclick')({notification: {data: typed, close() { value.closed++; }}, waitUntil(promise) { task = promise; }});
      await task;
    },
  };
}

function payload(generation = GENERATION) {
  return {notification: {title: 'UNTRUSTED TITLE', body: 'UNTRUSTED BODY'}, data: {
    type: 'surf_alert', generation, installation_id: 'installation_123456789',
    user_id: 'user_test', alert_id: 'alert_test', spot_id: 'spot_test', event_id: 'event_test',
    url: 'https://evil.invalid/steal',
  }};
}
function activate(value, generation = GENERATION) {
  value.data.set('binding', {generation, phase: 'active', attempt: 'test-only-attempt'});
}

function testPayload(generation = GENERATION) {
  return {title: 'UNTRUSTED TITLE', body: 'UNTRUSTED BODY', data: {
    type: 'push_test', generation, installation_id: 'installation_123456789',
    user_id: 'user_test', event_id: 'test_123', url: 'https://evil.invalid/steal',
  }};
}

function socialPayload(activity = 'like', generation = GENERATION) {
  return {title: 'PRIVATE NAME', body: 'PRIVATE MESSAGE', data: {
    type: 'social_activity', activity, generation, installation_id: 'installation_123456789',
    user_id: 'user_test', event_id: `social_${activity}`, url: 'https://evil.invalid/steal',
    actor_name: 'PRIVATE NAME', message: 'PRIVATE MESSAGE', post_id: 'private_post',
  }};
}

test('loading the bridge is passive and never reads credentials or requests permission', () => {
  const harness = bridge();
  assert.deepEqual(harness.value.calls, []);
  assert.deepEqual(harness.value.logs, []);
});

test('plain iPhone Safari is unsupported without installing on Home Screen', async () => {
  const harness = bridge(undefined, {userAgent: 'iPhone', permission: 'default'});
  const status = JSON.parse(await harness.api.status());
  assert.equal(status.supported, false);
  assert.equal(status.needs_install, true);
  await assert.rejects(harness.api.enable(PUBLIC_KEY, GENERATION), /push_unsupported/);
  assert.deepEqual(harness.value.calls, []);
});

test('desktop-identifying iPad is also install-gated; installed iPhone is supported', async () => {
  const ipad = bridge(undefined, {platform: 'MacIntel', touchPoints: 5});
  assert.equal(JSON.parse(await ipad.api.status()).needs_install, true);
  const iphone = bridge(undefined, {userAgent: 'iPhone', installed: true});
  assert.equal(JSON.parse(await iphone.api.status()).supported, true);
});

test('insecure context and absent cross-tab serialization fail closed', async () => {
  for (const options of [{secure: false}, {noLocks: true}]) {
    const harness = bridge(undefined, options);
    assert.equal(JSON.parse(await harness.api.status()).supported, false);
    assert.deepEqual(harness.value.calls, []);
  }
});

test('permission is requested synchronously before any asynchronous enrollment work', async () => {
  const permissionGate = deferred();
  const harness = bridge(undefined, {permission: 'default', permissionGate});
  const result = harness.api.enable(PUBLIC_KEY, GENERATION);
  assert.deepEqual(harness.value.calls, ['permission']);
  permissionGate.resolve('granted');
  const subscription = JSON.parse(await result);
  assert.equal(subscription.generation, GENERATION);
  assert.equal(harness.value.calls[0], 'permission');
});

test('permission denial does not create worker, storage binding or subscription', async () => {
  const harness = bridge(undefined, {permission: 'default', permissionResult: 'denied'});
  await assert.rejects(harness.api.enable(PUBLIC_KEY, GENERATION), /push_permission_denied/);
  assert.deepEqual(harness.value.calls, ['permission']);
});

test('automatic resume cannot prompt when permission changes after the status check', async () => {
  const harness = bridge();
  const status = JSON.parse(await harness.api.status());
  assert.equal(status.permission, 'granted');
  harness.value.calls.length = 0;
  harness.root.Notification.permission = 'default';
  await assert.rejects(harness.api.enable(PUBLIC_KEY, GENERATION, false), /push_permission_denied/);
  assert.deepEqual(harness.value.calls, []);
  assert.deepEqual(harness.value.logs, []);
});

test('automatic resume with already granted permission enrolls without prompting', async () => {
  const harness = bridge();
  await harness.api.enable(PUBLIC_KEY, GENERATION, false);
  await harness.api.bind(GENERATION);
  assert.equal(harness.value.calls.includes('permission'), false);
  assert.equal(harness.value.data.get('binding').phase, 'active');
});

test('invalid generation or public key is rejected before a permission prompt', async () => {
  const harness = bridge(undefined, {permission: 'default'});
  await assert.rejects(harness.api.enable(PUBLIC_KEY, 'invalid'), /push_binding_invalid/);
  assert.throws(() => harness.api.enable('invalid', GENERATION), /push_key_unavailable/);
  assert.deepEqual(harness.value.calls, []);
});

test('subscription is not enabled until the matching authenticated bind completes', async () => {
  const harness = bridge();
  await assert.rejects(harness.api.bind(GENERATION), /push_binding_invalid/);
  await harness.api.enable(PUBLIC_KEY, GENERATION);
  const pending = JSON.parse(await harness.api.status());
  assert.equal(pending.enabled, false);
  assert.equal(pending.generation, null);
  await harness.api.bind(GENERATION);
  const active = JSON.parse(await harness.api.status());
  assert.equal(active.enabled, true);
  assert.equal(active.generation, GENERATION);
  assert.equal('endpoint' in active, false);
  assert.equal('keys' in active, false);
  await assert.rejects(harness.api.bind(GENERATION), /push_binding_invalid/);
});

test('disable clears binding, closes notifications and unsubscribes', async () => {
  const harness = bridge();
  await harness.api.enable(PUBLIC_KEY, GENERATION);
  await harness.api.bind(GENERATION);
  await harness.api.disable();
  assert.equal(harness.value.data.has('binding'), false);
  assert.equal(harness.value.current, null);
  assert.equal(harness.value.closed, 1);
  await assert.rejects(harness.api.bind(GENERATION), /push_binding_invalid/);
});

test('auth-boundary disable safely no-ops only when service workers are unavailable', async () => {
  const harness = bridge();
  delete harness.root.navigator.serviceWorker;
  delete harness.root.indexedDB;
  await harness.api.disable();
  assert.deepEqual(harness.value.calls, []);
  assert.deepEqual(harness.value.logs, []);
});

test('IDB failure cannot skip browser unsubscribe or notification dismissal', async () => {
  const harness = bridge();
  await harness.api.enable(PUBLIC_KEY, GENERATION);
  await harness.api.bind(GENERATION);
  harness.value.idbError = true;
  await assert.rejects(harness.api.disable(), /push_storage_unavailable/);
  assert.equal(harness.value.current, null);
  assert.equal(harness.value.closed, 1);
});

test('a hung IDB request times out without skipping browser unsubscribe', async () => {
  const harness = bridge();
  await harness.api.enable(PUBLIC_KEY, GENERATION);
  await harness.api.bind(GENERATION);
  harness.value.openGate = deferred();
  const disabled = harness.api.disable();
  const rejected = assert.rejects(disabled, /push_storage_unavailable/);
  await tick();
  harness.expire();
  await rejected;
  assert.equal(harness.value.current, null);
  harness.value.openGate.resolve();
  await tick(); await tick();
});

test('late blocked cleanup cannot delete a newer account binding', async () => {
  const harness = bridge();
  await harness.api.enable(PUBLIC_KEY, OLD_GENERATION);
  await harness.api.bind(OLD_GENERATION);
  const gate = harness.value.openGate = deferred();
  harness.value.openBlocked = true;
  await assert.rejects(harness.api.disable(), /push_storage_unavailable/);
  harness.value.openGate = null;
  harness.value.openBlocked = false;
  await harness.api.enable(PUBLIC_KEY, GENERATION);
  await harness.api.bind(GENERATION);
  gate.resolve();
  await tick(); await tick();
  assert.equal(harness.value.data.get('binding').generation, GENERATION);
  assert.equal(harness.value.data.get('binding').phase, 'active');
});

test('failed unsubscribe unregisters only this push worker, never a foreign worker', async () => {
  for (const own of [true, false]) {
    const harness = bridge();
    await harness.api.enable(PUBLIC_KEY, GENERATION);
    harness.value.unsubscribeFails = true;
    if (!own) harness.value.registration.active.scriptURL = 'https://tydes.io/another-worker.js';
    if (own) await harness.api.disable();
    else await assert.rejects(harness.api.disable(), /push_unsubscribe_failed/);
    assert.equal(harness.value.calls.includes('unregister'), own);
  }
});

test('an in-flight bind cannot revive a generation after account disable', async () => {
  const harness = bridge();
  await harness.api.enable(PUBLIC_KEY, GENERATION);
  harness.value.openGate = deferred();
  const binding = harness.api.bind(GENERATION);
  const rejected = assert.rejects(binding, /push_account_changed/);
  await until(() => harness.value.calls.filter((item) => item === 'idb').length >= 2);
  const disabled = harness.api.disable();
  harness.value.openGate.resolve();
  await rejected;
  await disabled;
  assert.equal(harness.value.data.has('binding'), false);
  assert.equal(harness.value.current, null);
});

test('late old subscribe is disposed before a newer account can subscribe', async () => {
  const harness = bridge();
  const gate = harness.value.subscribeGate = deferred();
  const old = harness.api.enable(PUBLIC_KEY, OLD_GENERATION);
  const rejected = assert.rejects(old, /push_account_changed/);
  await until(() => harness.value.calls.includes('subscribe'));
  const disabled = harness.api.disable();
  const next = harness.api.enable(PUBLIC_KEY, GENERATION);
  gate.resolve();
  await rejected;
  await disabled;
  await next;
  await harness.api.bind(GENERATION);
  assert.equal(harness.value.subscriptions.length, 2);
  assert.equal(harness.value.subscriptions[0].unsubscribed, true);
  assert.equal(harness.value.subscriptions[1].unsubscribed, false);
  assert.equal(harness.value.data.get('binding').generation, GENERATION);
});

test('another tab enrolling invalidates a stale first-tab bind atomically', async () => {
  const shared = world();
  const first = bridge(shared), second = bridge(shared);
  await first.api.enable(PUBLIC_KEY, OLD_GENERATION);
  await second.api.enable(PUBLIC_KEY, GENERATION);
  await assert.rejects(first.api.bind(OLD_GENERATION), /push_(account_changed|binding_invalid)/);
  await second.api.bind(GENERATION);
  assert.equal(shared.current, shared.subscriptions[1]);
  assert.equal(shared.current.unsubscribed, false);
  assert.equal(shared.data.get('binding').generation, GENERATION);
});

test('permission resolving after an enrollment timeout cannot create a subscription', async () => {
  const permissionGate = deferred();
  const harness = bridge(undefined, {permission: 'default', permissionGate});
  const result = harness.api.enable(PUBLIC_KEY, GENERATION);
  const rejected = assert.rejects(result, /push_setup_timeout/);
  harness.expire();
  await rejected;
  permissionGate.resolve('granted');
  await tick(); await tick();
  assert.deepEqual(harness.value.calls, ['permission']);
  assert.equal(harness.value.data.has('binding'), false);
});

test('late browser subscribe after a deadline is cleaned while the global lock stays held', async () => {
  const harness = bridge();
  harness.value.subscribeGate = deferred();
  const result = harness.api.enable(PUBLIC_KEY, OLD_GENERATION);
  const rejected = assert.rejects(result, /push_setup_timeout/);
  await until(() => harness.value.calls.includes('subscribe'));
  harness.expire();
  await rejected;
  const next = harness.api.enable(PUBLIC_KEY, GENERATION);
  harness.value.subscribeGate.resolve();
  await next;
  await harness.api.bind(GENERATION);
  assert.equal(harness.value.subscriptions[0].unsubscribed, true);
  assert.equal(harness.value.subscriptions[1].unsubscribed, false);
});

test('account-boundary storage events disable without reading any token value', async () => {
  const harness = bridge();
  await harness.api.enable(PUBLIC_KEY, GENERATION);
  await harness.api.bind(GENERATION);
  harness.events.get('storage')({key: 'tydes_access_token', get newValue() { throw new Error('Must not read token'); }});
  await tick();
  await harness.value.lockTail;
  assert.equal(harness.value.data.has('binding'), false);
  assert.equal(harness.value.current, null);
  assert.deepEqual(harness.value.logs, []);
});

test('provider error messages are sanitized and never logged', async () => {
  const harness = bridge();
  harness.value.subscribeError = new Error('SECRET ENDPOINT AND KEY');
  await assert.rejects(harness.api.enable(PUBLIC_KEY, GENERATION), (error) => error.message === 'push_setup_failed');
  assert.deepEqual(harness.value.logs, []);
  assert.equal(harness.value.data.has('binding'), false);
});

test('worker has no fetch handler, no network/cache access, and ignores injected presentation fields', async () => {
  const harness = worker();
  activate(harness.value);
  await harness.push(payload());
  assert.equal(harness.events.has('fetch'), false);
  assert.equal(harness.value.shown.length, 1);
  const notification = harness.value.shown[0];
  assert.equal(notification.title, 'TYDES surf alert');
  assert.equal(notification.options.body, 'Conditions match one of your surf alerts. Open TYDES to review.');
  assert.equal(notification.options.icon, '/icons/tydes-app-192.png');
  assert.equal(notification.options.renotify, false);
  assert.equal(JSON.stringify(notification).includes('UNTRUSTED'), false);
  assert.equal(JSON.stringify(notification).includes('evil.invalid'), false);
  assert.equal((notification.title + notification.options.body).includes('user_test'), false);
  assert.deepEqual(harness.value.logs, []);
});

test('stale or not-yet-confirmed bindings never display', async () => {
  const harness = worker();
  activate(harness.value, OLD_GENERATION);
  await harness.push(payload());
  harness.value.data.set('binding', {generation: GENERATION, phase: 'pending'});
  await harness.push(payload());
  harness.value.data.delete('binding');
  await harness.push(payload());
  assert.equal(harness.value.shown.length, 0);
});

test('diagnostic push uses truthful fixed wording without requiring a fake forecast', async () => {
  const harness = worker();
  activate(harness.value);
  await harness.push(testPayload());
  assert.equal(harness.value.shown.length, 1);
  const notification = harness.value.shown[0];
  assert.equal(notification.title, 'TYDES notification test');
  assert.equal(notification.options.body, 'This is a test notification. No surf conditions were evaluated.');
  assert.equal(notification.options.tag, 'tydes-test-test_123');
  assert.equal(notification.options.data.type, 'push_test');
  assert.equal(JSON.stringify(notification).includes('UNTRUSTED'), false);
  assert.equal((notification.title + notification.options.body).includes('user_test'), false);
  assert.equal(JSON.stringify(notification).includes('evil.invalid'), false);
  assert.deepEqual(harness.value.logs, []);
});

test('diagnostic push still rejects unknown types, invalid IDs and inactive generations', async () => {
  const harness = worker();
  activate(harness.value);
  for (const change of [{type: 'message'}, {user_id: '<user>'}, {event_id: null}, {installation_id: 'short'}, {generation: OLD_GENERATION}]) {
    await harness.push({data: {...testPayload().data, ...change}});
  }
  harness.value.data.set('binding', {generation: GENERATION, phase: 'pending'});
  await harness.push(testPayload());
  harness.value.data.delete('binding');
  await harness.push(testPayload());
  assert.equal(harness.value.shown.length, 0);
});

test('diagnostic notification tap keeps the fixed authenticated Alerts route', async () => {
  const harness = worker();
  activate(harness.value);
  await harness.click({type: 'push_test', generation: GENERATION, event_id: 'test_123', url: 'https://evil.invalid/steal'});
  assert.deepEqual(harness.value.opened, ['https://tydes.io/?tydes_push_open=test_123#/alerts']);
  activate(harness.value, OLD_GENERATION);
  await harness.click({type: 'push_test', generation: GENERATION, event_id: 'test_123'});
  assert.equal(harness.value.opened.length, 1);
});

test('all social activities show fixed private-safe copy without trusting presentation fields', async () => {
  const harness = worker();
  activate(harness.value);
  for (const activity of ['like', 'repost', 'event', 'follow', 'comment', 'reply']) {
    await harness.push(socialPayload(activity));
  }
  assert.equal(harness.value.shown.length, 6);
  for (const notification of harness.value.shown) {
    assert.equal(notification.title, 'TYDES activity');
    assert.equal(notification.options.body, 'You have new activity in TYDES. Open Notifications to review.');
    assert.equal(notification.options.data.type, 'social_activity');
    assert.equal(JSON.stringify(notification).includes('PRIVATE'), false);
    assert.equal((notification.title + notification.options.body).includes('user_test'), false);
    assert.equal(JSON.stringify(notification).includes('private_post'), false);
    assert.equal(JSON.stringify(notification).includes('evil.invalid'), false);
  }
  assert.deepEqual(harness.value.logs, []);
});

test('message notification describes sender without text and opens only Messages', async () => {
  const harness = worker();
  activate(harness.value);
  const source = {...socialPayload('message'), body: '@ty sent you a message.'};
  await harness.push(source);
  assert.equal(harness.value.shown[0].options.body, '@ty sent you a message.');
  await harness.click(harness.value.shown[0].options.data, {raw: true});
  assert.match(harness.value.opened[0], /#\/messages$/);
});

test('social push rejects unknown categories, IDs and inactive or stale bindings', async () => {
  const harness = worker();
  activate(harness.value);
  for (const activity of [null, '', 'unknown_message_type', 'LIKE', '../settings']) {
    await harness.push(socialPayload(activity));
  }
  for (const change of [{user_id: null}, {event_id: '<event>'}, {installation_id: 'short'}, {generation: OLD_GENERATION}]) {
    await harness.push({data: {...socialPayload().data, ...change}});
  }
  harness.value.data.set('binding', {generation: GENERATION, phase: 'pending'});
  await harness.push(socialPayload());
  harness.value.data.delete('binding');
  await harness.push(socialPayload());
  assert.equal(harness.value.shown.length, 0);
});

test('social taps open only the fixed same-origin Notifications inbox', async () => {
  const harness = worker();
  activate(harness.value);
  await harness.click({type: 'social_activity', generation: GENERATION, event_id: 'social_event_123', url: 'https://evil.invalid/steal'});
  assert.deepEqual(harness.value.opened, ['https://tydes.io/?tydes_push_open=social_event_123#/notifications']);
  harness.value.windows = [{url: 'https://tydes.io/#/feed', async navigate(url) { harness.value.navigated.push(url); }, async focus() { harness.value.focused.push(true); }}];
  await harness.click({type: 'social_activity', generation: GENERATION, event_id: 'social_event_456', url: '/#/messages'});
  assert.deepEqual(harness.value.navigated, ['https://tydes.io/?tydes_push_open=social_event_456#/notifications']);
  assert.deepEqual(harness.value.focused, [true]);
});

test('unknown notification types and stale social taps cannot navigate', async () => {
  const harness = worker();
  activate(harness.value);
  await harness.click({generation: GENERATION});
  await harness.click({type: 'message', generation: GENERATION, event_id: 'event_test'});
  activate(harness.value, OLD_GENERATION);
  await harness.click({type: 'social_activity', generation: GENERATION, event_id: 'event_test'});
  assert.deepEqual(harness.value.opened, []);
  assert.deepEqual(harness.value.navigated, []);
});

test('worker IDB open and transaction failures fail closed', async () => {
  for (const field of ['idbError', 'transactionError']) {
    const harness = worker();
    activate(harness.value);
    harness.value[field] = true;
    await harness.push(payload());
    assert.equal(harness.value.shown.length, 0);
  }
});

test('blocked worker storage fails closed even if the old open request later succeeds', async () => {
  const harness = worker();
  activate(harness.value);
  harness.value.openBlocked = true;
  const gate = harness.value.openGate = deferred();
  await harness.push(payload());
  gate.resolve();
  await tick(); await tick();
  assert.equal(harness.value.shown.length, 0);
});

test('unresolved worker storage is bounded and cannot display after its deadline', async () => {
  const harness = worker();
  activate(harness.value);
  const gate = harness.value.openGate = deferred();
  const pushing = harness.push(payload());
  await tick();
  harness.expire();
  await pushing;
  gate.resolve();
  await tick(); await tick();
  assert.equal(harness.value.shown.length, 0);
});

test('worker rejects malformed, oversized and identifier-injection payloads', async () => {
  const harness = worker();
  activate(harness.value);
  for (const value of [null, {}, {data: {...payload().data, spot_id: '<script>'}}, {data: {...payload().data, generation: 'bad'}}]) {
    await harness.push(value);
  }
  await harness.push(payload(), 'x'.repeat(4097));
  assert.equal(harness.value.shown.length, 0);
});

test('notification taps use the fixed same-origin Alerts route, ignoring payload URL', async () => {
  const harness = worker();
  activate(harness.value);
  await harness.click({type: 'surf_alert', generation: GENERATION, event_id: 'event_test', url: 'https://evil.invalid/steal'});
  assert.deepEqual(harness.value.opened, ['https://tydes.io/?tydes_push_open=event_test#/alerts']);
  assert.equal(harness.value.closed, 1);
});

test('notification tap navigates/focuses only a same-origin existing window', async () => {
  const harness = worker();
  activate(harness.value);
  harness.value.windows = [
    {url: 'https://evil.invalid', navigate() { throw new Error('Cross-origin navigation forbidden'); }},
    {url: 'https://tydes.io/#/feed', async navigate(url) { harness.value.navigated.push(url); }, async focus() { harness.value.focused.push(true); }},
  ];
  await harness.click({type: 'surf_alert', generation: GENERATION, event_id: 'event_test', url: 'javascript:alert(1)'});
  assert.deepEqual(harness.value.navigated, ['https://tydes.io/?tydes_push_open=event_test#/alerts']);
  assert.deepEqual(harness.value.focused, [true]);
  assert.deepEqual(harness.value.opened, []);
});

test('social tap wakes the destination after navigation, never the outgoing document', async () => {
  const value = world();
  activate(value);
  const push = worker(value);
  const order = [];
  const destination = {
    async focus() { order.push('focus'); },
    postMessage() { order.push('wake'); },
  };
  value.windows = [{
    url: 'https://tydes.io/#/profile',
    postMessage() { throw new Error('Outgoing document must not consume the intent'); },
    async navigate(url) {
      assert.match(url, /#\/notifications$/);
      order.push('navigate');
      return destination;
    },
  }];
  const source = socialPayload();
  await push.push(source);
  await push.click(value.shown[0].options.data, {raw: true});
  assert.deepEqual(order, ['navigate', 'focus', 'wake']);
  const open = JSON.parse(await bridge(value).api.takePendingOpen());
  assert.equal(open.event_id, source.data.event_id);
});

test('stale, pending, or missing bindings cannot navigate after notification tap', async () => {
  const harness = worker();
  activate(harness.value, OLD_GENERATION);
  await harness.click({type: 'surf_alert', generation: GENERATION, event_id: 'event_test'});
  harness.value.data.set('binding', {generation: GENERATION, phase: 'pending'});
  await harness.click({type: 'surf_alert', generation: GENERATION, event_id: 'event_test'});
  harness.value.data.delete('binding');
  await harness.click({type: 'surf_alert', generation: GENERATION, event_id: 'event_test'});
  assert.deepEqual(harness.value.opened, []);
  assert.deepEqual(harness.value.navigated, []);
});

test('explicit push tap navigates a new document even from Alerts with Profile and a settings modal retained', async () => {
  const harness = worker();
  activate(harness.value);
  const ui = {url: 'https://tydes.io/#/alerts', tab: 'Profile', modal: 'Push notifications', documentLoads: 0};
  harness.value.windows = [{
    get url() { return ui.url; },
    async navigate(url) {
      const previous = new URL(ui.url);
      const next = new URL(url);
      if (previous.pathname !== next.pathname || previous.search !== next.search) {
        ui.documentLoads++;
        ui.modal = null;
        ui.tab = next.hash === '#/alerts' ? 'Alerts' : 'Notifications';
      }
      ui.url = url;
    },
    async focus() { harness.value.focused.push(true); },
  }];
  await harness.click({type: 'push_test', generation: GENERATION, event_id: 'test_first'});
  assert.equal(ui.documentLoads, 1);
  assert.equal(ui.tab, 'Alerts');
  assert.equal(ui.modal, null);
  ui.tab = 'Profile';
  ui.modal = 'Push notifications';
  await harness.click({type: 'push_test', generation: GENERATION, event_id: 'test_second'});
  assert.equal(ui.documentLoads, 2);
  assert.equal(ui.tab, 'Alerts');
  assert.equal(ui.modal, null);
  assert.equal(new URL(ui.url).searchParams.get('tydes_push_open'), 'test_second');
});

test('notification click rejects missing or injected event IDs before any navigation', async () => {
  const harness = worker();
  activate(harness.value);
  for (const eventId of [null, undefined, '../settings', 'https://evil.invalid', 'x'.repeat(161)]) {
    await harness.click({type: 'push_test', generation: GENERATION, event_id: eventId});
  }
  assert.deepEqual(harness.value.opened, []);
  assert.deepEqual(harness.value.navigated, []);
});

test('active worker handshake proves the running revision, not the registered script URL', async () => {
  const harness = bridge();
  const status = JSON.parse(await harness.api.status());
  assert.equal(status.bridge_version, PUSH_VERSION);
  assert.equal(status.worker_version, PUSH_VERSION);
  assert.equal(status.worker_ready, true);
  assert.equal(harness.value.calls.filter((call) => call === 'workerVersion').length, 1);
  await harness.api.status();
  assert.equal(harness.value.calls.filter((call) => call === 'workerVersion').length, 1);
  // The same URL can now refer to an older/different active worker object.
  harness.value.registration.active = harness.value.worker('old-script');
  const stale = JSON.parse(await harness.api.status());
  assert.equal(stale.worker_ready, false);
  assert.equal(stale.worker_version, null);
  assert.equal(stale.enabled, false);
});

test('outdated worker is updated and handshaken before enrollment can succeed', async () => {
  const value = world();
  value.registration.active = value.worker('old-script');
  value.updateVersion = PUSH_VERSION;
  const harness = bridge(value);
  const status = JSON.parse(await harness.api.status());
  assert.equal(status.worker_ready, true);
  assert.equal(value.calls.includes('workerUpdate'), true);
  assert.equal(value.calls.filter((call) => call === 'workerVersion').length, 2);
  await harness.api.enable(PUBLIC_KEY, GENERATION);
  await harness.api.bind(GENERATION);
  assert.equal(JSON.parse(await harness.api.status()).enabled, true);
});

test('a silent or foreign worker never declares current readiness or enrolls', async () => {
  for (const foreign of [false, true]) {
    const value = world();
    if (foreign) value.registration.active.scriptURL = 'https://tydes.io/foreign-worker.js';
    else value.silentWorker = true;
    const harness = bridge(value);
    const checking = harness.api.status();
    await tick(); await tick();
    harness.expire();
    const status = JSON.parse(await checking);
    assert.equal(status.worker_ready, false);
    assert.equal(status.worker_version, null);
    assert.equal(status.enabled, false);
    assert.equal(value.subscriptions.length, 0);
  }
});

test('worker version response is request-bound and contains no subscription or binding data', async () => {
  const harness = worker();
  const responses = [];
  harness.events.get('message')({data: {type: 'tydes-push-version', request_id: 'request_1234567890'}, ports: [{postMessage(value) { responses.push(value); }}]});
  assert.deepEqual(JSON.parse(JSON.stringify(responses)), [{type: 'tydes-push-version', request_id: 'request_1234567890', worker_version: PUSH_VERSION}]);
  harness.events.get('message')({data: {type: 'tydes-push-version', request_id: '../secret'}, ports: [{postMessage() { throw new Error('invalid nonce'); }}]});
});

for (const navigation of ['no-op', 'rejected']) {
  test(`typed tap intent survives ${navigation} window navigation and can be read after a missed wake-up`, async () => {
    const value = world();
    const app = bridge(value);
    const push = worker(value);
    activate(value);
    const wakeSignals = [];
    value.windows = [{
      url: 'https://tydes.io/#/alerts',
      postMessage(signal) {
        assert.ok(value.data.get('binding').pending_open, 'intent must commit before wake-up');
        wakeSignals.push(signal);
      },
      async navigate() { if (navigation === 'rejected') throw new Error('Safari restored existing window'); },
      async focus() { value.focused.push(true); },
    }];
    await push.click({...testPayload().data, url: 'https://evil.invalid/private'});
    assert.deepEqual(JSON.parse(JSON.stringify(wakeSignals)), [{type: 'tydes-push-open'}]);
    assert.deepEqual(value.focused, [true]);
    const first = JSON.parse(await app.api.takePendingOpen());
    assert.equal(first.type, 'push_test');
    assert.equal(first.user_id, 'user_test');
    assert.equal(first.event_id, 'test_123');
    assert.equal(typeof first.stored_at, 'string');
    assert.equal(JSON.stringify(first).includes('evil.invalid'), false);
    assert.equal(JSON.stringify(first).includes('PRIVATE'), false);
    assert.deepEqual(JSON.parse(await app.api.takePendingOpen()), first, 'reading must not consume');
    // The wake-up was missed while suspended; focus/pageshow still request a
    // bounded metadata recheck without rotating an enrollment generation.
    app.events.get('focus')({});
    app.events.get('pageshow')({});
    assert.equal(value.calls.filter((call) => call === 'wake:tydes-push-open').length, 2);
    await app.api.acknowledgeOpen(first.event_id, first.generation);
    assert.equal(await app.api.takePendingOpen(), 'null');
    assert.equal(value.data.get('binding').generation, GENERATION);
  });
}

test('only the selected tap window is woken so another tab cannot consume its intent', async () => {
  for (const source of [testPayload(), payload(), socialPayload()]) {
    const value = world();
    activate(value);
    const selected = bridge(value);
    const nonselected = bridge(value);
    const push = worker(value);
    const wakes = [];
    let nonselectedReads = 0;
    value.windows = [{
      url: 'https://tydes.io/#/alerts',
      postMessage(signal) { wakes.push(signal); },
      async navigate(url) { value.navigated.push(url); /* Safari may retain this document. */ },
      async focus() { value.focused.push('selected'); },
    }, {
      url: 'https://tydes.io/#/profile',
      postMessage() {
        // A broadcast would start this competing consumer before the selected
        // PWA's resume read and allow it to acknowledge the shared tap intent.
        nonselectedReads++;
        void nonselected.api.takePendingOpen().then(async (raw) => {
          const open = JSON.parse(raw);
          if (open) await nonselected.api.acknowledgeOpen(open.event_id, open.generation);
        });
      },
      async navigate() { throw new Error('Nonselected window must not navigate'); },
      async focus() { throw new Error('Nonselected window must not focus'); },
    }];
    await push.push(source);
    await push.click(value.shown[0].options.data, {raw: true});
    await tick(); await tick();
    assert.equal(nonselectedReads, 0);
    assert.deepEqual(JSON.parse(JSON.stringify(wakes)), [{type: 'tydes-push-open'}]);
    assert.deepEqual(value.focused, ['selected']);
    const open = JSON.parse(await selected.api.takePendingOpen());
    assert.equal(open.event_id, source.data.event_id);
    assert.equal(open.type, source.data.type);
    await selected.api.acknowledgeOpen(open.event_id, open.generation);
    assert.equal(await selected.api.takePendingOpen(), 'null');
  }
});

test('an explicit tap wake reaches the hidden selected app after persistence', async () => {
  const value = world();
  activate(value);
  const app = bridge(value, {userAgent: 'iPhone', installed: true});
  const push = worker(value);
  const wakes = [];
  // The OS can resume the PWA before notificationclick commits. Its first
  // resume read is empty; the explicit worker signal must not be lost merely
  // because Safari still reports this selected document as hidden.
  assert.equal(await app.api.takePendingOpen(), 'null');
  app.root.document.visibilityState = 'hidden';
  app.root.dispatchEvent = (event) => {
    assert.ok(value.data.get('binding').pending_open, 'intent commits before the explicit wake');
    wakes.push({type: event.type, visibility: app.root.document.visibilityState});
  };
  value.windows = [{
    url: 'https://tydes.io/#/alerts',
    postMessage(signal) {
      app.serviceWorkerEvents.get('message')({data: signal, origin: 'https://tydes.io', source: value.registration.active});
    },
    async navigate() { /* A restored standalone window may ignore navigation. */ },
    async focus() { /* Focus may not produce a later visibility event. */ },
  }];
  await push.push(testPayload());
  await push.click(value.shown[0].options.data, {raw: true});
  assert.deepEqual(wakes, [{type: 'tydes-push-open', visibility: 'hidden'}]);
  const open = JSON.parse(await app.api.takePendingOpen());
  assert.equal(open.type, 'push_test');
  assert.equal(open.event_id, 'test_123');
  assert.equal(open.generation, GENERATION);
  assert.equal(value.data.get('binding').phase, 'active');
});

test('pending social and surf intents preserve only their typed routing IDs', async () => {
  for (const source of [socialPayload('event'), payload()]) {
    const value = world();
    activate(value);
    const push = worker(value);
    await push.push(source);
    const shown = value.shown[0];
    await push.click(shown.options.data, {raw: true});
    const result = JSON.parse(await bridge(value).api.takePendingOpen());
    assert.equal(result.type, source.data.type);
    assert.equal(JSON.stringify(result).includes('PRIVATE'), false);
    assert.equal(JSON.stringify(result).includes('UNTRUSTED'), false);
    assert.equal(JSON.stringify(result).includes('evil.invalid'), false);
    assert.equal(result.activity, source.data.type === 'social_activity' ? 'event' : undefined);
    assert.equal(result.spot_id, source.data.type === 'surf_alert' ? 'spot_test' : undefined);
  }
});

test('exact acknowledgement cannot erase a newer event or a different generation', async () => {
  const value = world();
  activate(value);
  const push = worker(value);
  const app = bridge(value);
  await push.click(testPayload().data);
  await app.api.acknowledgeOpen('another_event', GENERATION);
  assert.equal(JSON.parse(await app.api.takePendingOpen()).event_id, 'test_123');
  await app.api.acknowledgeOpen('test_123', OLD_GENERATION);
  assert.equal(JSON.parse(await app.api.takePendingOpen()).event_id, 'test_123');
  await push.click({...testPayload().data, event_id: 'newer_event'});
  await app.api.acknowledgeOpen('test_123', GENERATION);
  assert.equal(JSON.parse(await app.api.takePendingOpen()).event_id, 'newer_event');
  await app.api.acknowledgeOpen('newer_event', GENERATION);
  await app.api.acknowledgeOpen('newer_event', GENERATION);
  assert.equal(await app.api.takePendingOpen(), 'null');
});

test('expired, future, malformed and old-generation pending intents fail closed', async () => {
  const value = world();
  const app = bridge(value);
  for (const change of [{stored_at: Date.now() - 120001}, {stored_at: Date.now() + 10000}, {stored_at: 'not a number'},
    {generation: OLD_GENERATION}, {user_id: '../account'}, {installation_id: 'short'}, {type: 'unknown'}]) {
    activate(value);
    value.data.set('binding', {...value.data.get('binding'), pending_open: {...testPayload().data, stored_at: Date.now(), ...change}});
    assert.equal(await app.api.takePendingOpen(), 'null');
    assert.equal(value.data.get('binding').pending_open, undefined);
  }
});

test('logout clears pending intent and a stale read cannot revive it', async () => {
  const value = world();
  activate(value);
  const app = bridge(value);
  await worker(value).click(testPayload().data);
  const gate = value.openGate = deferred();
  const reading = app.api.takePendingOpen();
  const rejected = assert.rejects(reading, /push_account_changed/);
  await tick();
  const disabling = app.api.disable();
  gate.resolve();
  await rejected;
  await disabling;
  assert.equal(value.data.has('binding'), false);
  assert.equal(await app.api.takePendingOpen(), 'null');
});

test('click persistence failure does not pretend to navigate and old banners cannot fabricate a binding', async () => {
  for (const field of ['idbError', 'transactionError']) {
    const value = world();
    activate(value);
    value[field] = true;
    await worker(value).click(testPayload().data);
    assert.equal(value.data.get('binding').pending_open, undefined);
    assert.deepEqual(value.opened, []);
    assert.deepEqual(value.focused, []);
  }
  const value = world();
  activate(value);
  await worker(value).click({type: 'push_test', generation: GENERATION, event_id: 'test_123'}, {raw: true});
  assert.equal(value.data.get('binding').pending_open, undefined);
  assert.deepEqual(value.opened, []);
});

test('wake-up events carry no payload and only owned service-worker signals are accepted', async () => {
  const harness = bridge();
  const received = harness.serviceWorkerEvents.get('message');
  for (const origin of ['https://evil.invalid', '']) {
    received({data: {type: 'tydes-push-open'}, origin, source: harness.value.registration.active});
  }
  received({data: {type: 'tydes-push-open'}, origin: 'https://tydes.io', source: {scriptURL: 'https://tydes.io/foreign.js'}});
  assert.equal(harness.value.calls.includes('wake:tydes-push-open'), false);
  received({data: {type: 'tydes-push-open', url: 'https://evil.invalid', message: 'PRIVATE'}, origin: 'https://tydes.io', source: harness.value.registration.active});
  harness.documentEvents.get('visibilitychange')();
  harness.root.document.visibilityState = 'hidden';
  harness.documentEvents.get('visibilitychange')();
  assert.equal(harness.value.calls.filter((call) => call === 'wake:tydes-push-open').length, 2);
  assert.deepEqual(harness.value.logs, []);
});

test('late updatefound activation is handshaken before reporting current readiness', async () => {
  const value = world();
  value.registration.active = value.worker('old-script');
  value.updateVersion = PUSH_VERSION;
  value.delayedUpdate = true;
  const harness = bridge(value);
  let completed = false;
  const checking = harness.api.status().then((status) => { completed = true; return JSON.parse(status); });
  await until(() => typeof value.activateUpdate === 'function');
  assert.equal(completed, false);
  assert.equal(value.subscriptions.length, 0);
  value.activateUpdate();
  assert.equal((await checking).worker_ready, true);
  assert.equal(value.calls.filter((call) => call === 'workerVersion').length, 2);
});

test('a click transaction that times out cannot write an intent after its deadline', async () => {
  const value = world();
  activate(value);
  const gate = value.transactionGate = deferred();
  const harness = worker(value);
  const clicking = harness.click(testPayload().data);
  await tick(); await tick();
  harness.expire();
  await clicking;
  gate.resolve();
  await tick(); await value.txTail;
  assert.equal(value.data.get('binding').pending_open, undefined);
  assert.deepEqual(value.opened, []);
  assert.deepEqual(value.focused, []);
});

test('pending read storage failures never acknowledge or disclose an intent', async () => {
  for (const field of ['idbError', 'transactionError']) {
    const value = world();
    activate(value);
    await worker(value).click(testPayload().data);
    const saved = structuredClone(value.data.get('binding').pending_open);
    value[field] = true;
    await assert.rejects(bridge(value).api.takePendingOpen(), /push_storage_unavailable/);
    assert.deepEqual(value.data.get('binding').pending_open, saved);
    assert.deepEqual(value.logs, []);
  }
});

test('same-account cold restore preserves binding so a later real click is still accepted', async () => {
  const value = world();
  const original = bridge(value);
  await original.api.enable(PUBLIC_KEY, GENERATION);
  await original.api.bind(GENERATION);
  const push = worker(value);
  await push.push(testPayload());
  const banner = value.shown[0];
  const before = structuredClone(value.data.get('binding'));
  const subscription = value.current;
  const cold = bridge(value);
  assert.equal(await cold.api.takePendingOpen(), 'null', 'iOS can resume before notificationclick commits');
  const resumed = JSON.parse(await cold.api.restore(PUBLIC_KEY, GENERATION));
  assert.equal(resumed.generation, GENERATION);
  assert.equal(resumed.endpoint, subscription.endpoint);
  assert.equal(value.current, subscription);
  assert.deepEqual(value.data.get('binding'), before);
  assert.equal(value.closed, 0);
  assert.equal(value.calls.some((call) => call.startsWith('unsubscribe:')), false);
  assert.equal(value.calls.filter((call) => call === 'subscribe').length, 1);
  await push.click(banner.options.data, {raw: true});
  const pending = JSON.parse(await cold.api.takePendingOpen());
  assert.equal(pending.event_id, 'test_123');
  assert.equal(pending.generation, GENERATION);
  assert.equal(value.opened.length, 1);
});

test('restore never resets a pending click or changes the phase/generation', async () => {
  const value = world();
  const app = bridge(value);
  await app.api.enable(PUBLIC_KEY, GENERATION);
  await app.api.bind(GENERATION);
  await worker(value).click(testPayload().data);
  const before = structuredClone(value.data.get('binding'));
  const calls = value.calls.length;
  for (let index = 0; index < 2; index++) {
    assert.notEqual(await app.api.restore(PUBLIC_KEY, GENERATION), 'null');
    assert.deepEqual(value.data.get('binding'), before);
  }
  assert.equal(value.calls.slice(calls).includes('subscribe'), false);
  assert.equal(value.calls.slice(calls).includes('permission'), false);
  assert.equal(value.calls.slice(calls).some((call) => call.startsWith('unsubscribe:')), false);
});

test('restore rejects wrong generations and changed public keys without mutating existing state', async () => {
  const value = world();
  const app = bridge(value);
  await app.api.enable(PUBLIC_KEY, GENERATION);
  await app.api.bind(GENERATION);
  const before = structuredClone(value.data.get('binding'));
  const subscription = value.current;
  const anotherKey = createECDH('prime256v1').generateKeys().toString('base64url');
  assert.equal(await app.api.restore(PUBLIC_KEY, OLD_GENERATION), 'null');
  assert.equal(await app.api.restore(anotherKey, GENERATION), 'null');
  assert.deepEqual(value.data.get('binding'), before);
  assert.equal(value.current, subscription);
  value.current.options.applicationServerKey = null;
  assert.equal(await app.api.restore(PUBLIC_KEY, GENERATION), 'null', 'unverifiable application keys cannot be restored');
  assert.deepEqual(value.data.get('binding'), before);
});

test('restore never prompts permission or replaces absent, pending or disabled bindings', async () => {
  const app = bridge(undefined, {permission: 'default'});
  assert.equal(await app.api.restore(PUBLIC_KEY, GENERATION), 'null');
  assert.equal(app.value.calls.includes('permission'), false);
  for (const binding of [null, {generation: GENERATION, phase: 'pending'}]) {
    const value = world();
    if (binding) value.data.set('binding', binding);
    const before = structuredClone(value.data.get('binding'));
    assert.equal(await bridge(value).api.restore(PUBLIC_KEY, GENERATION), 'null');
    assert.deepEqual(value.data.get('binding'), before);
    assert.equal(value.calls.includes('subscribe'), false);
  }
});

test('transient restore failures leave the live subscription and pending click intact', async () => {
  const value = world();
  const app = bridge(value);
  await app.api.enable(PUBLIC_KEY, GENERATION);
  await app.api.bind(GENERATION);
  await worker(value).click(testPayload().data);
  const before = structuredClone(value.data.get('binding'));
  const subscription = value.current;
  value.getError = new Error('SECRET ENDPOINT');
  await assert.rejects(app.api.restore(PUBLIC_KEY, GENERATION), (error) => error.message === 'push_setup_failed');
  assert.equal(value.current, subscription);
  assert.deepEqual(value.data.get('binding'), before);
  assert.deepEqual(value.logs, []);
});

test('logout during a delayed restore cannot restore the previous account binding', async () => {
  const value = world();
  const app = bridge(value);
  await app.api.enable(PUBLIC_KEY, GENERATION);
  await app.api.bind(GENERATION);
  const gate = value.getGate = deferred();
  const before = value.calls.filter((call) => call === 'getSubscription').length;
  const restoring = app.api.restore(PUBLIC_KEY, GENERATION);
  const rejected = assert.rejects(restoring, /push_account_changed/);
  await until(() => value.calls.filter((call) => call === 'getSubscription').length > before);
  const logout = app.api.disable();
  gate.resolve();
  await rejected;
  await logout;
  assert.equal(value.data.has('binding'), false);
  assert.equal(value.current, null);
  assert.equal(await app.api.restore(PUBLIC_KEY, GENERATION), 'null');
});
