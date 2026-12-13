const SHELL_CACHE = "lol-shell-v3";
const APP_CACHE = "lol-app-v3";
const MEDIA_CACHE = "lol-media-v3";
const SHELL = ["/static/css/app.css?v=16", "/static/css/admin.css?v=2", "/static/js/app.js", "/static/js/app-feel.js?v=1", "/static/js/chat.js?v=13", "/static/js/chat-plus.js?v=5", "/static/js/lol-extras.js?v=4", "/static/js/icons.js?v=1", "/static/manifest.webmanifest?v=2", "/static/icons/lol.svg?v=2", "/static/icons/lol-mark.svg?v=1", "/static/icons/lol-180.png?v=1", "/static/icons/lol-192.png?v=1", "/static/icons/lol-512.png?v=1"];
const PRIVATE_CACHES = [APP_CACHE, MEDIA_CACHE];

self.addEventListener("install", (event) => {
    event.waitUntil(caches.open(SHELL_CACHE).then((cache) => cache.addAll(SHELL)));
    self.skipWaiting();
});

self.addEventListener("activate", (event) => {
    const keep = [SHELL_CACHE, ...PRIVATE_CACHES];
    event.waitUntil(caches.keys().then((keys) => Promise.all(keys.filter((key) => !keep.includes(key)).map((key) => caches.delete(key)))));
    self.clients.claim();
});

const privateDataRequest = (url) => url.pathname === "/api/chats"
    || /^\/api\/chats\/\d+\/messages(?:\/|$)/.test(url.pathname)
    || /^\/api\/chats\/\d+\/shared(?:\/|$)/.test(url.pathname);

const mediaRequest = (url) => /^\/api\/messages\/\d+\/media(?:\/|$)/.test(url.pathname);

async function cacheResponse(cacheName, request, response) {
    if (!response?.ok) return;
    const cache = await caches.open(cacheName);
    await cache.put(request, response.clone());
}

async function cachePrivateUrl(url, cacheName) {
    const request = new Request(url, { credentials: "same-origin" });
    const response = await fetch(request);
    await cacheResponse(cacheName, request, response);
}

self.addEventListener("message", (event) => {
    const data = event.data || {};
    if (data.type === "cache-media" && typeof data.url === "string") {
        event.waitUntil(cachePrivateUrl(data.url, MEDIA_CACHE).catch(() => { }));
    } else if (data.type === "cache-app" && typeof data.url === "string") {
        event.waitUntil(cachePrivateUrl(data.url, APP_CACHE).catch(() => { }));
    } else if (data.type === "clear-private") {
        event.waitUntil(Promise.all(PRIVATE_CACHES.map((name) => caches.delete(name))));
    }
});

self.addEventListener("fetch", (event) => {
    if (event.request.method !== "GET") return;
    const url = new URL(event.request.url);
    if (url.origin !== self.location.origin) return;

    if (mediaRequest(url)) {
        event.respondWith(fetch(event.request)
            .then((response) => {
                event.waitUntil(cacheResponse(MEDIA_CACHE, event.request, response));
                return response;
            })
            .catch(() => caches.match(event.request)));
        return;
    }

    if (privateDataRequest(url) || (event.request.mode === "navigate" && url.pathname === "/")) {
        event.respondWith(fetch(event.request)
            .then((response) => {
                event.waitUntil(cacheResponse(APP_CACHE, event.request, response));
                return response;
            })
            .catch(() => caches.match(event.request)));
        return;
    }

    event.respondWith(fetch(event.request).catch(async () => {
        const cached = await caches.match(event.request);
        if (cached) return cached;
        const shell = await caches.open(SHELL_CACHE);
        return shell.match(event.request);
    }));
});