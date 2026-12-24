// SPDX-License-Identifier: GPL-2.0-or-later
// A careful reader and editor of the TOML a workflow is written in (spec 012). The text is the definition: every change
// rewrites only the bytes of what changed, so comments, order and quoting stay. hubd still checks every result. What this
// can't read or change safely throws, and the page says so and offers the TOML view. No imports: tests run it in node.

export class TomlError extends Error {}

const ESCAPES = { b: "\b", t: "\t", n: "\n", f: "\f", r: "\r", e: "\x1b", '"': '"', "\\": "\\" };

// ---- reading ----------------------------------------------------------------------------------------------------------
function reader(src) {
  let i = 0;
  const fail = (why) => { throw new TomlError(`line ${src.slice(0, i).split("\n").length}: ${why}`); };
  const ws = () => { while (src[i] === " " || src[i] === "\t") i++; };
  const comment = () => { if (src[i] === "#") while (i < src.length && src[i] !== "\n") i++; };
  // between the parts of an array: space, newlines and comments
  const gap = () => { for (;;) { ws(); comment(); if (src[i] === "\n" || src[i] === "\r") i++; else return; } };
  const eol = () => { ws(); comment(); if (src[i] === "\r") i++; if (i < src.length && src[i] !== "\n") fail("something follows on the line"); if (i < src.length) i++; };

  function escape() {
    const c = src[++i];
    if (c in ESCAPES) { i++; return ESCAPES[c]; }
    const n = c === "u" ? 4 : c === "U" ? 8 : c === "x" ? 2 : 0;
    if (!n) fail("an escape this can't read");
    const hex = src.slice(i + 1, i + 1 + n);
    if (hex.length !== n || !/^[0-9a-fA-F]+$/.test(hex)) fail("a broken escape");
    i += 1 + n;
    return String.fromCodePoint(parseInt(hex, 16));
  }
  function string() {
    const q = src[i], multi = src.startsWith(q + q + q, i);
    let out = "";
    i += multi ? 3 : 1;
    if (multi) { if (src[i] === "\r") i++; if (src[i] === "\n") i++; }
    for (;;) {
      if (i >= src.length) fail("a text that isn't closed");
      if (src[i] === q && (!multi || src.startsWith(q + q + q, i))) {
        if (!multi) { i++; return out; }
        // up to two quotes may end the text before its closing three
        while (src[i + 3] === q) { out += q; i++; }
        i += 3;
        return out;
      }
      if (q === '"' && src[i] === "\\") {
        let j = i + 1;
        while (src[j] === " " || src[j] === "\t" || src[j] === "\r") j++;
        if (multi && src[j] === "\n") { i = j; while (/[ \t\r\n]/.test(src[i] || "x")) i++; continue; }
        out += escape();
        continue;
      }
      if (!multi && src[i] === "\n") fail("a text that isn't closed");
      out += src[i++];
    }
  }
  function key() {
    const parts = [];
    for (;;) {
      ws();
      if (src[i] === '"' || src[i] === "'") parts.push(string());
      else {
        const m = /^[A-Za-z0-9_-]+/.exec(src.slice(i, i + 200));
        if (!m) fail("a key was expected");
        parts.push(m[0]);
        i += m[0].length;
      }
      ws();
      if (src[i] !== ".") return parts;
      i++;
    }
  }
  function value() {
    const c = src[i];
    if (c === '"' || c === "'") return string();
    if (c === "[") {
      const out = [];
      i++;
      for (;;) {
        gap();
        if (src[i] === "]") { i++; return out; }
        out.push(value());
        gap();
        if (src[i] === ",") i++;
        else if (src[i] !== "]") fail("a list that isn't closed");
      }
    }
    if (c === "{") {
      const out = {};
      i++;
      for (;;) {
        ws();
        if (src[i] === "}") { i++; return out; }
        const k = key();
        if (src[i] !== "=") fail("an = was expected");
        i++;
        ws();
        put(out, k, value(), fail);
        ws();
        if (src[i] === ",") i++;
        else if (src[i] !== "}") fail("an inline table that isn't closed");
      }
    }
    const m = /^[^\s,\]}#]+/.exec(src.slice(i, i + 80));
    const word = m ? m[0] : "";
    i += word.length;
    if (word === "true") return true;
    if (word === "false") return false;
    if (/^[+-]?(0|[1-9](_?\d)*)$/.test(word)) return Number(word.replaceAll("_", ""));
    if (/^[+-]?\d+(\.\d+)?([eE][+-]?\d+)?$/.test(word)) return Number(word);
    return fail(`a value this can't read: ${word.slice(0, 20)}`);
  }
  return { get at() { return i; }, set at(v) { i = v; }, ws, comment, eol, key, value, fail };
}

