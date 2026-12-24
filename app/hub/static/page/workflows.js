// SPDX-License-Identifier: GPL-2.0-or-later
// Workflows (spec 014, 012 FR-060 to FR-063): the overview, and the editor of one workflow with the Workflow author beside
// it. The TOML text is the truth: rows change their part of it (flowedit.js), hubd checks every text and saves it.
import { html, useState, useEffect, useLayoutEffect, useMemo, useRef } from "../vendor/preact-htm.js";
import { api, post, hash, useAct, useLoad, usePhone, MachineDiagram, SaveDialog, ProposeDialog } from "../app.js";
import { titleOf } from "./frame.js";
import { FlowList, flowHref, running, refusedWords } from "./flowlist.js";
import { AuthorPanel, useAuthors, changeCards } from "./flowauthor.js";
import { Menu, Rows } from "./flowrows.js";
import { NewFlow, useTriggers } from "./flowtriggers.js";
import { Runs, TomlView } from "./flowruns.js";
import { tryLoad, findRow, rowId, changes, revertUnit, load, looking, notices, factsOf, rowOfWhere, liveStates, exitsOf, childrenOf, stateKind, plural } from "./flowdef.js";
import * as edit from "./flowedit.js";

export function FlowsPage(props) {
  const q = props.query || {};
  return q.name ? html`<${Editor} key=${`${q.name}:${q.scope || "org"}:${q.proposal || ""}:${q.new || ""}:${q.copy || ""}`} ...${props} name=${q.name} scope=${q.scope || "org"} />` : html`<${FlowList} ...${props} />`;
}

let held = null; // what was copied, kept while the page lives: it can be pasted into another workflow

function Editor({ name, scope, query, home, inter, reload }) {
  const [version, setVersion] = useState(null);
  const [said, setSaid] = useState(""); // here, so that "Saved as v2" outlives the reload of the saved version
  const got = useLoad(() => (query.new ? post(`hub-workflows/${encodeURIComponent(name)}/blank`, { copy: query.copy || null, proposal: query.proposal || null }) : null) || api(`hub-workflows/${encodeURIComponent(name)}?${new URLSearchParams({ scope, ...(version === null ? {} : { version: String(version) }), ...(query.proposal ? { proposal: query.proposal } : {}) })}`), [name, scope, version]);
  const v = got.data;
  if (!v) {
    return html`<div class="ow"><main class="ow-main"><a class="ow-back" href="#/workflows">Workflows</a><h1>${name}</h1>
      ${got.error ? html`<p class="fr-err" role="alert">${got.error}</p>` : html`<p class="ow-soft">Loading…</p>`}</main></div>`;
  }
  // the text a change starts from belongs to one version: another one starts afresh
  return html`<${Loaded} key=${`${v.shown.of}:${v.shown.v}`} v=${v} error=${got.error} refresh=${got.reload} setVersion=${setVersion} said=${said} setSaid=${setSaid} name=${name} scope=${scope} query=${query} home=${home} inter=${inter} reload=${reload} />`;
}

