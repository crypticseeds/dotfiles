// omp extension: the Claude Code status line (claude/.claude/statusline-command.sh), drawn as a
// three-row widget under the composer. omp's own status line is a single row, so this replaces it:
// set statusLine.leftSegments = [] and statusLine.rightSegments = ["session_name"].
//
//   row 1, where:        <os icon> hostname · <folder icon> folder · <branch icon> branch +staged ~modified
//   row 2, what runs:    <robot icon> model · Effort · ▓▓░░░░░░░░ 27% · <shield icon> nono
//   row 3, what it costs: <money icon> $1.23 · <clock icon> 2m 5s
//
// Install: stow the omp package; see docs/omp-statusline.md.
import { hostname } from "node:os";
import type { ExtensionAPI } from "@oh-my-pi/pi-coding-agent";

const KEY = "claude-statusline";
const HOST = hostname().split(".")[0]; // short hostname, like the Claude script
const REFRESH_MS = 30_000;
const GIT_CACHE_MS = 5_000;

// Shared Nerd Font glyphs. The terminal resolves them through its font and fallbacks.
const OS_ICON = process.platform === "darwin" ? "" : "";
const BRANCH_ICON = "";
const FOLDER_ICON = "\uF07B";
const MODEL_ICON = "\u{F06A9}";
const SANDBOX_ICON = "\uF132";
const COST_ICON = "\uF0D6";
const TIME_ICON = "\uF017";

const RESET = "\x1b[0m";
const BOLD_YELLOW = "\x1b[1;38;2;238;187;110m";
const BOLD_GREEN = "\x1b[1;38;2;120;199;126m";
const CYAN = "\x1b[38;2;95;191;223m";
const PURPLE = "\x1b[38;2;200;147;222m";
const GREEN = "\x1b[38;2;120;199;126m";
const YELLOW = "\x1b[38;2;238;187;110m";
const RED = "\x1b[38;2;240;119;122m";
const GRAY = "\x1b[38;2;153;153;153m";
const SEP = `${RESET}${GRAY} · `;

// Debian gets its own distro glyph on Linux, like the Claude script.
async function osIcon(): Promise<string> {
	if (process.platform === "darwin") return "";
	try {
		const text = await Bun.file("/etc/os-release").text();
		return /^ID=debian$/im.test(text) ? "" : "";
	} catch {
		return "";
	}
}

function pctColor(pct: number): string {
	return pct >= 80 ? RED : pct >= 50 ? YELLOW : GREEN;
}

function bar(pct: number): string {
	const filled = Math.max(0, Math.min(10, Math.floor(pct / 10)));
	return "▓".repeat(filled) + "░".repeat(10 - filled);
}

const EFFORT: Record<string, string> = {
	minimal: "Minimal",
	low: "Low",
	medium: "Medium",
	high: "High",
	xhigh: "xHigh",
	max: "Max",
	auto: "Auto",
};

function elapsed(ms: number): string {
	const secs = Math.floor(ms / 1000);
	if (secs >= 3600) return `${Math.floor(secs / 3600)}h ${String(Math.floor((secs % 3600) / 60)).padStart(2, "0")}m`;
	return `${Math.floor(secs / 60)}m ${secs % 60}s`;
}

