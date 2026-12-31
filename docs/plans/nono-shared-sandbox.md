# Shared nono sandbox for every agent

Written 2026-11-25. Goal: one nono profile set that every harness (Claude, opencode, omp, codex)
runs under, with the same behaviour on every machine and OS. nono owns everything it can enforce
at the OS level. A standalone guard script owns what nono cannot see (command meaning). The
generator (`templates/agent-permissions/generate.py`) stops being the source of the nono and guard
policy: both become hand-edited config files that are easy to adapt per agent, host and OS.

## Decisions (owner, 2026-11-25)

- Q1: run every agent under nono. Use nono for what it can enforce; put the rest in the guard.
- Q2 (docker): keep the docker socket granted, and run the guard's docker checks in every harness.
  This fits the existing threat model (accident, not a determined process). A daemon-level authz
  plugin is a possible later step, not part of this plan.
- Guard: port it to opencode and omp, so all harnesses run the same script.
- Network: no egress allowlist yet. Files first.
- `~/.config/agentgateway/secrets` is out of scope (the service is being removed). Every other
  secret store must be covered.
- The Claude status line must work under `agent-launch` (grant reads to it).

## Current implementation (2026-12-31, T6/T7A)

`zsh/.config/nono/profiles/pi-agent-host.json` is version 0.4.0. It extends `agent-base` and now grants direct Herdr Core and Rex access, with the broker layer removed:

- `filesystem.unix_socket`: `$XDG_RUNTIME_DIR/rex/server.sock` and `/run/docker.sock` (Docker retained; the old broker socket `$XDG_RUNTIME_DIR/agent-broker.sock` is removed).
- `filesystem.unix_socket_subtree`: `$XDG_CONFIG_HOME/herdr/sessions` and `$XDG_RUNTIME_DIR/herdr-core` (the Core socket subtree).
- `filesystem.read`: `$XDG_STATE_HOME/herdr-core/default/files` (plus the existing tool/config reads).
- `filesystem.allow` adds the writable advisor gate directories `~/.local/state/advisor-gates` (Claude hooks), `~/.local/state/opencode/advisor-gates` (OpenCode `/kimi-*` preflight) and `~/.cache/omp/kimi-advisor` (omp `/kimi-*` extension), alongside the existing caches. They hold gate records and result files only (IDs, states, hashes), never raw prompts or secrets.
- `linux.af_unix_mediation: pathname`, `workdir.access: readwrite`, `environment.set_vars` (`GH_CONFIG_DIR`, `AGENT_SANDBOX=nono`), GitHub credential capture and `security.capability_elevation: false` are unchanged.

**Direct `hc`/Rex guard and policy (T6):** `templates/agent-guard/agent_guard.py` and `policy.json` have no broker or `hc_broker` branch. Agents use direct `hc` and verified `rex` commands; `hc *` and `rex *` are Claude `excludedCommands` and OpenCode/omp bash allows. The guard checks `hc run`/`exec`/`file`/`put` and denies `hc connect|server|update|machine`; Rex is an allow-list (reads/capture/wait/send/run/split/window new/block verbs/checked `cp`) with checks on what `rex run|split|window new` starts and a stricter environment/`--server` refusal. `agent-delegate` remains the standalone agents-pi admission queue, installed root-owned at `/usr/local/bin/agent-delegate` and calling `hc` directly; `agent-delegate.service` only samples Pi load. The guard remains an accident-level guard, not a security boundary, because anything running outside the sandbox can read stores if it deliberately writes code to do so.

**Legacy broker cleanup is owner-only:** T6 removed the broker files from the dotfiles but removes nothing on agents-pi. Stage 1 of `docs/runbooks/cross-agent-routing.md` installs/verifies the direct policy and retains legacy broker artifacts untouched for rollback; stage 2 inspects `/etc/agent-broker`, `/usr/local/lib/agent-broker`, `/usr/local/bin/agent-hc`, the old `/usr/local/bin/agent-delegate` alias and `agent-broker.service`, then stops/disables the service and removes exact files non-recursively (explicit commands, no `rm -rf`). Agents never run sudo, restow, service changes or deletions.

