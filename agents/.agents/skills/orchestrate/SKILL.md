---
name: orchestrate
description: Use when a task is big enough to plan and split - multi-step features, refactors, or fixes where work should be delegated, independently reviewed, and verified against concrete acceptance criteria. Choose the model from the shared registry, route through the detected visible host (direct hc, Herdr TUI or Rex; standalone queue on agents-pi), gate Kimi consultations, and verify the results yourself. Skip for small edits you can do and verify directly.
---

# orchestrate

You are the orchestrator. You do not trust a worker's success claim: you verify it. Work is done only when every acceptance criterion has a PASS backed by evidence.

Shared policy: `agents/.agents/model-routing/models.json` (live `~/.agents/model-routing/models.json`), `agents/.agents/model-routing/advisor-contract.md` and `docs/model-routing.md`. Harness adapters may change model ID syntax and permissions only; they never change approved models, efforts, roles, triggers or review mapping.

## Routing policy (summary)

| Model | Exact Magpie ID | Effort | Roles |
|---|---|---|---|
| DeepSeek V4.1 Flash 1214 | `magpie/ollama-cloud/deepseek-v4.1-flash:1214` | high | Default for chat, planning, design, routine decomposition, standard implementation, routine CI, investigation and parent decisions |
| GLM-5.4 | `magpie/ollama-cloud/glm-5.4` | medium | Complex implementation; cross-family review of DeepSeek routine and Inkling visual/UI work |
| Inkling 2 Small | `magpie/ollama-cloud/inkling-2-small` | medium | Explicit visual/UI implementation only (explicit assignment; never routine work) |
| Kimi K3.1 Pro | `magpie/ollama-cloud/kimi-k3.1-pro` | medium | Gated read-only design advisor, complex decomposer, complex reviewer and repeated-failure reviewer |

- DeepSeek 1017 is deprecated and not routed; no proprietary runtime models; no `low`/`xhigh`/`max`/`auto`; no automatic model escalation and no silent fallback. Pin model and effort explicitly on every agent and delegation; if the pinned model, effort or host is unavailable, stop and ask.
- `omp` adapter mapping is owner-approved: omp's catalog lacks GLM-5.4 `medium` and clamps medium to the forbidden `low`, so omp runs GLM roles at `glm-5.4:high` (`complex`, `review`). The registry role is still GLM-5.4 medium for harnesses that support it; omp never runs GLM at low.
- **Cross-family review matrix is mandatory; never self-review:** DeepSeek-authored standard/routine -> GLM-5.4 medium; GLM-authored complex -> Kimi K3.1 Pro medium (gated); Inkling-authored visual/UI -> GLM-5.4 medium. Normal review is GLM. Kimi review is reserved for complex GLM-authored work, repeated/conflicting failures or an explicit user request.
- **Kimi triggers (only these):** new architecture/schema/API/data model; security/authentication/data sensitivity; cross-cutting multi-module changes; ambiguity or high rollback cost; two failed implementation/CI/review cycles; four or more dependent tasks; migrations/ordering/parallelism; explicit user request. Kimi is read-only, has no shell/no subagents, returns advice only, and gets at most one advice round or one decomposition revision per request. The DeepSeek parent investigates, frames the question, verifies Kimi's advice and decides; the owner confirms product ambiguity. Never auto-invoke Kimi for routine work.
- **Kimi gates per harness:** `/kimi-advisor` and `/kimi-decompose` are deterministic manual gates; automatic DeepSeek consultation is best-effort, must be labeled `automatic` and recorded. Gate records live in the harness gate directory (`~/.local/state/advisor-gates` for Claude, `~/.local/state/opencode/advisor-gates` for OpenCode, `~/.cache/omp/kimi-advisor` or `ADVISOR_GATE_DIR` for omp) through the shared helper `~/.agents/skills/kimi-advisor/scripts/advisor_gate.py`; records contain identifiers and metadata only, never raw prompts, diffs, file contents or secrets. OpenCode commands preflight via `~/.config/opencode/scripts/kimi-gate-preflight.py` (standalone `none` allows the pinned native child; managed prints the visible route and aborts; `ambiguous`/`unverified` requests repair). omp `/kimi-*` is the host-aware `kimi-advisor.ts` extension (standalone headless pinned run; managed visible job/claim/reconcile; refuses missing helper/host). Claude uses the T5A skills/subagent plus T5B generated hooks (typed `/kimi-*` blocked on non-`none` and creates a required gate; PreToolUse blocks hidden Skill/Agent/Task forks under managed/unsettled; PreModelSwitch allowlist; Stop blocks a pending gate up to 3 times or explicit waive; SessionStart policy pointer). Complete or waive a pending gate; never bypass a gate with a hidden fork.

