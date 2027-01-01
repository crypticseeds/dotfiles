// OpenCode server plugin (V2 plugin API, opencode 2.6.7): multiplexer routing through the shared routing core.
// A session hosted by Herdr Core (hc), the Herdr terminal UI or Rex runs its delegated agents and long or
// background jobs as visible children of that multiplexer, not through OpenCode's own.
//  - the `context` model-request hook appends the host's rules (`agent-route rules`) to the system prompt of
//    every model call, so they survive resume and compaction. Outside a host that is only the stacked-PR rule.
//  - the tool `execute.before` hook sends the `subagent` tool, `shell` calls, edit-capable calls (`edit`,
//    `write`, `patch`: the other-worktree protection lives in agent-route) and GitHub create_pull_request
//    tools through `agent-route check --neutral`, and fails the call with the routing message when it denies:
//    native subagents and background shell commands under a confirmed host (the message names the exact
//    visible command), and under an ambiguous or unverified host too (the message asks for a host repair
//    first). Quick foreground commands and ordinary edits outside a host never reach agent-route.
//  - failures: with host variables set (or a host seen earlier in the session), a failed host lookup or check
//    reads as `unverified`, and a native subagent or background command is denied with a repair message.
//    Only a session with no host indicators at all fails open.
//  - the host state comes from `agent-route state` once per session and five minutes; each call carries the
//    session ID (AGENT_ROUTE_SESSION_ID), so sessions sharing one OpenCode server keep separate host answers.
// Install: OpenCode loads every .ts file in ~/.config/opencode/plugins/ directly; no build step or package.
// Not a security boundary: a session with no host indicators fails open (no agent-route, a spawn error, a
// timeout or a crash allows the call). agent-route runs asynchronously, so the shared server's event loop is
// never blocked. The plugin's import of @opencode/plugin is provided by OpenCode itself.
import { execFile } from "node:child_process"
import { existsSync } from "node:fs"
import { homedir } from "node:os"
import { join } from "node:path"
import { Plugin } from "@opencode/plugin"

const ROUTE = join(homedir(), ".local", "bin", "agent-route")
const TTL_MS = 5 * 60_000
const TIMEOUT_MS = 25_000
const DELEGATION_TOOLS = new Set(["task", "subagent", "agent"])
const SHELL_TOOLS = new Set(["bash", "shell"])
const EDIT_TOOLS = new Set(["edit", "write", "patch"])
// A plain `gh pr create` is refused on every host (stack rule), so under no host only these reach agent-route.
const PR_CREATE = /\bpr\s+create\b/
const FALLBACK = "multiplexer routing: run it as a visible child of the multiplexer hosting this session"
// The same repair message agent-route gives when it cannot check a hosted session.
const REPAIR =
  "Multiplexer variables are set, but the host could not be checked (agent-route failed or timed out): this " +
  "delegated agent or background command may not run through your harness until the host is repaired. Run " +
  "`agent-mux --json` to see the evidence, then start the session from the terminal that should host it or " +
  "unset the stale variable. Quick foreground commands stay normal."

export type HostState = { host: string; evidence: string }
export type ToolEvent = { tool: string; input: Record<string, unknown>; sessionID: string }
export type ModelEvent = { system: { type: string; text?: string }[]; sessionID: string }
// status: agent-route's exit code (0 allow, 2 deny, 1 a crash), or null when it could not be run or timed out.
export type RunResult = { status: 0 | 1 | 2 | null; stdout: string }
export type Runner = (args: string[], options: { input?: string; sessionID: string }) => Promise<RunResult>
export type RoutingContext = {
  location: { directory?: string }
  tool: { hook(name: "execute.before", callback: (event: unknown) => Promise<void>): Promise<unknown> }
  session: {
    hook(name: "context", callback: (event: unknown) => Promise<void>): Promise<unknown>
    get(input: { sessionID: string }): Promise<{ directory?: string } | undefined>
  }
}

const FAILED: RunResult = { status: null, stdout: "" }
const NO_HOST: HostState = { host: "none", evidence: "none" }
const UNVERIFIED: HostState = { host: "unverified", evidence: "unverified" }

// runProcess: run a command without blocking the event loop, end after about timeoutMs, and report any exit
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

