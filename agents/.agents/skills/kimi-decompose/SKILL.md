---
name: kimi-decompose
description: Explicit Kimi K3.1 Pro decomposer. Use only when the user invokes /kimi-decompose to split a decided outcome into ordered tasks with boundaries and acceptance checks. Deterministic manual gate; never invoked by the model on its own.
disable-model-invocation: true
context: fork
agent: kimi-advisor
background: false
---

# Kimi decompose

Shared policy: `agents/.agents/model-routing/models.json` and `agents/.agents/model-routing/advisor-contract.md` (live under `~/.agents/model-routing/`). This skill is the manual `decomposition` gate; `/kimi-advisor` is the `design-advice` and `review` gate. Both run the `kimi-advisor` agent, which is pinned to Kimi K3.1 Pro at effort `medium` and is read-only.

## Host gate (the parent session, before this skill forks)

This skill forks a harness-native subagent, which is only allowed on a standalone host.

1. Run `agent-mux` once and use its host word.
2. `none`: the fork below runs as written.
3. `herdr-app`, `herdr` or `rex`: do not let the fork run. A native fork hides the worker from the host. Create the gate record with the gate helper (`create --mode decomposition --invocation manual --trigger <trigger-id> --host <host>`), launch Kimi as a visible worker through the host's launcher, and claim the record for that child (`claim --gate-id <id> --host <host> --child-id <child>`), as described below.
4. `ambiguous` or `unverified`: do not launch Kimi in any form. Stop, report `agent-mux --json` to the user, and ask for the host to be repaired (restart the session from the terminal that hosts it, or unset the stale multiplexer variable). A later request resumes from the repaired host.

## Gate helper and visible launch (managed hosts only)

- Helper: `agents/.agents/skills/kimi-advisor/scripts/advisor_gate.py` (live `$HOME/.agents/skills/kimi-advisor/scripts/advisor_gate.py`). It stores one JSON record per consultation under `--gate-dir` or `ADVISOR_GATE_DIR`, in the session scratchpad, never in the repository, and never a prompt, diff or secret. Full command list: the frozen interfaces note and `advisor-contract.md#gate-record`.
- Herdr Core: `hc run --bg --name kimi-decompose --cwd <dir> agent-launch --subagent -g claude -- --agent kimi-advisor --model <pinned>` when this session is nono-sandboxed (`AGENT_SANDBOX=nono`), otherwise `hc run --bg --name kimi-decompose --cwd <dir> agent-env --gateway claude --agent kimi-advisor --model <pinned>`; then `hc wait <child>` and `hc read --lines 80 <child>`.
- Herdr TUI: `herdr agent start` / `herdr pane run` with the same agent.
- Rex: `rex run -c <dir> --label kimi-decompose --focus=false --json -- agent-launch --subagent -g claude -- --agent kimi-advisor --model <pinned>` when this session is nono-sandboxed (`AGENT_SANDBOX=nono`), otherwise `... -- agent-env --gateway claude --agent kimi-advisor --model <pinned>`; then `rex capture -b <block> --trim`. Use the returned `.block_ids[0]`; never an implicit focused block.
- The worker is started with the task brief as its prompt because it does not see this conversation. Write the brief to a file in the session scratchpad and pass its path, or pass the brief text directly. When the worker finishes, record the result with `complete --gate-id <id> --result-path <path>`. A repeated request for the same session and task reuses the existing record and child; run `reconcile` before any retry after a crash or timeout.
- If the helper or the launcher is unavailable, do not fall back to a native fork. Report the failure and stop.

## Automatic consultation

This skill is manual only. When DeepSeek decides to consult Kimi on its own under a registry trigger, that is a separate best-effort path: on host `none` it calls the `kimi-advisor` agent directly, and on a managed host it uses the same visible launch and gate helper with `--invocation automatic`. Either way it labels the record `automatic` and records it in the session scratchpad.

## Decomposition task (fork instructions)

Read `agents/.agents/subagents/kimi-advisor.md` for the binding, the read-only rules and the report shape; they apply in full. Model IDs use the local Magpie gateway form `ollama-cloud/...`; the remote Doppler gateway lists the same models.

`$ARGUMENTS` is the whole request: the fork does not see the conversation. The caller supplies:

- the decided outcome and why it was chosen;
- the trigger ID from `kimi_triggers` in `models.json`;
- the scope the decomposition must cover;
- the relevant file paths, the modules and their boundaries;
- the constraints: migrations, ordering, parallelism limits, and which models may implement or review each task.

If the outcome is undecided, or the scope or constraints are missing, return the exact list of missing inputs and stop; do not guess. A product question belongs to the owner, not to a decomposition.

Then read the named files and what they call, and return the contract's decomposition sections in order:

- Outcome and trigger
- Scope
- Out of scope
- Dependencies and ordering
- Tasks: for each task its ID and title, scope and write boundaries, owned paths, dependencies and parallelization group, acceptance criteria with exact checks, targeted verification, the implementation model and effort with its invocation rule, the reviewer model and effort from the review matrix, and the partial-versus-full rule
- Risks and owner decisions
- Review and verification plan

One decomposition per request, with no revision unless the owner asks for one. The answer is advice: the parent session accepts, narrows or re-scopes it, and assigns the work itself. Every task it produces still runs as a visible host worker under the shared host rules.