Claude subagents are pinned in `agents/.agents/subagents/` (`implementer`/`codebase-researcher` DeepSeek high; `code-reviewer`/`security-reviewer` GLM medium; `kimi-advisor` Kimi medium read-only). OpenCode uses `worker-deepseek`, `worker-glm`, `worker-inkling`, `reviewer-glm`/`code-reviewer`, and gated `kimi-advisor`. omp role mappings are in `omp/.omp/agent/config.yml`, with `advisor.enabled: false` and no fallback chains.

## 1. Spec and plan (before any delegation)

1. Clarify the goal. Ask unresolved questions inline with AskUserQuestion, not in a document. Product ambiguity goes to the owner.
2. Write the plan as markdown in `docs/plans/<slug>.md` (specs in `docs/specs/`). Use HTML only if the plan needs a diagram or preview the user must judge (see `html-deliverable`).
3. Every task in the plan carries:
   - **Scope**: files, paths or areas it may touch, and what it must not touch (owned paths/write boundaries).
   - **Acceptance criteria**: numbered, each with the exact check (command and expected result, or observable behavior). "Works correctly" is not a criterion.
   - **Out of scope**: what a worker must report, not fix.
   - **Model and effort**: explicit registry model/effort (DeepSeek 1214 high by default; GLM-5.4 medium for complex implementation/cross-family review; Inkling 2 Small medium only for explicit visual/UI work; Kimi K3.1 Pro medium only through a gate) with one line of reasoning and invocation rule.
   - **Reviewer**: reviewer model and effort from the review matrix, kept cross-family.
   - **Dependencies/parallelism** and, for a large decomposition, the partial-vs-full completion rule.
4. Complex design or decomposition triggers (architecture/schema/API/data model, security/auth/data sensitivity, cross-cutting modules, ambiguity/high rollback cost, four or more dependent tasks, migrations/ordering/parallelism, or an explicit user request) may use the gated `/kimi-advisor` or `/kimi-decompose` path for one advice round or one decomposition revision; the parent decides what to accept and the owner confirms product ambiguity.
5. Get the user's approval of the plan before delegating. Tasks that touch the same files run sequentially; independent tasks may run in parallel in separate worktrees. Each parallel writer gets its own worktree on `agent/<slug>`; one writer per checkout.

## 2. Delegate

- First select the host with `agent-mux` (or `agent-route state`): plain output is one of `none`, `herdr-app`, `herdr`, `rex`, `ambiguous`, `unverified`; `--json` adds `host`, `evidence` (`none`, `verified`, `heuristic`, `ambiguous`, `unverified`), `session` and `candidates`. Nearest ancestry-verified host wins; a single validated live candidate is `heuristic` (compatibility heuristic, not strict ownership proof; shared OpenCode servers may read `heuristic` or `ambiguous`); no host indicators is `none`.
  - `herdr-app` (verified/heuristic): load the `herdr-app` skill and use direct `hc`: `hc run --bg --name <slug> --cwd <dir> agent-launch --subagent <harness> -- <native args with explicit model/effort>`, then `hc wait <child>` and `hc read --lines 80 <child>`; jobs use `hc run --bg --name <job> --cwd <dir> -- <command>`. On `agents-pi`, agent workers use the standalone `agent-delegate` admission queue (`pi-box-delegation`), which calls `hc` directly; jobs stay direct `hc`. Use `agent-launch --subagent` only when this session is nono-sandboxed (`AGENT_SANDBOX=nono`); otherwise launch the worker without nono via `agent-env [--gateway] <harness> <native args>`. For a Claude worker that uses the model routing policy's Magpie models, use gateway mode (`agent-launch --subagent -g claude -- ...` when sandboxed, `agent-env --gateway claude ...` otherwise); plain `claude` is Anthropic-direct.
  - `herdr` (TUI): load `delegate-visibly` for visible pane placement (`herdr agent start|prompt|wait|read`, `herdr pane run`, Herdr worktrees).
  - `rex`: load the `rex` skill; visible workers use `rex run -c <dir> --label <slug> --focus=false --json -- agent-launch --subagent <harness> -- <native args>` only when this session is nono-sandboxed (`AGENT_SANDBOX=nono`), otherwise `... -- agent-env [--gateway] <harness> <native args>`; keep `.block_ids[0]`, then `rex capture -b <block> --trim` / `rex wait <block> --for 30s --json`; finite jobs use `--keep-open`. Never act on an implicit focused block or invent a `rex agent` command.
  - `none`: standalone host: use the harness's normal native tool path with explicit approved model/effort; `/kimi-*` may use the pinned read-only Kimi path only when truly standalone.
  - `ambiguous` / `unverified`: do not delegate, start background/long jobs, or fall back to hidden native subagents. Run `agent-mux --json`, start the session from the terminal that should host it, or unset the stale multiplexer variable, then retry. Quick foreground commands stay normal.