function put(into, path, v, fail) {
  let at = into;
  for (const k of path.slice(0, -1)) {
    if (!Object.hasOwn(at, k)) at[k] = {};
    at = at[k];
    if (!at || typeof at !== "object" || Array.isArray(at)) fail("a key is set twice");
  }
  const last = path[path.length - 1];
  if (Object.hasOwn(at, last)) fail(`${last} is set twice`);
  Object.defineProperty(at, last, { value: v, enumerable: true, writable: true, configurable: true });
}

// Every table with where it stands: {path, array, head, headEnd, end (after its last key's line), keys: [...]}.
function scan(src) {
  const r = reader(src);
  const tables = [{ path: [], array: false, head: 0, headEnd: 0, end: 0, keys: [] }];
  const lines = [];   // [start, kind] of every line that begins outside a value
  while (r.at < src.length) {
    const start = r.at;
    r.ws();
    const c = src[r.at];
    if (c === undefined || c === "\n" || c === "\r") { lines.push([start, "blank"]); r.eol(); continue; }
    if (c === "#") { lines.push([start, "comment"]); r.eol(); continue; }
    const t = tables[tables.length - 1];
    if (c === "[") {
      const array = src[r.at + 1] === "[";
      r.at += array ? 2 : 1;
      const path = r.key();
      if (!src.startsWith(array ? "]]" : "]", r.at)) r.fail("a table's name isn't closed");
      r.at += array ? 2 : 1;
      r.eol();
      lines.push([start, "head"]);
      tables.push({ path, array, head: start, headEnd: r.at, end: r.at, keys: [] });
      continue;
    }
    const path = r.key();
    if (src[r.at] !== "=") r.fail("an = was expected");
    r.at++;
    r.ws();
    const valStart = r.at, v = r.value(), valEnd = r.at;
    r.eol();
    lines.push([start, "key"]);
    t.keys.push({ path, name: path.join("."), value: v, lineStart: start, valStart, valEnd, lineEnd: r.at });
    t.end = r.at;
  }
  return { tables, lines };
}

const OFF = "# disabled", ON = "# end disabled";
const lineAt = (src, at) => { const e = src.indexOf("\n", at); return [src.slice(at, e < 0 ? src.length : e).replace(/\r$/, ""), e < 0 ? src.length : e + 1]; };

