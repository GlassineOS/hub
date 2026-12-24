// SPDX-License-Identifier: GPL-2.0-or-later
// Worktrees (spec 015): every worktree and ended session in one list, what takes the space, and the rules that clear it by
// themselves. Keeping something is the exception. Drawn as the board OrgStorage. The hub looks at each one again before it removes it.
import { html, useState, useEffect, useMemo, useRef } from "../vendor/preact-htm.js";
import { api, post, hash, count, useAct, useLoad, usePhone, whenAgo, Transcript } from "../app.js";
import { sessionHref } from "./frame.js";
import { AGES, DAY, DAYS, FLOOR, GROUPS, RULES, ageOf, byAge, daysWords, forecast, gb, planned, sum, ticks } from "./storagecalc.js";

const SHOWN = 40;
const RULE_WHY = { done: "its pull request was finished", pushed: "it’s on GitHub and unused", open: "it was unused for long", work: "it was unused for long; its work was saved", files: "it was unused for long; its large files were lost", session: "it ended long ago", size: "the size limit" };
const PR = { OPEN: "open", MERGED: "merged", CLOSED: "closed" };
const ENDED = { interrupted: "Interrupted", you: "Ended by you", ended: "Ended by you", finished: "Finished" };
const inWords = (at, now) => { const d = Math.ceil((at - now) / DAY); return d <= 0 ? "at the next clean-up" : d === 1 ? "in 1 day" : `in ${d} days`; };
const clock = (t) => new Date(t * 1000).toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
const things = (n) => count(n, "item");
export const fateWords = (x, now, on) => (x.group === "inuse" ? "In use" : x.group === "kept" ? "Kept" : x.group === "look" ? (x.where === "elsewhere" && x.state !== "files" && x.state !== "unknown" ? "Stays: outside the work folder" : "Stays until you decide") : `${on ? "Goes" : "Would go"} ${inWords(x.due.at, now)}${x.due.by === "size" ? ", for the size limit" : ""}`);
export function onlyHere(x) { const w = { commits: "commit", changes: "changed file", files: "other file" }; return x.only_here.map((o) => `${count(o.count, w[o.what] || o.what)}${o.what === "files" ? ` (${gb(o.bytes)})` : ""}`).join(", "); }
export const jobWords = (r, items) => `${r.removed.length} removed, ${gb(r.freed)} freed.${r.failed.length ? ` ${r.failed.length} stayed: ${r.failed.slice(0, 3).map((f) => `${(items.find((x) => x.id === f.id) || {}).name || "one"}, ${f.error}`).join("; ")}${r.failed.length > 3 ? "; and more" : ""}.` : ""}`;
const Chev = () => html`<i class="ag-chev" aria-hidden="true"></i>`;

// --- the charts: one tooltip under each, for the pointer and the keyboard, and the same numbers as a table ---
function Chart({ title, note, legend, table, children }) {
  return html`<figure class="sg-fig"><figcaption><b>${title}</b>${note && html`<span class="ow-small ow-soft">${note}</span>`}</figcaption>${children}
    ${legend && html`<ul class="sg-legend">${legend.map(([k, l]) => html`<li key=${k}><i data-k=${k} aria-hidden="true"></i>${l}</li>`)}</ul>`}
    <details class="sg-table"><summary>As a table</summary><table><thead><tr>${table.head.map((h) => html`<th key=${h}>${h}</th>`)}</tr></thead><tbody>${table.rows.map((r) => html`<tr key=${r[0]}>${r.map((c, n) => (n ? html`<td>${c}</td>` : html`<th scope="row">${c}</th>`))}</tr>`)}</tbody></table></details></figure>`;
}