// runRoute: run agent-route with python3. Only a clean allow (0) or deny (2) is an answer; anything else FAILED.
const runRoute: Runner = async (args, { input, sessionID }) => {
  if (!existsSync(ROUTE)) return FAILED
  const result = await runProcess(["python3", ROUTE, ...args], input ?? "", { ...process.env, AGENT_ROUTE_SESSION_ID: sessionID }, TIMEOUT_MS)
  return result.status === 0 || result.status === 2 ? { status: result.status, stdout: result.stdout.trim() } : FAILED
}

function isBackground(input: Record<string, unknown>): boolean {
  return input.background === true || input.run_in_background === true || input.async === true
}

// needsCheck: whether this tool call must go through agent-route, given the session's host state.
export function needsCheck(tool: string, input: Record<string, unknown>, state: HostState): boolean {
  if (DELEGATION_TOOLS.has(tool) || EDIT_TOOLS.has(tool)) return state.evidence !== "none"
  if (SHELL_TOOLS.has(tool)) return state.evidence !== "none" || PR_CREATE.test(String(input.command ?? ""))
  return tool.includes("create_pull_request")
}

// uncheckedDenies: whether a failed check must still deny, because host variables say this session is hosted.
export function uncheckedDenies(tool: string, input: Record<string, unknown>, state: HostState): boolean {
  return state.evidence !== "none" && (DELEGATION_TOOLS.has(tool) || (SHELL_TOOLS.has(tool) && isBackground(input)))
}

// createRouting: the two hook bodies around one runner (the real agent-route, or a fake in tests). The host
// state and rules are kept per session, so sessions that share one OpenCode server never share an answer.
export function createRouting(run: Runner, directoryOf: (sessionID: string) => Promise<string | undefined>, env: NodeJS.ProcessEnv = process.env) {
  const seenHost = new Set<string>()
  const states = new Map<string, { value: HostState; at: number }>()
  const rules = new Map<string, { text: string; at: number }>()
  const directories = new Map<string, Promise<string | undefined>>()

  // A session with host variables set, or with a host seen earlier, is hosted: a failure reads as unverified.
  const hosted = (sessionID: string) =>
    Boolean(env.HC_TERMINAL_ID || env.REX_BLOCK || env.HERDR_ENV === "1") || seenHost.has(sessionID)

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

  function directory(sessionID: string): Promise<string | undefined> {
    let found = directories.get(sessionID)
    if (!found) {
      found = directoryOf(sessionID).catch(() => undefined)
      directories.set(sessionID, found)
    }
    return found
  }

  return {
    async system(event: ModelEvent): Promise<void> {
      const push = (text: string) => {
        if (text) event.system.push({ type: "text", text })
      }
      const hit = rules.get(event.sessionID)
      if (hit && Date.now() - hit.at < TTL_MS) return push(hit.text)
      try {
        const result = await run(["rules"], { sessionID: event.sessionID })
        if (result.status === 0) {
          rules.set(event.sessionID, { text: result.stdout, at: Date.now() })
          push(result.stdout)
        }
      } catch {
        // no rules this time; the next model call tries again
      }
    },

    async before(event: ToolEvent): Promise<void> {
      const tool = event.tool.toLowerCase()
      const input = event.input ?? {}
      const state = await hostState(event.sessionID)
      if (!needsCheck(tool, input, state)) return
      // agent-route resolves relative paths against cwd and protects the session's own worktree with it:
      // the shell tool's workdir first, an explicit cwd, then the session's directory.
      const own = [input.workdir, input.cwd].find((value) => typeof value === "string" && value)
      const cwd = typeof own === "string" ? own : await directory(event.sessionID)
      const result = await run(["check", "--neutral"], {
        input: JSON.stringify({ tool: event.tool, input, cwd }),
        sessionID: event.sessionID,
      })
      if (result.status === 2) throw new Error(result.stdout || FALLBACK)
      if (result.status === null && uncheckedDenies(tool, input, state)) throw new Error(REPAIR)
    },
  }
}

export function install(ctx: RoutingContext, run: Runner): Promise<[unknown, unknown]> {
  const routing = createRouting(run, async (sessionID) => (await ctx.session.get({ sessionID }))?.directory)
  return Promise.all([
    ctx.tool.hook("execute.before", (event) => routing.before(event as ToolEvent)),
    ctx.session.hook("context", (event) => routing.system(event as ModelEvent)),
  ])
}

export default Plugin.define({
  id: "mux-route",
  async setup(ctx) {
    await install(ctx as unknown as RoutingContext, runRoute)
  },
})