// The blocks switched off: comment lines between "# disabled" and "# end disabled". hubd doesn't read them.
function offRegions(src, lines) {
  const out = [];
  for (let n = 0; n < lines.length; n++) {
    const [start, kind] = lines[n];
    if (kind !== "comment" || lineAt(src, start)[0] !== OFF) continue;
    const body = [];
    for (let m = n + 1; m < lines.length && lines[m][1] === "comment"; m++) {
      const [text, next] = lineAt(src, lines[m][0]);
      if (text === ON) { out.push({ start, end: next, body: body.join("\n") + "\n", from: n, to: m }); n = m; break; }
      body.push(text.replace(/^# ?/, ""));
    }
  }
  return out;
}

export function parse(text) {
  const { tables, lines } = scan(text);
  const off = offRegions(text, lines);
  const inOff = new Set(off.flatMap((o) => { const a = []; for (let n = o.from; n <= o.to; n++) a.push(lines[n][0]); return a; }));
  const at = new Map(lines.map(([s], n) => [s, n]));
  const counts = new Map();
  tables.forEach((t, k) => {
    const id = JSON.stringify(t.path);
    t.index = counts.get(id) || 0;
    counts.set(id, t.index + 1);
    // the comments right above a header are its own: they move and go with it
    t.start = t.head;
    if (k) for (let n = at.get(t.head) - 1; n >= 0 && lines[n][1] === "comment" && !inOff.has(lines[n][0]); n--) t.start = lines[n][0];
  });
  tables.forEach((t, k) => {
    // comments straight under its last key are its own too, unless they stand above the next header
    const limit = k + 1 < tables.length ? tables[k + 1].start : text.length;
    let n = at.get(t.end);
    if (n !== undefined) while (n < lines.length && lines[n][1] === "comment" && lines[n][0] < limit && !inOff.has(lines[n][0])) { t.end = lineAt(text, lines[n][0])[1]; n++; }
    t.note = text.slice(t.start, t.head).split("\n").filter((l) => l.startsWith("#")).map((l) => l.replace(/^# ?/, "")).join("\n");
  });
  for (const o of off) {
    let n = o.from - 1;
    o.noteStart = o.start;
    while (n >= 0 && lines[n][1] === "comment" && !inOff.has(lines[n][0])) { o.noteStart = lines[n][0]; n--; }
    o.note = text.slice(o.noteStart, o.start).split("\n").filter((l) => l.startsWith("#")).map((l) => l.replace(/^# ?/, "")).join("\n");
    try { o.tables = scan(o.body).tables.slice(1); } catch { o.tables = []; }
  }
  return { text, tables, off: off.filter((o) => o.tables.length), data: build(tables) };
}

export function tableValues(t) {
  const out = {};
  for (const k of t.keys) put(out, k.path, k.value, (why) => { throw new TomlError(why); });
  return out;
}

function build(tables) {
  const root = {};
  const bad = (why) => { throw new TomlError(why); };
  const declared = new Set();
  for (const t of tables) {
    let at = root;
    t.path.forEach((k, n) => {
      const last = n === t.path.length - 1;
      if (last && t.array) {
        if (!Object.hasOwn(at, k)) at[k] = [];
        if (!Array.isArray(at[k])) bad(`${k} is both a list and a table`);
        at[k].push({});
      } else if (!Object.hasOwn(at, k)) at[k] = {};
      at = Array.isArray(at[k]) ? at[k][at[k].length - 1] : at[k];
      if (!at || typeof at !== "object") bad(`${k} is both a value and a table`);
    });
    if (!t.array && t.path.length) { if (declared.has(at)) bad(`[${t.path.join(".")}] is there twice`); declared.add(at); }
    for (const k of t.keys) put(at, k.path, k.value, bad);
  }
  return root;
}

// ---- writing values -------------------------------------------------------------------------------------------------
const basic = (s) => '"' + s.replace(/[\\"\x00-\x1f\x7f]/g, (c) => (c === "\n" ? "\\n" : c === "\t" ? "\\t" : c === '"' ? '\\"' : c === "\\" ? "\\\\" : "\\u" + c.charCodeAt(0).toString(16).padStart(4, "0"))) + '"';
const literalSafe = (s) => !s.includes("'''") && !s.endsWith("'") && !/[\x00-\x08\x0b-\x1f\x7f]/.test(s);

// old: the value's source before, whose quoting and layout are kept where they still fit.
export function writeString(s, old = "") {
  if (old.startsWith('"""') && !/\\[ \t]*\r?\n/.test(old)) {
    if (s.includes("\n")) return '"""\n' + s.replace(/\\/g, "\\\\").replace(/"""/g, '""\\"').replace(/"$/, '\\"').replace(/[\x00-\x08\x0b-\x1f\x7f]/g, (c) => "\\u" + c.charCodeAt(0).toString(16).padStart(4, "0")) + '"""';
  }
  if ((s.includes("\n") || old.startsWith("'''") || old.startsWith('"""')) && literalSafe(s)) return (s.includes("\n") ? "'''\n" : "'''") + s + "'''";
  if (old.startsWith("'") && !/['\n\x00-\x08\x0b-\x1f\x7f]/.test(s)) return `'${s}'`;
  return basic(s);
}
const bare = (k) => (/^[A-Za-z0-9_-]+$/.test(k) ? k : basic(k));

export function writeValue(v, old = "", indent = 0) {
  if (typeof v === "string") return writeString(v, old);
  if (typeof v === "boolean") return String(v);
  if (typeof v === "number") { if (!Number.isSafeInteger(v)) throw new TomlError("only whole numbers are written"); return String(v); }
  if (Array.isArray(v)) {
    const items = v.map((x) => writeValue(x));
    const one = `[${items.join(", ")}]`;
    if (!old.includes("\n") && (one.length + indent <= 120 || items.length < 2)) return one;
    if (old.includes("#")) throw new TomlError("the list has comments inside it");
    const pad = (/\n([ \t]+)/.exec(old) || [null, "  "])[1];
    const rows = [];
    for (const item of items) {
      const last = rows.length - 1;
      if (rows.length && (rows[last] + " " + item).length + 1 <= 110) rows[last] += ` ${item},`;
      else rows.push(`${pad}${item},`);
    }
    // the first row stays on the key's own line, as the files write it
    return old && !/^\[\s*\n/.test(old) ? `[${rows.map((r, n) => (n ? r : r.trimStart())).join("\n").replace(/,$/, "")}]` : `[\n${rows.join("\n")}\n]`;
  }
  if (v && typeof v === "object") {
    const parts = Object.entries(v).map(([k, x]) => `${bare(k)} = ${writeValue(x)}`);
    return parts.length ? `{ ${parts.join(", ")} }` : "{}";
  }
  throw new TomlError("that value can't be written");
}

// ---- changing the text ------------------------------------------------------------------------------------------------
const same = (a, b) => a.length === b.length && a.every((x, n) => x === b[n]);
const starts = (a, b) => a.length >= b.length && b.every((x, n) => x === a[n]);
export const findTable = (doc, path, index = 0) => doc.tables.find((t) => same(t.path, path) && t.index === index);
const splice = (text, a, b, put_) => text.slice(0, a) + put_ + text.slice(b);
// every result is read again: a change that broke the text never leaves this file
function checked(text) { parse(text); return text; }

// The block of one table, with the sub-tables that follow it ([state.x.manages.returns] after its entry).
export function blockOf(doc, table) {
  let end = table.end;
  for (let n = doc.tables.indexOf(table) + 1; table.path.length && n < doc.tables.length; n++) {
    const t = doc.tables[n];
    if (t.path.length > table.path.length && starts(t.path, table.path)) end = t.end; else break;
  }
  return { start: table.start, end };
}

// Adds a table's own block after `pos` (the end of another block, or of the text), a blank line between.
export function insertBlock(text, pos, block) {
  let before = text.slice(0, pos), after = text.slice(pos);
  const body = block.replace(/^\n+|\n+$/g, "") + "\n";
  if (before && !before.endsWith("\n")) before += "\n";
  const lead = !before || before.endsWith("\n\n") ? "" : "\n";
  const tail = !after || after.startsWith("\n") || after.startsWith("\r") ? "" : "\n";
  return checked(before + lead + body + tail + after);
}

// Removes blocks, each with the blank lines that set it apart.
export function removeSpans(text, spans) {
  let out = text;
  for (const { start, end } of [...spans].sort((a, b) => b.start - a.start)) {
    let a = start, b = end;
    const blank = /^(?:[ \t]*\r?\n)+/.exec(out.slice(b));
    if (blank) b += blank[0].length;
    if (b >= out.length) a = out.slice(0, a).replace(/(\r?\n)(?:[ \t]*\r?\n)+$/, "$1").length;
    out = splice(out, a, b, "");
  }
  return checked(out);
}

// Two blocks change places; what stands between and around them stays.
export function swapSpans(text, one, two) {
  const [a, b] = one.start < two.start ? [one, two] : [two, one];
  if (a.end > b.start) throw new TomlError("the two overlap");
  const nl = (s) => (s.endsWith("\n") ? s : s + "\n");
  const first = text.slice(a.start, a.end), second = text.slice(b.start, b.end);
  const moved = second.endsWith("\n") ? first : first.replace(/\r?\n$/, "");
  return checked(text.slice(0, a.start) + nl(second) + text.slice(a.end, b.start) + moved + text.slice(b.end));
}

// Sets one key of one table; undefined removes it. order: the keys as the hub writes them, for where a new one goes.
export function setKey(text, path, index, key, value, order = []) {
  const doc = parse(text);
  const t = findTable(doc, path, index);
  if (!t) {
    // a table that isn't written yet: a dotted or inline one is changed where it stands
    for (let cut = path.length - 1; cut >= 0; cut--) {
      const host = findTable(doc, path.slice(0, cut), cut === path.length - 1 ? index : 0);
      if (!host) continue;
      const rest = path.slice(cut);
      const inline = host.keys.find((k) => k.path.length <= rest.length && starts(rest, k.path));
      if (inline) {
        if (typeof inline.value !== "object" || Array.isArray(inline.value)) throw new TomlError(`${inline.name} isn't a table`);
        const next = structuredClone(inline.value);
        let at = next;
        for (const k of rest.slice(inline.path.length)) at = at[k] = at[k] || {};
        if (value === undefined) delete at[key]; else at[key] = value;
        const old = text.slice(inline.valStart, inline.valEnd);
        if (old.includes("#")) throw new TomlError("the table has comments inside it");
        return checked(splice(text, inline.valStart, inline.valEnd, writeValue(next)));
      }
      if (host.keys.some((k) => starts(k.path, rest))) throw new TomlError(`${rest.join(".")} is written with dotted keys`);
    }
    if (value === undefined) return text;
    if (doc.tables.some((x) => x.array && starts(path, x.path))) throw new TomlError(`[${path.join(".")}] can't be added inside a list entry`);
    // after the table it belongs to, or at the end
    const parent = findTable(doc, path.slice(0, -1));
    return insertBlock(text, parent ? parent.end : text.length, `[${path.map(bare).join(".")}]\n${bare(key)} = ${writeValue(value)}\n`);
  }
  const found = t.keys.find((k) => k.name === key);
  if (found) {
    if (value === undefined) {
      const out = splice(text, found.lineStart, found.lineEnd, "");
      // a table left with nothing but its header goes too, when it only held these keys
      const after = findTable(parse(out), path, index);
      if (path[path.length - 1] === "grant" && after && !after.keys.length && !after.note) return removeSpans(out, [after]);
      return checked(out);
    }
    if (JSON.stringify(found.value) === JSON.stringify(value)) return text;
    const old = text.slice(found.valStart, found.valEnd);
    return checked(splice(text, found.valStart, found.valEnd, writeValue(value, old, found.valStart - found.lineStart)));
  }
  if (value === undefined) return text;
  if (t.keys.some((k) => k.path[0] === key && k.path.length > 1)) throw new TomlError(`${key} is written with dotted keys`);
  const rank = (k) => { const n = order.indexOf(k); return n < 0 ? order.length : n; };
  const next = order.includes(key) ? t.keys.find((k) => rank(k.path[0]) > rank(key)) : null;
  const pos = next ? next.lineStart : t.keys.length ? t.keys[t.keys.length - 1].lineEnd : t.headEnd;
  const lead = pos && text[pos - 1] !== "\n" ? "\n" : "";
  return checked(splice(text, pos, pos, `${lead}${bare(key)} = ${writeValue(value, "", key.length + 3)}\n`));
}

// Switches blocks off by commenting them out, and on again, byte for byte.
export function disableSpan(text, span) {
  const body = text.slice(span.start, span.end).replace(/\n$/, "").split("\n").map((l) => (l ? `# ${l}` : "#"));
  return checked(splice(text, span.start, span.end, `${OFF}\n${body.join("\n")}\n${ON}\n`));
}
export function enableRegion(text, region) {
  const inner = text.slice(region.start, region.end).replace(/\n$/, "").split("\n").slice(1, -1);
  return checked(splice(text, region.start, region.end, inner.map((l) => l.replace(/^# ?/, "")).join("\n") + "\n"));
}

// A line diff (longest common run), for marking what changed in the TOML view: rows of {m: "" | "+" | "-", text}.
export function lineDiff(a, b) {
  const x = a.replace(/\n$/, "").split("\n"), y = b.replace(/\n$/, "").split("\n");
  let head = 0, tail = 0;
  while (head < x.length && head < y.length && x[head] === y[head]) head++;
  while (tail < x.length - head && tail < y.length - head && x[x.length - 1 - tail] === y[y.length - 1 - tail]) tail++;
  const p = x.slice(head, x.length - tail), q = y.slice(head, y.length - tail);
  const rows = x.slice(0, head).map((text) => ({ m: "", text }));
  if (p.length * q.length > 4e6) rows.push(...p.map((text) => ({ m: "-", text })), ...q.map((text) => ({ m: "+", text })));
  else {
    const m = Array.from({ length: p.length + 1 }, () => new Int32Array(q.length + 1));
    for (let i = p.length - 1; i >= 0; i--) for (let j = q.length - 1; j >= 0; j--) m[i][j] = p[i] === q[j] ? m[i + 1][j + 1] + 1 : Math.max(m[i + 1][j], m[i][j + 1]);
    for (let i = 0, j = 0; i < p.length || j < q.length;) {
      if (i < p.length && j < q.length && p[i] === q[j]) { rows.push({ m: "", text: p[i] }); i++; j++; }
      else if (i < p.length && (j === q.length || m[i + 1][j] >= m[i][j + 1])) rows.push({ m: "-", text: p[i++] });
      else rows.push({ m: "+", text: q[j++] });
    }
  }
  rows.push(...x.slice(x.length - tail).map((text) => ({ m: "", text })));
  return rows;
}
