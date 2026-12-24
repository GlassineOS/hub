// SPDX-License-Identifier: GPL-2.0-or-later
// The frame of the hub (spec 014): the bar on top, the sessions as threads beside every page, the bar at the bottom of a phone.
// The pages in this folder import what they share from here and from app.js. app.js imports them back, so nothing here may
// use an import while the module loads: only inside functions.
import { html, useState, useEffect, useRef } from "../vendor/preact-htm.js";
import { count, hash, launch, needsYou, post, hostProblems, UsageMeter, STEWARD } from "../app.js";

export const NAV = [["overview", "Work"], ["roadmap", "Roadmap"], ["knowledge", "Knowledge"], ["workflows", "Workflows"]];
export const MORE = [["work", {}, "Issues and pull requests"], ["work", { tab: "actions" }, "Runs"], ["work", { tab: "queue" }, "Merge queue"], ["shells", { tab: "all" }, "All sessions, side by side"],
  ["shells", { tab: "history" }, "Ended sessions and cleanup"], ["shells", { tab: "profiles" }, "Profiles and models"], ["device", {}, "Devices"], ["apps", {}, "GitHub Apps"], ["status", {}, "Repositories and host checks"]];

export const sessionHref = (name) => (name === STEWARD ? "#/steward" : hash(`session/${encodeURIComponent(name)}`));
export const pieceHref = (id) => (id.startsWith("session:") ? sessionHref(id.slice(8)) : hash(`piece/${encodeURIComponent(id)}`));

// --- who and how: one session in words -----------------------------------------------------------
const AUTHORS = ["workflow-author"];
export const famOf = (node) => (!node.persona ? "organise" : node.persona.id === STEWARD ? "steward" : AUTHORS.includes(node.persona.id) ? "author" : node.persona.family || "organise");
export const liveOf = (node) => (node.cards || node.live === "waits" ? "waits" : node.live);
export const whoOf = (node) => (node.persona ? node.persona.name : "Terminal");
export function Face({ node, live = true }) {
  const face = !node.persona ? ">_" : node.persona.id === STEWARD ? "St" : node.persona.initials || whoOf(node).slice(0, 2);
  return html`<i class="ow-face" data-fam=${famOf(node)} data-live=${live ? liveOf(node) : null} aria-hidden="true">${face}</i>`;
}
export function forWords(s) {
  if (!s || s < 90) return "just now";
  if (s < 5400) return `${Math.round(s / 60)} min`;
  if (s < 129600) return `${Math.round(s / 3600)} h`;
  return `${Math.round(s / 86400)} days`;
}
const LIVE = { working: "Working", idle: "Idle", stopped: "Stopped", ended: "Ended", waits: "Waits for you" };
// What a session waits for you with, from the cards it made.
export function askWords(rows) {
  if (!rows.length) return "Waits for you";
  if (rows.length > 1) return `${rows.length} things wait for you`;
  const r = rows[0], n = r.kind === "question" ? ((r.detail.input || {}).questions || []).length : 0;
  return { question: n > 1 ? `Has ${n} questions` : "Has a question", permission: "Asks for permission", decision: "Asks for a decision", suggestion: "Suggests work", result: "Has a result for you" }[r.kind] || "Waits for you";
}
export const waitingOf = (inter, name) => inter.items.filter((r) => r.status === "pending" && r.session === name);
export function doing(node) {
  if (liveOf(node) !== "working") return LIVE[liveOf(node)] || node.live;
  const m = node.machine;
  return m && !m.one_state && m.state ? `Working, ${m.state.replaceAll(/[-_]/g, " ")}` : "Working";
}
// A session is named after what it works on, when it names an item of its own; else after its own title.
export function titleOf(node) {
  if (!node.persona) return node.name;
  const own = (node.items || []).find((i) => i.role === "covers" && i.title) || (node.items || []).find((i) => i.title);
  return (own && own.title) || (node.title && node.title !== whoOf(node) ? node.title : whoOf(node));
}