function Loaded({ v, error, refresh, setVersion, said, setSaid, name, scope, query, home, inter, reload }) {
  const phone = usePhone();
  const V = v.vocab;
  const base = v.text;
  const nodes = (home && home.tree && home.tree.nodes) || {};
  const [hist, setHist] = useState({ list: [base], at: 0 });
  const text = hist.list[hist.at];
  const isNew = !!v.new;             // it doesn't exist until it is created: its first text can be saved as it is
  const dirty = text !== base;
  const read = useMemo(() => tryLoad(text), [text]);
  const last = useRef(null);       // the rows of the last text that could be read
  if (read.model) last.current = read.model;
  const model = read.model;
  const [view, setView] = useState("editor");
  const [sel, setSel] = useState("");
  const [open, setOpenSet] = useState(() => {
    const m = read.model;
    if (!m) return new Set();
    const leaf = m.states.find((s) => !childrenOf(m, s.id).length);
    return new Set([query.at && m.byId.has(query.at) ? query.at : leaf && leaf.id]);
  });
  const [menu, setMenu] = useState("");
  const [picker, setPicker] = useState(null);
  const [raw, setRaw] = useState(null);
  const [notice, setNotice] = useState(null);
  const [hl, setHl] = useState([]);
  const [dock, setDock] = useState(false);
  const [test, setTest] = useState("");
  const [run, setRun] = useState("");
  const [saving, setSaving] = useState(false);
  const [proposing, setProposing] = useState(false);
  const [note, setNote] = useState("");
  const [repo, setRepo] = useState(null);
  const [aside, setAside] = useState(""); // "copy" or "remove", open under the title
  const triggers = useTriggers();
  const act = useAct();
  const dragging = useRef("");
  const typing = useRef({ field: null, at: 0 });
  const hold = useRef(null);
  const flash = useRef(null);

  // --- the text and its history: typing into one field stays one step ---
  const push = (next, field) => {
    const now = Date.now(), merge = !!field && field === typing.current.field && now - typing.current.at < 1500;
    typing.current = { field, at: now };
    setSaid("");
    setHist((h) => {
      if (next === h.list[h.at]) return h;
      const list = [...h.list.slice(0, merge && h.at ? h.at : h.at + 1), next].slice(-200);
      return { list, at: list.length - 1 };
    });
  };
  // a change to the text; one that can't be made safely says why, and the TOML view is the way
  const apply = (fn, field) => {
    try {
      const r = fn(text);
      push(r.text, field);
      if (r.sel !== undefined && !field) setSel(r.sel);
      setNotice(null);
      return r;
    } catch (e) {
      setNotice({ text: `${e.message} The TOML view can change it.` });
      return null;
    }
  };
  const step = (by) => { typing.current = { field: null, at: 0 }; setRaw(null); setHist((h) => ({ ...h, at: Math.max(0, Math.min(h.list.length - 1, h.at + by)) })); };
  useEffect(() => {
    const key = (e) => {
      if (!(e.ctrlKey || e.metaKey) || e.key.toLowerCase() !== "z" || /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName)) return;
      e.preventDefault();
      step(e.shiftKey ? 1 : -1);
    };
    document.addEventListener("keydown", key);
    return () => document.removeEventListener("keydown", key);
  }, []);
  useEffect(() => {
    if (!dirty) return undefined;
    const leave = (e) => { e.preventDefault(); e.returnValue = ""; };
    window.addEventListener("beforeunload", leave);
    return () => window.removeEventListener("beforeunload", leave);
  }, [dirty]);

  // --- what hubd says about this text, a moment after the last change ---
  const [checked, setChecked] = useState({ text: base, findings: v.findings, outline: v.outline });
  useEffect(() => {
    if (text === base && !isNew) { setChecked({ text, findings: v.findings, outline: v.outline }); return undefined; }
    let live = true;
    const timer = setTimeout(() => post(`hub-workflows/${encodeURIComponent(name)}/check`, { scope, text })
      .then((r) => { if (live) setChecked((old) => ({ text, findings: r.findings, outline: r.outline || old.outline })); })
      .catch((e) => { if (live) setChecked((old) => ({ ...old, text, findings: [{ kind: "problem", where: "hub", text: e.message }] })); }), 350);
    return () => { live = false; clearTimeout(timer); };
  }, [text, v.text, v.findings.length]);
  const current = checked.text === text;
  const findings = checked.findings;
  const outline = checked.outline;
  const problems = findings.filter((f) => f.kind === "problem");
  const marksFound = findings.filter((f) => f.kind !== "problem");

  // --- a draft from the Workflow author, or a proposed one opened from its card: changes to keep or undo ---
  const authors = useAuthors();
  const [from, setFrom] = useState(null); // {id, text, kept: [keys]}
  const drafts = authors.list.filter((a) => a.workflow === name && a.draft && a.draft.scope === scope && a.draft.text !== base).map((a) => a.draft).sort((a, b) => b.at - a.at);
  const draft = v.proposal && v.proposal.text !== base ? { ...v.proposal, at: Infinity } : drafts[0];
  const stale = draft && draft.base_version !== undefined && draft.base_version !== v.latest;
  const show = (d) => {
    push(d.text); setFrom({ id: d.id, text: d.text, kept: [] }); setSel(""); setView("editor");
    const theirs = tryLoad(d.text).model; // the states it touches are unfolded, so the marks are seen
    if (theirs) setOpenSet((s) => new Set([...s, ...changes(load(base), theirs).map((c) => c.state).filter(Boolean)]));
  };
  useEffect(() => { if (draft && !dirty && !stale && (!from || from.id !== draft.id) && v.shown.v === v.latest) show(draft); }, [draft && draft.id, dirty]);
  const changed = useMemo(() => (model && dirty ? changes(load(base), model) : []), [text, base]);
  const theirs = useMemo(() => { const d = from && tryLoad(from.text).model; return d ? new Set(changes(load(base), d).map((c) => c.key)) : new Set(); }, [from && from.id, base]);
  const marked = from ? changed.filter((c) => theirs.has(c.key) && !from.kept.includes(c.key)) : [];
  const marks = new Map(marked.filter((c) => c.row).map((c) => [c.row, c]));
  const keep = (key) => setFrom((f) => ({ ...f, kept: [...f.kept, key] }));
  const undoMarks = (keys) => apply((t) => ({ text: keys.reduce((out, key) => revertUnit(load(out), load(base), key), t), sel: "" }));

  // --- rows: open, close, keep the pressed bar where it is ---
  const setOpen = (id, on) => setOpenSet((s) => { const next = new Set(s); if (on) next.add(id); else next.delete(id); return next; });
  const rowEl = (id) => document.querySelector(`.oe-flow [data-row="${CSS.escape(id)}"]`);
  const scroller = (el) => { const box = el.closest(".oe-flow"); return box && getComputedStyle(box).overflowY === "auto" ? box : null; };
  useLayoutEffect(() => {
    const h = hold.current;
    if (!h) return;
    hold.current = null;
    const el = rowEl(h.id);
    if (!el) return;
    const by = el.getBoundingClientRect().top - h.y, box = scroller(el);
    if (Math.abs(by) >= 1) { if (box) box.scrollTop += by; else window.scrollBy(0, by); }
  });
  const pick = (id) => {
    const el = rowEl(id);
    if (el) hold.current = { id, y: el.getBoundingClientRect().top };
    setRaw(null); setMenu(""); setPicker(null);
    setSel(sel === id ? "" : id);
    if (sel !== id && id.startsWith("state:")) setOpen(id.slice(6), true);
  };
  // bring a row into view and mark it for a moment
  const reveal = (ids, select) => {
    if (!model) return;
    setView("editor"); setDock(false);
    for (const id of ids) { const f = findRow(model, id); if (f) setOpen(f.kind === "state" ? f.id : f.state, true); }
    if (select) { setSel(ids[0]); setRaw(null); }
    clearTimeout(flash.current);
    setHl(ids);
    flash.current = setTimeout(() => setHl([]), 4000);
    requestAnimationFrame(() => requestAnimationFrame(() => { const el = rowEl(ids[0]); if (el) el.scrollIntoView({ block: "center" }); }));
  };
  useEffect(() => { if (query.at && model && model.byId.has(query.at)) reveal([`state:${query.at}`], true); return () => clearTimeout(flash.current); }, []);

  const added = (r) => { if (r) { setPicker(null); requestAnimationFrame(() => reveal([r.sel], true)); } };
  const items = (id) => {
    const m = model, f = findRow(m, id);
    const focus = (key) => { setSel(id); setRaw(null); setTimeout(() => { const el = document.querySelector(`.oe-form [data-key="${key}"]`); if (el) el.focus(); }, 60); };
    const editRaw = () => { setSel(id); setRaw({ id, text: edit.rowSource(m, id), error: "" }); };
    const copy = () => { try { held = edit.clip(text, id); setNotice({ text: "Copied." }); return true; } catch (e) { setNotice({ text: e.message }); return false; } };
    if (f.kind === "grant") return [["Add a note", () => focus("note")], ["Edit as TOML", editRaw], ["Delete", () => apply((t) => edit.remove(t, id))]];
    const paste = held && held.kind === f.kind;
    return [...(f.kind === "state" ? [["Rename", () => focus("id")]] : f.kind === "ses" ? [["Rename", () => focus("name")]] : []),
      ["Add a note", () => focus("note"), f.off], ["Duplicate", () => added(apply((t) => edit.duplicate(t, id))), f.off],
      [f.off ? "Enable" : "Disable", () => apply((t) => edit.toggle(t, id))], ["Copy", copy, f.off], ["Cut", () => { if (copy()) apply((t) => edit.remove(t, id)); }, f.off],
      [paste ? "Paste below" : "Paste below (nothing to paste here)", () => added(apply((t) => edit.paste(t, id, held))), !paste], ["Edit as TOML", editRaw, f.off],
      ["Move up", () => apply((t) => edit.move(t, id, -1)), !edit.canMove(m, id, -1)], ["Move down", () => apply((t) => edit.move(t, id, 1)), !edit.canMove(m, id, 1)],
      ["Delete", () => apply((t) => edit.remove(t, id))]];
  };

  // --- the live truth of the conditions for one running session, and the newest run for the chosen exit ---
  const here = running(nodes, name);
  const tested = here.find((n) => n.name === test);
  const live = useLoad(() => (tested ? Promise.all([api(`machines/${encodeURIComponent(tested.name)}`), api(`machines/${encodeURIComponent(tested.name)}/history`)]) : Promise.resolve(null)), [tested && tested.name], 10000);
  const facts = tested && live.data ? factsOf(live.data[0], live.data[1]) : null;
  const newest = v.sessions[0];
  const exitSel = sel.startsWith("exit:");
  const lastRun = useLoad(() => (exitSel && newest ? post(`hub-workflows/${encodeURIComponent(name)}/run`, { session: newest.session_id }) : Promise.resolve(null)), [exitSel && newest && newest.session_id]);
  const lastTime = () => {
    const f = exitSel && model && findRow(model, sel);
    if (!f || !lastRun.data) return null;
    const ev = [...lastRun.data.evaluations].reverse().find((e) => e.state === f.state && e.exits.some((x) => x.to === f.obj.to));
    if (!ev) return null;
    const x = ev.exits.find((y) => y.to === f.obj.to);
    return { head: `${newest.name}, the newest run: ${ev.moved === f.obj.to ? "taken" : "not taken"}.`, checks: x.checks, go: () => { setRun(newest.session_id); setView("runs"); } };
  };

  const form = model && { model, vocab: V, outline, facts: facts && facts.facts, raw, setRaw, last: lastTime(), mine: !!v.mine,
    set: (key, value) => apply((t) => edit.setField(t, sel.replace(/^instr:/, "state:"), key, value), `${sel}:${key}`),
    note: (words) => apply((t) => edit.setNote(t, sel, words)),
    rename: (to) => apply((t) => (sel.startsWith("state:") ? edit.renameState(t, sel.slice(6), to) : edit.renameSession(t, sel, to))),
    editRaw: () => setRaw({ id: sel, text: edit.rowSource(model, sel), error: "" }),
    applyRaw: () => { try { const r = edit.setSource(text, raw.id, raw.text); push(r.text); setRaw(null); } catch (e) { setRaw({ ...raw, error: e.message }); } } };
  const tr = triggers.data, off = !!tr && tr.paused_workflows.includes(name);
  const ctx = model && { model, vocab: V, outline, sel, open, setOpen, pick, form, menu, setMenu, items, marks, hl, facts: facts && facts.facts, picker, setPicker, dragging,
    removed: marked.filter((c) => !c.row), keep, undoMark: (key) => undoMarks([key]),
    canMove: (id, by) => edit.canMove(model, id, by), move: (id, by) => apply((t) => ({ ...edit.move(t, id, by), sel: undefined })),
    drop: (target) => { const id = dragging.current; dragging.current = ""; if (id && id !== target) apply((t) => ({ ...edit.moveTo(t, id, target), sel: undefined })); },
    addSession: (state, persona, workflow) => added(apply((t) => edit.addSession(t, state, persona, workflow))),
    addExit: (state, to) => added(apply((t) => edit.addExit(t, state, to))), addState: () => added(apply(edit.addState)), addStart: () => added(apply(edit.addStart)),
    addTrigger: () => added(apply((t) => { const on = model.starts.filter((s) => !s.off), first = on.find((s) => ["issue", "pr", "run"].includes(s.obj.on)) || on[0], kind = first ? first.obj.on : ((outline && outline.starts) || [{}]).map((s) => s.on).find((k) => ["issue", "pr", "run"].includes(k)) || "issue";
      return edit.addTrigger(t, kind === "run" ? "run.failed" : kind === "pr" ? "pr.opened" : "issue.opened", on.length > 1 ? first.obj.id || name : undefined); })),
    pausedWords: tr && (tr.paused ? "all triggers are paused" : off ? "paused" : ""), pause: tr && !isNew && !tr.paused && model.triggers.length > 0 && { words: off ? "Resume" : "Pause", go: () => act.run(async () => { await post("triggers/pause", { workflow: name, paused: !off }); triggers.reload(); }) },
    writeStarts: () => added(apply((t) => edit.writeStarts(t, outline.starts))) };

  // --- what the author's panel says about the chosen row, with the changes it can make itself ---
  const m = model;
  const look = m ? looking(m, sel, V.sensitive) : { name: "the whole workflow", text: "The text can’t be read, so there is nothing to describe." };
  const suggestions = [];
  if (m) {
    const f = sel && findRow(m, sel), say = (label, fn) => suggestions.push({ label, go: () => { const r = apply((t) => ({ ...fn(t), sel: undefined })); if (r) setNotice({ text: `Done: ${label.toLowerCase()}. Undo takes it back.` }); } });
    if (f && !f.off && f.kind === "exit") {
      if (f.obj.approve !== "me") say("Ask me before it moves", (t) => edit.setField(t, sel, "approve", "me"));
      if (f.obj.to === "fix" && !(f.obj.requires || []).some((r) => r.startsWith("rounds."))) say("Allow 3 rounds at most", (t) => edit.setField(t, sel, "requires", [...(f.obj.requires || []), "rounds.fix < 3"]));
    }
    if (f && sel.startsWith("state:") && !f.off && !f.obj.final && !childrenOf(m, f.id).length) {
      const stuck = liveStates(m).find((s) => s.obj.final && stateKind(m, s) === "fail");
      if (stuck && !exitsOf(f).some((e) => e.obj.to === stuck.id)) say(`Add a way to ${stuck.id} by hand`, (t) => edit.addExit(t, f.id, stuck.id));
    }
    if (f && f.kind === "grant") {
      const risky = (f.obj.hub_tools || []).find((x) => V.sensitive[x] && !(f.obj.asks_first || []).includes(x));
      if (risky) say(`Make ${risky} ask me first`, (t) => edit.setField(t, sel, "asks_first", [...(f.obj.asks_first || []), risky]));
    }
    if (f && !f.off && !f.note && !f.missing && !f.inline && !sel.startsWith("instr:")) say("Add a note explaining it", (t) => edit.setNote(t, sel, look.text));
  }
  const broken = m && dirty ? notices(m).map((n) => ({ text: n.text, label: n.label, go: () => apply((t) => ({ ...edit.applyFix(t, n.fix), sel: "" })) })) : [];
  if (!broken.length && dirty && current && problems.length) {
    const row = m && rowOfWhere(m, problems[0].where);
    broken.push({ text: `This can’t be saved yet: ${problems[0].where}: ${problems[0].text}`, label: "Show it", go: row ? () => reveal([row], true) : null });
  }
  if (notice) broken.unshift({ text: notice.text });
  const offer = draft && !(from && from.id === draft.id)
    ? { text: stale ? `The author’s draft starts from v${draft.base_version}, and v${v.latest} is the newest: ask it to draft again.` : v.shown.v !== v.latest ? "The author has a draft. Open the newest version to see it." : "The author has a draft. You have changes of your own: showing it replaces them, and Undo brings them back.",
      label: "Show the author’s draft", go: stale || v.shown.v !== v.latest ? null : () => show(draft) }
    : null;
  const count = marked.length ? { n: plural(marked.length, "change"), words: `${plural(marked.length, "change")} from the author to keep or undo`,
    show: () => { const rows = marked.map((c) => c.row).filter(Boolean); if (rows.length) reveal(rows, false); else { setView("editor"); setDock(false); } },
    undoAll: () => undoMarks(marked.map((c) => c.key)), keepAll: () => setFrom((f) => ({ ...f, kept: [...f.kept, ...marked.map((c) => c.key)] })) } : null;

  // --- save and propose ---
  const onLatest = v.shown.v === v.latest;
  const why = !dirty && !isNew ? "Nothing is changed yet." : !current ? "The hub is checking it." : problems.length ? "A problem stops the save." : !onLatest ? `This is v${v.shown.v}: open v${v.latest}, the newest, and change that.` : "";
  const blocked = dirty && current && (problems.length > 0 || !onLatest);
  const saveWords = isNew ? "Create it…" : `Save as v${v.latest + 1}…`;
  const startSave = () => { if (!why) setSaving(true); };
  const save = () => act.run(async () => {
    if (isNew) {
      await post(`hub-workflows/${encodeURIComponent(name)}/create`, { text, note: note || null });
      setSaving(false); setNote("");
      location.hash = flowHref(name);
      return;
    }
    const r = await post(`hub-workflows/${encodeURIComponent(name)}/save`, { scope, text, base_version: v.latest, note: note || null });
    setSaving(false); setNote(""); setSaid(`Saved as v${r.saved.v} for ${refusedWords(scope)}. Sessions take it at their next move.`);
    setVersion(null); await refresh();
  });
  const drop = () => act.run(async () => { await post(`hub-workflows/${encodeURIComponent(name)}/remove`, {}); location.hash = "#/workflows"; });
  const propose = () => act.run(async () => {
    const r = await post(`hub-workflows/${encodeURIComponent(name)}/propose`, { scope, text, note, session: run || (v.sessions[0] && v.sessions[0].session_id) || undefined });
    setProposing(false); setNote(""); setSaid(`Sent to Needs you as ${r.decision.id}: approving it there saves it.`); reload();
  });

  const cards = changeCards(inter).filter((c) => c.detail.scope.workflow === name && c.id !== query.proposal);
  const scopes = [...new Set([...v.scopes, scope])];
  const diagram = outline && { state: sel.split(":")[1], exit: exitSel && m ? findRow(m, sel) && findRow(m, sel).i + 1 : undefined };
  const views = [["editor", "Editor"], ["toml", "TOML"], ["runs", "Runs"], ...(phone ? [] : [["diagram", "Diagram"]])];
  const span = m && sel ? (findRow(m, sel) || {}).span : null;

  return html`<div class="ow oe" data-dock=${dock ? "true" : "false"}><div class="ow-content oe-content">
    <div class="oe-bartop">
      <div class="oe-title"><a class="oe-back" href="#/workflows">Workflows</a><h1>${name}</h1>
        ${isNew ? html`<span class="ow-small ow-soft">New. It doesn’t exist until you create it.</span>` : html`<select class="oe-select" aria-label="Version" value=${String(v.shown.v)} onChange=${(e) => { if (!dirty || window.confirm("Leave your unsaved changes?")) setVersion(Number(e.target.value)); else e.target.value = String(v.shown.v); }}>
          ${v.versions.map((x) => html`<option value=${String(x.v)} selected=${x.v === v.shown.v}>v${x.v}${x.default ? " · the file" : x.who ? ` · by ${x.who}` : ""}${x.v === v.latest ? " · newest" : ""}</option>`)}
          ${!v.versions.length && html`<option value="0">no override yet: starts from v${v.shown.from}</option>`}</select>
        <select class="oe-select" aria-label="Where it applies" value=${scope} onChange=${(e) => { const s = e.target.value; e.target.value = scope; if (s === "+") setRepo(""); else location.hash = flowHref(name, s === "org" ? {} : { scope: s }); }}>
          ${scopes.map((s) => html`<option value=${s} selected=${s === scope}>${s === "org" ? "Every repository" : `${refusedWords(s)}, its own version`}</option>`)}<option value="+">Another repository…</option></select>
        <${Menu} label=${`Copy or remove ${name}`} open=${menu === "flow"} setOpen=${(o) => setMenu(o ? "flow" : "")} items=${() => [["Make a copy…", () => setAside("copy")], [v.mine ? "Remove it…" : "Remove it (it comes with the hub)", () => setAside("remove"), !v.mine]]} />`}
        ${repo !== null && html`<form class="fl-repo" onSubmit=${(e) => { e.preventDefault(); if (repo.trim()) location.hash = flowHref(name, { scope: `GlassineOS__${repo.trim()}` }); }}>
          <input class="oe-input" aria-label="Repository to override for" placeholder="Repository, for example boot" autofocus value=${repo} onInput=${(e) => setRepo(e.target.value)} />
          <button class="oe-btn" type="submit" disabled=${!repo.trim()}>Open</button><button class="oe-btn" type="button" onClick=${() => setRepo(null)}>Cancel</button></form>`}
        ${!isNew && html`<span class="ow-small ow-soft">${v.in_use.scope === scope && v.in_use.v === v.shown.v ? "In use. " : ""}${plural(v.running, "session")} ${v.running === 1 ? "runs" : "run"} it now.</span>`}</div>
      <div class="oe-tools">
        <div class="oe-history" role="group" aria-label="History"><button type="button" onClick=${() => step(-1)} disabled=${!hist.at}><i aria-hidden="true">↶</i>Undo</button><button type="button" onClick=${() => step(1)} disabled=${hist.at >= hist.list.length - 1}><i aria-hidden="true">↷</i>Redo</button></div>
        <div class="ow-seg" role="group" aria-label="View">${views.map(([k, words]) => html`<button type="button" key=${k} aria-pressed=${view === k ? "true" : "false"} onClick=${() => setView(k)}>${words}</button>`)}</div>
        <div class="oe-save"><button class="ow-btn" type="button" data-main=${why ? "false" : "true"} disabled=${!!why} aria-describedby="oe-why" onClick=${startSave}>${saveWords}</button></div></div>
      ${aside === "copy" && html`<${NewFlow} names=${V.workflows} from=${name} flowHref=${flowHref} onClose=${() => setAside("")} />`}
      ${aside === "remove" && html`<div class="oe-dirty" role="alertdialog" aria-label=${`Remove ${name}`}><b>Remove ${name}?</b><span>Its buttons and triggers go. The hub keeps its versions aside.</span>
        <button class="oe-btn" type="button" data-revert="true" disabled=${act.busy} onClick=${drop}>Remove it</button><button class="oe-btn" type="button" onClick=${() => setAside("")}>Keep it</button>${act.error && html`<p class="fr-err" role="alert">${act.error}</p>`}</div>`}
      ${dirty && html`<div class="oe-dirty" role="status"><b>Unsaved changes</b><span>${changed.length ? plural(changed.length, "change") : "The text changed"}</span>
        <button class="oe-btn" type="button" onClick=${() => { push(base); setFrom(from && { ...from }); setSel(""); }}>Discard</button>
        <button class="oe-btn" type="button" onClick=${() => { setProposing(true); }}>Propose it…</button>
        ${why && html`<p class="oe-why" id="oe-why" data-blocked=${blocked ? "true" : "false"}>${why}</p>`}</div>`}
      ${v.proposal && html`<div class="oe-dirty" role="status">Showing the change proposed on card ${v.proposal.id} (${v.proposal.state}). ${v.proposal.note}</div>`}
      ${cards.map((c) => html`<div class="ow-held" key=${c.id}><span>A change to this workflow waits for your answer.</span><a href=${flowHref(name, { proposal: c.id, ...(c.detail.scope.scope === "org" ? {} : { scope: c.detail.scope.scope }) })}>Open it here</a></div>`)}
      ${said && html`<div class="oe-dirty" role="status">${said}</div>`}
      ${error && html`<p class="fr-err" role="alert">${error}</p>`}
    </div>
    <div class="oe-cols">
      <main class="oe-flow">
        ${read.error && html`<p class="fr-err" role="alert">The rows can’t be made from this text: ${read.error}. ${problems.length ? `The hub says: ${problems[0].text}. ` : ""}Change it in the TOML view, or undo.</p>`}
        ${view === "editor" && m && html`
          <div class="oe-flowtools">
            ${here.length > 0 && html`<label class="oe-inline">Test against: <select class="oe-select" value=${test} onChange=${(e) => setTest(e.target.value)}><option value="">Nothing</option>${here.map((n) => html`<option value=${n.name} selected=${n.name === test}>${titleOf(n)} (${n.machine.state})</option>`)}</select></label>`}
            <span class="oe-grow"></span>
            <button class="oe-btn" type="button" onClick=${() => setOpenSet(new Set(m.states.map((s) => s.id)))}>Expand all</button><button class="oe-btn" type="button" onClick=${() => { setOpenSet(new Set()); setSel(""); }}>Collapse all</button></div>
          ${tested && html`<p class="ow-small ow-soft" role="status">${live.error ? `Its facts can’t be read: ${live.error}` : !facts ? "Reading its facts…" : `The lights are this session’s facts${facts.at ? `, the pull request’s as of its last check at ${new Date(facts.at * 1000).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" })}` : ""}. “Not known yet” means the hub has no value.`}</p>`}
          <${Rows} ctx=${ctx} />
          <div class="oe-checks-block" role="status">
            <div class="oe-check" data-ok=${current && !problems.length ? "true" : "false"}><${CheckWord} current=${current} problems=${problems} />
              <span>${!current ? "Checking this text…" : problems.length ? "These stop a save:" : marksFound.length ? "No problem. It grants something sensitive:" : "No problem found."}
                ${current && [...problems, ...marksFound].map((f) => { const row = rowOfWhere(m, f.where); return html`<button class="oe-link" type="button" key=${f.where + f.text} disabled=${!row} onClick=${() => reveal([row], true)}>${f.where}: ${f.text}</button>`; })}</span></div></div>`}
        ${view === "toml" && html`<${TomlView} name=${name} base=${base} text=${text} span=${span} broken=${!m} onText=${(t) => push(t, "toml")} />`}
        ${view !== "editor" && view !== "diagram" && problems.length > 0 && current && html`<ul class="fl-refused" aria-label="Problems">${problems.map((f) => html`<li class="fr-err">${f.where}: ${f.text}</li>`)}</ul>`}
        ${view === "runs" && html`<${Runs} name=${name} text=${text} sessions=${v.sessions} model=${m || last.current} session=${run} setSession=${setRun} />`}
        ${view === "diagram" && (outline ? html`<div class="hub-old"><${MachineDiagram} states=${outline.states} initial=${outline.initial} label=${`Statechart of ${name}${dirty ? ", edited, not saved" : ""}`} sel=${diagram}
            onPick=${(s) => { const id = s.exit && m ? rowId(m.byId.get(s.state).exits.filter((x) => !x.off)[s.exit - 1]) : `state:${s.state}`; reveal([id], true); }} /></div>`
          : html`<p>The text doesn’t parse, so there is no diagram.</p>`)}
      </main>
      <${AuthorPanel} name=${name} isNew=${isNew} scope=${scope} authors=${authors} nodes=${nodes} inter=${inter} reload=${reload} dirty=${dirty} dock=${dock} setDock=${setDock} count=${count} offer=${offer} notices=${broken}
        here=${{ name: look.name, text: look.text, drop: sel ? () => { setSel(""); setRaw(null); } : null, suggestions }}
        save=${html`<button class="ow-btn oe-docksave" type="button" data-main=${why ? "false" : "true"} disabled=${!!why} aria-label=${saveWords} title=${why} onClick=${startSave}>Save</button>`} />
    </div></div>
    ${(saving || proposing) && html`<div class="hub-old">
      ${saving && html`<${SaveDialog} isNew=${isNew} name=${name} scope=${scope} next=${v.latest + 1} latest=${v.latest} text=${text} marks=${marksFound} running=${v.running} note=${note} setNote=${setNote} busy=${act.busy} error=${act.error} onSave=${save} onClose=${() => setSaving(false)} />`}
      ${proposing && html`<${ProposeDialog} name=${name} scope=${scope} note=${note} setNote=${setNote} findings=${findings} busy=${act.busy} error=${act.error} onSend=${propose} onClose=${() => setProposing(false)} />`}</div>`}
  </div>`;
}

function CheckWord({ current, problems }) {
  const k = !current ? "unknown" : problems.length ? "no" : "yes";
  return html`<span class="oe-light" data-v=${k}><i aria-hidden="true"></i>${{ unknown: "checking", no: "problem", yes: "passes" }[k]}</span>`;
}
