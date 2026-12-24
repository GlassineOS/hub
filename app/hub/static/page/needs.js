// SPDX-License-Identifier: GPL-2.0-or-later
// Needs you (003, 014): the one window for everything that waits for you. The bell on the bar opens it, and it opens by itself
// when something new comes. What waits is listed on the left; one of them stands on the right, whole.
import { html, useState, useEffect, useRef } from "../vendor/preact-htm.js";
import { count, handledWords, KIND_LABEL, useModal, waitedWords, hostProblems } from "../app.js";
import { AskCard, askedOf, forgetSent, wentWhy, whoName } from "./ask.js";
import { Face, forWords, sessionHref, titleOf, waitingOf, whoOf } from "./frame.js";

// What holds up a session comes first, the oldest first; then decisions, suggested work and results.
export function order(rows) {
  const rank = (r) => (r.blocking ? 0 : { decision: 1, suggestion: 2, result: 3 }[r.kind] || 4);
  return rows.filter((r) => r.status === "pending").sort((a, b) => rank(a) - rank(b) || a.made - b.made);
}
// A session can wait in its terminal for something the hub has no card for: it is listed too, or nothing would call for you.
export const inTerminal = (nodes, inter) => Object.values(nodes || {}).filter((n) => n.live === "waits" && !n.cards && !waitingOf(inter, n.name).length)
  .map((n) => ({ id: `t:${n.name}`, kind: "terminal", status: "pending", blocking: true, session: n.name, node: n }));
// Which one stands on the right: the one you chose while it still waits, else the one that took its place in the list.
export function current(rows, chosen, at) {
  return rows.find((r) => r.id === chosen) || rows[Math.min(at, rows.length - 1)] || null;
}
const SETTLE = 700; // ms the next one takes no press: a second click meant for the last one must not answer this one

const InTerminal = ({ item, leave }) => html`<div class="ow oa"><article class="oa-card"><header class="oa-head"><${Face} node=${item.node} live=${false} /><span class="oa-who">${whoOf(item.node)} asks in its terminal</span></header>
  <div class="oa-body"><div class="oa-title"><h2>${titleOf(item.node)}</h2><p>The hub can't show this question here. Open the session and answer it in its terminal.</p></div></div>
  <footer class="oa-foot"><div class="oa-bar"><div class="oa-go"><a class="ow-btn" data-main="true" href=${sessionHref(item.session)} onClick=${leave}>Open the session</a></div></div></footer></article></div>`;

function Past({ data, seen, asks, leave }) {
  const cards = (list) => list.map((r) => html`<${AskCard} key=${r.id} item=${r} where="Needs you" reload=${asks.reload} />`);
  const settled = data.items.filter((r) => r.status !== "pending");
  const handled = [...data.items, ...data.grants].filter((r) => seen.has(r.id) && seen.get(r.id) !== r.status);
  return html`<div class="ny-past">
    ${handled.length > 0 && html`<section aria-label="Just now"><h3>${count(handled.length, "thing")} handled in this view</h3>
      <ul class="ow-small">${handled.map((r) => html`<li key=${r.id}>${KIND_LABEL[r.kind]}${r.session ? ` from ${r.session}` : ""}: ${handledWords(r)}</li>`)}</ul></section>`}
    <section aria-label="What you allowed that still stands"><h3>What you allowed that still stands</h3>
      ${cards(data.grants)}${!data.grants.length && html`<p class="ow-soft">Nothing. Sessions may look, and have to ask for the rest.</p>`}
      <p class="ow-small"><a href="#/device" onClick=${leave}>Lend a device, or say you have it in your hands</a></p></section>
    <section aria-label="Answered"><h3>Answered</h3><p class="ow-small ow-soft">Questions are kept until hubd restarts, new work for a day, decisions as long as hubd keeps them.</p>
      ${cards(settled)}${!settled.length && html`<p class="ow-soft">Nothing yet.</p>`}</section></div>`;
}

