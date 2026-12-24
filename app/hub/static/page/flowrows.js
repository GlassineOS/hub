// SPDX-License-Identifier: GPL-2.0-or-later
// The definition as rows: the workflow, the ways to start it, each state with its sessions and exits, in the order the
// text has them. A row's settings open right under it and close by the same bar.
import { html, useState, useEffect, useRef } from "../vendor/preact-htm.js";
import { liveStates, childrenOf, exitsOf, rowId, terms, say, holds, anyHolds, destKind, wordFor, stateKind, plural, spoken, onWords, unitWords, eventsWords, startOf, limitWords } from "./flowdef.js";
import { RowForm, Light } from "./flowforms.js";
import { OUT } from "./flowlist.js";

const ICONS = {
  wf: "M4 7h8M18 7h2M4 17h2M12 17h8M15 4.5a2.5 2.5 0 1 0 0 5a2.5 2.5 0 1 0 0-5M9 14.5a2.5 2.5 0 1 0 0 5a2.5 2.5 0 1 0 0-5",
  instr: "M5 6h14M5 12h14M5 18h9", trigger: "M13 3L5 14h6l-1 7 8-11h-6z", grant: "M8 11a4 4 0 1 0 0 8a4 4 0 1 0 0-8M11 12l8-8M16 7l3 3",
};
const Icon = ({ d, dest }) => html`<i class="oe-ico" data-dest=${dest} aria-hidden="true"><svg viewBox="0 0 24 24"><path d=${d}></path></svg></i>`;

export function Menu({ label, items, open, setOpen }) {
  const box = useRef(null);
  useEffect(() => {
    if (!open) return undefined;
    const away = (e) => { if (box.current && !box.current.contains(e.target)) setOpen(false); };
    const key = (e) => { if (e.key === "Escape") { setOpen(false); box.current && box.current.querySelector("button").focus(); } };
    document.addEventListener("pointerdown", away);
    document.addEventListener("keydown", key);
    const first = box.current.querySelector("li button:not(:disabled)");
    if (first) first.focus();
    return () => { document.removeEventListener("pointerdown", away); document.removeEventListener("keydown", key); };
  }, [open]);
  return html`<span class="fl-menu" ref=${box}><button class="oe-icon" type="button" aria-label=${label} aria-haspopup="true" aria-expanded=${open ? "true" : "false"} onClick=${() => setOpen(!open)}>⋮</button>
    ${open && html`<ul class="oe-menu">${items().map(([name, go, no]) => html`<li key=${name}><button type="button" data-menu=${name} disabled=${!!no} onClick=${() => { setOpen(false); go(); }}>${name}</button></li>`)}</ul>`}</span>`;
}

function Mark({ mark, ctx }) {
  return html`<div class="oe-mark"><i class="ow-face" data-fam="author" aria-hidden="true">Wa</i><span>${mark.word} by Workflow author</span>
    <button class="oe-btn" type="button" data-keep="true" onClick=${() => ctx.keep(mark.key)}>Keep</button><button class="oe-btn" type="button" data-revert="true" onClick=${() => ctx.undoMark(mark.key)}>Undo</button></div>`;
}

// id: the row. body: what stands under its bar (conditions, grants), a click on which opens it too.
function Row({ ctx, id, kind, icon, title, num, dest, sub, right, right2, off, body, note, menu }) {
  const open = ctx.sel === id, mark = ctx.marks.get(id.replace(/^instr:/, "state:"));
  return html`<div class="oe-unit" data-on=${open ? "true" : "false"} key=${id}>
    <div class="oe-row" data-row=${id} data-kind=${kind} data-sel=${open ? "true" : "false"} data-open-form=${open ? "true" : "false"} data-off=${off ? "true" : "false"} data-hl=${ctx.hl.includes(id) ? "true" : "false"} data-by=${mark ? "true" : "false"}>
      <button class="oe-main" type="button" aria-expanded=${open ? "true" : "false"} onClick=${() => ctx.pick(id)}>
        ${icon}<span class="oe-text"><span class="oe-line">${num && html`<span class="oe-num">${num}</span>`}${title && html`<b>${title}</b>`}${dest && html`<span class="oe-dest" data-dest=${dest.kind}>→ ${dest.to}</span><span class="oe-destword" data-dest=${dest.kind}>${dest.word}</span>`}${off && html`<em>Disabled</em>`}</span>${sub && html`<span class="oe-soft">${sub}</span>`}</span>
        <span class="oe-right">${right && html`<code>${right}</code>`}${right2 && html`<small>${right2}</small>`}</span><i class="oe-chev" aria-hidden="true"></i></button>
      ${menu && html`<${Menu} label=${`Actions for ${menu.name}`} items=${menu.items} open=${ctx.menu === id} setOpen=${(o) => ctx.setMenu(o ? id : "")} />`}
      ${body && !open && html`<div class="fl-body" onClick=${() => ctx.pick(id)}>${body}</div>`}
      ${note && html`<p class="oe-note">Note: ${note}</p>`}
      ${mark && html`<${Mark} mark=${mark} ctx=${ctx} />`}</div>
    ${open && html`<${RowForm} key=${id} id=${id} ctx=${ctx.form} />`}</div>`;
}

