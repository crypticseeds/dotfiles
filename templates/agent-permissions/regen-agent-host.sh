#!/usr/bin/env bash
# Regenerate and install the Pi's (agent host) permission policy for Claude, opencode and omp.
# Always use this script there: a plain generate.py run drops --agent-host.
# MCPHub user connections are managed separately by scripts/agents-sync.py.
# Run it yourself: it needs sudo, agents cannot.
#   bash regen-agent-host.sh [DIR]   default: install
#     Claude   -> /etc/claude-code/managed-settings.json   (root-owned, every project)
#     Claude under nono -> /etc/claude-code/nono/managed-settings.json (root-owned; agent-launch claude only)
#     opencode -> /etc/opencode/opencode.json              (root-owned managed config, every project)
#     omp      -> ~/.omp/agent/config.yml                  (merged: your other omp settings are kept)
#     git-in   -> /usr/local/bin/git-in                    (root-owned: git in another repo, see bin/git-in)
#     agent-clean -> /usr/local/bin/agent-clean            (root-owned: agents clean up, see bin/agent-clean)
#     agent-hc       -> /usr/local/bin/agent-hc and agent-delegate (root-owned: agents' only way to Herdr Core)
#     agent-brokerd, agent-delegate -> /usr/local/lib/agent-broker/ (root-owned, run as agent-broker.service)
#     agent-job.json -> /etc/agent-broker/ (the sandbox for agents' jobs)
#     guard    -> /usr/local/lib/agent-guard/agent_guard.py (root-owned: the Claude, opencode and omp command guard)
#     omp ext  -> ~/.omp/agent/extensions/agent-guard.ts   (user-owned: omp calls the installed guard before bash)
#     omp route-> ~/.omp/agent/extensions/mux-route.ts     (user-owned: omp multiplexer routing, needs ~/.local/bin/agent-route from `make restow`)
#     policy   -> /etc/agent-guard/policy.json             (root-owned, from ../agent-guard/policy.json; edit that file)
#   with DIR: write the three files into DIR instead, without sudo, for a dry run
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
dir="${1:-}"
step() { echo "regen-agent-host: [$1/4] $2"; }
# Mac and the Pi share the dotfiles repo: rebase onto upstream first, so the rules come from the
# latest commit. The generate.py calls below then skip their own pull.
step 1 "syncing ~/dotfiles with upstream"
if ! git -C "$here" pull -q --rebase --autostash; then
  echo "regen-agent-host: git pull --rebase failed in $here, nothing written" >&2
  exit 1
fi
export AGENT_PERMS_PULLED=1
step 2 "testing the policy (about 30 s)"
if ! python3 "$here/generate.py" --check; then
  echo "regen-agent-host: generate.py --check failed, nothing written" >&2
  exit 1
fi
tmp="$(mktemp -d)"
trap 'rm -f "$tmp"/*; rmdir "$tmp"' EXIT
step 3 "generating the Claude, opencode and omp configs"
# Keep approving the existing project-scoped MCPs while the hub migration is tested.
names="$(python3 -c '
import json, sys
for n, e in json.load(open(sys.argv[1]))["mcp"].items():
    if isinstance(e, dict) and e.get("project") is True:
        print(n)' "$here/../../agents/.agents/manifest.json")"
mcpjson=()
for name in $names; do mcpjson+=(--mcpjson-server "$name"); done
python3 "$here/generate.py" --claude-out "$tmp/claude.json" --claude-nono-out "$tmp/claude-nono.json" \
  --os linux --agent-host "${mcpjson[@]}" >/dev/null
omp_target="${dir:-$HOME/.omp/agent}/config.yml"
# omp has no managed config: merge the policy keys into the user's file, keeping everything else
python3 - "$here/agent-host/omp-config.yml" "$HOME/.omp/agent/config.yml" "$tmp/omp.yml" <<'PY'
import os, sys, yaml
policy_path, user_path, out_path = sys.argv[1:]
policy = yaml.safe_load(open(policy_path))
user = yaml.safe_load(open(user_path)) if os.path.exists(user_path) else {}
user = user or {}
for key in ("secrets", "bash"):
    user[key] = policy[key]
