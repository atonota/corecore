// Central keyboard focus mode, the same as the current theme (identity-focus.js).
// The mode starts off. Only Tab and Shift+Tab turn it on. Pointer and touch turn it off.
// The focus line in idpass.css depends on this mode and on :focus-visible.
// The script never moves focus, never calls blur() and never blocks a key.
let started = false;

export function startFocusMode(): void {
    if (started || typeof document === "undefined") return;
    started = true;
    const root = document.documentElement;
    root.setAttribute("data-at-js", "");

    document.addEventListener(
        "keydown",
        (event) => {
            if (event.key === "Tab" && !event.ctrlKey && !event.metaKey) root.setAttribute("data-at-focus", "keyboard");
        },
        true
    );
    const pointerMode = () => root.removeAttribute("data-at-focus");
    document.addEventListener("pointerdown", pointerMode, true);
    document.addEventListener("touchstart", pointerMode, { capture: true, passive: true });

    // Dark tokens follow the system setting.
    const dark = window.matchMedia?.("(prefers-color-scheme: dark)");
    const apply = () => root.classList.toggle("at-theme-dark", Boolean(dark?.matches));
    apply();
    dark?.addEventListener?.("change", apply);
}
