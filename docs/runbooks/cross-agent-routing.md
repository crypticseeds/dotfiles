# Cross-agent routing owner runbook

Status: canonical owner runbook for the direct `hc`/Rex routing, visible workers, Kimi gates and broker cleanup (T1-T7A, 2026-12-31). This runbook is for the owner on agents-pi (and the agent host). Agents never run its commands: no sudo, restow, service changes, `rex skill setup`, live cleanup or deletions from an agent session.

Canonical sources to read alongside this runbook:

- Shared policy/registry: `agents/.agents/model-routing/models.json`, `agents/.agents/model-routing/advisor-contract.md`, `agents/.agents/AGENTS.md`, `docs/model-routing.md`.
- Host detection/routing: `herdr/.local/bin/agent-mux` and `agent-route` (`--help` / docstrings), tests `herdr/.local/bin/test_agent_route.py` and `tests/routing/`.
- Host install/guard/adapters: `templates/agent-permissions/generate.py`, `regen-agent-host.sh`, `templates/agent-guard/agent_guard.py`, `templates/agent-guard/policy.json`, `templates/agent-permissions/README.md` (including its short two-stage runbook and trade-offs), `docs/specs/agent-broker.md` (superseded note).
- Harness adapters: OpenCode `opencode/.config/opencode/{opencode.jsonc,instructions/model-routing.md,agents/,commands/,scripts/kimi-gate-preflight.py,plugins/mux-route.ts,plugins/agent-guard.ts}`; omp `omp/.omp/agent/{config.yml,agents/,extensions/kimi-advisor.ts}` plus `templates/agent-guard/adapters/omp-*.ts`; Claude `claude/.claude/settings.json`, `agents/.agents/subagents/*.md`, `agents/.agents/skills/kimi-{advisor,decompose}/SKILL.md`, `agents/.agents/skills/kimi-advisor/scripts/advisor_gate.py`, `agents/.agents/skills/rex/SKILL.md`; nono `zsh/.config/nono/profiles/pi-agent-host.json`, `docs/plans/nono-shared-sandbox.md`, `docs/plans/mux-routing-enforcement.md`, `docs/doppler-agent-env.md`.
- Legacy cleanup: stage 2 below is the same non-recursive file list as `templates/agent-permissions/README.md` ("Two-stage owner runbook"). Nothing in the repository deletes or stops the old broker automatically.

## 1. Before either stage: preserve rollback

Run from the owner's normal shell, outside agents/nono, with sudo available. First record the current revision and snapshot every mutable host file. The legacy broker artifacts stay untouched in stage 1; back up its files too before stage 2.

```sh
cd ~/dotfiles
git status --short                     # expect only known changes; stop on surprises
prior=$(git rev-parse HEAD)            # the last clean revision before the routing change
backup="$HOME/agent-routing-rollback/$prior"
mkdir -p "$backup"
```

Back up the root-owned and user-owned files that Stage 1 or Stage 2 changes:

```sh
sudo cp -a /etc/claude-code/managed-settings.json "$backup/managed-settings.json"
sudo cp -a /etc/claude-code/nono/managed-settings.json "$backup/managed-settings.nono.json"
sudo cp -a /etc/opencode/opencode.json "$backup/opencode.json"
sudo cp -a /etc/agent-guard/policy.json "$backup/policy.json"
sudo cp -a /usr/local/lib/agent-guard/agent_guard.py "$backup/agent_guard.py"
sudo cp -a /usr/local/bin/agent-delegate "$backup/agent-delegate.legacy" 2>/dev/null || true
cp -aL "$HOME/.omp/agent/config.yml" "$backup/omp-config.yml" 2>/dev/null || true
cp -aL "$HOME/.omp/agent/extensions/agent-guard.ts" "$backup/omp-agent-guard.ts" 2>/dev/null || true
cp -aL "$HOME/.omp/agent/extensions/mux-route.ts" "$backup/omp-mux-route.ts" 2>/dev/null || true
cp -aL "$HOME/.claude/settings.json" "$backup/claude-settings.json" 2>/dev/null || true
sudo chown -R "$USER:$USER" "$backup"
```

Record what the legacy broker looks like (do not follow symlinks into unrelated paths):

