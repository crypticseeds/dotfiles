// OpenCode server plugin (V2 plugin API, opencode 2.6.7): the agent-host command guard for shell calls.
// Every OpenCode shell call (`bash` / `shell`) is checked asynchronously against the root-owned guard:
//   python3 /usr/local/lib/agent-guard/agent_guard.py --neutral
// with JSON stdin {"command": ..., "cwd": ..., "harness": "opencode"}. Exit 0 allows; exit 2 denies and
// its stdout is the reason; every other outcome (missing script, spawn error, timeout, signal, other exit
// status, thrown runner) fails closed by throwing an Error so the shell call is blocked.
// Non-shell tools (read/edit/write/patch/subagent/MCP/web/etc) are never intercepted; the separate
// mux-route plugin owns multiplexer routing and both plugins coexist as independent OpenCode plugins.
// Install: OpenCode loads every .ts file in ~/.config/opencode/plugins/ directly; no build step or package.
import { execFile } from "node:child_process"
import { existsSync } from "node:fs"
import { homedir } from "node:os"
import { Plugin } from "@opencode/plugin"

export const DEFAULT_GUARD = "/usr/local/lib/agent-guard/agent_guard.py"
export const USER_GUARD = "~/.agents/agent-guard/agent_guard.py"
export const TIMEOUT_MS = 25_000
export const SHELL_TOOLS = new Set(["bash", "shell"])
const FALLBACK_DENY = "agent guard denied the shell command (no reason provided)"

export type GuardPayload = { command: string; cwd: string; harness: "opencode" }
export type Failure = "missing" | "spawn" | "timeout" | "signal" | null
export type RunResult = {
  status: number | null
  stdout: string
  stderr: string
  failure: Failure
  signal: string | null
  error: string | null
}
export type Runner = (
  script: string,
  payload: GuardPayload,
  env: NodeJS.ProcessEnv,
  timeoutMs: number,
) => Promise<RunResult>
export type ToolEvent = { tool: string; input: Record<string, unknown>; sessionID: string }
export type GuardContext = {
  location?: { directory?: string }
  tool: { hook(name: "execute.before", callback: (event: unknown) => Promise<void>): Promise<unknown> }
  session: { get(input: { sessionID: string }): Promise<{ directory?: string } | undefined> }
}

// guardScript: the installed root-owned guard, with explicit test overrides only.
export function guardScript(env: NodeJS.ProcessEnv = process.env): string {
  const explicit = env.AGENT_GUARD_PATH || env.AGENT_GUARD_SCRIPT
  if (explicit) return explicit
  if (existsSync(DEFAULT_GUARD)) return DEFAULT_GUARD
  return (env.HOME || homedir()) + "/.agents/agent-guard/agent_guard.py"
}

function errorText(error: unknown): string {
  if (error instanceof Error) return error.message
  return String(error)
}

// runProcess: run a command asynchronously without blocking the event loop, end after about timeoutMs,
// and report the exit status or a classified failure. A missing binary, a throw, a timeout or a signal
// never reads as success.
export function runProcess(
  command: string[],
  input: string,
  env: NodeJS.ProcessEnv,
  timeoutMs: number,
): Promise<RunResult> {
  return new Promise((resolve) => {
    let child: ReturnType<typeof execFile> | undefined
    const failed = (failure: Failure, error: string, signal: string | null = null, status: number | null = null) =>
      resolve({ status, stdout: "", stderr: "", failure, signal, error })
    try {
      child = execFile(
        command[0],
        command.slice(1),
        { encoding: "utf8", timeout: timeoutMs, maxBuffer: 8 * 1024 * 1024, env },
        (error, stdout, stderr) => {
          if (!error) {
            resolve({ status: 0, stdout: stdout ?? "", stderr: stderr ?? "", failure: null, signal: null, error: null })
            return
          }
          const code = typeof error.code === "number" ? error.code : null
          const signal = error.signal ?? null
          const killed = Boolean((error as { killed?: boolean }).killed)
          let failure: Failure = null
          if (killed) failure = "timeout"
          else if (signal) failure = "signal"
          else if (code === null) failure = "spawn"
          resolve({
            status: code,
            stdout: stdout ?? "",
            stderr: stderr ?? "",
            failure,
            signal,
            error: error.message,
          })
        },
      )
    } catch (error) {
      failed("spawn", errorText(error))
      return
    }
    child.stdin?.on("error", () => undefined) // the process may have exited before reading its input
    child.stdin?.end(input)
  })
}

