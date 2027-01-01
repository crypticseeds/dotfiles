---
name: delegate-visibly
description: Use inside the Herdr terminal UI (`agent-mux` prints herdr with verified evidence; in herdr-app use the herdr-app skill, in rex use the rex skill) when you are about to delegate to a subagent, scout, reviewer or implementer, or start a background or long-running job - implementation, fixes from review feedback, builds, full test suites, dev servers, watchers, local CI. The harness blocks its own subagent and background features on managed hosts. Starts the worker with herdr agent start in a delegation tab or a Herdr worktree (never the main tab, max 2x2 per tab) using the shared model registry (DeepSeek 1214 high default, GLM-5.4 medium complex/review, Inkling 2 Small medium explicit visual/UI only, Kimi K3.1 Pro medium gated only) for Claude Code, opencode or omp. Waits with herdr agent wait, reads with herdr agent read, keeps a report file as a crash backup, and cleans up what it created. Overrides the herdr skill's "sibling pane in the current tab" default; load the herdr skill for CLI syntax. Do NOT use for quick edits or lookups you can do yourself.
---

# delegate-visibly

Run delegated workers in Herdr panes the user can see, so approvals and questions are answerable, without cluttering the tab that hosts this conversation. You stay the delegator: you place, start, brief, monitor, judge and clean up. The `herdr` skill (or `herdr --skill`) is the CLI reference; these rules override its default layout.

## Host selection

`agent-mux [--json]` and `agent-route state [--json]` detect the hosting multiplexer. Hosts are `none`, `herdr-app`, `herdr`, `rex`, `ambiguous` and `unverified`; evidence is `none`, `verified`, `heuristic`, `ambiguous` or `unverified`. Nearest ancestry-verified host wins. Heuristic evidence is one validated live host candidate (such as an OpenCode shared server outside every terminal); it is a compatibility heuristic, not strict ownership proof, and multiple live candidates read as `ambiguous`.

| Host | Worker path |
|---|---|
| `herdr-app` (Herdr Core, direct `hc`) | Load the `herdr-app` skill. `hc run --bg --name <slug> --cwd <dir> agent-launch --subagent <harness> -- <native args>` only when this session is nono-sandboxed (`AGENT_SANDBOX=nono`), otherwise `hc run --bg --name <slug> --cwd <dir> -- agent-env <harness> <native args>`; then `hc wait`/`hc read`; on agents-pi use `agent-delegate` (`pi-box-delegation`). |
| `herdr` (Herdr terminal UI) | This skill: visible panes, delegation tabs and Herdr worktrees, `herdr agent start|prompt|wait|read`. |
| `rex` | Load the `rex` skill. `rex run -c <dir> --label <slug> --focus=false --json -- agent-launch --subagent <harness> -- <native args>` only when this session is nono-sandboxed (`AGENT_SANDBOX=nono`), otherwise `... -- agent-env <harness> <native args>`; keep `.block_ids[0]`, then `rex capture -b <block> --trim` / `rex wait <block> --for 30s --json`. Never operate on an implicit focused block. |
| `none` | You are not inside a managed multiplexer: use the harness's normal standalone delegation path with explicit model and effort. `/kimi-*` uses the pinned read-only Kimi path only when standalone. |
| `ambiguous` / `unverified` | Do not delegate or launch hidden work. Run `agent-mux --json`, start the session from the terminal that should host it, or unset the stale multiplexer variable, then retry. |

Do not trust `HERDR_ENV=1` alone: it leaks into terminals started from another host. On `ambiguous` or `unverified`, quick foreground commands stay normal, but native delegation, background commands and long jobs are refused until repaired. Never fall back to harness-native hidden subagents or background shells under a managed host.

## Does this task earn a pane?

