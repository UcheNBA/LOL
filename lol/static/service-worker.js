const CACHE_NAME = "lol-shell-v2";
const SHELL = ["/static/css/app.css", "/static/js/app.js", "/static/manifest.webmanifest?v=2", "/static/icons/lol.svg?v=2", "/static/icons/lol-mark.svg?v=1", "/static/icons/lol-180.png?v=1", "/static/icons/lol-192.png?v=1", "/static/icons/lol-512.png?v=1"];

self.addEventListener("install", (event) => {
    event.waitUntil(caches.open(CACHE_NAME).then((cache) => cache.addAll(SHELL)));
    self.skipWaiting();
});

self.addEventListener("activate", (event) => {
    event.waitUntil(caches.keys().then((keys) => Promise.all(keys.filter((key) => key !== CACHE_NAME).map((key) => caches.delete(key)))));
    self.clients.claim();
});

self.addEventListener("fetch", (event) => {
    if (event.request.method !== "GET" || new URL(event.request.url).origin !== self.location.origin) return;
    event.respondWith(fetch(event.request).catch(() => caches.match(event.request)));
});