// Service worker of the phone app: opens the saved pages at once, also when the computer is off, and keeps the covers
// you've seen. The page itself saves new versions (savePages in report_template.html) and talks to /api directly.
const PAGES = "sctag-pages", COVERS = "sctag-covers";
const KEEP = 4000;  // covers
let saved = 0, refused = 0;

addEventListener("install", () => skipWaiting());
addEventListener("activate", e => e.waitUntil(Promise.all([clients.claim(), trim()])));
addEventListener("fetch", e => {
  const { request } = e, url = new URL(request.url);
  if (request.method !== "GET") return;
  if (request.mode === "navigate" && url.origin === location.origin) e.respondWith(page(request, url));
  else if (url.hostname === "i1.sndcdn.com") e.respondWith(cover(e, request));
});

async function page(request, url) {
  const path = url.pathname === "/" ? "/report_tracks.html" : url.pathname;
  return await (await caches.open(PAGES)).match(path, { ignoreVary: true }) || fetch(request);
}

async function cover(e, request) {
  const cache = await caches.open(COVERS), hit = await cache.match(request.url, { ignoreVary: true });
  if (hit) return hit;
  // asked for with CORS: a browser counts every other cross-site image as several MB of storage
  if (saved || refused < 5) try {
    const r = await fetch(request.url, { mode: "cors", credentials: "omit" });
    if (r.ok) { e.waitUntil(cache.put(request.url, r.clone()).then(() => ++saved % 200 || trim()).catch(() => {})); return r; }
  } catch { refused++; }
  return fetch(request);
}

async function trim() {  // the oldest ones go first
  const cache = await caches.open(COVERS), keys = await cache.keys();
  await Promise.all(keys.slice(0, Math.max(0, keys.length - KEEP)).map(k => cache.delete(k)));
}