function Disk({ disk, rows }) {
  const mine = sum(rows), goes = sum(rows.filter((x) => x.group === "now")), other = Math.max(0, disk.total - disk.free - mine);
  const parts = [["now", "Goes next", goes], ["stays", "Other worktrees", mine - goes], ["other", "Everything else on the disk", other], ["free", "Free", disk.free]];
  const share = (n) => `${Math.round((n / disk.total) * 100)}%`;
  return html`<${Chart} title="The disk" note=${`${gb(disk.free)} of ${gb(disk.total)} free`} legend=${parts.map(([k, l]) => [k, l])} table=${{ head: ["", "Size", "Share"], rows: parts.map(([, l, n]) => [l, gb(n), share(n)]) }}>
    <div class="sg-bar" role="img" aria-label=${parts.map(([, l, n]) => `${l} ${gb(n)}, ${share(n)}`).join("; ")}>${parts.filter((p) => p[2] > 0).map(([k, l, n]) => html`<i key=${k} data-k=${k} style=${`flex-grow: ${n / disk.total}`} title=${`${gb(n)} · ${l}`}>${n / disk.total > .14 ? gb(n) : ""}</i>`)}</div><//>`;
}

const H = 150;
function Ages({ rows, now, age, setAge }) {
  const data = byAge(rows, now), axis = ticks(Math.max(...data.map((x) => x.goes + x.later + x.stays))), top = axis[axis.length - 1] || 1;
  const kinds = [["goes", "now", "Goes next"], ["later", "later", "Goes later"], ["stays", "stays", "Stays"]];
  const [at, setAt] = useState(null), all = (r) => r.goes + r.later + r.stays;
  const most = data.reduce((a, r) => (all(r) > all(a) ? r : a)), d = at === null ? (age === null ? most : data[age]) : data[at];
  return html`<${Chart} title="When they were last used" note="Choose a column to list only those" legend=${kinds.map(([, k, l]) => [k, l])} table=${{ head: ["Last used", "Items", "Goes next", "Goes later", "Stays"], rows: data.map((r) => [r.label, r.count, gb(r.goes), gb(r.later), gb(r.stays)]) }}>
    <div class="sg-cols" style=${`height: ${H + 26}px`}>${axis.map((t) => html`<span key=${t} class="sg-tick" style=${`bottom: ${26 + (t / top) * H}px`}>${gb(t)}</span>`)}
      <div class="sg-plot">${data.map((r, n) => html`<button key=${r.label} type="button" aria-pressed=${age === n ? "true" : "false"} aria-label=${`Last used: ${r.label}. ${things(r.count)}, ${gb(r.goes + r.later + r.stays)}, ${gb(r.goes)} goes next`}
        onClick=${() => setAge(age === n ? null : n)} onPointerEnter=${() => setAt(n)} onPointerLeave=${() => setAt(null)} onFocus=${() => setAt(n)} onBlur=${() => setAt(null)}>
        <span class="sg-stack">${kinds.filter(([f]) => r[f] > 0).reverse().map(([f, k]) => html`<i key=${k} data-k=${k} style=${`height: ${Math.max(2, (r[f] / top) * H)}px`}></i>`)}</span><span>${r.label}</span></button>`)}</div></div>
    <p class="sg-tip" aria-live="polite">${d === most ? "The most: " : ""}<b>${gb(all(d))}</b> in ${things(d.count)}, last used ${d.words}${d.goes ? html` · <b>${gb(d.goes)}</b> goes next` : ""}</p><//>`;
}

