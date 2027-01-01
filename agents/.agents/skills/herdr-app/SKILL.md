---
name: herdr-app
description: Use when `agent-mux` / `agent-route` detect the Herdr Core host (`herdr-app`, with verified or heuristic evidence) and you are about to delegate to a subagent, scout, reviewer or implementer, start a background or long-running job (test suite, build, dev server, watcher, local CI), or operate Herdr Core terminals. Delegated agents and long jobs run as direct `hc` children, never through the harness's own subagent or background features, which are blocked there. Read `hc --skill` for terminal operations and `herdr-app --skill` for optional window controls. Use `delegate-visibly` for the Herdr TUI and the `rex` skill for Rex.
---

# herdr-app

The Herdr desktop app (`herdr-app`) shows spaces, tabs and panes. herdr-core (`hc`) runs the terminals and agents in them and keeps them alive when the window closes. It is not `herdr`, the terminal multiplexer: the `herdr` CLI and its pane IDs do not apply here.

Host detection is shared: `agent-mux [--json]` returns one of `none`, `herdr-app`, `herdr`, `rex`, `ambiguous`, `unverified`, with evidence `none`, `verified`, `heuristic`, `ambiguous` or `unverified`. `agent-route state [--json]` returns the cached answer for this terminal and harness session; `agent-route rules` prints the host rules. Nearest ancestry-verified host wins. Heuristic evidence is a single validated live host candidate (for example an OpenCode shared server that runs outside every terminal); it is a compatibility heuristic, not strict session ownership proof, and a shared service started from two live hosts reads as `ambiguous`.

Precondition: `agent-mux` (or `agent-route state`) reports `herdr-app` with `verified` or `heuristic` evidence. On `herdr`, use the `herdr` and `delegate-visibly` skills. On `rex`, use the `rex` skill. On `none`, there is no multiplexer host: use the harness's normal standalone path (still pin models and follow the shared policy). On `ambiguous` or `unverified`, do not delegate or start background/long jobs as a hidden fallback: run `agent-mux --json`, start the session from the terminal that should host it, or unset the stale host variable, then retry. Quick foreground commands stay normal.

## Load the manuals first

Read the live manual for the operation you need:

```sh
hc --skill          # run, read, message, wait on and clean up programs and agents
herdr-app --skill   # optional, for programmatic control of spaces, tabs and panes
```

`hc` is for the work, `herdr-app` only for the window. Your address is `$HC_TERMINAL_ID` (a terminal like `t9`), not a pane ID.

## Host commands

Everything in Herdr Core is direct `hc`, with no intermediary wrapper. Jobs and workers are visible children of the terminal that started them:

```sh
hc run --bg --name <slug> --cwd <dir> agent-launch --subagent <harness> -- <native args with an explicit model and effort>
# ^ only when this session is nono-sandboxed (AGENT_SANDBOX=nono); otherwise:
# hc run --bg --name <slug> --cwd <dir> -- agent-env <harness> <native args>  (agent-env --gateway claude for gateway Claude)
hc wait <child>
hc read --lines 80 <child>
hc run --bg --name <job> --cwd <dir> -- <command>
hc ls
hc send <child> "<message>"
hc kill <child>
hc rm <child>
hc get "$HC_TERMINAL_ID" --json   # your terminal; hc whoami only on newer hc versions
```

`hc run --bg --name <slug> --cwd <dir> -- <command>` starts a job; `hc run --bg --name <slug> --cwd <dir> agent-launch --subagent <harness> -- <native args>` starts a nono worker, but only when this session is itself nono-sandboxed (`AGENT_SANDBOX=nono`): that gives the worker nono and read-only Git metadata. A non-sandboxed session launches workers without nono via `agent-env <harness> <native args>` (`agent-env --gateway claude ...` for a gateway Claude worker). Direct launches always pass the model and effort explicitly (no silent fallback, no automatic escalation). On `agents-pi`, agent workers go through the standalone `agent-delegate` queue (see `pi-box-delegation`), which calls `hc` directly, inherits the parent harness/routing/sandbox policy unless overridden, and uses these launchers itself; jobs still use `hc` directly.

## Delegating

The shared rules in `agents/.agents/AGENTS.md` and `agents/.agents/model-routing/models.json` apply. Models: DeepSeek V4.1 Flash 1214 high default; GLM-5.4 medium for complex implementation and cross-family review of DeepSeek/visual work; Inkling 2 Small medium only for explicit visual/UI work; Kimi K3.1 Pro medium only through the gated `/kimi-advisor` and `/kimi-decompose` paths or registered Kimi triggers (one advice round or one decomposition revision; read-only; the DeepSeek parent decides; the owner confirms product ambiguity). No proprietary runtime models, no `low`/`xhigh`/`max`/`auto` effort, no automatic escalation and no silent fallback. If the pinned model, effort or host is unavailable, report the failure and stop.

