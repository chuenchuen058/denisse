// Atrium hub (v3 mission board): shows what /events sends. atrium/board.py renders
// every section from real data; this file only puts that HTML on screen and adds what moves
// with the clock: the date and time, the lane timers, the gliding agent pointers, the favicon
// and the theme; and what answers the reader: a lane card opens in place, a task row opens the
// drawer, the filter's pill slides, changed numbers run to their new value, a few keys work.
// Every word, colour, selector, key and duration comes from the data (atrium/config.json "live").
"use strict";
const $ = id => document.getElementById(id);
const root = document.documentElement;
let D = null, got = 0, es = null, still = true, online = false;  // still: next placement jumps, no glide
const ONCE = new URLSearchParams(location.search).has("once");  // one fetch, no stream (screenshots)
const calm = matchMedia("(prefers-reduced-motion: reduce)");  // then nothing animates (the CSS agrees)
const opened = new Set();  // lane cards, project rows and folds the reader opened: kept across updates and reloads
let seg = null, query = "", shown = null, back = null;  // the filter's segment and text; the drawer's task
let compact = false, kept = false;  // the compact (phone) view is on; what was opened has been read back

function nowH() { return D ? D.now_h + (Date.now() - got) / 3600000 : 0; }
const fill = (s, f) => s.replace(/\{(\w+)\}/g, (m, k) => k in f ? f[k] : m);

// -- theme: the saved choice, else the system's; colours are the config's -------------
function scheme() {
  let saved = null;
  try { saved = D && localStorage.getItem(D.board.theme_storage_key); } catch (e) {}
  if (saved && D.board.theme[saved]) return saved;
  if (D && D.board.theme_default && D.board.theme[D.board.theme_default]) return D.board.theme_default;
  return matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}
function theme() {
  const name = scheme(), vars = D.board.theme[name] || {};
  root.dataset.theme = name;
  // a variable only one theme sets (bg-image, blur...) must not linger after switching away
  for (const t of Object.values(D.board.theme)) for (const k of Object.keys(t)) root.style.removeProperty(`--${k}`);
  for (const [k, v] of Object.entries(vars)) root.style.setProperty(`--${k}`, v);
}

// -- favicon: one arc per agent in its colour, the centre dot in the verdict's --------
function favicon() {
  const f = D.board.favicon, n = f.arcs.length, c = f.size / 2;
  const at = i => { const a = 2 * Math.PI * i / n - Math.PI / 2; return `${c + f.radius * Math.cos(a)} ${c + f.radius * Math.sin(a)}`; };
  const arcs = f.arcs.map((col, i) =>
    `<path d="M${at(i)}A${f.radius} ${f.radius} 0 0 1 ${at(i + 1)}" stroke="${col}"/>`).join("");
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${f.size} ${f.size}"><defs>` +
    `<linearGradient id="g" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="${f.bg_top}"/>` +
    `<stop offset="1" stop-color="${f.bg_bottom}"/></linearGradient></defs>` +
    `<rect width="${f.size}" height="${f.size}" rx="${f.corner}" fill="url(#g)"/>` +
    `<g fill="none" stroke-width="${f.stroke}" stroke-linecap="round">${arcs}</g>` +
    `<circle cx="${c}" cy="${c}" r="${f.dot_r}" fill="${f.dot}"/></svg>`;
  $("favicon").href = "data:image/svg+xml," + encodeURIComponent(svg);
}

// -- what moves with the clock -----------------------------------------------------
function clock() {
  const el = $("clock"), c = D.board.clock, d = new Date();
  if (el) el.textContent = d.toLocaleDateString(c.locale, c.date) + c.join + d.toLocaleTimeString(c.locale, c.time);
}
function timers() {
  const w = D.board.words, now = nowH();
  for (const el of document.querySelectorAll("[data-timer]")) {
    const s = Math.max(0, Math.round((now - Number(el.dataset.startH)) * 3600)), limit = Number(el.dataset.timeoutS);
    const elapsed = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
    el.textContent = limit ? fill(w.timer_limit, {elapsed, limit: Math.round(limit / 60)}) : fill(w.timer, {elapsed});
    const bar = el.previousElementSibling;
    if (bar && limit) {  // the bar is scaled, never resized: no layout work on the tick
      bar.firstElementChild.style.transform = `scaleX(${Math.min(D.board.bar_full_pct, s / limit * 100) / 100})`;
      bar.classList.toggle("over", s > limit);
    }
  }
}

// -- agent cursors: one per running task, glides only when its data moves it -----------
function place() {
  const box = document.querySelector(".where");
  if (!box) return;
  const layer = box.querySelector(".layer"), want = {};
  for (const seat of box.querySelectorAll(".rows .cur.seat")) want[seat.dataset.seat] = seat;
  for (const el of [...layer.children]) if (!want[el.dataset.seat]) el.remove();
  if (still) layer.classList.add("still");
  for (const [id, seat] of Object.entries(want)) {
    let el = layer.querySelector(`[data-seat="${CSS.escape(id)}"]`);
    if (!el) {
      el = seat.cloneNode(true);
      el.className = "cur fly";
      layer.appendChild(el);
      layer.classList.add("still");  // a new cursor appears where it is, it does not fly in
    }
    el.querySelector("b").textContent = seat.querySelector("b").textContent;
    el.style.transform = `translate(${seat.offsetLeft}px, ${seat.offsetTop}px)`;
  }
  void layer.offsetWidth;  // apply the jump before the transition comes back
  layer.classList.remove("still");
}