```sh
ls -la /etc/agent-broker /usr/local/lib/agent-broker /usr/local/bin/agent-hc \
  /usr/local/bin/agent-delegate \
  ~/.config/systemd/user/agent-broker.service /etc/systemd/user/agent-broker.service \
  2>&1 | tee "$backup/legacy-broker-listing.txt"
systemctl --user status agent-broker.service 2>&1 | tee -a "$backup/legacy-broker-listing.txt" || true
```

Keep a clean worktree of the prior clean revision for inspection and rollback (adjust `$prior` if the routing work is not yet committed in `~/dotfiles`):

```sh
git -C ~/dotfiles worktree add "$HOME/dotfiles-rollback-$prior" "$prior"
```

Keep this backup directory and worktree until the new routing has been verified and the owner no longer needs rollback. Never `git reset --hard` or `git clean` the live dotfiles checkout to roll back.

## 2. Stage 1: install and verify the new routing

Install the new dotfiles/stow content, regenerate the host policy and verify direct `hc`/Rex, visible workers and Kimi gates. **Retain the legacy broker artifacts untouched during Stage 1** (`/etc/agent-broker`, `/usr/local/lib/agent-broker`, `/usr/local/bin/agent-hc`, the old `/usr/local/bin/agent-delegate` alias backup, `agent-broker.service`, `/run/user/$UID/agent-broker.sock`). The new queue replaces the PATH `/usr/local/bin/agent-delegate`; the old broker service is not stopped yet.

### 2.1 Install/restow

```sh
cd ~/dotfiles
git status --short                     # expect only known changes
make restow                            # pulls, restows agents/tools/skills, reloads services, links skills
```

`make restow` stows `herdr/.local/bin/agent-mux` and `agent-route`, the OpenCode config/agents/commands/instructions/scripts/plugins (including `mux-route.ts` and `agent-guard.ts`), omp config/extensions, the shared skills (including `kimi-advisor` with `scripts/advisor_gate.py` and `rex`), and the Claude shared subagents/skills. On Linux `make restow-linux` does the same with the Linux package set. If a stowed link shadows root-owned `agent-delegate`, the regen script removes the link; `make skills` may also be run if per-skill links need refreshing.

Next run the host generator/installer as the owner (it runs `generate.py --check`, about ten minutes, then sudo installs the guard/policy, generated managed Claude settings with T5B hooks, OpenCode managed config, root-owned `git-in`/`agent-clean`/`agent-delegate`, omp config/extensions, and reloads/enables/restarts only `agent-delegate.service`):

```sh
cd ~/dotfiles
bash templates/agent-permissions/regen-agent-host.sh --no-sync
```

Use the default without `--no-sync` instead if `make restow` did not just pull the latest revision. The regen script does not install or remove any legacy broker files. If gate directories do not exist yet and nono needs their parents to exist, create their parents as the owner and keep them 0700: `mkdir -p "$HOME/.local/state/opencode" "$HOME/.cache/omp"` (the helper creates the gate directory itself). For non-agents-pi machines using the standard/strict Claude bundles, install the regenerated `templates/agent-permissions/{standard,strict}/claude-settings.{linux,macos}.json` as usual; on agents-pi the managed settings include all route and advisor hooks.

Verify the helper and installed programs:

```sh
test -r "$HOME/.agents/skills/kimi-advisor/scripts/advisor_gate.py" && echo helper-ok
python3 "$HOME/.agents/skills/kimi-advisor/scripts/advisor_gate.py" --help >/dev/null && echo cli-ok
python3 -m json.tool /etc/claude-code/managed-settings.json >/dev/null && echo managed-json-ok
python3 -m json.tool /etc/opencode/opencode.json >/dev/null && echo opencode-json-ok
sudo grep -q 'Pi resource sampling and admission' /usr/local/bin/agent-delegate && echo new-queue-installed
command -v agent-delegate               # expect /usr/local/bin/agent-delegate
systemctl --user status agent-delegate.service
```

### 2.2 Verify host detection and evidence

`agent-mux` returns one of `none`, `herdr-app`, `herdr`, `rex`, `ambiguous`, `unverified`; `agent-mux --json` adds `host`, `evidence` (`none`, `verified`, `heuristic`, `ambiguous`, `unverified`), `session` and `candidates`. Nearest ancestry-verified host wins; a single live Rex or shared-server candidate is `heuristic` (compatibility heuristic, not strict ownership proof); two live disagreeing candidates are `ambiguous`; stale or unvalidated indicators are `unverified`.

```sh
agent-mux
agent-mux --json
agent-route state --json
agent-route rules
```

