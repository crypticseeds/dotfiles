---
name: pi-box-delegation
description: Use when delegating an agent worker on agents-pi through the standalone agent-delegate resource-admission queue (Herdr Core host; calls hc directly).
---

# Pi and agents-box delegation

On `agents-pi`, `agent-delegate` is the standalone resource-admission queue for agent workers. It is installed root-owned at `/usr/local/bin/agent-delegate`, calls `hc` directly, samples Pi load and queues a worker until there is headroom, then starts the worker as a visible `hc` child. Use direct `hc` for ordinary jobs and for workers on other hosts; `agent-delegate` is only this Pi admission queue, not a wrapper around `hc`.

## Worker harness and model

`agent-delegate` defaults the worker to the parent agent's harness and routing policy:

- `cc` session -> `cc` worker (Magpie gateway; registry model as `ollama-cloud/...`; effort pinned by `gateway-settings.json`).
- plain `claude` session -> plain `claude` worker (Anthropic provider models only, no gateway; default `sonnet`; gateway model IDs and non-claude workers are refused).
- `opencode` session -> `opencode` worker (`magpie/...` registry ID with `#high`/`#medium`; runs `--standalone` in the sandbox).
- `omp` session -> `omp` worker (registry ID with omp colon effort syntax).
- `codex` session -> `codex` worker (model from `~/.codex/config.toml` when `--model` is omitted).

With no `--model`, the registry default role (DeepSeek V4.1 Flash 1214, high) is adapted to the worker harness; plain Claude defaults to `sonnet`. `--harness` overrides the parent harness (gateway parents only) and `--model` overrides the model in the target harness's form. Sandboxing also follows the parent: workers run in nono (`agent-launch --subagent`) only when the parent session is nono-sandboxed (`AGENT_SANDBOX=nono`); a non-sandboxed parent session launches workers without nono via `agent-env`. Choose an approved model and effort from `agents/.agents/model-routing/models.json`: DeepSeek 1214 high default; GLM-5.4 medium for complex implementation and cross-family review; Inkling 2 Small medium only for explicit visual/UI work; Kimi K3.1 Pro medium only through the gated paths. Never use proprietary runtime models, `low`/`xhigh`/`max`/`auto` effort, automatic escalation or silent fallback. If a requested model or harness is unavailable for the parent policy, stop and ask rather than substituting.

```sh
# Default: parent harness and routing policy (run from the parent agent's tool shell)
agent-delegate --name review --cwd /home/ai/REPOS/project \
  --box-cwd /home/ai/REPOS/project \
  'Review the specified change. Report findings to the parent.'

# Explicit approved model override (opencode form shown)
agent-delegate --name complex-fix --cwd /home/ai/REPOS/project \
  --model 'magpie/ollama-cloud/glm-5.4#medium' \
  'Implement the scoped complex change and report.'

# Explicit harness override from a gateway parent (Claude gateway form)
agent-delegate --name claude-worker --cwd /home/ai/REPOS/project \
  --harness claude --model ollama-cloud/glm-5.4 \
  'Execute the brief and report.'
```

## Run the queue

Run `agent-delegate` directly as an ordinary command from the parent agent's tool shell (`HC_TERMINAL_ID` must be set; the program resolves the owning parent terminal and detects the parent harness from the process tree/environment). It starts its own visible queue terminal (`queue-<name>`) as a child of that parent and returns at once, so do not wrap it in `hc run` or a wait loop. `--cwd` must be under `~/REPOS`, `~/.herdr/worktrees`, `~/notes`, `~/oss` or your own repo. Specify the existing checkout or isolated worktree on each host (`--box-cwd` for agents-box). Use separate worktrees for parallel writers and run `agent-worktree-setup <worktree-path>` for a new worktree before starting a worker. Keep one writer per checkout. `agent-route` refuses editing or `cd` into another worktree under Herdr Core; inspect and commit with `git -C <worktree>`. Never push or open PRs from a worker; leave GitHub writes to the parent or operator.

The queue and its worker are visible children of your parent terminal. Find them with `hc ls` (queue terminal `queue-<slug>`, then the worker `hc run` child), and use `hc wait <child>` / `hc wait --children any` and `hc read --lines 80 <worker>` to follow them. Give the worker your actual terminal address from `hc whoami` and have it report with `hc send <your-terminal> "<result or blocker>"`. The queue retries while admitted and ends with the parent; retain workers needed for a follow-up or awaiting the user's input. Preserve permission and trust prompts. Host states `ambiguous`/`unverified` require repair (`agent-mux --json`, start from the correct terminal or unset the stale variable) before delegation; do not fall back to harness-native hidden subagents or background jobs.

Before delegating, run `agent-delegate resources` for agents-box's current CPU use, available RAM and online cores. Consider those measurements, active work, and the new worker's expected load. Use `--pi-only` if the box lacks headroom. If the Pi is also over its limit, this request waits for the Pi. For any later offload, check the box again first. If a request is deferred, it keeps waiting for the Pi; to offload it later, recheck box resources, cancel the pending queue terminal and submit a new request.

Pi RAM at or above 70% for more than three minutes prefers agents-box. Pi CPU or RAM at or above 80% for more than five minutes blocks local launches. The box has no worker count limit. Box workers run only focused unit tests for their own changes. The orchestrator or CI runs the full suite.
