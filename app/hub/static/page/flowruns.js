// SPDX-License-Identifier: GPL-2.0-or-later
// The same definition as TOML, and what past sessions did with it, step by step.
import { html, useState, useEffect, useRef } from "../vendor/preact-htm.js";
import { post, useAct, useLoad, replayWords, whenAgo } from "../app.js";
import { lineDiff } from "./flowtoml.js";
import { destKind, wordFor, plural } from "./flowdef.js";
import { Light } from "./flowforms.js";

const clock = (s) => new Date(s * 1000).toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
export const spanWords = (s) => (s < 60 ? `${Math.round(s)} s` : s < 5400 ? `${Math.round(s / 60)} min` : `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min`);

// A path through one past session: a step per stay in a state, with the exits as they were last tried there.
export function stepsOf(run) {
  const events = [...run.evaluations.map((e) => ({ ...e, kind: "e" })), ...run.moves.filter((m) => m.by === "hand" || m.by === "rollback").map((m) => ({ ...m, kind: "m" }))].sort((a, b) => a.at - b.at);
  const steps = [];
  const open = (state, at) => { steps.push({ state, at, exits: [], signal: "", to: null, by: "", exit: null }); return steps[steps.length - 1]; };
  for (const e of events) {
    const from = e.kind === "e" ? e.state : e.from;
    let step = steps[steps.length - 1];
    if (!step || step.state !== from || step.to) step = open(from, e.at);
    if (e.kind === "m") { Object.assign(step, { to: e.to, by: e.by === "hand" ? "you, by hand" : "a roll back", end: e.at }); open(e.to, e.at); continue; }
    if (e.exits.length || !step.signal) { step.exits = e.exits; step.signal = e.signal; step.blocked = e.blocked; step.failed = e.failed; }
    if (e.moved) {
      const x = e.exits.find((y) => y.holds && y.to === e.moved) || e.exits.find((y) => y.to === e.moved);
      Object.assign(step, { to: e.moved, by: x ? x.decided_by : "the hub", exit: x ? x.exit : null, end: e.at });
      open(e.moved, e.at);
    }
  }
  return steps;
}

export function Runs({ name, text, sessions, model, session, setSession }) {
  const id = session || (sessions[0] && sessions[0].session_id) || "";
  const got = useLoad(() => (id ? post(`hub-workflows/${encodeURIComponent(name)}/run`, { session: id }) : Promise.resolve(null)), [name, id]);
  const act = useAct();
  const [tried, setTried] = useState(null);
  const [shown, setShown] = useState(null);
  useEffect(() => { setTried(null); setShown(null); }, [id]);
  useEffect(() => { setTried(null); }, [text]);
  if (!sessions.length) return html`<div class="oe-runs"><p class="oe-runcard">No session has run this workflow yet, so there is nothing to look back on or to try the draft against.</p></div>`;
  const about = sessions.find((s) => s.session_id === id);
  const run = got.data;
  const steps = run ? stepsOf(run) : [];
  const words = replayWords(tried);
  return html`<div class="oe-runs">
    <div class="oe-runcard"><label class="oe-field">Run<select class="oe-select" value=${id} onChange=${(e) => setSession(e.target.value)}>${sessions.map((s) => html`<option value=${s.session_id} selected=${s.session_id === id}>${s.name} · ${whenAgo(s.last)}</option>`)}</select></label>
      ${about && html`<p class="ow-small ow-soft">${plural(about.evaluations, "check")} of its exits are kept.</p>`}
      <div><button class="ow-btn" type="button" disabled=${act.busy} onClick=${() => act.run(async () => setTried(await post(`hub-workflows/${encodeURIComponent(name)}/replay`, { text, session: id })))}>${act.busy ? "Trying…" : "Try this draft on this run"}</button></div>
      <p class="ow-small ow-soft">Exits decided by facts and counters are evaluated again on what the run’s log kept; a judge’s by the verdict it gave then. What the log didn’t keep can’t be told.</p>
      ${act.error && html`<p class="fr-err" role="alert">${act.error}</p>`}
      ${words && html`<div class="oe-tried" role="status"><b>${words.title}</b><p class="ow-small">${words.body}</p>
        ${words.rows.length > 0 && html`<ol>${words.rows.map((r) => html`<li><code>${whenAgo(r.at)}</code> ${r.text}${r.unsure ? " (after an earlier difference, so less certain)" : ""}</li>`)}</ol>`}
        ${tried.starts && tried.starts.length > 0 && html`<p class="ow-small">Starts that change: ${tried.starts.map((r) => `${r.label} (${r.kind}${r.fields.length ? `: ${r.fields.join(", ")}` : ""})`).join("; ")}. ${tried.starts_note}</p>`}</div>`}</div>
    <div class="oe-runcard">${got.error ? html`<p class="fr-err" role="alert">${got.error}</p>` : !run ? html`<p class="ow-soft">Loading…</p>` : !steps.length ? html`<p>Nothing was logged in this run.</p>` : html`<ol class="oe-path">
      ${steps.map((s, n) => { const on = shown === n, k = s.to && model ? destKind(model, s.state, s.to) : null, end = model && model.byId.get(s.state) && model.byId.get(s.state).obj.final;
        return html`<li key=${n}><button class="oe-step" type="button" aria-expanded=${on ? "true" : "false"} data-end=${end ? "true" : "false"} onClick=${() => setShown(on ? null : n)}><i class="of-dot" aria-hidden="true"></i><b>${s.state}</b><span>${clock(s.at)}${s.end ? ` · ${spanWords(s.end - s.at)}` : ""}</span><i class="oe-chev" aria-hidden="true"></i></button>
          ${on && html`<div class="oe-form" role="region" aria-label="The chosen step"><div class="oe-formhead"><h2>This step</h2><span class="ow-small ow-soft">${s.state}, ${clock(s.at)}</span></div>
            ${s.signal && html`<p><span class="ow-soft">Looked at on</span> <code class="oe-raw">${s.signal}</code></p>`}
            ${s.failed && html`<p>The judge didn’t answer, so nothing moved.</p>`}${s.blocked && html`<p>It waited: ${s.blocked}.</p>`}
            ${s.exits.length ? html`<h3>Exits, in the order tried</h3>${s.exits.map((x) => { const kind = model ? destKind(model, s.state, x.to) : "go"; return html`<div class="oe-ran" data-taken=${s.exit === x.exit ? "true" : "false"} data-dest=${kind}>
              <p><b>${x.exit + 1} <span class="oe-dest" data-dest=${kind}>→ ${x.to}</span></b><span class="oe-destword" data-dest=${kind}>${wordFor(x.to, kind)}</span><em>${s.exit === x.exit ? "taken" : x.holds ? "held" : "not taken"}</em></p>
              ${x.checks.map((c) => html`<p><${Light} v=${c.holds} words=${["held", "didn’t", "not known"]} /><code>${c.requires}</code></p>`)}</div>`; })}` : html`<p class="ow-small">No exit’s requirements were kept here.</p>`}</div>`}
          ${s.to && html`<p class="oe-taken">${s.exit !== null && s.exit !== undefined ? `exit ${s.exit + 1} ` : ""}<span class="oe-dest" data-dest=${k || "go"}>→ ${s.to}</span> <span class="oe-destword" data-dest=${k || "go"}>${k ? wordFor(s.to, k) : ""}</span> <span class="ow-soft">decided by ${s.by}</span></p>`}</li>`; })}</ol>`}</div></div>`;
}