const PAD = 52;
function Trend({ past, ahead, limit, now }) {
  const W = usePhone() ? 330 : 520;
  const old = past.map((p) => [Math.round((Date.parse(`${p.day}T12:00:00Z`) / 1000 - now) / DAY), p.total]).filter(([d]) => d < 0 && d >= -30);
  const line = [...old, ahead[0]], all = [...line, ...ahead], from = Math.min(line[0][0], -7), to = ahead[ahead.length - 1][0];
  const axis = ticks(Math.max(...all.map((p) => p[1]), limit || 0)), top = axis[axis.length - 1] || 1;
  const x = (d) => PAD + ((d - from) / (to - from)) * (W - PAD - 10), y = (v) => 10 + (1 - v / top) * (H - 10);
  const path = (pts) => pts.map(([d, v], n) => `${n ? "L" : "M"}${x(d).toFixed(1)} ${y(v).toFixed(1)}`).join("");
  const [at, setAt] = useState(null), points = [...old, ...ahead], near = at === null ? null : points.reduce((a, p) => (Math.abs(p[0] - at) < Math.abs(a[0] - at) ? p : a));
  const day = (d) => (d === 0 ? "Now" : new Date((now + d * DAY) * 1000).toLocaleDateString(undefined, { month: "short", day: "numeric" }));
  const move = (e) => { const b = e.currentTarget.getBoundingClientRect(); setAt(from + (((e.clientX - b.left) / b.width * W - PAD) / (W - PAD - 10)) * (to - from)); };
  const key = (e) => { const step = { ArrowLeft: -1, ArrowRight: 1 }[e.key]; if (step) { e.preventDefault(); setAt(Math.min(to, Math.max(from, (near ? near[0] : 0) + step))); } };
  const end = ahead[ahead.length - 1];
  return html`<${Chart} title="The next 30 days" note="With the rules as set above, if nothing new came" legend=${[["line", "Until now"], ["later", "With these rules"]]} table=${{ head: ["Day", "Size"], rows: points.filter((p) => p[0] % 5 === 0).map(([d, v]) => [day(d), gb(v)]) }}>
    <svg class="sg-line" viewBox=${`0 0 ${W} ${H + 24}`} role="img" tabindex="0" aria-label=${`${gb(ahead[0][1])} now, ${gb(end[1])} in 30 days with these rules`} onPointerMove=${move} onPointerLeave=${() => setAt(null)} onKeyDown=${key} onBlur=${() => setAt(null)}>
      ${axis.map((t) => html`<g key=${t}><line class="sg-grid" x1=${PAD} x2=${W - 10} y1=${y(t)} y2=${y(t)} /><text x=${PAD - 8} y=${y(t) + 4} text-anchor="end">${gb(t)}</text></g>`)}
      ${limit > 0 && html`<line class="sg-limit" x1=${PAD} x2=${W - 10} y1=${y(limit)} y2=${y(limit)} /><text x=${PAD + 4} y=${y(limit) - 5}>Limit ${gb(limit)}</text>`}
      ${old.length > 0 && html`<path class="sg-was" d=${path(line)} />`}<path class="sg-will" d=${path(ahead)} />
      <circle class="sg-dot" cx=${x(end[0])} cy=${y(end[1])} r="4.5" />
      ${[from, 0, to].map((d) => html`<text key=${d} x=${x(d)} y=${H + 19} text-anchor=${d === to ? "end" : d === from ? "start" : "middle"}>${day(d)}</text>`)}
      ${near && html`<line class="sg-cross" x1=${x(near[0])} x2=${x(near[0])} y1="8" y2=${H} /><circle class="sg-dot" data-k=${near[0] < 0 ? "line" : "later"} cx=${x(near[0])} cy=${y(near[1])} r="5" />`}
    </svg><p class="sg-tip" aria-live="polite">${near ? html`<b>${gb(near[1])}</b> ${near[0] === 0 ? "now" : `on ${day(near[0])}`}` : html`<b>${gb(end[1])}</b> in 30 days, ${gb(ahead[0][1])} now`}</p><//>`;
}

