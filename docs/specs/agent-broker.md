# Agent broker: Herdr without an exit from the sandbox

Status: approved and built (2026-12-03). Builds on agent-delegate (#44, #45, #51).

Owner decisions: agents keep full Docker access, nono sessions included (the Docker socket stays granted, so
`docker` works as a plain command; Docker access is root-equivalent on this machine, accepted by the owner); agents-box stays unsandboxed (a worker node; its kernel has no Landlock, so nono
cannot run there).

## Why

Agents on agents-pi run inside a sandbox (Claude's bwrap, or nono under `agent-launch`). Herdr Core (`hc`) is the
way out of it:

- `hc *` is a Claude `excludedCommands` entry, and every `agent-launch` session is granted the Core socket
  (`zsh/.config/nono/profiles/pi-agent-host.json`). Whoever reaches the socket can `hc run` any program outside
  every sandbox, on this Pi or on agents-box, `hc send` keystrokes into any terminal (the owner's shells
  included), and `hc kill` anything.
- The guard (`agent_guard.py`) reads command text, so a script file, an interpreter or an unlisted tool walks past
  it. The sandbox protects against mistakes, not against a misled or prompt-injected agent.
- Herdr Core has no per-caller permissions (`hc --help`, `hc run --help`): the limit has to sit in front of it.

Found while designing this, and fixed by the same change: `pi-agent-host.json` also grants `/run/docker.sock` to
every `agent-launch` session. Docker access is root on this Pi (`docker run -v /:/host`), so that grant is a
bigger exit than `hc`.

## Goals

1. No agent can run an arbitrary program outside a sandbox through Herdr. (Docker stays fully available by owner
   decision, so it remains a root-equivalent path; agents-box is unsandboxed by design.)
2. Agents keep their everyday workflow: run test suites, builds and dev servers as visible children; start other
   agents; read, wait on, message and stop their own children; check agents-box resources.
3. The few jobs that need the outside today (`coderabbit review`, `gh run watch`, `doppler run` around one of
   them) keep working, through an owner-approved list (gh, coderabbit, doppler, docker, modal; modal added by owner decision 2026-12-04).
4. Agents cannot touch terminals they did not start: not the owner's shells, not another session's workers.

## Non-goals

- opencode's shared server, whose tools run outside nono by design (a known, separate limitation).
- The legacy Herdr TUI (`herdr *`): not used on agents-pi. It keeps its exclusion until it is removed or brokered
  the same way.
- Replacing nono or Claude's sandbox, or the guard's role for direct commands (`git`, `gh`, `git-in`).

## Anti-goals (a failure even if it works)

- Agents stall on routine work: tests, servers or delegation now need the owner.
- Silent breakage: a refused request must say what to do instead, like the routing hook does.
- A new trusted component an agent can edit or steer (repo-writable code, `VAR=` prefixes, caller-chosen
  identity).

## Approaches considered

| | Approach | Verdict |
|---|---|---|
| **A** | **Broker daemon + root-owned client.** A user service holds the Core socket and does a fixed set of operations; agents get only the broker's socket (nono) or the root-owned client as an excluded command (Claude) | **Chosen.** Covers both sandboxes, one policy in one place |
| B | Root-owned wrapper only, like `agent-delegate` today | Works for Claude (excluded commands run outside), but nono cannot exclude a command: a nono session would still need the Core socket. Leaves the bigger half open |
| C | Wait for per-terminal permissions in Herdr Core | Not offered today; no date. Can replace the broker later if it lands |

For jobs that must run outside, three policies were weighed: an owner-approved list (chosen), sandbox everything
and inject credentials per job (strongest, but much more to build and some tools may never work), or owner
approval per job (unattended agents would stall). The list can shrink over time as tools are moved inside.

## Design

### Pieces

- **`agent-brokerd`**: a systemd user service on agents-pi, outside every sandbox. Listens on
  `$XDG_RUNTIME_DIR/agent-broker.sock` (mode 0600). The only thing that talks to the Core socket on agents'
  behalf. Python, standard library only, run with `python3 -I`, installed root-owned by `regen-agent-host.sh`
  (like `git-in`, `agent-clean`, `agent-delegate`).
- **`agent-hc`**: the client agents use. Root-owned, installed the same way. Sends one JSON request, prints the
  reply. In Claude it is an `excludedCommands` entry (no `VAR=` prefix allowed, as for `agent-delegate`); in nono
  it runs inside the sandbox and reaches the broker through a `unix_socket` grant for the broker socket only.
- **`agent-delegate`** becomes a thin front for `agent-hc delegate`; its placement rules move into the broker.

### Who is asking

The broker never trusts a terminal id the caller sends. It reads the caller's pid with `SO_PEERCRED`, walks
`/proc/<pid>` parents up to a pid that is the root pid of a Core terminal (from `hc ls --json` / `hc get`), and
that terminal is the caller. No match: refused. Every terminal the broker starts records its owner, and
"own children" means terminals the broker started for that caller (and their descendants).

### Operations (the whole list)

| Operation | Does | Limits |
|---|---|---|
| `job <name> -- <cmd>` | `hc run --bg --parent <caller>` the command **inside a job sandbox** (nono, job profile below) | cwd must be in the caller's workspace roots (`~/REPOS`, `~/.herdr/worktrees`, `~/notes`, worktrees) |
| `approved <name> -- <cmd>` | Runs an owner-approved command **outside** the sandbox | Must match `/etc/agent-broker/approved.json` (root-owned); the guard's argument and secret checks also run |
| `agent ...` | Starts a worker via `agent-launch --subagent` (Pi) with the queue/placement logic of `agent-delegate` | Box placement only once box workers are sandboxed (see Constraints) |
| `resources` | agents-box CPU/RAM/cores | read-only |
| `read`, `wait`, `get`, `send`, `keys`, `interrupt`, `kill`, `rm` | The `hc` verb on one terminal | Exactly one terminal, the caller's own child (`read`/`wait`/`get` also itself). `send` also reaches an ancestor, so a worker can report to its parent, but only while an agent (not an interactive shell) is in front of it: no typing into the owner's shells |
| `ls` | Live terminals | Filtered to the caller's own children |

**Job sandbox profile** (nono profile `agent-job`, generated from `agent-base` and installed root-owned): write
only the job's folder plus the build caches already granted to agents, no secret paths, local listen allowed (dev
servers), no unix sockets. Network is open, as it was for `hc run` jobs (an allowlist would be its own project).
Around nono, a bwrap layer like agent-launch's: the repo's git hooks and config (and core.hooksPath, worktree
config) read-only, agent config (`.claude`, `.mcp.json`, `opencode.json`, `.omp`, `.envrc`) read-only, dotenv
files masked. Jobs refuse to start while `~/.config/nono/profiles/default.json` exists (it would replace nono's
built-in `default` that the job profile extends). nono cannot sandbox `~/dotfiles` itself (a protected file lives
inside it); jobs for that repo run in a worktree.

**Approved list**: `docker`, `coderabbit`, `gh`, `doppler`, each run from its installed path (`APPROVED` in
`agent-brokerd`, root-owned once installed), never a same-named file of the caller's. `doppler run` only around
another approved program, so an injected secret never reaches the caller's own script. Every command is then checked by the agent guard exactly as an
outside-the-sandbox command (`check_command(..., outside=True)`): Docker's run/build/cp/exec checks (no
privileged, host-namespace or capability flags, no host mounts outside the repo or into .git), the secret-path
and secret-printing checks, and each tool's own rules. Adding a program is an owner edit plus `regen-agent-host.sh`.

