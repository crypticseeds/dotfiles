// omp extension: multiplexer routing through the shared routing core (herdr/.local/bin/agent-route, which asks
// agent-mux for the host: none, herdr-app, herdr, rex, ambiguous or unverified). Inside Herdr Core, the Herdr TUI
// or Rex, delegated agents and long or background jobs run as visible multiplexer children, not as omp's own.
//  - before_agent_start appends the host's rules (`agent-route rules`) to the system prompt of every prompt, so
//    they survive resume and compaction. Outside a host that is only the stacked-PR rule.
//  - tool_call sends the `task` tool (omp's native subagent), bash, edit and write, and any MCP
//    create_pull_request tool through `agent-route check --neutral`, which blocks (with the reason returned to
//    the model as the tool error):
//      - under a verified or heuristic host: a native subagent, bash with `async: true`, a plain `gh pr create`,
//        a whole test suite or review run in the foreground, and (Herdr Core, Rex) changing into or editing
//        another worktree. The reason names the exact hc / herdr / rex / gh stack command;
//      - under an ambiguous or unverified host: the same calls with the repair text instead (no redirect, since
//        no host is confirmed);
//      - never a command that is a child operation of the session's own multiplexer (hc run / rex run ...).
//  - failures: with host variables set (HC_TERMINAL_ID, REX_BLOCK, HERDR_ENV), or a host seen earlier in this
//    session, a failed agent-route call (missing script, spawn error, timeout) still blocks a native subagent or
//    an async bash call with the repair text. Only a session with no host indicators at all fails open.
//  - the host state comes from `agent-route state` once per session and five minutes (agent-route caches per
//    terminal and session too), so the answer is reused instead of detected again on every call. Kimi is not
//    handled here: the kimi-advisor extension owns /kimi-advisor, /kimi-decompose and their gates.
// Install: regen-agent-host.sh copies this file to ~/.omp/agent/extensions/mux-route.ts (omp loads every .ts
// file in that directory; restart omp); elsewhere copy it by hand. Not a security boundary, and not covered:
// the `agent()` call inside omp's eval tool. The guard runs asynchronously (execFile with a callback, awaited),
// never with a blocking spawn*Sync.
import { execFile } from "node:child_process"
import { existsSync } from "node:fs"
import { homedir } from "node:os"
import { join } from "node:path"
import type { ExtensionAPI } from "@oh-my-pi/pi-coding-agent"

// $HOME first (like the kimi-advisor extension), resolved per call: under nono the stowed script is the same file
const routePath = (): string => join(process.env.HOME || homedir(), ".local", "bin", "agent-route")
const TTL_MS = 5 * 60_000
const TIMEOUT_MS = 25_000
const DELEGATION_TOOLS = new Set(["task", "subagent", "agent"])
const SHELL_TOOLS = new Set(["bash", "shell"])
const EDIT_TOOLS = new Set(["edit", "write"])
// A plain `gh pr create` is refused on every host (stack rule), so under no host only these reach agent-route.
const PR_CREATE = /\bpr\s+create\b/
const FALLBACK = "multiplexer routing: run it as a visible child of the multiplexer hosting this session"
// The same repair message agent-route gives when it cannot check a hosted session.
export const REPAIR =
  "Multiplexer variables are set, but the host could not be checked (agent-route failed or timed out): this " +
  "delegated agent or background command may not run through your harness until the host is repaired. Run " +
  "`agent-mux --json` to see the evidence, then start the session from the terminal that should host it or " +
  "unset the stale variable. Quick foreground commands stay normal."

export type HostState = { host: string; evidence: string }
export type RunResult = { status: 0 | 1 | 2 | null; stdout: string }
export type Runner = (args: string[], options: { input?: string; sessionID: string }) => Promise<RunResult>
export type ToolInput = { command?: string; async?: boolean; background?: boolean; run_in_background?: boolean; cwd?: string }

const FAILED: RunResult = { status: null, stdout: "" }
const NO_HOST: HostState = { host: "none", evidence: "none" }
const UNVERIFIED: HostState = { host: "unverified", evidence: "unverified" }
const isBackground = (input: ToolInput): boolean =>
  input.async === true || input.background === true || input.run_in_background === true
const indicators = (env: NodeJS.ProcessEnv): boolean =>
  Boolean(env.HC_TERMINAL_ID || env.REX_BLOCK || env.HERDR_ENV === "1")

// runProcess: run a command without blocking the event loop, end after about timeoutMs, and report its exit
// code. A command that cannot start or is killed by the timeout has status null.
export function runProcess(command: string[], input: string, env: NodeJS.ProcessEnv, timeoutMs: number): Promise<RunResult> {
  return new Promise((resolve) => {
    let child: ReturnType<typeof execFile> | undefined
    try {
      child = execFile(command[0], command.slice(1), { encoding: "utf8", timeout: timeoutMs, maxBuffer: 8 * 1024 * 1024, env },
        (error, stdout) => {
          const status = !error ? 0 : typeof error.code === "number" ? error.code : null
          resolve({ status: status as RunResult["status"], stdout: stdout ?? "" })
        })
    } catch {
      resolve(FAILED)
      return
    }
    child.stdin?.on("error", () => undefined) // the process may have exited before reading its input
    child.stdin?.end(input)
  })
}