// --- the sessions as threads ------------------------------------------------------------------------
// nodes: the tree's sessions by name. Whoever started a session is above it; what asks for you comes first.
export function threads(nodes, waits) {
  const shown = Object.values(nodes).filter((n) => !n.steward && (n.live !== "ended" || n.kept));
  const names = new Set(shown.map((n) => n.name));
  const asks = (n) => (waits(n.name) || n.cards || n.live === "waits" ? 1 : 0);
  const rank = (t) => (t.asks ? 0 : t.works ? 1 : 2);
  const sort = (list) => list.sort((a, b) => rank(a) - rank(b) || (b.s.started || 0) - (a.s.started || 0));
  const grow = (s, seen) => {
    const kids = sort(shown.filter((k) => k.parent === s.name && !seen.includes(k.name)).map((k) => grow(k, [...seen, k.name])));
    const sum = (key) => kids.reduce((n, t) => n + t[key], 0);
    return { s, kids, asks: asks(s) + sum("asks"), works: (!asks(s) && s.live === "working" ? 1 : 0) + sum("works"), n: 1 + sum("n") };
  };
  return sort(shown.filter((s) => !s.parent || !names.has(s.parent)).map((s) => grow(s, [s.name])));
}

const FOLDS = "hub-threads";
function readFolds() {
  try { const v = JSON.parse(localStorage.getItem(FOLDS) || "{}"); return v && typeof v === "object" ? v : {}; } catch { return {}; }
}