### What goes away (the actual fix)

- `hc *` and `herdr *` stop being Claude `excludedCommands` (herdr: see Non-goals); `hc` drops from the
  opencode/omp allow lists. `agent-hc *` takes its place.
- `pi-agent-host.json` drops the Core socket grant and gains the broker socket (Docker's socket stays: owner decision).
- The routing hook, AGENTS.md, the herdr-app and pi-box-delegation skills and the redirect messages say
  `agent-hc job|agent|read|wait ...` instead of `hc run`.
- Docker: available to agents only through the approved list (read-only forms the guard already allows), or not
  at all.

### Rollout

1. Broker, client, job profile, the guard refusing plain `hc` (policy `hc_broker`), the Claude/opencode/omp lists,
   and the routing/skills wording, all keyed on `/usr/local/bin/agent-hc` existing (machines without the broker
   keep plain `hc`). Installed by `regen-agent-host.sh`.
2. After the install is verified live: drop the Core and Docker sockets from `pi-agent-host.json` (it is live
   from the checkout, so it cannot go first without stranding new `agent-launch` sessions).

## Constraints

- **agents-box is unsandboxed by decision**: no Landlock in its kernel, so no nono. Jobs (`--on agents-box`),
  `exec` and `file` there, and delegated box workers, run as they are; the broker only makes them the caller's
  children (through a local wrapper terminal, since Core cannot parent a remote terminal locally).
- Claude's Linux sandbox cannot allow a single unix socket, which is why the client is an excluded command there.
- The broker is security-critical: root-owned, `-I`, no repo copy on PATH, every refusal says why and what to do,
  and `generate.py --check` gains tests for each operation's limits.

## Left to the builder

- The exact JSON request/reply format and error codes.
- How the broker remembers owners across its own restarts (Core labels on the terminals it starts are the
  likely answer: `hc label <t> broker.owner=<caller>`).
- Whether `wait` blocks inside the broker or the client polls `hc wait` with a timeout.
- Packaging nono for agents-box (separate project; until then, Pi-only placement).

## Verification

- Self-test cases: each operation's allow and refuse paths; a spoofed terminal id; a request for someone else's
  terminal; `send` to the owner's shell; a job writing outside its repo or reading a secret path; an unapproved
  command via `approved`.
- Live, before step 3: a real agent session runs tests, a dev server, a review and a delegated worker through
  `agent-hc` only.
- After step 3, from an `agent-launch` session and a plain Claude session: `hc ls` fails, `docker ps` fails,
  `agent-hc job` works, `agent-hc send <owner shell>` is refused.