Check in each context:

1. New terminal inside a **Herdr Core** terminal: `agent-mux --json` -> `"host":"herdr-app"`, `"evidence":"verified"`, a candidate carrying `HC_TERMINAL_ID` with depth; `agent-route rules` prints the direct `hc` rules plus the stack rule.
2. Inside a **Herdr TUI** pane: `agent-mux --json` -> `herdr` / `verified` when `herdr` is installed and the pane PID is an ancestor.
3. Inside a **Rex** block: export/ensure the real `REX_BLOCK` is a full `block:<uuid>`; `rex block inspect "$REX_BLOCK" --json` reports that exact `block_id`; `rex whoami --json` places the caller in it; `agent-mux --json` -> `rex` / `heuristic` (Rex has no process PID to ancestry-check).
4. In a plain terminal with no host variables: `none` / `none`.
5. Stale/unverified test in a scratch shell: `HC_TERMINAL_ID=tgone agent-mux --json` -> `unverified`; a malformed or dead `REX_BLOCK` -> `unverified`. Quick foreground commands still work; native delegation/background are refused with repair text.
6. Ambiguous test only if you have two live candidate hosts (for example one shared OpenCode server started from both Rex and Herdr Core): `agent-mux --json` -> `ambiguous`; do not launch a hidden fallback.

For any `ambiguous`/`unverified` session, repair it as in "Host repair" below before continuing.

### 2.3 Verify direct `hc`, Rex and visible workers/jobs

