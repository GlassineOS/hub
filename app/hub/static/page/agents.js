// SPDX-License-Identifier: GPL-2.0-or-later
// The agents (spec 014): who they are, what each runs on and why, and who it is on GitHub. Drawn as the board OrgAgents.
// What a session starts with is hubd's answer (agents[].runs), never worked out here. GitHub's App form is posted from this
// page, as GitHub's manifest flow wants, and its code goes straight back to hubd.
import { html, useState, useEffect } from "../vendor/preact-htm.js";
import { api, post, hash, useLoad, useAct, STEWARD } from "../app.js";
import { Face } from "./frame.js";

export const LEVELS = [["deep", "Deep", "Architecture, security and the Steward"], ["standard", "Standard", "Building, reviewing, most workflows"], ["light", "Light", "Quick looks and summaries"]];
const FAMILIES = [["organise", "Keep the work in order"], ["build", "Build and fix"], ["review", "Review"], ["investigate", "Investigate"], ["write", "Write"]];
const HARNESS = { pi: "pi", claude: "Claude Code" };
const HELPER = { planner: "Writes the briefing before a session starts", drafter: "Drafts issues and goals from your words" };
const CAN = { contents: "code", metadata: "repository details", issues: "issues", pull_requests: "pull requests", actions: "workflow runs", administration: "repository settings", organization_projects: "project boards" };
const NEW = { name: "", harness: "pi", model: "", effort: "medium", level: "standard" };
export const shortModel = (m) => String(m || "").split("/").pop();
export const runWords = (p) => (p ? `${shortModel(p.model)}, ${p.effort} effort, in ${HARNESS[p.harness] || p.harness}` : "");

// The saved settings after one of them was changed or renamed: whatever names it follows, and a level keeps it only if it is still for that level.
export function profileEdited(profiles, personas, levels, was, next) {
  const renamed = (table) => Object.fromEntries(Object.entries(table).map(([k, v]) => [k, v === was ? next.name : v]));
  return { profiles: profiles.map((p) => (p.name === was ? next : p)), personas: renamed(personas),
    levels: Object.fromEntries(Object.entries(renamed(levels)).filter(([level, v]) => v !== next.name || level === next.level)) };
}
const without = (table, name) => Object.fromEntries(Object.entries(table).filter(([, v]) => v !== name));
const pick = (table, key, name) => Object.fromEntries([...Object.entries(table).filter(([k]) => k !== key), ...(name ? [[key, name]] : [])]);

// An agent's model in a few words: its own choice where that applies to anything, else what its work takes.
export function modelLine(runs, own) {
  const uses = runs.filter((r) => r.from === "agent").length, kinds = [...new Set(runs.map(runWords))];
  if (own && (uses || !runs.length)) return { words: own, why: uses < runs.length ? `its own choice, for ${uses} of ${runs.length} workflows` : "its own choice", own: true };
  if (!runs.length) return { words: "The usual choice", why: "", own: false };
  if (kinds.length > 1) return { words: "Depends on the work", why: `${kinds.length} models`, own: false };
  return { words: shortModel(runs[0].model), why: runs[0].from === "level" ? "the usual choice" : "the workflow’s own", own: false };
}
export const runWhy = (r) => (r.passed ? `${r.passed}` : r.from === "agent" ? "its own choice" : r.from === "level" ? `the choice for ${r.level} work` : "the workflow’s own");

// GitHub's manifest flow: a plain form post to the URL hubd gave, never anywhere but github.com.
export function submitManifest(url, manifest) {
  if (!String(url).startsWith("https://github.com/")) throw new Error("the manifest doesn't go to GitHub");
  const form = document.createElement("form");
  form.method = "post";
  form.action = url;
  const field = document.createElement("input");
  field.type = "hidden";
  field.name = "manifest";
  field.value = JSON.stringify(manifest);
  form.append(field);
  document.body.append(form);
  form.submit();
}

