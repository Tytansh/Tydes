import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { gzipSync } from 'node:zlib';

// Validate hint destinations against the generated manifest, not a second
// hard-coded font list. Browser QA separately verifies actual fetch reuse.
export function verifyStartupAssetHints(html, fontManifest, { template = false } = {}) {
  const preloads = [...html.matchAll(/<link\b([^>]*)>/gi)]
    .map(([, attributes]) => Object.fromEntries(
      [...attributes.matchAll(/([\w-]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?/g)]
        .map(([, name, doubleQuoted, singleQuoted, unquoted]) => [
          name.toLowerCase(), doubleQuoted ?? singleQuoted ?? unquoted ?? '',
        ]),
    ))
    .filter(attributes => attributes.rel === 'preload');
  const expected = [
    'assets/assets/branding/tydes-wave-blue-256.png',
    'assets/FontManifest.json',
    'assets/AssetManifest.bin.json',
    ...fontManifest.flatMap(family => family.fonts.map(font => `assets/${font.asset}`)),
  ];
  for (const asset of expected) {
    const matches = preloads.filter(attributes => attributes.href === asset);
    assert.equal(matches.length, 1, `Expected one startup preload for ${asset}.`);
    assert.equal(matches[0].as, 'fetch', `Flutter fetch preload has wrong destination: ${asset}.`);
    assert.equal(matches[0].crossorigin, 'anonymous', `Flutter fetch preload has wrong credentials mode: ${asset}.`);
  }
  assert(!/<script\b[^>]*src\s*=\s*["']flutter_bootstrap\.js["']/i.test(html),
    'Bootstrap must be inlined, not requested as a separate script.');
  if (template) {
    assert.equal(html.match(/\{\{flutter_bootstrap_js\}\}/g)?.length, 1,
      'Expected one supported Flutter bootstrap token.');
  } else {
    assert(!html.includes('{{flutter_bootstrap_js}}'), 'Bootstrap template was not expanded.');
    assert(html.includes('_flutter.loader.load('), 'Built HTML is missing the Flutter bootstrap.');
  }
  return expected;
}

// Both public and signed-in map entrypoints must stay out of the first bundle.
// These existing UI strings are retained in compiled code, unlike class names.
export function verifyDeferredMapCode(main, chunks) {
  const markers = [
    'Tap a pin to explore a break or a host photo to see events.',
    'Show saved spots only',
    'Popular spots',
  ];
  for (const marker of markers) {
    assert(!main.includes(marker), `Map code returned to the initial bundle: ${marker}`);
  }
  const mapChunks = chunks.filter(chunk => markers.every(marker => chunk.source.includes(marker)));
  assert.equal(mapChunks.length, 1, 'Both map entrypoints must share one deferred map chunk.');
  return mapChunks.map(chunk => chunk.file);
}

export function verifyDeferredAdminCode(main, chunks) {
  const markers = ['TYDES admin', 'Review reports and take action without exposing passwords.'];
  for (const marker of markers) {
    assert(!main.includes(marker), `Admin tools returned to the initial bundle: ${marker}`);
  }
  const adminChunks = chunks.filter(chunk => markers.every(marker => chunk.source.includes(marker)));
  assert.equal(adminChunks.length, 1, 'Admin tools must share one deferred chunk.');
  return adminChunks.map(chunk => chunk.file);
}

export function verifyDeferredComposerCode(main, chunks) {
  const markers = [
    'Saved posts stay here while the app is open.',
    'Choose an event spot and date before posting.',
    'Could not add one photo. Try another image.',
  ];
  for (const marker of markers) {
    assert(!main.includes(marker), `Post composer returned to the initial bundle: ${marker}`);
  }
  const composerChunks = chunks.filter(chunk => markers.every(marker => chunk.source.includes(marker)));
  assert.equal(composerChunks.length, 1, 'Post composer must share one deferred chunk.');
  return composerChunks.map(chunk => chunk.file);
}

export function verifyDeferredPushCode(main, chunks) {
  const markers = [
    'Closed-app surf alerts are enabled for this account on this device.',
    'Message text, photos and videos are never included in notifications. Muted chats do not send notifications.',
  ];
  for (const marker of markers) {
    assert(!main.includes(marker), `Push settings returned to the initial bundle: ${marker}`);
  }
  const pushChunks = chunks.filter(chunk => markers.every(marker => chunk.source.includes(marker)));
  assert.equal(pushChunks.length, 1, 'Push settings must stay in one deferred feature chunk.');
  return pushChunks.map(chunk => chunk.file);
}

// Repeatable release-size guard. Browser timings/FPS are measured separately;
// neither bundle size nor widget counts are substitutes for frame profiling.
if (process.argv[1] && import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href) {
  const directory = path.resolve(process.argv[2] || 'build/web');
  const main = fs.readFileSync(path.join(directory, 'main.dart.js'));
  const html = fs.readFileSync(path.join(directory, 'index.html'), 'utf8');
  const fontManifest = JSON.parse(fs.readFileSync(path.join(directory, 'assets/FontManifest.json'), 'utf8'));
  const startupFetchPreloads = verifyStartupAssetHints(html, fontManifest);
  const chunks = fs.readdirSync(directory).filter(name => name.endsWith('.part.js'));
  // Recovery/scroll guards add a small amount of raw code. Event chat is now
  // deferred, so this release's actual gzipped startup transfer is smaller.
  // Preserve the compressed ceiling; allow only 1 KB extra uncompressed.
  assert(main.length <= 4_653_000, 'Initial JS exceeds the mobile release budget.');
  assert(gzipSync(main).length <= 1_330_000, 'Compressed initial JS exceeds budget.');
  assert(chunks.length > 0, 'Deferred image-processing chunks must be shipped.');
  for (const chunk of chunks) {
    assert(fs.statSync(path.join(directory, chunk)).size > 0, `Empty deferred chunk: ${chunk}`);
  }
  const deferredMapChunks = verifyDeferredMapCode(main.toString('utf8'), chunks.map(file => ({
    file, source: fs.readFileSync(path.join(directory, file), 'utf8'),
  })));
  const deferredAdminChunks = verifyDeferredAdminCode(main.toString('utf8'), chunks.map(file => ({
    file, source: fs.readFileSync(path.join(directory, file), 'utf8'),
  })));
  const deferredComposerChunks = verifyDeferredComposerCode(main.toString('utf8'), chunks.map(file => ({
    file, source: fs.readFileSync(path.join(directory, file), 'utf8'),
  })));
  const deferredPushChunks = verifyDeferredPushCode(main.toString('utf8'), chunks.map(file => ({
    file, source: fs.readFileSync(path.join(directory, file), 'utf8'),
  })));
  assert(!main.includes('Your event RSVP has not changed.'),
    'Event chat room UI must remain outside the initial feed bundle.');
  assert(chunks.some(file => fs.readFileSync(path.join(directory, file), 'utf8').includes('Your event RSVP has not changed.')),
    'Deferred event chat room must be shipped.');
  assert(!/<script\b[^>]*src=["'][^"']*tydes-push\.js/i.test(html),
    'Web Push must be loaded only by the opted-in/deferred feature, not at startup.');
  for (const file of ['tydes-push.js', 'tydes-push-sw.js']) {
    assert(fs.statSync(path.join(directory, file)).size > 0, `Missing optional push asset: ${file}`);
  }
  assert(html.includes('as="script" href="main.dart.js"'), 'Missing early app-script discovery.');
  console.log(JSON.stringify({
    initialJavaScriptBytes: main.length,
    initialJavaScriptGzipBytes: gzipSync(main).length,
    deferredChunks: chunks.map(file => ({ file, bytes: fs.statSync(path.join(directory, file)).size })),
    deferredMapChunks,
    deferredAdminChunks,
    deferredComposerChunks,
    deferredPushChunks,
    startupFetchPreloads,
    bootstrap: 'inline',
    status: 'Mobile release-size budget passed',
  }, null, 2));
}
