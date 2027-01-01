// Unit test for opencode/.config/opencode/plugins/agent-guard.ts (the OpenCode agent-host guard plugin),
// run with bun: bun run tests/routing/test_opencode_agent_guard.ts. The plugin's one import that OpenCode
// itself provides (@opencode/plugin) is mocked; real temp Python guard scripts and a fake runner cover the
// hook contract, exit codes, fail-closed paths, workdir precedence, non-shell bypass and async behavior.
import assert from "node:assert/strict"
import { mock } from "bun:test"
import { chmodSync, mkdtempSync, readFileSync, rmSync, writeFileSync, existsSync } from "node:fs"
import { homedir, tmpdir } from "node:os"
import { join } from "node:path"
import { createRequire } from "node:module"
import { fileURLToPath } from "node:url"

const pluginFile = fileURLToPath(new URL("../../opencode/.config/opencode/plugins/agent-guard.ts", import.meta.url))
const require = createRequire(import.meta.url)
const root = mkdtempSync(join(tmpdir(), "opencode-agent-guard-test-"))

function script(name: string, source: string): string {
  const path = join(root, name)
  writeFileSync(path, source)
  chmodSync(path, 0o755)
  return path
}

const ALLOW = script("allow.py", "import sys\nsys.stdin.read()\nsys.exit(0)\n")
const DENY = script(
  "deny.py",
  "import sys\nsys.stdin.read()\nprint('agent host: rm -rf build (blocked by the agent-host guard)')\nsys.exit(2)\n",
)
const DENY_EMPTY = script("deny_empty.py", "import sys\nsys.stdin.read()\nsys.exit(2)\n")
const CRASH = script(
  "crash.py",
  "import sys\nsys.stdin.read()\nsys.stderr.write('guard exploded\\n')\nsys.exit(3)\n",
)
const TIMEOUT = script("timeout.py", "import sys, time\nsys.stdin.read()\ntime.sleep(5)\n")
const SIGNAL = script(
  "sigkill.py",
  "import os, signal, sys\nsys.stdin.read()\nos.kill(os.getpid(), signal.SIGTERM)\n",
)
const RECORD = script(
  "record.py",
  "import json, sys\np = sys.argv[1:]\ndata = sys.stdin.read()\n" +
    "open(" +
    JSON.stringify(join(root, "recorded.json")) +
    ", 'w').write(json.dumps({'args': p, 'stdin': data}))\n" +
    "sys.exit(0)\n",
)

type Call = { script: string; payload: any; timeoutMs: number }
type Fake = { result: any; calls: Call[]; throw?: Error; wait?: Promise<void> }
function fakeGuard(overrides: Partial<Fake> = {}): Fake {
  return {
    result: { status: 0, stdout: "", stderr: "", failure: null, signal: null, error: null },
    calls: [],
    ...overrides,
  }
}

function hookFor(fake: Fake, directory = "/repo", env: Record<string, string> = {}, timeoutMs = 1234) {
  const hooks: Record<string, (event: unknown) => Promise<void>> = {}
  let lookups = 0
  const guard = plugin.createGuard(
    async (scriptPath: string, payload: any, _env: any, timeout: number) => {
      fake.calls.push({ script: scriptPath, payload, timeoutMs: timeout })
      if (fake.wait) await fake.wait
      if (fake.throw) throw fake.throw
      return fake.result
    },
    async () => {
      lookups += 1
      return directory
    },
    env,
    timeoutMs,
  )
  hooks["execute.before"] = (event) => guard.before(event as never)
  return { hooks, lookups: () => lookups }
}

type Event = Partial<{ tool: string; input: Record<string, unknown>; sessionID: string }>
const before = (event: Event = {}) => ({ tool: "bash", input: { command: "ls" }, sessionID: "ses_1", ...event })