// --- the rules ------------------------------------------------------------------------------------
function Rules({ v, policy, set, changed, rows, act, reload }) {
  const [open, setOpen] = useState(false), now = v.now, goes = rows.filter((x) => x.group === "now"), loses = goes.filter((x) => x.state === "files").length, risky = goes.filter((x) => x.state === "work").length, forgets = goes.filter((x) => x.state === "session").length;
  const save = (on) => act.run(async () => { await post("storage/policy", { ...policy, on }); set(null); reload(); });
  const what = [goes.length ? `${things(goes.length)} and ${gb(sum(goes))} go at the ${v.policy.on ? "next" : "first"} clean-up` : "Nothing goes right now", risky ? `${risky} of them with work that is only here, saved first` : "", loses ? `${loses} of them lose files too large to save` : "", forgets ? `${count(forgets, "conversation")} deleted for good` : ""].filter(Boolean).join(" · ");
  return html`<section class="ow-group sg-rules" data-on=${v.policy.on ? "true" : "false"}><h2>Cleaning up by itself</h2>
    <div class="sg-lead"><p><b>${v.policy.on ? "On" : "Off"}</b> <span class="ow-soft">${v.policy.on ? (v.next_run ? `Next ${clock(v.next_run)}` : "Every 6 hours") : "Nothing is removed until you turn it on"}${v.last_run ? `. Last time ${count(v.last_run.count, "item")}, ${gb(v.last_run.bytes)}` : ""}</span></p>
      <p>${what}</p>
      <div class="ow-acts">${v.policy.on && changed && html`<button class="ow-btn" data-main="true" type="button" disabled=${act.busy} onClick=${() => save(true)}>Save the rules</button>`}
        ${v.policy.on ? html`<button class="ow-btn" data-plain="true" type="button" disabled=${act.busy} onClick=${() => save(false)}>Turn off</button>` : html`<button class="ow-btn" data-main="true" type="button" disabled=${act.busy || !v.scanned_at} onClick=${() => save(true)}>Turn on with these rules</button>`}
        ${changed && html`<button class="ow-back" type="button" onClick=${() => set(null)}>Undo changes</button>`}
        <button class="ow-back" type="button" aria-expanded=${open ? "true" : "false"} onClick=${() => setOpen(!open)}>${open ? "Hide the rules" : "Change the rules"}</button></div></div>
    ${open && html`<ul class="sg-rule">${RULES.map(([state, key, name, after]) => { const mine = rows.filter((x) => x.state === state && !x.kept); return html`<li key=${key}><label for=${`sg-${key}`}><b>${name}</b><span class="ow-small ow-soft">${things(mine.length)}${mine.some((x) => x.size) ? `, ${gb(sum(mine))}` : ""}</span></label>
        <span><select id=${`sg-${key}`} class="ag-select" value=${String(policy[key])} onChange=${(e) => set({ ...policy, [key]: e.target.value === "null" ? null : Number(e.target.value) })}>${[...new Set([...DAYS, policy[key]])].map((n) => html`<option key=${String(n)} value=${String(n)} selected=${n === policy[key]}>${daysWords(n)}</option>`)}</select><small>${policy[key] === null ? "stays until you remove it" : after}</small></span></li>`; })}
      <li><label for="sg-max"><b>Size limit</b><span class="ow-small ow-soft">Over it, the longest unused go first, except what is set to Never</span></label><span><input id="sg-max" class="ag-input" type="number" min="1" max="100000" placeholder="No limit" value=${policy.max_gb ?? ""} onInput=${(e) => set({ ...policy, max_gb: Number(e.target.value) > 0 ? Math.min(100000, Math.round(Number(e.target.value))) : null })} /><small>GB for all worktrees</small></span></li>
      <li><label for="sg-else"><b>Worktrees outside the work folder</b><span class="ow-small ow-soft">${things(rows.filter((x) => x.where === "elsewhere").length)} you made somewhere else</span></label><span class="sg-check"><input id="sg-else" type="checkbox" checked=${policy.elsewhere} onChange=${(e) => set({ ...policy, elsewhere: e.target.checked })} /><small>The rules count for them too</small></span></li></ul>
      <p class="ag-foot ow-small ow-soft">Whatever you keep, whatever is in use and whatever was used in the last ${FLOOR} days always stays. Work that is only here is saved before its worktree goes, and you can put it back for 90 days.</p>`}
    ${v.last_run && v.last_run.failed.length > 0 && html`<details class="sg-table sg-left"><summary>${things(v.last_run.failed.length)} stayed last time</summary><ul>${v.last_run.failed.map((f) => html`<li key=${f.name}><b class="ow-mono">${f.name}</b> ${f.error}</li>`)}</ul></details>`}
  </section>`;
}