export function Rail({ home, inter, current, onPick }) {
  const [shut, setShut] = useState(readFolds);
  const [only, setOnly] = useState(false);
  const nodes = (home && home.tree && home.tree.nodes) || {};
  const waiting = (name) => waitingOf(inter, name);
  const all = threads(nodes, (name) => waiting(name).length > 0);
  const nAsks = all.reduce((n, t) => n + t.asks, 0);
  const narrow = only && nAsks > 0;
  const fold = (name, on) => {
    const next = { ...shut, [name]: on };
    setShut(next);
    try { localStorage.setItem(FOLDS, JSON.stringify(Object.fromEntries(Object.entries(next).filter(([k]) => nodes[k])))); } catch { /* it only helps */ }
  };
  const holds = (t) => t.s.name === current || t.kids.some(holds);
  const below = (t) => t.kids.flatMap((k) => [k.s, ...below(k)]);
  // more: for each level above, whether another one follows there
  const row = (t, deep, above, more) => {
    const s = t.s, kids = t.kids, mine = waiting(s.name), asks = mine.length > 0 || liveOf(s) === "waits";
    // a thread nobody works in starts folded; the one you're looking at never does
    const folded = kids.length > 0 && !narrow && (shut[s.name] === undefined ? !t.asks && !t.works && !kids.some(holds) : shut[s.name]);
    const title = titleOf(s), named = !above || titleOf(above) !== title;
    const shown = kids.filter((k) => !narrow || k.asks);
    const guides = [...more.map((on, i) => ({ at: i + 1, k: i === deep - 1 ? (on ? "tee" : "end") : on ? "pass" : "" })), ...(!folded && shown.length && deep < 3 ? [{ at: deep + 1, k: "stem" }] : [])].filter((g) => g.k && g.at <= 3);
    const under = folded ? below(t) : [], underAsks = t.asks - (asks ? 1 : 0), works = under.filter((x) => liveOf(x) === "working").length;
    const line = [named && title !== whoOf(s) ? whoOf(s) : null, asks ? null : doing(s), forWords(s.seconds)].filter(Boolean).join(" · ");
    return html`<div class="or-row" key=${s.name} data-deep=${Math.min(deep, 3)} data-live=${asks ? "waits" : s.live}>${guides.map((g) => html`<i class="or-g" data-at=${g.at} data-k=${g.k} aria-hidden="true"></i>`)}
        <a class="ow-s" href=${sessionHref(s.name)} aria-current=${current === s.name ? "true" : null} onClick=${onPick}><${Face} node=${asks ? { ...s, cards: 1 } : s} /><span><b>${named ? title : whoOf(s)}</b>${asks && html`<span class="ow-sr">Waits for you.</span>`}<span class="or-line">${line}</span>${asks && html`<span class="or-asks">${askWords(mine)}</span>`}</span></a>
        ${kids.length > 0 && !narrow && html`<button class="or-fold" aria-expanded=${folded ? "false" : "true"} aria-label=${`${folded ? "Show" : "Hide"} ${t.n - 1} under ${title}, ${whoOf(s)}`} onClick=${() => fold(s.name, !folded)}>${t.n - 1}<i aria-hidden="true"></i></button>`}
      </div>
      ${folded && html`<button class="or-under" onClick=${() => fold(s.name, false)}><span class="or-faces">${under.slice(0, 6).map((x) => html`<${Face} node=${x} />`)}</span><span>${works ? `${works} working` : "Nobody works"}</span>${underAsks > 0 && html`<em>${underAsks} ${underAsks === 1 ? "asks" : "ask"} you</em>`}</button>`}
      ${!folded && shown.map((k, i) => row(k, deep + 1, s, [...more, i < shown.length - 1]))}`;
  };
  const steward = nodes[STEWARD], stewardAsks = waiting(STEWARD);
  return html`<div class="or">
    <div class="or-pins">
      <a class="ow-s" href="#/steward" aria-current=${current === STEWARD ? "true" : null} onClick=${onPick}><${Face} node=${{ persona: { id: STEWARD }, live: stewardAsks.length ? "waits" : steward ? steward.live : "ended" }} />
        <span><b>Steward</b><span>${stewardAsks.length ? "" : steward && steward.live !== "ended" ? `Knows all open work · ${doing(steward)}` : "Knows all open work · Not running"}</span>${stewardAsks.length > 0 && html`<span class="or-asks" style="display: inline-block; width: fit-content; padding: 0 8px; border-radius: 999px; background: var(--highlight); color: #111; font-weight: 600">${askWords(stewardAsks)}</span>`}</span></a>
      <a class="ow-s" href="#/workflows" aria-current=${current === "author" ? "true" : null} onClick=${onPick}><i class="ow-face" data-fam="author" aria-hidden="true">Wa</i><span><b>Workflow author</b><span>Writes and changes workflows</span></span></a>
    </div>
    <div class="or-tools"><h2>Sessions</h2><button class="or-chip" aria-pressed=${narrow ? "true" : "false"} disabled=${!nAsks} onClick=${() => setOnly(!narrow)}>${nAsks ? `${nAsks} ${nAsks === 1 ? "asks" : "ask"} you` : "Nobody asks"}</button></div>
    ${home && !all.length && html`<p class="ow-small ow-soft" style="padding: 0 10px">No session is running. Open a piece of work and start one.</p>`}
    <ul class="or-list">${all.filter((t) => !narrow || t.asks).map((t) => html`<li key=${t.s.name} data-asks=${t.asks > 0 ? "true" : "false"}>${row(t, 0, null, [])}</li>`)}</ul>
    <p class="or-foot ow-small"><a href=${hash("shells", { tab: "history" })}>Ended sessions</a><a href=${hash("shells", { tab: "all" })}>Side by side</a><a href=${hash("shells", { new: 1 })}>New terminal</a></p>
  </div>`;
}

// --- the bar on top ----------------------------------------------------------------------------------------------------
function Menu({ here, query, host, onOut, onClose }) {
  const ref = useRef(null);
  useEffect(() => {
    const away = (e) => { if (ref.current && !ref.current.parentNode.contains(e.target)) onClose(); };
    const key = (e) => { if (e.key === "Escape") { onClose(); const b = ref.current && ref.current.parentNode.querySelector("button"); if (b) b.focus(); } };
    document.addEventListener("pointerdown", away);
    document.addEventListener("keydown", key);
    return () => { document.removeEventListener("pointerdown", away); document.removeEventListener("keydown", key); };
  }, []);
  const on = (path, q) => here === path && (q.tab || "") === (query.tab || "");
  return html`<div class="fr-menu" ref=${ref} id="fr-menu">
    <div role="navigation" aria-label="More pages"><button class="fr-main fr-new" onClick=${() => { onClose(); launch({ from: { view: "Overview" } }); }}>New work</button>${NAV.map(([key, label]) => html`<a class="fr-main" href=${`#/${key}`} aria-current=${here === key ? "page" : null} onClick=${onClose}>${label}</a>`)}<hr class="fr-main" />
      ${MORE.map(([path, q, label]) => html`<a href=${hash(path, q)} aria-current=${on(path, q) ? "page" : null} onClick=${onClose}>${label}</a>`)}</div>
    <hr /><div class="hub-old" style="padding: 4px 12px"><${UsageMeter} /></div>
    <p>Signed in as ${host.user}${host.hubd ? ` · hubd at ${host.hubd}` : ""}</p>
    <button onClick=${async () => { await post("logout"); onOut(); }}>Sign out</button></div>`;
}

