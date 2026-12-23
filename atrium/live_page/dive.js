// The Dive page (atrium/dive.py): Don's daily dive, full screen. The dive itself is tutor/dive.py,
// reached through the hub's own guarded POST (K.http_path, with the page's token): this file
// holds no rule of it. It draws what the server last answered (dv): the open prompt with its
// countdown ring, each mark straight after its answer, the day at the end; and around that the
// sea, which darkens as the depth gauge sinks, the bubbles, and a creature for the tier an
// answer earned. Every word, colour, timing and creature is K: the settings the server wrote
// into the page (atrium/config_defaults.json "live" -> "board" -> "dive" -> "page").
// Opening the page never starts or moves a dive (Chuen, 26 Nov 2026): a prompt left open is held
// off the screen until he presses, and a countdown that ran out while nobody could see the page
// (K.away) is sent as "again", so the prompt is asked again, not scored as out of time.
"use strict";
(() => {
  const $ = id => document.getElementById(id);
  let K;
  try { K = JSON.parse($("boot").textContent); } catch (e) { return; }  // the file without the server's settings: nothing to run
  const W = K.words, T = K.timing, root = document.documentElement, stage = $("stage");
  const theme = K.themes[K.theme] || {}, calm = matchMedia("(prefers-reduced-motion: reduce)");
  const SVG = "http://www.w3.org/2000/svg";
  const fill = (text, f) => String(text).replace(/\{(\w+)\}/g, (m, k) => (k in f ? f[k] : m));
  const mk = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text !== undefined) n.textContent = text; return n; };
  const num = n => Number(n || 0).toLocaleString(K.number_locale);
  const pick = ([a, b]) => a + Math.random() * (b - a);
  const put = (el, name, value) => el.style.setProperty("--" + name, value);

  let dv = null;      // the day's dive, as the server last gave it
  let busy = null;    // the line shown while a press is out (a mark is a model call)
  let said = "";      // what the server, or a failure, last said
  let typed = "";     // the answer box, kept across redraws
  let end = 0;        // when the open prompt's countdown reaches nothing (this clock)
  let held = true;    // an open prompt is not on screen until a press of his is answered
  let seen = 0;       // when the countdown last ticked with the page in view (this clock)
  let clock = 0, auto = 0, drawn = "", swum = "", shown = 0, tween = 0;
  const open = () => (dv && !held ? dv.current : null);  // the prompt on screen, its countdown running

  for (const [k, v] of Object.entries(Object.assign({}, K.vars, theme.vars))) put(root, k, v);
  root.lang = K.lang;
  root.dataset.theme = K.theme;
  document.title = K.title;
  $("back").href = K.hub_path;
  $("back").textContent = W.back;

  // -- the sea ---------------------------------------------------------------------------
  const parts = c => { const m = /^#?([0-9a-f]{6})$/i.exec(c), n = parseInt(m ? m[1] : "0", 16); return [n >> 16, (n >> 8) & 255, n & 255]; };
  const mix = (a, b, t) => "#" + parts(a).map((v, i) => Math.round(v + (parts(b)[i] - v) * t).toString(16).padStart(2, "0")).join("");
  function sea(f) {
    const s = theme.sea || [];
    if (!s.length) return;
    let i = 0;
    while (i < s.length - 2 && f > s[i + 1].at) i++;
    const a = s[i], b = s[Math.min(i + 1, s.length - 1)];
    const t = b.at > a.at ? Math.max(0, Math.min(1, (f - a.at) / (b.at - a.at))) : 0;
    put(root, "sea-top", mix(a.top, b.top, t));
    put(root, "sea-bottom", mix(a.bottom, b.bottom, t));
  }
  // the gauge, the reading and the water, at one depth
  function paint(depth) {
    shown = depth;
    const max = dv ? dv.max_m : 0, f = max ? Math.max(0, Math.min(1, depth / max)) : 0;
    put(root, "depth", f);
    sea(f);
    const facts = {depth: num(Math.round(depth)), max: num(max)};
    $("depth").textContent = fill(W.depth, facts);
    $("depth-max").textContent = dv ? fill(W.depth_max, facts) : "";
    $("gauge").setAttribute("aria-label", fill(W.gauge_label, facts));
  }
  function sink(to) {
    cancelAnimationFrame(tween);
    if (calm.matches || to === shown) return paint(to);
    const from = shown, t0 = performance.now();
    const step = now => {
      const p = Math.min(1, (now - t0) / T.gauge_ms);
      paint(from + (to - from) * (1 - Math.pow(1 - p, T.gauge_ease)));
      if (p < 1) tween = requestAnimationFrame(step);
    };
    tween = requestAnimationFrame(step);
  }
  function bubbles() {
    const B = K.bubbles, box = $("bubbles");
    for (let i = 0; i < B.count; i++) {
      const b = mk("i", "bb"), ms = pick(B.rise_ms);
      put(b, "x", pick([0, 100]) + "%");
      put(b, "y", pick([0, 100]) + "%");  // where it stands when nothing may move
      put(b, "s", pick(B.size_px) + "px");
      put(b, "ms", ms + "ms");
      put(b, "delay", -pick([0, ms]) + "ms");  // already on its way up as the page opens
      put(b, "sway", pick(B.sway_px) + "px");
      put(b, "o", pick(B.opacity));
      box.append(b);
    }
  }
  function draw_svg(box, shapes) {
    const svg = document.createElementNS(SVG, "svg");
    svg.setAttribute("viewBox", box);
    svg.setAttribute("aria-hidden", "true");
    for (const shape of shapes) {
      const n = document.createElementNS(SVG, shape.tag);
      for (const [k, v] of Object.entries(shape)) if (k !== "tag") n.setAttribute(k, v);
      svg.append(n);
    }
    return svg;
  }
  // the creature of a tier: tiers and creatures are both listed shallowest first
  function creature(key) {
    const i = K.tiers.findIndex(t => t.key === key);
    return i < 0 || !K.creatures.length ? null : K.creatures[Math.min(i, K.creatures.length - 1)];
  }
  function swim(c) {
    const el = mk("div", "cr");
    for (const [k, v] of Object.entries(c.vars || {})) put(el, k, v);
    el.dataset.creature = c.name;
    el.append(draw_svg(c.box, c.shapes));
    el.addEventListener("animationend", e => { if (e.target === el) el.remove(); });
    $("swim").replaceChildren(el);
  }

  // -- the screens ------------------------------------------------------------------------
  const facts = () => ({count: dv.count, seconds: dv.seconds, depth: num(dv.depth_m), max: num(dv.max_m), points: num(dv.points),
                        n: Math.min(dv.answered + 1, dv.count), answered: dv.answered, unmarked: dv.unmarked});
  function btn(act, label, first) {
    const b = mk("button", "btn", label);
    b.type = "button";
    b.dataset.act = act;
    if (first) b.dataset.first = "";
    return b;
  }
  function screen(name) {
    const sc = mk("div", "sc");
    sc.dataset.screen = name;
    return sc;
  }
  function stats() {
    const box = mk("div", "stats"), best = dv.best, n = dv.streak || 0;
    let on = best && best.date ? new Date(best.date + "T00:00:00") : null;
    on = on && !isNaN(on) ? on.toLocaleDateString(K.number_locale, K.date_format) : "";
    box.append(mk("span", "", best ? fill(W.best, {best: num(best.depth_m), date: on}) : W.no_best),
               mk("span", "", n > 1 ? fill(W.streak, {n}) : n === 1 ? W.streak_one : W.no_streak));
    box.firstChild.dataset.best = "";
    box.lastChild.dataset.streak = n;
    return box;
  }
  function intro() {
    const sc = screen("intro");
    const state = dv.unmarked && !dv.left ? "unmarked" : dv.status in W.intro ? dv.status : "running";
    sc.append(mk("h1", "big", W.intro_head), mk("p", "lead", fill(W.intro[state], facts())), stats(),
              state === "unmarked" ? btn("mark", W.mark, true) : btn("start", state === "none" ? W.start : W.resume, true));
    return sc;
  }
  function ring() {
    const R = K.ring, wrap = mk("div", "ring"), svg = document.createElementNS(SVG, "svg");
    svg.setAttribute("viewBox", `0 0 ${R.box} ${R.box}`);
    svg.setAttribute("aria-hidden", "true");
    for (const cls of ["rg-track", "rg-arc"]) {
      const c = document.createElementNS(SVG, "circle");
      c.setAttribute("class", cls);
      c.setAttribute("cx", R.box / 2);
      c.setAttribute("cy", R.box / 2);
      c.setAttribute("r", R.r);
      c.setAttribute("pathLength", 1);
      svg.append(c);
    }
    wrap.setAttribute("role", "timer");
    wrap.append(svg, mk("span", "rg-n"));
    return wrap;
  }
  function ask(cur) {
    const sc = screen("ask"), top = mk("div", "q-top"), row = mk("div", "ans-row"), box = mk("input", "ans");
    box.type = "text";
    box.autocomplete = "off";
    box.spellcheck = false;
    box.setAttribute("autocapitalize", "off");
    box.setAttribute("enterkeyhint", "send");
    box.maxLength = K.answer_chars;
    box.placeholder = W.placeholder;
    box.setAttribute("aria-label", W.answer_label);
    box.value = typed;
    box.dataset.first = "";
    box.dataset.n = cur.n;
    top.append(ring(), mk("h1", "q", cur.prompt));
    row.append(box, btn("answer", W.submit));
    sc.append(mk("p", "meta", fill(W.meta, {n: cur.n, of: cur.of, module: cur.module, topic: cur.topic})), top, row,
              mk("p", "hint", fill(W.hint, {key: K.submit_key})));
    return sc;
  }
  const headline = r => r.tier || r.outcome;  // the tier it earned, or why it scored nothing
  function mark(res) {
    const sc = screen("mark"), card = mk("div", "card"), c = creature(res.tier_key);
    const head = mk("h1", "mk-tier " + (K.result_class[res.state] || ""), headline(res));
    head.dataset.state = res.state;
    card.append(mk("p", "meta", fill(W.meta, {n: res.n, of: dv.count, module: res.module, topic: res.topic})),
                mk("p", "mk-q", res.prompt), head);
    if (res.points) card.append(mk("p", "mk-pts", fill(W.points, {points: num(res.points), metres: num(res.metres)})));
    card.append(mk("p", "mk-why", res.explanation), mk("p", "sub", res.answer ? fill(W.yours, {answer: res.answer}) : W.no_answer));
    const from = (res.sources || []).map(s => s.replace(/^\[\[(?:[^|\]]*\|)?([^\]]*)\]\]$/, "$1"));
    if (from.length) card.append(mk("p", "sub", fill(W.sources, {sources: from.join(W.sources_join)})));
    if (c && c.says) card.append(mk("p", "sub", c.says));
    card.append(dv.unmarked ? btn("mark", W.mark, true) : dv.left > 0 ? btn("next", W.next, true) : btn("final", W.finish, true));
    sc.append(card);
    return sc;
  }
  function final() {
    const sc = screen("final"), list = mk("ol", "rows"), home = mk("a", "btn", W.back);
    dv.results.forEach((r, i) => {
      const li = mk("li", "row"), main = mk("div", "row-main");
      put(li, "i", i);
      main.append(mk("span", "row-t", fill(W.row, r)), mk("span", "sub", r.answer || W.no_answer));
      li.append(mk("span", "row-n", r.n), main, mk("span", "row-o " + (K.result_class[r.state] || ""), headline(r)),
                mk("span", "row-m", fill(W.row_metres, {metres: num(r.metres)})));
      list.append(li);
    });
    home.href = K.hub_path;
    home.dataset.first = "";
    sc.append(mk("p", "meta", W.final_head), mk("h1", "big", fill(W.final_depth, facts())), mk("p", "lead", fill(W.final_of, facts())),
              stats(), list, mk("p", "hint", W.tomorrow), home);
    return sc;
  }

  // -- the countdown ----------------------------------------------------------------------
  function tick() {
    const cur = open(), el = stage.querySelector(".ring");
    if (!cur) { clearInterval(clock); clock = 0; return; }
    // nobody could see the page: the tab is hidden, or it has not ticked in view for a while (asleep, frozen)
    const now = Date.now(), away = K.away.again && (document.hidden || now - seen > K.away.gap_ms);
    if (!document.hidden) seen = now;
    if (busy) return;  // a press is out: the countdown stands
    const left = Math.max(0, (end - Date.now()) / 1000), s = String(Math.ceil(left));
    if (el) {
      put(el, "gone", cur.seconds ? 1 - Math.min(1, left / cur.seconds) : 1);
      el.dataset.state = left <= K.ring.red_s ? "red" : left <= K.ring.amber_s ? "amber" : "";
      if (el.lastChild.textContent !== fill(W.left, {s})) {
        el.lastChild.textContent = fill(W.left, {s});
        el.setAttribute("aria-label", fill(W.seconds_label, {s}));
      }
    }
    // sent once for a prompt: if that press fails, Answer is his to press (the server's clock rules)
    // run out unseen: the prompt goes back, unscored, and is asked again at his next press
    if (left <= 0 && auto !== cur.n) {
      auto = cur.n;
      if (away) send("again", {n: cur.n}, "again");
      else send("answer", {n: cur.n, answer: typed, expired: true}, "expired");
    }
  }

  // -- drawing and pressing ---------------------------------------------------------------
  function draw() {
    const line = $("said");
    line.textContent = busy || said;
    line.classList.toggle("busy", !!busy);
    if (dv) {
      const cur = open(), res = !cur && dv.last ? dv.results.find(r => r.n === dv.last) : null;
      const done = dv.status === "done";
      const key = cur ? `q${cur.n}` : res ? `r${res.n}:${res.state}:${dv.left}:${dv.unmarked}` : done ? "done" : `i:${dv.status}:${dv.unmarked}:${dv.left}`;
      if (key !== drawn) {
        drawn = key;
        stage.replaceChildren(cur ? ask(cur) : res ? mark(res) : done ? final() : intro());
        const c = res ? creature(res.tier_key) : null;
        if (c && swum !== key) { swum = key; swim(c); }
      }
      $("count").textContent = cur || res ? fill(W.count, {n: (cur || res).n, of: dv.count}) : "";
      if (shown !== dv.depth_m) sink(dv.depth_m);
      if (cur && !clock) clock = setInterval(tick, T.tick_ms);
      tick();
    }
    for (const el of stage.querySelectorAll("button, input")) el.disabled = !!busy;
    const first = stage.querySelector("[data-first]"), a = document.activeElement;
    // the screen's first control takes the keys, unless he moved to something outside the stage (the way back)
    const elsewhere = a && a !== document.body && document.contains(a) && !stage.contains(a);
    if (first && !busy && !elsewhere && a !== first) first.focus({preventScroll: true});
  }
  function take(v) {
    const same = dv && dv.current && v.current && dv.current.n === v.current.n;
    dv = v;
    if (!same) typed = "";  // another prompt (or none): the box starts empty
    end = v.current ? Date.now() + v.current.left_s * 1000 : 0;
    seen = Date.now();
  }
  const answered = r => (r.ok ? r.json() : r.text().then(t => { throw new Error(t || r.status); }));
  function send(action, more, why) {
    if (busy) return;
    busy = W.busy[why || action] || "";
    said = "";
    draw();
    fetch(K.http_path, {method: "POST", headers: {"Content-Type": "application/json"},
                        body: JSON.stringify(Object.assign({token: K.token, action}, more))})
      .then(answered)
      // a press that was refused (no model, not that prompt) puts no prompt on screen by itself
      // (and leaves the mark he was reading where it is)
      .then(j => {
        const last = dv && dv.last;
        said = j.said || "";
        if (j.dive) take(j.dive);
        if (j.ok) { held = false; auto = 0; } else if (j.dive && !j.dive.last) dv.last = last;
      })
      .catch(err => { said = fill(W.failed, {why: err.message}); })
      .finally(() => { busy = null; draw(); });
  }
  function load() {
    busy = W.busy.load;
    said = "";
    draw();
    fetch(K.data_path)
      .then(answered)
      .then(j => { held = true; take(j.dive); paint(0); })
      .catch(err => {
        said = fill(W.load_failed, {why: err.message});
        const sc = screen("retry");
        sc.append(btn("load", W.retry, true));
        stage.replaceChildren(sc);
      })
      .finally(() => { busy = null; draw(); });
  }
  function answer() {
    const cur = open();
    if (!cur || busy) return;
    if (!typed.trim()) { said = W.empty; return draw(); }  // an empty Enter does not use the prompt up
    send("answer", {n: cur.n, answer: typed});
  }
  stage.addEventListener("click", e => {
    const b = e.target.closest("button[data-act]"), act = b && b.dataset.act;
    if (!b || busy) return;
    if (act === "load") return load();
    if (act === "answer") return answer();
    if (act === "final") { dv.last = null; return draw(); }  // the day is done: its last screen, no press
    send(act, {});
  });
  stage.addEventListener("input", e => {
    if (!e.target.matches("input.ans")) return;
    typed = e.target.value;
    if (said) { said = ""; $("said").textContent = ""; }
  });
  stage.addEventListener("keydown", e => {
    if (e.isComposing || e.key !== K.submit_key || e.repeat || !e.target.matches("input.ans")) return;
    e.preventDefault();
    answer();
  });

  sea(0);
  bubbles();
  load();
})();
