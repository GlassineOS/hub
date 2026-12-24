// SPDX-License-Identifier: GPL-2.0-or-later
// The workflows at a glance (spec 014, 012 FR-105): where work starts, the longer ones as lines of steps with the running
// work standing at its step, and the Workflow author on top. Everything from hubd's list and the sessions' own machines.
import { html, useState, useEffect, useRef } from "../vendor/preact-htm.js";
import { api, hash, count, useLoad, costLine } from "../app.js";
import { Face, liveOf, sessionHref, titleOf, waitingOf, whoOf } from "./frame.js";
import { AuthorBuddy, changeCards, useAuthors } from "./flowauthor.js";
import { plural } from "./flowdef.js";
import { NewFlow, Triggers, useTriggers } from "./flowtriggers.js";

const PLACES = [["From an issue", ["issue"]], ["From a pull request", ["pr"]], ["From a run", ["run"]], ["From a repository", ["repo"]], ["From the project", ["project", "knowledge", "notes"]]];
export const OUT = { pr: "A draft pull request", comment: "A comment", labels: "Labels for you to apply", findings: "Findings", drafts: "Draft issues", report: "A report", notes: "Note changes for you to apply", none: "Yours to steer" };
export const flowHref = (name, query = {}) => hash(`workflows/${encodeURIComponent(name)}`, query);
export const refusedWords = (scope) => (scope === "org" ? "the organisation" : scope.replace(/^[^_]+__/, ""));

// --- one workflow's steps as a line: the way forward along it, the ways back and the stuck ends hung below -------------------
export function track(shape, initial) {
  const byId = new Map(shape.map((s) => [s.id, s]));
  const parents = new Set(shape.map((s) => s.parent).filter(Boolean));
  const leaf = (id) => { let s = byId.get(id); for (let n = 0; n < 8 && s && parents.has(s.id); n++) s = byId.get(s.initial); return s && s.id; };
  const exitsOf = (id) => { const all = []; for (let s = byId.get(id), n = 0; s && n < 8; s = byId.get(s.parent), n++) all.push(...s.exits.map(leaf).filter(Boolean)); return [...new Set(all)]; };
  const leaves = shape.filter((s) => !parents.has(s.id));
  const bad = (id) => /escalat|stuck|stall|blocked|spent|closed|fail|stopped/.test(id);
  const side = (id) => bad(id) || /^(fix|ask)$/.test(id);
  const first = leaf(initial) || (leaves[0] && leaves[0].id);
  const order = [];
  const walk = (id) => { if (!id || order.includes(id)) return; order.push(id); exitsOf(id).filter((t) => !side(t)).sort((a, b) => (byId.get(a).final ? 1 : 0) - (byId.get(b).final ? 1 : 0)).forEach(walk); };
  walk(first);
  for (const s of leaves) if (!side(s.id)) walk(s.id);
  // an end that is good stands last
  order.sort((a, b) => (byId.get(a).final ? 1 : 0) - (byId.get(b).final ? 1 : 0));
  const main = order.map((id) => ({ id, end: byId.get(id).final, bad: false, sides: [] }));
  if (!main.length) return [];
  for (const s of leaves.filter((x) => !order.includes(x.id))) {
    const from = main.map((m, i) => (exitsOf(m.id).includes(s.id) ? i : -1)).filter((i) => i >= 0);
    let i = from.length ? from[Math.floor((from.length - 1) / 2)] : 0;
    while (i > 0 && main[i].sides.length > main[i - 1].sides.length + 1) i--;
    main[i].sides.push({ id: s.id, end: s.final, bad: bad(s.id) });
  }
  return main;
}

// the sessions running a workflow, from the tree's own machines
export const running = (nodes, name) => Object.values(nodes).filter((n) => n.machine && n.machine.workflow === name && n.live !== "ended");

function WorkAt({ n, inter }) {
  const waits = waitingOf(inter, n.name).length > 0;
  const node = waits ? { ...n, cards: 1 } : n;
  return html`<a class="of-work" data-waits=${waits || liveOf(n) === "waits" ? "true" : "false"} href=${sessionHref(n.name)}><${Face} node=${node} /><span>${titleOf(n)}<span class="ow-sr">, ${whoOf(n)}${waits ? ", waiting for your answer" : ""}</span></span></a>`;
}

