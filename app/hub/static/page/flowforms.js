// SPDX-License-Identifier: GPL-2.0-or-later
// A row's settings, right under the row (spec 014): every field with its real key, each change written into the text.
import { html, useState, useEffect, useRef } from "../vendor/preact-htm.js";
import { receivesPreview } from "../app.js";
import { findRow, rowId, ancestorsOf, childrenOf, liveStates, terms, writeReq, writeTerm, factList, factType, holds, anyHolds, eventWords, startOf, fitsStart } from "./flowdef.js";
import { rowSource } from "./flowedit.js";
import { OUT } from "./flowlist.js";

const MODELS = ["fable", "opus", "sonnet", "haiku"], EFFORTS = ["low", "medium", "high", "xhigh"];
const cap = (s) => s[0].toUpperCase() + s.slice(1).replace(/_/g, " ");

export function Light({ v, words = ["holds", "doesn’t", "not known yet"] }) {
  const k = v === null || v === undefined ? "unknown" : v ? "yes" : "no";
  return html`<span class="oe-light" data-v=${k}><i aria-hidden="true"></i>${words[{ yes: 0, no: 1, unknown: 2 }[k]]}</span>`;
}

// What's typed stays as typed while the field has the focus: the text may write it another way.
export function Typed({ value, onSet, area, commit, ...rest }) {
  const [typed, setTyped] = useState(value);
  const has = useRef(false);
  useEffect(() => { if (!has.current) setTyped(value); }, [value]);
  const out = () => { has.current = false; if (commit && typed !== value) onSet(typed); setTyped(commit ? value : typed); };
  const props = { ...rest, value: typed, onFocus: () => { has.current = true; }, onBlur: () => { out(); if (!commit) setTyped(value); },
    onInput: (e) => { setTyped(e.target.value); if (!commit) onSet(e.target.value); },
    onKeyDown: (e) => { if (e.key === "Enter" && !area) { e.preventDefault(); e.target.blur(); } } };
  return area ? html`<textarea ...${props}></textarea>` : html`<input ...${props} />`;
}

const Text = ({ label, k, value, onSet, help, commit }) => html`<label class="oe-field"><span>${label} <code>${k}</code></span><${Typed} class="oe-input" data-key=${k} value=${value === undefined ? "" : String(value)} onSet=${onSet} commit=${commit} />${help && html`<small class="oe-help">${help}</small>`}</label>`;
const Area = ({ label, k, value, onSet, rows = 3, help }) => html`<label class="oe-field oe-wide"><span>${label} <code>${k}</code></span><${Typed} area class="oe-input" data-key=${k} rows=${rows} value=${value || ""} onSet=${onSet} />${help && html`<small class="oe-help">${help}</small>`}</label>`;
function Select({ label, k, value, values, none, words = {}, onSet, help }) {
  const now = value === undefined ? "" : String(value);
  const list = [...(none !== undefined && none !== null ? [["", none]] : []), ...values.map((v) => [v, words[v] || v])];
  if (now && !values.includes(now)) list.push([now, `${now} (unknown)`]);
  return html`<label class="oe-field"><span>${label} <code>${k}</code></span><select class="oe-select" data-key=${k} value=${now} onChange=${(e) => onSet(e.target.value)}>${list.map(([v, l]) => html`<option value=${v} selected=${v === now}>${l}</option>`)}</select>${help && html`<small class="oe-help">${help}</small>`}</label>`;
}
const Bool = ({ label, k, value, onSet }) => html`<label class="oe-box"><input type="checkbox" data-key=${k} checked=${!!value} onChange=${(e) => onSet(e.target.checked || undefined)} /><span>${label} <code>${k}</code></span></label>`;
const Num = ({ label, k, value, onSet }) => html`<${Text} label=${label} k=${k} value=${value} onSet=${(v) => { const t = v.trim(); if (t === "") onSet(undefined); else if (/^\d+$/.test(t)) onSet(Number(t)); }} />`;
export const Fixed = ({ label, k, value }) => html`<div class="oe-field oe-fixed"><span>${label} <code>${k}</code></span><p>${value}</p></div>`;