function Conditions({ exit, facts }) {
  const reqs = exit.obj.requires || [], on = exit.obj.on || [];
  return html`<div class="oe-conds">${exit.obj.when && html`<div class="oe-cond"><span class="oe-say">The judge decides: ${exit.obj.when}</span><code>when</code></div>`}
    ${reqs.map((r, n) => { const ts = terms(r), light = facts && !exit.off ? anyHolds(ts.map((t) => holds(t, facts))) : undefined;
      return html`<div class="oe-cond" key=${n} data-any=${ts.length > 1 ? "true" : "false"}>${light !== undefined && html`<${Light} v=${light} />`}
        ${ts.length === 1 ? html`<span class="oe-say">${say(ts[0])}</span><code>${ts[0].raw}</code>`
          : html`<div class="oe-any"><b>Any of</b>${ts.map((t) => html`<div class="oe-alt">${light !== undefined && html`<${Light} v=${holds(t, facts)} />`}<span class="oe-say">${say(t)}</span><code>${t.raw}</code></div>`)}</div>`}</div>`; })}
    ${on.length > 0 && html`<p class="oe-signals">Looked at when: <code>${on.join(", ")}</code></p>`}</div>`;
}

function Grants({ grant, sensitive }) {
  const rows = [["Tools", "tools"], ["Hub tools", "hub_tools"], ["GitHub", "github"], ["Asks first", "asks_first"]].filter(([, k]) => (grant.obj[k] || []).length);
  return rows.length > 0 && html`<div class="oe-grants">${rows.map(([label, k]) => html`<p key=${k}><span>${label}</span><span class="oe-words">${grant.obj[k].map((w) => html`<code>${w}${sensitive[w] && html`<em class="oe-warn" title=${sensitive[w]}><i aria-hidden="true"></i>sensitive</em>`}</code>`)}</span></p>`)}</div>`;
}

const who = (vocab, id) => vocab.personas.find((p) => p.id === id) || { name: id, initials: String(id || "?").slice(0, 2), family: "organise" };
export const carrier = (vocab, x) => x.persona || ((vocab.runs || {})[x.workflow] || [])[0];
const firstLine = (s) => { const l = String(s || "").split("\n")[0]; return l.length > 140 ? `${l.slice(0, 139).replace(/\s+\S*$/, "")}…` : l; };

function AddBar({ title, onClick, open }) {
  return html`<div class="oe-add"><button class="oe-btn" type="button" data-add=${title} aria-expanded=${open === undefined ? null : open ? "true" : "false"} onClick=${onClick}><i class="oe-plus" aria-hidden="true">+</i> ${title}</button></div>`;
}
// choose from a list, with a search: where the new row goes is right here
function Picker({ title, options, onPick }) {
  const [q, setQ] = useState("");
  const box = useRef(null);
  useEffect(() => { if (box.current) box.current.focus(); }, [title]);
  const shown = options.filter((o) => `${o.id} ${o.text}`.toLowerCase().includes(q.trim().toLowerCase()));
  return html`<div class="oe-form" data-alone="true" role="region" aria-label=${title}><div class="oe-formhead"><h2>${title}</h2></div>
    <input ref=${box} class="oe-input" type="search" aria-label="Search" placeholder="Search" value=${q} onInput=${(e) => setQ(e.target.value)} />
    <div class="oe-options">${shown.map((o) => html`<button class="oe-option" type="button" key=${o.id} data-option=${o.id} onClick=${() => onPick(o.id)}><code>${o.id}</code><span>${o.text}</span></button>`)}${!shown.length && html`<p class="ow-small">Nothing matches.</p>`}</div></div>`;
}

