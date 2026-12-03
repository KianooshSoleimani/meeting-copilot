// Injected into the tab on click. Builds a draggable, resizable glass panel
// whose content is the extension's panel.html (which shows the local app).
(() => {
  if (window.__meetingCopilotToggle) { window.__meetingCopilotToggle(); return; }

  const KEY = "mc-panel-box";
  const MIN_W = 300, MIN_H = 220;
  const host = document.createElement("div");
  host.id = "meeting-copilot-glass";
  host.style.cssText = "all: initial; position: fixed; z-index: 2147483647; top: 16px; right: 16px;";
  const root = host.attachShadow({ mode: "closed" });
  root.innerHTML = `
    <style>
      .box { position: relative; width: 430px; height: 600px; display: flex; flex-direction: column;
        border-radius: 16px; overflow: hidden;
        background: rgba(255,255,255,.04);
        -webkit-backdrop-filter: blur(var(--blur, 5px)) saturate(140%); backdrop-filter: blur(var(--blur, 5px)) saturate(140%);
        box-shadow: 0 10px 40px rgba(0,0,0,.45), inset 0 0 0 1px rgba(255,255,255,.22); }
      .grip { flex: none; height: 14px; cursor: grab; display: flex; align-items: center; justify-content: center; }
      .grip::before { content: ""; width: 44px; height: 4px; border-radius: 2px; background: rgba(255,255,255,.55);
        box-shadow: 0 0 2px rgba(0,0,0,.6); }
      .grip:active { cursor: grabbing; }
      iframe { flex: 1; min-height: 0; width: 100%; border: 0; background: transparent; }
      .size { position: absolute; right: 0; bottom: 0; width: 18px; height: 18px; cursor: nwse-resize; }
      .size::before { content: ""; position: absolute; right: 4px; bottom: 4px; width: 8px; height: 8px;
        border-right: 2px solid rgba(255,255,255,.6); border-bottom: 2px solid rgba(255,255,255,.6); }
      .moving iframe { pointer-events: none; }
    </style>
    <div class="box">
      <div class="grip" title="Drag to move"></div>
      <iframe allow="clipboard-write"></iframe>
      <div class="size" title="Drag to resize"></div>
    </div>`;
  const box = root.querySelector(".box");
  root.querySelector("iframe").src = chrome.runtime.getURL("panel.html");

  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
  function place(left, top, w, h) {
    w = clamp(w, MIN_W, innerWidth); h = clamp(h, MIN_H, innerHeight);
    box.style.width = w + "px"; box.style.height = h + "px";
    host.style.right = "auto";
    host.style.left = clamp(left, 0, innerWidth - w) + "px";
    host.style.top = clamp(top, 0, innerHeight - 40) + "px";
  }
  function save() {
    const r = host.getBoundingClientRect();
    chrome.storage.local.set({ [KEY]: { left: r.left, top: r.top, w: box.offsetWidth, h: box.offsetHeight } });
  }
  chrome.storage.local.get(KEY, (d) => { const b = d && d[KEY]; if (b) place(b.left, b.top, b.w, b.h); });

  // drag (grip) and resize (corner): the iframe ignores the mouse while moving
  function track(e, onMove) {
    e.preventDefault();
    box.classList.add("moving");
    const r = host.getBoundingClientRect();
    const start = { x: e.clientX, y: e.clientY, left: r.left, top: r.top, w: box.offsetWidth, h: box.offsetHeight };
    const move = (ev) => onMove(ev.clientX - start.x, ev.clientY - start.y, start);
    const up = () => {
      box.classList.remove("moving");
      removeEventListener("mousemove", move, true); removeEventListener("mouseup", up, true);
      save();
    };
    addEventListener("mousemove", move, true); addEventListener("mouseup", up, true);
  }
  root.querySelector(".grip").addEventListener("mousedown", (e) =>
    track(e, (dx, dy, s) => place(s.left + dx, s.top + dy, s.w, s.h)));
  root.querySelector(".size").addEventListener("mousedown", (e) =>
    track(e, (dx, dy, s) => place(s.left, s.top, s.w + dx, s.h + dy)));

  // messages from the panel: ✕ (close), and the opacity slider (more see-through = less blur)
  addEventListener("message", (e) => {
    const d = e.data;
    if (!d || d.source !== "meeting-copilot") return;
    if (d.action === "close") host.style.display = "none";
    if (d.action === "glass") box.style.setProperty("--blur", (10 * clamp(Number(d.value) || 0, 0, 1)).toFixed(1) + "px");
  });

  window.__meetingCopilotToggle = () => {
    if (!host.isConnected) (document.fullscreenElement || document.documentElement).append(host);
    else host.style.display = host.style.display === "none" ? "" : "none";
  };
  // keep the panel visible when the page goes fullscreen (e.g. a shared screen in Meet)
  document.addEventListener("fullscreenchange", () =>
    (document.fullscreenElement || document.documentElement).append(host));
  document.documentElement.append(host);

  // Optional: follow Google Meet's microphone (switch 🎙 in the panel).
  // Unmute = My turn on, mute = My turn off. Meet marks its mic button with data-is-muted.
  if (location.hostname === "meet.google.com") {
    let follow = false, lastMuted = null;
    const micButton = () => [...document.querySelectorAll("[data-is-muted]")]
      .find((b) => /microphone|mic\b/i.test(b.getAttribute("aria-label") || "")) || null;
    const check = () => {
      if (!follow) return;
      const b = micButton(); if (!b) return;
      const muted = b.getAttribute("data-is-muted") === "true";
      if (muted === lastMuted) return;
      const first = lastMuted === null;
      lastMuted = muted;
      if (first && muted) return;  // nothing to switch off when the panel opens muted
      chrome.runtime.sendMessage({ type: "mic", muted });
    };
    chrome.storage.local.get("mc-follow-mic", (d) => { follow = !!(d && d["mc-follow-mic"]); lastMuted = null; check(); });
    chrome.storage.onChanged.addListener((c) => {
      if (c["mc-follow-mic"]) { follow = !!c["mc-follow-mic"].newValue; lastMuted = null; check(); }
    });
    new MutationObserver(check).observe(document.documentElement,
      { subtree: true, childList: true, attributes: true, attributeFilter: ["data-is-muted"] });
  }
})();
