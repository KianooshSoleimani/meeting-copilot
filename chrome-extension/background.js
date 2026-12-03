// The background worker owns the connection to the local app. Chrome blocks
// frames inside web pages from reaching apps on this computer, but an
// extension worker with host permission is allowed, so the panel talks to the
// app through here.
const APP = "http://127.0.0.1:8765";

// Toolbar button / Alt+Shift+M: inject the panel into the current tab; running
// it again hides / shows it. Nothing runs on a page until you click (activeTab).
chrome.action.onClicked.addListener(async (tab) => {
  if (!tab.id) return;
  try {
    await chrome.scripting.executeScript({ target: { tabId: tab.id }, files: ["content.js"] });
  } catch (e) {
    // chrome:// pages, the Web Store and the PDF viewer do not allow extensions
    console.warn("Meeting Copilot: cannot show the panel on this page:", e.message);
  }
});

// "My turn": keyboard shortcut (Alt+Shift+A) and Google Meet's mic (content.js).
const turn = (body) => fetch(APP + "/api/turn", { method: "POST", headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body) }).catch(() => {});
chrome.commands.onCommand.addListener((cmd) => { if (cmd === "my-turn") turn({ toggle: true }); });
chrome.runtime.onMessage.addListener((m) => { if (m && m.type === "mic") turn({ on: !m.muted }); });

// One port per open panel. Each gets its own WebSocket to the app.
chrome.runtime.onConnect.addListener((port) => {
  if (port.name !== "mc") return;
  let ws = null, alive = true, retry = null;
  const post = (m) => { try { port.postMessage(m); } catch {} };

  function open() {
    if (!alive) return;
    ws = new WebSocket(APP.replace("http", "ws") + "/ws");
    ws.onopen = () => post({ type: "ws_open" });
    ws.onmessage = (e) => post({ type: "ws_msg", data: JSON.parse(e.data) });
    ws.onerror = () => {};
    ws.onclose = () => { post({ type: "ws_closed" }); if (alive) retry = setTimeout(open, 1500); };
  }

  port.onMessage.addListener(async (m) => {
    if (m.type === "ws") {
      if (ws && ws.readyState === 1) ws.send(JSON.stringify(m.data));
    } else if (m.type === "api") {
      try {
        const r = await fetch(APP + m.path, {
          method: m.method || "GET", cache: "no-store",
          headers: { "Content-Type": "application/json" },
          body: m.body ? JSON.stringify(m.body) : undefined,
        });
        post({ type: "api_result", id: m.id, ok: r.ok, data: r.ok ? await r.json() : null, error: r.ok ? null : "HTTP " + r.status });
      } catch (e) {
        post({ type: "api_result", id: m.id, ok: false, error: String(e) });
      }
    }  // "ping" needs no reply: receiving it keeps this worker awake
  });

  port.onDisconnect.addListener(() => {
    alive = false; clearTimeout(retry);
    try { ws && ws.close(); } catch {}
  });
  open();
});