| Work | Where it goes |
|---|---|
| Quick edit you can do and verify yourself | Do it yourself. No worker. |
| Read-only: code review, security review, research, a test or build run that only reports | A visible worker in a pane (explicit model), no worktree. Inside Herdr the harness refuses hidden subagents (Agent/Task tool) and background shell calls. |
| Writer or long runner that will likely block (approvals, questions, judgment calls) or run long | A visible worker, placed per the topology below. |
| Fixer for review feedback, when the fix is long or needs permissions | Prefer the original worker's pane (same session keeps its context). Otherwise a new pane in the same tab or worktree as the work it fixes. |
| User asks to watch something | A visible worker, even if it would otherwise stay hidden. |

A pane must earn its existence. When in doubt, keep it inline.

## Topology

Hard rules:

1. **Main tab stays clean.** The main tab hosts this conversation (`$HERDR_TAB_ID`). Never split it or start workers in it, unless the user explicitly says "same tab" / "next to me" (then still max 2x2).
2. **Max 2x2 per tab.** At 4 panes (the user's panes count too), open a new tab. Check `pane_count` before splitting: `herdr tab list --workspace <ws> | jq -c '.result.tabs[] | {tab_id,label,pane_count}'`.
3. **Workers on the same work share a tab**, one per pane: e.g. implementer, its test runner and its fixer side by side.
4. **One writer per checkout.** While a worker writes in your checkout, you do not edit files it may touch.

| Situation | Placement |
|---|---|
| Single writer, nothing else editing the repo | A pane in a delegation tab in the current workspace, cwd = your checkout |
| Parallel writers on the same repo, or work that belongs on its own branch | A Herdr worktree (its own linked workspace, branch `agent/<slug>`); the worker runs in its root pane |
| More workers for that same worktree | 2x2 fill inside that worktree workspace's tab, then a new tab there |
| Unclear whether isolation is needed | Ask the user |

Fill order inside a tab (always `--no-focus`, parse every ID from the JSON):

```
+---------+---------+
| 1 root  | 2       |   2 = split 1 --direction right
+---------+---------+   3 = split 1 --direction down
| 3       | 4       |   4 = split 2 --direction down
+---------+---------+
```

```bash
# New delegation tab in the current workspace (pane 1 = .result.root_pane.pane_id)
herdr tab create --workspace "$HERDR_WORKSPACE_ID" --cwd "$PWD" --label agents --no-focus
# Panes 2-4 (.result.pane.pane_id)
herdr pane split <pane1> --direction right --cwd "$PWD" --no-focus
herdr pane split <pane1> --direction down  --cwd "$PWD" --no-focus
herdr pane split <pane2> --direction down  --cwd "$PWD" --no-focus

# Herdr worktree (check `herdr worktree list --cwd "$PWD"` first; reuse with `herdr worktree open`)
herdr worktree create --cwd "$PWD" --branch agent/<slug> --label <slug> --no-focus
# Then, as its own command, with the new worktree's `.path` from `herdr worktree list --cwd "$PWD"`
agent-worktree-setup <worktree-path>
```

Herdr sets nothing up in a new worktree, so it has no `.venv`. Run `agent-worktree-setup <worktree-path>` after every `herdr worktree create`, before the worker starts. It runs `uv sync --frozen` (locked dependencies only) when the project has a `uv.lock` and does nothing otherwise.

Label extra tabs by purpose (`agents-2`, `tests`). Use only Herdr worktrees inside Herdr: no `git worktree add`, no `EnterWorktree`. Pipes, `&&` and `jq` are fine with `herdr` commands. Under Herdr Core and Rex, `agent-route` refuses `cd` into or editing files in another worktree; use that worktree's own visible worker, and inspect/commit with `git -C <worktree>`. One writer per checkout in every host.

## Start the worker

Start the worker once with `herdr pane run <pane> '<launcher> <harness> <native args>'` (Herdr TUI placement; for Herdr Core use direct `hc` and the `herdr-app` skill; for Rex use `rex run` and the `rex` skill). Use `agent-launch --subagent` as the launcher only when this session is nono-sandboxed (`AGENT_SANDBOX=nono`); otherwise launch without nono via `agent-env` (`agent-env --gateway claude` for a gateway Claude worker). For Claude, nono is its only sandbox under `agent-launch` (once `regen-agent-host.sh` has installed `/etc/claude-code/nono/managed-settings.json`); there `aws`, `doppler`, `terraform` and `kubectl` have no credentials, so give work that needs them to a plain `claude` session instead. OpenCode's shared server may execute outside the client sandbox; its scoped environment and filesystem protections are unverified. Workers may inspect Git and GitHub. Leave commits, pushes, and merges to the parent or operator. For a worker that needs a special secret, put `--doppler PROJECT/CONFIG --secret NAME` before the harness name.

Default kind is the harness you are running in: `claude` in Claude Code, `opencode` in opencode, `omp` in omp. Use another kind only when the user asks; when the user asks for opencode workers, follow the `opencode-workers` skill instead of this section. Native arguments go after `--`. For direct launches, pass the exact approved registry model and effort explicitly; never use proprietary runtime models or `low`/`xhigh`/`max`/`auto`, never auto-escalate or silently fall back (`agent-delegate` inherits the parent policy unless overridden). If the pinned model, effort or host is unavailable, report the failure and stop.

Claude has two modes: plain `claude` is Anthropic-direct (provider models only, no model routing policy), and `cc` / `agent-launch -g claude` is the Magpie gateway session where the routing policy applies. A Claude worker that must run the registry's Magpie models therefore needs gateway mode: use `agent-launch --subagent -g claude -- ...` (nono only from a nono-sandboxed session; otherwise `agent-env --gateway claude ...`; the `agent-delegate` queue follows the parent), or `herdr pane run <pane> 'cc ...'`. `herdr agent start --kind claude` starts plain `claude` and is only for Anthropic-model workers. The `claude` row in the table below is the gateway (`cc`) worker; plain `claude` uses Anthropic model IDs (for example `sonnet`).

| Kind | DeepSeek 1214 high (default) | GLM-5.4 (complex implementation and cross-family review) | Inkling 2 Small medium (explicit visual/UI only) | Kimi K3.1 Pro medium (gated only) |
|---|---|---|---|---|
| claude | `-- --agent implementer --model ollama-cloud/deepseek-v4.1-flash:1214 --effort high` | `-- --agent code-reviewer --model ollama-cloud/glm-5.4 --effort medium` (or `security-reviewer`) | explicit visual/UI worker with `--model ollama-cloud/inkling-2-small --effort medium` | visible launcher + gate only: `--agent kimi-advisor --model ollama-cloud/kimi-k3.1-pro --effort medium` |
| omp | `-- --model magpie/ollama-cloud/deepseek-v4.1-flash:1214:high --thinking high` | `-- --model magpie/ollama-cloud/glm-5.4:high --thinking high` (owner-approved omp mapping; registry role is medium; never low) | not used on omp (registry-only for omp) | visible launcher + gate only: `--model magpie/ollama-cloud/kimi-k3.1-pro:medium --thinking medium` |
| opencode | create session with `worker-deepseek`, then `-- --session <id>` | `worker-glm` for complex implementation; `reviewer-glm` or `code-reviewer` for read-only review | `worker-inkling` (explicit visual/UI only) | `kimi-advisor` via `/kimi-advisor` / `/kimi-decompose` commands only |

Claude subagents are pinned in `agents/.agents/subagents/` to the shared registry: `implementer` and `codebase-researcher` DeepSeek 1214 high; `code-reviewer` and `security-reviewer` GLM-5.4 medium; `kimi-advisor` Kimi K3.1 Pro medium read-only. `omp` role mappings are in `omp/.omp/agent/config.yml` (GLM high owner-approved adapter; no fallback chains; `advisor.enabled: false`). OpenCode agent names and models are in `opencode/.config/opencode/agents/`: `worker-deepseek` (`magpie/ollama-cloud/deepseek-v4.1-flash:1214#high`), `worker-glm` (`magpie/ollama-cloud/glm-5.4#medium`), `worker-inkling` (`magpie/ollama-cloud/inkling-2-small#medium`), `reviewer-glm` / `code-reviewer` (`magpie/ollama-cloud/glm-5.4#medium`, read-only), `kimi-advisor` (`magpie/ollama-cloud/kimi-k3.1-pro#medium`, read-only, gated).

`<name>` is the subagent (e.g. `implementer`). The opencode TUI has no `--agent` or `--model` flag (`opencode --agent x` exits 1), so an opencode worker gets its agent, model and effort from a session created first, as its own command:

```bash
opencode api post /api/session -d '{"id":"ses_<repo>_<slug>","title":"<role>","agent":"worker-deepseek","model":{"providerID":"magpie","id":"ollama-cloud/deepseek-v4.1-flash:1214","variant":"high"},"location":{"directory":"<checkout or worktree path>"}}'
```

Use `worker-glm` with `ollama-cloud/glm-5.4` / `medium` for complex implementation, `worker-inkling` with `ollama-cloud/inkling-2-small` / `medium` only for explicit visual/UI work, and `reviewer-glm` (or `code-reviewer`) with `ollama-cloud/glm-5.4` / `medium` for review. The pane's status bar then shows the agent, model and effort. Messaging, reading and unblocking that session through the opencode API are in the `opencode-workers` skill.

OpenCode `/kimi-advisor` and `/kimi-decompose` are deterministic, model-bound commands (`kimi-advisor`, Kimi medium, read-only). Their shell preflight (`~/.config/opencode/scripts/kimi-gate-preflight.py`) creates the required gate record through `~/.agents/skills/kimi-advisor/scripts/advisor_gate.py` in `~/.local/state/opencode/advisor-gates` on `none` and lets the pinned read-only native Kimi child run; on managed `herdr-app`/`herdr`/`rex` it aborts with the exact visible launcher route and claim command, and on `ambiguous`/`unverified` it aborts with host-repair text. `omp` `/kimi-*` uses the host-aware `kimi-advisor.ts` extension and `~/.cache/omp/kimi-advisor` (or `ADVISOR_GATE_DIR`); Claude uses the T5A skills/subagent plus T5B hooks in `~/.local/state/advisor-gates` (typed `/kimi-*` blocked on non-`none`, hidden Kimi Skill/Agent/Task forks blocked under managed/unsettled, PreModelSwitch allowlist, Stop pending-gate cap 3 or explicit waive). All Kimi paths are read-only, one advice round or one decomposition revision, return advice only; the parent DeepSeek decides and the owner confirms product ambiguity. Gate records hold identifiers and metadata only, never raw prompts, diffs, file contents or secrets.

Rename the pane first. Then choose exactly one launch path:

```bash
herdr pane rename <pane> "<role>"     # e.g. impl-auth, test-auth, fix-auth
# Direct Claude session (Herdr TUI):
herdr agent start <agent-name> --kind claude --pane <pane> --timeout 90000 -- --agent implementer --model ollama-cloud/deepseek-v4.1-flash:1214 --effort high
# omp worker:
herdr agent start <agent-name> --kind omp --pane <pane> --timeout 90000 -- --model magpie/ollama-cloud/deepseek-v4.1-flash:1214:high --thinking high
# opencode worker (create the session first as above):
herdr agent start <agent-name> --kind opencode --pane <pane> --timeout 90000 -- --session ses_<repo>_<slug>
```

`<agent-name>` is unique and matches `[a-z][a-z0-9_-]{0,31}`. For `agent start`, inspect `herdr agent read <agent-name> --source visible` after startup because an update or trust dialog can sit on screen while Herdr reports `idle`. If startup is blocked, read the pane and ask the user. If launch or detection fails, report it.

## Brief it

Write the brief to a file, then send it. The brief is self-contained (the worker has none of this conversation): goal, scope and paths, constraints, acceptance criteria with exact checks, the worktree and branch if any, the pinned model and effort, and this closing instruction:

    When finished, give your complete final report as your last reply, ending with a
    `## Remember` section (lessons the next worker should know, one line each, or "none").
    Also write it to /tmp/agent-reports/<slug>.md, then state DONE. If anything blocks you,
    ask in this session and wait.

```bash
mkdir -p /tmp/agent-prompts /tmp/agent-reports
rm -f /tmp/agent-reports/<slug>.md        # a stale report would look like completion
```

Then send a pointer to the brief as its own Bash command:

```bash
herdr agent prompt <agent-name> 'Read /tmp/agent-prompts/<slug>.md and follow it exactly.'
```

Never `"$(cat ...)"`, a backtick, a pipe or `&&` in a herdr command, not even inside single quotes: Claude Code then runs it inside the sandbox, which blocks the herdr socket (`PermissionDenied: Operation not permitted`). Short text works inline as one single-quoted argument (newlines are fine, write `'` as `'\''`).

The report file is deliberate, despite the herdr skill's advice against asking for file output up front: it is the backup if the worker crashes, its pane closes, or its answer scrolls out of reach.

## Wait and read

Submit every prompt first when running several workers. Then wait with the multiplexer's own wait command, as its own visible command:

```bash
herdr agent wait <agent-name> --timeout 1800000          # returns on idle, done or blocked
herdr agent read <agent-name> --source recent-unwrapped --lines 200
```

Do not use harness-native background mode for the delegated work. On a managed host, a background shell call is allowed only when every command in it is a visible child operation of the host (for example `herdr agent wait <agent-name>` alone); a chain or any non-host command in background mode is refused by `agent-route`. Run quick waits foreground and end your turn until the worker reports when the wait is long. For one short task, `herdr agent prompt ... --wait --timeout <ms>` replaces the separate wait. Then:

- **done / idle:** read the agent's output. That is the primary result. Use `/tmp/agent-reports/<slug>.md` when the read does not show the full report.
- **blocked:** read the pane, tell the user "`<role>` in tab `<label>` needs your input", and ask before answering approvals or questions on its behalf. Wait again afterwards.
- **timeout or stalled:** not proof the prompt was lost. Read the pane before resubmitting; wait again if it is still working.
- **agent or pane gone:** read the report file if it exists, and tell the user the worker exited.

## Judge, then clean up

1. Judge the work yourself against the brief. A worker's success claim is not evidence. Handle its `## Remember` section as the `orchestrate` skill's Verify step says.
2. **Accepted:** close the panes and tabs you created for it (`herdr pane close <pane>` / `herdr tab close <tab>`), and delete its `/tmp/agent-prompts/<slug>.*`. Keep the report until your final answer. For a worktree, merge and remove it per the `orchestrate` skill's "Integrate and clean up".
3. **Rejected or unclear:** keep the pane. Send the correction to the same session (`herdr agent prompt <agent-name> "..."`) and wait again. Tell the user where it lives and what is wrong.

## Track what you created

Keep a running list in the conversation of every tab, pane, agent name and worktree workspace you created, with its purpose. Use it to respect the 2x2 cap, to route follow-ups to the right worker, and for precise cleanup. After delegating, tell the user where each worker lives (tab label, pane role, worktree branch). When workers finish, summarize their results in the conversation; don't make the user read the panes.

Close only what you created. Never `workspace close --group` unless the user asked to close the whole worktree group.

## Troubleshooting

- `Operation not permitted` on a `herdr` command means the command sandbox blocked the Herdr socket. Rerun outside the sandbox or ask the user to allow it; Herdr is not down.
- IDs can change after `pane move`; prefer agent names, and re-read IDs from JSON rather than trusting old ones.
- `ambiguous` or `unverified` from `agent-mux --json` means host repair is needed; do not guess a host or launch a hidden worker. See `docs/runbooks/cross-agent-routing.md`.
