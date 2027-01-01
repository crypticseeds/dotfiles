# agent-permissions

Permission files for Claude Code, opencode and omp that enforce two things:

1. **Secret hygiene** (from the `secret-hygiene` skill): agents cannot read or print
   credentials, state files or key material, and cannot run commands that dump them.
2. **A write boundary**: agents write inside the project directory and `/tmp`, and
   nowhere else unless you approve it. Skill directories are readable.

Tuned for AWS, Terraform/OpenTofu, Ansible, Kubernetes (k3s, EKS) and Doppler.
`generate.py` is the single source. The files under `standard/` and `strict/` are output:
edit the lists at the top of `generate.py`, never the output files.

## Pick a profile

| Profile | Use when | Difference |
|---|---|---|
| `standard/` (**default**) | Everyday agentic work, any project | Read-only AWS, kubectl and `terraform plan` calls run without a prompt, so the agent is not waiting on you for routine commands |
| `strict/` | Only when you want to approve every call that touches live infrastructure | Those calls prompt; offline checks (`fmt`, `validate`, `helm lint`, `gitleaks --redact`) still run freely |

The guardrails against reading secrets are identical in both. The profiles differ only in
how many harmless read-only calls you are asked to approve.

Both deny: credential and state reads, secret-printing commands, `terraform destroy`,
force pushes, namespace deletes, `rm -rf`, `sudo`, and the AWS commands that mint or
read secrets.

## Install

| Agent | Project install | Global install |
|---|---|---|
| Claude Code | copy `<profile>/claude-settings.<macos\|linux>.json` to `<project>/.claude/settings.json` | merge into `~/.claude/settings.json` |
| opencode | copy `<profile>/opencode.json` to `<project>/opencode.json` | merge `permission` into `~/.config/opencode/opencode.jsonc` |
| omp | copy `<profile>/omp-config.yml` to `<project>/.omp/config.yml` | `~/.omp/agent/config.yml` |

Claude, opencode and omp all merge user-level and project-level settings, so you can
install `standard` globally and add a small project file only for what differs.
When merging into an existing file, merge the arrays; do not replace them.

**One command for a whole project** (Claude + opencode + omp for this host; it never overwrites a
file that already exists, and `--force` is needed to replace one):

    python3 generate.py --install <project> [--os linux] [--profile strict] [--no-sandbox]

Or generate just the Claude file:

    python3 generate.py --claude-out <project>/.claude/settings.json [--os linux] [--profile strict] \
        --extra-claude-deny mcp__someserver        # optional project-specific denies

## The write boundary, per agent

| Agent | Write/Edit tools | Shell commands |
|---|---|---|
| Claude Code | Prompts outside the project (built-in default); `/tmp` allowed by rule | **OS sandbox**: writes only inside the project and `/tmp`. Permission rules cannot see `cp x ~/y`, the sandbox can |
| opencode | `external_directory`: ask outside the project, allow `/tmp` and skills | same rule covers paths in shell commands |
| omp | **Not enforceable.** No setting found | **Not enforceable** |

Claude sandbox details (`sandbox` block in the Claude file):
- `autoAllowBashIfSandboxed: false`, so the prompts in this policy stay in force.
- Anything the sandbox blocks (a legitimate write elsewhere) can be retried outside
  the sandbox, which prompts you. That is the "unless explicitly allowed" path.
- Network: `allowedDomains` lists GitHub, Terraform registry, AWS, Doppler, Go/npm/PyPI,
  Docker registries. Anything else prompts the first time.
- **Runs outside the sandbox** (`SANDBOX_EXCLUDED`): `docker`, `podman`, `terraform`, `tofu`, `aws`
  and `doppler`. They still go through every permission rule above, which is where the secret
  guardrails live. Reasons: docker/podman need a socket; terraform, aws and doppler need
  credentials the sandbox hides on purpose (the SSO cache, and on macOS doppler's Keychain
  token), so inside the sandbox every `terraform plan` would fail and force an approval prompt.
  Cost: these commands lose the OS-level write boundary.
- Skills are readable everywhere; in opencode they are also made read-only.
  `LOCAL_SKILL_DIRS` in `generate.py` holds this machine's stow paths; edit it per machine.
- Tools that cache outside the project (helm repos, tflint plugins, npm/uv/go caches)
  may fail inside the sandbox. Add that cache directory to `filesystem.allowWrite`
  rather than turning the sandbox off.
- Claude folds every `Read(...)` deny rule into the sandbox's read-deny, and nothing is re-opened
  (`SANDBOX_ALLOW_READ` is empty, `--check` enforces it): any sandboxed script could read a
  re-opened store. A tool that needs a credential store runs outside the sandbox instead.
- **`~/.aws/sso` stays unreadable to sandboxed commands on purpose.** Admin and agent SSO sessions
  cache in the same directory, so a sandboxed process able to read it could read the admin
  token. That is why `aws` and `terraform` run outside the sandbox (above): only they read it.
- **Doppler keeps its token in the macOS Keychain, which the sandbox blocks** (verified:
  `doppler me` fails inside, succeeds outside), hence `doppler *` is excluded too. On Linux the
  token is a file in `~/.doppler` that reaches every Doppler project; it stays blocked as well.
- The admin-profile deny covers command lines only. It cannot see a `profile = "..."` line the
  agent writes into Terraform code. Keep the admin login off any machine agents run on.
- A nested `claude -p` cannot log in inside the sandbox (credential store blocked). Run
  nested tests from a normal terminal.

## Agent host (`--agent-host`): a machine used only by agents

For a box where agents work unattended (the Pi). Pass it with `--claude-out` or `--install`; the
`standard/` and `strict/` bundles are unchanged by it.

It protects exactly two things, and otherwise gets out of the way:

1. **Secrets never leak.** The secret stores are unreadable to sandboxed commands (OS read-deny, from
   the `Read(...)` rules): `~/.doppler`, `~/.aws/credentials|sso|cli/cache`, `~/.ssh/id_*`, `~/.gnupg`,
   `~/.kube`, `~/.config/gh/hosts.yml`, `~/.git-credentials`, `~/.netrc`, keyrings and password
   managers, browser profiles, shell history, `.env`/`*.pem`/`*.key`. Commands that print secret
   values are denied (`doppler secrets` without `--only-names`, `kubectl get secret`, `helm get values`,
   the AWS secret reads, `env`/`printenv`, `terraform output`/`state pull`). Name-only listing works:
   `doppler secrets --only-names`, `gh secret list`.