// The whole text: what changed marked in front, the chosen row framed. Or the text itself, to type in.
export function TomlView({ name, base, text, span, broken, onText }) {
  const [edit, setEdit] = useState(broken);
  const box = useRef(null);
  useEffect(() => { const el = box.current && box.current.querySelector('[data-sel="true"]'); if (el) el.scrollIntoView({ block: "center" }); }, []);
  const rows = lineDiff(base, text);
  const from = span ? text.slice(0, span.start).split("\n").length : 0, to = span ? text.slice(0, span.end).split("\n").length - 1 : -1;
  let n = 0, multi = "";
  const lines = rows.map((r, i) => {
    if (r.m !== "-") n++;
    let kind = "", key = "", rest = r.text;
    if (multi) { if (r.text.includes(multi)) multi = ""; }
    else if (/^\s*#/.test(r.text)) kind = "comment";
    else if (/^\s*\[/.test(r.text) && !/^\s*\[\s*("|')/.test(r.text)) kind = "table";
    else { const m = /^(\s*[A-Za-z0-9_."-]+\s*=)(.*)$/.exec(r.text); if (m) { [, key, rest] = m; const q = /("""|''')/.exec(rest); if (q && rest.split(q[1]).length === 2) multi = q[1]; } }
    return html`<div class="oe-tl" key=${i} data-m=${r.m} data-kind=${kind} data-sel=${r.m !== "-" && n >= from && n <= to ? "true" : "false"}><span>${r.m}</span><span>${r.m === "-" ? "" : n}</span><span>${key && html`<i data-t="key">${key}</i>`}<i data-t=${key ? "str" : ""}>${rest}</i></span></div>`;
  });
  return html`<div class="fl-toml"><div class="oe-flowtools"><span class="ow-small ow-soft">${name}.toml is the definition itself; the rows read and write it.</span><span class="oe-grow"></span>
      <button class="oe-btn" type="button" aria-pressed=${edit ? "true" : "false"} onClick=${() => setEdit(!edit)} disabled=${broken && edit}>${edit ? "Show what changed" : "Edit the text"}</button></div>
    ${edit ? html`<textarea class="oe-input oe-code" aria-label=${`${name}.toml`} spellcheck="false" rows=${narrow() ? 20 : 34} value=${text} onInput=${(e) => onText(e.target.value)}></textarea>`
      : html`<div class="oe-toml" role="region" aria-label="The workflow as TOML" tabindex="0" ref=${box}>${lines}</div>`}</div>`;
}
const narrow = () => window.matchMedia("(max-width: 760px)").matches;
