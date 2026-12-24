// SPDX-License-Identifier: GPL-2.0-or-later
// pi's side of a hub session (specs/013-agent-harnesses). hubd writes a session's hooks, persona and prompt the way
// Claude Code takes them; this runs the same hooks at pi's matching events, holds a limited session to its tools, and
// writes back the status and transcript files hubd reads. hubd writes its settings to GLASSINE_PI_CONFIG.
//
// A limited session is default-deny: a tool call runs only if it is on the allowed list, reads inside its folders, or a
// hub hook said allow. A shell command runs only as the sandbox command the shell hook made of it. Anything this can't
// work out is refused, and if this can't start, pi exits before the first turn.
import { spawn } from "node:child_process";
import { appendFileSync, existsSync, mkdirSync, readFileSync, realpathSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, join, resolve, sep } from "node:path";

type Config = {
  settings?: string; // settings.json, as hubd writes it for Claude Code
  server: string; // the hub's tool server name
  url: string;
  sessionId: string;
  locked: boolean;
  allowed: string[]; // tools a limited session may call without a hook's say, by hubd's names
  readers: string[]; // Read, Grep, Glob: which of them it has
  roots: string[]; // where those may read
  marker?: string; // the secret a sandboxed command carries
  transcript?: string;
  status?: string;
  draft?: string; // exists while you have something typed
  context: string[]; // files of guidance to add, with their @imports
  skills?: string;
  question?: boolean;
  schema?: object; // a planner's or drafter's answer
  answer?: string;
  budget?: number;
};

type Verdict = { deny?: string; allow?: boolean; input?: Record<string, unknown>; output: string };

const QUESTION = "AskUserQuestion";
const PI_NAMES: Record<string, string> = { bash: "Bash", read: "Read", grep: "Grep", find: "Glob", ls: "Glob", edit: "Edit", write: "Write" };
const HOOK_SECONDS = 600;
const ODD_SPACES = /[\u00A0\u2000-\u200A\u202F\u205F\u3000]/;