// fold: show only what is ticked until asked for all. inherited: ticked by a parent, and locked.
function Checks({ label, k, values, own = [], inherited = {}, sensitive = {}, fold, filter = "", onSet, help }) {
  const [all, setAll] = useState(!fold);
  const every = [...new Set([...values, ...own])], q = filter.trim().toLowerCase();
  const shown = every.filter((v) => (q ? v.toLowerCase().includes(q) : all || own.includes(v) || inherited[v]));
  return html`<fieldset class="oe-checks" data-key=${k}><legend>${label} <code>${k}</code></legend>${help && html`<p class="ow-small ow-soft">${help}</p>`}
    <div class="oe-checkgrid">${shown.map((v) => html`<label class="oe-box" key=${v}><input type="checkbox" checked=${!!inherited[v] || own.includes(v)} disabled=${!!inherited[v]} onChange=${(e) => onSet(e.target.checked ? [...own, v] : own.filter((x) => x !== v))} />
      <span><code>${v}</code>${inherited[v] && html`<small>from ${inherited[v]}</small>`}${sensitive[v] && html`<em class="oe-warn" title=${sensitive[v]}><i aria-hidden="true"></i>sensitive</em>`}</span></label>`)}</div>
    ${fold && !q && (all || shown.length < every.length) && html`<button class="oe-link" type="button" aria-expanded=${all ? "true" : "false"} onClick=${() => setAll(!all)}>${all ? "Show only what is granted" : `Show all ${every.length}`}</button>`}</fieldset>`;
}

// What a session must fill in when it hands back: its own fields, which exits can wait for when they have listed values.
function Returns({ name, value = {}, onSet }) {
  const entries = Object.entries(value), WORD = /^[a-z][a-z0-9_]*$/;
  const swap = (n, entry) => onSet(Object.fromEntries(entries.map((x, m) => (m === n ? entry : x))));
  const add = () => { let n = "result", k = 2; while (entries.some((x) => x[0] === n)) n = `result_${k++}`; onSet({ ...value, [n]: ["yes", "no"] }); };
  return html`<fieldset class="oe-reqs" data-key="returns"><legend>Returns <code>returns</code></legend>
    <p class="ow-small ow-soft">What this session must fill in when it hands back. Name your own fields; say in the prompt what each one means.</p>
    ${entries.map(([k, v], n) => html`<div class="oe-req" key=${k}><div class="oe-term">
      <${Typed} class="oe-input oe-retname" aria-label="Field name" value=${k} commit onSet=${(w) => { if (WORD.test(w.trim()) && !entries.some((x, m) => m !== n && x[0] === w.trim())) swap(n, [w.trim(), v]); }} />
      <select class="oe-select" aria-label=${`Kind of ${k}`} value=${Array.isArray(v) ? "values" : "text-list"} onChange=${(e) => swap(n, [k, e.target.value === "values" ? ["yes", "no"] : "text-list"])}><option value="values" selected=${Array.isArray(v)}>one of these values</option><option value="text-list" selected=${!Array.isArray(v)}>short lines of text</option></select>
      ${Array.isArray(v) && html`<${Typed} class="oe-input oe-retvals" aria-label=${`Values of ${k}`} value=${v.join(", ")} commit onSet=${(w) => { const list = w.split(",").map((x) => x.trim()).filter(Boolean); if (list.length) swap(n, [k, list]); }} />`}
      <button class="oe-icon" type="button" aria-label=${`Remove ${k}`} onClick=${() => onSet(Object.fromEntries(entries.filter((_, m) => m !== n)))}>×</button></div>
      <p class="ow-small ow-soft">${Array.isArray(v) ? `An exit can check managed.${name}.${k}` : "Text for the session above it. Exits can’t check it."}</p></div>`)}
    <button class="oe-btn" type="button" data-add-return="true" onClick=${add}>+ Add a field</button></fieldset>`;
}

