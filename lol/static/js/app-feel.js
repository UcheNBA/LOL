(() => {
    "use strict";
    const ios = /iP(hone|ad|od)/.test(navigator.userAgent)
        || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
    if (!ios) return;
    ["gesturestart", "gesturechange", "gestureend"].forEach((name) =>
        document.addEventListener(name, (event) => event.preventDefault(), { passive: false }));
    document.addEventListener("touchmove", (event) => {
        if (event.touches.length > 1) event.preventDefault();
    }, { passive: false });
})();