export default function (pi: any) {
  const path = process.env.GLASSINE_PI_CONFIG;
  if (!path) return;
  const config: Config = JSON.parse(readFileSync(path, "utf8"));
  const serverPrefix = `mcp__${config.server.replace(/[^A-Za-z0-9_]/g, "_")}__`;
  const hubPrefix = `mcp__${config.server}__`;
  const hubName = (tool: string) => (tool.startsWith(serverPrefix) ? hubPrefix + tool.slice(serverPrefix.length) : (PI_NAMES[tool] ?? tool));
  let cwd = process.cwd();
  let resumed = false;
  let lastCtx: any;

  pi.registerMcpServer(config.server, {
    url: config.url,
    headers: { Authorization: "Bearer ${GLASSINE_HUB_MCP_TOKEN}" },
    exposure: "direct",
  });

  // --- hubd's hooks ----------------------------------------------------------------------------
  const settings = (): any => (config.settings ? JSON.parse(readFileSync(config.settings, "utf8")) : {});

  function run(command: string, event: object, seconds: number, signal?: AbortSignal): Promise<{ code: number; out: string; err: string }> {
    return new Promise((done) => {
      // Its own process group: ending a hook ends what it started, and hubd sees the question drop.
      const child = spawn("/bin/sh", ["-c", command], { cwd, detached: true, stdio: ["pipe", "pipe", "pipe"] });
      let out = "";
      let err = "";
      const kill = () => {
        try {
          process.kill(-child.pid!, "SIGKILL");
        } catch {}
      };
      const timer = seconds > 0 ? setTimeout(kill, Math.min(seconds * 1000, 2 ** 31 - 1)) : undefined;
      signal?.addEventListener("abort", kill, { once: true });
      child.stdout.on("data", (d) => (out += d));
      child.stderr.on("data", (d) => (err += d));
      child.stdin.on("error", () => {});
      child.on("error", (e) => done({ code: -1, out, err: String(e) }));
      child.on("close", (code) => {
        clearTimeout(timer);
        done({ code: code ?? -1, out, err });
      });
      child.stdin.end(JSON.stringify(event));
    });
  }

  // Claude Code's protocol: exit 2 blocks; JSON on stdout may allow, deny or change the input; anything else is silent.
  async function hooks(name: string, what: { tool?: string; input?: unknown; source?: string } = {}, signal?: AbortSignal): Promise<Verdict> {
    const verdict: Verdict = { output: "" };
    const event = { hook_event_name: name, session_id: config.sessionId, cwd, tool_name: what.tool, tool_input: what.input, source: what.source };
    for (const entry of settings().hooks?.[name] ?? []) {
      const subject = what.tool ?? what.source ?? "";
      if (entry.matcher && !new RegExp(`^(?:${entry.matcher})$`).test(subject)) continue;
      for (const hook of entry.hooks ?? []) {
        const { code, out, err } = await run(hook.command, { ...event, tool_input: verdict.input ?? what.input }, hook.timeout ?? HOOK_SECONDS, signal);
        if (code === 2) return { ...verdict, deny: err.trim() || "refused by the hub" };
        if (code !== 0) continue;
        let said: any;
        try {
          said = JSON.parse(out).hookSpecificOutput;
        } catch {
          verdict.output += out;
          continue;
        }
        const decision = said?.permissionDecision ?? said?.decision?.behavior;
        if (decision === "deny") return { ...verdict, deny: said.permissionDecisionReason ?? said.decision?.message ?? "refused by the hub" };
        if (decision === "allow") verdict.allow = true;
        verdict.input = said?.updatedInput ?? said?.decision?.updatedInput ?? verdict.input;
      }
    }
    return verdict;
  }

  const quietly = (name: string, what = {}) => hooks(name, what).catch(() => ({ output: "" }) as Verdict);

  // --- what a limited session may read -----------------------------------------------------------
  function real(path: string): string {
    // As pi resolves it (its path-utils): no leading @, ~ is home, odd spaces are spaces.
    let p = path.replace(new RegExp(ODD_SPACES, "g"), " ").replace(/^@/, "");
    if (p === "~" || p.startsWith("~/")) p = homedir() + p.slice(1);
    // Throws for one that isn't there: pi would try spellings of it, which could be links out.
    return realpathSync(resolve(cwd, p));
  }

  function outside(tool: string, input: any): string | undefined {
    const patterns = tool === "find" ? [input.pattern] : tool === "grep" ? [input.glob] : [];
    if (patterns.some((p) => typeof p === "string" && (p.includes("..") || p.startsWith("/") || p.startsWith("~"))))
      return "a pattern stays inside the folder it searches";
    try {
      const target = real(typeof input.path === "string" && input.path ? input.path : ".");
      const roots = config.roots.filter(existsSync).map((r) => realpathSync(r));
      if (roots.some((r) => target === r || target.startsWith(r + sep))) {
        // pi gets exactly what was checked, so its own reading of a path can't differ from this one. A name it would
        // change again is refused.
        if (ODD_SPACES.test(target)) return "a name this can't check";
        input.path = target;
        return undefined;
      }
    } catch {
      return "no such file or folder";
    }
    return "outside what this session may read";
  }

  async function gate(tool: string, input: any): Promise<string | undefined> {
    const name = hubName(tool);
    const said = await hooks("PreToolUse", { tool: name, input });
    if (said.deny) return said.deny;
    if (said.input) {
      for (const key of Object.keys(input)) delete input[key];
      Object.assign(input, said.input);
      delete input.run_in_background;
    }
    if (!config.locked) return undefined;
    if (name === "Bash")
      return said.allow && config.marker && String(input.command).startsWith(`GLASSINE_SANDBOX=${config.marker} `)
        ? undefined
        : "a shell command runs only in the hub's sandbox";
    if (PI_NAMES[tool] && ["Read", "Grep", "Glob"].includes(name)) return config.readers.includes(name) ? outside(tool, input) : `${name} isn't granted`;
    if (said.allow || config.allowed.includes(name)) return undefined;
    if (name === "StructuredOutput" && config.schema) return undefined;
    return `${name} isn't granted to this session`;
  }

  pi.on("tool_call", async (event: any) => {
    try {
      const why = await gate(event.toolName, event.input);
      if (why) return { block: true, reason: why };
    } catch (e) {
      return { block: true, reason: `the hub couldn't check this call: ${e}` };
    }
  });
  // Your own ! commands would run outside the sandbox.
  pi.on("user_bash", () => (config.locked ? { result: { output: "this session has no shell of its own", exitCode: 1, cancelled: false, truncated: false } } : undefined));
  pi.on("tool_result", async (event: any) => {
    await quietly(event.isError ? "PostToolUseFailure" : "PostToolUse", { tool: hubName(event.toolName), input: event.input });
  });

  // --- the session's turns -----------------------------------------------------------------------
  function guidance(file: string, seen = new Set<string>()): string {
    if (seen.has(file) || seen.size > 20 || !existsSync(file)) return "";
    seen.add(file);
    const text = readFileSync(file, "utf8");
    const imports = [...text.matchAll(/^@(\S+)\s*$/gm)].map((m) => guidance(resolve(dirname(file), m[1]), seen));
    return [`Contents of ${file}:\n\n${text}`, ...imports].filter(Boolean).join("\n\n");
  }

  pi.on("session_start", async (_event: any, ctx: any) => {
    cwd = ctx.cwd;
    lastCtx = ctx;
    resumed = ctx.sessionManager.getEntries().some((e: any) => e.type === "message");
    await quietly("SessionStart", { source: resumed ? "resume" : "startup" });
  });
  pi.on("before_agent_start", async (event: any) => {
    const said = await quietly("UserPromptSubmit");
    const added = config.context.map((f) => guidance(f)).filter(Boolean).join("\n\n");
    return {
      systemPrompt: added ? `${event.systemPrompt}\n\n${added}` : event.systemPrompt,
      message: said.output.trim() ? { customType: "glassine-hub", content: said.output.trim(), display: false } : undefined,
    };
  });
  pi.on("agent_settled", async () => {
    await quietly("Stop");
  });
  pi.on("session_before_compact", async () => {
    await quietly("PreCompact");
  });
  let watch: ReturnType<typeof setInterval> | undefined;
  pi.on("session_shutdown", async () => {
    clearInterval(watch);
    await quietly("SessionEnd");
  });

  // --- what hubd reads back ------------------------------------------------------------------------
  function write(file: string, text: string) {
    writeFileSync(`${file}.part`, text, { mode: 0o600 });
    renameSync(`${file}.part`, file);
  }

  const totals = { cost: 0, input: 0, output: 0 };
  try {
    const before = JSON.parse(readFileSync(config.status!, "utf8"));
    totals.cost = before.cost.total_cost_usd;
    totals.input = before.context_window.total_input_tokens;
    totals.output = before.context_window.total_output_tokens;
  } catch {}

  // What a tool call was about, for the page's conversation: the short fields hubd's history.py looks for, never what was written.
  function about(input: any) {
    const kept: Record<string, string> = {};
    for (const key of ["description", "command", "file_path", "path", "pattern", "query", "url", "title"]) {
      if (typeof input?.[key] === "string") kept[key] = input[key].slice(0, 200);
    }
    return kept;
  }

  pi.on("message_end", async (event: any, ctx: any) => {
    const message = event.message;
    if (message.role !== "user" && message.role !== "assistant") return;
    const content = typeof message.content === "string" ? [{ type: "text", text: message.content }] : message.content.filter((b: any) => b.type === "text" || b.type === "toolCall")
      .map((b: any) => (b.type === "text" ? { type: "text", text: b.text } : { type: "tool_use", name: String(b.name), input: about(b.arguments) }));
    if (config.transcript && content.length) {
      mkdirSync(dirname(config.transcript), { recursive: true, mode: 0o700 });
      appendFileSync(config.transcript, JSON.stringify({ type: message.role, message: { content }, timestamp: new Date().toISOString() }) + "\n", { mode: 0o600 });
    }
    const usage = message.usage;
    if (!usage) return;
    totals.cost += usage.cost?.total ?? 0;
    totals.input += (usage.input ?? 0) + (usage.cacheRead ?? 0) + (usage.cacheWrite ?? 0);
    totals.output += usage.output ?? 0;
    if (config.status)
      write(config.status, JSON.stringify({ cost: { total_cost_usd: totals.cost }, context_window: { total_input_tokens: totals.input, total_output_tokens: totals.output } }));
    if (config.budget && totals.cost > config.budget) ctx.abort();
  });

  // hubd types a message into the terminal only while nothing is typed there.
  function draft(ctx: any) {
    if (!config.draft || !ctx.hasUI) return;
    watch = setInterval(() => {
      try {
        if (asking || ctx.ui.getEditorText().trim()) writeFileSync(config.draft!, "");
        else rmSync(config.draft!, { force: true });
      } catch {}
    }, 250);
    watch.unref?.();
  }
  pi.on("session_start", async (_event: any, ctx: any) => draft(ctx));

  // --- questions ---------------------------------------------------------------------------------
  let asking = false;

  // The terminal's half of a full session's question: the card's is its PermissionRequest hook, and the first wins.
  async function terminal(questions: any[], ctx: any, signal: AbortSignal): Promise<Record<string, string> | undefined> {
    const answers: Record<string, string> = {};
    const own = "Type an answer";
    for (const q of questions) {
      const labels = (q.options ?? []).map((o: any) => o.label);
      let answer = await ctx.ui.select(q.question, [...labels, own], { signal });
      if (answer === own) answer = await ctx.ui.input(q.question, "", { signal });
      if (!answer) return undefined;
      answers[q.question] = answer;
    }
    return answers;
  }

  // `annotations` are the person's notes and the preview they chose, by question. `why` is what they said instead of answering.
  const answered = (answers: unknown, annotations?: unknown, why?: string) => ({
    content: [{ type: "text", text: answers ? JSON.stringify({ answers, ...(annotations ? { annotations } : {}) }) : why || "No answer. Carry on without it, and say that you did." }],
    details: {},
  });

  if (config.question)
    pi.registerTool({
      name: QUESTION,
      label: "Ask the maintainer",
      description: "Ask the person one or more questions, each with choices, and wait for the answer.",
      parameters: {
        type: "object",
        required: ["questions"],
        properties: {
          questions: {
            type: "array",
            minItems: 1,
            maxItems: 4,
            items: {
              type: "object",
              required: ["question", "options"],
              properties: {
                question: { type: "string" },
                header: { type: "string" },
                multiSelect: { type: "boolean" },
                options: { type: "array", items: { type: "object", required: ["label"], properties: { label: { type: "string" }, description: { type: "string" },
                  preview: { type: "string", description: "Optional: what choosing it gives, shown beside the choices, such as a diff, a snippet or a small text sketch. Only for a question with one answer." } } } },
              },
            },
          },
        },
      },
      async execute(_id: string, params: any, signal: AbortSignal, _update: unknown, ctx: any) {
        // A limited session's question is its card's alone: the hook in tool_call already put the answers in.
        if (config.locked) return answered(params.answers, params.annotations);
        asking = true;
        const card = new AbortController();
        const screen = new AbortController();
        signal?.addEventListener("abort", () => (card.abort(), screen.abort()), { once: true });
        try {
          await quietly("Notification");
          // Neither half ending with nothing may end the other's wait.
          const never = new Promise<never>(() => {});
          const fromCard = hooks("PermissionRequest", { tool: QUESTION, input: params }, card.signal).then((v) =>
            v.deny ? { answers: undefined, why: v.deny } : v.input?.answers ? { answers: v.input.answers, annotations: v.input.annotations } : never,
          );
          const fromScreen = ctx.hasUI ? terminal(params.questions, ctx, screen.signal).then((answers) => ({ answers })) : never;
          const said: { answers?: unknown; annotations?: unknown; why?: string } = await Promise.race([fromCard, fromScreen]);
          return answered(said.answers, said.annotations, said.why);
        } finally {
          asking = false;
          card.abort();
          screen.abort();
        }
      },
    });

  // --- skills and structured answers ---------------------------------------------------------------
  if (config.skills && config.locked && config.allowed.includes("Skill"))
    pi.registerTool({
      name: "Skill",
      label: "Skill",
      description: "Read one of the hub's skills by name.",
      parameters: { type: "object", required: ["skill"], properties: { skill: { type: "string" } } },
      async execute(_id: string, params: any) {
        const name = String(params.skill).split(":").pop()!;
        if (!/^[A-Za-z0-9_-]+$/.test(name)) throw new Error("no such skill");
        return { content: [{ type: "text", text: readFileSync(join(config.skills!, name, "SKILL.md"), "utf8") }], details: {} };
      },
    });

  if (config.schema && config.answer)
    pi.registerTool({
      name: "StructuredOutput",
      label: "Answer",
      description: "Give your final answer. Call this exactly once, when you are done.",
      parameters: config.schema,
      async execute(_id: string, params: any) {
        write(config.answer!, JSON.stringify({ structured_output: params, total_cost_usd: totals.cost }));
        return { content: [{ type: "text", text: "Answer recorded." }], details: {}, terminate: true };
      },
    });
}