function Requires({ model, vocab, reqs, facts, onSet }) {
  const list = factList(model, vocab.facts);
  const setTerm = (ri, ti, patch) => { const ts = terms(reqs[ri]); ts[ti] = { ...ts[ti], ...patch }; onSet(reqs.map((r, k) => (k === ri ? writeReq(ts) : r))); };
  const startAs = (fact) => { const t = factType(model, vocab.facts, fact); return t === "bool" ? { fact, op: "", value: "" } : Array.isArray(t) ? { fact, op: "==", value: t[0] } : t === "int" ? { fact, op: "<", value: "3" } : { fact, op: "==", value: "done" }; };
  return html`<fieldset class="oe-reqs" data-key="requires"><legend>Requirements <code>requires</code></legend><p class="ow-small ow-soft">All of these must hold.</p>
    ${reqs.map((r, ri) => html`<div class="oe-req" key=${ri}>${facts && html`<${Light} v=${anyHolds(terms(r).map((t) => holds(t, facts)))} />`}
      ${terms(r).map((t, ti) => { const type = factType(model, vocab.facts, t.fact), bool = type === "bool";
        const ops = bool ? [["", "is true"], ["not", "is false"]] : type === "int" ? ["==", "!=", "<", "<=", ">", ">="].map((o) => [o, o]) : [["==", "=="], ["!=", "!="]];
        if (!ops.some((o) => o[0] === t.op)) ops.push([t.op, t.op || "is true"]);
        const facts_ = list.includes(t.fact) ? list : [t.fact, ...list];
        return html`<div class="oe-term" key=${ti}>${ti > 0 && html`<b class="oe-orword">or</b>`}
          <select class="oe-select oe-fact" aria-label="Fact" value=${t.fact} onChange=${(e) => setTerm(ri, ti, startAs(e.target.value))}>${facts_.map((f) => html`<option value=${f} selected=${f === t.fact}>${list.includes(f) ? f : `${f} (not a known fact)`}</option>`)}</select>
          <select class="oe-select" aria-label="Operator" value=${t.op} onChange=${(e) => setTerm(ri, ti, { op: e.target.value, value: t.value || "done" })}>${ops.map(([v, l]) => html`<option value=${v} selected=${v === t.op}>${l}</option>`)}</select>
          ${Array.isArray(type) && html`<select class="oe-select" aria-label="Value" value=${t.value} onChange=${(e) => setTerm(ri, ti, { value: e.target.value })}>${[...new Set([...type, t.value])].map((v) => html`<option value=${v} selected=${v === t.value}>${v}</option>`)}</select>`}
          ${!bool && !Array.isArray(type) && t.op !== "" && t.op !== "not" && html`<${Typed} class="oe-input oe-num-in" aria-label="Value" value=${t.value} commit onSet=${(v) => { if (/^[a-z0-9_-]+$/i.test(v.trim())) setTerm(ri, ti, { value: v.trim() }); }} />`}
          <button class="oe-icon" type="button" aria-label=${`Remove ${t.raw}`} onClick=${() => { const ts = terms(r).filter((_, k) => k !== ti); onSet(ts.length ? reqs.map((x, k) => (k === ri ? ts.map(writeTerm).join(" or ") : x)) : reqs.filter((_, k) => k !== ri)); }}>×</button></div>`; })}
      <button class="oe-link" type="button" onClick=${() => onSet(reqs.map((x, k) => (k === ri ? `${x} or pr.open` : x)))}>Add an “or”</button></div>`)}
    <button class="oe-btn" type="button" onClick=${() => onSet([...reqs, "pr.open"])}>+ Add requirement</button></fieldset>`;
}

const Receives = ({ children }) => html`<details class="ow-tools oe-rowtoml oe-wide"><summary>What a session it starts receives</summary>${children}</details>`;

