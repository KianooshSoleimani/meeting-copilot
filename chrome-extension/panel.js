// The glass panel. It never contacts the app itself (Chrome blocks that from a
// frame inside a web page); everything goes through the background worker.
const $ = (id) => document.getElementById(id);
const feed = $("feed"), cards = $("cards");
let port = null, up = false, nextId = 1;
const pending = new Map();
let activeId = null, myName = "me", settings = {};
let rows = new Map(), answers = new Map(), ghosts = new Map();
const meters = new Map();

function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
function atBottom() { return feed.scrollHeight - feed.scrollTop - feed.clientHeight < 80; }

/* ---------- transport ---------- */
function connect() {
  port = chrome.runtime.connect({ name: "mc" });
  port.onMessage.addListener(onPort);
  port.onDisconnect.addListener(() => { setUp(false); port = null; setTimeout(connect, 1000); });
}
function api(path, opts = {}) {
  return new Promise((resolve, reject) => {
    if (!port) return reject(new Error("not connected"));
    const id = nextId++;
    pending.set(id, { resolve, reject });
    port.postMessage({ type: "api", id, path, method: opts.method, body: opts.body });
    setTimeout(() => { if (pending.delete(id)) reject(new Error("timeout")); }, 8000);
  });
}
const send = (o) => port && port.postMessage({ type: "ws", data: o });
setInterval(() => port && port.postMessage({ type: "ping" }), 20000);  // keeps the background worker awake

async function onPort(m) {
  if (m.type === "ws_open") {
    try {
      const st = await api("/api/state");
      myName = st.name; applyState(st, true);
      setUp(true);
    } catch { setUp(false); }
  } else if (m.type === "ws_closed") setUp(false);
  else if (m.type === "ws_msg") { if (up) handle(m.data); }
  else if (m.type === "api_result") {
    const p = pending.get(m.id); if (!p) return;
    pending.delete(m.id);
    m.ok ? p.resolve(m.data) : p.reject(new Error(m.error || "request failed"));
  }
}
function setUp(v) {
  up = v;
  $("wait").hidden = v; $("app").hidden = !v; $("foot").hidden = !v;
  if (!v) { $("status").textContent = ""; showClaudeProblem(null); }
}

/* ---------- live session ---------- */
async function openSession(id) {
  const s = await api(`/api/sessions/${id}`);
  activeId = s.id; myName = s.name || myName;
  rows = new Map(); answers = new Map(); ghosts = new Map();
  feed.textContent = ""; cards.textContent = ""; updateAnsBar();
  if (!s.lines.length) feed.append(el("div", "empty", "Waiting for speech…"));
  s.lines.forEach(addLine);
  setBrief(s.brief || "");
  s.answers.forEach((a) => { answerStart(a); renderAnswer(answers.get(a.id), a.text); });
  cards.querySelectorAll(".card.new").forEach((c) => c.classList.remove("new"));
  feed.scrollTop = feed.scrollHeight;
}

function addLine(l) {
  feed.querySelector(".empty")?.remove();
  const stick = atBottom();
  const row = el("div", "row " + l.who + (l.to_me ? " tome" : ""));
  row.append(el("div", "en", l.en));
  if (l.who === "them") {
    if (l.fa) row.append(el("div", "fa", l.fa));
    else if (l.fa == null && settings.translate) row.append(el("div", "fa pending", "…"));
  }
  feed.append(row); rows.set(l.id, row);
  if (stick) feed.scrollTop = feed.scrollHeight;
}

function setFa(ev, partial, draft = false) {
  const stick = atBottom();
  ev.ids.forEach((id, i) => {
    const row = rows.get(id); if (!row) return;
    if (draft && row.dataset.final) return;  // the real translation already started
    if (!draft) row.dataset.final = "1";
    let fa = row.querySelector(".fa");
    if (i !== ev.ids.length - 1) { fa?.remove(); return; }
    if (!fa) { fa = el("div", "fa"); row.append(fa); }
    fa.textContent = ev.fa || (partial ? "…" : "—");
    fa.classList.toggle("pending", partial && !ev.fa);
    fa.classList.toggle("draft", draft);
  });
  if (stick) feed.scrollTop = feed.scrollHeight;
}

/* live row while someone is still talking */
function ghost(who, en, fa) {
  let row = ghosts.get(who);
  if (!row) {
    feed.querySelector(".empty")?.remove();
    row = el("div", "row ghost " + who);
    row.append(el("div", "en"), el("div", "fa draft"));
    ghosts.set(who, row);
  }
  const stick = atBottom();
  feed.append(row);
  if (en != null) row.querySelector(".en").textContent = en;
  if (fa != null) row.querySelector(".fa").textContent = fa;
  if (stick) feed.scrollTop = feed.scrollHeight;
}
function dropGhost(who) { ghosts.get(who)?.remove(); ghosts.delete(who); }