user.setdefault("tools", {})["approvalMode"] = policy["tools"]["approvalMode"]
header = "".join(l for l in open(policy_path) if l.startswith("#"))
open(out_path, "w").write(header + yaml.safe_dump(user, sort_keys=False))
PY
if [ -n "$dir" ]; then
  step 4 "writing to $dir"
  mkdir -p "$dir"
  cp "$tmp/claude.json" "$dir/managed-settings.json"
  cp "$tmp/claude-nono.json" "$dir/managed-settings.nono.json"
  cp "$here/agent-host/opencode.json" "$dir/opencode.json"
  cp "$tmp/omp.yml" "$omp_target"
  echo "regen-agent-host: done, wrote $dir/{managed-settings.json,managed-settings.nono.json,opencode.json,config.yml}"
else
  step 4 "installing (sudo may ask for your password)"
  # the guard first: the managed settings call it, and a missing guard blocks every Bash call
  sudo install -D -m 0644 -o root -g root "$here/../agent-guard/agent_guard.py" /usr/local/lib/agent-guard/agent_guard.py
  sudo install -D -m 0644 -o root -g root "$here/../agent-guard/policy.json" /etc/agent-guard/policy.json
  sudo install -D -m 0644 -o root -g root "$tmp/claude.json" /etc/claude-code/managed-settings.json
  # Claude under nono (agent-launch claude binds it over the file above): Claude's own sandbox off
  sudo install -D -m 0644 -o root -g root "$tmp/claude-nono.json" /etc/claude-code/nono/managed-settings.json
  sudo install -D -m 0644 -o root -g root "$here/agent-host/opencode.json" /etc/opencode/opencode.json
  sudo install -D -m 0755 -o root -g root "$here/bin/git-in" /usr/local/bin/git-in
  sudo install -D -m 0755 -o root -g root "$here/bin/agent-clean" /usr/local/bin/agent-clean
  # the broker (docs/specs/agent-broker.md): agents reach Herdr Core only through agent-hc. agent-delegate on PATH is
  # agent-hc too; the real one lives off PATH and only the broker runs it.
  sudo install -D -m 0755 -o root -g root "$here/bin/agent-brokerd" /usr/local/lib/agent-broker/agent-brokerd
  sudo install -D -m 0755 -o root -g root "$here/bin/agent-delegate" /usr/local/lib/agent-broker/agent-delegate
  sudo install -D -m 0755 -o root -g root "$here/bin/agent-hc" /usr/local/bin/agent-hc
  sudo install -D -m 0755 -o root -g root "$here/bin/agent-hc" /usr/local/bin/agent-delegate
  sudo install -D -m 0644 -o root -g root "$here/agent-job.json" /etc/agent-broker/agent-job.json
  sudo install -D -m 0644 -o root -g root "$here/agent-broker.service" /etc/systemd/user/agent-broker.service
  # the old stowed link would shadow the root-owned copy on PATH
  if [ -L "$HOME/.local/bin/agent-delegate" ]; then rm -f "$HOME/.local/bin/agent-delegate"; fi
  if [ "$(hostname -s)" = agents-pi ]; then
    systemctl --user daemon-reload && systemctl --user enable agent-delegate.service agent-broker.service &&
      systemctl --user restart agent-delegate.service agent-broker.service
  fi
  install -D -m 0600 "$tmp/omp.yml" "$omp_target"
  install -D -m 0644 "$here/../agent-guard/adapters/omp-agent-guard.ts" "$HOME/.omp/agent/extensions/agent-guard.ts"
  install -D -m 0644 "$here/../agent-guard/adapters/omp-mux-route.ts" "$HOME/.omp/agent/extensions/mux-route.ts"
  echo "regen-agent-host: done, installed Claude, opencode and omp policies, git-in, agent-clean, the agent broker and the guard with its policy (restart their sessions)"
fi