async function main() {
  mock.module("@opencode/plugin", () => ({ Plugin: { define: (definition: unknown) => definition } }))
  plugin = require(pluginFile)
  assert.equal(plugin.default.id, "agent-guard", "the default export is the V2 plugin definition")
  assert.deepEqual(Object.keys(plugin.default).sort(), ["id", "setup"])
  assert.equal(plugin.DEFAULT_GUARD, "/usr/local/lib/agent-guard/agent_guard.py")

  // install registers only the tool execute.before hook (never the mux-route session context hook)
  {
    const hooks: string[] = []
    const ctx = {
      location: { directory: "/repo" },
      tool: { hook: async (name: string) => void hooks.push("tool " + name) },
      session: { get: async () => ({ directory: "/repo" }) },
    }
    await plugin.install(ctx as never, async () => fakeGuard().result)
    assert.deepEqual(hooks, ["tool execute.before"])
  }

  // allow: exit 0 resolves; both V2 shell tool names are intercepted; payload is neutral opencode input
  {
    const fake = fakeGuard()
    const { hooks } = hookFor(fake, "/repo", { AGENT_GUARD_PATH: "/custom/guard.py" })
    await hooks["execute.before"](before({ tool: "bash", input: { command: "git status" } }))
    await hooks["execute.before"](before({ tool: "shell", input: { command: "ls -la" } }))
    await hooks["execute.before"](before({ tool: "Shell", input: { command: "pwd" } }))
    assert.equal(fake.calls.length, 3)
    assert.equal(fake.calls[0].script, "/custom/guard.py")
    assert.deepEqual(fake.calls[0].payload, { command: "git status", cwd: "/repo", harness: "opencode" })
    assert.deepEqual(fake.calls[1].payload, { command: "ls -la", cwd: "/repo", harness: "opencode" })
    assert.equal(fake.calls[0].timeoutMs, 1234)
  }

  // deny: exit 2 throws its stdout reason; empty stdout gets the fallback denial reason
  {
    const fake = fakeGuard({
      result: { status: 2, stdout: "agent host: secret read (blocked)\n", stderr: "", failure: null, signal: null, error: null },
    })
    const { hooks } = hookFor(fake)
    await assert.rejects(hooks["execute.before"](before()), /agent host: secret read \(blocked\)/)
    fake.result = { status: 2, stdout: "", stderr: "", failure: null, signal: null, error: null }
    await assert.rejects(hooks["execute.before"](before()), /agent guard denied the shell command/)
  }

  // any nonzero status other than 2 fails closed with the status and stderr detail
  {
    const fake = fakeGuard({
      result: { status: 3, stdout: "", stderr: "guard exploded\n", failure: null, signal: null, error: null },
    })
    const { hooks } = hookFor(fake)
    await assert.rejects(hooks["execute.before"](before()), /status 3.*guard exploded.*failing closed/s)
  }

  // spawn error, timeout/signal, missing failure and a thrown runner all fail closed
  {
    for (const [result, pattern] of [
      [{ status: null, stdout: "", stderr: "", failure: "spawn", signal: null, error: "spawn ENOENT" }, /could not be started.*ENOENT.*failing closed/s],
      [{ status: null, stdout: "", stderr: "", failure: "timeout", signal: "SIGTERM", error: "timed out" }, /timed out after 1234ms.*failing closed/s],
      [{ status: null, stdout: "", stderr: "", failure: "signal", signal: "SIGKILL", error: "killed" }, /signal SIGKILL.*failing closed/s],
      [{ status: null, stdout: "", stderr: "", failure: "missing", signal: null, error: "missing" }, /missing at .*guard\.py.*failing closed/s],
    ] as const) {
      const fake = fakeGuard({ result: result as any })
      const { hooks } = hookFor(fake, "/repo", { AGENT_GUARD_PATH: "/custom/guard.py" })
      await assert.rejects(hooks["execute.before"](before()), pattern)
    }
    const thrown = fakeGuard({ throw: new Error("boom") })
    const { hooks } = hookFor(thrown)
    await assert.rejects(hooks["execute.before"](before()), /agent guard failed: boom.*failing closed/s)
  }

  // non-shell tools are ignored completely; no guard run and no session directory lookup
  {
    const fake = fakeGuard()
    const { hooks, lookups } = hookFor(fake)
    for (const tool of ["read", "edit", "write", "patch", "subagent", "task", "webfetch", "mcp__github__create_issue"]) {
      await hooks["execute.before"](before({ tool, input: { path: "x" } }))
    }
    assert.equal(fake.calls.length, 0, "non-shell tools must not spawn the guard")
    assert.equal(lookups(), 0, "non-shell tools must not look up the session directory")
  }

  // workdir precedence: input.workdir, then input.cwd, then the session directory; empty strings fall through
  {
    const fake = fakeGuard()
    const { hooks, lookups } = hookFor(fake, "/repo")
    await hooks["execute.before"](before({ input: { command: "a", workdir: "/w" } }))
    await hooks["execute.before"](before({ input: { command: "b", cwd: "/c" } }))
    await hooks["execute.before"](before({ input: { command: "c", workdir: "/w", cwd: "/c" } }))
    await hooks["execute.before"](before({ input: { command: "d" } }))
    await hooks["execute.before"](before({ input: { command: "e", workdir: "", cwd: "" } }))
    assert.deepEqual(fake.calls.map((c) => c.payload.cwd), ["/w", "/c", "/w", "/repo", "/repo"])
    assert.equal(lookups(), 1, "the session directory lookup is cached and only needed without workdir/cwd")
  }

  // real temp guard: AGENT_GUARD_PATH override, --neutral argv, JSON stdin, harness "opencode"
  {
    const env = { ...process.env, AGENT_GUARD_PATH: RECORD }
    const guard = plugin.createGuard(plugin.runGuard, async () => "/repo", env)
    await guard.before(before({ input: { command: "echo hi", workdir: "/work" } }))
    const recorded = JSON.parse(readFileSync(join(root, "recorded.json"), "utf8"))
    assert.deepEqual(recorded.args, ["--neutral"])
    assert.deepEqual(JSON.parse(recorded.stdin), { command: "echo hi", cwd: "/work", harness: "opencode" })
  }

  // real guard scripts: allow, deny reason, empty deny fallback, nonzero crash
  {
    const allow = plugin.createGuard(plugin.runGuard, async () => "/repo", { ...process.env, AGENT_GUARD_PATH: ALLOW })
    await allow.before(before())
    const deny = plugin.createGuard(plugin.runGuard, async () => "/repo", { ...process.env, AGENT_GUARD_PATH: DENY })
    await assert.rejects(deny.before(before()), /agent host: rm -rf build/)
    const empty = plugin.createGuard(plugin.runGuard, async () => "/repo", { ...process.env, AGENT_GUARD_PATH: DENY_EMPTY })
    await assert.rejects(empty.before(before()), /agent guard denied the shell command/)
    const crash = plugin.createGuard(plugin.runGuard, async () => "/repo", { ...process.env, AGENT_GUARD_PATH: CRASH })
    await assert.rejects(crash.before(before()), /status 3.*guard exploded.*failing closed/s)
  }

  // real fail-closed cases: missing script, spawn failure (no python3), timeout, signal
  {
    const missing = script("missing-placeholder.py", "")
    rmSync(missing)
    const missingGuard = plugin.createGuard(plugin.runGuard, async () => "/repo", {
      ...process.env,
      AGENT_GUARD_PATH: missing,
    })
    await assert.rejects(missingGuard.before(before()), /missing at .*missing-placeholder\.py.*failing closed/s)

    const slow = plugin.createGuard(
      plugin.runGuard,
      async () => "/repo",
      { ...process.env, AGENT_GUARD_PATH: TIMEOUT },
      300,
    )
    const started = Date.now()
    await assert.rejects(slow.before(before()), /timed out after 300ms.*failing closed/s)
    assert.ok(Date.now() - started < 4_000, "the timeout ends the wait")

    const signaled = plugin.createGuard(plugin.runGuard, async () => "/repo", {
      ...process.env,
      AGENT_GUARD_PATH: SIGNAL,
    })
    await assert.rejects(signaled.before(before()), /signal SIGTERM.*failing closed/s)
  }

  // guardScript env override order; root-owned path when present, user fallback otherwise
  assert.equal(plugin.guardScript({ AGENT_GUARD_PATH: "/a" }), "/a")
  assert.equal(plugin.guardScript({ AGENT_GUARD_SCRIPT: "/b" }), "/b")
  assert.equal(plugin.guardScript({ AGENT_GUARD_PATH: "/a", AGENT_GUARD_SCRIPT: "/b" }), "/a")
  assert.equal(plugin.guardScript({ HOME: "/home/test" }), "/home/test/.agents/agent-guard/agent_guard.py")
  assert.equal(plugin.guardScript({}), join(homedir(), ".agents/agent-guard/agent_guard.py"))

  // runProcess itself: allow, deny, timeout/signal classification, missing binary spawn failure
  {
    const env = { PATH: process.env.PATH ?? "" }
    assert.deepEqual((await plugin.runProcess(["sh", "-c", "cat"], "hello", env, 5_000)).stdout, "hello")
    assert.equal((await plugin.runProcess(["sh", "-c", "exit 0"], "", env, 5_000)).status, 0)
    assert.equal((await plugin.runProcess(["sh", "-c", "exit 2"], "", env, 5_000)).status, 2)
    const timed = await plugin.runProcess(["sh", "-c", "sleep 5"], "", env, 300)
    assert.equal(timed.status, null)
    assert.equal(timed.failure, "timeout")
    const signaled = await plugin.runProcess(["sh", "-c", "kill -TERM $$"], "", env, 5_000)
    assert.equal(signaled.status, null)
    assert.equal(signaled.failure, "signal")
    assert.equal(signaled.signal, "SIGTERM")
    const spawnFail = await plugin.runProcess(["/nonexistent/agent-guard-binary"], "", env, 5_000)
    assert.equal(spawnFail.status, null)
    assert.equal(spawnFail.failure, "spawn")
  }

  // the hook awaits the asynchronous guard: it settles only after the runner resolves
  {
    let release!: () => void
    const gate = new Promise<void>((resolve) => void (release = resolve))
    let seen = false
    const fake = fakeGuard({
      wait: gate.then(() => void (seen = true)),
      result: { status: 2, stdout: "DENIED-ASYNC", stderr: "", failure: null, signal: null, error: null },
    })
    const { hooks } = hookFor(fake)
    let settled = false
    const call = hooks["execute.before"](before())
    void call.then(() => void (settled = true), () => void (settled = true))
    await new Promise((resolve) => setTimeout(resolve, 20))
    assert.equal(settled, false, "the hook waits for the asynchronous guard")
    release()
    await assert.rejects(call, /DENIED-ASYNC/)
    assert.equal(seen, true)
  }

  console.log("agent-guard plugin: all assertions passed")
}

let plugin: any
try {
  await main()
} finally {
  assert.equal(existsSync(root), true)
  rmSync(root, { recursive: true, force: true })
}