const Chev = () => html`<i class="ag-chev" aria-hidden="true"></i>`;
function Pick({ label, value, options, none, busy, onChange, hidden }) {
  const select = html`<select class="ag-select" aria-label=${hidden ? label : null} value=${value || ""} disabled=${busy} onChange=${(e) => onChange(e.target.value)}>
    ${none !== undefined && html`<option value="">${none}</option>`}${options.map((o) => { const [v, l] = Array.isArray(o) ? o : [o, o]; return html`<option key=${v} value=${v} selected=${v === value}>${l}</option>`; })}</select>`;
  return hidden ? select : html`<label class="ag-field">${label}${select}</label>`;
}

// One saved setting's form, under its bar; without `was` it adds one.
function ProfileForm({ data, plain, was, used, save, act, onDone }) {
  const old = plain.find((p) => p.name === was);
  const [form, setForm] = useState(old || NEW);
  const from = data.harnesses[form.harness] || { models: [], efforts: [] };
  // a setting whose model isn't listed any more can still be changed: its own model is offered too
  const models = !form.model || from.models.includes(form.model) ? from.models : [...from.models, form.model];
  const taken = plain.some((p) => p.name === form.name.trim() && p.name !== was);
  const set = (k) => (v) => setForm({ ...form, [k]: v, ...(k === "harness" ? { model: "" } : {}) });
  const submit = async (e) => {
    e.preventDefault();
    const next = { ...form, name: form.name.trim() };
    if (await save(old ? profileEdited(plain, data.personas, data.levels, was, next) : { profiles: [...plain, next] }, `Saved ${next.name}.`)) onDone();
  };
  const remove = async () => {
    if (await save({ profiles: plain.filter((p) => p.name !== was), personas: without(data.personas, was), levels: without(data.levels, was) }, `Removed ${was}.`)) onDone();
  };
  return html`<form class="ag-form" onSubmit=${submit}>
    <label class="ag-field">Name<input class="ag-input" required value=${form.name} onInput=${(e) => set("name")(e.target.value)} /></label>
    <${Pick} label="Runs in" value=${form.harness} options=${Object.keys(data.harnesses).map((h) => [h, HARNESS[h] || h])} onChange=${set("harness")} />
    <${Pick} label="Model" value=${form.model} none="Choose a model" options=${models.map((m) => [m, m])} onChange=${set("model")} />
    <${Pick} label="Effort" value=${form.effort} options=${from.efforts} onChange=${set("effort")} />
    <${Pick} label="For work that is" value=${form.level} options=${LEVELS.map(([v, l]) => [v, l])} onChange=${set("level")} />
    ${from.why && html`<p class="ow-small">${HARNESS[form.harness]}: ${from.why}.</p>`}
    ${taken && html`<p class="ag-error" role="alert">Another one has this name.</p>`}
    <div class="ag-acts"><button class="ow-btn" data-main="true" type="submit" disabled=${act.busy || taken || !form.name.trim() || !form.model}>${old ? "Save" : "Add it"}</button>
      ${old && html`<button class="ow-btn" data-plain="true" type="button" disabled=${act.busy} onClick=${remove}>Remove</button>
        <span class="ow-small ow-soft">${used.length ? `Used by ${used.join(", ")}. Without it they take the next choice.` : "Nothing uses it."}</span>`}</div></form>`;
}