- Under a managed host never use harness-native hidden subagents/background features; `agent-route` (Claude/Codex hooks, OpenCode `mux-route.ts`, omp `mux-route.ts`) and the generated configs refuse them and redirect with the exact visible command. Use visible host workers/jobs for delegated agents, scopes, reviewers, implementers, test suites, builds, dev servers, watchers and local CI (quick targeted checks and named-file test runs stay normal). Direct `hc`/Rex commands are used without an intermediary wrapper. Never fall back to shell background mode (`&`, `nohup`, `setsid`).
- Worktree and stack protections: under Herdr Core and Rex, `agent-route` refuses `cd` into or editing files in another worktree; start that worktree's own visible worker, inspect and commit with `git -C <worktree>`, and run `agent-worktree-setup <path>` for a new worktree. Pull requests are stacked with GitHub's native stacks (`gh stack`); a plain `gh pr create` is refused.
- Research and read-only review: use the orchestrator's checkout and an explicit approved model. In Core start them as visible `hc` children; in Rex as visible blocks; in the Herdr TUI via `delegate-visibly`; on `none` use the harness's normal tool path.
  - `codebase-researcher`: DeepSeek 1214 high (`investigation`).
  - `code-reviewer`: GLM-5.4 medium (`standard-reviewer`); `security-reviewer`: GLM-5.4 medium (add it when the change touches auth, secrets, IAM, network, input handling, CI or sensitive data).
  - Kimi K3.1 Pro medium review (read-only, gated): only for complex GLM-authored work, repeated/conflicting failures or an explicit user request. Use `/kimi-advisor` or the visible host route with a gate record; never a hidden fork on a managed host.
- Implementation and fixes: use an explicit worker from the registry: `worker-deepseek` / `implementer` (DeepSeek 1214 high) for standard scoped work; `worker-glm` (GLM-5.4 medium; omp `glm-5.4:high`) for complex or cross-cutting implementation; `worker-inkling` (Inkling 2 Small medium) only when the user or brief explicitly assigns visual/UI work. Use a worktree on `agent/<slug>` for parallel writers or own-branch work; keep one writer per checkout. Quick edits you can verify yourself need no worker. Require explicit authorization before any worker delegates further.
- Each delegation prompt contains: the task spec with acceptance criteria verbatim, scope and out-of-scope items, write boundaries, the checkout or worktree path and branch, the pinned model and effort, the reviewer model, the report path, and the contract below. If the target model, effort or host is unavailable, the delegation fails visibly; no silent substitution.
- Spend your own tokens on planning, specs, judgment, integration and verification. Delegate bounded work when it pays for itself.

## 3. Verify (never skip)

After a worker reports:

1. Run the acceptance checks yourself, inside the worker's worktree. Do not accept the worker's output as evidence. For a worker with read-only Git metadata (`agent-launch --subagent`), review its working-tree diff, including any new files.
2. Request independent cross-family review per the matrix: `code-reviewer` / `reviewer-glm` (GLM-5.4 medium) with the plan and diff range; add `security-reviewer` for security-sensitive changes; use the gated Kimi review only when the matrix/trigger calls for it (complex GLM-authored work, two failed cycles, repeated/conflicting failures or explicit user request). Pass the acceptance criteria so the review is judged against them.
3. Build a criteria table: each criterion PASS / FAIL / UNVERIFIED with evidence.
4. Read the report's `## Remember` section. Save only lessons that are durable, non-obvious and not already recorded in the repo, using your memory rules (update an existing memory rather than adding a duplicate). A worker's lesson is a claim like any other: confirm it before saving it. Drop the rest.

## 4. Heal

