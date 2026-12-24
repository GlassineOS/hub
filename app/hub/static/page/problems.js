// SPDX-License-Identifier: GPL-2.0-or-later
// What sessions reported as stopping them needlessly (spec 010 FR-009 to FR-015), on the Steward's page: the Steward sorts them
// out, this shows them and lets the maintainer close one. What a report says is the session's own text.
import { html, useState } from "../vendor/preact-htm.js";
import { api, post, useAct, useLoad } from "../app.js";
import { sessionHref } from "./frame.js";

export const useProblems = () => useLoad(() => api("problems"), [], 15000);
const OUTCOME = { fixed: "Sorted out", ticket: "Has an issue", workflow: "Workflow change", declined: "Stays as it is", same: "Same as another" };
export const standsAt = (p) => (p.status === "closed" ? p.by === "you" && p.outcome === "declined" ? "You closed it" : OUTCOME[p.outcome] || "Closed" : p.status === "person" ? "Waits for your answer" : p.status === "author" ? "The Workflow author drafts a change" : p.read_at ? "The Steward has read it" : "Not read yet");
export const problemsLabel = (v) => (v ? `Reported problems${v.open.length ? ` · ${v.open.length}` : ""}` : "Reported problems");
const at = (t) => new Date(t * 1000).toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
const refHref = (ref) => { const m = /^([\w.-]+)#(\d+)$/.exec(ref || ""); return m ? `https://github.com/GlassineOS/${encodeURIComponent(m[1])}/issues/${m[2]}` : null; };

function Problem({ p, act }) {
  const [closing, setClosing] = useState(false), [note, setNote] = useState("");
  const send = (e) => { e.preventDefault(); if (note.trim()) act.run(() => post(`problems/${encodeURIComponent(p.id)}/close`, { note: note.trim() })); };
  return html`<li><details class="pr-one"><summary><b>${p.title}</b><span class="ow-small ow-soft">${[p.blocking && p.status !== "closed" ? "Holds it up" : "", standsAt(p), p.session, at(p.at)].filter(Boolean).join(" · ")}</span></summary>
    <dl>${p.tool && html`<dt>With</dt><dd class="ow-mono">${p.tool}</dd>`}
      <dt>It tried</dt><dd>${p.tried}</dd><dt>What it was told</dt><dd>${p.said}</dd><dt>What it needs</dt><dd>${p.needs}</dd>
      <dt>From</dt><dd><a class="ow-mono" href=${sessionHref(p.session)}>${p.session}</a>${p.workflow ? `, in the workflow ${p.workflow}${p.state ? `, at ${p.state}` : ""}` : ""}${p.number ? `, on ${p.repo}#${p.number}` : ""}</dd>
      ${p.note && html`<dt>Answer</dt><dd>${p.note}${p.ref ? html` ${refHref(p.ref) ? html`<a class="ow-mono" href=${refHref(p.ref)} target="_blank" rel="noopener">${p.ref}</a>` : html`<span class="ow-mono">${p.ref}</span>`}` : ""}</dd>`}</dl>
    ${p.status !== "closed" && html`<div class="ow-acts"><button class="ow-btn" data-plain="true" type="button" aria-expanded=${closing ? "true" : "false"} onClick=${() => setClosing(!closing)}>Close it yourself</button></div>`}
    ${closing && p.status !== "closed" && html`<form class="st-open" onSubmit=${send}><label class="ow-small">What the session is told<textarea rows="2" value=${note} onInput=${(e) => setNote(e.target.value)}></textarea></label>
      <div class="ow-acts"><button class="ow-btn" type="submit" disabled=${act.busy || !note.trim()}>Close and tell it</button></div></form>`}</details></li>`;
}

export function Problems({ got }) {
  const act = useAct(got.reload), v = got.data;
  if (!v) return html`<div class="st-open">${got.error ? html`<p class="fr-err" role="alert">The reports can’t be read: ${got.error} <button class="ow-back" onClick=${got.reload}>Try again</button></p>` : html`<p class="ow-soft">Loading…</p>`}</div>`;
  return html`<section class="st-open pr" aria-label="Reported problems"><span class="ow-small ow-soft">What sessions say stops them needlessly. The Steward looks into each and answers.${v.steward || !v.open.length ? "" : " It isn’t running now, so they wait."}</span>
    ${act.error && html`<p class="fr-err" role="alert">${act.error}</p>`}
    ${v.open.length ? html`<ul class="pr-list">${v.open.map((p) => html`<${Problem} key=${p.id} p=${p} act=${act} />`)}</ul>` : html`<p>Nothing is open.</p>`}
    ${v.closed.length > 0 && html`<details class="pr-old"><summary>Closed lately · ${v.closed.length}</summary><ul class="pr-list">${v.closed.map((p) => html`<${Problem} key=${p.id} p=${p} act=${act} />`)}</ul></details>`}</section>`;
}
