"use strict";
const $ = id => document.getElementById(id);
const AUDIO = [["mp3", "MP3, plays everywhere"], ["m4a", "M4A, smaller at the same quality"], ["original", "Original audio, not converted"]];
const BROWSER = { firefox: "Firefox", chrome: "Chrome", chromium: "Chromium", edge: "Edge", brave: "Brave", opera: "Opera", vivaldi: "Vivaldi", safari: "Safari", file: "cookies file" };
const jobs = new Map();       // everything on the shelf, by id
let api, state, found = null, looking = 0;

const size = b => b == null ? "" : b >= 1e9 ? (b / 1e9).toFixed(2) + " GB" : b >= 1e6 ? (b / 1e6).toFixed(1) + " MB" : Math.ceil(b / 1e3) + " KB";
const clock = s => { s = Math.round(s); const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60, x = String(s % 60).padStart(2, "0"); return h ? `${h}:${String(m).padStart(2, "0")}:${x}` : `${m}:${x}`; };
const put = (el, text) => { if (el.textContent !== text) el.textContent = text; };
function button(text, run) { const b = document.createElement("button"); b.type = "button"; b.textContent = text; b.onclick = run; return b; }

/* ---- messages ---- */
function problem(text, ...buttons) {
  const box = $("problem");
  box.replaceChildren(...(text ? [Object.assign(document.createElement("p"), { textContent: text }), ...buttons] : []));
  box.hidden = !text;
}
async function act(promise) {
  const r = await promise;
  if (r && r.error) { if ($("settings").open) put($("tool-status"), r.error); else problem(r.error); }
  else if (!$("settings").open) problem("");
  return r;
}

/* ---- finding a video ---- */
async function look() {
  const text = $("link").value.trim();
  if (!text) return $("link").focus();
  const turn = ++looking;
  problem(""); $("found").hidden = true; found = null;
  put($("look"), "Looking…");
  const r = await api.look(text, $("use-login").checked && !!state.settings.login_source);
  if (turn !== looking) return;          // a newer link replaced this one
  put($("look"), "Find video");
  if (r.error) {
    const more = [];
    if (r.kind === "login" && !$("use-login").checked) more.push(state.settings.login_source
      ? button("Try with my sign-in", () => { $("use-login").checked = true; look(); })
      : button("Set up sign-in", openSettings));
    return problem(r.error, ...more);
  }
  found = r.links
    ? { items: r.links.map(url => ({ url })), title: `${r.links.length} links`, by: "", heights: [2160, 1440, 1080, 720, 480, 360], has_video: true, count: r.links.length, many: "links" }
    : { ...r, items: [{ url: r.url, title: r.title, count: r.count, token: r.token }] };
  showFound();
}
function showFound() {
  const f = found;
  put($("title"), f.title);
  put($("by"), [f.site, f.by].filter(Boolean).join(", "));
  put($("length"), f.duration ? clock(f.duration) : "");
  $("found").classList.toggle("no-picture", !f.thumbnail);
  if (f.thumbnail) $("thumb").src = f.thumbnail; else $("thumb").removeAttribute("src");
  const [video, audio] = document.getElementsByName("mode");
  video.disabled = !f.has_video;
  (f.has_video && state.settings.last_mode === "video" ? video : audio).checked = true;
  put($("download"), f.count > 1 ? `Download all ${f.count}` : "Download");
  put($("hint"), f.live ? "This is live. It records until the stream ends, and cancelling discards it."
    : f.count > 1 && !f.many ? "This link holds several items. They're saved together in their own folder." : "");
  showQualities();
  $("found").hidden = false;
}
function showQualities() {
  const audio = document.querySelector("[name=mode]:checked").value === "audio";
  const best = found.top ? `Best available (${found.top}p)` : "Best available";
  const options = audio ? AUDIO : [["best", best], ...found.heights.filter(h => h < (found.top || 1e9) * .95).map(h => [String(h), found.top ? `${h}p` : `Up to ${h}p`])];
  const about = v => found.sizes && found.sizes[v] ? `, about ${size(found.sizes[v])}` : "";
  $("quality").replaceChildren(...options.map(([v, t]) => new Option(t + about(v), v)));
  // Offer the last choice again, or the nearest step that isn't larger.
  const last = audio ? state.settings.last_audio : state.settings.last_video;
  const limit = +last, below = options.filter(o => +o[0] <= limit);
  $("quality").value = options.some(o => o[0] === last) ? last
    : !limit || (found.top && found.top <= limit) ? options[0][0]
    : (below[0] || options[options.length - 1])[0];
}
async function download() {
  if (!found) return;
  const f = found; found = null;
  const r = await act(api.download(f.items, document.querySelector("[name=mode]:checked").value, $("quality").value,
    $("use-login").checked && !!state.settings.login_source));
  if (r && r.error) { found = f; return; }
  $("found").hidden = true; $("link").value = ""; $("link").focus();
}

