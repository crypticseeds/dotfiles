# Cross-agent model routing

Date: 2026-12-31
Status: Shared policy for all harness adapters

## Canonical files

- `agents/.agents/model-routing/models.json`: machine-readable approved model registry with exact IDs, efforts, roles, triggers, review matrix and gate policy.
- `agents/.agents/model-routing/advisor-contract.md`: frontmatter-free shared Kimi contract, output formats and session-scoped gate record schema.
- `agents/.agents/AGENTS.md`: authoritative human-readable policy loaded by harnesses. Harness-specific config only maps these rules to its own syntax.

The shared policy is harness-agnostic. Adapters such as OpenCode, omp, Claude Code, Herdr/Rex launchers and the factory may adapt model ID syntax (for example a gateway prefix or `#variant` suffix) and permission mechanisms, but must not change approved models, efforts, roles, triggers or review mapping.

## Approved models and roles

| Model | Exact Magpie ID | Effort | Roles |
|---|---|---|---|
| DeepSeek V4.1 Flash 1214 | `magpie/ollama-cloud/deepseek-v4.1-flash:1214` | high | Default for daily chat, planning, design, routine decomposition, standard implementation, routine CI, investigation and parent decisions |
| GLM-5.4 | `magpie/ollama-cloud/glm-5.4` | medium | Complex implementation; cross-family review of DeepSeek routine and Inkling visual work |
| Inkling 2 Small | `magpie/ollama-cloud/inkling-2-small` | medium | Explicit visual/UI implementation only |
| Kimi K3.1 Pro | `magpie/ollama-cloud/kimi-k3.1-pro` | medium | Gated design advisor, complex decomposer, complex reviewer and repeated-failure reviewer |

Policy constraints:

- DeepSeek 1017 is deprecated and removed from active policy; the registry keeps it only as a deprecated entry with its replacement, not as a route.
- Other user-supplied open-weight catalog entries remain catalog data. No role routes to them until they are explicitly added to `models.json` with an approved role and effort.
- No proprietary Claude/GPT runtime models are routed.
- Never use `low`, `xhigh`, `max` or `auto` effort. Approved efforts are `medium` and `high`, pinned explicitly per role and delegation.
- No automatic model escalation and no silent fallback. If the pinned model, effort or host is unavailable, stop and ask.
- Use the registry's logical model keys (`deepseek-1214`, `glm-5.4`, `inkling-2-small`, `kimi-k3.1-pro`) when looking up roles; use the exact `id` when binding a model.

## Kimi gate policy

Kimi is optional and used only at explicit value gates:

- new architecture, schema, API or data model;
- security, authentication or data sensitivity;
- cross-cutting changes spanning multiple modules;
- ambiguity or high rollback cost;
- two failed implementation, CI or review cycles;
- four or more dependent tasks;
- migrations, ordering or parallelism;
- explicit user request.

Kimi is read-only, has no shell and no subagents, returns advice only, and gets at most one advice round or one decomposition revision per request unless the owner asks for more. DeepSeek investigates and frames the problem first, verifies Kimi's advice and decides; the owner confirms product ambiguity. No automatic model escalation.

Modes and triggers are defined in `models.json`. `/kimi-advisor` and `/kimi-decompose` are deterministic manual gates. Automatic DeepSeek-triggered consultation is best-effort, must be labeled `automatic`, and must be recorded. Output contracts and the required JSON gate record (session scratchpad, no raw prompts or secrets) are in `agents/.agents/model-routing/advisor-contract.md`.

## Cross-family review matrix

| Authored work | Reviewer |
|---|---|
| DeepSeek-authored standard/routine | GLM-5.4 medium |
| GLM-authored complex | Kimi K3.1 Pro medium |
| Inkling-authored visual/UI | GLM-5.4 medium |

Reviews stay cross-family; do not self-review. GLM is the normal reviewer. Kimi review is reserved for complex GLM-authored work, repeated or conflicting failures, or an explicit user request.