function Flow({ w, initial, work, inter, about }) {
  const steps = track(w.shape, initial);
  const at = (id) => work.filter((n) => n.machine.state === id);
  const station = (s) => html`<a class="oe-station" href=${flowHref(w.name, { at: s.id })}>${s.id}</a>${at(s.id).map((n) => html`<${WorkAt} key=${n.name} n=${n} inter=${inter} />`)}`;
  return html`<article class="of-flow">
    <div><h3><a class="of-title" href=${flowHref(w.name)}>${w.name}</a></h3>${w.about && html`<p class="ow-soft">${w.about}</p>`}${about}</div>
    <div class="of-pic"><ol class="of-track" aria-label=${`Steps of ${w.name}`}>${steps.map((s) => html`<li key=${s.id} data-end=${s.end ? "true" : "false"} data-bad=${s.bad ? "true" : "false"}><i class="of-dot" aria-hidden="true"></i>
      <div class="of-at" data-side=${s.sides.length ? "true" : "false"}>${station(s)}</div>
      ${s.sides.map((x) => html`<div class="of-side" key=${x.id} data-end=${x.end ? "true" : "false"} data-bad=${x.bad ? "true" : "false"}><i class="of-dot" aria-hidden="true"></i><div>${station(x)}</div></div>`)}</li>`)}</ol></div></article>`;
}