// What a trigger waits for: the events by the kind of item they are about. Those about another kind of item
// than its button aren't offered, and it says so.
const KINDS = [["issue", "Issues"], ["pr", "Pull requests"], ["run", "Runs"], ["", "Agents"]];
function Events({ vocab, own, start, onSet }) {
  return html`<fieldset class="oe-checks" data-key="on"><legend>When <code>on</code></legend><p class="ow-small ow-soft">Any one of these starts it.</p>
    ${KINDS.map(([kind, words]) => { const list = (vocab.events || []).filter((e) => e.kind === kind && (own.includes(e.id) || !start || fitsStart(e.id, start.on, vocab.events))); return list.length > 0 && html`<div class="oe-events" key=${words}><b>${words}</b><div class="oe-checkgrid">${list.map((e) => html`<label class="oe-box" key=${e.id}><input type="checkbox" checked=${own.includes(e.id)} onChange=${(x) => onSet(x.target.checked ? [...own, e.id] : own.filter((o) => o !== e.id))} /><span>${cap(eventWords(e.id))} <code>${e.id}</code></span></label>`)}</div></div>`; })}
    ${start && html`<p class="ow-small ow-soft">Its button “${start.label}” is for ${start.on === "pr" ? "pull requests" : `${start.on}s`}: these are the events that fit. For others, choose or add another button.</p>`}</fieldset>`;
}
const Words = ({ label, k, value, onSet, help }) => html`<label class="oe-field"><span>${label} <code>${k}</code></span><${Typed} class="oe-input" data-key=${k} value=${(value || []).join(", ")} commit onSet=${(v) => onSet(v.split(",").map((x) => x.trim()).filter(Boolean))} /><small class="oe-help">${help}</small></label>`;