// -- numbers run to their new value; rings sweep to theirs ------------------------------
const NUM = /\d+(?:\.\d+)?/g;
function tween(el, from, to) {
  const a = from.match(NUM), b = to.match(NUM), ms = D.board.ix.count.ms;
  // only when nothing but the numbers changed ("1 of 3" -> "2 of 3"), and motion is wanted
  if (ONCE || calm.matches || focusOn || !a || !b || a.length !== b.length || from.replace(NUM, "0") !== to.replace(NUM, "0")) return;
  const t0 = performance.now();
  const step = t => {
    const p = Math.min(1, (t - t0) / ms), k = 1 - Math.pow(1 - p, 3);
    let i = 0;
    el.textContent = p === 1 ? to : to.replace(NUM, m => {
      const x = Number(a[i++]);
      return (x + (Number(m) - x) * k).toFixed((m.split(".")[1] || "").length);
    });
    if (p < 1) requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
}
// New HTML into el; a counted number that changed runs from its old value. Nothing runs per tick.
// What el shows is remembered on the element itself (el.shownHtml), not in a data- attribute: a
// copy of the HTML in an attribute is the whole card again, escaped, in the page's DOM.
function swap(el, html) {
  const sel = D.board.ix.count.selector, old = [...el.querySelectorAll(sel)].map(n => n.textContent);
  const was = lengths(el);
  el.innerHTML = html;
  el.shownHtml = html;
  el.querySelectorAll(sel).forEach((n, i) => { if (old[i] !== undefined && old[i] !== n.textContent) tween(n, old[i], n.textContent); });
  grow(el, was);
}
// A bar that got longer fills up from where it was (a new one from empty): it is slid in from the
// left inside its track, so nothing is resized and its round end stays round. Which elements are
// bars: the config's ("look" -> "bars"). A bar that got shorter just is shorter.
const bars = el => { const sel = D.board.look && D.board.look.bars; return sel ? [...el.querySelectorAll(sel)] : []; };
const lengths = el => bars(el).map(n => parseFloat(n.style.width) || 0);
function grow(el, was) {
  if (ONCE || calm.matches || focusOn || !el.isConnected) return;  // focusOn: the study focus view, nothing moves
  bars(el).forEach((n, i) => {
    const to = parseFloat(n.style.width) || 0, from = was[i] || 0;
    if (!(to > from)) return;
    n.style.transition = "none";
    n.style.transform = `translateX(${(from / to - 1) * 100}%)`;
    void n.offsetWidth;  // apply the start before the transition comes back
    n.style.transition = "";
    n.style.transform = "";
  });
}
function rings(html) {
  const box = $("rings"), arc = r => r.querySelectorAll("circle")[1], was = {};
  if (box.shownHtml === html) return;
  for (const r of box.querySelectorAll("[data-ring]")) was[r.dataset.ring] = arc(r) ? getComputedStyle(arc(r)).strokeDasharray : "";
  swap(box, html);
  if (ONCE || calm.matches || focusOn) return;
  for (const r of box.querySelectorAll("[data-ring]")) {
    const a = arc(r);
    if (!a) continue;
    const to = a.getAttribute("stroke-dasharray");
    a.style.strokeDasharray = was[r.dataset.ring] || `0 ${to.split(" ")[1]}`;  // from where it was, or empty
    void a.getBoundingClientRect();
    a.style.strokeDasharray = to;
  }
}

// -- the board -----------------------------------------------------------------------
// One step of a redraw: if it throws, the console says so and the steps after it still run, so
// one card (or the favicon, or a timer) that cannot be drawn never leaves the page blank.
function guard(step, ...args) {
  try { return step(...args); } catch (err) { console.error(err); }
}
function card(el, c) {
  el.className = `w ${c.cls}`;
  el.style.cssText = c.style;
  if (c.rows !== undefined) {  // who's editing what: the pointer layer outlives every update
    if (!el.querySelector(".layer")) { el.innerHTML = c.html; el.shownHtml = c.rows; }
    el.querySelector("h3").textContent = c.heading;
    if (el.shownHtml !== c.rows) { el.querySelector(".rows").innerHTML = c.rows; el.shownHtml = c.rows; }
  } else if (el.shownHtml !== c.html) swap(el, c.html);
}
function cards() {
  const grid = $("grid"), order = [], fresh = [];
  for (const c of D.board.cards) {
    let el = grid.querySelector(`:scope > [data-key="${CSS.escape(c.key)}"]`);
    if (!el) {
      el = document.createElement("div");
      el.dataset.key = c.key;
      el.dataset.section = c.section;
      fresh.push(el);
    }
    order.push(el);
    guard(card, el, c);  // a card that fails keeps what it showed; the others are drawn
  }
  for (const el of [...grid.children]) if (!order.includes(el)) { if (sizes) sizes.unobserve(el); el.remove(); }
  // only touch the document order when it changed: moving a card would restart its pointers
  if (order.some((el, i) => grid.children[i] !== el)) grid.append(...order);
  for (const el of fresh) guard(grow, el, []);  // a card new to the page: its bars fill once, from empty
  guard(fx);
}

// -- live effects (config live.board.fx) ----------------------------------------------------
// Rebuilt natively from four UI libraries Chuen sent (23 Dec 2026): an orb in each agent card
// that spins while the agent works, a pulsing status chip on each running task, a halo on
// working cards, and rows that slide in only when they are new. Every number and word comes
// from D.board.fx; colours come from the page (the card's --c, the theme's --text and --bg);
// the chip words move on with the page's own clock tick (fxTick), so nothing runs a timer of
// its own; prefers-reduced-motion stops every animation (the CSS's global rule).
const fxSeen = new Set();
function fxOrb(canvas, card) {
  const cs = getComputedStyle(card), rs = getComputedStyle(document.documentElement), dpr = window.devicePixelRatio || 1;
  const px = parseFloat(rs.getPropertyValue("--fx-orb")) || 0;  // look.vars fx-orb
  const lane = cs.getPropertyValue("--c").trim(), hi = rs.getPropertyValue("--text").trim(), lo = rs.getPropertyValue("--bg").trim();
  if (!px || !lane || !canvas.getContext) return;
  canvas.width = canvas.height = Math.round(px * dpr);
 const x = canvas.getContext("2d"), r = px * dpr / 2;
  x.clearRect(0, 0, 2 * r, 2 * r);
  x.beginPath(); x.arc(r, r, r, 0, 2 * Math.PI); x.fillStyle = lane; x.fill();
  const shade = x.createRadialGradient(r, r, r * 0.2, r, r, r);  // depth: darker towards the rim
  shade.addColorStop(0, "transparent"); shade.addColorStop(1, lo || "transparent");
  x.globalAlpha = 0.55; x.fillStyle = shade; x.fill();
  const swirl = x.createRadialGradient(r * 0.6, r * 0.55, 0, r * 0.6, r * 0.55, r * 0.9);  // the swirl the spin shows
  swirl.addColorStop(0, hi || lane); swirl.addColorStop(1, "transparent");
  x.globalAlpha = 0.6; x.fillStyle = swirl; x.fill();
  x.globalAlpha = 0.35; x.lineWidth = r * 0.12; x.strokeStyle = hi || lane;
  x.beginPath(); x.arc(r, r, r * 0.62, -0.4, 1.1); x.stroke();
  x.beginPath(); x.arc(r, r, r * 0.38, 2.2, 3.5); x.stroke();
  x.globalAlpha = 1;
}
function fx() {
  const F = D.board.fx || {};
  const root = document.documentElement;
  root.classList.toggle("fx-on", !!F.enabled);
  if (!F.enabled) return;
  const ch = F.chip || {};
  const states = ch.states || [], now = new Set();
  for (const card of document.querySelectorAll("#grid > .w.agent")) {
    const live = !card.classList.contains("idle") && !!card.querySelector(".task:not(.sub)");
    card.classList.toggle("fx-live", live);
    const h = card.querySelector("h3");
    if (h && !h.querySelector(".fx-orb")) {
      const c = document.createElement("canvas");
      c.className = "fx-orb"; c.setAttribute("aria-hidden", "true");
      h.prepend(c); fxOrb(c, card);
    }
    if (!live) continue;
    card.querySelectorAll(".task:not(.sub)").forEach((t, i) => {
      if (!t.dataset.fxKey) t.dataset.fxKey = `${card.dataset.key}|${t.textContent}`;  // before the chip adds its words
      const key = t.dataset.fxKey;
      now.add(key);
      if (!fxSeen.has(key)) t.classList.add("fx-new");
      if (states.length && !t.querySelector(".fx-chip")) {
        const c = document.createElement("span");
        c.className = "fx-chip"; c.setAttribute("aria-hidden", "true"); c.dataset.i = String(i);
        const tag = t.querySelector(".badge");  // up front, beside the slot tag: a long title's end is clipped
        if (tag) tag.after(c); else t.prepend(c);
      }
    });
  }
  fxSeen.clear(); now.forEach(k => fxSeen.add(k));
  fxTick();
}
function fxTick() {  // called from tick(): each chip shows the state for its row and the current cycle
  const F = D && D.board.fx, ch = (F && F.chip) || {}, states = ch.states || [];
  const ms = parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--fx-cycle"));  // look.vars fx-cycle
  if (!F || !F.enabled || !states.length || !ms) return;
  const step = Math.floor(Date.now() / ms);
  document.querySelectorAll(".fx-chip").forEach(c => {
    const word = states[(step + Number(c.dataset.i || 0)) % states.length];
    if (c.textContent !== word) c.textContent = word;
  });
}
// -- focus that outlives a redraw ----------------------------------------------------------
// A live update replaces a card's (or the header's) HTML, and the focused element with it. Before
// the redraw: which of the config's scopes holds it, the config's ids it carries, and its place
// in that scope; after: the element with the same ids (none found = it is gone), or without ids
// the one in the same place, is focused again. Also how the drawer finds its way back on close.
const KB = () => (D && D.board.ix.keyboard) || {};
function spot(a) {
  const kb = KB();
  if (!a || a === document.body || !a.closest || !kb.scopes) return {el: a};
  const scope = a.closest(kb.scopes);
  if (!scope) return {el: a};
  const ids = {}, path = [];
  for (const n of kb.ids || []) if (a.hasAttribute(n)) ids[n] = a.getAttribute(n);
  for (let n = a; n !== scope; n = n.parentElement) path.unshift([...n.parentElement.children].indexOf(n));
  return {el: a, scope, ids, path, tag: a.tagName};
}
function found(s) {
  if (!s || !s.el) return null;
  if (s.el.isConnected) return s.el;
  if (!s.scope || !s.scope.isConnected) return null;
  const names = Object.keys(s.ids);
  if (names.length) {
    for (const el of s.scope.getElementsByTagName(s.tag)) if (names.every(n => el.getAttribute(n) === s.ids[n])) return el;
    return null;
  }
  let n = s.scope;
  for (const i of s.path) n = n && n.children[i];
  return n && n.tagName === s.tag ? n : null;
}
function refocus(s) {
  const a = document.activeElement;
  if (!s || !s.scope || (a && a !== document.body && a.isConnected)) return;  // focus is still somewhere: leave it
  const el = found(s);
  if (el) el.focus({preventScroll: true});
}

function draw() {
  if (!D) return;
  const b = D.board, k = b.cursor_cfg;
  const was = spot(document.activeElement);
  const q = document.activeElement && document.activeElement.id === "q" ? document.activeElement : null;
  const typing = q && [q.selectionStart, q.selectionEnd];  // where the caret was: an update does not move it
  document.title = b.title;
  guard(theme);
  guard(() => {
    root.style.setProperty("--cur-arrow", k.arrow_px + "px");
    root.style.setProperty("--cur-tag", k.tag_px + "px");
    root.style.setProperty("--cur-row", k.row_px + "px");
    root.style.setProperty("--cur-glide", k.glide_ms + "ms");
    for (const [name, v] of Object.entries(b.ix.vars)) root.style.setProperty(`--ix-${name}`, v);
    // every size the stylesheet uses (type, spacing, corners, motion): the config's "look"
    for (const [name, v] of Object.entries((b.look && b.look.vars) || {})) root.style.setProperty(`--${name}`, v);
    for (const [name, v] of Object.entries((b.compact && b.compact.vars) || {})) root.style.setProperty(`--cx-${name}`, v);
  });
  guard(() => { const t = $("top"); if (t.shownHtml !== b.header) { t.innerHTML = b.header; t.shownHtml = b.header; } });
  guard(rings, b.rings);
  guard(() => { const l = $("legend"); if (l && l.shownHtml !== b.legend) { l.innerHTML = b.legend || ""; l.shownHtml = b.legend; } });
  guard(() => { $("foot").textContent = D.words.foot; });
  guard(cards);
  guard(tabs);
  guard(dress, typing);
  guard(refocus, was);  // after dress: a redrawn row is focusable again only once dress has said so
  for (const step of [favicon, clock, timers, place, stamp, outdated, denisseSwitch, refreshButton]) guard(step);
  guard(live, online);
}

// -- the stamp: when the server last built this data; amber once that is too long ago ---------
function stamp() {
  const el = $("stamp"), f = D && D.fresh;
  if (!el || !f) return;
  if (!f.built) { el.textContent = ""; el.classList.remove("warn"); return; }
  const age = (f.age_s || 0) + (Date.now() - got) / 1000;
  const old = age > f.amber_after_s && (f.amber_in_game_mode || !(D.gamemode && D.gamemode.on));
  el.textContent = D.board.clock.join + fill(old ? f.words.old : f.words.updated, {time: f.built, min: Math.floor(age / 60)})
    + (f.unwatched || "")  // folders the server could not list on its last poll (live.fingerprint)
    + (f.upkeep || "");  // the hub's own last data refresh and restart for new code (atrium/upkeep.py)
  el.classList.toggle("warn", old);
  if (f.unwatched || f.upkeep_warn) el.classList.add("warn");
}

// -- the hub's own code changed on disk since this server started (atrium/backend.py) ----------
// A line under the header says so, with a button that restarts it. The server keeps serving the page
// files it started with (see take): a newer app.js against an older server's /data breaks the page.
let loaded = null, restarting = false, hubSaid = "";  // the page files this tab runs; a Restart pressed
function outdated() {
  const el = $("backend"), f = D && D.fresh, c = f && f.code, r = D && D.backend;
  if (!el) return;
  const on = !!(c && c.stale);
  if (el.hidden === on) el.hidden = !on;
  if (!on) return;
  let text = el.querySelector("[data-text]"), b = el.querySelector("button"), said = el.querySelector("[data-said]");
  if (!text) { text = document.createElement("span"); text.dataset.text = ""; el.append(text); }
  const words = loaded && c.page && loaded !== c.page ? c.newer : c.text;
  if (text.textContent !== words) text.textContent = words;
  if (r && !b) {
    b = document.createElement("button");
    b.type = "button"; b.className = "theme"; b.dataset.hubRestart = "";
    el.append(b);
  } else if (!r && b) { b.remove(); b = null; }
  if (b) { if (b.textContent !== r.words.button) b.textContent = r.words.button; b.disabled = restarting; }
  if (!said) { said = document.createElement("span"); said.dataset.said = ""; el.append(said); }
  if (said.textContent !== hubSaid) said.textContent = hubSaid;
}
document.addEventListener("click", e => {
  const b = e.target.closest("button[data-hub-restart]"), r = D && D.backend;
  if (!b || !r || restarting || !confirm(r.words.confirm)) return;
  restarting = true; hubSaid = r.words.restarting; outdated();
  fetch(r.http_path.replace(/^\//, ""), {method: "POST", headers: {"Content-Type": "application/json"},
                                         body: JSON.stringify({token: r.token})})
    .then(res => res.ok ? res.json() : res.text().then(t => { throw new Error(t || res.status); }))
    .then(j => { hubSaid = j.said; if (!j.ok) restarting = false; })  // ok: the stream drops and comes back by itself
    .catch(err => { hubSaid = fill(r.words.failed, {why: err.message}); restarting = false; })
    .finally(() => guard(outdated));
});

// -- the width: which of the config's widths the window is at or under -----------------------
// <html data-width> holds every name of "compact" -> "widths" (CSS px) the window fits in; the
// stylesheet lays the page out by those names (it writes no breakpoint of its own). At the
// compact_at width the compact view is on: the config's first cards come first, in its order,
// and every fold (an action log, a finished list) is shut until the reader opens it.
const widthAt = {};  // "(max-width: Npx)" -> its MediaQueryList, asked once
function fit() {
  const c = D.board.compact || {}, names = [];
  for (const [name, px] of Object.entries(c.widths || {})) {
    const q = `(max-width: ${Number(px)}px)`;
    if ((widthAt[q] = widthAt[q] || matchMedia(q)).matches) names.push(name);
  }
  root.dataset.width = names.join(" ");
  compact = !!c.compact_at && names.includes(c.compact_at);
  root.toggleAttribute("data-compact", compact);
  const first = c.first || [], grid = $("grid");
  for (const el of grid ? grid.children : []) {
    const i = first.indexOf(el.dataset.key);  // before every other card, the "first" card class too
    if (compact && i >= 0) el.style.order = String(i - first.length - 1); else el.style.removeProperty("order");
  }
  for (const d of document.querySelectorAll("details[data-fold]")) {
    d.open = !compact || opened.has(foldKey(d));
    const s = d.querySelector(":scope > summary");
    if (s) s.tabIndex = compact ? 0 : -1;  // on a wide window the fold is a heading, not a control
  }
}
const foldKey = d => "fold:" + d.dataset.fold;
// a card's source line: rendered shut; one the reader opened is opened again after every redraw
const srcKey = d => "src:" + d.dataset.src + ":" + (d.closest("[data-key]") || {dataset: {}}).dataset.key;
function sources() { for (const d of document.querySelectorAll("details[data-src]")) d.open = opened.has(srcKey(d)); }
// What the reader opened outlives a reload (the page reloads itself when its files change).
function keep() {
  const k = D.board.compact && D.board.compact.storage_key;
  if (k) try { localStorage.setItem(k, JSON.stringify([...opened])); } catch (e) {}
}
function readKept() {
  const k = D.board.compact && D.board.compact.storage_key;
  kept = true;
  if (!k) return;
  try { for (const key of JSON.parse(localStorage.getItem(k) || "[]")) if (typeof key === "string") opened.add(key); } catch (e) {}
}

// -- the study focus view (board.focus_page; config "live" -> "board" -> "focus") ------------------
// Inside one of his study slots it comes on by itself; the Focus button (or its key) switches it by
// hand until the next edge of a slot (or midnight), kept in the browser so a reload keeps it. While
// on, <html data-focus>: only the config's cards, in its order; in them only the rows it keeps (the
// study task picked, its deadline, what failed); every fold shut; nothing moves. Off again: the page
// as it was. It sends nothing to the server: no loop, KEATS, game mode or task runner request.
let focusOn = false, hand;  // on now; the reader's own choice {on, until, to_h, day}, null = the slots decide
// The folds that were open when focus came on, opened again when it ends: kept by who they are, not
// as elements, because a live update replaces a card's HTML (and every fold in it) while focus is on.
let reopen = new Set();
const FC = () => (D && D.board.focus) || {};
// Who a fold is across a redraw: its card's key, what it is (its data-fold, its data-src, else its
// class) and which of that kind it is in the card.
function foldId(d) {
  const sel = FC().folds, scope = d.closest("[data-key]") || document;
  const kind = x => x.dataset.fold !== undefined ? "fold:" + x.dataset.fold
                  : x.dataset.src !== undefined ? "src:" + x.dataset.src : "class:" + x.className;
  const k = kind(d), same = sel ? [...scope.querySelectorAll(sel)].filter(x => kind(x) === k) : [d];
  return [scope.dataset ? scope.dataset.key : "", k, same.indexOf(d)].join("|");
}
function hhmm(h, w) {
  if (h >= 24) return w.midnight;
  const m = Math.round(h * 60);
  return `${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`;
}
// h: hours since the server's midnight; a slot holds its start, not its end; none on a day off
const inSlot = (h, f) => !f.day_off && (f.slots || []).some(s => s.from_h <= h && h < s.to_h);
function edge(h, f) {  // when a choice made at h ends: the next start or end of a slot, else midnight
  let next = 24;
  if (f.override !== "day" && !f.day_off) for (const s of f.slots || []) for (const t of [s.from_h, s.to_h]) if (t > h && t < next) next = t;
  return next;
}
function focusState(h, f, mine, ms, day) {
  const auto = inSlot(h, f);
  const valid = !!mine && mine.until > ms && (!mine.day || mine.day === day);
  return {auto, on: valid ? mine.on : auto, hand: valid ? mine : null, to: edge(h, f)};
}
function handNow() {
  if (hand !== undefined) return hand;
  hand = null;
  const k = FC().storage_key;
  try {
    const v = k && JSON.parse(localStorage.getItem(k) || "null");
    if (v && typeof v.on === "boolean" && typeof v.until === "number") hand = v;
  } catch (e) {}
  return hand;
}
function handSave(v) {
  hand = v;
  const k = FC().storage_key;
  if (k) try { if (v) localStorage.setItem(k, JSON.stringify(v)); else localStorage.removeItem(k); } catch (e) {}
}
function focusPress() {
  const f = FC();
  if (!f.words || !D) return;
  const h = nowH(), s = focusState(h, f, handNow(), Date.now(), D.day), want = !s.on;
  if (want === s.auto) handSave(null);  // back to what the slots say
  else { const to = edge(h, f); handSave({on: want, until: Date.now() + (to - h) * 3600000, to_h: to, day: D.day}); }
  focus(true);
}
// The button's words and state, and the view itself: force = the cards were just redrawn.
function focus(force) {
  const f = FC(), b = $("focus");
  if (!f.words || !D) { if (b) b.hidden = true; return setFocus(false); }
  const s = focusState(nowH(), f, handNow(), Date.now(), D.day), w = f.words;
  if (hand && !s.hand) handSave(null);  // the choice ran out: the slots decide again
  if (b) {
    const to = hhmm(s.hand ? s.hand.to_h : s.to, w);
    const slots = f.day_off ? w.day_off : (f.slots || []).map(x => fill(w.slot, {from: x.from, to: x.to})).join(w.slots_join) || w.no_slots;
    const text = s.on ? fill(w.label_on, {to}) : w.label_off;
    const title = s.hand ? fill(s.on ? w.title_hand_on : w.title_hand_off, {to})
                : fill(s.on ? w.title_slot : w.title_off, {to, slots});
    if (b.textContent !== text) b.textContent = text;
    if (b.title !== title) b.title = title;
    b.setAttribute("aria-pressed", String(s.on));
    b.hidden = false;
  }
  if (force || s.on !== focusOn) setFocus(s.on);
}
const MARKS = ["data-focus-off", "data-focus-pick", "data-focus-due"];
function setFocus(on) {
  const was = focusOn, f = FC();
  focusOn = on;
  root.toggleAttribute("data-focus", on);
  for (const el of document.querySelectorAll(MARKS.map(m => `[${m}]`).join(","))) for (const m of MARKS) el.removeAttribute(m);
  if (!on) {
    if (was) {  // the page as it was: card order and folds (fit), source lines, what was open
      guard(fit); guard(sources);
      if (f.folds && reopen.size) for (const d of document.querySelectorAll(f.folds)) if (reopen.has(foldId(d))) d.open = true;
      reopen = new Set();
    }
    return guard(pack);
  }
  const grid = $("grid"), keep = f.cards || [];
  const card = k => grid.querySelector(`:scope > [data-key="${CSS.escape(k)}"]`);
  for (const el of grid.children) {
    const i = keep.indexOf(el.dataset.key);
    if (i < 0) el.setAttribute("data-focus-off", ""); else el.style.order = String(i - keep.length - 1);
  }
  const pc = f.pick_card && card(f.pick_card);
  const pick = pc && ((f.pick && pc.querySelector(f.pick)) || (f.pick_fallback && pc.querySelector(f.pick_fallback)));
  if (pick) pick.setAttribute("data-focus-pick", "");
  const dc = f.due_card && card(f.due_card);
  if (dc && f.due) {  // the picked task's deadline, else the soonest ones
    const all = [...dc.querySelectorAll(f.due)], id = pick && pick.dataset.id;
    let mine = id && f.due_attr ? all.filter(r => r.getAttribute(f.due_attr) === id) : [];
    if (!mine.length) mine = all.slice(0, Math.max(0, Number(f.due_fallback) || 0));
    for (const r of mine) r.setAttribute("data-focus-due", "");
  }
  for (const [k, sel] of Object.entries(f.rows || {})) {
    const c = sel && card(k);
    if (c) for (const r of c.querySelectorAll(sel)) if (!(f.keep && r.matches(f.keep))) r.setAttribute("data-focus-off", "");
  }
  if (f.folds) for (const d of document.querySelectorAll(f.folds)) {
    if (!was && d.open) reopen.add(foldId(d));
    d.open = false;
  }
  guard(pack);  // fewer cards and rows: packed again (the grid's columns may be fewer too)
}

// -- packing: every card as tall as what it holds and as wide as it needs (config "layout") ----------
// Chuen, 25 Nov 2026: "too much blank stuff in the hub" (a card one line long stretched to the height
// of the tall card beside it, a card with one task spanned the page, Focus mode's three cards left a
// column empty). So the grid is "packed": its columns are the config's for the window's width
// name (fewer when the cards on show need fewer: fill), each card spans what its class asks, what
// its items need (count: the suggestions card, one column a task) or, when it holds little text (light), less;
// and it takes as many rows of row_px as its own height needs, so the next card moves up under it
// and a later one fills a hole (dense). It runs after every redraw, focus change and resize, and
// when a card changes size by itself (a row or fold opened, the filter): a ResizeObserver asks.
const LY = () => (D && D.board.layout) || {};
const shows = el => el.getClientRects().length > 0;
function widthName(cols) {  // of the window's width names, the narrowest the map has; else the default
  const px = (D.board.compact && D.board.compact.widths) || {};
  const on = (root.dataset.width || "").split(" ").filter(n => cols && n in cols).sort((a, b) => px[a] - px[b]);
  return on[0] || LY().default_width;
}
function put(style, prop, v) { if (style[prop] !== v) style[prop] = v; }
function ownText(el, skip) {  // the card's text a reader sees, without its heading and the skip parts
  const len = n => n.innerText.replace(/\s+/g, " ").trim().length;
  let n = len(el);
  if (skip) for (const s of el.querySelectorAll(skip)) {
    const outer = s.parentElement && s.parentElement.closest(skip);
    if (!(outer && el.contains(outer)) && shows(s)) n -= len(s);
  }
  return n;
}
function classSpan(el, L) {
  let s = 1;
  for (const [cls, n] of Object.entries(L.spans || {})) if (el.classList.contains(cls)) s = Math.max(s, Number(n) || 1);
  return s;
}
function overflows(card) {  // whether anything in the card reaches past its inner edges
  const r = card.getBoundingClientRect(), s = getComputedStyle(card);
  const left = r.left + (parseFloat(s.borderLeftWidth) || 0), right = r.right - (parseFloat(s.borderRightWidth) || 0);
  if (card.scrollWidth > card.clientWidth + 1) return true;
  for (const el of card.querySelectorAll("*")) {
    const b = el.getBoundingClientRect();
    if (b.width && (b.right > right + 1 || b.left < left - 1)) return true;
  }
  return false;
}
let sizes = null, packing = false, packAsked = false;  // the ResizeObserver; pack running; one asked for
function unpack(grid) {
  if (!grid.classList.contains("packed")) return;
  grid.classList.remove("packed");
  for (const p of ["grid-template-columns", "grid-auto-rows"]) grid.style.removeProperty(p);
  for (const el of grid.children) for (const p of ["grid-column", "grid-row"]) el.style.removeProperty(p);
  for (const c of Object.values(LY().count || {})) for (const n of c.inner ? grid.querySelectorAll(c.inner) : []) n.style.removeProperty("grid-template-columns");
  const box = $("rings");
  if (box) { box.style.removeProperty("grid-template-columns"); for (const n of box.children) n.style.removeProperty("grid-column"); }
}
function ringCols(L) {  // the stat tiles side by side, and the line the quiet ones collapsed into
  const box = $("rings"), R = L.rings;
  if (!box || !R) return;
  const tiles = box.querySelectorAll(":scope > [data-ring]").length, q = box.querySelector(":scope > [data-ring-quiet]");
  const most = Math.max(1, Number((R.columns || {})[widthName(R.columns)]) || 1);
  const qs = q ? Math.max(1, Number(q.dataset.span) || 1) : 0;
  const cols = Math.max(1, Math.min(most, tiles + qs));
  put(box.style, "gridTemplateColumns", `repeat(${cols}, minmax(0, 1fr))`);
  if (!q) return;
  const left = cols - tiles % cols;  // what is left of the tiles' last row; too little: a row of its own
  put(q.style, "gridColumn", `span ${left >= Math.min(qs, cols) ? left : cols}`);
}
// A tooltip hangs from its element's left; one that would run past the window's right edge (it
// counts there even while hidden: the page scrolled sideways) hangs from its right instead.
function tipsFit() {
  const edge = root.clientWidth;
  const px = v => parseFloat(v) || 0;
  for (const el of document.querySelectorAll("[data-tip]")) {
    el.removeAttribute("data-tip-end");  // measured where it hangs by default
    const r = el.getBoundingClientRect(), a = getComputedStyle(el, "::after"), at = px(a.left);
    const width = px(a.width) + px(a.paddingLeft) + px(a.paddingRight) + px(a.borderLeftWidth) + px(a.borderRightWidth);
    if (r.left + at + width > edge && r.right - at - width >= 0) el.setAttribute("data-tip-end", "");
  }
}
function pack() {
  const L = LY(), grid = $("grid");
  if (!grid || !D) return;
  if (!L.on) { unpack(grid); return tipsFit(); }
  packing = true;
  try {
    grid.classList.add("packed");
    ringCols(L);
    const base = Math.max(1, Number((L.columns || {})[widthName(L.columns)]) || 1);
    const cards = [...grid.children].filter(shows), want = new Map(), counted = new Map(), narrowed = new Map();
    for (const el of cards) {
      const sec = el.dataset.section, c = (L.count || {})[sec], light = L.light;
      let s = classSpan(el, L);
      if (c) {
        const n = [...el.querySelectorAll(c.items)].filter(shows).length, per = Number(c.per) || 1;
        s = Math.min(Math.max(n * per, Number(c.min) || 1), Number(c.max) || base);
        counted.set(el, {c, n, per});
      } else if (light && !(light.except || []).includes(sec) && s > light.span && ownText(el, light.skip) <= light.chars) {
        narrowed.set(el, s);  // its own span, for when the narrow one is too tight for it
        s = light.span;
      }
      want.set(el, Math.max(1, s));
    }
    const total = [...want.values()].reduce((a, b) => a + b, 0);
    const cols = L.fill && total > 0 && total < base ? total : base, row = Math.max(1, Number(L.row_px) || 1);
    put(grid.style, "gridTemplateColumns", `repeat(${cols}, minmax(0, 1fr))`);
    put(grid.style, "gridAutoRows", `${row}px`);
    for (const el of cards) {
      const s = Math.min(want.get(el), cols), k = counted.get(el);
      put(el.style, "gridColumn", `span ${s}`);
      const inner = k && k.c.inner && el.querySelector(k.c.inner);
      if (inner) put(inner.style, "gridTemplateColumns", `repeat(${Math.max(1, Math.min(k.n, Math.floor(s / k.per)))}, minmax(0, 1fr))`);
    }
    // a card narrowed for having little text whose rows then run past its edge (fixed name and
    // value columns) widens again, a column at a time, up to its own span
    if (L.fit) for (const [el, own] of narrowed) {
      for (let s = want.get(el); s < Math.min(own, cols) && overflows(el); s++) put(el.style, "gridColumn", `span ${s + 1}`);
    }
    // the rows once every width is in: a card's own height, and the gap under it
    const gap = parseFloat(getComputedStyle(grid).columnGap) || 0;
    for (const el of cards) put(el.style, "gridRow", `span ${Math.max(1, Math.ceil((el.getBoundingClientRect().height + gap) / row))}`);
  } finally { packing = false; }
  tipsFit();
  if (typeof ResizeObserver !== "function") return;
  sizes = sizes || new ResizeObserver(() => {
    if (packing || packAsked) return;
    packAsked = true;
    requestAnimationFrame(() => { packAsked = false; guard(pack); });
  });
  for (const el of grid.children) if (!el.sized) { sizes.observe(el); el.sized = true; }
}
addEventListener("storage", e => { if (D && e.key === FC().storage_key) { hand = undefined; guard(focus, true); } });  // another tab

// -- what answers the reader -------------------------------------------------------------
// After every redraw: the opened cards stay open, the tooltips, the filter and its text are put back.
function dress(typing) {
  const ix = D.board.ix;
  if (!kept) readKept();
  guard(fit);
  guard(sources);
  // cards that open (by their key) and rows inside a card that open (by their data-open)
  for (const el of document.querySelectorAll([ix.expand, ix.expand_rows].filter(Boolean).join(","))) {
    const on = opened.has(openKey(el));
    el.classList.toggle("open", on);
    el.tabIndex = 0;
    el.setAttribute("role", "button");
    el.setAttribute("aria-expanded", on);
  }
  // rows that answer a click (a task row opens its drawer, a hot.md bullet runs) answer Tab and
  // the activate keys too; a link or a button among them already does
  const kb = ix.keyboard || {};
  if (kb.rows) for (const el of document.querySelectorAll(kb.rows)) {
    if ((kb.native && el.matches(kb.native)) || (el.dataset.run !== undefined && !D.run)) continue;
    el.tabIndex = 0;
    if (!el.hasAttribute("role")) el.setAttribute("role", "button");
  }
  for (const t of ix.tips) for (const el of document.querySelectorAll(t.selector)) el.dataset.tip = t.text;
  if (seg === null) { try { seg = localStorage.getItem(ix.filter.storage_key); } catch (e) {} seg = seg || ix.filter.default; }
  const q = $("q");
  if (q) {
    if (q.value !== query) q.value = query;
    if (typing && document.activeElement !== q) {
      q.focus();
      try { if (typing[0] !== null) q.setSelectionRange(typing[0], typing[1]); } catch (e) {}
    }
  }
  sift(false);
  said();
  sgShow();
  guard(focus, true);  // last: it hides and shuts what the steps above put back
}
const openKey = el => el.dataset.open || el.dataset.key;
function toggle(card) {
  const key = openKey(card);
  if (opened.has(key)) opened.delete(key); else opened.add(key);
  card.classList.toggle("open", opened.has(key));
  card.classList.toggle("opening", opened.has(key));  // what it holds fades in on this click only, not on every redraw
  card.setAttribute("aria-expanded", opened.has(key));
  keep();
}
// The filter: one highlight slides under the chosen segment (a clip that moves; no width is
// animated); the other groups and, with text in the quick filter, the rows without it are hidden:
// task rows, roadmap rows and loop summaries alike (the config's rows), each read without the
// parts the config skips. Beside the box: how many rows match, or that none does.
function rowText(r, skip) {
  if (!skip || !r.querySelector(skip)) return r.textContent;
  const copy = r.cloneNode(true);
  for (const el of copy.querySelectorAll(skip)) el.remove();
  return copy.textContent;
}
function sift(glide) {
  const bar = document.querySelector("[data-filter]"), f = D.board.ix.filter, words = f.words || {};
  const text = query.trim().toLowerCase(), rows = [...document.querySelectorAll(f.rows)];
  for (const r of rows) r.toggleAttribute("data-off", !!text && !rowText(r, f.skip).toLowerCase().includes(text));
  if (bar) guard(segments, bar, f, glide);
  // after the segment: a row its group hides is neither a match nor one of the total
  const open = rows.filter(r => !(r.parentElement && r.parentElement.closest("[data-off]")));
  const hits = open.filter(r => !r.hasAttribute("data-off"));
  const n = bar && bar.parentElement.querySelector("[data-matches]");
  if (n) {
    n.hidden = !text;
    n.textContent = !text ? "" : fill(hits.length ? (words.count || "") : (words.none || ""),
                                      {n: hits.length, total: open.length, q: query.trim()});
  }
  const card = bar && bar.closest(".w"), none = card && card.querySelector("[data-none]");
  if (!none) return;
  if (none.emptyText === undefined) none.emptyText = none.textContent;  // the segment's own words
  const groupsLeft = [...treeGroups(card)].some(g => !g.hasAttribute("data-off"));
  const treeHits = hits.some(r => card.contains(r));
  none.textContent = groupsLeft && words.none ? fill(words.none, {q: query.trim()}) : none.emptyText;
  none.hidden = groupsLeft && (!text || treeHits);
}
function segments(bar, f, glide) {
  const all = [...bar.querySelectorAll("[data-seg]")];
  const on = all.find(b => b.dataset.seg === seg) || all.find(b => b.dataset.seg === f.default) || all[0];
  if (!on) return;
  const groups = JSON.parse(on.dataset.groups), pill = bar.querySelector(".slide"), card = bar.closest(".w");
  for (const b of all) { b.classList.toggle("on", b === on); b.setAttribute("aria-pressed", b === on); }
  pill.classList.toggle("still", !glide);
  // all four sides: on a phone the segments wrap onto a second line and the highlight follows
  const before = on.offsetLeft - pill.offsetLeft, after = pill.offsetWidth - before - on.offsetWidth;
  const above = on.offsetTop - pill.offsetTop, below = pill.offsetHeight - above - on.offsetHeight;
  const px = n => `${Math.max(0, n)}px`;
  pill.style.clipPath = `inset(${px(above)} ${px(after)} ${px(below)} ${px(before)} round ${getComputedStyle(on).borderRadius})`;
  for (const g of treeGroups(card)) g.toggleAttribute("data-off", groups.length > 0 && !groups.includes(g.dataset.group));
}
// The tree's groups only: a hot.md bullet carries its group's title in data-group too (for its
// run button), and taken for a group it would lose its text filtering and be hidden by its own segment.
const treeGroups = card => card.querySelectorAll("ul[data-group]");
// The drawer: one task's run, report and reviewer, read on demand from the page's own server.
// While it is open it is a dialog: the rest of the page is inert (the veil stays clickable), Tab
// goes round inside it (trap), and closing puts focus back where it was, or on the same row redrawn.
const HELP = Symbol("help");  // what the drawer holds while it shows the keyboard help, not a task
function closer() {
  const x = document.createElement("button");
  x.type = "button"; x.className = "x"; x.dataset.close = ""; x.textContent = D.board.ix.words.close;
  return x;
}
function drawer(what, label, kids) {
  const d = $("drawer");
  if (!d.classList.contains("on")) back = spot(document.activeElement);
  shown = what;
  d.replaceChildren(...kids);
  d.classList.add("on"); $("scrim").classList.add("on");
  d.setAttribute("aria-hidden", "false");
  d.setAttribute("role", "dialog");
  d.setAttribute("aria-modal", "true");
  if (label) d.setAttribute("aria-label", label); else d.removeAttribute("aria-label");
  for (const el of document.body.children) if (el !== d && el.id !== "scrim") el.inert = true;
  kids[0].focus();
}
function trap(e) {
  const d = $("drawer"), sel = KB().focusable;
  const all = sel ? [...d.querySelectorAll(sel)].filter(el => el.getClientRects().length) : [];
  if (!all.length) return e.preventDefault();
  const i = all.indexOf(document.activeElement);
  if (e.shiftKey ? i <= 0 : (i < 0 || i === all.length - 1)) { e.preventDefault(); all[e.shiftKey ? all.length - 1 : 0].focus(); }
}
// The keyboard help: every key the config's help lists, as keycaps, and what it does.
function help() {
  const kb = KB(), keys = D.board.ix.keys, names = kb.key_names || {}, w = kb.words || {};
  const h = document.createElement("h2"), dl = document.createElement("dl");
  h.textContent = w.title || "";
  for (const row of kb.help || []) {
    const ks = row.keys || (row.key === "activate" ? kb.activate || []
             : row.key === "gamemode" ? (D.gamemode && D.gamemode.key ? [D.gamemode.key] : [])
             : keys[row.key] ? [keys[row.key]] : []);
    if (!ks.length) continue;
    const dt = document.createElement("dt"), dd = document.createElement("dd");
    ks.forEach((k, i) => {
      if (i) dt.append(w.or || "");
      const c = document.createElement("kbd");
      c.textContent = names[k] || k;
      dt.append(c);
    });
    dd.textContent = row.text;
    dl.append(dt, dd);
  }
  drawer(HELP, w.title, [closer(), h, dl]);
}
function show(id) {
  const w = D.board.ix.words, kids = [closer()], body = document.createElement("div");
  body.className = "body none"; body.textContent = w.loading;
  const leaf = document.querySelector(`li[data-task="${CSS.escape(id)}"]`);
  if (D.run && leaf) {  // run this task as a prompt (atrium/run_claude.py)
    const r = document.createElement("button");
    r.type = "button"; r.className = "run"; r.textContent = D.run.words.button;
    r.dataset.runTask = id; r.dataset.status = leaf.dataset.status || "";
    kids.push(r);
  }
  kids.push(body);
  drawer(id, (KB().words || {}).drawer, kids);
  fetch(D.board.ix.path.replace(/^\//, "") + "?id=" + encodeURIComponent(id)).then(r => r.json())
    .then(j => { if (shown === id) { body.className = "body"; body.innerHTML = j.html; } })
    .catch(() => { if (shown === id) body.textContent = w.failed; });
}
// Run as a prompt: the server opens the coding agent in a new window on the laptop (atrium/run_claude.py).
function runPrompt(what, btn) {
  const r = D && D.run;
  if (!r) return;
  if (btn) btn.disabled = true;
  fetch(r.http_path.replace(/^\//, ""), {method: "POST", headers: {"Content-Type": "application/json"},
                                         body: JSON.stringify(Object.assign({token: r.token}, what))})
    .then(res => res.ok ? res.json() : res.text().then(t => { throw new Error(t || res.status); }))
    .then(() => { if (btn) btn.textContent = r.words.started; })
    .catch(err => { alert(fill(r.words.failed, {why: err.message})); if (btn) btn.disabled = false; });
}
function shut() {
  if (shown === null) return;
  shown = null;
  $("drawer").classList.remove("on"); $("scrim").classList.remove("on");
  $("drawer").setAttribute("aria-hidden", "true");
  for (const el of document.body.children) el.inert = false;
  const to = found(back);
  back = null;
  if (to) to.focus();
}
function nextTheme() {
  const cycle = D.board.theme_cycle || Object.keys(D.board.theme);
  const next = cycle[(cycle.indexOf(scheme()) + 1) % cycle.length];
  try { localStorage.setItem(D.board.theme_storage_key, next); } catch (e) {}
  theme();
}

// Game mode (orchestra/gamemode.py): one POST turns it on or off. Before ON, and only while tasks
// are running, ask first: they will be stopped, parked and requeued when it goes off again.
let switching = false;
function gameMode() {
  const g = D && D.gamemode, b = $("gamemode");
  if (!g || !b || switching) return;
  const turnOn = b.dataset.on !== "1", n = Number(b.dataset.running) || 0;
  if (turnOn && n > 0 && !confirm(n === 1 ? g.confirm_one : fill(g.confirm_many, {n}))) return;
  switching = true;
  b.disabled = true;
  b.textContent = g.busy;
  fetch(g.http_path.replace(/^\//, ""), {method: "POST", headers: {"Content-Type": "application/json"},
                                         body: JSON.stringify({on: turnOn})})
    .then(r => r.ok ? r.json() : r.text().then(t => { throw new Error(t || r.status); }))
    .then(fetchData)
    .catch(err => alert(fill(g.failed, {why: err.message})))
    .finally(() => { switching = false; if (D) draw(); });
}

// The Denisse switch (atrium/denisse_switch.py): the server sends the button in its state now with
// every /data (D.denisse.html); it sits in the header before Theme, after Game mode. One POST, with
// the page's token, starts Denisse (the tray and its orb) or asks her to close.
let denisseBusy = false;
function denisseSwitch() {
  const d = D && D.denisse, top = $("top");
  let b = $("denisse");
  if (!d) { if (b) b.remove(); return; }
  if (!top) return;
  if (!b || b.shownHtml !== d.html) {
    const tpl = document.createElement("template");
    tpl.innerHTML = d.html;
    const nb = tpl.content.firstElementChild;
    if (!nb) return;
    nb.shownHtml = d.html;
    if (b) b.replaceWith(nb);
    else { const at = $("theme"); if (at && at.parentElement) at.before(nb); else top.append(nb); }
    b = nb;
  }
  b.disabled = denisseBusy;
  if (denisseBusy && b.textContent !== d.words.busy) { b.textContent = d.words.busy; b.shownHtml = ""; }
}
function denissePress() {
  const d = D && D.denisse, b = $("denisse");
  if (!d || !b || denisseBusy) return;
  const turnOn = b.dataset.on !== "1";
  denisseBusy = true;
  guard(denisseSwitch);
  fetch(d.http_path.replace(/^\//, ""), {method: "POST", headers: {"Content-Type": "application/json"},
                                         body: JSON.stringify({token: d.token, on: turnOn})})
    .then(r => r.ok ? r.json() : r.text().then(t => { throw new Error(t || r.status); }))
    .then(j => { if (!j.ok) alert(fill(d.words.failed, {why: j.said})); })
    .catch(err => alert(fill(d.words.failed, {why: err.message})))
    .finally(() => { denisseBusy = false; guard(denisseSwitch); fetchData(); });
}

// Refresh (atrium/refresh.py): one POST with the page's token makes the server write its tables and
// rebuild now. While it runs the button is disabled with a spinner; a second press (or key) joins
// nothing here: the server joins it too. After it, a short line says how long it took or names what failed.
let refreshBusy = false, toastTimer = 0;
function refreshButton() {
  const b = $("refresh");
  if (!b) return;
  if (!D || !D.refresh) { b.remove(); return; }
  b.disabled = refreshBusy;
  b.classList.toggle("busy", refreshBusy);
  b.setAttribute("aria-busy", refreshBusy ? "true" : "false");
}
function toast(text, duration) {
  let t = $("toast");
  if (!t) {
    t = document.createElement("div");
    t.id = "toast"; t.className = "toast"; t.setAttribute("role", "status");
    document.body.append(t);
  }
  t.textContent = text; t.classList.add("on");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove("on"), duration);
}
function refreshPress() {
  const r = D && D.refresh;
  if (!r || refreshBusy) return;
  refreshBusy = true;
  guard(refreshButton);
  fetch(r.http_path.replace(/^\//, ""), {method: "POST", headers: {"Content-Type": "application/json"},
                                         body: JSON.stringify({token: r.token})})
    .then(res => res.ok ? res.json() : res.text().then(t => { throw new Error(t || res.status); }))
    .then(j => {
      const names = Object.keys(j.failed || {});
      toast(j.said && !names.length && !j.ok ? j.said
            : j.throttled ? fill(r.words.toast_throttled, {s: j.took_s})
            : names.length ? fill(r.words.toast_failed, {s: j.took_s, names: names.join(r.words.names_join)})
            : fill(r.words.toast_ok, {s: j.took_s}), r.toast_ms);
    })
    .catch(err => toast(fill(r.words.toast_error, {why: err.message}), r.toast_ms))
    .finally(() => { refreshBusy = false; guard(refreshButton); fetchData(); });
}

function live(on) {
  online = on;
  const dot = $("dot"), state = $("state");
  if (dot) dot.classList.toggle("off", !on);
  if (D && state) state.textContent = on ? D.words.live : D.words.stale;
}

// A full copy of the data. Another server run (it restarted) counts as new even when its version
// number happens to match; page files other than the ones this tab runs mean it reloads itself.
// f.page is the generation the server serves, read when it started (atrium/live.py Assets), so it
// changes only with another run and always matches that run's Python: a stale hub keeps serving
// this tab's app.js, and the restarted one's is the pair its /data needs.
// Late answers: a /data asked before an update but answered after it would put the older board
// back, old task states and buttons with it. Every answer has a number in the order
// this tab met it: a /data its ask's (asked before an update arrives = smaller), a stream update
// its arrival's. Within one server run the version decides: an older one, or the same one from an
// earlier day, is dropped, and the same one answered for an earlier ask changes nothing. Another
// run is taken only when it was asked for after the answer last taken and is not one this tab has
// left (up to f.runs_kept of those remembered): a restarted hub counts from 1 again and is taken.
let asked = 0, lastAsk = 0, dropped = 0;  // answers numbered so far, the last one taken's, how many were late
const left = [];  // server runs this tab has left, newest last
function late(d, n) {
  const was = D && D.fresh, f = d.fresh;
  if (!was || !f) return false;
  if (f.boot !== was.boot) return left.includes(f.boot) || n < lastAsk;
  if (d.version !== D.version) return d.version < D.version;
  return (d.day || "") < (D.day || "") || (n < lastAsk && d.day === D.day);
}
function take(d, n) {
  if (n === undefined) n = ++asked;  // an answer nobody numbered is as new as it gets
  if (late(d, n)) { dropped++; return; }
  const first = !D, was = D && D.fresh, f = d.fresh;
  if (was && f && f.boot !== was.boot && !left.includes(was.boot)) {
    left.push(was.boot);
    left.splice(0, Math.max(0, left.length - Math.max(1, f.runs_kept || 1)));
  }
  lastAsk = Math.max(lastAsk, n);
  if (f && loaded === null) loaded = f.page;
  if (f && !ONCE && f.reload_on_new_page && f.page !== loaded) return location.reload();
  if (was && f && f.boot !== was.boot) { restarting = false; hubSaid = ""; }  // a new run: a Restart is done
  if (!D || d.version !== D.version || d.day !== D.day || (was && f && f.boot !== was.boot)) { D = d; got = Date.now(); draw(); }
  else { D.now_h = d.now_h; D.fresh = f; D.run = d.run; D.loop = d.loop; D.keats = d.keats; D.dive = d.dive; D.study = d.study; D.backend = d.backend; D.denisse = d.denisse; D.refresh = d.refresh; got = Date.now(); guard(stamp); guard(outdated); guard(denisseSwitch); }
  still = false;
  live(true);
  if (first) tick();
}
// The stream's quiet beat: the server's clock and when the data was last built. Anything else that
// changed (another server run, another day, new page files) is fetched whole.
function beat(s) {
  const f = D && D.fresh;
  if (!f) return;
  if (s.boot !== f.boot || s.page !== f.page || s.day !== D.day) return fetchData();
  D.now_h = s.now_h;
  Object.assign(f, s);
  got = Date.now();
  stamp();
  guard(outdated);  // the hub's code went stale between updates: the beat says so
  live(true);
}
function fetchData() {
  const n = ++asked;  // numbered when asked: an update that arrives before the answer is newer than it
  return fetch("data")
    .then(r => r.ok ? r.json() : r.text().then(t => { throw Object.assign(new Error(t), {said: true}); }))
    .then(d => take(d, n))
    .catch(err => { if (n < lastAsk) return; live(false); if (!D && err.said) $("foot").textContent = err.message; });  // nothing built yet: the server's reason
}

// -- the stream, and getting it back --------------------------------------------------------
let retry = null, wait = 0, heard = 0;  // the pending retry, its wait in ms, when the stream last spoke
function drop() {
  if (es) { es.close(); es = null; }
  if (retry) { clearTimeout(retry); retry = null; }
}
// The stream failed or went silent (the server restarted, the laptop slept): close it and open a
// new one, waiting a little longer after each failed try. Every wait is the config's ("fresh").
function again() {
  live(false);
  const f = D && D.fresh;
  if (!f) {  // nothing shown yet, so no settings: the browser retries by the stream's own retry: line
    if (es && es.readyState === EventSource.CLOSED) es = null;  // it gave up: a visible tab or the network coming back asks again
    return;
  }
  drop();
  wait = Math.min(wait ? wait * f.retry_grow : f.retry_ms, f.retry_max_ms);
  retry = setTimeout(() => { retry = null; connect(); }, wait);
}
function connect() {
  if (es || retry || document.hidden) return;
  fetchData();  // first paint without waiting on the stream
  if (ONCE) return;
  const mine = es = new EventSource("events");
  heard = Date.now();  // a new stream gets its full silent_s to speak, not what was left of the last one's
  const hear = (e, use) => { if (es !== mine) return; heard = Date.now(); wait = 0; guard(() => use(JSON.parse(e.data))); };
  mine.addEventListener("update", e => hear(e, take));
  mine.addEventListener("stamp", e => hear(e, beat));
  mine.onopen = () => { if (es === mine) { heard = Date.now(); live(true); } };
  mine.onerror = () => { if (es === mine) again(); };
}
// A stream that looks open but has sent nothing for too long is not one (checked on the tick).
function watch() {
  const f = D && D.fresh;
  if (es && f && heard && Date.now() - heard > f.silent_s * 1000) again();
}

// No tab visible: close the stream, so the laptop does no work for a page nobody sees.
document.addEventListener("visibilitychange", () => {
  if (document.hidden) drop(); else { still = true; wait = 0; connect(); }
});
addEventListener("online", () => { if (!es) { drop(); wait = 0; connect(); } });
// A new width moves the rows: put the cursors back where they belong, without a glide.
// It may also cross one of the config's widths: the layout, the card order and the folds follow.
addEventListener("resize", () => { if (D) { guard(fit); guard(focus, true); still = true; place(); still = false; sift(false); } });
// The clock and the lane timers tick; only while the tab is visible.
function tick() {
  if (!document.hidden) for (const step of [clock, timers, stamp, watch, fxTick]) guard(step);
  guard(focus, false);  // a slot starting or ending, a choice running out (only a change redraws it)
  setTimeout(tick, D.board.clock.tick_ms);
}
// The board is redrawn with every update, so every click is caught here: the theme button, the
// drawer's close and the veil behind it, a filter segment, a task row, a card that opens. An
// activate key on a focused row or card comes here too (e = null), confirmations and all.
document.addEventListener("click", e => { if (D) act(e.target, e); });
function act(t, e) {
  const ix = D.board.ix;
  if (t.closest("#theme")) return nextTheme();
  if (t.closest("#keyhelp")) return help();
  if (t.closest("#focus")) return focusPress();
  if (t.closest("#refresh")) return refreshPress();
  if (t.closest("#gamemode")) return gameMode();
  if (t.closest("#denisse")) return denissePress();
  if (t.closest("[data-close]") || t.id === "scrim") return shut();
  const rb = t.closest("button[data-run-task]");
  if (rb) return runPrompt({kind: "task", id: rb.dataset.runTask, status: rb.dataset.status}, rb);
  if (t.closest("#drawer")) return;
  const s = t.closest("[data-seg]");
  if (s) {
    seg = s.dataset.seg;
    try { localStorage.setItem(ix.filter.storage_key, seg); } catch (err) {}
    return sift(true);
  }
  const fs = focusOn && FC().folds && t.closest("summary");
  if (fs && fs.parentElement.matches(FC().folds)) { if (e) e.preventDefault(); return; }  // shut while focus is on
  const src = t.closest("details[data-src] > summary");
  if (src) {  // a card's source line (atrium/freshness.py): opens and shuts anywhere, remembered
    const d = src.parentElement;
    if (d.open) opened.delete(srcKey(d)); else opened.add(srcKey(d));
    return keep();
  }
  const sum = t.closest("details[data-fold] > summary");
  if (sum) {  // a fold: shut and opened only in the compact view, and remembered; elsewhere it stays open
    if (!compact) { if (e) e.preventDefault(); return; }
    const d = sum.parentElement;
    if (d.open) opened.delete(foldKey(d)); else opened.add(foldKey(d));
    return keep();
  }
  if (t.closest("button, a, input, summary") || (e && String(getSelection()))) return;  // its own job, or text being selected
  const hot = t.closest("li[data-run]");
  if (hot && D.run) {  // an open hot.md bullet: ask, then run it as a prompt
    if (!confirm(fill(D.run.words.confirm, {text: hot.dataset.text}))) return;
    return runPrompt({kind: hot.dataset.run, group: hot.dataset.group, text: hot.dataset.text}, null);
  }
  const row = t.closest(ix.rows);
  if (row) return show(row.dataset.task);
  const card = (ix.expand_rows && t.closest(ix.expand_rows)) || t.closest(ix.expand);  // a row that opens, else its card
  if (card) toggle(card);
}
document.addEventListener("input", e => { if (D && e.target.id === "q") { query = e.target.value; sift(false); } });
// Keys (which ones: the config): the theme, game mode, the quick filter, the help, closing the
// drawer; Tab goes round inside the open drawer; an activate key on a focused row or card presses
// it like a click. Nothing fires while typing in an editable field (Escape still clears the filter).
const editable = t => { const s = KB().editable; return !!(t && t.closest && (t.isContentEditable || (s && t.closest(s)))); };
function pressable(t) {
  const ix = D.board.ix, kb = KB(), sel = [kb.rows, ix.expand, ix.expand_rows].filter(Boolean).join(",");
  return !!(sel && t && t.matches && t.matches(sel) && !(kb.native && t.matches(kb.native)));
}
document.addEventListener("keydown", e => {
  if (!D) return;
  const k = D.board.ix.keys, kb = KB(), t = e.target, plain = !(e.ctrlKey || e.metaKey || e.altKey);
  if (shown !== null && kb.cycle && e.key === kb.cycle && plain) return trap(e);
  if (!plain) return;
  if (e.key === k.close) {
    if (shown !== null) shut();
    else if (t.id === "q") { query = t.value = ""; t.blur(); sift(false); }
    return;
  }
  if (editable(t)) return;
  if ((kb.activate || []).includes(e.key) && pressable(t)) { e.preventDefault(); return act(t, null); }
  if (e.key === k.theme) nextTheme();
  else if (k.focus && e.key === k.focus) focusPress();
  else if (k.refresh && e.key === k.refresh) refreshPress();
  else if (D.gamemode && e.key === D.gamemode.key) gameMode();
  else if (k.help && e.key === k.help) { e.preventDefault(); if (shown === HELP) shut(); else help(); }
  else if (e.key === k.filter && $("q") && shown === null) { e.preventDefault(); $("q").focus(); $("q").select(); }
});
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => { if (D) theme(); });
// The Loop card's Start / Stop (atrium/loop.py): one POST with the page's token; the server starts
// the config's command in a new console window or writes the loop's STOP file, and answers with
// what it did. That line stays under the row (across redraws) for as long as the config says.
// While a press is out, every button of that row stays disabled, through any redraw, until the
// answer and the redraw after it are in (the server takes one press per repo at a time too).
const loopSaid = {};  // a row's key -> {text, at}
const loopBusy = {};  // a row's key -> {label, at}: a press not answered yet
function said() {
  const l = D && D.loop;
  for (const el of document.querySelectorAll("[data-loop-said]")) {
    const key = el.dataset.loopSaid, s = loopSaid[key], busy = loopBusy[key];
    el.textContent = !l ? "" : s && (!busy || s.at >= busy.at) && Date.now() - s.at < l.said_s * 1000 ? s.text
                   : busy ? fill(l.words.busy, {action: busy.label}) : "";
  }
  for (const b of document.querySelectorAll("button[data-loop-act]")) {
    const busy = !!loopBusy[b.dataset.loopKey];
    b.disabled = busy;
    b.setAttribute("aria-busy", String(busy));
  }
  keatsShow();
  diveShow();
  studyShow();
}
// The Loop card's KEATS pull row (atrium/keats_pull.py): the same pattern, one row, one button.
// The server runs python -m keats pull with no window; the row follows its log as it goes.
let keatsSays = null, keatsBusy = null;  // {text, at}; {label, at}
function keatsShow() {
  const k = D && D.keats;
  for (const el of document.querySelectorAll("[data-keats-said]"))
    el.textContent = !k ? "" : keatsSays && (!keatsBusy || keatsSays.at >= keatsBusy.at)
      && Date.now() - keatsSays.at < k.said_s * 1000 ? keatsSays.text : keatsBusy ? fill(k.words.busy, {action: keatsBusy.label}) : "";
  for (const b of document.querySelectorAll("button[data-keats-act]")) {
    b.disabled = !!keatsBusy;
    b.setAttribute("aria-busy", String(!!keatsBusy));
  }
}
document.addEventListener("click", e => {
  const b = e.target.closest("button[data-keats-act]"), k = D && D.keats;
  if (!b || !k || keatsBusy) return;
  if (b.dataset.confirm && !confirm(b.dataset.confirm)) return;
  const say = text => { keatsSays = {text, at: Date.now()}; keatsShow(); };
  keatsBusy = {label: b.textContent, at: Date.now()};
  keatsShow();
  fetch(k.http_path.replace(/^\//, ""), {method: "POST", headers: {"Content-Type": "application/json"},
                                         body: JSON.stringify({token: k.token, action: b.dataset.keatsAct})})
    .then(r => r.ok ? r.json() : r.text().then(t => { throw new Error(t || r.status); }))
    .then(j => { say(j.said); return fetchData(); })
    .catch(err => say(fill(k.words.failed, {why: err.message})))
    .finally(() => { keatsBusy = null; keatsShow(); });
});
document.addEventListener("click", e => {
  const b = e.target.closest("button[data-loop-act]"), l = D && D.loop;
  if (!b || !l) return;
  const key = b.dataset.loopKey;
  if (loopBusy[key]) return;  // one press per row at a time
  if (b.dataset.confirm && !confirm(b.dataset.confirm)) return;
  const say = text => { loopSaid[key] = {text, at: Date.now()}; said(); };
  loopBusy[key] = {label: b.textContent, at: Date.now()};
  said();
  fetch(l.http_path.replace(/^\//, ""), {method: "POST", headers: {"Content-Type": "application/json"},
                                         body: JSON.stringify({token: l.token, action: b.dataset.loopAct, key})})
    .then(r => r.ok ? r.json() : r.text().then(t => { throw new Error(t || r.status); }))
    .then(j => { say(j.said); return fetchData(); })
    .catch(err => say(fill(l.words.failed, {why: err.message})))
    .finally(() => { delete loopBusy[key]; said(); });
});
// The suggestion card's two buttons (atrium/suggest.py); the update that follows (its state file
// is watched) redraws the card without the item. One press per item at a time: while Done or
// Snooze is out, both of that item's buttons stay disabled, through any redraw, until the answer.
// A press the server could not save (its answer says why) leaves the item, its buttons enabled
// and the reason under it; a saved one dims the item until a redraw no longer has it.
const sgBusy = {}, sgSaid = {}, sgGone = new Set();  // item id -> {label}; id -> text; ids saved
function sgShow() {
  const here = new Set();
  for (const b of document.querySelectorAll("button[data-suggest]")) {
    const id = b.dataset.id, busy = !!sgBusy[id];
    here.add(id);
    b.disabled = busy || sgGone.has(id);
    b.setAttribute("aria-busy", String(busy));
    const li = b.closest("li");
    if (li) li.classList.toggle("gone", sgGone.has(id));
  }
  for (const el of document.querySelectorAll("[data-sg-said]")) {
    const id = el.dataset.sgSaid;
    el.textContent = sgBusy[id] ? el.dataset.busy || "" : sgSaid[id] || "";
  }
  for (const id of [...sgGone]) if (!here.has(id) && !sgBusy[id]) { sgGone.delete(id); delete sgSaid[id]; }  // gone from the card
}
document.addEventListener("click", e => {
  const b = e.target.closest("button[data-suggest]");
  if (!b) return;
  const id = b.dataset.id;
  if (sgBusy[id] || sgGone.has(id)) return;
  sgBusy[id] = {label: b.textContent};
  delete sgSaid[id];
  sgShow();
  fetch(b.dataset.url.replace(/^\//, ""), {method: "POST", headers: {"Content-Type": "application/json"},
                    body: JSON.stringify({action: b.dataset.suggest, id})})
    .then(r => r.ok ? r.json() : r.text().then(t => { throw new Error(t || r.status); }))
    .then(j => { sgGone.add(id); if (j && j.said) sgSaid[id] = j.said; })
    .catch(err => { sgSaid[id] = err.message; })
    .finally(() => { delete sgBusy[id]; sgShow(); });
});
// The Dive card (atrium/dive.py; the dive itself is tutor/dive.py): Don's daily dive. The card's
// own HTML is the day's state and its button; the open prompt, the answer box, its countdown and
// each mark are drawn here, in the card's stage, from what the server answered to the last press
// (dv), so a redraw of the card puts them back as they were, typed text and all. Every press is
// one POST with the page's token. The countdown runs from the seconds the server said were left;
// at nothing it sends what was typed as out of time (the server keeps its own clock too). While
// a press is out (a mark is a model call) the buttons and the box wait and the countdown stands.
// Nothing here starts or moves a dive but a press. A countdown that ran out while nobody could see
// the page (k.away: the tab hidden, or no tick in view for gap_ms) is sent as "again": the prompt
// goes back unscored and is asked again at the next press (Chuen, 26 Nov 2026).
let dv = null, dvBusy = null, dvSays = null, dvTyped = "", dvEnd = 0, dvClock = null, dvAuto = 0, dvSeen = 0;
const mk = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text !== undefined) n.textContent = text; return n; };
function diveLeft() {
  const k = D && D.dive, cur = dv && dv.current, stage = document.querySelectorAll("[data-dive-stage]")[0];
  if (!k || !cur) { if (dvClock) { clearInterval(dvClock); dvClock = null; } return; }
  const now = Date.now(), away = k.away.again && (document.hidden || now - dvSeen > k.away.gap_ms);
  if (!document.hidden) dvSeen = now;
  if (dvBusy) return;
  const left = Math.max(0, (dvEnd - Date.now()) / 1000);
  if (stage) {
    const t = stage.querySelector("[data-dive-left]"), bar = stage.querySelector(".dv-time i");
    if (t) { t.textContent = fill(k.words.left, {s: Math.ceil(left)}); t.classList.toggle("warn", left <= k.low_s); }
    // the full bar slid out to the left inside its track: nothing is resized, its round end stays round
    if (bar) bar.style.transform = `translateX(${(cur.seconds ? Math.min(100, 100 * left / cur.seconds) : 0) - 100}%)`;
  }
  // sent once for a prompt: if that press fails, the Answer button is his to press (the server's clock rules)
  if (left <= 0 && dvAuto !== cur.n) {
    dvAuto = cur.n;
    if (away) diveSend("again", {n: cur.n}, k.words.unseen);  // run out unseen: put back, not scored
    else diveSend("answer", {n: cur.n, answer: dvTyped, expired: true}, k.words.time_up);
  }
}
// Whether what diveShow just drew may take the focus: nothing has it, or the card's own button that
// was pressed still has it (disabled while busy, then hidden or redrawn; the browser moves focus off
// it only at its next frame, so under load it is still there; refusing then leaves the answer box
// unfocused, typed text goes to the page's keys, and the focus key in an answer hides the card).
function diveMayFocus(stage) {
  const a = document.activeElement, card = stage.closest("[data-dive]");
  return !a || a === document.body || !a.isConnected || !!(card && card.contains(a) && a.matches("button"));
}
function diveShow() {
  const k = D && D.dive;
  for (const s of document.querySelectorAll("[data-dive-said]"))
    s.textContent = !k ? "" : dvBusy ? fill(k.words.busy, {action: dvBusy.label})
                  : dvSays && Date.now() - dvSays.at < k.said_s * 1000 ? dvSays.text : "";
  const stage = document.querySelectorAll("[data-dive-stage]")[0];  // none while the card is off
  if (stage && k) {
    const cur = dv && dv.current, res = dv && !cur && dv.last ? dv.results.find(r => r.n === dv.last) : null;
    const key = cur ? `q${cur.n}` : res ? `r${res.n}:${res.state}:${dv.left}:${dv.unmarked}` : "";
    stage.closest("[data-dive]").toggleAttribute("data-dive-live", !!key);
    if (stage.shownFor !== key) {
      stage.shownFor = key;
      stage.replaceChildren();
      const of = dv ? dv.count : 0;
      if (cur) {
        const box = mk("input", "q"), row = mk("div", "dv-in"), go = mk("span", "lbtn"), time = mk("div", "dv-time"), bar = mk("div", "bar");
        box.type = "text"; box.autocomplete = "off"; box.spellcheck = false; box.maxLength = k.answer_chars;
        box.placeholder = k.words.placeholder; box.setAttribute("aria-label", k.words.answer_label);
        box.dataset.diveAnswer = cur.n; box.value = dvTyped;
        const b = mk("button", "", k.words.submit);
        b.type = "button"; b.dataset.diveAct = "answer";
        go.append(b); row.append(box, go);
        bar.append(mk("i")); time.append(bar, mk("span", "cd")); time.lastChild.dataset.diveLeft = "";
        stage.append(mk("div", "mh", fill(k.words.meta, {n: cur.n, of, module: cur.module, topic: cur.topic})),
                     mk("div", "dv-q", cur.prompt), row, time);
        if (diveMayFocus(stage)) box.focus({preventScroll: true});
      } else if (res) {
        const go = mk("span", "lbtn"), b = mk("button", "");
        const next = dv.unmarked ? "mark" : dv.left > 0 ? "next" : "close";
        b.type = "button"; b.dataset.diveAct = next; b.textContent = k.words[next];
        go.append(b);
        stage.append(mk("div", "mh", fill(k.words.meta, {n: res.n, of, module: res.module, topic: res.topic})),
                     mk("div", "dv-q", res.prompt),
                     mk("div", "dv-a", res.answer ? fill(k.words.yours, {answer: res.answer}) : k.words.no_answer),
                     mk("div", `dv-out ${res.state}`, res.outcome), mk("div", "dv-why", res.explanation));
        const from = (res.sources || []).map(s => s.replace(/^\[\[(?:[^|\]]*\|)?([^\]]*)\]\]$/, "$1"));
        if (from.length) stage.append(mk("div", "dv-a", fill(k.words.sources, {sources: from.join(k.words.sources_join)})));
        stage.append(mk("div", "dv-a", fill(k.words.depth, {depth: dv.depth_m, max: dv.max_m})), go);
        if (diveMayFocus(stage)) b.focus({preventScroll: true});
      }
    }
    if (cur && !dvClock) dvClock = setInterval(() => guard(diveLeft), k.tick_ms);
    guard(diveLeft);
  }
  for (const b of document.querySelectorAll("button[data-dive-act], input[data-dive-answer]")) {
    b.disabled = !!dvBusy;
    b.setAttribute("aria-busy", String(!!dvBusy));
  }
}
function diveSend(action, more, label) {
  const k = D && D.dive;
  if (!k || dvBusy) return;
  dvBusy = {label, at: Date.now()};
  diveShow();
  fetch(k.http_path.replace(/^\//, ""), {method: "POST", headers: {"Content-Type": "application/json"},
                                         body: JSON.stringify(Object.assign({token: k.token, action}, more))})
    .then(r => r.ok ? r.json() : r.text().then(t => { throw new Error(t || r.status); }))
    .then(j => {
      if (j.dive) {
        const same = dv && dv.current && j.dive.current && dv.current.n === j.dive.current.n;
        if (!j.ok && !same) j.dive.current = null;  // a refused press puts no prompt on screen by itself
        if (!j.ok && !j.dive.last && dv) j.dive.last = dv.last;  // and leaves the mark he was reading
        dv = j.dive;
        if (!same) dvTyped = "";  // another prompt (or none): the box starts empty
        dvEnd = dv.current ? Date.now() + dv.current.left_s * 1000 : 0;
        dvSeen = Date.now();
        if (j.ok) dvAuto = 0;
      }
      dvSays = j.said ? {text: j.said, at: Date.now()} : null;
      return fetchData();
    })
    .catch(err => { dvSays = {text: fill(k.words.failed, {why: err.message}), at: Date.now()}; })
    .finally(() => { dvBusy = null; diveShow(); });
}
document.addEventListener("click", e => {
  const b = e.target.closest("button[data-dive-act]"), act = b && b.dataset.diveAct;
  if (!b || !D || !D.dive || dvBusy) return;
  if (act === "close") { dv = null; return diveShow(); }  // the day is done: the card's own lines say the rest
  if (b.dataset.confirm && !confirm(b.dataset.confirm)) return;
  diveSend(act, act === "answer" && dv && dv.current ? {n: dv.current.n, answer: dvTyped} : {}, b.textContent);
});
document.addEventListener("input", e => { if (e.target.matches && e.target.matches("input[data-dive-answer]")) dvTyped = e.target.value; });
document.addEventListener("keydown", e => {
  if (e.isComposing || e.repeat || !D || !D.dive || e.key !== D.dive.submit_key || !e.target.matches || !e.target.matches("input[data-dive-answer]") || !dv || !dv.current) return;
  e.preventDefault();
  diveSend("answer", {n: dv.current.n, answer: dvTyped}, D.dive.words.submit);
});
// The Study card (atrium/study.py; study mode itself is tutor/study.py): the page Don is explaining.
// Its two presses, Next page and Explain this step again, are POSTs with the page's token; the card
// itself is redrawn from the server (its page file is watched), this only says what a press did.
let stSays = null, stBusy = null;  // {text, at}; {label, at}
function studyShow() {
  const k = D && D.study;
  for (const s of document.querySelectorAll("[data-study-said]"))
    s.textContent = !k ? "" : stBusy ? fill(k.words.busy, {action: stBusy.label})
      : stSays && Date.now() - stSays.at < k.said_s * 1000 ? stSays.text : "";
  for (const b of document.querySelectorAll("button[data-study-act]")) { b.disabled = !!stBusy; b.setAttribute("aria-busy", String(!!stBusy)); }
}
document.addEventListener("click", e => {
  const b = e.target.closest("button[data-study-act]"), k = D && D.study;
  if (!b || !k || stBusy) return;
  stBusy = {label: b.title || b.textContent, at: Date.now()};
  studyShow();
  const more = b.dataset.studyAct === "again" ? {method: Number(b.dataset.method), step: Number(b.dataset.step)} : {};
  fetch(k.http_path.replace(/^\//, ""), {method: "POST", headers: {"Content-Type": "application/json"},
                                         body: JSON.stringify(Object.assign({token: k.token, action: b.dataset.studyAct}, more))})
    .then(r => r.ok ? r.json() : r.text().then(t => { throw new Error(t || r.status); }))
    .then(j => { stSays = j.said ? {text: j.said, at: Date.now()} : null; return fetchData(); })
    .catch(err => { stSays = {text: fill(k.words.failed, {why: err.message}), at: Date.now()}; })
    .finally(() => { stBusy = null; studyShow(); });
});
connect();