function OnGitHub({ row, create }) {
  const [replacing, setReplacing] = useState(false);
  if (!row) return html`<p>The hub couldn’t read its GitHub App.</p>`;
  const can = Object.entries(row.permissions || {}).sort(([, a], [, b]) => (a === b ? 0 : a === "write" ? -1 : 1));
  return html`<p>${row.app ? `It posts as its own App, ${row.slug}, so its work shows it came from an agent.${row.installed === true ? " It’s installed in the organization." : " Whether it’s installed isn’t checked here."}`
      : "It has no App of its own: what it writes there goes out under your name, and its sessions get your login’s token, which isn’t limited to their repositories."}</p>
    <div class="ag-acts">${!row.app && html`<button class="ow-btn" disabled=${create.busy} onClick=${() => create.start(row.persona, false)}>Create its GitHub App</button>`}
      ${row.app && row.install_url && html`<a class="ow-btn" data-plain="true" href=${row.install_url} target="_blank" rel="noopener noreferrer">Install or change its repositories</a>`}
      ${row.app && html`<button class="ow-btn" data-plain="true" aria-expanded=${replacing ? "true" : "false"} onClick=${() => setReplacing(!replacing)}>Replace the App</button>`}</div>
    ${replacing && html`<p class="ow-small">A new App takes over from ${row.slug} once GitHub creates it. The old one stays on GitHub until you delete it there, and its name is taken: choose another in GitHub’s form.</p>
      <div class="ag-acts"><button class="ow-btn" data-main="true" disabled=${create.busy} onClick=${() => create.start(row.persona, true)}>Create a new App on GitHub</button></div>`}
    ${create.error && html`<p class="ag-error" role="alert">${create.error}</p>`}
    ${can.length > 0 && html`<p class="ow-small ow-soft">What its workflows need there:</p>
      <ul class="ag-can">${can.map(([k, v]) => html`<li key=${k} data-write=${v === "write" ? "true" : "false"}>${v === "write" ? "Changes" : "Reads"} ${CAN[k] || k}</li>`)}</ul>`}`;
}

// The Claude model the Steward takes when no setting applies to it. It keeps its conversation, so a change waits for its next start.
function StewardClaude() {
  const { data, reload } = useLoad(() => post("agents/steward"), []);
  const act = useAct(reload);
  if (!data) return null;
  return html`<${Pick} label="On Claude Code without a setting" value=${data.model} options=${data.models} busy=${act.busy} onChange=${(model) => act.run(() => post("agents/steward", { model }))} />
    <p class="ow-small ow-soft">A change takes effect the next time the Steward starts or resumes.</p>${act.error && html`<p class="ag-error" role="alert">${act.error}</p>`}`;
}

function Agent({ a, data, plain, app, open, onToggle, save, act, create }) {
  const own = data.personas[a.id], line = modelLine(a.runs, own);
  const titles = [...new Set(a.runs.map((r) => r.title))];
  const missed = own ? a.runs.filter((r) => r.from !== "agent").length : 0;
  return html`<article class="ag-item" data-open=${open ? "true" : "false"}>
    <button class="ag-bar" aria-expanded=${open ? "true" : "false"} onClick=${onToggle}><${Face} node=${{ persona: a, live: null }} live=${false} />
      <span><b>${a.name}</b><small>${titles.slice(0, 3).join(", ")}${titles.length > 3 ? ` and ${titles.length - 3} more` : ""}</small></span>
      <span class="ag-on"><span class=${line.own ? "ag-own" : ""}>${line.words}</span><small>${line.why}</small></span>
      <span class="ag-git"><span class=${app && app.app ? "ag-as" : "ow-soft"}>${app ? (app.app ? app.slug : "Posts as you") : ""}</span></span><${Chev} /></button>
    ${open && html`<div class="ag-open">
      <section><h3>Runs on</h3>
        <${Pick} label="For everything it does, unless you choose another when you start work" value=${own} none="The usual choice for each kind of work" busy=${act.busy}
          options=${plain.map((p) => [p.name, `${p.name}: ${runWords(p)}`])} onChange=${(name) => save({ personas: pick(data.personas, a.id, name) }, `Saved for the ${a.name}.`)} />
        ${missed > 0 && html`<p class="ow-small">It doesn’t fit ${missed} of its ${a.runs.length} workflows, which take their usual choice.</p>`}
        ${a.id === STEWARD && html`<${StewardClaude} />`}</section>
      <section><h3>On GitHub</h3><${OnGitHub} row=${app} create=${create} /></section>
      <section class="ag-wide"><h3>Carries out</h3><ul class="ag-runs">${a.runs.map((r) => html`<li key=${r.action}><a href=${hash(`workflows/${encodeURIComponent(r.workflow)}`)}>${r.title}</a>
        <span>${runWords(r)}<br /><small>${runWhy(r)}</small></span></li>`)}${!a.runs.length && html`<li>No workflow names it.</li>`}</ul></section>
      <section class="ag-wide"><h3>What it is told about itself</h3><pre class="ag-text" tabindex="0">${a.text}</pre>
        <p class="ow-small ow-soft">Part of the hub’s own files. A workflow adds what to do in each step.</p></section></div>`}</article>`;
}