/* ---------- answers ---------- */
let ansAuto = null;  // last known state of the Answers switch
function setAnswersHidden(hidden) {
  document.body.classList.toggle("anshide", hidden);
  updateAnsBar();
}
function updateAnsBar() {
  const n = cards.querySelectorAll(".card").length;
  const hidden = document.body.classList.contains("anshide");
  $("ansBar").hidden = !n;
  $("ansBar").textContent = (hidden ? "▸ " : "▾ ") + `Answers (${n})` + (hidden ? " · click to show" : " · click to hide");
}
function renderAnswer(card, text) {
  if (!card) return;
  const [en, fa] = (text || "").split(/\n\s*---\s*\n?/);
  card.querySelector(".say").textContent = (en || "…").trim();
  card.querySelector(".sayfa").textContent = (fa || "").trim();
}
function answerStart(a) {
  cards.querySelectorAll(".card.new").forEach((c) => c.classList.remove("new"));
  const card = el("div", "card new");
  card.append(el("div", "q", `${a.t} · Q: ${a.question}`), el("div", "say", "…"), el("div", "sayfa"));
  card.dataset.text = "";
  cards.prepend(card); answers.set(a.id, card);
  cards.scrollTop = 0;
  updateAnsBar();
}

/* ---------- events from the app ---------- */
function meter(ev) {
  let m = meters.get(ev.source);
  if (!m) {
    m = el("div", "bar"); m.title = ev.source === "me" ? "Your microphone" : "Meeting audio";
    m.append(el("i")); $("meters").append(m); meters.set(ev.source, m);
  }
  m.firstChild.style.width = Math.max(0, Math.min(100, (ev.db + 70) * 1.6)) + "%";
  m.classList.toggle("on", ev.active);
}

function applyState(st, force = false) {
  settings = st.settings;
  $("tgTranslate").setAttribute("aria-pressed", String(settings.translate));
  $("tgAuto").setAttribute("aria-pressed", String(settings.always_answer));
  if (st.turn) setTurn(st.turn);
  const wantAns = settings.always_answer || turnOn;
  if (ansAuto !== wantAns) { ansAuto = wantAns; setAnswersHidden(!ansAuto); }  // no answers expected = hidden
  if ("claude_problem" in st) showClaudeProblem(st.claude_problem);
  if ("llm_problem" in st) showClaudeProblem(st.llm_problem);
  if (force || st.active !== activeId) openSession(st.active).catch(() => {});  // always follow the live session
}

function showClaudeProblem(problem) {
  const b = $("claudeBanner");
  b.classList.toggle("show", !!problem);
  b.textContent = "";
  if (!problem) return;
  const m = problem.match(/^(.*run: )(claude auth login)(.*)$/s);
  if (m) b.append(m[1], el("code", null, m[2]), m[3]); else b.textContent = problem;
}

function handle(ev) {
  if (ev.type === "status") { $("status").textContent = /^(Listening|Ready)/.test(ev.text) ? "" : ev.text; return; }
  if (ev.type === "level") { meter(ev); return; }
  if (ev.type === "state") { applyState(ev); return; }
  if (ev.type === "turn") { setTurn(ev); return; }
  if (ev.type === "claude" || ev.type === "llm") { showClaudeProblem(ev.problem); return; }
  if (ev.type === "error") {
    if ($("claudeBanner").classList.contains("show")) return;
    const t = el("div", "toast", ev.text); feed.append(t); setTimeout(() => t.remove(), 8000); return;
  }
  if (ev.session !== activeId) return;
  switch (ev.type) {
    case "line": {  // keep the live draft translation on screen until the final one arrives
      const draft = ghosts.get(ev.line.who)?.querySelector(".fa")?.textContent;
      dropGhost(ev.line.who); addLine(ev.line);
      if (draft && ev.line.who === "them") setFa({ ids: [ev.line.id], fa: draft }, true, true);
      break;
    }
    case "line_update": { dropGhost(ev.who); const e = rows.get(ev.id)?.querySelector(".en"); if (e) e.textContent = ev.en; break; }
    case "interim": ghost(ev.who, ev.en, null); break;
    case "interim_fa": if (ghosts.has(ev.who)) ghost(ev.who, null, ev.fa); break;
    case "fa_provisional": setFa(ev, true, true); break;
    case "fa_partial": setFa(ev, true); break;
    case "fa": setFa(ev, false); break;
    case "to_me": rows.get(ev.id)?.classList.add("tome"); break;
    case "brief": setBrief(ev.brief || "", "received"); break;
    case "answer_start": answerStart(ev.answer); setAnswersHidden(false); break;  // an answer you asked for always shows
    case "answer_delta": { const c = answers.get(ev.id); if (c) { c.dataset.text += ev.text; renderAnswer(c, c.dataset.text); } break; }
    case "answer_done": renderAnswer(answers.get(ev.answer.id), ev.answer.text); break;
  }
}