export function NeedsYouModal({ initial, data, nodes, host, asks, onClose }) {
  const ref = useRef(), one = useRef(), at = useRef(0), last = useRef(null);
  const rows = [...order(data.items), ...inTerminal(nodes, data)];
  const [chosen, setChosen] = useState(() => { const first = rows.find((r) => r.id === initial.id) || rows.find((r) => initial.session && r.session === initial.session)
    || (initial.prompted && rows.find((r) => initial.shown.includes(r.id))) || rows[0]; return first ? first.id : null; });
  const [past, setPast] = useState(!!initial.past);
  const [said, setSaid] = useState("");
  const [left, setLeft] = useState(null), stay = useRef(false); // the one you were looking at went by itself: it says why until you have read it
  const seen = useRef(new Map()); // id → how it was when this view first showed it
  for (const r of [...data.items, ...data.grants]) if (!seen.current.has(r.id)) seen.current.set(r.id, r.status);
  useModal(ref);
  // it starts on its heading, which says what it is: not on Later, which one Enter would press
  useEffect(() => { const h = document.getElementById("needs-h"); if (h) h.focus(); }, []);
  const item = current(rows, chosen, at.current);
  if (item) at.current = rows.indexOf(item);
  const id = item ? item.id : null;
  useEffect(() => {
    const was = last.current;
    last.current = id;
    if (was === null || was === id || past) return undefined;
    if (one.current) one.current.scrollTop = 0;
    if (rows.some((r) => r.id === was)) { setSaid(""); return undefined; } // you went to another one yourself
    const gone = data.items.find((r) => r.id === was) || data.grants.find((r) => r.id === was);
    const why = wentWhy(gone);
    if (why) { stay.current = true; setLeft({ title: askedOf(gone), why }); setSaid(`${askedOf(gone)} No longer needed. ${why}`); setChosen(id); return undefined; }
    setSaid(gone ? `${askedOf(gone)} ${handledWords(gone)}.` : "The last one no longer waits.");
    setChosen(id);
    const el = one.current;
    if (!el) return undefined;
    el.inert = true;
    const timer = setTimeout(() => { el.inert = false; el.focus(); }, SETTLE);
    return () => { clearTimeout(timer); el.inert = false; };
  }, [id]);
  const close = () => ref.current.close();
  const n = rows.length, before = useRef(n);
  // the last one was answered: there is nothing left to look at. Opened with nothing waiting, or on what's past, it stays
  useEffect(() => { const was = before.current; before.current = n; if (was > 0 && n === 0 && !past && !stay.current) close(); }, [n]);
  const read = () => { stay.current = false; setLeft(null); if (!n) close(); };
  const choose = (to) => { stay.current = false; setLeft(null); setChosen(to); };
  const go = (step) => choose((rows[at.current + step] || item).id);
  const held = rows.filter((r) => r.blocking).length, problems = host ? hostProblems(host).length : 0;
  const status = n ? `${count(n, "thing")} ${n === 1 ? "waits" : "wait"}${held ? `, ${held} ${held === 1 ? "holds" : "hold"} up a session` : ""}` : "Nothing waits";
  const single = !past && n < 2;
  return html`<dialog ref=${ref} class="needs" aria-labelledby="needs-h" data-one=${single ? "true" : "false"} onClose=${() => { forgetSent(); onClose(); }}>
    <div class="ow ny">
    <div class="ny-head"><h2 id="needs-h" tabindex="-1">Needs you</h2><span class="ny-status">${status}${asks.stale ? ". hubd can't be reached: this is what was last read" : ""}</span>
      <button type="button" class="ow-btn" data-plain="true" onClick=${close}>${n ? "Later" : "Close"}</button></div>
    <div class="ow-sr" role="status">${said}</div>
    ${past ? html`<${Past} data=${data} seen=${seen.current} asks=${asks} leave=${close} />` : html`<div class="ny-split" data-one=${single ? "true" : "false"}>
      <ul class="ny-list" aria-label="What waits for you">${rows.map((r) => html`<li key=${r.id}><button type="button" class="ny-item" aria-current=${r.id === id && !left ? "true" : "false"} onClick=${() => choose(r.id)}>
        <${Face} node=${r.node || { persona: r.persona, live: "waits" }} live=${false} /><span><b>${askedOf(r)}</b><small>${whoName(r)} · ${r.node ? forWords(r.node.seconds) : `waiting ${waitedWords(r.waited)}`}</small></span></button></li>`)}</ul>
      <div class="ny-pager"><button type="button" class="ow-btn" data-plain="true" aria-label="The one before" disabled=${at.current <= 0} onClick=${() => go(-1)}>‹</button><span>${at.current + 1} of ${n}</span><button type="button" class="ow-btn" data-plain="true" aria-label="The one after" disabled=${at.current >= n - 1} onClick=${() => go(1)}>›</button></div>
      <div class="ny-one" ref=${one} tabindex="-1" aria-label="What is asked">${left ? html`<div class="ow oa"><article class="oa-card"><div class="oa-body"><div class="oa-title"><h2>${left.title}</h2><p><b>No longer needed.</b> ${left.why}</p></div></div>
          <footer class="oa-foot"><div class="oa-bar"><div class="oa-go"><button type="button" class="ow-btn" data-main="true" onClick=${read}>${n ? "Go on to what waits" : "Close"}</button></div></div></footer></article></div>`
        : !item ? html`<p class="ny-clear">Nothing waits for you. Sessions keep working, and anything new shows up here.</p>`
        : item.kind === "terminal" ? html`<${InTerminal} key=${id} item=${item} leave=${close} />` : html`<${AskCard} key=${id} item=${item} where="Needs you" reload=${asks.reload} />`}</div></div>`}
    <div class="ny-foot"><button type="button" class="ow-back" aria-expanded=${past ? "true" : "false"} onClick=${() => setPast(!past)}>${past ? "Back to what waits" : "What you allowed and answered"}</button>
      ${problems > 0 && html`<a href="#/status" onClick=${close}>${count(problems, "host problem")}</a>`}</div>
    </div></dialog>`;
}