/* ---- the shelf ---- */
function statusText(j) {
  const l = j.live || {};
  if (j.status === "queued") return state.tools.ready ? "Waiting for its turn" : "Waiting for the download tools";
  if (j.status === "paused") return "Paused when MediaVault closed";
  if (j.status === "cancelled") return "Cancelled";
  if (j.status === "failed") return j.error;
  if (j.status === "done") {
    const kind = j.mode === "audio" ? "Audio saved" : "Video saved";
    return j.missing ? "The file was moved or deleted" : j.error || (j.files > 1 ? `${j.files} files saved` : kind);
  }
  const bits = [l.stage + (l.item ? ` (${l.item})` : "")];
  if (l.percent != null && l.speed) bits.push(`${Math.floor(l.percent)}% of ${size(l.total)}`);
  else if (l.done && l.speed) bits.push(size(l.done));
  if (l.speed) bits.push(size(l.speed) + "/s");
  if (l.eta) bits.push(clock(l.eta) + " left");
  return bits.join(", ");
}
function actions(j) {
  const a = [];
  if (j.status === "done" && !j.missing) a.push(["Play", () => api.play(j.id)], ["Show in folder", () => api.show(j.id)]);
  if (j.status === "queued" || j.status === "running") a.push(["Cancel", () => api.cancel(j.id)]);
  if (j.status === "paused") a.push(["Resume", () => api.retry(j.id)]);
  if (j.status === "failed" && j.error_kind === "login" && !j.use_login)
    a.push(state.settings.login_source ? ["Retry with sign-in", () => api.retry(j.id, true)] : ["Set up sign-in", async () => openSettings()]);
  if (["failed", "cancelled"].includes(j.status) || (j.status === "done" && (j.missing || j.error))) a.push(["Retry", () => api.retry(j.id)]);
  if (!["queued", "running"].includes(j.status)) a.push(["Remove", () => takeOff(api.remove(j.id))]);
  return a;
}
/* Removing hides at once; it becomes final when the Undo offer goes away. */
let removed = [], undoTimer;
function settle() {
  clearTimeout(undoTimer);
  if (removed.length) api.forget(removed);
  removed = []; $("undo").hidden = true;
}
async function takeOff(promise) {
  const r = await promise;
  if (r.error || !r.removed.length) return r;
  settle();
  removed = r.removed;
  put($("undo-text"), removed.length > 1 ? `${removed.length} downloads removed from the list` : "Removed from the list");
  $("undo").hidden = false;
  undoTimer = setTimeout(settle, 10000);
  return r;
}
async function undo() {
  clearTimeout(undoTimer);
  const ids = removed;
  removed = []; $("undo").hidden = true;
  await act(api.undo_remove(ids));
}

const rows = new Map();
/* Pictures are fetched only when their row comes into view. */
const seen = new IntersectionObserver(entries => entries.forEach(async e => {
  if (!e.isIntersecting) return;
  seen.unobserve(e.target);
  const r = await api.thumb(+e.target.dataset.id);
  if (r.image) { const img = new Image(); img.alt = ""; img.src = r.image; e.target.querySelector(".side").append(img); }
}), { rootMargin: "200px" });
function drawJobs() {
  const list = $("jobs"), ids = new Set(state.jobs.map(j => j.id));
  for (const [id, r] of rows) if (!ids.has(id)) { r.el.remove(); rows.delete(id); }
  state.jobs.forEach((j, i) => {
    let r = rows.get(j.id);
    if (!r) {
      const el = document.createElement("li");
      el.innerHTML = '<div class="side"><span></span></div><div class="what"><div class="name" dir="auto"></div><div class="status"></div></div><div class="acts"></div><details hidden><summary>Technical details</summary><pre></pre></details><div class="tape"></div>';
      const q = s => el.querySelector(s);
      r = { el, site: q(".side span"), name: q(".name"), status: q(".status"), acts: q(".acts"), more: q("details"), log: q("pre"), tape: q(".tape"), key: "" };
      el.dataset.id = j.id;
      r.more.addEventListener("toggle", async () => { if (r.more.open) put(r.log, (await api.log(j.id)).log || ""); });
      rows.set(j.id, r);
    }
    if (j.thumb && !r.thumb) { r.thumb = true; seen.observe(r.el); }
    if (list.children[i] !== r.el) list.insertBefore(r.el, list.children[i] || null);
    const running = j.status === "running", pct = j.live && j.live.percent;
    r.el.className = `job ${j.status === "done" && j.missing ? "gone" : j.status}${running && (pct == null || pct >= 100) ? " busy" : ""}`;
    r.tape.style.transform = running && pct != null && pct < 100 ? `scaleX(${pct / 100})` : "";
    put(r.site, j.site); put(r.name, j.title); r.name.title = j.title; put(r.status, statusText(j));
    r.more.hidden = !(j.has_log && j.error);
    if (r.more.hidden) r.more.open = false;
    const todo = actions(j), key = todo.map(a => a[0]).join();
    if (key !== r.key) { r.key = key; r.acts.replaceChildren(...todo.map(([t, f]) => button(t, () => act(f())))); }
  });
  $("empty").hidden = state.jobs.length > 0;
  $("clear").hidden = !state.jobs.some(j => j.status === "done" || j.status === "cancelled");
}