function Adders({ ctx, state }) {
  const { model: m, vocab: V } = ctx, p = ctx.picker, here = p && p.state === state ? p : null;
  return { session: html`<div class="oe-unit" data-on=${here && here.kind !== "exit" ? "true" : "false"}><${AddBar} title="Run a workflow" open=${!!here && here.kind !== "exit"} onClick=${() => ctx.setPicker(here && here.kind !== "exit" ? null : { state, kind: "workflow" })} />
      ${here && here.kind === "workflow" && html`<${Picker} title="What should it run?" options=${V.workflows.filter((w) => w !== m.name && (V.runs[w] || []).length).map((w) => ({ id: w, text: `by ${who(V, V.runs[w][0]).name}${V.runs[w].length > 1 ? `, or ${plural(V.runs[w].length - 1, "other")}` : ""}` }))}
        onPick=${(w) => (V.runs[w].length > 1 ? ctx.setPicker({ state, kind: "persona", workflow: w }) : ctx.addSession(state, undefined, w))} />`}
      ${here && here.kind === "persona" && html`<${Picker} title=${`Who should carry out ${here.workflow}?`} options=${V.runs[here.workflow].map((x, n) => ({ id: x, text: `${who(V, x).name}${n ? "" : ", its usual one"}` }))} onPick=${(p) => ctx.addSession(state, p === V.runs[here.workflow][0] ? undefined : p, here.workflow)} />`}</div>`,
  exit: html`<div class="oe-unit" data-on=${here && here.kind === "exit" ? "true" : "false"}><${AddBar} title="Add an exit" open=${!!here && here.kind === "exit"} onClick=${() => ctx.setPicker(here && here.kind === "exit" ? null : { state, kind: "exit" })} />
      ${here && here.kind === "exit" && html`<${Picker} title="Where should it lead?" options=${liveStates(m).filter((s) => s.id !== state).map((s) => ({ id: s.id, text: s.obj.final ? "ends the work" : "" }))} onPick=${(to) => ctx.addExit(state, to)} />`}</div>` };
}

