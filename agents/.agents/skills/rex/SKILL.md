---
name: rex
description: Use when `agent-mux` / `agent-route` detect the Rex host (`rex` with heuristic evidence from a live REX_BLOCK) and you are about to delegate to a subagent, scout, reviewer or implementer, start a background or long-running job, or operate visible Rex blocks. Verified against Rex 1.0.1; direct `rex` visible commands, explicit block targets, no `rex agent` command, and no server restarts or kills.
---

# rex

Rex (`rex 1.0.1`) hosts visible terminal blocks in windows. It is not Herdr Core/`hc` and not the Herdr terminal UI. This skill is the verified Rex command and ownership guide; the canonical dotfiles source is `agents/.agents/skills/rex/SKILL.md`.

## Host detection and repair

`agent-mux [--json]` returns one of `none`, `herdr-app`, `herdr`, `rex`, `ambiguous`, `unverified`; `agent-route state [--json]` returns the cached answer for this terminal and harness session. Rex evidence is `heuristic`: `REX_BLOCK` identifies the current block when Rex launched the process, but Rex reports no process ID, so ancestry cannot be proven. A single validated live Rex candidate is a compatibility heuristic, not strict session ownership proof; two live candidate hosts read `ambiguous`.

Detection validates `REX_BLOCK` strictly: it must be a full `block:<uuid>`, `rex block inspect "$REX_BLOCK" --json` must report that exact `block_id`, and `rex whoami --json` must place this caller in that block. Rex accepts labels and ID suffixes as targets, so always keep and use full block IDs from JSON. Rex itself warns that an inherited `REX_BLOCK` can be stale or describe another pane. Do not trust it alone: run `agent-mux --json`, `rex block inspect "$REX_BLOCK" --json`, `rex block ls --json` and `rex whoami --json` to see live state.

Precondition: `agent-mux` (or `agent-route state`) reports `rex` with `heuristic` evidence. On `herdr-app` use direct `hc` and the `herdr-app` skill; on `herdr` use `delegate-visibly` and the `herdr` skill; on `none` use the harness's normal standalone path with explicit model/effort. On `ambiguous` or `unverified`, do not delegate or launch hidden work: run `agent-mux --json`, start the session from the terminal/block that should host it, or unset the stale variable (`REX_BLOCK`, `HC_TERMINAL_ID`, `HERDR_ENV`/`HERDR_PANE_ID` as applicable), then retry. Quick foreground commands stay normal. See `docs/runbooks/cross-agent-routing.md` for owner repair steps.

## Commands (Rex 1.0.1)

`rex --help` lists these commands: `new`, `ls`, `run`, `split`, `send`, `capture`, `wait`, `block`, `session`, `window`, `whoami`, `kill`, `skill`, `api`, `events`. There is **no `rex agent` command** (and no `rex agent start`/`prompt`/`read`): launch a harness as a visible command with `rex run` or `rex window new`, then capture/wait on the returned block.

The agent guard allows reads, capture, wait, send, run, split, window `ls|list|inspect|new`, and block `ls|list|inspect|types|new|send|send-key|capture|stream|rename|close`, plus `whoami`, `version`, `actions`, `events`, `help`, `completion`, and checked `cp`. It refuses owner-only or unsafe verbs (`api`, `do`/Lua, `server`, `skill`, `config`, `hosts`, `login-server`, `open`, `forward`, `kill`, `new`, session/layout verbs, another `--server`/`-S`), arbitrary `REX_*` prefixes, `--env NAME` without a value, and `--shell` paths. Rex subcommands added by a later release are refused until listed; do not work around the guard.

### Inspect and target blocks

Every operation names its target explicitly: `-c <dir>` for the working directory, `-b <block>` for the block, and `-s`/`-w` where a command needs a session or window. Never act on whatever block happens to be focused and never rely on an implicit focused-block default.

```sh
rex block ls --json
rex block inspect "$REX_BLOCK" --json
rex whoami --json
rex window ls --json
rex window inspect <window> --json
```

Labels and ID suffixes may be ambiguous; use the full block ID returned by a prior JSON response. `REX_BLOCK` is only the current pane; `rex events` and some APIs need explicit targets rather than default focus.

### Delegated workers (visible, interactive)

```sh
rex run -c <dir> --label <slug> --focus=false --json -- \
  agent-launch --subagent <harness> -- <native args with an explicit model and effort>
# use agent-launch --subagent only when this session is nono-sandboxed (AGENT_SANDBOX=nono);
# otherwise launch without nono:
rex run -c <dir> --label <slug> --focus=false --json -- \
  agent-env <harness> <native args with an explicit model and effort>
```

