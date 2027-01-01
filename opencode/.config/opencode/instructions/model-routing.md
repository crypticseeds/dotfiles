# OpenCode model routing

This instruction file applies to OpenCode sessions and supersedes the Claude Haiku/Sonnet/Opus tier table in the shared `AGENTS.md`. The authoritative machine-readable policy is `~/.agents/model-routing/models.json`, with the Kimi contract in `~/.agents/model-routing/advisor-contract.md` and adapter notes in the dotfiles `docs/model-routing.md`.

- DeepSeek V4.1 Flash 1214 (`magpie/pi/ollama-cloud/deepseek-v4.1-flash:1214`, effort `high`) is the default for chat, planning, design, routine decomposition, standard implementation, routine CI and investigation. Root `model` uses the bare ID; `build`, `plan`, `implementer`, `codebase-researcher` and `worker-deepseek` pin `#high`.
- GLM-5.4 (`magpie/pi/ollama-cloud/glm-5.4`, effort `medium`) handles complex implementation (`worker-glm`) and cross-family review of DeepSeek routine and Inkling visual work (`code-reviewer`, `security-reviewer`).
- Inkling 2 Small (`magpie/pi/ollama-cloud/inkling-2-small`, effort `medium`) handles explicit visual/UI implementation only (`worker-inkling`); never use it for routine work.
- Kimi K3.1 Pro (`magpie/pi/ollama-cloud/kimi-k3.1-pro`, effort `medium`) is the gated read-only design advisor, complex decomposer and complex/repeated-failure reviewer (`kimi-advisor`). Never auto-invoke Kimi for routine work.

Use Kimi only for the triggers in the registry: new architecture/schema/API/data model, security/auth/data sensitivity, cross-cutting multi-module changes, ambiguity/high rollback cost, two failed implementation/CI/review cycles, four or more dependent tasks, migrations/ordering/parallelism, or an explicit user request. Kimi gets at most one advice round or one decomposition revision per request, returns advice only, and has no shell, edits, web or subagents. The DeepSeek parent frames the problem, verifies Kimi's advice and decides; the owner confirms product ambiguity.

`/kimi-advisor` and `/kimi-decompose` are deterministic manual gates. On a `none` host they run the pinned read-only Kimi subagent in a child session; their shell preflight creates the shared gate record when the T5B helper (`~/.agents/skills/kimi-advisor/scripts/advisor_gate.py`) is installed. On a verified/heuristic Herdr/Rex host, or an `ambiguous`/`unverified` host, the preflight refuses before OpenCode spawns a hidden native child and prints the exact visible launcher route (or host-repair instructions). Use that visible route with the pinned model/effort and claim the gate; never bypass the T4 routing plugin or silently fall back to another model.

Cross-family review is mandatory: DeepSeek-authored routine work is reviewed by GLM medium; GLM-authored complex work by Kimi medium; Inkling-authored visual work by GLM medium. Do not self-review.

No proprietary runtime model IDs, no deprecated models, and no unapproved effort variants. No automatic model escalation and no silent fallback: pin model and effort explicitly on every agent and delegation, and stop and ask if the pinned model, effort or host is unavailable. Other open-weight catalog entries are data only and no role routes to them until added to `models.json`.