function State({ ctx, s }) {
  const { model: m, vocab: V } = ctx;
  const open = ctx.open.has(s.id), sel = ctx.sel === `state:${s.id}`, id = `state:${s.id}`;
  const kids = childrenOf(m, s.id), kind = stateKind(m, s), mark = ctx.marks.get(id);
  const flags = [m.initial === s.id || (s.obj.parent && m.byId.get(s.obj.parent) && m.byId.get(s.obj.parent).obj.initial === s.id) ? "Starts here" : "", s.obj.final ? (kind === "fail" ? "Ends stuck" : "Ends well") : "", s.off ? "Disabled" : ""].filter(Boolean).join(" · ");
  const summary = kids.length ? `wraps ${kids.map((k) => k.id).join(", ")}` : [s.manages.length ? `runs ${s.manages.map((x) => x.obj.name).join(", ")}` : "", s.exits.length ? plural(s.exits.length, "exit") : ""].filter(Boolean).join(" · ") || (s.obj.final ? "final" : "nothing yet");
  const toggle = () => { ctx.setOpen(s.id, !open); };
  const add = Adders({ ctx, state: s.id });
  const inherited = [];
  for (let p = m.byId.get(s.obj.parent), n = 0; p && n < 8; p = m.byId.get(p.obj.parent), n++) inherited.push(...exitsOf(p).map((e) => ({ from: p.id, to: e.obj.to })));
  return html`<section class="oe-card" data-kind="state" data-inside=${s.obj.parent ? "true" : "false"} data-open=${open ? "true" : "false"} aria-label=${`State ${s.id}`}>
    <div class="oe-unit" data-on=${sel ? "true" : "false"}>
      <div class="oe-head" data-row=${id} data-dest=${kind} data-sel=${sel ? "true" : "false"} data-off=${s.off ? "true" : "false"} data-hl=${ctx.hl.includes(id) ? "true" : "false"}
        onDragOver=${(e) => { if (ctx.dragging.current) e.preventDefault(); }} onDrop=${(e) => { e.preventDefault(); ctx.drop(id); }}>
        <span class="oe-drag" draggable="true" title="Drag to reorder" aria-hidden="true" onDragStart=${(e) => { ctx.dragging.current = id; e.dataTransfer.setData("text/plain", id); }} onDragEnd=${() => { ctx.dragging.current = ""; }}>⠿</span>
        <button class="oe-toggle" type="button" aria-expanded=${open ? "true" : "false"} aria-label=${`${open ? "Fold" : "Show"} ${s.id}`} onClick=${toggle}><span aria-hidden="true">${open ? "−" : "+"}</span></button>
        <button class="oe-headmain" type="button" aria-expanded=${sel ? "true" : "false"} onClick=${() => ctx.pick(id)}><b>${s.id}</b><span>${summary}</span><em>${flags}</em></button>
        <button class="oe-icon" type="button" aria-label=${`Move ${s.id} up`} disabled=${!ctx.canMove(id, -1)} onClick=${() => ctx.move(id, -1)}>↑</button>
        <button class="oe-icon" type="button" aria-label=${`Move ${s.id} down`} disabled=${!ctx.canMove(id, 1)} onClick=${() => ctx.move(id, 1)}>↓</button>
        <${Menu} label=${`Actions for the state ${s.id}`} items=${() => ctx.items(id)} open=${ctx.menu === id} setOpen=${(o) => ctx.setMenu(o ? id : "")} />
        ${s.note && html`<p class="oe-note">Note: ${s.note}</p>`}
        ${mark && html`<${Mark} mark=${mark} ctx=${ctx} />`}</div>
      ${sel && html`<${RowForm} key=${id} id=${id} ctx=${ctx.form} />`}</div>
    ${open && !s.off && html`
      <${Row} ctx=${ctx} id=${`instr:${s.id}`} kind="instr" icon=${html`<${Icon} d=${ICONS.instr} />`} title=${s.obj.instructions ? firstLine(s.obj.instructions) : "No instructions on entry"} right="instructions" />
      <${Row} ctx=${ctx} id=${`grant:${s.id}`} kind="grant" icon=${html`<${Icon} d=${ICONS.grant} />`} title=${s.grant ? "What a session may do here" : s.obj.parent ? `Only what ${s.obj.parent} grants` : "Grants nothing"} right="grant"
        body=${s.grant && html`<${Grants} grant=${s.grant} sensitive=${V.sensitive} />`} note=${s.grant && s.grant.note}
        menu=${s.grant && !s.grant.inline && { name: `the grant of ${s.id}`, items: () => ctx.items(`grant:${s.id}`) }} />
      ${!kids.length && !s.obj.final && html`<h3 class="oe-sub">Runs</h3>`}
      ${s.manages.map((x) => { const p = who(V, carrier(V, x.obj)); return html`<${Row} key=${rowId(x)} ctx=${ctx} id=${rowId(x)} kind="ses" off=${x.off} note=${x.note}
        icon=${html`<i class="oe-ico ow-face" data-fam=${p.family} aria-hidden="true">${p.initials}</i>`} title=${x.obj.workflow ? `Run ${x.obj.workflow}` : x.obj.name}
        sub=${`by ${p.name}${x.obj.persona ? "" : ", its usual one"} · ${(x.obj.start || "auto") === "auto" ? (x.obj.when ? "starts if the judge agrees" : "starts on entry") : "starts when asked for"}${x.obj.max > 1 ? ` · at most ${x.obj.max}` : ""}`}
        right=${x.obj.name} right2=${x.obj.returns ? `returns ${Object.keys(x.obj.returns).join(", ")}` : ""} menu=${{ name: `the step ${x.obj.name}`, items: () => ctx.items(rowId(x)) }} />`; })}
      ${!kids.length && !s.obj.final && add.session}
      ${!s.obj.final && html`<h3 class="oe-sub">Exits<small>tried in this order, the first that holds moves</small></h3>`}
      ${s.exits.map((e) => { const k = destKind(m, s.id, e.obj.to); return html`<${Row} key=${rowId(e)} ctx=${ctx} id=${rowId(e)} kind="exit" off=${e.off} note=${e.note} num=${e.i + 1}
        icon=${html`<i class="oe-ico" data-dest=${k} aria-hidden="true">${{ go: "→", back: "↩", pass: "✓", fail: "!" }[k]}</i>`} dest=${{ kind: k, to: e.obj.to, word: wordFor(e.obj.to, k) }}
        sub=${[e.obj.move === "on-request" ? "when asked" : "", e.obj.approve && e.obj.approve !== "none" ? (e.obj.approve === "me" ? "waits for your approval" : `${e.obj.approve} approves`) : ""].filter(Boolean).join(" · ")}
        right=${`decided by ${e.obj.decided_by || "hand"}`} body=${html`<${Conditions} exit=${e} facts=${ctx.facts} />`} menu=${{ name: `exit ${e.i + 1} of ${s.id}`, items: () => ctx.items(rowId(e)) }} />`; })}
      ${inherited.length > 0 && html`<p class="oe-group">Then, from around it: ${inherited.map((e) => `${e.from} to ${e.to}`).join(", ")}</p>`}
      ${!s.obj.final && add.exit}`}
  </section>`;
}

