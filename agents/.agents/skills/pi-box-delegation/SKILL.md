---
name: pi-box-delegation
description: Use when delegating an agent from Herdr Core on agents-pi.
---

# Pi and agents-box delegation

Choose a model for the worker. Anthropic models use Claude Code with direct Anthropic sign-in and auto permissions. OpenAI models use OpenCode via Magpie. Pass the OpenAI model name, for example `--provider openai --model gpt-6-luna`, and the launcher supplies the selected host's Magpie prefix. Pass `--harness` only for an explicit user override, with the exact model ID accepted by that harness on the target host. Ask if the requested combination is unavailable.

```sh
agent-delegate --name review --cwd /home/ai/REPOS/project \
  --box-cwd /home/ai/repos/project --provider anthropic --model haiku \
  'Review the specified change. Report findings to the parent.'
```

Run `agent-delegate` as an ordinary command of your own: it starts its own visible queue terminal and returns at once, so do not wrap it in `hc run` or a wait loop. Specify the existing checkout or isolated worktree on each host. Use separate worktrees for parallel writers. Keep workers visible under the parent and pass scope, write boundaries, acceptance checks, and reporting instructions in the brief. Use the queue terminal output to find the worker address, then use `hc wait` and `hc read`. The queue retries automatically and ends with the parent.

Before delegating, run `agent-delegate resources` for agents-box's current CPU use, available RAM and online cores. Consider those measurements, active work, and the new worker's expected load. Use `--pi-only` if the box lacks headroom. If the Pi is also over its limit, this request waits for the Pi. For any later offload, check the box again first.
If a request is deferred, it keeps waiting for the Pi. To offload it later, recheck box resources, cancel the pending queue terminal and submit a new request.

Pi RAM at or above 70% for more than three minutes prefers agents-box. Pi CPU or RAM at or above 80% for more than five minutes blocks local launches. The box has no worker count limit. Box workers run only focused unit tests for their own changes. The orchestrator or CI runs the full suite.
