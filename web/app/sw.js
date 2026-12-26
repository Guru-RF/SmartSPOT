'use strict';
/* So that /app/ can be installed, and opens at once. What is kept is the page itself, the files of this list, and nothing
   else: no answer of the hotspot, no sound. They are asked of the unit each time, and what is kept is for when it does not
   answer; the page says then that there is no connection. */
const KEPT = 'smartspot-app-2';                    /* another number when the list changes: what the page before kept is taken away then */
const FILES = ['./', 'style.css', 'ptt.js', 'sound.js', 'app.js', 'worklet.js', 'manifest.webmanifest',
               'icon.svg', 'icon-180.png', 'icon-192.png', 'icon-512.png', 'icon-full-512.png'];
const OWN = new Set(FILES.map((f) => new URL(f, self.registration.scope).href));
const WAIT = 3000;                                 /* ms the unit has for a file that is kept */

self.addEventListener('install', (e) => {
  e.waitUntil(caches.open(KEPT).then((c) => c.addAll([...OWN].map((url) => new Request(url, { cache: 'no-store' })))).then(() => self.skipWaiting()));
});
self.addEventListener('activate', (e) => {
  e.waitUntil(caches.keys().then((all) => Promise.all(all.filter((k) => k.startsWith('smartspot-app-') && k !== KEPT).map((k) => caches.delete(k)))).then(() => self.clients.claim()));
});

async function file(url) {
  const c = await caches.open(KEPT), kept = await c.match(url), it = (r) => r.ok && !r.redirected;
  const fresh = fetch(url, { cache: 'no-store' }).then(async (r) => { if (it(r)) await c.put(url, r.clone()).catch(() => {}); return r; });
  if (!kept) return fresh;
  return Promise.race([fresh.then((r) => it(r) ? r : kept, () => kept), new Promise((done) => setTimeout(done, WAIT, kept))]);
}
self.addEventListener('fetch', (e) => {
  const url = e.request.url.replace(/[?#].*$/, '');
  if (e.request.method === 'GET' && OWN.has(url)) e.respondWith(file(url));
});