// Answer a waiting task from its drawer (atrium/answer.py): the text goes into the task and it is
// queued with it (a draft is approved, a parked task goes round again). Words and path: D.answer.
document.addEventListener("submit", e => {
  const f = e.target && e.target.closest && e.target.closest("form[data-answer]");
  if (!f || !D || !D.answer) return;
  e.preventDefault();
  const a = D.answer, ta = f.querySelector("textarea"), said = f.querySelector(".ans-said"), btn = f.querySelector("button");
  const text = ta.value.trim();
  if (!text) { said.textContent = a.words.empty; return; }
  btn.disabled = true; said.textContent = a.words.sending;
  fetch(a.http_path.replace(/^\//, ""), {method: "POST", headers: {"Content-Type": "application/json"},
                                         body: JSON.stringify({token: a.token, id: f.dataset.answer, text})})
    .then(r => r.ok ? r.json() : r.text().then(t => { throw new Error(t || r.status); }))
    .then(j => { said.textContent = j.said; ta.value = ""; ta.disabled = true; })
    .catch(err => { said.textContent = fill(a.words.failed, {why: err.message}); btn.disabled = false; });
});
document.addEventListener("keydown", e => {  // the send key (D.answer.send_key) in an answer box sends it
  const k = D && D.answer && D.answer.send_key;
  if (k && e.key === k.key && k.with.some(m => e[m]) && e.target.matches && e.target.matches("form[data-answer] textarea")) {
    e.preventDefault(); e.target.form.requestSubmit();
  }
});