/* ---------- controls ---------- */
function toggleSetting(key) {
  api("/api/settings", { method: "POST", body: { [key]: !settings[key] } })
    .then((s) => applyState({ settings: s, active: activeId })).catch(() => {});
}
$("tgTranslate").onclick = () => toggleSetting("translate");
$("tgAuto").onclick = () => toggleSetting("always_answer");

/* ---------- my turn ---------- */
let turnOn = false, turnLeft = 0, turnTick = null;
function setTurn(t) {
  turnOn = !!t.on; turnLeft = t.left || 0;
  document.body.classList.toggle("turnon", turnOn);
  $("turnBtn").setAttribute("aria-pressed", String(turnOn));
  clearInterval(turnTick);
  const draw = () => {
    const m = Math.floor(turnLeft / 60), sec = String(turnLeft % 60).padStart(2, "0");
    $("turnBtn").textContent = turnOn ? `● My turn ${m}:${sec}` : "▶ My turn";
  };
  draw();
  if (turnOn) { setAnswersHidden(false); turnTick = setInterval(() => { turnLeft = Math.max(0, turnLeft - 1); draw(); }, 1000); }
  else if (!settings.always_answer) setAnswersHidden(true);
  ansAuto = settings.always_answer || turnOn;
}
$("turnBtn").onclick = () => api("/api/turn", { method: "POST", body: { toggle: true } }).then(setTurn).catch(() => {});
document.addEventListener("keydown", (e) => {
  if (e.altKey && e.shiftKey && e.code === "KeyA") { e.preventDefault(); $("turnBtn").click(); }
});

/* follow Google Meet's microphone (the page part lives in content.js) */
function setMic(on) { $("micBtn").setAttribute("aria-pressed", String(on)); }
chrome.storage.local.get("mc-follow-mic", (d) => setMic(!!(d && d["mc-follow-mic"])));
chrome.storage.onChanged.addListener((c) => { if (c["mc-follow-mic"]) setMic(!!c["mc-follow-mic"].newValue); });
$("micBtn").onclick = () => chrome.storage.local.set({ "mc-follow-mic": $("micBtn").getAttribute("aria-pressed") !== "true" });
$("ansBar").onclick = () => setAnswersHidden(!document.body.classList.contains("anshide"));
$("suggestLast").onclick = () => send({ type: "suggest", session: activeId });
$("ideaBtn").onclick = () => {
  const t = $("box").value.trim();
  send({ type: "idea", session: activeId, text: t });
  $("box").value = "";
};
$("box").addEventListener("keydown", (e) => {
  if (e.key !== "Enter") return;
  const t = $("box").value.trim(); if (!t) return;
  send(e.shiftKey ? { type: "say", who: "them", text: t } : { type: "suggest", session: activeId, text: t });
  $("box").value = ""; e.preventDefault();
});
/* ---------- work brief ---------- */
function setBrief(text, note) {
  if (document.activeElement !== $("briefText")) $("briefText").value = text;
  $("briefBtn").classList.toggle("has", !!text.trim());
  $("briefState").textContent = note || (text.trim() ? `${text.length} chars` : "empty");
}
function showBrief(v) { document.body.classList.toggle("briefing", v); $("briefPane").hidden = !v; if (v) $("briefText").focus(); }
async function saveBrief(text) {
  try {
    await api(`/api/sessions/${activeId}`, { method: "PATCH", body: { brief: text } });
    setBrief(text, text.trim() ? "saved" : "cleared");
  } catch (e) { $("briefState").textContent = "not saved: " + e.message; }
}
$("briefBtn").onclick = () => showBrief($("briefPane").hidden);
$("briefClose").onclick = () => showBrief(false);
$("briefSave").onclick = async () => { await saveBrief($("briefText").value); showBrief(false); };
$("briefClear").onclick = () => { $("briefText").value = ""; saveBrief(""); };

$("closeOverlay").onclick = () => parent.postMessage({ source: "meeting-copilot", action: "close" }, "*");

// opacity slider: tints this panel, and tells the page-side frame how much to blur
function setGlass(v) {
  document.documentElement.style.setProperty("--glass", String(v / 100));
  parent.postMessage({ source: "meeting-copilot", action: "glass", value: v / 100 }, "*");
}
chrome.storage.local.get("mc-glass", (d) => {
  if (d && d["mc-glass"]) $("opacity").value = d["mc-glass"];
  setGlass($("opacity").value);
});
$("opacity").addEventListener("input", (e) => {
  setGlass(e.target.value);
  chrome.storage.local.set({ "mc-glass": e.target.value });
});

connect();