// runRoute: run agent-route with python3 (under nono the stowed script has no execute right). Only a clean
// allow (0) or deny (2) is an answer; anything else FAILED.
const runRoute: Runner = async (args, { input, sessionID }) => {
  const route = routePath()
  if (!existsSync(route)) return FAILED
  const result = await runProcess(["python3", route, ...args], input ?? "", { ...process.env, AGENT_ROUTE_SESSION_ID: sessionID }, TIMEOUT_MS)
  return result.status === 0 || result.status === 2 ? { status: result.status, stdout: result.stdout.trim() } : FAILED
}

// needsCheck: whether this tool call must go through agent-route, given the session's host state.
export function needsCheck(tool: string, input: ToolInput, state: HostState): boolean {
  if (DELEGATION_TOOLS.has(tool) || EDIT_TOOLS.has(tool)) return state.evidence !== "none"
  if (SHELL_TOOLS.has(tool)) return state.evidence !== "none" || PR_CREATE.test(String(input.command ?? ""))
  return tool.includes("create_pull_request")
}

// uncheckedDenies: whether a failed check must still deny, because host variables say this session is hosted.
export function uncheckedDenies(tool: string, input: ToolInput, state: HostState): boolean {
  return state.evidence !== "none" && (DELEGATION_TOOLS.has(tool) || (SHELL_TOOLS.has(tool) && isBackground(input)))
}

// createRouting: the two hook bodies around one runner (the real agent-route, or a fake in tests). The host
// state and rules are kept per session, so sessions sharing one omp process never share an answer.
export function createRouting(run: Runner, env: NodeJS.ProcessEnv = process.env) {
  const seenHost = new Set<string>()
  const states = new Map<string, { value: HostState; at: number }>()
  const rules = new Map<string, { text: string; at: number }>()

  // A session with host variables set, or with a host seen earlier, is hosted: a failure reads as unverified.
  const hosted = (sessionID: string): boolean => indicators(env) || seenHost.has(sessionID)

  async function hostState(sessionID: string): Promise<HostState> {
    const hit = states.get(sessionID)
    if (hit && Date.now() - hit.at < TTL_MS) return hit.value
    let value = hosted(sessionID) ? UNVERIFIED : NO_HOST
    let answer = false
    try {
      const result = await run(["state"], { sessionID })
      const parsed = result.status === 0 ? JSON.parse(result.stdout) : null
      if (parsed && typeof parsed.host === "string" && typeof parsed.evidence === "string") {
        value = { host: parsed.host, evidence: parsed.evidence }
        answer = true
      }
    } catch {
      answer = false
    }
    if (value.evidence !== "none") seenHost.add(sessionID)
    if (answer) states.set(sessionID, { value, at: Date.now() }) // a failure is not cached: the next call retries
    return value
  }

  return {
    async rulesFor(sessionID: string): Promise<string> {
      const hit = rules.get(sessionID)
      if (hit && Date.now() - hit.at < TTL_MS) return hit.text
      try {
        const result = await run(["rules"], { sessionID })
        if (result.status === 0) {
          rules.set(sessionID, { text: result.stdout, at: Date.now() })
          return result.stdout
        }
      } catch {
        // no rules this time; the next prompt tries again
      }
      return ""
    },

    async before(tool: string, rawInput: Record<string, unknown>, cwd: string | undefined, sessionID: string): Promise<string | undefined> {
      const input = (rawInput ?? {}) as ToolInput
      const state = await hostState(sessionID)
      if (!needsCheck(tool, input, state)) return undefined
      const result = await run(["check", "--neutral"], {
        input: JSON.stringify({ tool, input, cwd }),
        sessionID,
      })
      if (result.status === 2) return result.stdout || FALLBACK
      if (result.status === null && uncheckedDenies(tool, input, state)) return REPAIR
      return undefined
    },
  }
}

export default function muxRoute(omp: ExtensionAPI): void {
  const routing = createRouting(runRoute)
  // the session id when omp exposes it in the context; one bucket otherwise
  const sessionOf = (ctx: unknown): string => {
    const manager = (ctx as { sessionManager?: { getSessionId?: () => string } } | undefined)?.sessionManager
    return manager?.getSessionId?.() || "default"
  }

  omp.on("before_agent_start", async (event, ctx) => {
    const text = await routing.rulesFor(sessionOf(ctx))
    return text ? { systemPrompt: [...event.systemPrompt, text] } : undefined
  })

  omp.on("tool_call", async (event, ctx) => {
    const name = event.toolName.toLowerCase()
    if (![...DELEGATION_TOOLS, ...SHELL_TOOLS, ...EDIT_TOOLS].includes(name) && !name.includes("create_pull_request")) return undefined
    // no early return for a missing agent-route: runRoute reports it as failed, and a hosted session's native
    // subagent or async bash call is then denied with the repair text (uncheckedDenies)
    // agent-route resolves relative paths against cwd and protects the session's own worktree with it
    const reason = await routing.before(name, event.input as Record<string, unknown>, (event.input as ToolInput)?.cwd ?? ctx.cwd, sessionOf(ctx))
    return reason ? { block: true, reason } : undefined
  })
}
