// omp extension: deterministic Kimi K3.1 Pro gates `/kimi-advisor` (design advice) and
// `/kimi-decompose` (decomposition). Both run Kimi read-only at medium effort and record the
// consultation in the shared gate helper (agents/.agents/skills/kimi-advisor/scripts/advisor_gate.py).
//
// Host awareness, per the shared routing contract:
// - no host (`agent-mux` = none): a pinned headless `omp -p` runs in this session and the result is
//   delivered back into the conversation;
// - verified/heuristic Herdr or Rex: the same pinned command runs as a visible host child
//   (`hc run --bg` / `rex run`) and the gate record claims that child; a native hidden Kimi run is
//   never used and `/kimi-advisor` rerun reconciles the existing child instead of relaunching;
// - ambiguous/unverified host, or a missing gate helper or host CLI: refused with a repair hint.
//
// There is no automatic trigger: Kimi runs only when the user types one of the two commands.
import { createHash } from "node:crypto";
import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import path from "node:path";
import type { ExtensionAPI, ExtensionCommandContext } from "@oh-my-pi/pi-coding-agent";

const KIMI = "magpie/pi/ollama-cloud/kimi-k3.1-pro:medium";
const OMP_TIMEOUT = "15m";
const HOST_CACHE_MS = 30_000;
const SHELL_OPS = new Set([">", "2>&1", "&&"]);

interface Mode {
	gateMode: "design-advice" | "decomposition";
	agent: "kimi-advisor" | "decomposer";
	sections: string[];
}

const MODES: Record<string, Mode> = {
	"kimi-advisor": {
		gateMode: "design-advice",
		agent: "kimi-advisor",
		sections: [
			"Problem and trigger",
			"Assumptions and unknowns",
			"Recommendation",
			"Alternatives and tradeoffs",
			"Risks and constraints",
			"Owner decisions",
			"Next steps",
			"Confidence",
		],
	},
	"kimi-decompose": {
		gateMode: "decomposition",
		agent: "decomposer",
		sections: [
			"Outcome and trigger",
			"Scope",
			"Out of scope",
			"Dependencies and ordering",
			"Tasks (ID, scope and write boundaries, owned paths, dependencies, acceptance checks, verification, implementation model/effort, reviewer model/effort, partial-vs-full rule)",
			"Risks and owner decisions",
			"Review and verification plan",
		],
	},
};

const MANAGED_HOSTS = new Set(["herdr-app", "herdr", "rex"]);
const DENY_HOSTS = new Set(["ambiguous", "unverified"]);

interface RunResult {
	code: number;
	stdout: string;
	stderr: string;
}

/** Everything the command needs from the outside world, so tests can stub it. */
export interface Deps {
	run(command: string, args: string[], opts?: { cwd?: string; timeout?: number }): Promise<RunResult>;
	exists(file: string): boolean;
	read(file: string): string;
	write(file: string, data: string): void;
	mkdir(dir: string): void;
	rename(from: string, to: string): void;
	env: Record<string, string | undefined>;
}

export type HostKind = "standalone" | "managed" | "deny";

export interface HostState {
	kind: HostKind;
	host: string;
	evidence: string;
	reason?: string;
}

/** Classify an `agent-mux --json` report. */
export function classifyHost(report: unknown): HostState {
	if (typeof report !== "object" || report === null) {
		return { kind: "deny", host: "unverified", evidence: "unverified", reason: "agent-mux --json printed no JSON object" };
	}
	const { host, evidence } = report as { host?: unknown; evidence?: unknown };
	const h = typeof host === "string" ? host : "unverified";
	const e = typeof evidence === "string" ? evidence : "unverified";
	if (h === "none" && e === "none") return { kind: "standalone", host: h, evidence: e };
	if (MANAGED_HOSTS.has(h) && (e === "verified" || e === "heuristic")) return { kind: "managed", host: h, evidence: e };
	if (DENY_HOSTS.has(h) || DENY_HOSTS.has(e)) {
		return { kind: "deny", host: DENY_HOSTS.has(h) ? h : e, evidence: e, reason: `host state ${h}/${e}` };
	}
	return { kind: "deny", host: "unverified", evidence: e, reason: `unrecognized host report ${h}/${e}` };
}