// runGuard: real guard runner. Missing script and spawn failures are reported as failures (fail closed).
export const runGuard: Runner = async (script, payload, env, timeoutMs) => {
  if (!existsSync(script)) {
    return {
      status: null,
      stdout: "",
      stderr: "",
      failure: "missing",
      signal: null,
      error: `guard script not found: ${script}`,
    }
  }
  return runProcess(["python3", script, "--neutral"], JSON.stringify(payload), env, timeoutMs)
}

function failureReason(result: RunResult, script: string, timeoutMs: number): string {
  const suffix = " (failing closed; shell call blocked)"
  if (result.failure === "missing") {
    return `agent guard script missing at ${script}${suffix}`
  }
  if (result.failure === "timeout") {
    return `agent guard timed out after ${timeoutMs}ms${suffix}`
  }
  if (result.failure === "signal" || result.signal) {
    return `agent guard terminated by signal ${result.signal ?? "unknown"}${suffix}`
  }
  if (result.failure === "spawn") {
    return `agent guard could not be started (${result.error ?? "spawn error"})${suffix}`
  }
  if (result.status === null) {
    return `agent guard failed without an exit status${result.error ? ` (${result.error})` : ""}${suffix}`
  }
  const detail = result.stderr.trim() || result.error || ""
  return `agent guard exited with status ${result.status}${detail ? `: ${detail}` : ""}${suffix}`
}

// createGuard: the execute.before hook body around one runner (the real guard or a fake in tests).
// The session directory is looked up only when neither workdir nor cwd is supplied, and cached per session.
export function createGuard(
  run: Runner,
  directoryOf: (sessionID: string) => Promise<string | undefined>,
  env: NodeJS.ProcessEnv = process.env,
  timeoutMs: number = TIMEOUT_MS,
) {
  const directories = new Map<string, Promise<string | undefined>>()

  function directory(sessionID: string): Promise<string | undefined> {
    let found = directories.get(sessionID)
    if (!found) {
      found = directoryOf(sessionID).catch(() => undefined)
      directories.set(sessionID, found)
    }
    return found
  }

  return {
    async before(event: ToolEvent): Promise<void> {
      const tool = String(event.tool ?? "").toLowerCase()
      if (!SHELL_TOOLS.has(tool)) return
      const input = event.input ?? {}
      const own = [input.workdir, input.cwd].find((value) => typeof value === "string" && value)
      const cwd = typeof own === "string" ? own : ((await directory(event.sessionID)) ?? "")
      const payload: GuardPayload = {
        command: typeof input.command === "string" ? input.command : "",
        cwd,
        harness: "opencode",
      }
      const script = guardScript(env)
      let result: RunResult
      try {
        result = await run(script, payload, env, timeoutMs)
      } catch (error) {
        throw new Error(`agent guard failed: ${errorText(error)} (failing closed; shell call blocked)`)
      }
      if (result.status === 0) return
      if (result.status === 2) throw new Error(result.stdout.trim() || FALLBACK_DENY)
      throw new Error(failureReason(result, script, timeoutMs))
    },
  }
}

export function install(
  ctx: GuardContext,
  run: Runner,
  env: NodeJS.ProcessEnv = process.env,
  timeoutMs: number = TIMEOUT_MS,
): Promise<unknown> {
  const guard = createGuard(run, async (sessionID) => {
    const found = await ctx.session.get({ sessionID })
    return found?.directory ?? ctx.location?.directory
  }, env, timeoutMs)
  return ctx.tool.hook("execute.before", (event) => guard.before(event as ToolEvent))
}

export default Plugin.define({
  id: "agent-guard",
  async setup(ctx) {
    await install(ctx as unknown as GuardContext, runGuard)
  },
})