// --- one item --------------------------------------------------------------------------------------
function Conversation({ s, act, onRead, match }) {
  const resume = () => act.run(async () => { await post("agents/resume_past", { id: s.id }); location.hash = sessionHref(s.name).slice(1); });
  return html`<li><span><b class="ow-mono">${s.name}</b><small>${[s.persona, s.number ? `${s.repo}#${s.number}` : s.repo, s.running ? "Running" : `${ENDED[s.outcome] || "Ended"}${s.ended ? ` ${whenAgo(s.ended)}` : ""}`, s.turns ? count(s.turns, "turn") : ""].filter(Boolean).join(" · ")}</small>${match ? html`<small>… ${match}</small>` : s.last && html`<small>“${s.last}”</small>`}</span>
    <span class="ow-acts">${s.running ? html`<a class="ow-btn" data-plain="true" href=${sessionHref(s.name)}>Open</a>` : s.transcript ? html`<button class="ow-btn" data-plain="true" type="button" onClick=${() => onRead(s)}>Read</button><button class="ow-btn" data-plain="true" type="button" disabled=${act.busy} onClick=${resume}>Resume</button>` : html`<small>Its transcript is gone</small>`}</span></li>`;
}

function Item({ x, v, open, setOpen, picked, pick, act, remove, onRead, matches, confirm }) {
  const keep = () => act.run(() => post("storage/keep", { ids: [x.id], keep: !x.kept }));
  const repos = x.repos.length ? [...new Set(x.repos.map((r) => r.repo))].join(", ") : x.where === "none" ? "No worktree" : "Only files";
  return html`<li class="sg-item" data-open=${open ? "true" : "false"} data-g=${x.group}>
    <div class="sg-row"><label class="sg-pick"><input type="checkbox" aria-label=${`Choose ${x.name}`} checked=${picked} onChange=${pick} /></label>
      <button class="sg-main" type="button" aria-expanded=${open ? "true" : "false"} onClick=${setOpen}>
        <span><b>${x.name}</b><small>${repos}${x.sessions.length ? ` · ${count(x.sessions.length, "session")}` : ""} · ${x.blocked ? "Something in it can’t be saved, so it can’t be removed" : x.why}</small></span>
        <span class="sg-when"><span data-g=${x.group}>${fateWords(x, v.now, v.policy.on)}</span><small>Used ${whenAgo(x.used)}</small></span><b class="sg-size">${x.size ? gb(x.size) : "–"}</b><${Chev} /></button>
      <button class="ow-btn sg-keep" data-plain="true" type="button" aria-pressed=${x.kept ? "true" : "false"} disabled=${act.busy} onClick=${keep}>${x.kept ? "Kept" : "Keep"}</button></div>
    ${open && html`<div class="sg-open">
      ${x.repos.length > 0 && html`<section><h3>Worktree${x.repos.length > 1 ? "s" : ""}</h3><ul class="ag-runs">${x.repos.map((r) => html`<li key=${r.repo + r.branch}><span><b>${r.repo}</b> <span class="ow-mono">${r.branch === "HEAD" ? "no branch" : r.branch}</span></span><small>${r.pr ? html`<a href=${`https://github.com/GlassineOS/${encodeURIComponent(r.repo)}/pull/${r.pr.number}`} target="_blank" rel="noopener">#${r.pr.number}</a> ${PR[r.pr.state] || ""}` : "No pull request"}${r.dirty ? `, ${count(r.dirty, "changed file")}` : ""}${r.unpushed ? `, ${count(r.unpushed, "commit")} not on GitHub` : ""}</small></li>`)}</ul></section>`}
      <section><h3>Space</h3><p>${x.size ? html`${gb(x.size)}, ${gb(x.rebuildable)} of it can be rebuilt` : "Only a record and its conversation"}</p>${x.path && html`<p class="ow-mono ow-small sg-path">${x.path}</p>`}${x.only_here.length > 0 && html`<p><b>Only here:</b> ${onlyHere(x)}</p>`}${x.kept && x.kept.why && html`<p><b>Kept because:</b> ${x.kept.why}</p>`}</section>
      ${x.sessions.length > 0 && html`<section class="ag-wide"><h3>Sessions</h3><ul class="sg-talks">${x.sessions.map((s) => html`<${Conversation} key=${s.id || s.name} s=${s} act=${act} onRead=${onRead} match=${matches && matches[s.id]} />`)}</ul></section>`}
      ${confirm ? html`<div class="ag-wide">${confirm}</div>` : html`<div class="ow-acts ag-wide"><button class="ow-btn" type="button" disabled=${act.busy || Boolean(x.kept || x.blocked)} onClick=${() => remove([x])}>Remove…</button>${x.kept && html`<span class="ow-small ow-soft">You keep it. Press Kept to let it go first.</span>`}${x.blocked && !x.kept && html`<span class="ow-small ow-soft">It can’t be removed here. In the way: ${x.blocked}</span>`}</div>`}</div>`}</li>`;
}

function Confirm({ rows, stay, act, onDone, onClose }) {
  const [forget, setForget] = useState(rows.every((x) => x.where === "none")), [lose, setLose] = useState(false);
  const running = rows.filter((x) => x.state === "inuse"), files = rows.filter((x) => x.state === "files"), works = rows.filter((x) => x.only_here.length && x.state !== "files"), frees = sum(rows.filter((x) => lose || x.state !== "files")), talks = rows.reduce((a, x) => a + x.sessions.length, 0), only = rows.every((x) => x.where === "none");
  const head = useRef();
  useEffect(() => { head.current.focus(); }, []);
  const go = () => act.run(async () => onDone(await post("storage/remove", { ids: rows.map((x) => x.id), stop: running.length > 0, forget, lose_files: lose })));
  return html`<section class="sg-confirm" role="alertdialog" aria-label="Remove"><h3 ref=${head} tabindex="-1">Remove ${rows.length === 1 ? rows[0].name : things(rows.length)}${frees ? ` and free ${gb(frees)}` : ""}?</h3>
    ${running.length > 0 && html`<p><b>It’s in use.</b> Its session is stopped first.</p>`}
    ${stay > 0 && html`<p>${things(stay)} of the chosen ${stay === 1 ? "stays" : "stay"}: kept, in use, or with something in it that can’t be saved.</p>`}
    ${works.length > 0 && html`<p>${things(works.length)} ${works.length === 1 ? "has" : "have"} work that is only here. It’s saved first, and you can put it back for 90 days.</p>`}
    ${files.length > 0 && html`<label class="sg-opt"><input type="checkbox" checked=${lose} onChange=${(e) => setLose(e.target.checked)} /><span><b>Also delete files too large to save</b><small>${files.map((x) => `${x.name}: ${onlyHere(x)}`).slice(0, 4).join("; ")}. Without this, ${files.length === 1 ? "it stays" : "those stay"}.</small></span></label>`}
    ${talks > 0 && html`<label class="sg-opt"><input type="checkbox" checked=${forget} disabled=${only} onChange=${(e) => setForget(e.target.checked)} /><span><b>Delete ${count(talks, "conversation")} for good</b><small>${only ? "That’s all there is here. It can’t be put back." : "Otherwise it can still be read and resumed. Once deleted, it can’t be put back."}</small></span></label>`}
    <div class="ow-acts"><button class="ow-btn" data-main="true" type="button" disabled=${act.busy} onClick=${go}>Remove</button><button class="ow-btn" data-plain="true" type="button" onClick=${onClose}>Cancel</button></div></section>`;
}

// --- the page ------------------------------------------------------------------------------------------
const SORTS = [["due", "What goes first"], ["size", "Largest"], ["old", "Longest unused"], ["new", "Latest used"], ["name", "Name"]];
// What goes at the next clean-up goes together, so there the largest come first.
const when = (x) => (!x.due ? 1e12 : x.due.now ? 0 : x.due.at);
const SORT = { due: (a, b) => when(a) - when(b) || b.size - a.size, size: (a, b) => b.size - a.size, old: (a, b) => a.used - b.used, new: (a, b) => b.used - a.used, name: (a, b) => a.name.localeCompare(b.name) };
export function StoragePage({ query }) {
  const got = useLoad(() => api("storage"), [], 5000), act = useAct(got.reload), d = got.data;
  const [draft, setDraft] = useState(null), [group, setGroup] = useState((query && query.show) || "all"), [age, setAge] = useState(null), [words, setWords] = useState((query && query.find) || ""), [found, setFound] = useState(null), [sort, setSort] = useState("due");
  const [open, setOpen] = useState(null), [picked, setPicked] = useState({}), [asking, setAsking] = useState(null), [told, setTold] = useState(null), [reading, setReading] = useState(null), [most, setMost] = useState(SHOWN);
  useEffect(() => { const w = words.trim(); if (w.length < 3) { setFound(null); return undefined; } const t = setTimeout(() => post("agents/past_search", { words: w }).then(setFound).catch(() => setFound(null)), 400); return () => clearTimeout(t); }, [words]);
  const now = Math.floor(Date.now() / 1000), policy = draft || (d && d.policy);
  const rows = useMemo(() => (d ? planned(d.items, policy, now) : []), [d, policy]);
  if (!d) return html`<div class="ow"><main class="ow-main"><h1>Worktrees</h1>${got.error ? html`<p class="fr-err" role="alert">They can’t be read: ${got.error} <button class="ow-back" onClick=${got.reload}>Try again</button></p>` : html`<p class="ow-soft">Loading…</p>`}</main></div>`;
  const v = { ...d, now }, typed = words.trim().toLowerCase(), matches = found && found.matches;
  const says = (x) => !typed || [x.name, x.path, x.why, ...x.repos.flatMap((r) => [r.repo, r.branch, r.pr ? `#${r.pr.number}` : ""]), ...x.sessions.flatMap((s) => [s.name, s.persona, ENDED[s.outcome]])].join(" ").toLowerCase().includes(typed) || (matches && x.sessions.some((s) => matches[s.id]));
  const base = rows.filter((x) => says(x) && (age === null || ageOf(x, now) === age)), list = base.filter((x) => group === "all" || x.group === group).sort(SORT[sort]);
  const chosen = list.filter((x) => picked[x.id]), changed = Boolean(draft) && JSON.stringify(draft) !== JSON.stringify(d.policy);
  // Many at once never stops a session: one in use goes only by itself.
  const goable = chosen.filter((x) => !x.kept && !x.blocked && (x.state !== "inuse" || chosen.length === 1));
  const keepAll = (keep) => act.run(async () => { await post("storage/keep", { ids: chosen.map((x) => x.id), keep }); setPicked({}); });
  const removed = (r) => { setAsking(null); setPicked({}); setTold(r.job ? null : jobWords(r, d.items)); };
  const restore = (r) => act.run(async () => { await post("storage/restore", { id: r.id }); setTold(`${r.name} is back where it was.`); });
  const asked = asking && html`<${Confirm} rows=${asking} stay=${Math.max(0, chosen.length - asking.length)} act=${act} onDone=${removed} onClose=${() => setAsking(null)} />`;
  return html`<div class="ow"><main class="ow-main sg-page">
    ${reading && html`<${Transcript} id=${reading.id} name=${reading.name} onClose=${() => setReading(null)} />`}
    <div class="ow-head"><div><h1>Worktrees</h1><p class="ow-soft">${d.scanned_at ? html`${gb(sum(rows))} in ${count(rows.filter((x) => x.where !== "none").length, "worktree folder")}, ${gb(d.disk.free)} free on the disk. ${d.scanning ? "Looking again…" : html`Looked ${whenAgo(d.scanned_at)}. <button class="ow-back" type="button" onClick=${() => act.run(() => post("storage/scan"))}>Look again</button>`}` : "Looking at every worktree for the first time. This takes a minute or two."}</p></div>
      <input class="ow-find" type="search" aria-label="Find by name, repository, or words in a conversation" placeholder="Name or words said" value=${words} onInput=${(e) => { setWords(e.target.value); setMost(SHOWN); }} /></div>
    ${d.job && html`<p role="status">Removing ${d.job.done} of ${d.job.of}…</p>`}
    ${!d.job && d.last_job && now - d.last_job.at < 600 && html`<p class="ag-told" role="status">${jobWords(d.last_job, d.items)}</p>`}
    ${(act.error || told) && html`<p class="ag-told" data-bad=${act.error ? "true" : null} role=${act.error ? "alert" : "status"}>${act.error || told}</p>`}
    <${Rules} v=${v} policy=${policy} set=${setDraft} changed=${changed} rows=${rows} act=${act} reload=${got.reload} />
    ${d.scanned_at && html`<section class="sg-charts" aria-label="What takes the space"><${Disk} disk=${d.disk} rows=${rows} /><${Ages} rows=${rows} now=${now} age=${age} setAge=${(n) => { setAge(n); setMost(SHOWN); }} /><${Trend} past=${d.by_day} ahead=${forecast(rows, now)} limit=${policy.max_gb ? policy.max_gb * 1e9 : 0} now=${now} /></section>`}
    <section class="ow-group sg-list"><div class="sg-tools"><div role="group" aria-label="Show" class="sg-chips">${[["all", "All"], ...GROUPS].map(([k, l]) => { const n = k === "all" ? base.length : base.filter((x) => x.group === k).length; return html`<button key=${k} type="button" data-g=${k} aria-pressed=${group === k ? "true" : "false"} onClick=${() => { setGroup(k); setMost(SHOWN); }}>${l} <span>${n}</span></button>`; })}${age !== null && html`<button type="button" aria-pressed="true" onClick=${() => setAge(null)}>Used: ${AGES[age][0]} ×</button>`}</div>
        <label class="ow-small">Order <select class="ag-select" value=${sort} onChange=${(e) => setSort(e.target.value)}>${SORTS.map(([k, l]) => html`<option key=${k} value=${k} selected=${k === sort}>${l}</option>`)}</select></label></div>
      <div class="sg-do"><label class="sg-pick"><input type="checkbox" aria-label="Choose all in this list" checked=${list.length > 0 && list.every((x) => picked[x.id])} onChange=${(e) => setPicked(e.target.checked ? Object.fromEntries(list.map((x) => [x.id, true])) : {})} /></label>
        <span>${chosen.length ? `${things(chosen.length)}, ${gb(sum(chosen))}` : `Choose all ${list.length}`}</span>
        ${chosen.length > 0 && html`<span class="ow-acts"><button class="ow-btn" data-plain="true" type="button" disabled=${act.busy} onClick=${() => keepAll(true)}>Keep</button>${chosen.some((x) => x.kept) && html`<button class="ow-btn" data-plain="true" type="button" disabled=${act.busy} onClick=${() => keepAll(false)}>Don’t keep</button>`}<button class="ow-btn" type="button" disabled=${act.busy || !goable.length} onClick=${() => setAsking(goable)}>Remove…</button></span>`}</div>
      ${asking && !(asking.length === 1 && open === asking[0].id) && asked}
      <ul class="sg-items">${list.slice(0, most).map((x) => html`<${Item} key=${x.id} x=${x} v=${v} open=${open === x.id} setOpen=${() => setOpen(open === x.id ? null : x.id)} picked=${Boolean(picked[x.id])} pick=${() => setPicked((was) => ({ ...was, [x.id]: !was[x.id] }))} act=${act} matches=${matches} onRead=${setReading} remove=${setAsking}
        confirm=${asking && open === x.id && asking.length === 1 && asking[0].id === x.id ? asked : null} />`)}</ul>
      ${list.length === 0 && html`<p class="ag-foot ow-soft">Nothing here.</p>`}
      ${list.length > most && html`<p class="ag-foot"><button class="ow-btn" data-plain="true" type="button" onClick=${() => setMost(most + 100)}>Show ${Math.min(100, list.length - most)} more of ${list.length - most}</button></p>`}</section>
    ${d.removed.length > 0 && html`<details class="ow-loose sg-gone"><summary>Removed lately · ${d.removed.length}</summary><ul>${d.removed.map((r) => html`<li key=${r.id}><b>${r.name}</b><span class="ow-small ow-soft">${clock(r.at)} · ${r.by === "you" ? "by you" : `by the rules: ${RULE_WHY[r.rule] || r.rule}`} · ${gb(r.size)}</span>${r.saved ? html`<button class="ow-btn" data-plain="true" type="button" disabled=${act.busy} title=${`Until ${clock(r.until)}`} onClick=${() => restore(r)}>Put back</button>` : html`<span class="ow-small ow-soft">Gone for good</span>`}</li>`)}</ul></details>`}
  </main></div>`;
}