From a **new Claude/OpenCode/omp session in a Herdr Core terminal** (or the owner's shell):

```sh
hc ls
hc run --bg --name smoke -- sh -c 'echo ok'
hc read --lines 5 smoke
hc rm smoke
hc exec --on agents-box --timeout 5 -- true
hc file read /etc/hosts
git-in "$HOME/REPOS/<other>" push --dry-run origin <branch>
doppler secrets --only-names
```

For Rex (from a Rex block or a terminal with a valid target):

```sh
rex run -c "$PWD" --label smoke --keep-open --json -- sh -c 'echo ok'
# read .block_ids[0] from the JSON, then:
rex block ls --json
rex capture -b <block> --trim
rex block close <block>          # only the block you started
```

Verify the guard denials (each should be refused with its reason; do not work around them):

```sh
hc connect
hc server stop
hc update
hc file read ~/.aws/credentials
rex api list
rex server stop
rex kill all
cat ~/.doppler/.doppler.yaml
```

Verify the Pi queue on agents-pi (from a Herdr Core terminal; check resources first):

```sh
agent-delegate resources
agent-delegate --name smoke-queue --cwd "$HOME/REPOS/<repo>" \
  --provider openai --harness opencode \
  --model 'magpie/pi/ollama-cloud/deepseek-v4.1-flash:1214#high' \
  'Reply DONE to the parent and report.'
hc ls                            # expect queue-smoke-queue and its visible worker child
hc wait --children any
hc read --lines 80 <worker>
hc get "${HC_TERMINAL_ID:?}" --json   # confirms your terminal; hc whoami only on newer hc (0.1.23 rejects it)
```

`agent-delegate` must be the standalone queue (calls `hc` directly, visible under the parent) and not an old broker wrapper; `systemctl --user status agent-delegate.service` must be `active (running)`. `agent-delegate` rejects stale parent terminals and queues until Pi/agents-box admission is allowed.

Verify the harness routing enforcement (no hidden forks):

- **Claude** in a managed host: an `Agent`/`Task` call or a `Bash` call with background mode is denied by the `agent-route` `PreToolUse` hook with the exact visible `hc`/`herdr`/`rex` command; a normal foreground `ls` works. In a `none` terminal both native calls are allowed as before.
- **OpenCode** (`mux-route.ts` V2 plugin): a native subagent/background call is refused with the visible route; ordinary foreground commands work. On a shared server started outside any host, the session reads `none` and only the stack rule applies; confirm per-session state with `agent-route state --json` (the plugin sends `AGENT_ROUTE_SESSION_ID`).
- **omp**: native `task`/async bash is denied under a managed/unsettled host with the redirect/repair reason; ordinary commands work. The omp guard and `mux-route.ts` extensions are installed in `~/.omp/agent/extensions/`.
- Check that normal harness startup, approval/trust prompts and MCP tools are unaffected, and that a generated Claude session shows both route rules and the advisor policy pointer.

Verify nono socket access and denied hidden work from inside `agent-launch claude`:

```sh
agent-launch claude
# inside that session:
hc ls
rex block ls --json
# type /kimi-advisor test: on a managed host it must be refused with the visible
# launcher + gate commands, not forked natively
```

### 2.4 Verify Kimi gates per harness

Shared helper/contract: `~/.agents/skills/kimi-advisor/scripts/advisor_gate.py` (source `agents/.agents/skills/kimi-advisor/scripts/advisor_gate.py`), schema `agents/.agents/model-routing/advisor-contract.md#gate-record`. Gate directories: Claude hooks `~/.local/state/advisor-gates`; OpenCode preflight `~/.local/state/opencode/advisor-gates`; omp extension `~/.cache/omp/kimi-advisor` (or `ADVISOR_GATE_DIR`). Records hold identifiers and metadata only: session/prompt/task IDs, mode, invocation, trigger, state, host, child/block ID, requested/resolved model/effort, result path/hash, timestamps, attempt/error. Never raw prompts, diffs, file contents or secrets.

1. **Claude (T5A skills/subagent + T5B/T6 hooks):** In a new managed-host Claude session, type `/kimi-advisor test`. `UserPromptExpansion` must block the typed command on non-`none`, create a `required` manual gate in `~/.local/state/advisor-gates`, and print the exact visible launcher, gate ID, `claim` and `complete` commands. Confirm `list` shows it. A `Skill`/`Agent`/`Task` fork for `kimi-advisor` must be denied under managed/unsettled hosts; on a fresh `none` terminal `/kimi-advisor` is allowed and runs the pinned read-only `pi/ollama-cloud/kimi-k3.1-pro` medium agent; an explicit non-Kimi model or non-medium effort override is denied. `PreModelSwitch` denies non-registry models and `low`/`xhigh`/`max`/`auto`; `PostModelSwitch` audits. `Stop` blocks while a declared gate is pending, up to 3 times (`stop_hook_active` allows the retry); complete or `waive` the gate to clear it. `PostToolUse` reconciles a reported child; `SessionStart` adds the one-line policy pointer next to `agent-route` rules; `PreSkillShellCommand` audits only. A missing/crashing helper no-ops audit-only events and fails closed with schema-valid deny/block on gate-critical events; no hook launches a worker.
2. **OpenCode:** Run `/kimi-advisor test` (and `/kimi-decompose test`) in a managed-host OpenCode session. `~/.config/opencode/scripts/kimi-gate-preflight.py` must exit non-zero before any command child session is created, record a `required` gate in `~/.local/state/opencode/advisor-gates` when possible, and print the exact visible `hc`/`herdr`/`rex` route with `agent=kimi-advisor`, `model=magpie/pi/ollama-cloud/kimi-k3.1-pro#medium`, the gate ID/dir and the `claim` command. On `ambiguous`/`unverified`, it exits non-zero with `agent-mux --json` repair text. On a fresh standalone `none` terminal, it creates the gate and allows the pinned read-only Kimi subagent child. Missing helper fails visibly; no hidden native fallback.
3. **omp:** Run `/kimi-advisor test` and `/kimi-decompose test` in omp. `~/.omp/agent/extensions/kimi-advisor.ts` runs `agent-mux --json`: on `none` it runs the pinned read-only headless `omp -p` command and completes the gate in `~/.cache/omp/kimi-advisor`; on verified/heuristic `herdr-app`/`herdr`/`rex` it launches the same pinned command as a visible `hc run --bg`/`rex run` job, claims the returned child/block in the gate, reconciles an existing labeled child on the same request instead of launching a duplicate, and completes when the result file exists; on `ambiguous`/`unverified` or missing helper/host CLI it refuses with repair/failure text and never falls back natively. `before_subagent_spawn` refuses hidden Kimi spawns on non-standalone hosts and non-Kimi models. Normal `/review` stays GLM; `advisor.enabled: false`; no automatic trigger.
4. **All harnesses:** one advice round or one decomposition revision per request; Kimi is read-only with no shell/subagents; the parent DeepSeek verifies and decides; owner confirms product ambiguity. Records must contain no raw prompts or secrets. If a gate stays pending, `Stop` may block up to 3 times; explicitly `complete` with a result file or `waive` with a reason.

### 2.5 If Stage 1 fails

Stop before Stage 2. The legacy broker is still untouched and still works for sessions started before the switch. Roll back with the backup/worktree steps in "Rollback" below, then investigate before retrying.

## 3. Stage 2: remove legacy broker files (only after Stage 1 is verified)

Back up the legacy broker files you are about to delete into the rollback directory first, using exact paths (no wildcards, no recursive delete):

```sh
sudo cp -a /etc/agent-broker/agent-job.json "$backup/agent-job.json" 2>/dev/null || true
sudo cp -a /etc/agent-broker/approved.json "$backup/approved.json" 2>/dev/null || true
sudo cp -a /usr/local/lib/agent-broker/agent-brokerd "$backup/agent-brokerd" 2>/dev/null || true
sudo cp -a /usr/local/lib/agent-broker/agent-delegate "$backup/broker-agent-delegate" 2>/dev/null || true
sudo cp -a /usr/local/bin/agent-hc "$backup/agent-hc" 2>/dev/null || true
cp -a ~/.config/systemd/user/agent-broker.service "$backup/agent-broker.service" 2>/dev/null || true
sudo cp -a /etc/systemd/user/agent-broker.service "$backup/etc-agent-broker.service" 2>/dev/null || true
sudo chown -R "$USER:$USER" "$backup"
```

Inspect first; anything not listed here is not from the broker and must be left alone:

```sh
ls -la /etc/agent-broker /usr/local/lib/agent-broker /usr/local/bin/agent-hc \
  /usr/local/bin/agent-delegate \
  ~/.config/systemd/user/agent-broker.service /etc/systemd/user/agent-broker.service \
  /run/user/$UID/agent-broker.sock 2>&1
systemctl --user status agent-broker.service
sudo head -n 2 /usr/local/bin/agent-delegate     # must be the new queue (`#!/usr/bin/python3 -I` + docstring)
```

`/usr/local/bin/agent-delegate` is no longer a broker file after Stage 1: it is the real admission queue, keep it. If it is still the old alias/symlink/copy, do not delete it; re-run Stage 1 first. The old broker copy is `/usr/local/lib/agent-broker/agent-delegate` (and the Stage 1 backup `$backup/agent-delegate.legacy`). Check `/etc/agent-broker/approved.json` only if the inspection shows it.

Stop and disable the old service:

```sh
systemctl --user disable --now agent-broker.service
systemctl --user reset-failed agent-broker.service 2>/dev/null || true
systemctl --user daemon-reload
```

Remove the exact files one at a time, non-recursively (no `rm -rf`):

```sh
rm -f ~/.config/systemd/user/agent-broker.service
sudo rm -f /etc/systemd/user/agent-broker.service
sudo rm -f /etc/agent-broker/agent-job.json
# only if the inspection showed it:
sudo rm -f /etc/agent-broker/approved.json
sudo rmdir /etc/agent-broker                 # fails, and tells you, if anything uninspected remains
sudo rm -f /usr/local/lib/agent-broker/agent-brokerd
sudo rm -f /usr/local/lib/agent-broker/agent-delegate
sudo rmdir /usr/local/lib/agent-broker       # fails if anything uninspected remains
sudo rm -f /usr/local/bin/agent-hc
rm -f "/run/user/$UID/agent-broker.sock"     # socket, if present, after the service is stopped
```

Re-verify:

```sh
systemctl --user daemon-reload
systemctl --user status agent-broker.service  # expect could not be found
command -v agent-hc                           # expect no output
command -v agent-delegate                     # expect /usr/local/bin/agent-delegate
sudo grep -q 'Pi resource sampling and admission' /usr/local/bin/agent-delegate && echo new-queue-installed
systemctl --user status agent-delegate.service
hc ls
hc run --bg --name smoke2 -- sh -c 'echo ok'
hc read --lines 5 smoke2
hc rm smoke2
rex run -c "$PWD" --label smoke2 --keep-open --json -- sh -c 'echo ok'
agent-delegate resources
```

Do not remove `/usr/local/bin/agent-delegate`, `/usr/local/bin/git-in`, `/usr/local/bin/agent-clean`, `/usr/local/lib/agent-guard/agent_guard.py`, `/etc/agent-guard/policy.json`, or any generated managed config. If any `rmdir` fails, stop and inspect the remaining directory contents; do not switch to `rm -rf`.

## Host repair for `ambiguous` and `unverified`

1. Run `agent-mux --json` and `agent-route state --json`. Read `evidence` and `candidates`: a `stale` candidate means the variable names a dead/invalid terminal/block/CLI; a `live` candidate means the host answered but ancestry could not be proven; several live candidates give `ambiguous`; no validation gives `unverified`.
2. Check the exact indicator values without dumping the full environment:

```sh
printf 'HC_TERMINAL_ID=%s\n' "${HC_TERMINAL_ID:-}"
printf 'HERDR_ENV=%s HERDR_PANE_ID=%s\n' "${HERDR_ENV:-}" "${HERDR_PANE_ID:-}"
printf 'REX_BLOCK=%s\n' "${REX_BLOCK:-}"
command -v hc herdr rex jq
hc get "$HC_TERMINAL_ID" --json
rex block inspect "$REX_BLOCK" --json
rex whoami --json
```

3. Repair by starting a fresh session from the terminal that should host it (Herdr Core terminal, Herdr TUI pane, or Rex block) or, in a shell where the variable is inherited stale, unsetting only the stale variable and starting the harness again:

```sh
unset HC_TERMINAL_ID                 # only when not in the live Herdr Core terminal it names
unset HERDR_ENV HERDR_PANE_ID HERDR_SOCKET_PATH   # only for a stale Herdr TUI inheritance
unset REX_BLOCK                      # only when outside the live Rex block
```

4. For `ambiguous` (for example a shared OpenCode server started from both Rex and Herdr Core), stop the shared service from the wrong host or start it from the one host that should own it (owner only; `make opencode-service` / `systemctl --user restart opencode.service` is a live service step, never an agent action), or unset the stale inherited variables in the service's launch environment and restart it. A single shared-server candidate is only a compatibility heuristic, never strict ownership proof; start the session from the host you intend or use a standalone server inside that host.
5. `agent-route` caches only per terminal/session/socket inode (1 hour for confirmed, 5 minutes for unsettled); a new session or terminal gets a fresh check. Do not manually edit cache files. Quick foreground commands stay normal while the host is unresolved; delegation/background/long jobs stay refused until repaired. See `docs/plans/mux-routing-enforcement.md` for the detection rules.

## Rex skill setup reconciliation (owner only)

The owner already ran `rex skill setup` on the host. The dotfiles source skill is `agents/.agents/skills/rex/SKILL.md` (stowed to `~/.agents/skills/rex`; per-harness links from `make skills`/`agents-sync`). Do not run `rex skill setup` again blindly: it can overwrite the stowed skill or add a second `SessionStart` hook, giving duplicate routing injection. The goal is one shared `agent-route session-start` injector plus the T5B advisor policy pointer, with no duplicate Rex hook and no Rex service stop/restart without an explicit owner step.

Inspect the current state first:

```sh
git -C ~/dotfiles status --short            # if setup changed the dotfiles skill, restore it from the clean revision
ls -l ~/.agents/skills/rex ~/.claude/skills/rex 2>/dev/null
rex skill status 2>/dev/null || true        # read-only status if this Rex build supports it
jq '.hooks.SessionStart // []' ~/.claude/settings.json
sudo jq '.hooks.SessionStart // []' /etc/claude-code/managed-settings.json
jq '.hooks.SessionStart // []' ~/.codex/hooks.json 2>/dev/null || true
grep -RIn 'rex' ~/.claude/settings.json ~/.codex/hooks.json 2>/dev/null || true
sudo grep -RIn 'rex' /etc/claude-code/managed-settings.json 2>/dev/null || true
```

Reconcile carefully:

- Keep exactly one `agent-route session-start` entry per Claude/Codex settings file and the single T5B advisor `SessionStart` pointer in the generated managed settings (the guard hook remains last in `PreToolUse`). The dotfiles Claude user settings also keep their existing statusline hook; do not duplicate `agent-route` there if managed settings already inject it, and do not remove unrelated owner hooks.
- If Rex's setup added a separate `SessionStart` hook for the Rex guide, remove only that duplicate Rex hook entry from the relevant settings file after backing it up. Keep the dotfiles `agents/.agents/skills/rex/SKILL.md` as the single skill source; if `rex skill setup` materialized a real directory or overwritten copy, restore the stowed symlink (`make restow`/`make skills`) or replace it from the clean revision after moving the duplicate aside; do not blindly delete files. OpenCode has no Rex hook; our T4 `mux-route.ts` plugin remains the OpenCode routing layer.
- Run `rex skill setup` only if the owner explicitly decides to (re)install Rex's own hook and has confirmed it will not duplicate the shared injector; inspect the diff/status before and after. Never stop or restart Rex or its server without an explicit owner step. Re-verify `agent-mux --json` inside a Rex block (`rex`/`heuristic`) and that a new Claude/Codex session sees one route rule block, not two.

## Gate directories, status, completion, waiver and cleanup

Set `HELPER="$HOME/.agents/skills/kimi-advisor/scripts/advisor_gate.py"` and pick the harness gate directory. The helper resolves `--gate-dir`, else `ADVISOR_GATE_DIR`, else `$XDG_RUNTIME_DIR/advisor-gates` when `XDG_RUNTIME_DIR` is set, else `$HOME/.cache/agent-scratch/advisor-gates`; T6 Claude hooks pass `$HOME/.local/state/advisor-gates`, OpenCode preflight defaults to `$HOME/.local/state/opencode/advisor-gates`, and omp defaults to `$HOME/.cache/omp/kimi-advisor`.

```sh
HELPER="$HOME/.agents/skills/kimi-advisor/scripts/advisor_gate.py"
CLAUDE_GATES="$HOME/.local/state/advisor-gates"
OPENCODE_GATES="$HOME/.local/state/opencode/advisor-gates"
OMP_GATES="$HOME/.cache/omp/kimi-advisor"

# list/show/status (status exit 0 = completed/waived, 3 = pending)
python3 "$HELPER" list --gate-dir "$CLAUDE_GATES"
python3 "$HELPER" list --gate-dir "$CLAUDE_GATES" --session-id <session-id>
python3 "$HELPER" show --gate-dir "$CLAUDE_GATES" --gate-id <gate-id>
python3 "$HELPER" status --gate-dir "$CLAUDE_GATES" --gate-id <gate-id>

# create (manual or automatic best-effort; triggers from models.json only)
python3 "$HELPER" create --gate-dir "$DIR" --session-id <S> --prompt-id <P-or--> \
  --task-id <T-or-...> --mode design-advice|decomposition|review --invocation manual|automatic \
  --trigger <trigger-id> --host none|herdr-app|herdr|rex|ambiguous|unverified

# claim after a visible launch (hc child or Rex block); reconcile after crash/timeout
python3 "$HELPER" claim --gate-dir "$DIR" --gate-id <id> --host <host> --child-id <child> --label <label>
python3 "$HELPER" claim --gate-dir "$DIR" --gate-id <id> --host rex --block-id <block> --label <label>
python3 "$HELPER" reconcile --gate-dir "$DIR" --gate-id <id> --host <host> --child-id <child> \
  [--block-id <block>] [--label <label>]

# complete/waive/fail
python3 "$HELPER" complete --gate-dir "$DIR" --gate-id <id> --result-path <readable-result-file> \
  [--resolved-model magpie/pi/ollama-cloud/kimi-k3.1-pro --resolved-effort medium]
python3 "$HELPER" waive --gate-dir "$DIR" --gate-id <id> --reason "<short reason>"
python3 "$HELPER" fail --gate-dir "$DIR" --gate-id <id> --error "<short error>"
```

- A repeated request for the same session/prompt/task/mode/trigger returns the existing record and child; run `reconcile` before any retry after a crash or timeout. `claim` refuses a different child for an already-launched gate; `complete` requires a readable result file and records its sha256; `resolved_model`/`resolved_effort` are recorded only when supplied and must match Kimi / `medium`; `waive` records an explicit waiver (never a silent skip). Text fields are capped (280 chars) and IDs are sanitized; records must never contain raw prompts, diffs, file contents or secrets.
- Claude `Stop` behavior: a pending (`required`/`launched`/`failed`) gate blocks the stop up to 3 times (count in `<gate-dir>/.stop-blocks.json`); `stop_hook_active` allows the retry and the cap allows after 3; an explicit `waive` or `complete` clears it. The hook never launches a worker; the visible worker must be launched and claimed separately.
- Cleanup after a gate is `completed`/`waived` (and its result read): inspect `ls -la "$DIR"`; remove individual terminal records with exact commands, never `rm -rf`; remove `.stop-blocks.json` and `.lock` only when no gates are pending and you are done with the directory; remove result files you no longer need by exact path:
  `rm -f "$DIR/gate-<id>.json"`; `rm -f "$DIR/.stop-blocks.json" "$DIR/.lock"`; `rm -f "$DIR/results/<label>.md" "$DIR/results/<label>.prompt"`. Do not delete a pending gate record; `complete` or `waive` it first.

## Rollback

### Stage 1 rollback (legacy broker still intact)

1. Stop using new sessions; the untouched legacy broker (`/usr/local/bin/agent-hc`, broker service/files) is still available for sessions started before the switch.
2. Restore the backed-up policy/config files exactly (root-owned installs, user files to the user), or use the clean prior-revision worktree's `regen-agent-host.sh` if that revision supports `--no-sync`; do not run a pre-T6 script with `--no-sync` (it treats the word as a dry-run directory). Direct restore from this backup works for the files below:

```sh
sudo install -D -m 0644 -o root -g root "$backup/agent_guard.py" /usr/local/lib/agent-guard/agent_guard.py
sudo install -D -m 0644 -o root -g root "$backup/policy.json" /etc/agent-guard/policy.json
sudo install -D -m 0644 -o root -g root "$backup/managed-settings.json" /etc/claude-code/managed-settings.json
sudo install -D -m 0644 -o root -g root "$backup/managed-settings.nono.json" /etc/claude-code/nono/managed-settings.json
sudo install -D -m 0644 -o root -g root "$backup/opencode.json" /etc/opencode/opencode.json
install -D -m 0600 "$backup/omp-config.yml" "$HOME/.omp/agent/config.yml"
install -D -m 0644 "$backup/omp-agent-guard.ts" "$HOME/.omp/agent/extensions/agent-guard.ts"
install -D -m 0644 "$backup/omp-mux-route.ts" "$HOME/.omp/agent/extensions/mux-route.ts"
sudo install -D -m 0755 -o root -g root "$backup/agent-delegate.legacy" /usr/local/bin/agent-delegate
```

3. Restore the previous dotfiles revision for stowed user files/skills (`agent-mux`, `agent-route`, OpenCode/omp/Claude stowed configs, `~/.agents/skills`) by checking out the prior revision cleanly (or a branch revert) in the dotfiles repo/clean worktree and restowing as the owner; do not `git reset --hard` the working tree. Restore `claude/.claude/settings.json` from `$backup/claude-settings.json` if it was modified outside stow. Re-enable the prior `agent-delegate.service`/broker behavior only if prior revision expects it. Restart agent sessions. Remove the rollback worktree only after the old routing is confirmed and no longer needed.

### Stage 2 rollback (after legacy broker removal)

Stage 2 has no broker configuration worth keeping except `approved.json` if hand-edited, so the backup in `$backup` is the restore source:

```sh
sudo install -D -m 0644 -o root -g root "$backup/agent-job.json" /etc/agent-broker/agent-job.json
[ -e "$backup/approved.json" ] && sudo install -D -m 0644 -o root -g root "$backup/approved.json" /etc/agent-broker/approved.json
sudo install -D -m 0755 -o root -g root "$backup/agent-brokerd" /usr/local/lib/agent-broker/agent-brokerd
sudo install -D -m 0755 -o root -g root "$backup/broker-agent-delegate" /usr/local/lib/agent-broker/agent-delegate
sudo install -D -m 0755 -o root -g root "$backup/agent-hc" /usr/local/bin/agent-hc
sudo install -D -m 0755 -o root -g root "$backup/agent-delegate.legacy" /usr/local/bin/agent-delegate
[ -e "$backup/agent-broker.service" ] && install -D -m 0644 "$backup/agent-broker.service" "$HOME/.config/systemd/user/agent-broker.service"
[ -e "$backup/etc-agent-broker.service" ] && sudo install -D -m 0644 -o root -g root "$backup/etc-agent-broker.service" /etc/systemd/user/agent-broker.service
```

Then restore the previous revision's dotfiles policy/configs as in Stage 1 rollback (clean prior-revision worktree/revert and owner restow, or the exact backup installs above), run `systemctl --user daemon-reload`, `systemctl --user enable --now agent-broker.service`, and verify the old broker path and the previous policy. If `approved.json` was never backed up because the inspection showed none, the previous revision's regen script can reproduce the broker files/services by running from a clean branch/worktree of that revision as documented in the previous revision's README; do not assume a hand-edited list was reproduced. Keep the rollback worktree and backup until the restored state is verified.
