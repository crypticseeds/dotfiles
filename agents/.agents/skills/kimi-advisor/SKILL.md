---
name: kimi-advisor
description: Explicit Kimi K3.1 Pro design advisor. Use only when the user invokes /kimi-advisor for a second opinion on a design, architecture or security question, or a review of GLM-authored or repeatedly failing work. Deterministic manual gate; never invoked by the model on its own.
disable-model-invocation: true
context: fork
agent: kimi-advisor
background: false
---

# Kimi advisor

Shared policy: `agents/.agents/model-routing/models.json` and `agents/.agents/model-routing/advisor-contract.md` (live under `~/.agents/model-routing/`). This skill is the manual `design-advice` and `review` gate; `/kimi-decompose` is the decomposition gate. Both run the `kimi-advisor` agent, which is pinned to Kimi K3.1 Pro at effort `medium` and is read-only.

## Scope

Kimi exists only in Magpie gateway sessions: Claude Code via `cc` (or `agent-launch -g claude`), OpenCode, omp and Codex. A plain `claude` session runs Anthropic models only: say Kimi is unavailable there and stop; do not substitute another model. On `cc`, the Claude model-routing hooks are active only when `AGENT_CLAUDE_ROUTING=magpie` (set by the launcher).

## Host gate (the parent session, before this skill forks)

This skill forks a harness-native subagent, which is only allowed on a standalone host.

1. Run `agent-mux` once and use its host word.
2. `none`: the fork below runs as written.
3. `herdr-app`, `herdr` or `rex`: do not let the fork run. A native fork hides the worker from the host. Create the gate record with the gate helper (`create --mode design-advice|review --invocation manual --trigger <trigger-id> --host <host>`), launch Kimi as a visible worker through the host's launcher, and claim the record for that child (`claim --gate-id <id> --host <host> --child-id <child>`), as described below.
4. `ambiguous` or `unverified`: do not launch Kimi in any form. Stop, report `agent-mux --json` to the user, and ask for the host to be repaired (restart the session from the terminal that hosts it, or unset the stale multiplexer variable). A later request resumes from the repaired host.

## Gate helper and visible launch (managed hosts only)

- Helper: `agents/.agents/skills/kimi-advisor/scripts/advisor_gate.py` (live `$HOME/.agents/skills/kimi-advisor/scripts/advisor_gate.py`). It stores one JSON record per consultation under `--gate-dir` or `ADVISOR_GATE_DIR`, in the session scratchpad, never in the repository, and never a prompt, diff or secret. Full command list: the frozen interfaces note and `advisor-contract.md#gate-record`.
- Herdr Core: `hc run --bg --name kimi-<mode> --cwd <dir> agent-launch --subagent -g claude -- --agent kimi-advisor --model <pinned>` when this session is nono-sandboxed (`AGENT_SANDBOX=nono`), otherwise `hc run --bg --name kimi-<mode> --cwd <dir> agent-env --gateway claude --agent kimi-advisor --model <pinned>`; then `hc wait <child>` and `hc read --lines 80 <child>`.
- Herdr TUI: `herdr agent start` / `herdr pane run` with the same agent.
- Rex: `rex run -c <dir> --label kimi-<mode> --focus=false --json -- agent-launch --subagent -g claude -- --agent kimi-advisor --model <pinned>` when sandboxed, otherwise `... -- agent-env --gateway claude --agent kimi-advisor --model <pinned>`; then `rex capture -b <block> --trim`. Use the returned `.block_ids[0]`; never an implicit focused block.
- The worker is started with the task brief as its prompt because it does not see this conversation. Write the brief to a file in the session scratchpad and pass its path, or pass the brief text directly. When the worker finishes, record the result with `complete --gate-id <id> --result-path <path>`. A repeated request for the same session and task reuses the existing record and child; run `reconcile` before any retry after a crash or timeout.
- If the helper or the launcher is unavailable, do not fall back to a native fork. Report the failure and stop.

## Automatic consultation

This skill is manual only. When DeepSeek decides to consult Kimi on its own under a registry trigger, that is a separate best-effort path: on host `none` it calls the `kimi-advisor` agent directly, and on a managed host it uses the same visible launch and gate helper with `--invocation automatic`. Either way it labels the record `automatic` and records it in the session scratchpad.

## Advisor task (fork instructions)

Read `agents/.agents/subagents/kimi-advisor.md` for the binding, the read-only rules and the report shape; they apply in full. The registry uses `magpie/ollama-cloud/...`; the local Magpie gateway and the remote Doppler gateway both serve `ollama-cloud/...`; Claude's `cc` adapter uses that form.

`$ARGUMENTS` is the whole request: the fork does not see the conversation. The caller supplies:

- the mode, `design-advice` or `review`;
- the trigger ID from `kimi_triggers` in `models.json`;
- the question or task;
- the relevant file paths;
- the evidence: the diff, the failing output or the decision the question depends on.

If the mode or the task is missing, or the evidence is too thin to answer, return the exact list of missing inputs and stop; do not guess.

Then read the named files and what they call, and return the contract's sections for the mode:

- `design-advice`: Problem and trigger; Assumptions and unknowns; Recommendation; Alternatives and tradeoffs; Risks and constraints; Owner decisions; Next steps; Confidence.
- `review`: Verdict; Findings; Acceptance gaps; Correctness and safety; Required fixes; Non-blocking notes; Verification gaps and residual risk.

The answer is advice. The parent session verifies it, decides and applies any change itself.