export function Rows({ ctx }) {
  const { model: m, vocab: V, outline } = ctx;
  const fromFile = !m.starts.length && outline && outline.starts && outline.starts.length > 0;
  const gone = ctx.removed;
  return html`<div class="oe-list">
    <section class="oe-card" data-kind="bare" data-open="true">
      <${Row} ctx=${ctx} id="wf" kind="wf" icon=${html`<${Icon} d=${ICONS.wf} />`} title=${`Starts in ${m.initial}`} sub=${`${plural(liveStates(m).length, "state")} · ends with ${OUT[m.launch.result] ? OUT[m.launch.result].toLowerCase() : m.launch.result || "nothing set"}`} right="[launch]" /></section>
    <section class="oe-card" data-kind="starts" data-open="true" aria-label="When it starts"><h2 class="oe-section">When<small>what starts this workflow</small></h2>
      <h3 class="oe-sub">By itself<small>${ctx.pausedWords || "an event, or an agent that asks"}</small>${ctx.pause && html`<button class="oe-link" type="button" onClick=${ctx.pause.go}>${ctx.pause.words}</button>`}</h3>
      ${m.triggers.map((t) => { const on = [].concat(t.obj.on || []), s = startOf(m, t.obj, V.events), made = !s && outline && (outline.triggers || [])[m.triggers.filter((x) => !x.off).indexOf(t)], label = s ? s.obj.label : made && made.label;
        return html`<${Row} key=${rowId(t)} ctx=${ctx} id=${rowId(t)} kind="trigger" off=${t.off} note=${t.note} icon=${html`<${Icon} d=${ICONS.trigger} dest="start" />`} title=${`When ${eventsWords(on)}`}
          sub=${`${limitWords(t.obj)} · ${label ? `does “${label}”` : "choose what it does"}`} right=${on.join(", ")} menu=${{ name: `trigger ${t.i + 1}`, items: () => ctx.items(rowId(t)) }} />`; })}
      ${!m.triggers.length && html`<p class="oe-add ow-small">Nothing starts it by itself.</p>`}
      <${AddBar} title="Add a trigger" onClick=${ctx.addTrigger} />
      <h3 class="oe-sub">When you press a button<small>each stands on its kind of item</small></h3>
      ${m.starts.map((s) => html`<${Row} key=${rowId(s)} ctx=${ctx} id=${rowId(s)} kind="start" off=${s.off} note=${s.note}
        icon=${html`<i class="oe-ico" data-dest="start" aria-hidden="true">▶</i>`} title=${s.obj.label || "No label"}
        sub=${`On ${onWords(s.obj.on)}${s.obj.lead ? " · leads the work" : ""}${s.obj.summary ? ` · ${s.obj.summary}` : ""}`} right=${`state ${s.obj.state || m.initial}`} menu=${{ name: `the start ${s.obj.label}`, items: () => ctx.items(rowId(s)) }} />`)}
      ${fromFile && html`<div class="oe-add"><p class="ow-small">This version names no starts, so the file’s ${plural(outline.starts.length, "start")} apply: ${outline.starts.map((s) => s.label).join(", ")}.</p><button class="oe-btn" type="button" onClick=${ctx.writeStarts}>Write them into this version to change them</button></div>`}
      ${!m.starts.length && !fromFile && html`<p class="oe-add ow-small">No buttons: it runs only under another workflow. A trigger needs one too, as it does what a button does.</p>`}
      ${!fromFile && html`<${AddBar} title="Add a button" onClick=${ctx.addStart} />`}</section>
    ${m.states.map((s) => html`<${State} key=${s.id} ctx=${ctx} s=${s} />`)}
    ${gone.length > 0 && html`<section class="oe-card" data-kind="starts" data-open="true"><h2 class="oe-section">Also changed by the author</h2>${gone.map((c) => html`<div class="oe-row" key=${c.key} data-by="true"><div class="oe-mark"><i class="ow-face" data-fam="author" aria-hidden="true">Wa</i><span>${c.word === "Moved" ? "Moved" : "Removed"}: ${unitWords(c.key)}</span>
      <button class="oe-btn" type="button" data-keep="true" onClick=${() => ctx.keep(c.key)}>Keep</button><button class="oe-btn" type="button" data-revert="true" onClick=${() => ctx.undoMark(c.key)}>Undo</button></div></div>`)}</section>`}
    <section class="oe-card" data-kind="bare" data-open="true"><${AddBar} title="Add a state" onClick=${ctx.addState} /></section>
  </div>`;
}