- **Start a worker.** On `agents-pi`, use `agent-delegate --name <slug> --cwd <dir> "<task>"` per `pi-box-delegation`: the worker inherits the parent agent's harness, routing and sandbox policy (`cc` -> `cc`, `opencode` -> `opencode`, `omp` -> `omp`, plain `claude` -> plain `claude`); pass `--harness` or `--model` only to override explicitly (for example `--model 'magpie/ollama-cloud/glm-5.4#medium'`). Elsewhere check `hc templates` first, then launch the worker interactively with `hc run --bg --name <slug> --cwd <dir> ...`; use `agent-launch --subagent <harness> -- <native args>` (nono) only when the parent session itself is nono-sandboxed (`AGENT_SANDBOX=nono`), otherwise launch without nono via `agent-env <harness> ...`. Use `--no-daemon` for Codex, including in templates. Give the worker a scope, write boundaries, acceptance checks and your actual terminal address for `hc send <parent-id> "<result or blocker>"`. Require explicit authorization before it delegates further.
- **Worktrees and visibility.** Agents appear beneath their parent in the Herdr sidebar. Open a child from that list; click **Keep** in the upper right only when you want to retain that same terminal in a dedicated tab. Leave routine workers in the child list. `herdr-app` has no worktree command: create one with `git worktree add .worktrees/<slug> -b agent/<slug>`, run `agent-worktree-setup .worktrees/<slug>`, then start the worker with `--cwd` there. Keep one writer per checkout. Under `herdr-app`, `agent-route` refuses changing into or editing files in another worktree; inspect and verify with `git -C <worktree>` and commit verified work there.
- **GitHub access on the Pi.** Inside `agent-launch`, `gh` and `git push` over HTTPS work: nono's proxy injects the GitHub PAT, and the agent only sees a placeholder `GH_TOKEN`. Not for opencode: proxy mode blocks the localhost server it needs, so a normal opencode client runs its tools in the shared server outside nono, and a standalone one (`-s`) has no GitHub credentials. For Claude, nono is its only sandbox under `agent-launch` (once `regen-agent-host.sh` has installed `/etc/claude-code/nono/managed-settings.json`); there `aws`, `doppler`, `terraform` and `kubectl` have no credentials, so give work that needs them to a plain `claude` session instead. OpenCode's shared server may execute outside the client sandbox; its scoped environment and filesystem protections are unverified. Leave commits, pushes, and merges to the parent or operator. If a worker needs a special secret, put `--doppler PROJECT/CONFIG --secret NAME` before the harness name.
- **Wait and read.** Use `hc wait <child>` and `hc read --lines 80 <child>`. For a blocked worker, read its output and let the user handle the prompt. Preserve permission and trust prompts. Keep the worker and its terminal until you have read its result; retain workers needed for a fix round or awaiting the user's input.
- **Kimi gates.** `/kimi-advisor` and `/kimi-decompose` are deterministic manual gates recorded by the shared helper `~/.agents/skills/kimi-advisor/scripts/advisor_gate.py` under the gate directory for the harness (`~/.local/state/advisor-gates` for Claude, `~/.local/state/opencode/advisor-gates` for OpenCode, `~/.cache/omp/kimi-advisor` for omp, or `ADVISOR_GATE_DIR`). On `herdr-app`, a Kimi consultation runs as a visible `hc` worker (using `agent-launch --subagent` only when this session is nono-sandboxed, otherwise `agent-env`; the gate helper's redirect follows the same rule) and the gate is claimed for that child; never let a harness-native hidden Kimi fork run on a managed host. Gate records hold identifiers and metadata only, never raw prompts, diffs or secrets.

## Running jobs

- Start dev servers, watchers, slow builds, test suites and local CI from the agent that owns them with `hc run --bg --name <job> --cwd <dir> -- <command>`. The job is a visible child of that agent. Report a launch failure or refusal before switching execution methods, and never fall back to shell background mode (`&`, `nohup`, `setsid`) or the harness's background feature.
- Use `hc wait <job>` for a one-off job and `hc read --lines 80 <job>` to inspect output. For server readiness, `hc wait <job> --output <marker>` matches output printed after the wait starts. Use `hc read` if the marker has already appeared.
- Leave active servers available. Use `--outlive-parent` explicitly if a job needs to survive its owning session. Once you have collected a completed one-off job's output, use `hc rm <job>`. For an interactive worker that has finished its assignment, use `hc kill <child>` before removing its terminal if the agent is still running. Clean up only terminals you started and no longer need, and check with the user before closing a tab they kept.
- Long foreground suite or review runs are redirected by `agent-route check` with the exact `hc run` command. Run only that command in the child, then keep working or end your turn until it reports.

## Never

- Never stop, restart or update the person's core or app (`hc server stop|restart`, `hc update`) unless asked. The guard also denies `hc connect`, `hc server`, `hc update` and `hc machine`.
- Never launch bare `herdr-app` to inspect. Use `herdr-app ls` or `herdr-app status` when the app CLI is available.
- Use `hc` for Core terminals. A leaked `HERDR_PANE_ID` can point to an unrelated legacy pane.
- Never bypass host detection with a harness-native subagent or background shell on a managed host; on `ambiguous` or `unverified`, fix the host first.