- Any FAIL, UNVERIFIED, or blocking review finding goes back to the implementer (same pane/session or visible child) as a corrective task that names the failing criteria and findings.
- After two failed implementation, CI or review cycles, the `two-failed-cycles` Kimi trigger applies: consult Kimi read-only review through the gate (best-effort automatic labeled `automatic` and recorded, or explicit `/kimi-advisor`), and have the parent decide the fix. There is no automatic model escalation and no silent fallback; if the pinned model or host is unavailable, stop and ask.
- Re-verify from step 3. Maximum 3 heal rounds per task. Then stop, summarize what was tried and learned, and ask the user. Product or policy ambiguity goes to the owner.

## Integrate and clean up (after a task is verified)

If the worker left verified edits uncommitted because Git metadata was read-only, the parent commits only those edits in the worker's worktree before merging. Get authorization if the task does not already authorize a commit. When the worker could commit to its own branch, merge its verified commit as usual.

Run from your own checkout, one task at a time:

    git merge agent/<slug>                 # stop and ask on any conflict you cannot resolve trivially
    # re-run the task's acceptance checks on the merged result
    # close the worker's terminals/blocks first (see Terminal lifecycle)
    # Core: git worktree remove <path>
    # Legacy TUI: herdr worktree remove --workspace <worktree-ws>
    git branch -d agent/<slug>             # never -D

Where `agent-clean` is installed, run `agent-clean <worktree-path>` afterwards for leftovers. You own this cleanup; do not leave it to the user. Never remove a worktree or branch whose work is unmerged, unverified, or still needed for a heal round. Workers that ran in your own checkout have no worktree or branch to merge: verify their diff in place.
- Never weaken a criterion or a test to get a pass. If a criterion is wrong, say so and ask.
- Git rules from AGENTS.md still apply: never commit, push or open a PR unless the user asks; PRs, when asked for, use `gh stack`.

## 5. Finish

Report what changed, the criteria table with evidence, review verdicts (including the reviewer model), which model/effort and host worker ran each task, any Kimi gate records (mode, trigger, state, result) and any escalations or waivers, and open concerns. Review the terminal lifecycle first, then run `agent-clean` and check `git worktree list` for leftover `agent/*` worktrees. Your merges of `agent/*` branches are local; do not commit further, push, or open a PR unless the user asks.

## Terminal lifecycle

In Herdr Core, follow `herdr-app` for reading, waiting and cleaning up child terminals (direct `hc`). In Rex, follow the `rex` skill: keep the full block IDs from `.block_ids[0]`, capture/wait explicitly on those blocks, manage only blocks you started, and never restart or kill the Rex server. Retain workers needed for a fix round or awaiting the user's input. List retained workers, jobs and blocks in the report. The pane rules below apply to the Herdr TUI.

After each verification pass, decide for every pane you spawned. Never touch panes you did not spawn.

- **Close** when the task is verified PASS on every criterion and its review is clean, and the agent has no further role in this plan. Read its report first (`herdr agent read`), then `herdr pane close`, so the space returns to you and the 2x2 tab stays usable.
- **Keep** when the agent will plausibly be needed again for the same task: a FAIL, UNVERIFIED criterion, or review finding is going back to it (its loaded context makes the fix cheaper), the user is mid-conversation with it, or it is blocked on an approval. Tell the user the pane id and why it stays open.
- **Need more room**: when a tab is at 4 panes, open a new tab (see `delegate-visibly`), or close a pane whose task is verified and least likely to need rework, never one that is blocked or mid-heal.
- **Sweep at finish**: before your final report, check your list of created tabs and panes (and `herdr pane list`) and close every one still open that you no longer need. Anything left open must be named in the report with the reason.
- A pane that is `idle` is not automatically done. Only your own verification result closes it.

## Worker contract (include in every delegation)

Work only inside the given checkout or worktree. Report each acceptance criterion as PASS/FAIL/UNVERIFIED with evidence. If the launcher makes Git metadata read-only (`agent-launch --subagent`), leave edits uncommitted for the parent. Otherwise, when every criterion passes and you have an assigned `agent/<slug>` branch, commit your change there (Conventional Commits, no AI attribution). Never push or touch other branches. If the assigned model, effort or host is unavailable, report the failure and stop; never substitute another model or fall back silently. End the report with a `## Remember` section: lessons the next worker on this project should know (a non-obvious convention, a gotcha, a command that works), one line each, or "none". Write the final report to the given path, then state DONE. If blocked by an approval or a question, ask in your session and wait. Report out-of-scope problems; do not fix them.
