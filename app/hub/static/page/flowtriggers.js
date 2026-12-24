// SPDX-License-Identifier: GPL-2.0-or-later
// What starts by itself (spec 012 FR-110 to FR-119): every trigger with a pause of its own, what waits in the queue, and
// what triggers did lately. The hub decides and starts; this shows it, and pauses, starts or drops.
import { html, useState } from "../vendor/preact-htm.js";
import { api, post, hash, useAct, useLoad } from "../app.js";
import { sessionHref } from "./frame.js";
import { eventsWords, limitWords, plural } from "./flowdef.js";

export const useTriggers = () => useLoad(() => api("triggers"), [], 10000);
const at = (t) => new Date(t * 1000).toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
const ON_KIND = { issue: "issues", pr: "pulls", run: "actions/runs" };
export const triggerItem = (x) => ({ words: `${x.repo} ${String(x.event).startsWith("run.") ? "run " : "#"}${x.number}`,
  href: `https://github.com/GlassineOS/${encodeURIComponent(x.repo)}/${ON_KIND[String(x.event).split(".")[0]] || "issues"}/${x.number}` });
const Item = ({ x }) => { const i = triggerItem(x); return html`<a class="ow-mono" href=${i.href} target="_blank" rel="noopener">${i.words}</a>`; };
const DID = { started: ["Started", "pass"], asks: ["Asks you", "soft"], skipped: ["Did nothing", "soft"], dropped: ["Dropped", "soft"], refused: ["Refused", "fail"], failed: ["Failed", "fail"], paused: ["Paused", "soft"] };

export function Triggers({ got, rows, hit, flowHref }) {
  const act = useAct(got.reload);
  const [all, setAll] = useState(false);
  const v = got.data;
  const list = rows.flatMap((w) => (w.triggers || []).map((t) => ({ w, t }))).filter((x) => hit(x.w, eventsWords(x.t.on), x.t.label));
  const any = rows.some((w) => (w.triggers || []).length);
  const pause = (workflow, paused) => act.run(() => post("triggers/pause", { workflow, paused }));
  const move = (id, how) => act.run(() => post(`triggers/${encodeURIComponent(id)}/${how}`, {}));
  if (got.error && !v) return html`<p class="fr-err" role="alert">What starts by itself can’t be read: ${got.error} <button class="ow-back" onClick=${got.reload}>Try again</button></p>`;
  if (!v) return null;
  if (!any && !v.waiting.length && !v.recent.length) return html`<p class="ow-soft tr-none">Nothing starts by itself. To change that, add a trigger under “When” in a workflow, or ask the Workflow author.</p>`;
  const recent = all ? v.recent : v.recent.slice(0, 5);
  return html`<section class="ow-group tr" aria-label="Starts by itself"><div class="tr-head"><h2>Starts by itself</h2>
      <span class="ow-small ow-soft">${v.paused ? "All paused. What happens now starts nothing later." : `${v.running} of at most ${v.limit} running now`}</span>
      <button class="oe-btn" type="button" disabled=${act.busy} onClick=${() => pause(null, !v.paused)}>${v.paused ? "Resume all" : "Pause all"}</button></div>
    ${act.error && html`<p class="fr-err" role="alert">${act.error}</p>`}
    <ul class="tr-list">${list.map(({ w, t }) => { const off = v.paused_workflows.includes(w.name);
      return html`<li key=${`${w.name}:${t.place}`} data-paused=${off || v.paused ? "true" : "false"}><i class="oe-ico" data-dest="start" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="M13 3L5 14h6l-1 7 8-11h-6z"></path></svg></i>
        <span class="tr-what"><b>When ${eventsWords(t.on)}</b><span class="ow-soft">${limitWords(t)}</span></span>
        <span class="tr-does"><a class="of-title" href=${flowHref(w.name)}>${t.label || w.name}</a>${off && html`<span class="ow-small ow-soft">Paused</span>`}</span>
        <button class="oe-btn" type="button" disabled=${act.busy || v.paused} aria-label=${`${off ? "Resume" : "Pause"} the triggers of ${w.name}`} onClick=${() => pause(w.name, !off)}>${off ? "Resume" : "Pause"}</button></li>`; })}</ul>
    ${v.waiting.length > 0 && html`<h3 class="oe-sub">Waiting to start<small>${plural(v.waiting.length, "piece")} of work, in this order</small></h3>
      <ul class="tr-list">${v.waiting.map((x) => html`<li key=${x.id}><span class="tr-what"><b>${x.label}</b><span class="ow-soft">${x.why || "next in line"}</span></span>
        <span class="tr-does"><${Item} x=${x} /></span><span class="tr-acts"><button class="oe-btn" type="button" disabled=${act.busy} onClick=${() => move(x.id, "start")}>Start now</button><button class="oe-btn" type="button" disabled=${act.busy} onClick=${() => move(x.id, "drop")}>Drop</button></span></li>`)}</ul>`}
    ${v.recent.length > 0 && html`<details class="tr-recent"><summary>What they did lately · ${v.recent.length}</summary>
      <ul class="tr-list">${recent.map((x, n) => { const [word, tone] = DID[x.outcome] || [x.outcome, "soft"];
        return html`<li key=${`${x.at}:${n}`}><span class="ow-tag" data-tone=${tone}>${word}</span><span class="tr-what"><b>${x.workflow || "All triggers"}</b><span class="ow-soft">${[at(x.at), x.event ? eventsWords([x.event]) : "", x.why].filter(Boolean).join(" · ")}</span></span>
          <span class="tr-does">${x.repo && html`<${Item} x=${x} />`}${x.session && html`<a class="ow-mono" href=${sessionHref(x.session)}>${x.session}</a>`}</span></li>`; })}</ul>
      ${v.recent.length > 5 && html`<button class="oe-link" type="button" onClick=${() => setAll(!all)}>${all ? "Show fewer" : `Show all ${v.recent.length}`}</button>`}</details>`}</section>`;
}

// A new workflow: a name, and what it starts from. The editor opens with its first text; nothing exists until you create it.
export const NAME = /^[a-z0-9][a-z0-9_-]{0,63}$/;
export function NewFlow({ names, from = "", onClose, flowHref }) {
  const [name, setName] = useState(from ? `${from.slice(0, 58)}-copy` : "");
  const [copy, setCopy] = useState(from);
  const n = name.trim(), taken = names.includes(n), ok = NAME.test(n) && !taken;
  const go = (e) => { e.preventDefault(); if (ok) location.hash = flowHref(n, { new: "1", ...(copy ? { copy } : {}) }); };
  return html`<form class="fl-new" aria-label="New workflow" onSubmit=${go}>
    <label class="oe-field"><span>Name</span><input class="oe-input" autofocus value=${name} placeholder="for example fix-failed-runs" onInput=${(e) => setName(e.target.value)} />
      <small class="oe-help" role="status">${taken ? "There is one of that name." : n && !ok ? "Lower-case letters, digits, - and _." : "It can’t be changed later."}</small></label>
    <label class="oe-field"><span>Starts as</span><select class="oe-select" value=${copy} onChange=${(e) => setCopy(e.target.value)}><option value="" selected=${!copy}>One step that only reads</option>${names.map((x) => html`<option value=${x} selected=${x === copy}>A copy of ${x}</option>`)}</select></label>
    <span class="fl-newgo"><button class="ow-btn" data-main="true" type="submit" disabled=${!ok}>Open the editor</button><button class="ow-btn" type="button" onClick=${onClose}>Cancel</button></span></form>`;
}
