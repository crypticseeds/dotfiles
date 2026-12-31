---
name: pi-box-delegation
description: Use when delegating an agent worker on agents-pi through the standalone agent-delegate resource-admission queue (Herdr Core host; calls hc directly).
---

# Pi and agents-box delegation

On `agents-pi`, `agent-delegate` is the standalone resource-admission queue for agent workers. It is installed root-owned at `/usr/local/bin/agent-delegate`, calls `hc` directly, samples Pi load and queues a worker until there is headroom, then starts the worker as a visible `hc` child. Use direct `hc` for ordinary jobs and for workers on other hosts; `agent-delegate` is only this Pi admission queue, not a wrapper around `hc`.

## Model and harness

Choose an approved model and effort from `agents/.agents/model-routing/models.json` (live `~/.agents/model-routing/models.json`): DeepSeek V4.1 Flash 1214 high default (standard work); GLM-5.4 medium for complex implementation and cross-family review of DeepSeek/visual work; Inkling 2 Small medium only for explicit visual/UI work; Kimi K3.1 Pro medium only through the gated `/kimi-advisor` / `/kimi-decompose` paths or registered Kimi triggers. Never use proprietary runtime models, `low`/`xhigh`/`max`/`auto` effort, automatic escalation or silent fallback. If a requested model or harness combination is unavailable, stop and ask rather than substituting.

Pass the exact model ID accepted by the target harness; `agent-delegate` passes `--model` through to the harness. For example:

```sh
# Standard worker: OpenCode on DeepSeek 1214 high
agent-delegate --name review --cwd /home/ai/REPOS/project \
  --box-cwd /home/ai/REPOS/project --provider openai --harness opencode \
  --model 'magpie/pi/ollama-cloud/deepseek-v4.1-flash:1214#high' \
  'Review the specified change. Report findings to the parent.'

# Complex implementation: OpenCode on GLM-5.4 medium
agent-delegate --name complex-fix --cwd /home/ai/REPOS/project \
  --provider openai --harness opencode \
  --model 'magpie/pi/ollama-cloud/glm-5.4#medium' \
  'Implement the scoped complex change and report.'

# Explicit visual/UI work only: OpenCode on Inkling 2 Small medium
agent-delegate --name visual-ui --cwd /home/ai/REPOS/project \
  --provider openai --harness opencode \
  --model 'magpie/pi/ollama-cloud/inkling-2-small#medium' \
  'Implement the explicitly assigned visual/UI change.'

# Claude worker: local Magpie gateway ID; effort is pinned by Claude settings
agent-delegate --name claude-worker --cwd /home/ai/REPOS/project \
  --provider anthropic --harness claude \
  --model pi/ollama-cloud/deepseek-v4.1-flash:1214 \
  'Execute the brief and report.'
```

`--harness` pins the target harness explicitly; use it with an exact approved ID rather than relying on provider defaults. For Claude, the stowed user settings (`claude/.claude/settings.json`) pin the Magpie gateway and per-model effort (`high` for DeepSeek, `medium` for GLM/Inkling/Kimi); Claude model IDs use the local loopback `pi/ollama-cloud/...` form. OpenCode uses `magpie/pi/ollama-cloud/...#high|#medium`; omp uses its colon form (`magpie/pi/ollama-cloud/glm-5.4:high`, owner-approved adapter mapping because omp's catalog lacks GLM medium; never low). If the user supplies an explicit harness override, use only the exact ID that harness accepts.

## Run the queue

Run `agent-delegate` directly as an ordinary command from the parent Herdr Core terminal (`HC_TERMINAL_ID` must be set; the program resolves the owning parent terminal). It starts its own visible queue terminal (`queue-<name>`) as a child of that parent and returns at once, so do not wrap it in `hc run` or a wait loop. `--cwd` must be under `~/REPOS`, `~/.herdr/worktrees`, `~/notes`, `~/oss` or your own repo. Specify the existing checkout or isolated worktree on each host (`--box-cwd` for agents-box). Use separate worktrees for parallel writers and run `agent-worktree-setup <worktree-path>` for a new worktree before starting a worker. Keep one writer per checkout. `agent-route` refuses editing or `cd` into another worktree under Herdr Core; inspect and commit with `git -C <worktree>`. Never push or open PRs from a worker; leave GitHub writes to the parent or operator.

The queue and its worker are visible children of your parent terminal. Find them with `hc ls` (queue terminal `queue-<slug>`, then the worker `hc run` child), and use `hc wait <child>` / `hc wait --children any` and `hc read --lines 80 <worker>` to follow them. Give the worker your actual terminal address from `hc whoami` and have it report with `hc send <your-terminal> "<result or blocker>"`. The queue retries while admitted and ends with the parent; retain workers needed for a follow-up or awaiting the user's input. Preserve permission and trust prompts. Host states `ambiguous`/`unverified` require repair (`agent-mux --json`, start from the correct terminal or unset the stale variable) before delegation; do not fall back to harness-native hidden subagents or background jobs.

Before delegating, run `agent-delegate resources` for agents-box's current CPU use, available RAM and online cores. Consider those measurements, active work, and the new worker's expected load. Use `--pi-only` if the box lacks headroom. If the Pi is also over its limit, this request waits for the Pi. For any later offload, check the box again first. If a request is deferred, it keeps waiting for the Pi; to offload it later, recheck box resources, cancel the pending queue terminal and submit a new request.

Pi RAM at or above 70% for more than three minutes prefers agents-box. Pi CPU or RAM at or above 80% for more than five minutes blocks local launches. The box has no worker count limit. Box workers run only focused unit tests for their own changes. The orchestrator or CI runs the full suite.
