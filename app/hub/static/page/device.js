// SPDX-License-Identifier: GPL-2.0-or-later
// Devices (spec 014 FR-011): what each last said, what you allow with it, and for how long. The hub runs no test itself: a session
// takes the device's lock, and hubd lets it do only what you allowed.
import { html, useState } from "../vendor/preact-htm.js";
import { count, post, useAct, useLoad, api, ScreenDialog, BreakDialog, askWhy, needsYou } from "../app.js";
import { sessionHref } from "./frame.js";

// hubd's names for what needs your word, and what each means for the device on your desk.
export const ACTIONS = [["reboot", "Restart it", "Everything open on it closes"], ["suspend", "Put it to sleep", "It may need its button to wake"], ["close-apps", "Close apps", "What isn't saved there is lost"],
  ["load-test", "Load it heavily", "It gets slow and warm for a while"], ["eye-test", "Ask you to look", "You say what you see on its screen"]];
export const LENGTHS = [["runs", 1, "One run"], ["runs", 5, "Five runs"], ["hours", 1, "An hour"], ["hours", 4, "Four hours"]];

// Another length than the four: a whole number of runs or hours, or null while it isn't one. hubd has the limits.
export function ownLength(unit, amount) {
  const n = Number(amount);
  return Number.isInteger(n) && n > 0 ? [unit, n, `${n} ${n === 1 ? unit.slice(0, -1) : unit}`] : null;
}

// What is kept as your words when you write none: what you pressed, as a sentence.
export function lendWords(actions, more, length, device, session) {
  const names = [...ACTIONS.filter(([id]) => actions.includes(id)).map(([, label]) => label.toLowerCase()), ...more];
  return `${session === "any" ? "Any session" : session} may use ${device === "any" ? "any device" : device} for ${length[2].toLowerCase()}: ${names.join(", ")}.`;
}

function Lend({ devices, sessions, reload }) {
  const [actions, setActions] = useState([]);
  const [more, setMore] = useState("");
  const [length, setLength] = useState(LENGTHS[0]);
  const [own, setOwn] = useState(null); // {unit, amount}: another length, as typed
  const [device, setDevice] = useState(devices.length === 1 ? devices[0] : "any");
  const [session, setSession] = useState("any");
  const [words, setWords] = useState("");
  const [note, setNote] = useState("");
  const act = useAct(reload);
  const others = more.split(",").map((a) => a.trim()).filter(Boolean), all = [...actions, ...others];
  const span = own ? ownLength(own.unit, own.amount) : length;
  const said = words.trim() || lendWords(actions, others, span || length, device, session);
  const send = () => act.run(async () => {
    await post("decisions", { kind: "go", words: said, scope: { actions: all, session, device }, ends: { [span[0]]: span[1] } });
    setNote(`Allowed. ${said}`); setActions([]); setMore(""); setWords("");
  });
  return html`<section aria-labelledby="lend-h"><h2 id="lend-h">Lend it</h2>
    <p class="ow-soft">Looking at a device and copying files needs no permission. These do:</p>
    <div class="dv-acts" role="group" aria-label="What may be done">${ACTIONS.map(([id, label, what]) => html`<label key=${id} class="dv-act"><input type="checkbox" checked=${actions.includes(id)} onChange=${() => { setNote(""); setActions(actions.includes(id) ? actions.filter((a) => a !== id) : [...actions, id]); }} /><span><b>${label}</b><span>${what}</span></span></label>`)}</div>
    <div class="dv-row" role="radiogroup" aria-label="For how long">${LENGTHS.map((l) => html`<label key=${l[2]} class="dv-pick"><input type="radio" name="dv-length" checked=${!own && length === l} onChange=${() => { setOwn(null); setLength(l); }} />${l[2]}</label>`)}
      <label class="dv-pick"><input type="radio" name="dv-length" checked=${!!own} onChange=${() => setOwn({ unit: "runs", amount: "10" })} />Another length</label>
      ${own && html`<input type="number" min="1" class="dv-many" aria-label="How many" value=${own.amount} onInput=${(e) => setOwn({ ...own, amount: e.target.value })} /><select aria-label="Runs or hours" value=${own.unit} onChange=${(e) => setOwn({ ...own, unit: e.target.value })}><option value="runs">runs</option><option value="hours">hours</option></select>`}</div>
    <div class="dv-row"><label>Device <select value=${device} onChange=${(e) => setDevice(e.target.value)}><option value="any">Any device</option>${devices.map((d) => html`<option value=${d}>${d}</option>`)}</select></label>
      <label>To <select value=${session} onChange=${(e) => setSession(e.target.value)}><option value="any">Any session</option>${sessions.map((s) => html`<option value=${s.name}>${s.name}</option>`)}</select></label></div>
    <details class="ow-tools"><summary>Another action, or your own words</summary>
      <label class="dv-field">Other actions, with commas between them<input class="ow-mono" value=${more} onInput=${(e) => setMore(e.target.value)} /></label>
      <label class="dv-field">What you allow, in your words<textarea rows="2" value=${words} placeholder=${lendWords(actions, others, span || length, device, session)} onInput=${(e) => setWords(e.target.value)}></textarea></label></details>
    ${act.error && html`<p class="fr-err" role="alert">${act.error}</p>`}
    <div class="ow-acts"><button class="ow-btn" data-main="true" disabled=${act.busy || !all.length || !span} onClick=${send}>Lend it</button><p role="status" class="ow-small ow-soft">${note || (all.length ? said : "Choose what may be done.")}</p></div></section>`;
}

