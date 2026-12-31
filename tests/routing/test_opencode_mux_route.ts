// Unit test for opencode/.config/opencode/plugins/mux-route.ts (the OpenCode mux-route plugin), run with bun,
// the only tooling it needs: bun run tests/routing/test_opencode_mux_route.ts. The plugin's one import that
// OpenCode itself provides (@opencode/plugin) is mocked, agent-route is replaced by a recording fake, and the
// hooks are called the way OpenCode's `tool` and `session` hook domains would.
import assert from "node:assert/strict"
import { mock, setSystemTime } from "bun:test"
import { createRequire } from "node:module"
import { fileURLToPath } from "node:url"

const pluginFile = fileURLToPath(new URL("../../opencode/.config/opencode/plugins/mux-route.ts", import.meta.url))
const require = createRequire(import.meta.url)

type Call = { args: string[]; stdin: any; sessionID: string }
type Fake = {
  state: { host: string; evidence: string }
  rules: string
  denyFor: (call: Call) => boolean
  stateFails: boolean
  checkFails: boolean
  calls: Call[]
}

function fakeRoute(overrides: Partial<Fake> = {}): Fake {
  return { state: { host: "none", evidence: "none" }, rules: "Pull requests are always stacked.", denyFor: () => false,
    stateFails: false, checkFails: false, calls: [], ...overrides }
}

const FAILED = { status: null, stdout: "" }

// install: hooks fed by the plugin around a fake agent-route, with the server's host variables `env`.
function install(fake: Fake, env: Record<string, string> = {}, directory = "/repo") {
  const hooks: Record<string, (event: unknown) => Promise<void>> = {}
  const routing = plugin.createRouting(async (args, options) => {
    const call = { args, stdin: options.input ? JSON.parse(options.input) : null, sessionID: options.sessionID }
    fake.calls.push(call)
    if (args[0] === "state") return fake.stateFails ? FAILED : { status: 0, stdout: JSON.stringify(fake.state) }
    if (args[0] === "rules") return { status: 0, stdout: fake.rules }
    if (fake.checkFails) return FAILED
    return fake.denyFor(call) ? { status: 2, stdout: "REDIRECT: run it as a visible child" } : { status: 0, stdout: "" }
  }, async () => directory, env)
  hooks["execute.before"] = (event) => routing.before(event as never)
  hooks.context = (event) => routing.system(event as never)
  return hooks
}

type Event = Partial<{ tool: string; input: Record<string, unknown>; sessionID: string }>
const before = (event: Event = {}) => ({ tool: "shell", input: {}, sessionID: "ses_1", ...event })
const BG = { command: "npm test", background: true }
const deniesNative = (c: Call) => c.stdin.tool === "subagent" || c.stdin.input.background === true
const checks = (fake: Fake) => fake.calls.filter((c) => c.args[0] === "check")
const lookups = (fake: Fake) => fake.calls.filter((c) => c.args[0] === "state").map((c) => c.sessionID)