/* ---- tools and settings ---- */
function drawTools() {
  const t = state.tools, s = state.settings, box = $("setup");
  const doing = t.busy ? t.busy + (t.percent != null ? `, ${t.percent}%` : "…") : "";
  box.hidden = t.ready;
  if (!t.ready) {
    const text = t.busy ? `${doing}. This happens once, and takes a few minutes on a slow connection.` : t.error || "Getting ready…";
    if (box.dataset.text !== text) {
      box.dataset.text = text;
      box.replaceChildren(Object.assign(document.createElement("p"), { textContent: text }), ...(t.error && !t.busy ? [button("Try again", () => act(api.update_tools()))] : []));
    }
  }
  $("look").disabled = !t.ready;
  $("login-row").hidden = !s.login_source;
  put($("login-text"), s.login_source === "file" ? "Use my cookies file" : `Use my ${BROWSER[s.login_source]} sign-in`);
  put($("folder"), s.folder);
  if (document.activeElement !== $("concurrent")) $("concurrent").value = s.concurrent;
  if (document.activeElement !== $("login-source")) $("login-source").value = s.login_source;
  put($("login-file"), s.login_source === "file" ? s.login_file : "");
  $("auto-update").checked = s.auto_update;
  const v = t.versions;
  put($("versions"), Object.keys(v).length ? Object.entries(v).map(([n, x]) => `${n} ${x}`).join(", ") : "Not installed yet");
  $("update").disabled = !!t.busy;
  $("go-back").hidden = !t.previous || !!t.busy;
  put($("go-back"), `Go back to yt-dlp ${t.previous}`);
  if (doing || t.error) put($("tool-status"), doing || t.error);
  else if (wasBusy) put($("tool-status"), "Everything is up to date.");
  wasBusy = !!t.busy;
  put($("about-app"), `MediaVault ${state.version}. Download only what you have the right to save.`);
}
let wasBusy = false;
function openSettings() { put($("tool-status"), ""); if (!$("settings").open) $("settings").showModal(); }

/* Python sends only what changed, see Api._push. */
function receive(p) {
  if (p.first) jobs.clear();
  for (const id of p.gone || []) jobs.delete(id);
  for (const j of p.jobs || []) jobs.set(j.id, j);
  state = { ...state, ...p, jobs: [...jobs.values()].sort((a, b) => b.id - a.id) };
  if (p.tools || p.settings) drawTools();
  // Waiting and failed rows depend on the tools and the sign-in setting too.
  if (p.first || p.jobs || p.gone || p.tools || p.settings) drawJobs();
}

function start() {
  api = window.pywebview.api;
  $("link-form").onsubmit = e => { e.preventDefault(); if (state && state.tools.ready) look(); };
  // A single-line field drops line breaks, so keep several pasted links apart.
  $("link").addEventListener("paste", e => {
    const text = (e.clipboardData || { getData: () => "" }).getData("text").trim();
    if (!text) return;
    e.preventDefault();
    $("link").setRangeText(text.replace(/\s+/g, " "), $("link").selectionStart, $("link").selectionEnd, "end");
    if (/^https?:\/\//.test(text) && state && state.tools.ready) look();
  });
  for (const m of document.getElementsByName("mode")) m.onchange = () => found && showQualities();
  $("download").onclick = download;
  $("clear").onclick = () => act(takeOff(api.clear_finished()));
  $("undo-button").onclick = undo;
  $("open-settings").onclick = openSettings;
  $("close-settings").onclick = () => $("settings").close();
  $("pick-folder").onclick = () => act(api.choose_folder());
  $("pick-login").onclick = () => act(api.choose_login_file());
  $("login-source").onchange = e => act(api.set_login(e.target.value));
  $("concurrent").onchange = e => act(api.set_concurrent(+e.target.value));
  $("auto-update").onchange = e => act(api.set_auto_update(e.target.checked));
  $("update").onclick = () => act(api.update_tools());
  $("go-back").onclick = () => act(api.go_back());
  window.pywebview.state.addEventListener("change", e => { if (e.detail.key === "patch") receive(e.detail.value); });
  api.ready();
}
if (window.pywebview && window.pywebview.api && window.pywebview.api.ready) start();
else window.addEventListener("pywebviewready", start, { once: true });
