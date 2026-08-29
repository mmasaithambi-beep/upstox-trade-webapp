const CACHE_NAME = "trade-trigger-v1";
const ASSETS = ["./", "./index.html", "./app.js", "./manifest.json"];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(ASSETS))
  );
});

self.addEventListener("fetch", (event) => {
  // Network-first for API calls (trades data must be live), cache-first for app shell
  if (event.request.url.includes("/trades")) {
    return; // let it hit the network directly, no caching of trade data
  }
  event.respondWith(
    caches.match(event.request).then((cached) => cached || fetch(event.request))
  );
});