export default function claudeStatusline(pi: ExtensionAPI) {
	const startedAt = Date.now();
	let icon = OS_ICON;
	void osIcon().then(value => {
		icon = value;
	});
	const git = { branch: "", staged: 0, modified: 0, at: 0 };

	// Branch and staged/modified counts, cached so a burst of events runs git once.
	async function refreshGit(cwd: string): Promise<void> {
		if (Date.now() - git.at < GIT_CACHE_MS) return;
		git.at = Date.now();
		const run = async (args: string[]) => {
			try {
				const result = await pi.exec("git", ["--no-optional-locks", "-C", cwd, ...args], { timeout: 3000 });
				return result.code === 0 ? result.stdout : undefined;
			} catch {
				return undefined;
			}
		};
		const inside = await run(["rev-parse", "--is-inside-work-tree"]);
		if (inside === undefined) {
			git.branch = "";
			git.staged = 0;
			git.modified = 0;
			return;
		}
		const lines = (text: string | undefined) => (text ?? "").split("\n").filter(Boolean).length;
		git.branch = ((await run(["symbolic-ref", "--short", "HEAD"])) ?? "").trim();
		git.staged = lines(await run(["diff", "--cached", "--numstat"]));
		git.modified = lines(await run(["diff", "--numstat"]));
	}

	// Session spend: the sum of every assistant message's billed cost on the current branch.
	function sessionCost(ctx: any): number {
		let total = 0;
		try {
			for (const entry of ctx.sessionManager.getBranch()) {
				if (entry.type !== "message" || entry.message?.role !== "assistant") continue;
				const cost = entry.message.usage?.cost?.total;
				if (typeof cost === "number") total += cost;
			}
		} catch {
			// no session data yet
		}
		return total;
	}

	async function render(ctx: any): Promise<void> {
		// Only the interactive main session draws it (subagents and print/RPC modes have no composer).
		if (!ctx.hasUI || ctx.mode !== "tui" || ctx.agent?.kind === "sub") return;
		await refreshGit(ctx.cwd);

		const home = process.env.HOME ?? "";
		const folder = ctx.cwd === home ? "~" : String(ctx.cwd).split("/").filter(Boolean).pop() || "/";
		let row1 = `${BOLD_YELLOW}${icon} ${HOST}${RESET}${SEP}${FOLDER_ICON} ${CYAN}${folder}${RESET}`;
		if (git.branch) {
			row1 += `${SEP}${PURPLE}${BRANCH_ICON} ${git.branch}${RESET}`;
			if (git.staged > 0) row1 += ` ${GREEN}+${git.staged}${RESET}`;
			if (git.modified > 0) row1 += ` ${YELLOW}~${git.modified}${RESET}`;
		}

		const parts2: string[] = [];
		const model = ctx.model?.name ?? ctx.model?.id;
		if (model) parts2.push(`${MODEL_ICON} ${model}`);
		const effort = pi.getThinkingLevel();
		if (effort) parts2.push(EFFORT[effort] ?? effort);
		const usage = ctx.getContextUsage?.();
		if (usage && typeof usage.percent === "number") {
			const pct = Math.round(usage.percent);
			parts2.push(`${pctColor(pct)}${bar(pct)} ${pct}%${RESET}`);
		}
		if (process.env.AGENT_SANDBOX === "nono" || process.env.NONO_PROXY_TOKEN !== undefined) {
			parts2.push(`${BOLD_GREEN}${SANDBOX_ICON} nono${RESET}`);
		}

		const parts3: string[] = [];
		const cost = sessionCost(ctx);
		if (cost > 0) parts3.push(`${YELLOW}${COST_ICON} $${cost.toFixed(2)}${RESET}`);
		parts3.push(`${TIME_ICON} ${elapsed(Date.now() - startedAt)}`);

		const rows = [row1];
		if (parts2.length) rows.push(`${GRAY}${parts2.join(SEP)}${RESET}`);
		rows.push(`${GRAY}${parts3.join(SEP)}${RESET}`);
		ctx.ui.setWidget(KEY, rows, { placement: "belowEditor" });
	}

	const safe = (ctx: any) => {
		void render(ctx).catch(() => {});
	};

	pi.on("session_start", async (_event, ctx) => {
		safe(ctx);
		// Managed timer: keeps the clock and the git counts moving while the agent is idle.
		ctx.setInterval(() => safe(ctx), REFRESH_MS);
	});
	pi.on("turn_end", async (_event, ctx) => safe(ctx));
	pi.on("message_end", async (_event, ctx) => safe(ctx));
	pi.on("session_branch", async (_event, ctx) => safe(ctx));
	pi.on("session_tree", async (_event, ctx) => safe(ctx));
}