const converted = new Set(); // GitHub's code goes to hubd once, even if the page draws again
export function AgentsPage({ query }) {
  const { data, error, reload } = useLoad(() => post("agents/profiles"), []);
  const apps = useLoad(() => api("apps"), []);
  const [find, setFind] = useState("");
  const [open, setOpen] = useState(query.agent || "");
  const [list, setList] = useState(false);
  const [profile, setProfile] = useState("");
  const [told, setTold] = useState(null);
  const [made, setMade] = useState(null);
  const act = useAct(reload), finish = useAct(() => apps.reload()), making = useAct();
  useEffect(() => { // GitHub sends you back here with a code, once its App exists
    const { code, state } = query;
    if (!code && !state) return;
    history.replaceState(null, "", hash("agents")); // the code works once, but it shouldn't stay in the address or the history
    if (!code || !state || converted.has(state)) return;
    converted.add(state);
    finish.run(async () => { const m = await post("apps/convert", { code, state }); setMade(m); setOpen(m.persona); });
  }, []);
  const create = { busy: making.busy, error: making.error, start: (persona, replace) => making.run(async () => {
    const reply = await post("apps/manifest", { persona, replace });
    submitManifest(reply.url, reply.manifest);
  }) };
  if (!data) return html`<div class="ow"><main class="ow-main"><h1>Agents</h1><p role="status">${error || "Loading…"}</p></main></div>`;
  const plain = data.profiles.map(({ unavailable, ...p }) => p);
  const save = async (change, words) => {
    const ok = await act.run(() => post("agents/profiles", { settings: { profiles: plain, personas: data.personas, levels: data.levels, ...change } }));
    setTold(ok ? words : null);
    return ok;
  };
  const rows = Object.fromEntries(((apps.data && apps.data.apps) || []).filter((r) => r.persona).map((r) => [r.persona, r]));
  const broken = ((apps.data && apps.data.apps) || []).find((r) => r.error);
  const q = find.trim().toLowerCase();
  const shown = data.agents.filter((a) => !q || [a.name, ...a.runs.map((r) => r.title)].join(" ").toLowerCase().includes(q));
  const have = data.agents.filter((a) => rows[a.id] && rows[a.id].app).length;
  const helpers = data.personas_known.filter((p) => HELPER[p.id]);
  const names = Object.fromEntries(data.personas_known.map((p) => [p.id, p.name]));
  const usedBy = (n) => [...LEVELS.filter(([l]) => data.levels[l] === n).map(([l]) => `${l} work`), ...Object.entries(data.personas).filter(([, v]) => v === n).map(([k]) => `the ${names[k] || k}`)];
  const by = (n) => plain.find((p) => p.name === n);
  const toggle = (id) => setProfile(profile === id ? "" : id);
  const saved = (p) => { const is = profile === (p ? p.name : "+"), used = p ? usedBy(p.name) : [];
    return html`<div class="ag-item" key=${p ? p.name : "+"} data-open=${is ? "true" : "false"}>
      <button class="ag-bar" data-plain="true" aria-expanded=${is ? "true" : "false"} onClick=${() => toggle(p ? p.name : "+")}><span><b>${p ? p.name : "Add a model setting"}</b><small>${p ? (used.length ? `for ${used.join(", ")}` : "not used") : "A model, how hard it thinks, and for which work"}</small></span>
        <span class="ag-on">${runWords(p)}${p && p.unavailable && html`<small class="ag-error">Can’t be used now: ${p.unavailable}</small>`}</span><${Chev} /></button>
      ${is && html`<${ProfileForm} data=${data} plain=${plain} was=${p && p.name} used=${used} save=${save} act=${act} onDone=${() => setProfile("")} />`}</div>`; };
  return html`<div class="ow"><main class="ow-main">
    <div class="ow-head"><div><h1>Agents</h1><p class="ow-soft">${data.agents.length} agents carry out the workflows.${apps.data ? ` ${have} ${have === 1 ? "posts" : "post"} on GitHub under ${have === 1 ? "its" : "their"} own name${have < data.agents.length ? ", the others under yours" : ""}.` : ""}</p></div>
      <input class="ow-find" type="search" aria-label="Find an agent or a workflow it carries out" placeholder="Find" value=${find} onInput=${(e) => setFind(e.target.value)} /></div>
    ${query.failed && html`<p class="ag-told" data-bad="true" role="status">GitHub’s answer didn’t carry a code and a state, so no App was created here. Start again from the agent below.</p>`}
    ${finish.busy && html`<p role="status">Finishing the App with GitHub…</p>`}
    ${made && html`<div class="ag-told" role="status"><p><b>Created ${made.slug}</b> for the ${names[made.persona] || made.persona}${made.replaced ? ", in place of its earlier App" : ""}. Next, install it in the organization: GitHub asks which repositories it gets.</p>
      <div class="ag-acts"><a class="ow-btn" data-main="true" href=${made.install_url} target="_blank" rel="noopener noreferrer">Install it</a></div></div>`}
    ${told && html`<p class="ag-told" role="status">${told}</p>`}
    ${[act.error, finish.error, apps.error, broken && broken.error].filter(Boolean).map((e) => html`<p class="ag-told" data-bad="true" role="alert">${e}</p>`)}
    ${!q && html`<section class="ow-group ag-models"><h2>What they run on</h2>
      <div class="ag-levels">${LEVELS.map(([id, name, hint]) => html`<div class="ag-level" key=${id}><b>${name} work</b><p>${hint}</p>
          <${Pick} hidden label=${`What ${id} work runs on`} value=${data.levels[id]} none="What the workflow says" busy=${act.busy} options=${plain.filter((p) => p.level === id).map((p) => p.name)}
            onChange=${(n) => save({ levels: pick(data.levels, id, n) }, `Saved for ${id} work.`)} />
          <p>${by(data.levels[id]) ? runWords(by(data.levels[id])) : "Each workflow names its own Claude model."}</p></div>`)}
        ${helpers.map((h) => html`<div class="ag-level" key=${h.id}><b>${h.name}</b><p>${HELPER[h.id]}</p>
          <${Pick} hidden label=${`What the ${h.name} runs on`} value=${data.personas[h.id]} none="The usual one" busy=${act.busy} options=${plain.map((p) => p.name)}
            onChange=${(n) => save({ personas: pick(data.personas, h.id, n) }, `Saved for the ${h.name}.`)} />
          <p>${by(data.personas[h.id]) ? runWords(by(data.personas[h.id])) : "A small Claude model."}</p></div>`)}</div>
      <div class="ag-item"><button class="ag-bar" data-plain="true" aria-expanded=${list ? "true" : "false"} onClick=${() => { setList(!list); setProfile(""); }}><span><b>Model settings</b></span>
        <span class="ag-on"><small>${plain.length ? plain.map((p) => p.name).join(", ") : "None yet: every session runs on Claude Code as its workflow says"}</small></span><${Chev} /></button></div>
      ${list && html`<div class="ag-list">${data.profiles.map(saved)}${saved(null)}</div>`}
      <p class="ag-foot ow-small ow-soft">A change applies to sessions started from now on. A choice you make when you start work comes first, then the agent’s own, then the one for the kind of work.</p></section>`}
    ${FAMILIES.map(([id, name]) => { const of = shown.filter((a) => a.family === id).sort((x, y) => (y.id === STEWARD) - (x.id === STEWARD));
      return of.length > 0 && html`<section key=${id} class="ow-group ag-group" data-fam=${id}><h2>${name}</h2>${of.map((a) => html`<${Agent} key=${a.id} a=${a} data=${data} plain=${plain} app=${rows[a.id]}
        open=${open === a.id} onToggle=${() => setOpen(open === a.id ? "" : a.id)} save=${save} act=${act} create=${create} />`)}</section>`; })}
    ${!shown.length && html`<p>No agent matches. <button class="ow-back" onClick=${() => setFind("")}>Show all agents</button></p>`}
  </main></div>`;
}