export function TopBar({ route, here, inter, host, onOut }) {
  const [menu, setMenu] = useState(false);
  const n = inter.counts.pending, problems = hostProblems(host).length;
  return html`<div class="ow"><header class="ow-top">
    <strong>GlassineOS</strong>
    <nav aria-label="Main">${NAV.map(([key, label]) => html`<a href=${`#/${key}`} aria-current=${here === key ? "page" : null}>${label}</a>`)}</nav>
    <div class="fr-end">
      ${problems > 0 && html`<a class="ow-tag fr-who" data-tone="fail" style="color: var(--fail)" href="#/status">${count(problems, "host problem")}</a>`}
      <button class="fr-needs needs-open" data-any=${n > 0 ? "true" : "false"} aria-haspopup="dialog" onClick=${() => needsYou()}>${n ? `${count(n, "thing")} ${n === 1 ? "waits" : "wait"} for you` : "Nothing waits"}</button>
      <button class="fr-plain fr-who" onClick=${() => launch({ from: { view: "Overview" } })}>New work</button>
      <div class="fr-more"><button class="fr-plain" aria-expanded=${menu ? "true" : "false"} aria-controls="fr-menu" onClick=${() => setMenu(!menu)}>More</button>
        ${menu && html`<${Menu} here=${here} query=${route.query} host=${host} onOut=${onOut} onClose=${() => setMenu(false)} />`}</div></div></header></div>`;
}

export function PhoneBar({ tab, here, nAsks, onTab }) {
  return html`<div class="ow"><nav class="ow-bar" aria-label="Phone">
    <button aria-current=${tab === "work" && here !== STEWARD ? "true" : "false"} onClick=${() => { if (tab === "work") location.hash = "#/overview"; onTab("work"); }}>${tab === "sessions" && here !== "overview" ? "Back" : "Work"}</button>
    <button aria-current=${tab === "sessions" ? "true" : "false"} onClick=${() => onTab("sessions")}>Sessions${nAsks ? ` (${nAsks})` : ""}</button>
    <button aria-current=${tab === "work" && here === STEWARD ? "true" : "false"} onClick=${() => { location.hash = "#/steward"; onTab("work"); }}>Steward</button></nav></div>`;
}

// bar, sessions, page. children: the page, which brings its own .ow when it's one of the new ones.
export function Frame({ route, here, current, home, inter, host, unreachable, onOut, children }) {
  const [tab, setTab] = useState("work");
  useEffect(() => { setTab("work"); window.scrollTo(0, 0); }, [route.path]);
  const asks = threads((home && home.tree && home.tree.nodes) || {}, (n) => waitingOf(inter, n).length > 0).reduce((n, t) => n + t.asks, 0);
  return html`<div class="fr" data-tab=${tab}>
    <${TopBar} route=${route} here=${here} inter=${inter} host=${host} onOut=${onOut} />
    ${unreachable && html`<div class="ow"><p class="fr-gone" role="status">hubd can't be reached. This is what was last read.</p></div>`}
    <div class="fr-body">
      <aside class="ow fr-side" aria-label="Sessions"><div class="ow-rail"><${Rail} home=${home} inter=${inter} current=${current} onPick=${() => setTab("work")} /></div></aside>
      <div class="fr-content">${children}</div></div>
    <${PhoneBar} tab=${tab} here=${here} nAsks=${asks} onTab=${setTab} /></div>`;
}