## Host workers and delegation

All working subagents and long jobs run as visible host workers through the detected host when a managed host is active: Herdr Core (`hc`), Herdr TUI or Rex. Direct `hc` and verified Rex commands are used without an intermediary wrapper. On `agents-pi`, standalone `agent-delegate` is only the Pi worker admission queue and calls `hc` directly; its worker defaults to the parent agent's harness, routing and sandbox policy (`cc`/`opencode`/`omp`/`codex` gateway workers, plain `claude` Anthropic-only workers; nono via `agent-launch --subagent` only when the parent is nono-sandboxed), with `--harness`/`--model` as explicit overrides. Native harness subagents and background shells are not used on a verified host. Host states `ambiguous` and `unverified` deny hidden fallback and require host repair; `none` uses the host's normal standalone path.

Every delegation pins its model and effort explicitly or uses the parent routing policy's default model for the worker harness; never rely on implicit provider fallback or silent escalation. Every task brief states scope, out-of-scope items, write boundaries, acceptance criteria with targeted verification, model and effort, and reviewer model.

## Registry schema for adapters

`models.json` contains:

- `schema_version`, `updated`, `policy`: defaults, allowed/forbidden efforts, prohibition flags, catalog policy and deprecated models;
- `models`: logical key to `id`, `family`, pinned `effort`, permissions flags (`read_only`, `shell`, `subagents`), allowed roles, Kimi limits and reviewer mapping;
- `roles`: role name to logical `model`, `effort`, invocation mode and optional command;
- `kimi_triggers`: trigger IDs, descriptions and applicable modes;
- `review_matrix` and `review_escalation`: authored model/task class to reviewer model and effort;
- `gates`: manual commands, automatic consultation labeling/recording and gate record pointer;
- `contract_ref` and `docs_ref`: shared contract and documentation paths.

Adapters must read the exact model IDs and roles from this registry rather than duplicating them by hand. To add an approved model later, add its exact ID, pinned effort, permitted roles and any reviewer mapping to `models.json` first; then configure the harness adapter.

## Harness adapter notes

- **OpenCode**: root default and agent/command bindings use `magpie/...` IDs; per-agent effort uses the harness variant syntax (`#high` or `#medium`) in adapter config. Kimi is a read-only subagent and explicit command.
- **omp**: `modelRoles` and custom agent definitions map the same registry roles and efforts. Kimi roles stay advisory/decomposition/complex review; normal reviewer is GLM; passive advisor remains disabled.
- **Claude Code**: two launch modes. `cc` (`agent-env --gateway claude --settings ~/.claude/gateway-settings.json`) is the Magpie gateway session: it sets `AGENT_CLAUDE_ROUTING=magpie`, selects the registry models/efforts/allowlist through the gateway adapter (`ollama-cloud/...`), and the root-owned model-routing hooks (PreModelSwitch, Kimi gates) enforce the policy. Plain `claude` signs in with Anthropic directly, uses pure Anthropic provider models, and the model-routing hooks are no-ops there (the host routing hooks still apply). Shared Claude subagents use Anthropic aliases (`sonnet`, `opus`), which `gateway-settings.json` maps to the registry models in `cc` and leave as Anthropic models in plain `claude`; the Kimi subagent stays pinned to the gateway's Kimi ID and is gateway-only. Kimi is a read-only subagent plus explicit `/kimi-advisor` skill.
- **Herdr/Rex and `hc`**: visible launchers accept the explicit model/effort arguments exposed by each harness; `agent-delegate` is the standalone Pi worker admission queue and inherits the parent agent's harness, routing and sandbox policy unless `--harness`/`--model` override it. Managed-host adapters enforce visible launches and record Kimi gates.
- **Factory/runtime notes**: factory runtime jobs follow the same policy; harness/config cleanup is tracked in the routing implementation tasks, not in this shared policy file.