export function FlowList({ home, inter, reload }) {
  const got = useLoad(() => api("hub-workflows"), []);
  const costs = useLoad(() => api("machine-costs"), []);
  const authors = useAuthors();
  const triggers = useTriggers();
  const [find, setFind] = useState("");
  const [making, setMaking] = useState(false);
  const rows = (got.data && got.data.workflows) || [];
  const nodes = (home && home.tree && home.tree.nodes) || {};
  const costOf = Object.fromEntries(((costs.data && costs.data.workflows) || []).map((c) => [c.workflow, costLine(c)]));
  const changes = changeCards(inter);
  // a change is saved in Needs you: the list is read again then
  const nChanges = useRef(changes.length);
  useEffect(() => { if (nChanges.current !== changes.length) { nChanges.current = changes.length; got.reload(); } }, [changes.length]);
  const q = find.trim().toLowerCase();
  const hit = (w, ...words) => !q || [w.name, w.about, ...w.shape.map((s) => s.id), ...running(nodes, w.name).map(titleOf), ...words].join(" ").toLowerCase().includes(q);
  const initialOf = (w) => { const top = w.shape.find((s) => !s.parent); return top && top.id; };

  const columns = PLACES.map(([name, kinds]) => ({ name, rows: rows.flatMap((w) => (w.starts || []).map((s, i) => ({ w, s, first: i === 0 })))
    .filter((r) => kinds.includes(r.s.on) && hit(r.w, name, r.s.label)) })).filter((c) => c.rows.length);
  const long = rows.filter((w) => w.states > 1 && hit(w));
  const ones = rows.filter((w) => w.states === 1 && running(nodes, w.name).length && hit(w));
  const all = rows.filter((w) => hit(w));
  const starts = rows.reduce((n, w) => n + (w.starts || []).length, 0);
  const busy = rows.reduce((n, w) => n + running(nodes, w.name).length, 0);
  const refused = rows.flatMap((w) => Object.entries(w.refused || {}).map(([scope, why]) => ({ name: w.name, scope, why })));

  const extra = (w) => html`<p class="ow-small ow-soft">${[`${plural(w.states || 0, "state")}`, `v${w.org}${w.org === 0 ? " (the file)" : ""} for the organisation`,
    w.overrides.length ? `overrides: ${w.overrides.map((o) => `${o.repo} v${o.v}`).join(", ")}` : "", costOf[w.name] || ""].filter(Boolean).join(" · ")}</p>`;

  return html`<div class="ow fl"><main class="ow-main">
    <div class="ow-head"><div><h1>Workflows</h1>${got.data && html`<p class="ow-soft">${plural(starts, "way")} to start a workflow. ${busy ? `${plural(busy, "session")} ${busy === 1 ? "runs" : "run"} on them now.` : "Nothing runs on them now."}</p>`}</div>
      <div class="fl-headright"><button class="ow-btn" type="button" aria-expanded=${making ? "true" : "false"} disabled=${!got.data} onClick=${() => setMaking(!making)}>New workflow</button>
      <input class="ow-find" type="search" aria-label="Find a workflow, a step or the work in it" placeholder="Find" value=${find} onInput=${(e) => setFind(e.target.value)} /></div></div>
    ${making && html`<${NewFlow} names=${rows.map((w) => w.name)} flowHref=${flowHref} onClose=${() => setMaking(false)} />`}
    <${AuthorBuddy} authors=${authors} nodes=${nodes} inter=${inter} />
    ${got.error && html`<p class="fr-err" role="alert">The workflows can't be read: ${got.error} <button class="ow-back" onClick=${got.reload}>Try again</button></p>`}
    ${!got.data && !got.error && html`<p class="ow-soft">Loading…</p>`}
    ${refused.length > 0 && html`<ul class="fl-refused" aria-label="Versions not in use">${refused.map((r) => html`<li class="fr-err"><a href=${flowHref(r.name, r.scope === "org" ? {} : { scope: r.scope })}>${r.name}</a> is not in use for ${refusedWords(r.scope)}: ${r.why}</li>`)}</ul>`}
    ${got.data && q && !all.length && html`<p role="status">Nothing matches. <button class="ow-back" onClick=${() => setFind("")}>Show everything</button></p>`}
    ${got.data && html`<${Triggers} got=${triggers} rows=${rows} hit=${hit} flowHref=${flowHref} />`}
    ${columns.length > 0 && html`<section class="of-starts" aria-label="Buttons that start a workflow">${columns.map((c) => html`<div key=${c.name}><h2>${c.name}</h2>
      ${c.rows.map(({ w, s, first }) => { const n = first ? running(nodes, w.name).length : 0, waits = first && changes.some((x) => x.detail.scope.workflow === w.name);
        return html`<a class="of-start" key=${s.id} href=${flowHref(w.name)}><span><b>${s.label}</b>${n > 0 && html`<em>${n} running</em>`}</span><small>${OUT[s.result] || s.result}${s.lead ? " · leads the work" : ""}</small>${waits && html`<span><em data-waits="true">change waits</em></span>`}</a>`; })}</div>`)}</section>`}
    ${long.length > 0 && html`<section class="ow-group"><h2>Several steps</h2>${long.map((w) => html`<${Flow} key=${w.name} w=${w} initial=${initialOf(w)} work=${running(nodes, w.name)} inter=${inter} about=${extra(w)} />`)}</section>`}
    ${ones.length > 0 && html`<section class="ow-group"><h2>One step, running now</h2><div class="of-ones">${ones.map((w) => html`<div class="of-one" key=${w.name}><div><a class="of-title" href=${flowHref(w.name)}>${w.name}</a><span class="ow-small ow-soft">${OUT[w.result] || w.result}</span></div>
      ${running(nodes, w.name).map((n) => html`<${WorkAt} key=${n.name} n=${n} inter=${inter} />`)}</div>`)}</div></section>`}
    ${all.length > 0 && html`<details class="ow-loose" open=${!!q}><summary>Every workflow · ${count(all.length, "workflow")}</summary>
      <p class="ow-soft">A version you save is never changed after; a session takes the newest at its next move. A repository can have its own override. A workflow without starts runs only under another one.</p>
      <ul class="fl-all">${all.map((w) => html`<li key=${w.name}><a class="of-title ow-mono" href=${flowHref(w.name)}>${w.name}</a>${w.mine && html`<span class="ow-tag" data-tone="soft">yours</span>`}${w.managed_only && html`<span class="ow-tag" data-tone="soft">runs only under another</span>`}
        ${w.overrides.map((o) => html`<a class="ow-small" href=${flowHref(w.name, { scope: o.scope })}>${o.repo} v${o.v}</a>`)}${extra(w)}</li>`)}</ul></details>`}
  </main></div>`;
}