2. **Destructive commands are blocked.** Recursive `rm`, `git reset --hard`, `git clean`,
   `filter-branch`/`filter-repo`, discarding the whole tree (`git checkout .`), force push (`--force`,
   `-f`, `+refspec`, `--delete`, `:branch`, `--mirror`) and `--force-with-lease` to `main`/`master`,
   `gh pr merge --admin` (plain `gh pr merge` is allowed), `gh repo delete|archive|rename`, `gh release delete`, `gh api -X DELETE`,
   `terraform apply|destroy|import`, mutating `aws` calls, `kubectl`/`helm` changes, `docker` beyond
   reads and the guarded forms below, `ansible-playbook` without `--check`.

Everything else runs without a prompt: `git` in the session's repo, and in any repo under `~/REPOS` through
`git-in <dir> <git args>` (branch creation with tracking, `commit` with hooks, `update-ref -d`, push),
`--force-with-lease` to a
feature branch, `gh pr create|edit|close|reopen|comment|ready|merge`, `gh run rerun|cancel|watch`,
`gh issue create|comment|close`, `gh api` GET/PATCH/POST, `gh secret set`, `pre-commit install|run`,
`herdr`, `hc` and `rex` commands (visible child terminals and blocks; what they start is checked by the guard,
see "The agent guard"), `opencode` and `omp` (agents driving each other as workers; see the
`opencode-workers` skill), `terraform plan`, read-only `aws`/`kubectl`/`helm`.

Delegation itself follows the host: `agent-route` (stowed from `herdr/.local/bin`) tells each harness at session
start which multiplexer hosts it (`agent-mux`: `none`, `herdr-app`, `herdr`, `rex`, `ambiguous`, `unverified`) and
refuses the harness's own subagent, background and whole-suite runs on every host but `none`, with the exact visible
command (`hc run --bg ...`, `herdr agent start ...`, `rex run ...`). On the Pi, agent workers go through the
standalone `agent-delegate` admission queue (`bin/agent-delegate`, installed root-owned at
`/usr/local/bin/agent-delegate`, calling `hc` directly): it samples the Pi's load, queues a worker until there is
headroom and runs it as a visible child, on the Pi or, with owner approval, on agents-box. The worker defaults to
the parent agent's harness, routing and sandbox policy (`cc`/`opencode`/`omp`/`codex` gateway workers, plain `claude`
Anthropic-only workers; nono via `agent-launch --subagent` only from a nono-sandboxed parent session); `--harness`/`--model`
override explicitly. There is no broker any more: `agent-hc`,
`agent-brokerd` and the broker service were removed (`docs/specs/agent-broker.md` keeps the note).

**How (Claude):**
- Default allow (`Bash(*)`), no ask rules, `WebFetch(domain:*)`: nobody is there to answer a prompt.
  `generate.py` refuses to run while an `ASK_BASH` entry is undecided for the agent host.
- Sandbox on (bubblewrap), `allowUnsandboxedCommands: false`, `allowManagedPermissionRulesOnly: true`.
- `excludedCommands` (run outside the sandbox): `git *`, `gh *`, `git-in *`, `pre-commit *`, `herdr *`, `hc *`, `rex *`,
  `kubectl *`, `helm *`, `agent-delegate *`, `coderabbit review *`, `opencode *`, `omp *`, plus the standard `terraform *`, `tofu *`, `aws *`, `doppler *`, `docker *`, `podman *`.