This opens a visible new window/tab and prints JSON with `.block_ids[0]` (the worker's full block ID) and `.window_id`; keep the block ID. An interactive worker gets **no `--wait`** (do not pass `--wait` for an interactive agent). Read it with `rex capture -b <block> --trim`; talk to it with `rex send -b <block> "<text>"` and `rex send-key -b <block> enter`. To place a block beside an anchor only when the layout needs it, use `rex run --split <direction> -b <anchor-block> ...`; a named visible tab is `rex window new <name> -c <dir> --json -- <command...>`.

Use `--keep-open` for finite visible jobs whose output the user should be able to read after exit (the frozen launcher contract uses it for jobs and finite advisor/review runs); do not pass `--wait` for an interactive worker. For direct launches, always pin the approved model and effort in the native args; never use proprietary runtime models or `low`/`xhigh`/`max`/`auto`, and never silently fall back (`agent-delegate` inherits the parent policy unless overridden). If the pinned model, effort or host is unavailable, report the failure and stop. When this session is nono-sandboxed (`AGENT_SANDBOX=nono`), workers get `agent-launch --subagent` nono/Git protections; a non-sandboxed session launches workers without nono via `agent-env`. Leave commits, pushes and merges to the parent/operator unless the brief explicitly authorizes a branch commit. On `agents-pi`, agent workers may instead use the standalone `agent-delegate` queue (called from Herdr Core; see `pi-box-delegation`), but not from an unconfirmed Rex host.

### Jobs and waiting

```sh
rex run -c <dir> --label <job> --keep-open --json -- <command>
# keep .block_ids[0], then:
rex wait <block> --for 30s --json
rex capture -b <block> --trim
```

Start dev servers, watchers, slow builds, test suites and local CI as visible Rex blocks. Report a launch failure or refusal before switching execution methods; never fall back to shell background mode (`&`, `nohup`, `setsid`) or the harness's background feature. For server readiness, use `rex capture` or `rex wait` on the explicit block; do not assume output appeared in the focused block. Close only blocks you started (for example `rex block close <block>` after reading a finished one-off job), and check with the user before closing a block they kept.

## Ownership and worktrees

- You manage only the blocks you started. Track the full IDs from `.block_ids[0]` and `.window_id`; `rex block ls --json` lists live blocks. Never close, rename, interrupt or send to another agent's/owner's blocks.
- Never stop, restart or kill the Rex server or its processes (`rex server`, `rex kill`, `rex new`, session/layout verbs) unless the owner explicitly asks; agents must not run those commands at all. Do not pass `--server`/`-S`.
- One writer per checkout. For parallel writers or own-branch work, create a Git worktree (`git worktree add .worktrees/<slug> -b agent/<slug>`), run `agent-worktree-setup .worktrees/<slug>` as its own command, then start the worker with `-c <worktree>`. Under Rex, `agent-route` refuses `cd` into or editing files in another worktree; inspect and commit with `git -C <worktree>` and let that worktree's visible worker edit it. Pull requests, when asked for, use GitHub's native stacks (`gh stack`).

## Models, reviews and Kimi gates

DeepSeek V4.1 Flash 1214 high is the default; GLM-5.4 medium handles complex implementation and cross-family review of DeepSeek/visual work; Inkling 2 Small medium is explicit visual/UI only; Kimi K3.1 Pro medium is the gated read-only advisor/decomposer/complex or repeated-failure reviewer (one advice round or one decomposition revision; parent DeepSeek decides; owner confirms product ambiguity). No proprietary runtime models, no `low`/`xhigh`/`max`/`auto`, no automatic escalation, no silent fallback. Cross-family review matrix: DeepSeek routine -> GLM medium; GLM complex -> Kimi medium gated; Inkling visual -> GLM medium.

Kimi is used only at the eight registry triggers (new architecture/schema/API/data model; security/auth/data sensitivity; cross-cutting multi-module; ambiguity/high rollback cost; two failed cycles; four or more dependent tasks; migrations/ordering/parallelism; explicit user request). `/kimi-advisor` and `/kimi-decompose` are deterministic gates; automatic consultation is best-effort and must be labeled `automatic` and recorded. On Rex a Kimi worker is a visible `rex run ... --focus=false --json -- agent-launch --subagent <harness> -- <native args with pinned Kimi model>` block; create/claim the gate record with the shared helper `~/.agents/skills/kimi-advisor/scripts/advisor_gate.py` (`create --host rex`, then `claim --host rex --block-id <block> --label <label>`; `reconcile` before any retry after crash/timeout; `complete --result-path <path>`; `waive --reason <reason>` when explicitly waived). Gate directories: `~/.local/state/advisor-gates` (Claude hooks), `~/.local/state/opencode/advisor-gates` (OpenCode preflight), `~/.cache/omp/kimi-advisor` or `ADVISOR_GATE_DIR` (omp extension). Records hold identifiers and metadata only, never raw prompts, diffs, file contents or secrets. Claude hooks also block typed `/kimi-*` on non-`none` and hidden Kimi forks under managed/unsettled hosts, with Stop pending-gate cap 3 or explicit waive.

## Skill source and owner reconciliation

The source of this skill is dotfiles `agents/.agents/skills/rex/SKILL.md`. The owner already ran `rex skill setup` on the host; do not run `rex skill setup` again blindly and do not create duplicate SessionStart hooks. Rex's own hook installation (for Claude/Codex) is separate from our shared `agent-route` injector and T5B advisor hooks. The owner reconciles them once: inspect existing hook files and `SessionStart` entries (Claude `~/.claude/settings.json` and `/etc/claude-code/managed-settings.json`; Codex `~/.codex/hooks.json`) and the stowed skill links, keep a single `agent-route session-start` injector plus the single advisor policy pointer, and remove only duplicate Rex SessionStart hook entries carefully; never stop/restart Rex or its server without an explicit owner step. Exact inspection and rollback steps are in `docs/runbooks/cross-agent-routing.md`.