function Device({ d, reload }) {
  const [screen, setScreen] = useState(false);
  const [breaking, setBreaking] = useState(false);
  const [note, setNote] = useState("");
  const act = useAct(reload);
  const why = askWhy(d), id = `dv-why-${d.device}`;
  return html`<section aria-labelledby=${`dv-${d.device}`}><h2 id=${`dv-${d.device}`}>${d.device}</h2>
    <ul class="ow-facts">${d.lines.map((l) => html`<li>${l}.</li>`)}
      ${d.holder && html`<li>Held by <a href=${sessionHref(d.holder.session)}>${d.holder.session}</a>${d.holder.ended ? ", which has ended" : ""}.</li>`}</ul>
    <div class="ow-acts"><button class="ow-btn" disabled=${act.busy || !!why} aria-describedby=${why ? id : null} onClick=${() => act.run(async () => { setNote(""); const r = await post("device/refresh", { device: d.device }); setNote(r.words); })}>${act.busy ? "Asking…" : "Ask it now"}</button>
      <button class="ow-btn" disabled=${!!why} aria-describedby=${why ? id : null} onClick=${() => setScreen(true)}>Show its screen</button>
      ${d.holder && d.holder.ended && html`<button class="ow-btn" disabled=${!!why} aria-describedby=${why ? id : null} onClick=${() => setBreaking(true)}>Break its lock…</button>`}</div>
    <p role="status" class="ow-small ow-soft" id=${id}>${why || note}</p>
    ${act.error && html`<p class="fr-err" role="alert">${act.error}</p>`}
    ${screen && html`<div class="hub-old"><${ScreenDialog} device=${d.device} onClose=${() => setScreen(false)} /></div>`}
    ${breaking && html`<div class="hub-old"><${BreakDialog} device=${d.device} onDone=${reload} onClose=${() => setBreaking(false)} /></div>`}</section>`;
}

function Allowed({ g, reload }) {
  const act = useAct(reload);
  const left = g.detail.left || {};
  const until = left.runs !== undefined ? `${count(left.runs, "run")} left` : left.hours !== undefined ? `${left.hours} h left` : "";
  return html`<div class="ow-test"><div><h3>${g.detail.words || g.detail.says}</h3><p class="ow-soft">${[(g.detail.scope.actions || []).join(", "), until].filter(Boolean).join(" · ")}</p>${act.error && html`<p class="fr-err" role="alert">${act.error}</p>`}</div>
    <p class="ow-state"><button class="ow-btn" data-plain="true" disabled=${act.busy} onClick=${() => act.run(() => post(`decisions/${g.id}/end`, { why: "taken back on the Devices page" }))}>Take it back</button></p></div>`;
}

export function DevicePage({ asks, inter, reload }) {
  const { data, error, reload: again } = useLoad(() => api("device"), [], 15000);
  const act = useAct(reload);
  const holding = inter.holding, goes = inter.grants.filter((g) => g.detail.kind === "go");
  const named = ((data && data.devices) || []).filter((d) => d.device), wants = inter.items.filter((r) => r.status === "pending" && r.kind === "decision" && r.detail.kind === "go");
  return html`<div class="ow"><main class="ow-dmain dv"><div><h1>Devices</h1><p class="ow-soft">Sessions share a device by its lock: one at a time, and only with what you allow here.</p></div>
    ${error && html`<p class="fr-err" role="alert">The device reports can't be read: ${error}</p>`}
    ${wants.length > 0 && html`<p class="ow-held"><span>${count(wants.length, "session")} ${wants.length === 1 ? "waits" : "wait"} for a device.</span><button class="ow-back" onClick=${() => needsYou({ id: wants[0].id })}>Answer</button></p>`}
    ${named.map((d) => html`<${Device} key=${d.device} d=${d} reload=${again} />`)}
    ${data && !named.length && html`<section><h2>No device yet</h2><p>None has reported to this hub. A device shows up here once a session has taken its lock, or once it's in the workspace's device settings and has been asked.</p></section>`}
    ${data && html`<${Lend} devices=${named.map((d) => d.device)} sessions=${asks.sessions} reload=${reload} />`}
    <section><h2>Allowed now</h2>${goes.length ? goes.map((g) => html`<${Allowed} key=${g.id} g=${g} reload=${reload} />`) : html`<p class="ow-soft">Nothing. Sessions may look, and have to ask for the rest.</p>`}</section>
    ${holding && html`<section><h2>You have it in your hands?</h2><p>${holding.holding ? "Sessions keep off: nothing that needs your permission starts until you press Done." : "Say so, and what you allowed ends, apart from looking at the screen with you. A command that already runs isn't stopped."}</p>
      ${act.error && html`<p class="fr-err" role="alert">${act.error}</p>`}
      <div class="ow-acts"><button class="ow-btn" disabled=${act.busy} onClick=${() => act.run(() => post("device/holding", { holding: !holding.holding }))}>${holding.holding ? "Done, sessions may use it" : "I have the device"}</button></div></section>`}
  </main></div>`;
}