// ctx: {model, vocab, outline, facts, shipped, set(key, value), note(text), rename(to), raw, setRaw, applyRaw, editRaw, last}
export function RowForm({ id, ctx }) {
  const { model: m, vocab: V, outline, facts, set } = ctx;
  const [filter, setFilter] = useState("");
  const f = id === "wf" ? null : findRow(m, id);
  if (id !== "wf" && !f) return null;
  const o = f ? f.obj : m.data;
  const live = (list) => list.filter((x) => !x.off).indexOf(f);
  const shown = outline && f && f.state ? outline.states.find((x) => x.id === f.state) : null;
  const text = (label, k, more) => html`<${Text} label=${label} k=${k} value=${o[k]} onSet=${(v) => set(k, v)} ...${more || {}} />`;
  const area = (label, k, rows) => html`<${Area} label=${label} k=${k} rows=${rows} value=${o[k]} onSet=${(v) => set(k, v)} />`;
  const select = (label, k, values, none, words) => html`<${Select} label=${label} k=${k} value=${o[k]} values=${values} none=${none} words=${words} onSet=${(v) => set(k, v)} />`;
  const bool = (label, k) => html`<${Bool} label=${label} k=${k} value=${o[k]} onSet=${(v) => set(k, v)} />`;
  const note = () => html`<label class="oe-field oe-wide"><span>Note <code># comment</code></span><${Typed} area class="oe-input" data-key="note" rows="2" value=${(f && f.note) || ""} commit onSet=${(v) => ctx.note(v.replace(/\n+$/, ""))} /></label>`;
  const states = liveStates(m).map((s) => s.id);
  let title, path, hint = "", fields;

  if (!f) {
    const l = m.launch, say = (v) => (v === true ? "yes" : v === false ? "no" : Array.isArray(v) ? v.join(", ") : typeof v === "object" ? Object.entries(v).map(([a, b]) => `${a}: ${b}`).join(", ") : String(v));
    title = "The workflow"; path = m.name;
    const mine = ctx.mine;
    hint = mine ? "You made this workflow: who may run it and what it ends with are yours to change." : `This workflow comes with the hub. Its name and [launch] are set in agents/workflows/${m.name}.toml: who may run it and what it ends with are shown here, not changed.`;
    fields = [select("First state", "initial", states), text("Judge", "judge", { commit: true, help: "Which judge answers the exits a judge decides." }), bool("Posts each move as a status comment", "status"),
      html`<${Fixed} label="Name" k="name" value=${m.name} />`,       ...(mine ? [html`<${Checks} label="Who may run it" k="launch.personas" values=${V.personas.map((p) => p.id)} own=${l.personas || []} fold help="The first is its usual one: who carries it out where a step names nobody." onSet=${(v) => set("launch.personas", v)} />`,
        html`<${Select} label="Ends with" k="launch.result" value=${l.result} values=${Object.keys(OUT)} words=${OUT} onSet=${(v) => set("launch.result", v)} help="What a session of it hands in at the end." />`]
      : [html`<${Fixed} label="Who may run it" k="launch.personas" value=${say(l.personas || [])} />`,
        html`<${Fixed} label="Ends with" k="launch.result" value=${l.result ? `${l.result}: ${OUT[l.result] || "not known"}` : "Not set"} />`]),
      ...Object.keys(l).filter((k) => !["personas", "result"].includes(k)).map((k) => html`<${Fixed} label=${cap(k)} k=${`launch.${k}`} value=${say(l[k])} />`)];
  } else if (id.startsWith("instr:")) {
    title = "Instructions"; path = `state.${f.id}.instructions`;
    hint = "What the hub adds to the session’s turn when it enters this state.";
    fields = [area("Instructions on entry", "instructions", 10)];
  } else if (f.kind === "trigger") {
    title = "Trigger"; path = `trigger.${f.i + 1}`;
    const own = [].concat(o.on || []), written = m.starts.filter((s) => !s.off).map((s) => ({ id: s.obj.id || m.name, on: s.obj.on, label: s.obj.label }));
    const buttons = written.length ? written : ((outline && outline.starts) || []).map((s) => ({ id: s.id || m.name, on: s.on, label: s.label }));
    const auto = startOf(m, o, V.events), start = buttons.find((b) => b.id === o.start) || (buttons.length === 1 ? buttons[0] : undefined);
    hint = "It does what one of this workflow’s buttons does, without anyone pressing it. What someone outside the organization causes, and what comes from a fork, asks you first. A session of this workflow never starts it again.";
    fields = [html`<${Select} label="Does what this button does" k="start" value=${o.start} values=${buttons.map((b) => b.id)} words=${Object.fromEntries(buttons.map((b) => [b.id, `${b.label} (${b.on === "pr" ? "pull request" : b.on})`]))} none=${auto && !o.start ? `The only one that fits: ${auto.obj.label}` : "The only one that fits"} onSet=${(v) => set("start", v)} />`,
      html`<${Events} vocab=${V} own=${own} start=${start} onSet=${(v) => set("on", v)} />`,
      html`<${Words} label="Only in these repositories" k="repos" value=${o.repos} onSet=${(v) => set("repos", v)} help="Names with commas between. Empty: every repository." />`,
      html`<${Words} label="Only with one of these labels" k="labels" value=${o.labels} onSet=${(v) => set("labels", v)} help="Names with commas between. Empty: with any or none." />`, note()];
  } else if (f.kind === "start") {
    title = "Button"; path = `start.${f.i + 1}`;
    const at = outline && outline.starts[live(m.starts)];
    const preview = receivesPreview(o.on, o.prompt || m.launch.prompt);
    if (at) hint = `${at.persona ? `${at.persona} · ` : ""}${at.writes && at.writes.length ? `can write on the item: ${at.writes.join(", ")}` : "writes nothing on the item"}${at.path && at.path.length ? ` · starts in ${at.path.join(" › ")}` : ""}`;
    fields = [select("When it is offered on", "on", V.start_on), text("Button label", "label"), text("Id", "id", { commit: true }), area("Summary", "summary", 3), area("Most it may do", "ceiling", 3),
      select("State it starts in", "state", liveStates(m).filter((s) => !childrenOf(m, s.id).length).map((s) => s.id), `The first state (${m.initial})`), bool("Leads the work", "lead"),
      select("When the work is already held", "when_held", V.when_held, "Not set", { beside: "runs beside it", ask: "asks the owner", hide: "hidden" }),
      html`<${Checks} label="Models the brief may choose" k="models" values=${MODELS} own=${o.models || []} onSet=${(v) => set("models", v)} />`,
      html`<${Checks} label="Efforts" k="efforts" values=${EFFORTS} own=${o.efforts || []} onSet=${(v) => set("efforts", v)} />`,
      html`<${Num} label="Order" k="order" value=${o.order} onSet=${(v) => set("order", v)} />`, text("Verb", "verb", { commit: true }),
      select("Offered only when", "when", ["failing", "not-failing"], "Always"), select("Needs", "needs", ["review"], "Nothing"), bool("Asks for paths", "asks_paths"), bool("Asks you to describe", "asks_describe"),
      select("Asks a holding session to move to", "ask_move", states, "Nothing"), area("Prompt", "prompt", 12),
      html`<p class="ow-small ow-soft oe-wide">Editing a prompt grants nothing and needs no confirm; it is part of this workflow’s next version, in its diff and replay. It fills in only {repo}, {number} and {checkout}.</p>`,
      html`<${Receives}><p class="ow-small" style="white-space: pre-wrap">${preview.shown}</p>${preview.fields && html`<p class="ow-small ow-soft">Then the item’s details, as data and never as instructions: ${preview.fields.map(([k]) => k).join(", ")}.</p>`}<//>`, note()];
  } else if (f.kind === "state") {
    title = "State"; path = `state.${f.id}`;
    const kids = childrenOf(m, f.id).map((s) => s.id);
    fields = [html`<${Text} label="Id" k="id" value=${f.id} commit onSet=${(v) => { if (v.trim() !== f.id) ctx.rename(v.trim()); }} help="Renaming takes every exit, start and requirement that names it along." />`,
      select("Inside", "parent", states.filter((n) => n !== f.id), "Nothing"), kids.length > 0 && select("Starts in", "initial", kids),
      html`<${Checks} label="Personas" k="personas" values=${V.personas.map((p) => p.id)} own=${o.personas || []} fold onSet=${(v) => set("personas", v)} />`,
      select("Context on entry", "context", V.contexts, "Not set (keep)"), (o.context === "compact" || o.focus) && area("Keeps when compacting", "focus", 2),
      area("Instructions on entry", "instructions", 10), bool("Final: the work ends here", "final"), note()];
  } else if (f.kind === "grant") {
    title = "Grant"; path = `state.${f.state}.grant`;
    const s = m.byId.get(f.state), from = { tools: {}, hub_tools: {}, github: {}, asks_first: {} };
    for (const p of ancestorsOf(m, f.state).slice(1)) for (const k of Object.keys(from)) for (const v of ((m.byId.get(p).grant || { obj: {} }).obj[k] || [])) if (!from[k][v]) from[k][v] = p;
    hint = s.obj.parent ? `What ${f.state} adds to what it gets from ${s.obj.parent}. Ticked and locked: inherited.` : `What a session may do in ${f.state}.`;
    const c = (label, k, values) => html`<${Checks} label=${label} k=${k} values=${values} own=${o[k] || []} inherited=${from[k]} sensitive=${V.sensitive} filter=${filter} fold onSet=${(v) => set(k, v)} />`;
    fields = [html`<input class="oe-input oe-filter" type="search" aria-label="Filter what may be granted" placeholder="Filter" value=${filter} onInput=${(e) => setFilter(e.target.value)} />`,
      c("Tools", "tools", V.tools), c("Hub tools", "hub_tools", V.hub_tools), c("GitHub", "github", V.github), c("Asks you first", "asks_first", V.hub_tools),
      html`<${Select} label="Checkout" k="checkout" value=${o.checkout === undefined ? "" : String(o.checkout)} values=${["false", ...V.checkouts]} none="Not set" words=${{ false: "none" }} onSet=${(v) => set("checkout", v === "false" ? false : v)} />`,
      select("Access", "access", V.access, "Not set"), select("Permission mode", "permission_mode", V.permission_modes, "Not set"),
      html`<${Bool} label="All repositories" k="all_repos" value=${o.all_repos} onSet=${(v) => set("all_repos", v)} />`, !f.missing && !f.inline && note()];
  } else if (f.kind === "ses") {
    title = "Run a workflow"; path = `state.${f.state}.manages.${f.i + 1}`;
    const made = shown && shown.manages[live(m.byId.get(f.state).manages)];
    fields = [html`<${Text} label="Name" k="name" value=${o.name} commit onSet=${(v) => { if (v.trim() !== o.name) ctx.rename(v.trim()); }} />`,
      select("Workflow it runs", "workflow", V.workflows.filter((w) => w !== m.name), "None"),
      select("Who carries it out", "persona", [...new Set([...((V.runs || {})[o.workflow] || []), ...V.personas.map((p) => p.id)])], o.workflow && V.runs[o.workflow] ? `Its usual one: ${V.runs[o.workflow][0]}` : undefined), select("On a pull request, instead", "on_pr", V.workflows, "The same"),
      select("Starts", "start", V.starts, "Not set (auto)"), area("When the judge should start it", "when", 3), html`<${Num} label="At most at once" k="max" value=${o.max} onSet=${(v) => set("max", v)} />`,
      select("Next round", "reuse", V.reuses, "Not set (resume)"), select("When the state is left", "on_exit", V.on_exit, "Not set (stop)"),
      html`<${Checks} label="Is handed" k="with" values=${V.with} own=${o.with || []} onSet=${(v) => set("with", v)} />`,
      html`<${Returns} name=${o.name} value=${o.returns} onSet=${(v) => set("returns", Object.keys(v).length ? v : undefined)} />`,
      area("Prompt", "prompt", 12), html`<p class="ow-small ow-soft oe-wide">It fills in {repo}, {number}, {owner}, {head}, {checks} and {checkout}, and hands back only with return_result.</p>`,
      made && made.receives && html`<${Receives}><p class="ow-small ow-soft">On an example item (GlassineOS/example#42), after its persona.</p><p class="ow-small" style="white-space: pre-wrap">${made.receives}</p><//>`, note()];
  } else {
    title = `Exit ${f.i + 1} of ${f.state}`; path = `state.${f.state}.exit.${f.i + 1}`;
    const made = shown && shown.exits[live(m.byId.get(f.state).exits)];
    hint = "Exits are tried in order. The first whose requirements all hold moves the work.";
    if (made && made.widens) hint += ` This one widens the grant (${Object.entries(made.adds).map(([k, v]) => `${k.replace("_", " ")} ${v.join(", ")}`).join("; ")}): a session moving here waits for your confirm the first time.`;
    fields = [select("Goes to", "to", states), select("Decided by", "decided_by", V.deciders, null, { judge: "judge: a question", facts: "facts", counter: "counter", hand: "hand only" }),
      select("Moves", "move", V.moves, "Not set (auto)"), select("On coming back", "enter", V.enters, "Not set (first)"), select("Approved by", "approve", V.approvers, "Not set (nobody)"),
      area("The judge decides", "when", 3), html`<${Requires} model=${m} vocab=${V} reqs=${o.requires || []} facts=${facts} onSet=${(v) => set("requires", v)} />`,
      html`<${Checks} label="Looked at on" k="on" values=${V.signals} own=${o.on || []} fold onSet=${(v) => set("on", v)} />`, note()];
  }

  const raw = ctx.raw && ctx.raw.id === id ? ctx.raw : null;
  const source = f && !raw ? rowSource(m, id) : "";
  const last = f && f.kind === "exit" && !raw ? ctx.last : null;
  return html`<div class="oe-form" role="region" aria-label=${`Settings of ${title.toLowerCase()}`}>
    <div class="oe-formhead"><h2>${title}</h2><code>${path}</code></div>
    ${hint && html`<p class="ow-small ow-soft">${hint}</p>`}
    ${f && f.off ? html`<p class="ow-small">Disabled: the hub doesn’t read it. Enable it from its menu to change it.</p><pre class="oe-off">${ctx.model.text.slice(f.span.start, f.span.end)}</pre>`
      : raw ? html`<label class="oe-field">This row, as TOML<textarea class="oe-input oe-code" rows="18" spellcheck="false" value=${raw.text} onInput=${(e) => ctx.setRaw({ id, text: e.target.value, error: "" })}></textarea></label>
      ${raw.error && html`<p class="fr-err" role="alert">${raw.error}</p>`}<div class="oe-pair"><button class="ow-btn" type="button" data-main="true" onClick=${ctx.applyRaw}>Apply</button><button class="ow-btn" type="button" onClick=${() => ctx.setRaw(null)}>Back to the form</button></div>`
        : html`<div class="oe-fields">${fields}</div>`}
    ${source && !f.off && html`<details class="ow-tools oe-rowtoml"><summary>This row as TOML</summary><pre>${source}</pre><button class="oe-link" type="button" onClick=${ctx.editRaw}>Edit as TOML</button></details>`}
    ${last && html`<div class="oe-last"><h3>Last time</h3><p>${last.head}</p>${last.checks.map((c) => html`<p><${Light} v=${c.holds} words=${["held", "didn’t", "not known"]} /><code class="oe-raw">${c.requires}</code></p>`)}<button class="oe-link" type="button" onClick=${last.go}>See the run</button></div>`}
  </div>`;
}