const deps_: Deps = {
	run: async () => ({ code: 127, stdout: "", stderr: "not wired" }),
	exists: existsSync,
	read: file => readFileSync(file, "utf8"),
	write: (file, data) => writeFileSync(file, data),
	mkdir: dir => mkdirSync(dir, { recursive: true }),
	rename: renameSync,
	env: process.env,
};

function shQuote(value: string): string {
	return `'${value.replace(/'/g, `'\\''`)}'`;
}

/** Args of the pinned read-only Kimi run. `prompt` is passed as an `@file` so it never appears in a process list. */
export function kimiArgs(prompt: string): string[] {
	return ["-p", "--no-session", "--no-tools", "--tools", "read,grep,glob", "--model", KIMI, "--thinking", "medium", "--max-time", OMP_TIMEOUT, `@${prompt}`];
}

/** The visible host job: the pinned run, with its advice moved into `result` only when it exits 0. */
export function jobCommand(prompt: string, result: string): string {
	const part = `${result}.part`;
	const words = ["omp", ...kimiArgs(prompt), ">", part, "2>&1", "&&", "mv", part, result];
	// Redirections and `&&` stay unquoted; everything else is a literal word.
	return words.map(word => (SHELL_OPS.has(word) ? word : shQuote(word))).join(" ");
}

export interface Job {
	label: string;
	cwd: string;
	prompt: string;
	result: string;
}

/** Launcher argv for a managed host. */
export function launchArgv(host: string, job: Job): { bin: string; args: string[] } {
	if (host === "rex") {
		return { bin: "rex", args: ["run", "-c", job.cwd, "--label", job.label, "--keep-open", "--json", "--", "sh", "-c", jobCommand(job.prompt, job.result)] };
	}
	return { bin: "hc", args: ["run", "--bg", "--json", "--name", job.label, "--cwd", job.cwd, "--", "sh", "-c", jobCommand(job.prompt, job.result)] };
}

/** Listing command that shows finished children too, so a child claimed before a crash is found. */
export function listArgv(host: string): { bin: string; args: string[] } {
	return host === "rex" ? { bin: "rex", args: ["block", "ls", "--all", "--json"] } : { bin: "hc", args: ["ls", "--all", "--json"] };
}

/** Child address from a launcher's JSON (`address` for hc, `block_ids[0]` for Rex). */
export function childId(host: string, output: unknown): string | undefined {
	if (typeof output !== "object" || output === null) return undefined;
	const record = output as { address?: unknown; block_ids?: unknown };
	if (host === "rex") return Array.isArray(record.block_ids) && typeof record.block_ids[0] === "string" ? record.block_ids[0] : undefined;
	return typeof record.address === "string" ? record.address : undefined;
}

/** Find the live or finished child carrying our label in a host listing. */
export function findChild(host: string, listing: unknown, label: string): string | undefined {
	if (host === "rex") {
		// `rex block ls --json` shape is not frozen; accept any object that carries our label and an id.
		const found: string[] = [];
		const walk = (node: unknown): void => {
			if (typeof node !== "object" || node === null || found.length) return;
			const record = node as Record<string, unknown>;
			if (record.label === label && typeof record.id === "string") found.push(record.id);
			else Object.values(record).forEach(walk);
		};
		walk(listing);
		return found[0];
	}
	const record = typeof listing === "object" && listing !== null ? (listing as { terminals?: unknown }).terminals : undefined;
	if (!Array.isArray(record)) return undefined;
	const hit = record.find((t: unknown) => typeof t === "object" && t !== null && (t as { name?: unknown }).name === label);
	return typeof hit === "object" && hit !== null && typeof (hit as { address?: unknown }).address === "string" ? (hit as { address: string }).address : undefined;
}

function parseJson(text: string): unknown {
	try {
		return JSON.parse(text);
	} catch {
		return undefined;
	}
}

export interface Gate {
	gate_id: string;
	state: string;
	child_id: string | null;
	result_path: string | null;
	error?: string | null;
}

export interface Paths {
	helper: string;
	gateDir: string;
	resultDir: string;
}

export function paths(deps: Deps): Paths {
	const base = deps.env.ADVISOR_GATE_DIR ?? path.join(deps.env.XDG_CACHE_HOME ?? path.join(homedir(), ".cache"), "omp", "kimi-advisor");
	return {
		helper: path.join(deps.env.HOME ?? homedir(), ".agents/skills/kimi-advisor/scripts/advisor_gate.py"),
		gateDir: base,
		resultDir: path.join(base, "results"),
	};
}

/** One gate-helper call. Throws with the helper's own words when it fails. */
async function gate(deps: Deps, p: Paths, command: string, args: string[]): Promise<Gate> {
	const out = await deps.run("python3", [p.helper, command, "--gate-dir", p.gateDir, ...args], { timeout: 10_000 });
	const raw = parseJson(out.stdout);
	if (out.code !== 0 || typeof raw !== "object" || raw === null) {
		throw new Error(`advisor_gate.py ${command} failed (exit ${out.code}): ${(out.stderr || out.stdout).trim().slice(0, 300)}`);
	}
	const record = typeof (raw as { gate?: unknown }).gate === "object" && (raw as { gate?: unknown }).gate !== null
		? (raw as { gate: Gate }).gate
		: raw;
	return record as Gate;
}

export class LaunchError extends Error {}

export interface Session {
	sessionId: string;
	cwd: string;
}

export interface Outcome {
	deliver: string;
}

/**
 * Run or reconcile one manual consultation. Returns the text to show the session; throws
 * `LaunchError` when nothing was launched and the user must act.
 */
export async function consult(deps: Deps, command: keyof typeof MODES, args: string, session: Session): Promise<Outcome> {
	const mode = MODES[command];
	const p = paths(deps);
	if (!args.trim()) throw new LaunchError(`Usage: /${command} <question or decomposition request>`);
	if (!deps.exists(p.helper)) {
		throw new LaunchError(`Gate helper not found: ${p.helper}. The gate cannot be recorded, so no Kimi run was started. Install the kimi-advisor skill helper (T5B) and retry.`);
	}
	const detected = await detectHost(deps);
	if (detected.kind === "deny") {
		throw new LaunchError(`Kimi consultation refused: host state ${detected.host} (${detected.reason}). Repair the host detection (agent-mux) and retry; no native fallback was used.`);
	}

	const taskId = createHash("sha256").update(`${mode.gateMode}\n${args.trim()}`).digest("hex").slice(0, 16);
	const label = `kimi-${mode.gateMode === "decomposition" ? "decompose" : "advisor"}-${taskId.slice(0, 8)}`;
	const resultPath = path.join(p.resultDir, `${label}.md`);
	const record = await gate(deps, p, "create", [
		"--session-id", session.sessionId,
		"--prompt-id", "null",
		"--task-id", taskId,
		"--mode", mode.gateMode,
		"--invocation", "manual",
		"--trigger", "explicit-user-request",
		"--host", detected.host,
	]);
	const gateArgs = ["--gate-id", record.gate_id];

	if (record.state === "completed" || record.state === "failed" || record.state === "waived") {
		const result = record.state === "completed" && record.result_path && deps.exists(record.result_path) ? deps.read(record.result_path) : undefined;
		if (result !== undefined) return { deliver: `Kimi ${mode.gateMode} (already completed, gate ${record.gate_id}):\n${result}` };
		throw new LaunchError(`Gate ${record.gate_id} is ${record.state}${record.error ? `: ${record.error}` : ""}. Change the request to open a new gate, or waive it with the gate helper.`);
	}

	if (detected.kind === "standalone") return standalone(deps, p, mode, args, label, resultPath, gateArgs, record);

	const job: Job = { label, cwd: session.cwd, prompt: "", result: resultPath };
	return managed(deps, p, detected, job, mode, args, gateArgs, record);
}

async function standalone(deps: Deps, p: Paths, mode: Mode, args: string, label: string, resultPath: string, gateArgs: string[], record: Gate): Promise<Outcome> {
	if (record.state === "launched") {
		throw new LaunchError(`Gate ${record.gate_id} already launched Kimi as ${record.child_id} in this session; wait for it to finish. If that run is gone, change the request to open a new gate.`);
	}
	deps.mkdir(p.resultDir);
	const prompt = path.join(p.resultDir, `${label}.prompt`);
	deps.write(prompt, `${promptText(mode, args)}\n`);
	await gate(deps, p, "claim", [...gateArgs, "--host", "none", "--child-id", label, "--label", label]);
	let out: RunResult;
	try {
		out = await deps.run("omp", kimiArgs(prompt), { timeout: 16 * 60_000 });
	} catch (error) {
		await gate(deps, p, "fail", [...gateArgs, "--error", `omp -p did not run: ${String(error).slice(0, 200)}`]);
		throw new LaunchError(`Kimi run failed to start: ${String(error).slice(0, 200)}`);
	}
	if (out.code !== 0 || !out.stdout.trim()) {
		const error = `omp -p exit ${out.code}: ${(out.stderr || out.stdout).trim().slice(0, 300)}`;
		await gate(deps, p, "fail", [...gateArgs, "--error", error]);
		throw new LaunchError(`Kimi run failed (gate ${record.gate_id}): ${error}`);
	}
	deps.write(resultPath, `${out.stdout.trim()}\n`);
	await gate(deps, p, "complete", [...gateArgs, "--result-path", resultPath, "--resolved-model", "magpie/pi/ollama-cloud/kimi-k3.1-pro", "--resolved-effort", "medium"]);
	return { deliver: `Kimi ${mode.gateMode} (gate ${record.gate_id}, result ${resultPath}):\n${out.stdout.trim()}` };
}

async function managed(deps: Deps, p: Paths, detected: HostState, job: Job, mode: Mode, args: string, gateArgs: string[], record: Gate): Promise<Outcome> {
	const { bin, args: listArgs } = listArgv(detected.host);
	const listed = await deps.run(bin, listArgs, { timeout: 10_000 }).catch((error: unknown) => ({ code: 127, stdout: "", stderr: String(error) }));
	const found = listed.code === 0 ? findChild(detected.host, parseJson(listed.stdout), job.label) : undefined;
	if (record.state === "launched" && found === undefined) {
		const error = `child ${record.child_id} not found on ${detected.host}`;
		await gate(deps, p, "fail", [...gateArgs, "--error", error]);
		throw new LaunchError(`Gate ${record.gate_id}: ${error}. The visible Kimi run is gone; change the request to open a new gate.`);
	}
	if (found !== undefined) {
		await gate(deps, p, "reconcile", [...gateArgs, "--host", detected.host, "--child-id", found]);
		if (deps.exists(job.result)) {
			await gate(deps, p, "complete", [...gateArgs, "--result-path", job.result, "--resolved-model", "magpie/pi/ollama-cloud/kimi-k3.1-pro", "--resolved-effort", "medium"]);
			return { deliver: `Kimi ${mode.gateMode} (gate ${record.gate_id}, child ${found}, result ${job.result}):\n${deps.read(job.result)}` };
		}
		return { deliver: `Gate ${record.gate_id}: Kimi runs in visible ${detected.host} child ${found}. Result will be ${job.result}; run /${mode.gateMode === "decomposition" ? "kimi-decompose" : "kimi-advisor"} again with the same request to collect it.` };
	}
	if (listed.code !== 0) {
		throw new LaunchError(`Cannot list ${detected.host} children (${listed.stderr.trim().slice(0, 200)}); refusing to launch a duplicate.`);
	}
	if (record.state === "launched") {
		throw new LaunchError(`Gate ${record.gate_id} is launched as ${record.child_id}; refusing a second launch.`);
	}

	deps.mkdir(p.resultDir);
	job.prompt = path.join(p.resultDir, `${job.label}.prompt`);
	deps.write(job.prompt, `${promptText(mode, args)}\n`);
	const { bin: launcher, args: argv } = launchArgv(detected.host, job);
	const launched = await deps.run(launcher, argv, { timeout: 15_000 }).catch(error => ({ code: 127, stdout: "", stderr: String(error) }));
	const child = launched.code === 0 ? childId(detected.host, parseJson(launched.stdout)) : undefined;
	if (child === undefined) {
		const error = `${launcher} run exit ${launched.code}: ${(launched.stderr || launched.stdout).trim().slice(0, 300)}`;
		await gate(deps, p, "fail", [...gateArgs, "--error", error]);
		throw new LaunchError(`Visible Kimi launch failed on ${detected.host} (gate ${record.gate_id}): ${error}. Nothing fell back to a native run.`);
	}
	await gate(deps, p, "claim", [...gateArgs, "--host", detected.host, "--child-id", child, "--label", job.label]);
	return { deliver: `Gate ${record.gate_id}: Kimi ${mode.gateMode} launched as visible ${detected.host} child ${child} (${job.label}). Result will be ${job.result}; run /${mode.gateMode === "decomposition" ? "kimi-decompose" : "kimi-advisor"} again with the same request to collect it.` };
}

function promptText(mode: Mode, args: string): string {
	return [
		`You are Kimi K3.1 Pro acting as a read-only advisor (mode: ${mode.gateMode}). You have only read, grep and glob tools: no shell, no edits, no subagents. The parent agent decides; return advice only, one round. If context is insufficient, list the missing inputs instead of guessing.`,
		`Return exactly these sections: ${mode.sections.join("; ")}.`,
		"",
		"Request:",
		args.trim(),
	].join("\n");
}

const hostCaches = new WeakMap<Deps, { at: number; state: HostState }>();

export async function detectHost(deps: Deps, now = Date.now()): Promise<HostState> {
	const cached = hostCaches.get(deps);
	if (cached && now - cached.at < HOST_CACHE_MS) return cached.state;
	let state: HostState;
	try {
		const out = await deps.run("agent-mux", ["--json"], { timeout: 5_000 });
		state = out.code === 0 ? classifyHost(parseJson(out.stdout)) : classifyHost(null);
		if (out.code !== 0) state = { ...state, reason: `agent-mux exit ${out.code}: ${out.stderr.trim().slice(0, 200)}` };
	} catch (error) {
		state = { kind: "deny", host: "unverified", evidence: "unverified", reason: `agent-mux unavailable: ${String(error).slice(0, 200)}` };
	}
	hostCaches.set(deps, { at: now, state });
	return state;
}

function isKimi(pattern: string): boolean {
	return pattern.startsWith("magpie/pi/ollama-cloud/kimi-k3.1-pro");
}

export default function kimiAdvisor(pi: ExtensionAPI) {
	deps_.run = (command, args, options) => pi.exec(command, args, options);

	const show = (ctx: ExtensionCommandContext, text: string, error = false): void => {
		if (error && ctx.hasUI) ctx.ui.notify(text.slice(0, 200), "error");
		pi.sendMessage({ customType: "kimi-gate", content: text, display: true });
	};
	const session = (ctx: ExtensionCommandContext): Session => ({ sessionId: ctx.sessionManager.getSessionId(), cwd: ctx.cwd });

	for (const command of Object.keys(MODES) as (keyof typeof MODES)[]) {
		pi.registerCommand(command, {
			description: `Deterministic Kimi K3.1 Pro (medium, read-only) ${MODES[command].gateMode} gate; host-aware visible launch.`,
			handler: async (args, ctx) => {
				try {
					const outcome = await consult(deps_, command, args, session(ctx));
					pi.sendMessage({ customType: "kimi-gate", content: outcome.deliver, display: true }, { triggerTurn: true });
				} catch (error) {
					show(ctx, `${error instanceof LaunchError ? "" : "Kimi gate error: "}${String(error.message ?? error)}`, true);
				}
			},
		});
	}

	// A native `task` spawn of the Kimi agents is only allowed standalone and only on Kimi.
	// Under a managed host Kimi must be a visible child (use the commands above); under an
	// unresolved host nothing launches.
	pi.on("before_subagent_spawn", async (event, _ctx) => {
		if (event.agent !== "kimi-advisor" && event.agent !== "decomposer") return;
		if (!event.patterns.every(isKimi)) {
			return { block: true, reason: `Refusing ${event.agent} on ${event.patterns.join(", ")}: Kimi agents run only on the pinned Kimi K3.1 Pro medium role.` };
		}
		const state = await detectHost(deps_);
		if (state.kind !== "standalone") {
			return { block: true, reason: `Refusing a hidden ${event.agent} spawn under host ${state.host}. Run /kimi-advisor or /kimi-decompose instead; it launches Kimi as a visible host child.` };
		}
	});
}