async function main() {
  mock.module("@opencode/plugin", () => ({ Plugin: { define: (definition: unknown) => definition } }))
  plugin = require(pluginFile)
  assert.equal(plugin.default.id, "mux-route", "the default export is the V2 plugin definition")
  assert.deepEqual(Object.keys(plugin.default).sort(), ["id", "setup"])

  // install registers both hooks on the V2 domains
  {
    const hooks: string[] = []
    const ctx = {
      location: { directory: "/repo" },
      tool: { hook: async (name: string) => void hooks.push("tool " + name) },
      session: { hook: async (name: string) => void hooks.push("session " + name), get: async () => ({ directory: "/repo" }) },
    }
    await plugin.install(ctx as never, async () => FAILED)
    assert.deepEqual(hooks, ["tool execute.before", "session context"])
  }

  // --- a confirmed host: native subagents and background shell commands are denied with agent-route's message
  let fake = fakeRoute({ state: { host: "herdr-app", evidence: "verified" }, denyFor: deniesNative })
  let hooks = install(fake)
  await assert.rejects(hooks["execute.before"](before({ tool: "subagent", input: { agent: "explore" } })), /REDIRECT/)
  await assert.rejects(hooks["execute.before"](before({ input: BG })), /REDIRECT/)
  await assert.rejects(hooks["execute.before"](before({ tool: "bash", input: BG })), /REDIRECT/)
  assert.deepEqual(checks(fake).map((c) => [c.args.join(" "), c.sessionID, c.stdin.tool]),
    [["check --neutral", "ses_1", "subagent"], ["check --neutral", "ses_1", "shell"], ["check --neutral", "ses_1", "bash"]])
  await hooks["execute.before"](before({ input: { command: "gh stack submit --auto --open" } })) // a foreground call resolves

  // --- edits go through agent-route too, so another worktree is protected
  fake = fakeRoute({ state: { host: "herdr-app", evidence: "verified" },
    denyFor: (c) => /\.worktrees\//.test(String(c.stdin.input.filePath ?? c.stdin.input.patchText ?? "")) })
  hooks = install(fake)
  await assert.rejects(hooks["execute.before"](before({ tool: "edit", input: { filePath: "/repo/.worktrees/x/a.ts", oldString: "a", newString: "b" } })), /REDIRECT/)
  await assert.rejects(hooks["execute.before"](before({ tool: "write", input: { filePath: "/repo/.worktrees/x/a.ts", content: "b" } })), /REDIRECT/)
  await assert.rejects(hooks["execute.before"](before({ tool: "patch", input: { patchText: "*** Update File: .worktrees/x/a.ts\n@@\n-a\n+b\n" } })), /REDIRECT/)
  await hooks["execute.before"](before({ tool: "edit", input: { filePath: "/repo/a.ts", oldString: "a", newString: "b" } }))
  assert.equal(checks(fake).at(-1)?.stdin.cwd, "/repo", "an edit resolves relative paths in the session's directory")

  // --- the cwd sent to agent-route: the shell tool's workdir, then an explicit cwd, then the session's directory
  fake = fakeRoute({ state: { host: "rex", evidence: "heuristic" } })
  hooks = install(fake, {}, "/repo")
  await hooks["execute.before"](before({ input: { command: "ls", workdir: "/w" } }))
  await hooks["execute.before"](before({ input: { command: "ls", cwd: "/c" } }))
  await hooks["execute.before"](before({ input: { command: "ls", workdir: "/w", cwd: "/c" } }))
  await hooks["execute.before"](before({ input: { command: "ls" } }))
  await hooks["execute.before"](before({ input: { command: "ls", workdir: "", cwd: "" } }))
  assert.deepEqual(checks(fake).map((c) => c.stdin.cwd), ["/w", "/c", "/w", "/repo", "/repo"])

  // --- an ambiguous or unverified host denies too, with agent-route's repair message
  for (const state of [{ host: "ambiguous", evidence: "ambiguous" }, { host: "unverified", evidence: "unverified" }]) {
    fake = fakeRoute({ state, denyFor: deniesNative })
    hooks = install(fake)
    await assert.rejects(hooks["execute.before"](before({ tool: "subagent" })), /REDIRECT/)
    await assert.rejects(hooks["execute.before"](before({ input: BG })), /REDIRECT/)
    await hooks["execute.before"](before({ input: { command: "ls" } }))
  }

  // --- no host: only a plain PR creation reaches agent-route; everything else stays native and spawns nothing
  fake = fakeRoute({ denyFor: (c) => /pr create/.test(String(c.stdin.input.command ?? "")) || c.stdin.tool.includes("create_pull_request") })
  hooks = install(fake)
  await hooks["execute.before"](before({ tool: "subagent", input: { agent: "explore" } }))
  await hooks["execute.before"](before({ input: BG }))
  await hooks["execute.before"](before({ input: { command: "make test" } }))
  await hooks["execute.before"](before({ tool: "edit", input: { filePath: "/repo/a.ts" } }))
  await hooks["execute.before"](before({ tool: "read", input: { path: "x" } }))
  assert.deepEqual(fake.calls.map((c) => c.args[0]), ["state"], "no host: nothing but the state lookup is spawned")
  await assert.rejects(hooks["execute.before"](before({ input: { command: "gh pr create --fill" } })), /REDIRECT/)
  await assert.rejects(hooks["execute.before"](before({ tool: "mcp__github-create_pull_request" })), /REDIRECT/)

  // --- failures with host variables set: unverified, native delegation and background denied with the repair message
  const HOSTED = { HC_TERMINAL_ID: "t1" }
  const repairs = /could not be checked.*until the host is repaired/s
  for (const [breakdown, message] of [
    // only the state lookup failed: agent-route's own check still answers, and refuses the native call
    [{ stateFails: true, denyFor: deniesNative }, /REDIRECT/],
    // the state is known but the check could not run
    [{ checkFails: true, state: { host: "herdr-app", evidence: "verified" } }, repairs],
    // neither could run
    [{ stateFails: true, checkFails: true }, repairs],
  ] as const) {
    fake = fakeRoute({ ...breakdown })
    hooks = install(fake, HOSTED)
    await assert.rejects(hooks["execute.before"](before({ tool: "subagent" })), message)
    await assert.rejects(hooks["execute.before"](before({ input: BG })), message)
    await hooks["execute.before"](before({ input: { command: "ls" } })) // quick foreground commands stay normal
    await hooks["execute.before"](before({ tool: "edit", input: { filePath: "/repo/a.ts" } }))
    await hooks["execute.before"](before({ input: { command: "gh pr create --fill" } })) // the stack rule alone fails open
  }
  fake = fakeRoute({ stateFails: true, denyFor: deniesNative })
  hooks = install(fake, HOSTED)
  for (let i = 0; i < 3; i++) await hooks["execute.before"](before({ input: { command: "ls" } }))
  assert.equal(lookups(fake).length, 3, "a failed state lookup is not cached")
  // a host seen earlier in the session counts even after its variables are gone
  fake = fakeRoute({ state: { host: "rex", evidence: "heuristic" } })
  hooks = install(fake)
  await hooks["execute.before"](before({ tool: "subagent" }))
  fake.stateFails = true
  fake.checkFails = true
  try {
    setSystemTime(new Date(Date.now() + 6 * 60_000)) // the cached host answer has expired
    await assert.rejects(hooks["execute.before"](before({ input: BG })), /could not be checked/)
  } finally {
    setSystemTime()
  }

  // --- genuine none: no host variables and no host ever seen, a failing agent-route allows everything
  fake = fakeRoute({ stateFails: true, checkFails: true })
  hooks = install(fake)
  await hooks["execute.before"](before({ tool: "subagent" }))
  await hooks["execute.before"](before({ input: BG }))
  await hooks["execute.before"](before({ input: { command: "gh pr create" } }))

  // --- the host state is looked up once per session and calls carry their session ID
  fake = fakeRoute({ state: { host: "rex", evidence: "heuristic" } })
  hooks = install(fake)
  for (let i = 0; i < 3; i++) await hooks["execute.before"](before({ sessionID: "ses_a", input: { command: "ls" } }))
  await hooks["execute.before"](before({ sessionID: "ses_b", input: { command: "ls" } }))
  assert.deepEqual(lookups(fake), ["ses_a", "ses_b"], "one state lookup per session: a shared server keeps sessions apart")
  assert.ok(checks(fake).every((c) => c.sessionID === "ses_a" || c.sessionID === "ses_b"))

  // --- the system prompt gets the rules once per session, and nothing when there are none
  fake = fakeRoute({ rules: "Herdr Core (herdr-app) hosts this session. hc run --bg ..." })
  hooks = install(fake)
  const first: { system: { type: string; text?: string }[] } = { system: [{ type: "text", text: "core" }] }
  const second: typeof first = { system: [{ type: "text", text: "core" }] }
  await hooks.context({ ...first, sessionID: "ses_1" })
  await hooks.context({ ...second, sessionID: "ses_1" })
  assert.deepEqual(first.system, [{ type: "text", text: "core" }, { type: "text", text: fake.rules }])
  assert.deepEqual(second.system, first.system)
  assert.equal(fake.calls.filter((c) => c.args[0] === "rules").length, 1)
  fake = fakeRoute({ rules: "" })
  hooks = install(fake)
  const bare: typeof first = { system: [{ type: "text", text: "core" }] }
  await hooks.context({ ...bare, sessionID: "ses_1" })
  assert.equal(bare.system.length, 1, "no rules: nothing is appended")

  // --- agent-route is awaited, never blocking: the hook settles only once the lookup does
  fake = fakeRoute({ state: { host: "herdr-app", evidence: "verified" }, denyFor: deniesNative })
  let release!: () => void
  const gate = new Promise<void>((resolve) => void (release = resolve))
  let releaseSeen = false
  const routing = plugin.createRouting(async (args, options) => {
    if (args[0] === "check") await gate
    if (args[0] === "check") releaseSeen = true
    return args[0] === "state" ? { status: 0, stdout: JSON.stringify(fake.state) } : { status: 2, stdout: "REDIRECT" }
  }, async () => "/repo")
  let settled = false
  const call = routing.before(before({ input: BG }))
  void call.then(() => void (settled = true), () => void (settled = true))
  await new Promise((resolve) => setTimeout(resolve, 20))
  assert.equal(settled, false, "the hook waits for the asynchronous check")
  release()
  await assert.rejects(call, /REDIRECT/)
  assert.equal(releaseSeen, true)

  // --- runProcess against real processes: output, exit codes, a timeout and a missing binary
  const env = { PATH: process.env.PATH ?? "" }
  assert.deepEqual(await plugin.runProcess(["sh", "-c", "cat"], "hello", env, 5_000), { status: 0, stdout: "hello" })
  assert.deepEqual(await plugin.runProcess(["sh", "-c", "exit 2"], "", env, 5_000), { status: 2, stdout: "" })
  const started = Date.now()
  assert.deepEqual(await plugin.runProcess(["sh", "-c", "sleep 5"], "", env, 300), FAILED, "a timed-out run is a failure")
  assert.ok(Date.now() - started < 4_000, "the timeout ends the wait")
  assert.deepEqual(await plugin.runProcess(["/nonexistent/mux-route-binary"], "", env, 5_000), FAILED)

  // --- needsCheck and uncheckedDenies as a table
  const host = { host: "herdr-app", evidence: "verified" }
  const none = { host: "none", evidence: "none" }
  assert.equal(plugin.needsCheck("shell", { command: "ls" }, host), true)
  assert.equal(plugin.needsCheck("edit", { filePath: "x" }, host), true)
  assert.equal(plugin.needsCheck("write", { filePath: "x" }, host), true)
  assert.equal(plugin.needsCheck("edit", { filePath: "x" }, none), false)
  assert.equal(plugin.needsCheck("shell", { command: "gh pr create" }, none), true)
  assert.equal(plugin.needsCheck("shell", { command: "ls" }, none), false)
  assert.equal(plugin.needsCheck("task", {}, none), false)
  assert.equal(plugin.needsCheck("task", {}, host), true)
  assert.equal(plugin.needsCheck("read", { path: "x" }, host), false)
  assert.equal(plugin.uncheckedDenies("subagent", {}, host), true)
  assert.equal(plugin.uncheckedDenies("shell", { command: "npm test", background: true }, host), true)
  assert.equal(plugin.uncheckedDenies("shell", { command: "npm test" }, host), false)
  assert.equal(plugin.uncheckedDenies("edit", { filePath: "x" }, host), false)
  assert.equal(plugin.uncheckedDenies("subagent", {}, none), false)
  console.log("mux-route plugin: all assertions passed")
}

let plugin: any
await main()