// -- tabs (config "tabs"; Chuen 19 Dec 2026): a calm first screen, the rest one click away ----------
// Each card belongs to one panel (config panels; one in none goes to "other"). The tab picked is
// remembered per browser. Cards of other tabs are only hidden ([data-tab-off]), never re-drawn, so a
// live update keeps working underneath; pack() then lays out just the cards on show.
let tabNow = null;
const TB = () => (D && D.board.tabs) || null;
function tabOf(key, t) {
  for (const p of t.panels) if (p.cards.includes(key)) return p.key;
  return t.other;
}
function tabs() {
  const t = TB(), bar = $("tabs");
  if (!bar) return;
  if (!t || !t.on) { bar.hidden = true; for (const el of document.querySelectorAll("[data-tab-off]")) el.removeAttribute("data-tab-off"); root.removeAttribute("data-tab-rings-off"); return; }
  if (tabNow === null) { try { tabNow = localStorage.getItem(t.storage_key); } catch (err) {} }
  if (!t.panels.some(p => p.key === tabNow)) tabNow = t.default;
  const grid = $("grid"), n = {};
  for (const el of grid.children) {
    const k = tabOf(el.dataset.key, t);
    n[k] = (n[k] || 0) + 1;
    el.toggleAttribute("data-tab-off", k !== tabNow);
    const i = (t.panels.find(p => p.key === k) || {cards: []}).cards.indexOf(el.dataset.key);
    if (!root.hasAttribute("data-focus")) el.style.order = i < 0 ? "" : String(i);
  }
  root.toggleAttribute("data-tab-rings-off", !(t.rings_on || []).includes(tabNow));
  const html = t.panels.filter(p => n[p.key]).map(p =>
    `<button type="button" role="tab" data-tab="${p.key}" aria-selected="${p.key === tabNow}">${p.label}</button>`).join("");
  if (bar.shownHtml !== html) { bar.innerHTML = html; bar.shownHtml = html; bar.setAttribute("role", "tablist"); bar.setAttribute("aria-label", t.label); }
  bar.hidden = false;
}
function tabPick(key) {
  const t = TB();
  if (!t) return;
  tabNow = key;
  try { localStorage.setItem(t.storage_key, key); } catch (err) {}
  guard(tabs); guard(pack);
  guard(sift, false);  // a filter's pill measured while its card was hidden: placed again now it shows
}
document.addEventListener("click", e => { const b = e.target.closest && e.target.closest("#tabs [data-tab]"); if (b && D) tabPick(b.dataset.tab); });