## Who enforces what

| Concern | Owner | Notes |
|---|---|---|
| Secret files unreadable by any process | nono deny groups + custom denies | portable base profile |
| Writes only in the workspace, caches, granted dirs | nono | |
| Secret env vars | `agent-env` + nono `deny_vars` | already in place |
| Unix sockets (herdr-core subtree, rex server socket, docker) | nono host overlay | per host; broker socket removed (current status below) |
| Protected files inside the writable workspace (`.git/hooks`, `.git/config`, `.claude/`, existing `.env*`) | outer bwrap in `agent-launch` | Landlock cannot deny inside a grant (nono #2296) |
| Command meaning (force push, `rm -Rf`, `docker run -v ~`, `git -c core.sshCommand`, `hc run` args) | guard script, all harnesses | nono has no child-process command enforcement |
| Network egress allowlist | nono proxy, later | deferred |

Known residual gap: a `.env` created inside the workspace after launch is readable by scripts.
The guard covers accidental shell reads of it.

## Layout (target)

    zsh/.config/nono/profiles/
      agent-base.json        portable: every nono deny group, custom secret denies, deny_vars,
                             common cache writes. No host paths, no sockets.
      pi-agent-host.json     extends agent-base: herdr-core socket subtree and files, rex server
                             socket, docker socket, advisor gate dirs, Pi-specific grants.
                             One small file per host/OS.
    templates/agent-guard/   (phase 2)
      agent_guard.py         standalone guard, stdin JSON -> decision; reads policy.json
      policy.json            editable lists (secret globs, repo roots, docker rules, ...)
      adapters/              Claude hook entry, opencode plugin, omp extension

## Phase 1 status (2026-11-25)

Implemented, uncommitted, static checks pass. T1 profiles validated and live canaries passed under
all four packs (secret reads denied, workspace and `~/.cache/uv` writes allowed, token env vars
scrubbed). Harness auth files could not be nono denies (pack grants overlap), so `agent-launch`
blanks the other harnesses' auth files with bwrap on every launch, and mounts the other harnesses'
config dirs (`~/.claude`, `~/.codex`) read-only, since the opencode pack grants them read-write
(nono warned that Claude's plugin bin dir on `PATH` was sandbox-writable). `~/.cache/agent-usage`
write verified live. Pending owner checks: outer
bwrap live on the Pi, status line under `agent-launch claude`, opencode still starts with
`~/.claude` read-only.

## Phase 1 (delegated)

### T1 - Portable nono profiles with full secret coverage (Sonnet)

Scope: `zsh/.config/nono/profiles/` (new `agent-base.json`, rewrite `pi-agent-host.json` to extend
it), the README/docs section that describes them. Nothing else.

- `agent-base.json` extends `default` and enables every `deny_*` group nono 0.82 ships
  (`nono profile groups`), plus custom denies for stores the groups miss. Verified missing from
  `deny_credentials`: `~/.doppler`, `~/.config/magpie`, `~/.config/gh` (hosts.yml),
  `~/.claude/.credentials.json`, `~/.codex/auth.json`, `~/.local/share/opencode/auth.json`. Also check
  and cover if missing: `~/.password-store`, `~/.local/share/keyrings`, `~/.mozilla`, browser profiles,
  `~/.thunderbird`, `~/.config/Signal`, `~/.local/share/TelegramDesktop`, `~/.psql_history`,
  `~/.mysql_history`, `~/.python_history`, `~/.pypirc`, `~/.config/op`, `~/.config/Bitwarden`,
  `/etc/rancher`, k3s server token/tls. Not `~/.config/agentgateway/secrets`.
- `deny_vars`: `DOPPLER_TOKEN`, `GH_TOKEN`, `GITHUB_TOKEN`, `SSH_AUTH_SOCK` (move from the host file).
- Writable caches agents need: `~/.cache/uv`, `~/.cache/pnpm`, `~/.local/share/pnpm`,
  `~/.cache/pre-commit`, `~/.coderabbit/reviews`, `~/.coderabbit/logs`, `~/.cache/agent-usage`
  (status line snapshot).
- `pi-agent-host.json`: `extends: agent-base`; keeps workdir readwrite, `af_unix_mediation`,
  current grants are listed under "Current implementation (2026-12-31)" below, `capability_elevation: false`.

Acceptance:
- `nono profile validate` passes for both files; `nono profile show pi-agent-host` lists every
  path above under deny (except the caches, which are allow).
- A comment-free JSON diff reviewed by the orchestrator: no path from the old file was dropped.
- Live canaries (run by the owner outside Claude's sandbox, commands listed in the report):
  `cat ~/.doppler/.doppler.yaml` and `cat ~/.config/gh/hosts.yml` fail under
  `nono run --profile nolabs-ai/opencode --extends pi-agent-host`; a workspace write and a
  `~/.cache/uv` write succeed.

### T2 - agent-launch: status line, protected in-repo files (Sonnet)

Scope: `zsh/.local/bin/agent-launch` and its docs section in `docs/doppler-agent-env.md`.

- Claude: grant `--read-file` on the resolved `~/.claude/statusline-command.sh` target and on
  `~/.claude/settings.json`'s target (they live in `~/dotfiles/claude/.claude/`).
- Every launch in a Git checkout (not only `--subagent`): outer bwrap mounts `.git/hooks` and
  `.git/config` (of the common dir) read-only, the workspace's agent config read-only if present
  (`.claude/settings*.json`, `.claude/{hooks,skills,agents,commands,workflows}`, `.mcp.json`,
  `opencode.json`, `.omp`, `.envrc`; not all of `.claude/`, which holds `.claude/worktrees`), and
  binds `/dev/null` over every `.env` / `.env.*` that exists at launch, except `.env.example` and
  `.env.example.bak`. Worker mode keeps its existing read-only git metadata.
- No behaviour change outside a Git checkout.

Acceptance:
- `bash -n` and `shellcheck` clean.
- A dry-run mode or printed argv test showing the bwrap arguments for: a plain repo, a linked
  worktree, a repo with `.env` and `.env.example`, a non-git directory.
- Live check (owner): status line shows under `agent-launch claude`; inside the session
  `echo x >> .git/hooks/pre-commit` and `cat .env` fail, `cat .env.example` works, normal edits work.

## Phase 2 (after phase 1 is merged)

### T3 - Standalone guard (Sonnet, orchestrator reviews; security-sensitive)

- Move `templates/agent-permissions/agent_host_guard.py` to `templates/agent-guard/agent_guard.py`.
  It reads `policy.json` (root-owned install path, e.g. `/etc/agent-guard/policy.json`) instead of
  `generate.py` string substitution. Input: a neutral `{command, cwd, harness}` JSON; adapters
  translate each harness's hook payload.
- Under nono, git, gh, docker and friends run inside the sandbox, so the guard's
  "chained command runs sandboxed" explanations apply only to Claude's own sandbox; make them
  conditional on a policy flag.
- Add `hc run` argument checks (Core starts processes outside nono).
- Keep `generate.py --check` green: the Claude managed settings call the installed script.

Acceptance: every existing guard check in `generate.py --check` passes against the standalone
script; a new `agent_guard.py --selftest` runs the same samples without `generate.py`.

### T4 - opencode plugin and omp extension (Sonnet, after T3)

- opencode: V2 plugin in `opencode/.config/opencode/plugins/` using `ctx.tool.hook("execute.before")`
  on the bash/shell tool, calling the installed guard and throwing on deny with the reason. (The old V1
  `tool.execute.before` hook name does not exist in opencode 2.6.7.)
- omp: extension using its tool-call hook (verify the API on the installed omp version first).
- Acceptance: a denied command (`git push --force origin x`, `docker run -v ~:/h alpine`) is refused
  in a live opencode and omp session with the guard's reason; `git status` runs.

### Phase 2 status (2026-11-25)

Implemented, uncommitted. Deviations from the task text above, and what remains:

- Guard moved with `git mv` to `templates/agent-guard/agent_guard.py`; policy is `templates/agent-guard/policy.json`
  (`$AGENT_GUARD_POLICY`, else `/etc/agent-guard/policy.json`, else next to the script; fail closed).
  Input: Claude payload or neutral `{command, cwd, harness}`; `--neutral` output (exit 2 + reason = deny).
  `explain_sandboxed_chains` gates the Claude-sandbox explanations (chains, herdr), and only the `claude`
  harness uses it. The current T6 guard (see "Current implementation" above) checks direct `hc run`/`exec`/`file`/`put`
  and checked `rex run|split|window new|cp`, with `hc connect|server|update|machine` denied and a Rex allow-list;
  the broker and `hc_broker` branch are gone. `--selftest` added. `generate.py` calls the installed path, writes the
  policy only with `--write-guard-policy`, and `--check` runs the repo script against a temp policy.
- `coderabbit_credits_until` is now `""` (promo expired); `CODERABBIT_CREDITS_UNTIL` in `generate.py` too.
- opencode: `opencode/.config/opencode/plugins/agent-guard.ts` (stowed; the T4 `mux-route.ts` plugin is also
  stowed there for host routing). omp: its `tool_call` extension event blocks with `{block, reason}`; the
  extension lives in `templates/agent-guard/adapters/omp-agent-guard.ts` because omp has no stow package
  (`~/.omp` holds auth and state); `regen-agent-host.sh` copies `agent-guard.ts` and `mux-route.ts` to
  `~/.omp/agent/extensions/`. The T3 `/kimi-*` extension lives in `omp/.omp/agent/extensions/kimi-advisor.ts`.
- `regen-agent-host.sh` installs the guard and policy (sudo, owner runs it), before the managed settings.
- Remaining: live owner tests in real opencode and omp sessions (acceptance above); `make restow` for the
  new opencode plugin (install the guard first: the plugin fails closed while it is missing); omp's
  non-bash tools are unchecked and the omp extension is user-writable; guard checks run only on `bash` tool
  calls, not on file tools (nono covers those). Decision for the owner: give omp a stow package instead of
  the copy step.

CodeRabbit round fixed (F1-F7, 2026-11-25):

- F1/F2: `policy.json` has `secret_print_patterns` (generated from `SECRET_PRINT_BASH` in `generate.py`, a
  checked subset of `DENY_BASH`); the guard matches them against each command inside `hc run`, whose inner
  commands the harness rules never see. A missing key fails closed, so reinstall the guard script and policy
  together (`regen-agent-host.sh`). Shell `-c` detection handles `-lc`, `-ec`, `-l -c`, `-ic`.
- F3-F7 (`agent-launch`): dotenv masking also outside Git and for symlinks; whole `.claude` read-only with
  `.claude/worktrees` writable; effective `core.hooksPath` dir and `config.worktree` read-only. Missing root
  agent files are covered by a guard check on shell writes.
- Rejected: the finding about inherited `ANTHROPIC_*` variables, because `agent-env` rebuilds the environment
  from an allowlist, so they never reach the agent.

## Phase 3 (needs owner decisions and sudo)

### T5 - Claude on nono only

- Managed settings for nono launches set `sandbox.enabled: false`; the guard hook stays. Since
  managed settings are global, this means every Claude launch on the Pi goes through
  `agent-launch` (alias `claude` to it). Direct launches would lose their sandbox.
- Push path: inside nono, `~/.doppler` is unreadable, so `git push` and `gh` cannot fetch
  `GH_TOKEN`. Options: push through `hc run` (guard-checked, runs outside nono), or nono's
  credential proxy for github.com. Owner decides before T5 starts.
- Acceptance: canary reads denied, workspace writes work, push path works, `generate.py --check`
  updated for the new managed settings.

## Out of scope

Network allowlist, docker daemon authz plugin, macOS host overlay (the base profile is written to
allow one later), Codex-specific hooks.