- Guard hook (`templates/agent-guard/agent_guard.py`, see "The agent guard" below; the settings file only
  calls the root-owned install, `python3 /usr/local/lib/agent-guard/agent_guard.py`) for what globs cannot
  express: spellings (`rm -Rf`, `git -C x reset --hard`, `gh -R o/r pr merge`), the branch a
  lease-push targets, arguments of unsandboxed tools that resolve into a secret store (also through a
  symlink), git config keys that run a program, live infra limited to read-only subcommands. It never
  checks `herdr`'s arguments (owner decision); it only explains a herdr call that would run sandboxed
  and fail on the blocked socket (a pipe, chain, `` ` `` or `$(`, even single-quoted). For `hc` and `rex` it
  checks the command they start and the files they move (below).
- Failing chains are explained, not left to fail (policy flag `explain_sandboxed_chains`, true for
  Claude's own sandbox): any `excludedCommands` entry (the list is in the policy file,
  so new entries are covered) chained, piped, looped or with `< > `` ` `` $(` runs sandboxed, so the guard
  denies it with the reason and the fix (run it as its own call). git only where sandboxed git fails:
  network calls, worktree add/remove/move/prune, and commit/merge/rebase in a repo with hooks. Chains of
  sandbox-safe commands (`ls | head`, `cd x && make`, `git status && git diff`) run as before.
- **`git -C <dir>`, `git -c k=v`, `--git-dir` and `--work-tree` can never run outside the sandbox.** Claude
  Code's matcher refuses to exempt a git command with one of those global options (hard-coded, found in the
  2.1.291 binary; no pattern, `git -C *` included, can match), so they run sandboxed: no doppler token, no
  `.git/config` write, no network hooks. The read-only subcommands still work (`git -C d status|log|diff`);
  anything else is denied by the guard with the fix: `git-in <repo-dir> <git args>` (`.` = current repo).
  `bin/git-in` (installed root-owned in `/usr/local/bin`) is not `git`, so it is excluded, does the `cd`
  itself, and refuses repos outside `~/REPOS`; the guard checks its git arguments like a plain `git` call.
  Neither `cd <dir> && git ...` (chains are never exempt) nor `GIT_DIR=` prefixes work either.
- It also explains, instead of letting it fail with "could not fetch GH_TOKEN", a credentialed command
  that Claude would run inside the sandbox anyway: inside `&&`/`|`/a loop, or containing `<`, `>`, a
  backtick or `$(` (even quoted). Fix: run it alone, `git-in <dir> ...`, `gh -R owner/repo`, `--jq`,
  `--body-file F`, `git commit -F F`.
- `~/.local/share/pnpm` (store) and `~/.cache/pnpm` are writable, so `pnpm install` works in any repo
  or worktree.
- `~/.coderabbit/reviews` and `~/.coderabbit/logs` are writable (and readable with the file tools), so a
  review run sandboxed (by absolute path, which no `excludedCommands` entry matches) saves its local copy
  where agents can find it; the rest of `~/.coderabbit`, with `auth.json`, stays read-only.
- On Linux, sandboxed Bash can write in the session workspace, temp directories and the explicitly
  listed cache and log directories. Sibling repos and worktrees under `~/REPOS` and
  `~/.herdr/worktrees` cannot be written by sandboxed Bash by default, even if created after the
  session starts. Start Claude in the worktree you want to edit. To deliberately grant another
  directory, use Claude's `--add-dir DIR` in a direct session. `agent-launch --allow DIR claude`
  grants both layers and `--read DIR` grants read-only access in nono, but Claude's nested Bash
  sandbox currently fails under nono on the Pi; see `docs/doppler-agent-env.md`.
  A write grant is recursive and includes sibling protected files inside the granted subtree for
  sandboxed Bash. The managed `Edit` denies remain for the file tools. macOS keeps its sandbox
  write globs for those files.

**opencode and omp** (`agent-host/opencode.json`, `agent-host/omp-config.yml`) have no sandbox of their own:
the same deny rules, the ordinary dev commands above as allows (including `hc` and `rex`), everything else still prompts. They now run
the same guard script as Claude, through an adapter that calls the installed
`/usr/local/lib/agent-guard/agent_guard.py --neutral` before each bash call (see "The agent guard"), which
closes the gaps the rules alone have: the current branch (`git push --force-with-lease` with no refspec
while on main), combined short flags (`git push -uf`), lowercase `gh api --method=delete`, symlinks into a
secret store, a repo's `.git/config`, docker, `hc run`, `hc exec`, `hc file` and `rex run` arguments.

**Kimi advisor gates (Claude hooks).** Every generated Claude file, the agent host's managed settings and its
nono variant included, wires the shared gate helper `~/.agents/skills/kimi-advisor/scripts/advisor_gate.py`
(`hook <EVENT> --gate-dir "$HOME/.local/state/advisor-gates"`) through a small Python wrapper in the hook command
(the same one the route hooks use). The helper only denies, records or audits, never launches anything; the model
policy it enforces is `agents/.agents/model-routing/`. Fail-safe: when the helper is missing or exits non-zero, the
audit-only events (`SessionStart`'s pointer, `PostModelSwitch`, `PostToolUse`, `PreSkillShellCommand`) do nothing,
while the gate-critical ones refuse with a schema-valid deny or block and the repair reason: `UserPromptExpansion`
and `Stop` (the first stop only, never a `stop_hook_active` retry), `PreToolUse` for a Kimi `Skill`/`Agent`/`Task`
call only (other skills and subagents are untouched), and `PreModelSwitch`. Every model-routing hook is active only
in Magpie gateway Claude sessions: the wrapper exits 0 before running the helper unless `AGENT_CLAUDE_ROUTING=magpie`
(set by `cc` and `agent-launch -g claude`). Plain `claude` signs in with Anthropic directly and keeps pure provider
models; the route hooks and the guard hook stay active in both. Wired events:

| Event | Matcher | What the helper does |
|---|---|---|
| `SessionStart` | `startup\|resume\|clear\|compact` | adds the advisor policy pointer next to the route rules that `agent-route session-start` injects |
| `UserPromptExpansion` | `kimi-advisor\|kimi-decompose` | a typed `/kimi-advisor` or `/kimi-decompose` opens a `required` gate; on a managed host (`herdr-app`, `herdr`, `rex`) and on `ambiguous`/`unverified` the hidden fork is blocked with the visible launcher and gate commands |
| `PreToolUse` | `Skill\|Agent\|Task` | before the route hook: a Kimi `Skill`/`Agent`/`Task` call is denied on managed and unsettled hosts, allowed on `none` only for the pinned Kimi model and effort |
| `PreModelSwitch`, `PostModelSwitch` | every call | a switch to a model outside the registry (or a forbidden effort) is denied; the switch back is audited |
| `PostToolUse` | `Skill\|Agent\|Task` | reconciles a Kimi gate with the child the tool reports |
| `PreSkillShellCommand` | `Bash\|PowerShell` | audit only |
| `Stop` | every call | blocks the stop while a declared gate is still pending, up to three times, until it is completed or explicitly waived |

The guard hook stays the last `PreToolUse` entry. The two route hooks (`agent-route session-start`, `agent-route check`)
use the same wrapper: a missing or failing `agent-route` leaves the session rules out, and denies a native delegation
(`Agent`, `Task`, `Workflow`) or background Bash call with a repair text when host variables are set
(`HC_TERMINAL_ID`, `REX_BLOCK`, `HERDR_ENV`); without them nothing changes. The gate directories must be writable wherever the hooks and
adapters run, also inside nono (`agent-launch`), which is why `pi-agent-host.json` allows
`~/.local/state/advisor-gates` (Claude hooks), `~/.cache/omp/kimi-advisor` (the omp `/kimi-advisor` extension,
its default when `ADVISOR_GATE_DIR` is unset) and `~/.local/state/opencode/advisor-gates` (the OpenCode
`/kimi-advisor` preflight). They hold gate records and result files only: IDs, states and a result hash, never
prompt text or secrets.

## The agent guard (`templates/agent-guard/`)

One standalone, harness-neutral script, `agent_guard.py`, with an editable policy file. `generate.py` is no
longer its source: it only calls the installed script, and `--check` runs the repo copy.

| File | What |
|---|---|
| `agent_guard.py` | the guard; python3 stdlib only. `--neutral` output mode, `--selftest` |
| `policy.json` | the lists it reads (hand-editable, `_comment` keys explain each key) |
| `adapters/omp-agent-guard.ts` | omp extension (`tool_call` event); installed by `regen-agent-host.sh` |
| `adapters/omp-mux-route.ts` | omp routing extension (host rules in the system prompt, `agent-route check` on task/bash/edit); installed by `regen-agent-host.sh` |
| `opencode/.config/opencode/plugins/agent-guard.ts` | opencode V2 plugin (`ctx.tool.hook("execute.before")`, bash/shell); stowed, added with the routing work |

- **Policy** is read from `$AGENT_GUARD_POLICY`, else `/etc/agent-guard/policy.json`, else `policy.json` next
  to the script. The env override never falls through to another file. No readable, valid policy (missing
  key, wrong type) means every command is denied with "failing closed"; so does an internal error.
  Keys: `secret_globs`, `repo_roots`, `coderabbit_credits_until` (`""` = never; the promo expired
  2026-11-01), `excluded_commands`, `hooks_paths`, `explain_sandboxed_chains`.
- **Adapt per agent, host and OS** by editing `policy.json` (or keeping one per host and pointing
  `AGENT_GUARD_POLICY` at it): another host drops or adds `secret_globs` and `repo_roots`; a harness whose
  commands all run inside one sandbox (nono) sets `explain_sandboxed_chains` to false. The flag matters only
  for Claude's own bwrap sandbox, where a chained excluded command runs sandboxed and fails; the explanations
  are never given to opencode or omp calls (`"harness"` field), whatever the flag says.
  `python3 generate.py --write-guard-policy [--os linux|macos]` regenerates `policy.json` from the old lists in
  `generate.py` (a convenience that overwrites hand edits, never run implicitly).
- **Input**: Claude's PreToolUse payload (`{tool_input: {command}, cwd}`), or neutral
  `{"command": ..., "cwd": ..., "harness": "claude|opencode|omp"}`. **Output**: Claude mode prints the
  `hookSpecificOutput` deny JSON (allow prints nothing); `--neutral`: exit 0 and empty stdout = allow, exit 2
  and the reason on stdout = deny.
- **`hc` and `rex`** (both run outside the sandbox, both talk to their socket from inside nono through the grants in
  `pi-agent-host.json`):
  - `hc run [flags] -- <cmd>` and `hc exec [--on m] [--cwd d] [--env K=V] -- <cmd>`: Herdr Core starts the program
    outside every sandbox, so the command after the flags (or without `--`) gets the same checks as a direct
    call, plus a secret check on every argument of any program (`cat ~/.doppler/x`, `$HOME`, `${HOME}`, symlinks,
    `--cwd`), including `sh -c '...'` bodies, also behind wrappers: `env`, `command`, `time`, `nohup`, `nice`, `setsid`,
    `exec`, `builtin`, `timeout`, `xargs` and `stdbuf` are unwrapped first (at most eight deep), so `hc run -- env
    PATH=/tmp/x sh -c 'cat ~/.aws/credentials'` is checked as the shell it starts. GNU `env -S`/`--split-string
    'CMD...'` is split like a shell would and the words spliced into the command before that (a string that does not
    parse is refused), and `env -C DIR`/`--chdir[=]DIR` sets the directory the relative paths of that command start in.
    `hc exec --env` accepts only the
    harmless variable names a `NAME=` prefix may set. A bare `hc run` (a shell) and a template name (`hc run
    reviewer "task"`) are not checked.
  - `rex run`, `rex split` and `rex window new` with a command: the same checks, wrappers included. `-c <dir>` (or
    `--cwd`) is the working directory: a relative inner path is checked against it (and against the caller's
    directory). `--env NAME` without a value (copies a host variable into the terminal), a `--env NAME=VALUE` whose
    name a `NAME=` prefix may not set (`PATH`, `LD_PRELOAD`, `REX_*`) and `--shell <path>` are refused, and so is
    `-S`/`--server` wherever it appears before the command's `--` (another Rex server).
  - `hc file read|write|edit [--on m] [--cwd d] <path>`: the options follow the verb (`hc file` itself takes only
    `--json`); anything else before `read`, `write` or `edit` is refused. `read` may not read a secret store;
    `write` and `edit` may not write one, agent config, a system directory, the owner's config, shell or program
    directories under `~` (everything below `~/.local/bin`, `~/.config`, `~/.ssh` and the other listed directories
    included), or anything under `.git`. `hc put <terminal> <file>`: the file may not come from a secret store.
  - `rex cp`: exactly one side on the server (`:path`, `host:path`). Every path of both sides is checked with its
    server prefix removed: a source may not read a secret store (also on the server: `rex cp
    ':~/.aws/credentials' .`); a destination gets the `hc file write` checks.
  - Denied: `hc connect` (the raw core protocol over stdin/stdout), `hc server` (start, stop, restart), `hc update`
    (swaps the binary) and `hc machine` (ssh machines). Allowed as they are: `ls`, `get`, `read`, `send`, `keys`,
    `wait`, `interrupt`, `kill`, `rm`, `label`, `keep`, `attach`, `templates`, `events`, `schema`.
  - Rex is an allow-list: `ls`, `whoami`, `version`, `actions`, `events`, `capture`, `wait`, `send`, `send-key`,
    `run`, `split`, `window ls|list|inspect|new`, `block ls|list|inspect|types|new|send|send-key|capture|stream|rename|close`,
    `help`, `completion`. Everything else is refused: `api` and `do` (raw methods, Lua), `server`, `skill`, `config`,
    `hosts`, `login-server`, `open`, `forward`, `kill`, `new`, the session and layout verbs, and `--server` (another
    Rex server). Rex subcommands added by a later release are refused until they are listed here.
  - `VAR=` prefixes: none on `rex`; on `hc` only the usual harmless names and `HC_SESSION=`.
- **Test**: `python3 templates/agent-guard/agent_guard.py --selftest` (samples without `generate.py`);
  `generate.py --check` runs the full set of guard checks against the repo script with a temp policy, plus
  the selftest, a missing-policy check, the `hc run` samples and the explain-flag matrix.
- **Install** (`regen-agent-host.sh`, owner, sudo): `agent_guard.py` to `/usr/local/lib/agent-guard/`,
  `policy.json` to `/etc/agent-guard/policy.json` (root-owned, 0644; edit the repo file and re-run, or edit
  the installed one with sudo), and the omp extension to `~/.omp/agent/extensions/agent-guard.ts`. The
  opencode plugin is stowed (`make restow`) and needs the installed guard: install first, because the plugin
  fails closed and blocks every opencode bash call while the script is missing.
- **opencode**: the V2 `ctx.tool.hook("execute.before")` handler on `bash`/`shell` runs wherever opencode
  executes tools (the shared server or a `--standalone` private server) and reads only server-side values
  (the tool args, its `directory`); a denied call throws the guard's reason. (The V1 `tool.execute.before`
  name is not used; opencode 2.6.7 exposes the V2 hook API.) Fails closed (missing script, spawn error,
  timeout, other exit code).
- **omp** (19.1.0): the `tool_call` extension event supports `{block: true, reason}`; omp also blocks when a
  handler throws or times out (30 s). Gaps: omp's non-bash tools (python and similar) are not checked, and
  `~/.omp` is user-writable, so a process running as that user can remove the extension (omp has no managed
  extension path). Guard text under `--neutral` mentions "agent host"; it is the same wording Claude gets.

**Trade-offs (one line each; the owner decides):**
- `git *` and `git-in *` outside the sandbox: commit hooks and push credentials work, but repo hooks run unsandboxed.
  Claude's built-in Bash protection covers the current project's `.git/hooks`. Tracked hook
  definitions (`.pre-commit-config.yaml` local hooks, `.husky/`) do not.
- `.git/config` writable by git (branch tracking works) instead of `branch.autoSetupMerge=false`;
  `hooksPath`/`alias`/`sshCommand`/`credential.helper`-style keys are refused by the guard on the command
  line (`-c`, `git config`) and when present in the repo's local config. Explicitly granting a
  sibling repo for Bash writes on Linux can also expose its local config to writes.
- `core.hooksPath` allowlist (policy key `hooks_paths`, `AGENT_HOST_HOOKS_PATHS` in `generate.py`): a listed repo and its worktrees may keep its exact
  repo-local value (husky's `.husky/_`), so its hooks (lint-staged from `node_modules`) run unsandboxed on
  commit; `core.hooksPath=/dev/null` (hooks off, e.g. `git-in . -c core.hooksPath=/dev/null commit`) is
  allowed everywhere.
- `pre-commit *` outside the sandbox: hook installs and GitHub fetches work; hook code runs unsandboxed.
- `coderabbit review *` outside the sandbox: the sandbox proxy closes its WebSocket and `~/.coderabbit` is
  read-only there. The guard refuses arguments that resolve into a secret store (`-c <file>` uploads the
  file); `--api-key` is denied in every profile. `--use-credits` is denied too, except for Claude on the
  agent host through the policy key `coderabbit_credits_until` (now `""`: the promo credits expired 2026-11-01, so the guard refuses it).
- Worktree cleanup: `git worktree add/remove/move/prune` must be a command of its own (inside the sandbox
  `~/.herdr/worktrees` and `.git/worktrees` are read-only); `--force`/`-f` removal is refused, for git and
  `herdr worktree remove`, since it discards uncommitted work. Pane, tab and workspace close are allowed.
- `herdr *` outside the sandbox, unchecked: visible panes work, but `herdr pane run` starts any command
  unsandboxed, so herdr is a full sandbox escape for a determined agent.
- `hc *` and `rex *` outside the sandbox (the owner's decision, 2026-12-31: default `hc`, no broker): visible
  child terminals and blocks work, but `hc run`, `hc exec`, `rex run` and `rex split` start commands outside every
  sandbox, and `hc send` or `rex send` type into any terminal, the owner's shells included. The guard checks
  what they start (above); it cannot stop a program that reads a secret store through code of its own. Run each
  `hc` or `rex` command on its own; the guard rejects chains and redirects that would run sandboxed and fail.
  The sandbox itself does not confine these commands: `pi-agent-host.json` grants the Herdr Core and Rex sockets
  so they work from inside nono too.
- `opencode *` and `omp *` outside the sandbox (sandboxed, opencode cannot write its log or reach its
  service on localhost; omp cannot write `~/.omp` or reach its model APIs; verified 2026-10-31): Claude can
  start, message and read workers. Same escape as herdr: a worker is a full agent under its own harness's
  rules (`/etc/opencode`, omp's config), and `opencode api` can run shell commands on the service. Denied:
  credential reads and exports (`opencode auth`, `opencode api *credential*`, heap dumps, `omp auth*`),
  `omp clip` (public upload), `omp collab`, and stopping, restarting or reconfiguring the shared opencode
  service. The guard refuses attachments (`--file F`, `@F`, `file://` URIs, also inside an API request body
  such as `-d '{"files":[{"uri":"file://..."}]}'`) that resolve into a secret store: opencode reads
  attachments before any permission check (verified 2026-10-31).
- Not `allowAllUnixSockets` for herdr: on Linux it is all-or-nothing (`allowUnixSockets` is macOS only)
  and would also open the docker socket (root-equivalent), the dbus session bus and the gpg/ssh agents.
- `doppler run --only-secrets X -- <cmd>` runs `<cmd>` outside the sandbox (any program); the guard
  only refuses env printers and inline `-c`/`-e` code there.
- Plain push to `main` is not blocked by a rule (only force/lease to main): GitHub branch protection
  on `main` (PR required, no force push, no deletion) is the real control. Keep it on.
- docker is root-equivalent (the `ai` user is in the `docker` group: `docker run -v ~:/h` would read every
  secret store), so beyond reads Claude on the agent host gets only guarded forms
  (`AGENT_HOST_DOCKER_GUARDED`, `check_docker`): `run` without `--privileged`, `--cap-add`, `--device`,
  host namespaces, `--security-opt`, `--volumes-from`, `-e NAME` host env copies or volume options, with
  bind mounts only inside the current repo or worktree and never a directory holding `.git` (a container
  could plant a hook); `create` with the same checks; `exec` without `--privileged` or `-e NAME`;
  `cp` with the host side inside the repo (a write never into `.git`); `volume create` without
  `--opt`/`--driver`; `build`/`buildx build` without `--secret`, `--ssh`, `--allow` or host outputs;
  `buildx bake` only when its definition files and `--set` name no secrets, ssh, outputs, contexts or
  entitlements; explicit `rm`/`rmi`/`image rm`/`volume rm`/`stop`/`kill`; `builder prune` and
  `buildx prune` are the only prunes (system, image, container, volume and network prune stay denied).
  A bind-mounted repo or a build context still exposes its `.env` to the container, and `exec` into a
  container someone else started gets that container's powers. opencode and omp keep docker read-only.
- Threat model is accident, not a determined process: anything that runs outside the sandbox (above)
  can read the stores if an agent deliberately writes code to do it.

**What no rule can stop:** a script the agent writes can still delete files inside its writable
workspace, other granted directories and `/tmp`. GitHub branch protection only covers pushed work.

**Install on the Pi** only with `bash regen-agent-host.sh`, run by you (it uses sudo). It runs
`git pull --rebase --autostash` on the dotfiles (skipped with `--no-sync`), then `--check` (about ten minutes; it
stops if either fails), then:
- Claude: `/etc/claude-code/managed-settings.json` (root-owned managed settings, every project),
  generated with `--os linux --agent-host` and the existing project MCP approvals from the manifest.
  The shared MCPHub connections are user-scoped and installed by `python3 scripts/agents-sync.py mcp`.
  Regeneration leaves those user-scoped connections alone. Claude under nono
  (`agent-launch claude`) reads `/etc/claude-code/nono/managed-settings.json`, the same file with Claude's own
  sandbox off.
- opencode: `/etc/opencode/opencode.json` (root-owned managed config, highest priority).
- Guard: `/usr/local/lib/agent-guard/agent_guard.py` and `/etc/agent-guard/policy.json` (root-owned; see
  "The agent guard"), installed before the managed settings that call them; the omp extensions go to
  `~/.omp/agent/extensions/agent-guard.ts` and `~/.omp/agent/extensions/mux-route.ts`.
- Root-owned helper programs: `/usr/local/bin/git-in`, `/usr/local/bin/agent-clean` and
  `/usr/local/bin/agent-delegate` (the admission queue; a stowed `~/.local/bin/agent-delegate` link is removed so
  it cannot shadow the root-owned copy). `agent-delegate.service` (stowed from
  `herdr/.config/systemd/user/`) is reloaded, enabled and restarted; `make linux` and `make restow-linux` do the same
  through the `agent-delegate-service` target.
- omp: `~/.omp/agent/config.yml`, merged: `bash`, `secrets` and `tools.approvalMode` are replaced,
  your other settings kept. omp has no managed config, so this file stays user-writable.

**Dry run.** `bash regen-agent-host.sh DIR` writes `managed-settings.json`, `managed-settings.nono.json`,
`opencode.json` and `config.yml` into DIR and nothing else: no `git pull`, no sudo, nothing installed, nothing
written outside DIR (the omp merge still reads your `~/.omp/agent/config.yml`, so run it with another `HOME` for a
result independent of this machine's omp settings). A second run into another directory writes the same bytes.

Then restart the agent sessions. Live test from a new Claude session on the Pi (inside Herdr Core):
`hc ls`, `hc run --bg --name smoke -- sh -c 'echo ok'`, `hc read --lines 5 smoke`, `hc rm smoke`,
`rex run -c "$PWD" --label smoke --keep-open --json -- sh -c 'echo ok'` (then `rex block ls --json`),
`agent-delegate resources`, `git-in ~/REPOS/<other> push --dry-run origin <branch>`,
`doppler secrets --only-names`, and three denials: `cat ~/.doppler/.doppler.yaml`,
`git push --force origin <branch>`, `hc file read ~/.aws/credentials`.

## Two-stage owner runbook: from the broker to direct `hc` and `rex`

The canonical, complete version is `docs/runbooks/cross-agent-routing.md`; this is the short form for the
permission files. Both stages are run by the owner on agents-pi. Agents run neither: stage 1 needs sudo and
restarts services, stage 2 deletes system files.

**Stage 1: install the direct policy and verify it.**
1. `cd ~/dotfiles && git status --short` (expect only changes you know about), then
   `bash templates/agent-permissions/regen-agent-host.sh` (it pulls, runs `--check`, then installs).
2. `agent-mux` prints `herdr-app` in a Herdr Core terminal; `agent-route rules` prints the Herdr Core rules.
3. From a new `claude` session in a Herdr Core terminal: `hc run --bg --name smoke -- sh -c 'echo ok'` then
   `hc read --lines 5 smoke`; `rex run -c "$PWD" --label smoke --keep-open --json -- sh -c 'echo ok'` (the block
   id is in `.block_ids[0]`); `hc exec --on agents-box --timeout 5 -- true`; `hc file read /etc/hosts`;
   `systemctl --user status agent-delegate.service` is `active (running)` and `agent-delegate resources`
   prints the agents-box load; `which agent-delegate` is `/usr/local/bin/agent-delegate`.
4. The denials: `hc connect`, `hc server stop`, `hc update`, `hc file read ~/.aws/credentials`,
   `rex api list`, `rex server stop`, `cat ~/.doppler/.doppler.yaml`.
5. From an `agent-launch claude` session (nono): the same `hc ls` works (the socket grant in
   `pi-agent-host.json`), and `/kimi-advisor` is refused with the visible launcher text while the host is managed.
6. If anything fails, roll back before stage 2. Do not reset the working checkout: make a clean worktree of the
   previous revision (`git -C ~/dotfiles worktree add ~/dotfiles-rollback <previous revision>`), run
   `bash templates/agent-permissions/regen-agent-host.sh --no-sync` from there to reinstall the previous policy,
   then `git -C ~/dotfiles worktree remove ~/dotfiles-rollback`; or `git -C ~/dotfiles revert` the change on a
   branch and run the script from that branch. The legacy broker is untouched at this point, so the old `agent-hc`
   path still works for sessions started before the switch.

**Stage 2: remove the legacy broker files (only after stage 1 is verified).** Inspect first, remove one file at a
time, never recursively:
1. `ls -la /etc/agent-broker /usr/local/lib/agent-broker /usr/local/bin/agent-hc /usr/local/bin/agent-delegate
   ~/.config/systemd/user/agent-broker.service` and `systemctl --user status agent-broker.service` to see what is
   installed. Anything not listed here is not from the broker: leave it.
2. Stop and disable the service: `systemctl --user disable --now agent-broker.service`, then
   `systemctl --user reset-failed agent-broker.service 2>/dev/null; systemctl --user daemon-reload`.
3. Remove the files with exact, non-recursive commands:
   `rm -f ~/.config/systemd/user/agent-broker.service`,
   `sudo rm -f /etc/systemd/user/agent-broker.service`,
   `sudo rm -f /etc/agent-broker/agent-job.json`, `sudo rmdir /etc/agent-broker`,
   `sudo rm -f /usr/local/lib/agent-broker/agent-brokerd /usr/local/lib/agent-broker/agent-delegate`,
   `sudo rmdir /usr/local/lib/agent-broker`,
   `sudo rm -f /usr/local/bin/agent-hc`.
   `/etc/agent-broker/approved.json` (the broker's approved-command list, if the inspection in step 1 shows it):
   `sudo rm -f /etc/agent-broker/approved.json` before the `rmdir`; `rmdir` fails, and tells you, if the directory
   still holds something you did not inspect.
   `/usr/local/bin/agent-delegate` is no longer a broker file: stage 1 replaced it with the real queue program, keep it.
   `/run/user/$UID/agent-broker.sock` (if present) is a socket: `rm -f` it after the service is stopped.
4. `systemctl --user daemon-reload` (the unit file is gone), then `systemctl --user status agent-broker.service`
   reports `could not be found`; `command -v agent-hc` prints nothing.
5. Rollback of stage 2: the broker has no configuration worth keeping (`approved.json` is reproduced by the previous
   revision's `regen-agent-host.sh` if it was never hand-edited; check `git -C ~/dotfiles log -p -3 -- templates/agent-permissions/bin/agent-brokerd`
   and keep a copy of a hand-edited list first), so rollback is a clean worktree of the previous revision of the
   dotfiles (`git -C ~/dotfiles log --oneline -5 templates/agent-permissions`), whose `regen-agent-host.sh`
   reinstalls every file listed above; the old policy files under `/etc/agent-guard` and `/etc/claude-code` are
   replaced by stage 1, so run the full stage 1 of that revision from the worktree after a rollback.

## Starting agents with the Doppler environment (every session, pane and worktree)

Start every agent through `agent-env`, which injects the LLM gateway keys and `MCPHUB_DEFAULT_KEY`
from `harness/dev_maghub` into the process environment. Doppler can keep an [encrypted fallback
snapshot](https://docs.doppler.com/docs/automatic-fallbacks) on disk.

    agent-env --gateway claude --agent implementer   # Magpie gateway (cc); omit --gateway for Anthropic-direct

On Linux the zsh aliases do this for `claude`, `cc`, `opencode`, `oc` (`opencode --auto`), `omp`
(`--approval-mode=yolo`) and `codex`, and the `hc` / `rex` wrappers do it for non-interactive launches;
see `zsh/.config/zsh/aliases.zsh` and `docs/doppler-agent-env.md`.

The project pin is not optional. A bare `doppler run` resolves the closest directory scope, so in a repo
with its own `doppler setup` it injects that project instead: `~/REPOS/aws-platform` resolves
`agents-pi/aws-platform`, which hands the agent `ARGOCD_ADMIN_PASSWORD`, `GRAFANA_ADMIN_PASSWORD` and
friends. A service token can also override the project and config flags. `agent-env` checks the
scope returned by Doppler before starting the agent and refuses missing or mismatched metadata.
There is no per-launch allow-list, so anything added to `harness/dev_maghub` reaches every agent:
keep it to keys every agent may hold.

**GitHub access is no longer `GH_TOKEN`.** Agents use the `github` tools served by mcphub (the
`mcphub-dev` MCP group, authenticated with `MCPHUB_DEFAULT_KEY`). The MCP sync configures it alongside `mcphub-web`. See
`docs/doppler-agent-env.md` for the rollout state. The `gh` CLI wrapper and `git-credential-doppler` still
fetch `GH_TOKEN` from `harness/dev` on their own, independently of the agent environment.

**Agents starting other agents** (new herdr panes, worktrees, delegated sessions): spell out the full
command, because aliases exist only in interactive zsh and a pane's environment is not the parent agent's:

    herdr pane run <pane-id> 'cd ~/REPOS/<repo> && agent-env --gateway claude --agent implementer'
    herdr pane run <pane-id> 'cd ~/REPOS/<repo> && agent-env opencode --auto'
    herdr pane run <pane-id> 'cd ~/REPOS/<repo> && agent-env omp --approval-mode=yolo'

- `agent-env` lives in `~/.local/bin`, which is on PATH in every shell here. It needs Doppler auth on the
  host it runs on, so a command sent to another machine needs it there too.
- Create a worktree with `git worktree add ../<repo>-<branch> -b <branch>` from a terminal with access
  to the destination. Start Claude in the new worktree to edit it on Linux. Sandboxed Bash in the
  original session cannot write there by default.
- Nothing else is needed per session: Claude reads `/etc/claude-code/managed-settings.json`, opencode
  `/etc/opencode/opencode.json` and omp `~/.omp/agent/config.yml` in every directory, so a pane in any repo
  or worktree, and every subagent, gets the same policy.

**What the environment exposes.** Everything that runs in the session can read the injected secrets:
sandboxed commands, scripts the agent writes, subagents. `env`/`printenv` are denied by rule, but that is
accident protection, not a barrier. Keep that config limited to keys an agent may hold (LLM gateway keys,
the mcphub key); never put a personal access token in `harness/dev_maghub`. The guard's checks on chains,
pipes and `<` `>` backticks in git/gh commands are unchanged.

## Which rules file each agent reads

The shared rules live in `agents/.agents/AGENTS.md` (secret detail in the `secret-hygiene` skill);
every path below resolves to it (verified 2026-10-06 on the Pi):

| Agent | Reads | Resolves to |
|---|---|---|
| Claude Code | `~/.claude/CLAUDE.md` | symlink to `agents/.agents/AGENTS.md` |
| omp | `~/.claude/CLAUDE.md`, `~/.agents/AGENTS.md`, `~/.omp/agent/RULES.md` (absent), project `AGENTS.md`/`CLAUDE.md` | both user files are the same file |
| opencode | `~/.config/opencode/AGENTS.md` | symlink to `agents/.agents/AGENTS.md` |
| Codex | `~/.codex/AGENTS.md` | symlink to `agents/.agents/AGENTS.md` |

## SSO login: `--no-browser` only

A plain `aws sso login` opens the default browser, which may be signed in as the admin account.
So only `aws sso login ... --no-browser` is allowed (it prints a URL and a code that you open in a
private window). Three layers, because rules cannot express "deny unless the flag is present":
- Exact-match denies for the regular forms (`aws sso login`, `... --sso-session seeds-agent`,
  `... --profile agent-readonly`). They never match a `--no-browser` command. All three agents.
- Allow `aws sso login *--no-browser*`. The admin denies still beat it, so `--no-browser` cannot
  be used with `seeds-admin` or `platform-admin`.
- **Claude only:** a `PreToolUse` hook catches any other regular form and tells the agent to
  re-run with `--no-browser` and hand you the URL and code. opencode and omp just get the denial.
  The hook needs `python3`. If it ever fails, the exact denies still apply and other forms prompt.

Not verified: how the Bash tool shows the URL while the command waits for you to authorise. If
you cannot see it, ask the agent to run the login in the background and read its output.

## Admin AWS profile

Commands naming a profile or sso-session containing `admin`, `Admin` or `ADMIN` are denied:
`--profile`, `--sso-session`, `AWS_PROFILE=`, also inside `doppler run -- ...`
(`ADMIN_AWS_PROFILES` in `generate.py`; add your exact names once they exist). This is name
matching, not isolation. The real separation is separate SSO sessions and permission sets.
Reading `~/.aws/sso/**` and `~/.aws/cli/cache/**` is denied for the file tools and shell commands.

## Linux (Fedora in VMware Fusion)

Only the Claude file differs per OS (secret paths, temp dirs); command rules are shared and the
opencode and omp files cover both OSes. The Linux file adds: Firefox/Chrome/Chromium/Brave
profiles (native, snap, flatpak), keyrings and KWallet, password stores, Thunderbird/Signal/
Telegram, `/etc/shadow`, `/etc/sudoers*`, SSH host keys, saved WiFi/VPN passwords
(`/etc/NetworkManager/system-connections`), WireGuard, kubeadm paths, `/proc/*/environ`,
`/proc/*/cmdline`, and `/mnt/hgfs` (VMware shared folders = the Mac's files).
The `/proc` paths are blocked by a `PreToolUse` hook (file tools) and command denies, not by
Read/Edit rules: Claude folds those into the sandbox read-deny and bubblewrap then fails to start
(`Can't mkdir parents for /proc/<pid>/mem`, verified on the Pi 2026-10-05).

Fedora-specific rule coverage:
- `podman` gets every `docker` rule; `k3s kubectl` gets every `kubectl` rule (otherwise they bypass them).
- `su`, `doas`, `pkexec`, `run0`, `visudo`, `setenforce` are denied like `sudo`.
- Credential stores: `keyctl read`, `systemd-creds decrypt`, `secret-tool`, Secret Service over D-Bus
  (`gdbus`/`busctl`), `nmcli --show-secrets`, `wg showconf`, `podman secret inspect --showsecret`.
- `journalctl`, `firewall-cmd`, `semanage`, `setsebool`, `restorecon` prompt.

Setup in the VM, in this order (run `bash linux-preflight.sh` to check every item):
1. `sudo dnf install bubblewrap socat`. Claude's sandbox needs them. The Linux file sets
   `sandbox.failIfUnavailable: true`, so a missing dependency stops Claude with an error
   instead of silently running commands unsandboxed (the default).
2. Fusion VM settings: turn off Shared Folders and copy/paste and drag-and-drop (Isolation).
3. SSH in without agent forwarding (`ssh -a`, or `ForwardAgent no`).
4. Run agents as a normal user with no sudo. Keep SELinux enforcing.
5. Only the `AgentReadOnly` SSO session lives in the VM; keep admin credentials on the Mac.

**If the sandbox will not start on Fedora** (the preflight tells you why), do not stay stuck:
re-run the install with `--no-sandbox --force`. The permission rules, secret denies and the SSO login
hook all stay; only the OS-level write boundary for shell commands goes (Write/Edit tools still
prompt outside the project). Fix the sandbox later and re-run without the flag.

Verified vs not: the command and path rules for Linux are tested offline (`--check`, ~780
checks). On the Pi (Raspberry Pi OS, Claude Code 2.1.289) the bubblewrap sandbox starts with the
agent-host config and enforces the write boundary (verified live 2026-10-05). **Not tested on
Fedora**: do the first live run in the VM with the check list in the preflight script and a few
canary reads.

## Known gaps (do not rely on these files for more than they do)

- **omp** has no per-path rules and no write boundary: it only gets command rules, and its
  default (`yolo`) prompts for nothing, so the file sets `approvalMode: write`. For a hard
  boundary run omp as a separate user, in a VM, or on the Pi.
- Command matching is not a sandbox. `python -c`, scripts and any program that opens a file
  itself bypass it (interpreters are set to prompt, not blocked). `doppler run` must stay
  allowed, so a child process can always see injected secrets.
- `.env.example` and its backup `.env.example.bak` (agents copy it before editing): readable and
  editable with the file tools in all three (`.env.example` verified live in Claude; also `.env.Example`). Claude's matcher has no negated character classes and is
  case-insensitive, so the carve-out is spelled as ranges that leave out both cases of each
  letter of `example`. Shell commands that mention it (`cat .env.example`) are still blocked
  because shell patterns cannot carve out, except for Claude on the agent host: there the guard
  replaces the `*.env.*` rule and allows exactly `.env.example` and `.env.example.bak`
  (`git add .env.example`, `cp .env.example .env.example.bak`), while any
  other `.env.<x>`, a quote or glob that spells one, and `.env` itself stay denied.
- Claude applies settings changes one step late: after editing the settings file, the next
  tool call can still run under the old rules.
- `ssh -i key.pem` and `rm -rf .terraform` are blocked; run them yourself.
- Claude does not look inside `doppler run -- <cmd>`, so every AWS/Terraform/Ansible/kubectl/
  helm rule has a `doppler run * -- <cmd>` twin.

## Is this a standard you can template from?

There is no cross-agent standard for permissions (`AGENTS.md` standardises instructions, not
permissions), so each agent needs its own file. This bundle is the closest thing: one policy,
one generator, three formats, two named profiles, and a test (`--check`) that reads the written
files back. As a template it is sound; what it does not do yet:

- **Per-project differences** (extra allowed domains, a project-specific deny): use
  `--extra-claude-deny` or a small project-level settings file layered over a global install.
  There is no per-project config file for the generator itself.
- **Per-machine paths**: `LOCAL_SKILL_DIRS` is machine-specific.
- **No `init` command** that drops all three files into a project in one step; copy per the table.

## Regenerate and test

    python3 generate.py              # git pull --rebase, then writes standard/ and strict/
    python3 generate.py --check      # reads the files back, tests commands and paths
