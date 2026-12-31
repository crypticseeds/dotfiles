// omp extension: runs the shared agent guard (agent_guard.py, installed root-owned by
// templates/agent-permissions/regen-agent-host.sh) on every bash tool call, before it runs.
// Install: regen-agent-host.sh copies this file to ~/.omp/agent/extensions/agent-guard.ts (omp loads every
// .ts file in that directory; restart omp). Uses omp's `tool_call` extension event: returning
// { block: true, reason } stops the call and returns the reason to the model as the tool error.
// The guard runs asynchronously (node's execFile with a callback, never a blocking spawn*Sync), so omp's
// event loop is free while the python process works; the handler awaits the exit code.
// Fails closed: a missing guard, a spawn error, a timeout or any exit code other than 0 (allow) and 2
// (deny) blocks the call. (omp itself also blocks when a handler throws or exceeds toolCallTimeoutMs, 30 s.)
// Not covered: omp's python/eval-style tools, which are not the bash tool. ~/.omp is user-writable, so
// an agent running as that user can remove this file; omp has no managed (root-owned) extension path.
import { execFile } from "node:child_process"
import { existsSync } from "node:fs"
import type { ExtensionAPI } from "@oh-my-pi/pi-coding-agent"

const GUARD = "/usr/local/lib/agent-guard/agent_guard.py"
const TIMEOUT_MS = 25_000
const FALLBACK = "agent guard: denied (the guard exited without a reason)"

export type GuardResult = { status: 0 | 1 | 2 | null; stdout: string; stderr: string }

// runGuard: `python3 agent_guard.py --neutral` with the neutral payload on stdin. status is the exit code, or
// null when the process could not start or was killed by the timeout.
export function runGuard(payload: string, timeoutMs = TIMEOUT_MS): Promise<GuardResult> {
  return new Promise((resolve) => {
    let child: ReturnType<typeof execFile> | undefined
    try {
      child = execFile("python3", [GUARD, "--neutral"], { encoding: "utf8", timeout: timeoutMs, maxBuffer: 8 * 1024 * 1024 },
        (error, stdout, stderr) => {
          const status = !error ? 0 : typeof error.code === "number" ? error.code : null
          resolve({ status: status as GuardResult["status"], stdout: stdout ?? "", stderr: stderr ?? "" })
        })
    } catch {
      resolve({ status: null, stdout: "", stderr: "agent guard: could not start python3" })
      return
    }
    child.stdin?.on("error", () => undefined) // the process may have exited before reading its input
    child.stdin?.end(payload)
  })
}

// decide: the tool_call answer for one guard run.
export function decide(run: GuardResult): { block: true; reason: string } | undefined {
  if (run.status === 0) return undefined
  if (run.status === 2 && run.stdout.trim()) return { block: true, reason: run.stdout.trim() }
  if (run.status === null) {
    return { block: true, reason: `agent guard: could not run ${GUARD} (${run.stderr.trim() || "spawn error or timeout"}), failing closed` }
  }
  return { block: true, reason: `agent guard: exit ${run.status}: ${run.stderr.trim() || FALLBACK}` }
}

export default function agentGuard(omp: ExtensionAPI): void {
  omp.on("tool_call", async (event, ctx) => {
    if (event.toolName !== "bash") return undefined
    if (!existsSync(GUARD)) {
      return { block: true, reason: `agent guard: ${GUARD} is missing, failing closed (run regen-agent-host.sh)` }
    }
    const input = event.input as { command?: string; cwd?: string }
    const run = await runGuard(JSON.stringify({ command: String(input.command ?? ""), cwd: input.cwd ?? ctx.cwd, harness: "omp" }))
    return decide(run)
  })
}
