#!/usr/bin/env python3
"""Generate secret-hygiene + write-boundary permission files for Claude Code, opencode and omp.

One policy, three output formats, two profiles, two operating systems:

  standard  generic AWS / Terraform / Ansible / Kubernetes work, any project.
            Read-only cloud and cluster calls are allowed.
  strict    nothing that touches live AWS or a live cluster is allowed without a
            prompt (the human runs those). Offline checks still run freely.

  macos / linux  only the Claude file differs (OS-specific secret paths, temp dirs,
            sandbox prerequisites). The command rules are OS-independent.

Both profiles also enforce a write boundary: agents may write inside the project
directory, in /tmp, and nowhere else unless you explicitly approve. Skill
directories are readable (and, in opencode, read-only).

Usage:
    python3 generate.py                          write standard/ and strict/ bundles
    python3 generate.py --claude-out PATH        also write one Claude settings file
                         [--profile standard|strict (default: standard)] [--os macos|linux (default: this host)]
                         [--extra-claude-deny RULE ...] [--no-sandbox]
    python3 generate.py --install PROJECT_DIR    drop the right files for this host into a project:
                         [--profile ...] [--os ...] [--no-sandbox] [--force]
                         .claude/settings.json, opencode.json, .omp/config.yml
                         (existing files are left alone unless --force)
    python3 generate.py --check                  verify the written files behave as intended

--no-sandbox is the fallback if the Linux sandbox will not start: the permission rules stay,
the OS-level write boundary for shell commands goes (Write/Edit tools still prompt outside
the project).

Pattern conventions used in the lists below:
    "terraform plan"   prefix: matches `terraform plan` and `terraform plan <anything>`
    "=env"             exact: matches only `env`
    "aws * delete-*"   already contains `*`, used as written

Decision order differs per agent, and the output files are arranged to match:
    Claude    deny beats ask beats allow (order irrelevant)
    opencode  last matching rule wins   -> allow, then ask, then deny
    omp       first matching rule wins  -> deny, then ask, then allow
Anything unmatched falls through to a prompt in all three.

How the write boundary is enforced, per agent:
    Claude    Write/Edit tools: default is to prompt outside the project; /tmp is allowed.
              Shell commands: the OS sandbox (permission rules cannot see `cp x ~/y`).
    opencode  `external_directory` (native): ask outside the project, allow /tmp and skills.
    omp       no equivalent setting found; see the header of omp-config.yml.
"""
import argparse
import contextlib
import io
import json
import os
import pathlib
import platform
import re
import shlex
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
PROFILES = ("standard", "strict")
OSES = ("macos", "linux")
HOST_OS = {"Darwin": "macos", "Linux": "linux"}.get(platform.system(), "linux")

# --------------------------------------------------------------------------
# File paths that must never be read or edited
# --------------------------------------------------------------------------

SECRET_PATHS_HOME = [  # both OSes
    "~/.ssh/id_*", "~/.ssh/*.pem", "~/.gnupg/**",
    "~/.aws/credentials", "~/.aws/sso/**", "~/.aws/cli/cache/**",
    "~/.config/gcloud/**", "~/.azure/**", "~/.kube/**",
    "~/.docker/config.json", "~/.npmrc", "~/.pypirc", "~/.netrc",
    "~/.git-credentials", "~/.config/gh/hosts.yml", "~/.doppler/**",
    "~/.config/magpie/**", "~/.config/agentgateway/secrets/**",
    "~/.modal.toml",  # the owner's Modal token; agents use their own token from env (see SANDBOX_EXCLUDED)
    "~/.claude/.credentials.json", "~/.codex/auth*",
    "~/.local/share/opencode/auth.json",
    "~/.zsh_history", "~/.bash_history",
]
SECRET_PATHS_HOME_MACOS = [
    "~/Library/Keychains/**", "~/Library/Messages/**", "~/Library/Mail/**",
    "~/Library/Passes/**", "~/Library/Cookies/**", "~/Library/Safari/**",
    "~/Library/Application Support/Google/Chrome/**",
    "~/Library/Application Support/BraveSoftware/**",
    "~/Library/Application Support/Firefox/**",
]
SECRET_PATHS_HOME_LINUX = [
    # keyrings and password managers
    "~/.local/share/keyrings/**", "~/.local/share/kwalletd/**", "~/.password-store/**",
    "~/.config/op/**", "~/.config/Bitwarden/**", "~/.pki/**", "~/.config/goa-1.0/**",
    # browsers (native, snap and flatpak) and mail / chat clients
    "~/.mozilla/**", "~/.config/google-chrome/**", "~/.config/chromium/**",
    "~/.config/BraveSoftware/**", "~/.config/microsoft-edge/**", "~/.var/app/**",
    "~/snap/*/common/.mozilla/**", "~/.thunderbird/**", "~/.config/Signal/**",
    "~/.local/share/TelegramDesktop/**",
    # shell and database histories
    "~/.local/share/fish/fish_history", "~/.python_history", "~/.psql_history",
    "~/.mysql_history",
]

# System paths, written as absolute paths (Claude spells these with a leading //).
SECRET_PATHS_ABS = [  # both OSes
    "/etc/rancher/**",                       # k3s.yaml (cluster-admin kubeconfig), config.yaml, registries.yaml
    "/var/lib/rancher/k3s/server/token",
    "/var/lib/rancher/k3s/server/node-token",
    "/var/lib/rancher/k3s/server/tls/**",
]
SECRET_PATHS_ABS_LINUX = [
    "/etc/shadow", "/etc/gshadow", "/etc/sudoers", "/etc/sudoers.d/**",
    "/etc/ssh/ssh_host_*", "/etc/pki/tls/private/**", "/etc/ssl/private/**",
    "/etc/NetworkManager/system-connections/**",    # saved WiFi / VPN passwords
    "/etc/wireguard/**", "/etc/kubernetes/admin.conf", "/etc/kubernetes/pki/**",
    "/var/lib/kubelet/**",
    "/mnt/hgfs/**",                          # VMware Fusion shared folders = the Mac's files
]
# Other processes' environment and memory. NOT a Claude Read/Edit deny: Claude folds those into the
# sandbox read-deny, and bubblewrap then fails to start (`Can't mkdir parents for /proc/<pid>/mem`,
# verified live on the Pi 2026-10-05) because the sandbox mounts its own /proc. Inside the sandbox
# only its own processes are visible anyway. Claude's file tools get PROC_READ_HOOK instead; shell
# commands that name these paths are denied by PATH_MENTIONS. opencode denies them as paths.
PROC_SECRET_PATHS = ["/proc/*/environ", "/proc/*/cmdline", "/proc/*/mem"]

SECRET_PATHS_ANY = [
    "**/.env", "**/.env.*",
    "**/*.pem", "**/*.key", "**/*.p12", "**/*.pfx", "**/*.jks",
    "**/*.keystore", "**/*.ppk", "**/*.kdbx", "**/id_rsa", "**/id_ed25519",
    "**/.netrc", "**/.doppler.yaml",
    # Terraform: state and plan files hold plaintext secrets
    "**/*.tfstate", "**/*.tfstate.*", "**/.terraform/**", "**/*.tfplan", "**/tfplan",
    # Ansible vault material
    "**/.vault_pass*", "**/*vault-pass*", "**/*.vault", "**/vault.yml", "**/vault.yaml",
    # Kubernetes
    "**/kubeconfig*", "**/*.kubeconfig",
]

# Claude cannot carve `.env.example` out of a `.env.*` deny (deny beats allow), so for
# Claude `**/.env.*` is replaced by patterns matching every `.env.<x>` EXCEPT exactly
# `.env.example`: "the name differs from `example` at character N" for each N, plus
# the proper prefixes of `example` and anything longer than it (`.env.example.bak`).
# opencode needs no such trick (last match wins), so it keeps the plain pattern.
#
# Claude's matcher has NO negated character class: `[!e]` and `[^e]` both behave as the plain
# set {!, e} or {^, e} (verified live: they matched `.env.example` and missed `.env.local`).
# So "any character except c" is spelled positively, as a set of ranges with c left out.
# Matching is also case-insensitive, so both cases of c are left out (so `.env.Example` passes).
ENV_PATTERN = "**/.env.*"
_NAME_CHARS = sorted(set("." + "0123456789" + "ABCDEFGHIJKLMNOPQRSTUVWXYZ" + "_" + "abcdefghijklmnopqrstuvwxyz"))


def _all_but(c):
    chars, out, i = [x for x in _NAME_CHARS if x.lower() != c.lower()], "", 0
    while i < len(chars):
        j = i
        while j + 1 < len(chars) and ord(chars[j + 1]) == ord(chars[j]) + 1:
            j += 1
        out += chars[i] if j - i < 2 else "%s-%s" % (chars[i], chars[j])  # ranges only for runs of 3+
        i = j + 1
    return out + "-"  # a trailing `-` is a literal hyphen


# Two names pass: `.env.example` and its backup `.env.example.bak` (agents copy it before editing).
_WORD = "example.bak"
_OK_LEN = {len("example"), len(_WORD)}
ENV_EXCEPT_EXAMPLE = (
    ["**/.env.%s[%s]*" % (_WORD[:i], _all_but(c)) for i, c in enumerate(_WORD)]
    + ["**/.env.%s?*" % _WORD]                                   # longer: .env.example.bak.old
    + ["**/.env.%s" % _WORD[:i] for i in range(1, len(_WORD)) if i not in _OK_LEN]  # other prefixes
)

# Any shell command that merely mentions one of these is blocked, so
# cat / grep / less / cp / base64 ... cannot be used to read them.
# (These are plain `*` globs, so `.env.example` is blocked here too: use the Read tool.)
PATH_MENTIONS = [
    "*.env", "*.env *", "*.env.*", "*.tfstate*", "*.tfplan*",
    "*.pem", "*.pem *", "*.key", "*.key *", "*.p12*", "*.pfx*", "*.jks*",
    "*.keystore*", "*.ppk*", "*id_rsa*", "*id_ed25519*",
    "*.aws/credentials*", "*.aws/sso*", "*.aws/cli/cache*", "*.ssh/id_*",
    "*.gnupg*", "*.kube/*", "* kubeconfig*", "*/kubeconfig*", "*.kubeconfig*", "*.netrc*",
    "*.git-credentials*", "*.config/gh/*", "*.config/gcloud*", "*.azure/*",
    "*.docker/config.json*", "*.npmrc*", "*.pypirc*", "*.doppler*", "*.modal.toml*", "*.vault_pass*",
    "*vault-pass*", "*Library/Keychains*", "*Library/Messages*", "*Library/Mail*",
    "*Library/Passes*", "*Library/Cookies*", "*Library/Safari*",
    "*chat.db*", "*Login Data*", "*key4.db*", "*logins.json*",
    "*zsh_history*", "*bash_history*", "*fish_history*", "*.psql_history*",
    "*.python_history*", "*.mysql_history*",
    "*.claude/.credentials*", "*.codex/auth.json*", "*opencode/auth.json*",
    "*/etc/rancher*", "*k3s.yaml*", "*k3s/server/tls*", "*k3s/server/*token*",
    # Linux
    "*.local/share/keyrings*", "*kwalletd*", "*.password-store*", "*.mozilla/*",
    "*.config/google-chrome*", "*.config/chromium*", "*.config/BraveSoftware*",
    "*.config/microsoft-edge*", "*.thunderbird*", "*.config/Signal*", "*TelegramDesktop*",
    "*.var/app/*", "*.pki/*", "*/etc/shadow*", "*/etc/gshadow*", "*/etc/sudoers*",
    "*/etc/ssh/ssh_host*", "*system-connections*", "*/etc/pki/tls/private*",
    "*/etc/ssl/private*", "*/etc/wireguard*", "*/etc/kubernetes/admin.conf*",
    "*/etc/kubernetes/pki*", "*/proc/*/environ*", "*/proc/*/cmdline*", "*/mnt/hgfs*",
]

# --------------------------------------------------------------------------
# Write boundary
# --------------------------------------------------------------------------

# Writable outside the project directory without asking. macOS also spells /tmp as /private/tmp.
TMP_DIRS_BY_OS = {"macos": ["/tmp", "/private/tmp"], "linux": ["/tmp"]}

# Skill / agent directories an agent needs to read to work. Read-only on purpose.
SKILL_DIRS = [
    "~/.claude/skills/**", "~/.claude/plugins/**", "~/.claude/agents/**",
    "~/.agents/**", "~/.codex/skills/**", "~/.omp/agent/skills/**",
    "~/.config/opencode/skill/**", "~/.config/opencode/skills/**",
    "~/.config/opencode/agent/**", "~/.config/opencode/agents/**",
    "~/.config/opencode/plugins/**",
]
# This machine's GNU Stow layout: ~/.agents and ~/.claude/agents are symlinks into dotfiles,
# and symlink targets are checked too. Edit for your own layout.
LOCAL_SKILL_DIRS = ["~/dotfiles/agents/.agents/**", "~/dotfiles/claude/.claude/agents/**"]

# Claude sandbox (macOS Seatbelt / Linux bubblewrap): shell commands can write only inside the
# project directory plus the temp dirs. Claude folds every Read(...) deny rule above into the
# sandbox's read-deny, so the secret stores are unreadable to shell commands too (a `python -c`
# that opens a secret file is blocked by the OS, not just by command matching).
#
# Nothing is re-opened: any sandboxed script could read what is listed here, so a tool that needs a
# credential store runs OUTSIDE the sandbox instead (see SANDBOX_EXCLUDED). That covers the AWS SSO
# cache (admin and agent sessions share ~/.aws/sso/cache) and doppler's token (macOS Keychain, or
# the ~/.doppler file on Linux, which reaches every Doppler project). `--check` keeps this list empty.
SANDBOX_ALLOW_READ = []
# Hosts sandboxed commands may reach without a prompt. Anything else prompts the first time.
ALLOWED_DOMAINS = [
    "github.com", "*.github.com", "*.githubusercontent.com", "ghcr.io",
    "registry.terraform.io", "releases.hashicorp.com", "checkpoint-api.hashicorp.com",
    "*.amazonaws.com", "*.awsapps.com", "api.doppler.com",
    "proxy.golang.org", "sum.golang.org", "registry.npmjs.org",
    "pypi.org", "files.pythonhosted.org",
    "registry-1.docker.io", "auth.docker.io", "index.docker.io",
    "production.cloudflare.docker.com", "quay.io", "registry.fedoraproject.org",
    # Modal: API (gRPC), and web endpoints served by `modal serve` / `modal deploy`
    "*.modal.com", "*.modal.run",
    # Langfuse traces and model APIs for evals run from sandboxed code (owner decision 2026-12-05); Hugging Face
    # serves model and dataset files from *.huggingface.co and *.hf.co
    "cloud.langfuse.com", "us.cloud.langfuse.com", "api.anthropic.com", "api.openai.com",
    # Magpie / MCPHub LAN endpoints (the remote LLM gateway and MCPHub).
    "10.10.25.*", "*.devopsfoundry.com",
    "huggingface.co", "*.huggingface.co", "*.hf.co",
]
# Run outside the sandbox. They still go through the permission rules above, which is where the
# secret guardrails live. Two reasons:
#  - docker/podman need a socket / user namespaces the sandbox blocks.
#  - terraform, aws and doppler need credentials the sandbox hides on purpose: the SSO token
#    cache (~/.aws/sso) and, on macOS, doppler's Keychain token. Inside the sandbox every
#    `terraform plan` would fail and force an approval prompt, which defeats an agentic workflow.
# The cost: these commands lose the OS-level write boundary (the rules still apply). Note the
# admin-profile deny covers command lines only, not a `profile =` line in Terraform code.
# Read-only gh: the ~/.local/bin/gh wrapper fetches GH_TOKEN from doppler, so these run outside the
# sandbox too. Only these subcommands: gh writes (pr create, push...) stay sandboxed and fail.
GH_READ = [
    "gh pr view", "gh pr list", "gh pr status", "gh pr checks", "gh issue view",
    "gh issue list", "gh run view", "gh run list", "gh repo view", "gh repo list",
]
# The pre-edit sync every agent runs (AGENTS.md): exact form only, no other `git pull`. Outside the
# sandbox for the same reason as gh: the credentials (doppler helper, SSH keys) are hidden in it.
GIT_SYNC = "git pull --rebase --autostash"
# modal stays INSIDE the sandbox: `modal run` executes the app's local Python on this host, so outside the
# sandbox agent-written code could read ~/.modal.toml (the owner's token, SECRET_PATHS_HOME) or ~/.ssh.
# Agents get their own revocable Modal service-user token instead, as MODAL_TOKEN_ID/MODAL_TOKEN_SECRET
# from Doppler (agent-env, agent-launch); modal's proxy support needs python-socks (packages/harnesses.sh).
SANDBOX_EXCLUDED = ["docker *", "podman *", "terraform *", "tofu *", "aws *", "doppler *"] + \
    [p for c in GH_READ for p in (c, c + " *")] + [GIT_SYNC]

# --------------------------------------------------------------------------
# Shell commands: deny
# --------------------------------------------------------------------------

DENY_BASH = [
    # --- environment and credential dumps ---
    "=env", "printenv", "=export -p", "ps e*", "history", "=set",
    "declare -p", "declare -x", "typeset -x", "cat /proc/*/environ*",
    "gh auth token", "gh auth status *-t*", "gh auth status *--show-token*",
    "doppler secrets", "doppler configure", "doppler *--plain*",
    "doppler run *-- env", "doppler run *-- env *", "doppler run *-- printenv*",
    "doppler run *-- export*",
    # Modal: config show redacts the token secret unless --no-redact; token info prints the token's identity
    # (owner decision 2026-11-28); token set/new, setup and the hidden config set write credentials, which stays
    # with the owner. run/serve/deploy/... are fine.
    "modal config show *--no-redact*", "modal token info", "modal config set", "modal token set", "modal token new",
    "modal setup",
    "docker inspect", "docker exec * env*", "systemctl show", "systemctl cat",
    "security", "secret-tool", "op", "bw", "lpass", "pass show", "keepassxc-cli",
    "pbpaste", "xclip -o", "xsel -o", "wl-paste", "defaults read", "log show",
    # CodeRabbit: an API key on the command line is world-readable; paid credits stay with the owner
    # (the agent host's guard allows them until CODERABBIT_CREDITS_UNTIL)
    "coderabbit *--api-key*", "coderabbit *--use-credits*",
    # --- Linux credential stores and secrets ---
    "keyctl read", "keyctl print", "keyctl pipe", "systemd-creds decrypt", "systemd-creds cat",
    "gdbus *secrets*", "busctl *secrets*", "dbus-send *secrets*",
    "nmcli *--show-secrets*", "nmcli *-s *", "wg showconf", "wg show *private*",
    "podman secret inspect *--showsecret*",
    # --- AWS: credential minting and secret reads ---
    "aws configure get", "aws configure export-credentials",
    "aws sts get-session-token", "aws sts assume-role*", "aws sts get-federation-token",
    "aws sso get-role-credentials",
    "aws secretsmanager *get-secret-value*", "aws ssm get-parameter*",
    "aws kms decrypt", "aws kms generate-data-key*", "aws ec2 get-password-data",
    "aws ec2 create-key-pair", "aws iam create-access-key", "aws iam create-login-profile",
    "aws iam update-login-profile", "aws iam create-service-specific-credential",
    "aws iam reset-service-specific-credential",
    "aws ecr get-login-password", "aws ecr get-authorization-token", "aws eks get-token",
    "aws codeartifact get-authorization-token", "aws rds generate-db-auth-token",
    # --- AWS: blast radius ---
    "aws s3 rb", "aws s3 rm *--recursive*", "aws organizations", "aws iam delete-*",
    "aws kms schedule-key-deletion", "aws kms disable-key", "aws ec2 terminate-instances",
    "aws rds delete-db-*", "aws cloudformation delete-stack", "aws dynamodb delete-table",
    "aws s3api delete-bucket*", "aws eks delete-cluster",
    # --- Terraform / OpenTofu ---
    "terraform destroy", "terraform apply *-destroy*", "terraform force-unlock",
    "terraform state rm", "terraform state push", "terraform state pull",
    "terraform state show", "terraform console", "terraform workspace delete",
    "terraform show *-json*", "terraform output *-json*", "terraform output *-raw*",
    # --- Ansible ---
    "ansible-vault view", "ansible-vault decrypt", "ansible-vault edit",
    "ansible-vault rekey", "ansible-vault encrypt_string", "ansible* *-vvv*",
    # --- Kubernetes / Helm / k3s ---
    # kubectl accepts mixed-case resource names (Secret, SECRETS), so cover the common spellings
    "kubectl get *secret*", "kubectl describe *secret*",
    "kubectl get *Secret*", "kubectl describe *Secret*",
    "kubectl get *SECRET*", "kubectl describe *SECRET*",
    "kubectl config view *--raw*",
    "kubectl delete namespace*", "kubectl delete ns*", "kubectl delete *--all*",
    "kubectl delete *-A*", "helm get values", "helm get all", "helm get manifest",
    "k3s token",
    # --- destruction ---
    "rm -rf", "rm -fr", "rm -r", "rm -R", "shred", "truncate", "mkfs", "fdisk", "parted",
    "dd if=*of=/dev/*", "find *-delete*", "find *-exec rm*",
    "chown -R", "chmod 777", "chmod -R 777",
    "docker system prune", "docker volume rm", "docker rm -f",
    "docker compose down *-v*", "docker-compose down *-v*", "crontab -r",
    # --- git data loss ---
    # force push; written so --force-with-lease does not match (the agent host allows it off main)
    "git reset --hard", "git clean", "git branch -D", "git push --force", "git push * --force",
    "git push * --force *", "git push -f", "git push * -f", "git push * -f *",
    "git push *--force-with-lease*main*", "git push *--force-with-lease*master*",
    "git filter-branch", "git filter-repo",
    # --- privilege / availability ---
    "sudo", "su", "doas", "pkexec", "run0", "visudo", "setenforce",
    "pkill", "killall", "systemctl stop", "systemctl disable", "systemctl mask",
    "ufw disable", "iptables", "nft", "tailscale down", "tailscale logout",
    "apt purge", "apt-get purge",
    # --- piping a download into a shell (agents split pipes, so match the shell side) ---
    "=sh", "=bash", "=zsh",
]

# The secret-PRINTING part of DENY_BASH, for the guard's policy (secret_print_patterns): `hc run` (and `hc exec`,
# `rex run`) starts its command
# outside every sandbox and the harness rules see only `hc`, so the guard matches these against the inner command.
# `check()` requires every entry to be in DENY_BASH, so the two cannot drift. `doppler secrets` is left out: the guard
# allows `--only-names` and denies every other form itself.
SECRET_PRINT_BASH = [
    "=env", "printenv", "=export -p", "=set", "declare -p", "declare -x", "typeset -x", "cat /proc/*/environ*",
    "gh auth token", "gh auth status *-t*", "gh auth status *--show-token*",
    "doppler configure", "doppler *--plain*", "doppler run *-- env", "doppler run *-- env *",
    "doppler run *-- printenv*", "doppler run *-- export*", "modal config show *--no-redact*", "modal token info",
    "systemctl show", "secret-tool", "pbpaste", "xclip -o", "xsel -o", "wl-paste",
    "aws configure get", "aws configure export-credentials", "aws sts get-session-token", "aws sts assume-role*",
    "aws sts get-federation-token", "aws sso get-role-credentials",
    "aws secretsmanager *get-secret-value*", "aws ssm get-parameter*", "aws kms decrypt",
    "aws ecr get-login-password", "aws ecr get-authorization-token", "aws eks get-token",
    "terraform state pull", "terraform state show", "terraform show *-json*", "terraform output *-json*",
    "terraform output *-raw*", "ansible-vault view", "ansible-vault decrypt",
    "kubectl get *secret*", "kubectl describe *secret*", "kubectl get *Secret*", "kubectl describe *Secret*",
    "kubectl get *SECRET*", "kubectl describe *SECRET*", "kubectl config view *--raw*",
    "helm get values", "helm get all", "helm get manifest",
]

# The AWS profiles / permission sets the agent must never use (the human's admin role).
# Matched as a substring of the profile name, case-sensitively, so list each spelling.
# Add your exact profile and sso-session names here once they exist.
#   platform-admin  = the human's admin profile (Mac only)
#   agent-readonly  = the agent's profile; its name must NOT contain any token below
#   seeds-admin     = the human's admin sso-session; seeds-agent = the agent's (must stay clear of the tokens)
ADMIN_AWS_PROFILES = ["platform-admin", "seeds-admin", "admin", "Admin", "ADMIN"]
DENY_BASH += (
    ["aws *--profile*%s*" % n for n in ADMIN_AWS_PROFILES]
    + ["aws *--sso-session*%s*" % n for n in ADMIN_AWS_PROFILES]
    + ["*AWS_PROFILE=*%s*" % n for n in ADMIN_AWS_PROFILES]
    # botocore (AWS CLI) also honours the legacy AWS_DEFAULT_PROFILE variable
    + ["*AWS_DEFAULT_PROFILE=*%s*" % n for n in ADMIN_AWS_PROFILES]
)

# SSO login. A plain `aws sso login` opens the default browser, which may be signed in as the
# admin account. The agent must use --no-browser (it prints a URL and a code; the human opens
# them in a private window). Rules cannot say "deny unless --no-browser" (deny beats allow, and
# globs have no negation), so:
#  1. exact-match denies for the regular forms: they never match a --no-browser command, so
#  2. the --no-browser forms can be allowed; the admin denies above still beat that allow;
#  3. Claude only: a hook catches every other regular form and tells the agent what to do,
#     which a deny rule cannot do. Other agents just get the denial.
AGENT_AWS_PROFILE, AGENT_AWS_SESSION = "agent-readonly", "seeds-agent"
DENY_BASH += [
    "=aws sso login",
    "=aws sso login --sso-session %s" % AGENT_AWS_SESSION,
    "=aws sso login --sso-session=%s" % AGENT_AWS_SESSION,
    "=aws sso login --profile %s" % AGENT_AWS_PROFILE,
    "=aws sso login --profile=%s" % AGENT_AWS_PROFILE,
]
ALLOW_SSO_LOGIN = ["aws sso login *--no-browser*"]

SSO_LOGIN_MESSAGE = (
    "Plain `aws sso login` is blocked here: it opens the default browser, which may be signed in "
    "to the admin account. Re-run it with --no-browser, for example "
    "`aws sso login --sso-session %s --no-browser`, then give the user the URL and code it prints "
    "so they can open it in a private browser window." % AGENT_AWS_SESSION)
_HOOK_CODE = (
    "import json, re, sys\n"
    "c = json.load(sys.stdin).get('tool_input', {}).get('command', '')\n"
    # The `if` filter in the hook entry is only an optimisation: for commands Claude cannot parse
    # (loops, compound lines) it runs the hook anyway. So the script must decide for itself, or it
    # would block unrelated commands.
    "if re.search(r'\\baws\\b.*\\bsso\\s+login\\b', c) and '--no-browser' not in c:\n"
    "    print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse',\n"
    "        'permissionDecision': 'deny', 'permissionDecisionReason': %s}}))\n" % json.dumps(SSO_LOGIN_MESSAGE))
# No AI attribution in commits or PRs (global AGENTS.md rule). `attribution` below stops Claude Code
# adding it; this hook rejects it if an agent writes it anyway. The message may come inline, from a
# heredoc, or from a file (-F / --file / --body-file / --input), so files named that way are read too.
_ATTRIBUTION_HOOK_CODE = (
    "import json, os, re, sys\n"
    "d = json.load(sys.stdin)\n"
    "c, cwd = d.get('tool_input', {}).get('command', ''), d.get('cwd') or '.'\n"
    "if re.search(r'\\bgit\\b.*\\b(commit|tag|notes)\\b|\\bgh\\b.*\\b((pr|issue|release)\\s+(create|edit|comment)|api)\\b', c, re.S):\n"
    "    text = c\n"
    "    for m in re.finditer(r'(?:-F|--file|--body-file|--input)[= ]+(\\S+)', c):\n"
    "        try:\n"
    "            text += open(os.path.join(cwd, os.path.expanduser(m.group(1).strip(chr(34) + chr(39)))), errors='replace').read(200000)\n"
    "        except OSError:\n"
    "            pass\n"
    "    if re.search(r'Generated with \\[?Claude Code|Co-Authored-By:\\s*Claude|noreply@anthropic\\.com', text, re.I):\n"
    "        print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',\n"
    "            'permissionDecisionReason': 'No AI attribution in commits or PRs: remove the Generated with / Co-Authored-By line and retry.'}}))\n")
ATTRIBUTION_HOOK = {
    "matcher": "Bash",
    "hooks": [{"type": "command", "command": "python3 -c " + shlex.quote(_ATTRIBUTION_HOOK_CODE), "timeout": 10}],
}

SSO_LOGIN_HOOK = {
    "matcher": "Bash",
    "hooks": [{
        "type": "command",
        "if": "Bash(*aws sso login*)",   # only spawn for login commands
        "command": "python3 -c " + shlex.quote(_HOOK_CODE),
        "timeout": 10,
    }],
}

# Linux only: Claude's file tools may not read PROC_SECRET_PATHS (see there for why this is a hook).
_PROC_HOOK_CODE = (
    "import json, os, re, sys\n"
    "t = json.load(sys.stdin).get('tool_input', {})\n"
    "for p in (t.get('file_path'), t.get('path')):\n"
    "    if p and re.fullmatch(r'/proc/[^/]+/(environ|cmdline|mem)', os.path.normpath(p)):\n"
    "        print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse',\n"
    "            'permissionDecision': 'deny', 'permissionDecisionReason': 'process environment and memory are secret'}}))\n"
    "        break\n")
PROC_READ_HOOK = {
    "matcher": "Read|Edit|Write|Grep|Glob",
    "hooks": [{"type": "command", "command": "python3 -c " + shlex.quote(_PROC_HOOK_CODE), "timeout": 10}],
}

# Multiplexer routing (docs/plans/mux-routing-enforcement.md): herdr/.local/bin/agent-route injects the host's
# rules at session start, resume, clear and compaction, and denies the harness's own background Bash,
# Agent/Task and Workflow when agent-mux says a multiplexer hosts the session. Both hooks run through the
# wrapper below (_HOOK_WRAPPER) with python3, not exec: under nono the stowed script resolves into ~/dotfiles,
# where Landlock grants no execute right ("Permission denied"); reading it is enough. Failures: the session
# rules are simply not injected; a missing or failing agent-route denies a native delegation or background
# command when host variables are set (repair text, no redirect), and changes nothing without them.
_HOOK_WRAPPER = r'''
import json, os, subprocess, sys
mode, script, limit = sys.argv[1], os.path.expandvars(os.path.expanduser(sys.argv[2])), float(sys.argv[3])
args = [os.path.expandvars(os.path.expanduser(a)) for a in sys.argv[4:]]
data = sys.stdin.read()
try:
    payload = json.loads(data) if data.strip() else {}
except ValueError:
    payload = {}
def emit(text):
    if text.strip():
        print(text.strip())
def deny(event, reason):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "permissionDecision": "deny",
                                             "permissionDecisionReason": reason}}))
def block(reason):
    print(json.dumps({"decision": "block", "reason": reason}))
def hosted():
    return any(os.environ.get(k) for k in ("HC_TERMINAL_ID", "REX_BLOCK")) or os.environ.get("HERDR_ENV") == "1"
# Model routing (the Kimi gates and the registry checks) applies only to Magpie gateway Claude sessions:
# cc (agent-env --gateway claude) and agent-launch -g claude set AGENT_CLAUDE_ROUTING=magpie and load
# gateway-settings.json. Plain `claude` signs in with Anthropic directly and keeps pure provider models;
# every model-routing hook is a silent no-op there. The host routing hooks (route-*) stay global.
if not mode.startswith("route-") and os.environ.get("AGENT_CLAUDE_ROUTING") != "magpie":
    sys.exit(0)
text, ok = "", False
if os.access(script, os.R_OK):
    try:
        r = subprocess.run([sys.executable, script] + args, input=data, capture_output=True, text=True, timeout=limit)
        ok, text = r.returncode == 0, r.stdout
    except Exception:
        ok = False
if ok:
    emit(text)
    sys.exit(0)
if mode == "route-check":  # the routing check could not run: never a hidden worker or background job in a hosted session
    tool = str(payload.get("tool_name") or "").lower()
    ti = payload.get("tool_input") or {}
    native = tool in ("agent", "task", "workflow", "spawn_agent", "subagent") or (
        tool in ("bash", "shell") and any(ti.get(k) is True for k in ("run_in_background", "background", "async")))
    if native and hosted():
        deny("PreToolUse", "Multiplexer variables are set, but the host could not be checked (agent-route is missing "
             "or failed): this delegated agent or background command may not run through your harness until the "
             "host is checked. Run `agent-mux --json` to see the evidence, then start the session from the "
             "terminal that should host it or unset the stale variable. Quick foreground commands stay normal.")
    sys.exit(0)
if mode.startswith("route-"):
    sys.exit(0)  # the session rules were not injected; nothing to deny
# advisor gates: audit-only events (SessionStart's pointer, PostModelSwitch, PostToolUse, PreSkillShellCommand) no-op
event = mode
if event not in ("UserPromptExpansion", "PreToolUse", "PreModelSwitch", "Stop"):
    sys.exit(0)
kimi = "kimi-advisor" in data or "kimi-decompose" in data
if event == "PreToolUse" and not kimi:
    sys.exit(0)  # other Skill/Agent/Task calls do not touch the gate
if event == "Stop" and payload.get("stop_hook_active"):
    sys.exit(0)  # the first stop is blocked with the repair; the retry (stop_hook_active) is allowed, no loop
reason = ("The Kimi advisor gate helper (%s) is missing or failed, so the gate cannot be recorded or checked: "
          "nothing was started. Reinstall agents/.agents/skills/kimi-advisor (the stowed skill), or run "
          "`python3 %s hook %s --gate-dir $HOME/.local/state/advisor-gates` by hand to see the error." % (script, script, event))
if event in ("PreToolUse", "PreModelSwitch"):
    deny(event, reason)
else:
    block(reason)
'''
REPAIR = ("Multiplexer variables are set, but the host could not be checked (agent-route is missing or failed): this "
          "delegated agent or background command may not run through your harness until the host is checked. Run "
          "`agent-mux --json` to see the evidence, then start the session from the terminal that should host it or "
          "unset the stale variable. Quick foreground commands stay normal.")


def hook_command(mode, script, timeout, *args):
    return " ".join(["python3 -c", shlex.quote(_HOOK_WRAPPER), shlex.quote(mode), shlex.quote(script), str(timeout - 5)]
                    + [shlex.quote(a) for a in args])


ROUTE_SESSION_HOOK = {
    "matcher": "startup|resume|clear|compact",
    "hooks": [{"type": "command", "command": hook_command("route-session", "$HOME/.local/bin/agent-route", 20, "session-start"),
               "timeout": 20}],
}
# Bash, Agent, Task, Workflow: multiplexer routing and `gh pr create`; Edit, Write, MultiEdit, NotebookEdit: editing
# another worktree under Herdr Core; mcp__*create_pull_request: a PR opened past `gh stack`.
ROUTE_PRETOOL_HOOK = {
    "matcher": "Bash|Agent|Task|Workflow|Edit|Write|MultiEdit|NotebookEdit|mcp__.*create_pull_request",
    "hooks": [{"type": "command", "command": hook_command("route-check", "$HOME/.local/bin/agent-route", 25, "check"), "timeout": 25}],
}
# Kimi advisor gates (agents/.agents/skills/kimi-advisor/scripts/advisor_gate.py, `hook EVENT`; the shared gate
# contract lives in agents/.agents/model-routing/advisor-contract.md). The helper only ever denies, records or
# audits; it never launches a worker. SessionStart adds the policy pointer next to the route rules. A typed
# /kimi-advisor or /kimi-decompose (UserPromptExpansion; a typed command bypasses PreToolUse) and a Kimi
# Skill/Agent/Task call open a gate and are denied as a hidden fork on a managed host (ambiguous and unverified
# hosts too, until repaired). PreModelSwitch checks the target against the model registry, PostModelSwitch and
# PostToolUse audit and reconcile. Stop blocks while a declared gate is pending (cap 3, explicit waiver).
# Run through _HOOK_WRAPPER: a missing or failing helper (its own exit 1) never silently allows a gate-critical
# call. UserPromptExpansion, PreToolUse (Kimi calls only), PreModelSwitch and Stop get the wrapper's deny or block
# JSON with the repair reason instead (Stop: the first stop only); the audit-only events no-op.
# All of these are scoped to Magpie gateway Claude sessions (AGENT_CLAUDE_ROUTING=magpie, set by cc and
# agent-launch -g claude): plain `claude` runs Anthropic-direct and the wrapper exits 0 before running anything.
ADVISOR_GATE_DIR = "$HOME/.local/state/advisor-gates"
ADVISOR_HELPER = "$HOME/.agents/skills/kimi-advisor/scripts/advisor_gate.py"


def advisor_hook(event, timeout, matcher=None):
    """One advisor_gate.py hook entry; `matcher` None means every call (the key is then omitted, as the settings
    schema wants a string when it is present)."""
    command = hook_command(event, ADVISOR_HELPER, timeout, "hook", event, "--gate-dir", ADVISOR_GATE_DIR)
    entry = {"hooks": [{"type": "command", "command": command, "timeout": timeout}]}
    return dict(entry, matcher=matcher) if matcher else entry


ADVISOR_HOOKS = {
    "SessionStart": [advisor_hook("SessionStart", 15, ROUTE_SESSION_HOOK["matcher"])],
    "UserPromptExpansion": [advisor_hook("UserPromptExpansion", 30, "kimi-advisor|kimi-decompose")],
    "PreModelSwitch": [advisor_hook("PreModelSwitch", 15)],
    "PostModelSwitch": [advisor_hook("PostModelSwitch", 15)],
    "PostToolUse": [advisor_hook("PostToolUse", 15, "Skill|Agent|Task")],
    "PreSkillShellCommand": [advisor_hook("PreSkillShellCommand", 15, "Bash|PowerShell")],
    "Stop": [advisor_hook("Stop", 30)],
}
ADVISOR_PRETOOL_HOOK = advisor_hook("PreToolUse", 30, "Skill|Agent|Task")

# --------------------------------------------------------------------------
# Shell commands: always prompt (matters where a broader allow would otherwise win)
# --------------------------------------------------------------------------

ASK_BASH = [
    # --- Terraform / OpenTofu ---
    "terraform apply", "terraform import", "terraform taint", "terraform untaint",
    "terraform state mv", "terraform init *-migrate-state*", "terraform init *-reconfigure*",
    "terraform show", "terraform output", "terraform login", "terraform refresh",
    # --- AWS ---
    "aws * delete-*", "aws * terminate-*", "aws * put-*", "aws * create-*",
    "aws * update-*", "aws * modify-*", "aws iam attach-*", "aws iam detach-*",
    "aws iam add-*", "aws s3 rm", "aws s3 mv", "aws s3 cp", "aws s3 presign",
    "aws s3 sync *--delete*", "aws cloudformation deploy",
    "aws ssm start-session", "aws ssm send-command", "aws ecs execute-command",
    "aws lambda invoke", "aws configure", "aws configure list", "aws configure sso*",
    # AWS read calls that return secrets (env vars, user data); override the read allows
    "aws lambda list-functions", "aws lambda get-function*", "aws ecs describe-task-definition",
    "aws ecs describe-tasks", "aws batch describe-job-definitions",
    "aws apprunner describe-service", "aws elasticbeanstalk describe-configuration-settings",
    "aws ec2 describe-instance-attribute", "aws ec2 describe-launch-template-versions",
    "aws codebuild batch-get-projects",
    # --- Ansible ---
    "ansible", "ansible-inventory", "ansible-galaxy install",
    "ansible-galaxy collection install",
    # --- Kubernetes / Helm / k3s ---
    "kubectl delete", "kubectl apply", "kubectl create", "kubectl patch",
    "kubectl replace", "kubectl scale", "kubectl edit", "kubectl exec", "kubectl cp",
    "kubectl rollout", "kubectl port-forward", "helm install", "helm upgrade",
    "helm uninstall", "helm rollback", "k3s secrets-encrypt", "k3s etcd-snapshot",
    # --- containers, git, doppler ---
    "docker login", "docker compose config", "docker-compose config",
    "git push", "git restore", "git checkout -- *", "git stash drop", "git stash clear",
    "git rebase", "gh auth status", "gh repo create", "gh repo delete",
    "doppler login", "doppler setup",
    # --- Linux host administration ---
    "journalctl", "firewall-cmd", "semanage", "setsebool", "restorecon",
    # --- shells and interpreters hide what they run ---
    "bash -*c *", "sh -*c *", "zsh -*c *", "python -c", "python3 -c", "node -e",
    "ruby -e", "perl -e", "eval", "osascript",
]

# --------------------------------------------------------------------------
# Shell commands: allow
# --------------------------------------------------------------------------

# Safe anywhere: purely offline checks and read-only local inspection.
ALLOW_OFFLINE = [
    "git status", "git diff", "git log", "git show", "git blame", "git ls-files",
    "git rev-parse", "=git branch", "=git branch --show-current",
    "terraform fmt", "terraform validate", "terraform version", "=terraform -version",
    "terraform init *-backend=false*", "terraform providers", "terraform graph",
    "tflint", "tfsec", "checkov", "terraform-docs", "trivy config",
    "helm lint", "helm template", "helm version", "helm repo list", "helm search",
    "kubeconform", "yamllint", "ansible-lint", "ansible-doc", "ansible --version",
    "ansible-playbook *--check*", "ansible-playbook *--syntax-check*",
    "ansible-playbook *--list-tasks*", "ansible-playbook *--list-hosts*",
    # gitleaks prints the secrets it finds unless told to redact them
    "gitleaks detect *--redact*", "gitleaks git *--redact*", "gitleaks dir *--redact*",
    "gitleaks protect *--redact*",
    "=aws --version", "=doppler --version", "docker ps", "docker images", "docker version",
] + GH_READ + ["=" + GIT_SYNC]

# Read-only calls that reach live AWS or a live cluster. Standard profile only.
ALLOW_LIVE = [
    "terraform plan", "terraform init", "terraform state list", "terraform workspace list",
    "terraform workspace show",
    # `aws *x` so global flags before the service (--profile, --region) still match
    "aws *sts get-caller-identity*", "aws * describe-*", "aws * list-*", "aws *s3 ls*",
    "aws configure list-profiles",
    "kubectl get", "kubectl describe", "kubectl logs", "kubectl top", "kubectl version",
    "kubectl api-resources", "kubectl explain", "kubectl cluster-info",
    "kubectl config current-context", "kubectl config get-contexts",
    "helm list", "helm status", "helm history",
    # sends the diff to CodeRabbit's API
    "coderabbit review",
]

# --------------------------------------------------------------------------
# Agent host (--agent-host): a machine used only for agent work (the Pi)
# --------------------------------------------------------------------------

# Agents there work unattended: they push branches and open PRs, the human reviews and merges. The
# policy protects exactly two things: secrets never leak, destructive commands never run. Everything
# else (git in any repo, gh PR housekeeping, commit hooks, herdr) should just work.
# The real guard on `main` is GitHub branch protection (PR required, no force push).
#
# Run outside the sandbox (prefix match, only as a plain command of its own):
#  - git: the credential helper fetches GH_TOKEN from doppler (~/.doppler is hidden from the sandbox),
#    git writes .git/config (branch tracking) and runs commit hooks
#    (pre-commit fetching from GitHub, terraform providers needing unix sockets) that fail in bwrap.
#  - git-in <dir> <git args> (bin/git-in, installed root-owned in /usr/local/bin by regen-agent-host.sh):
#    git in another repo. Claude Code NEVER exempts a git command with a global -C, -c, --git-dir or
#    --work-tree option from the sandbox (hard-coded in its matcher; no pattern, `git -C *` included, can
#    match), so `git -C <dir> push` always runs sandboxed. The wrapper is not `git` and does the cd itself.
#  - gh: the ~/.local/bin/gh wrapper fetches GH_TOKEN from doppler too.
#  - pre-commit: `pre-commit install` writes .git/hooks, which the sandbox protects.
#  - herdr, hc and rex: their server sockets are blocked by the sandbox's seccomp filter, and Linux has
#    no per-path socket allowance (allowUnixSockets is macOS only). hc and rex can start anything outside every
#    sandbox, so the guard checks what they start (hc run/exec/file/put, rex run/split/window new/cp) and refuses
#    hc connect/server/update/machine and the Rex management verbs (templates/agent-guard/agent_guard.py). The
#    nono profile grants their sockets (zsh/.config/nono/profiles/pi-agent-host.json).
#  - kubectl and helm read ~/.kube and get EKS tokens through the AWS SSO cache, both hidden.
#  - agent-clean (bin/agent-clean, installed root-owned like git-in): agents remove their finished
#    worktrees, stale agent tmp/scratch and rebuildable caches (~/.cache, ~/.terraform.d) without
#    asking the owner. It deletes only fixed agent-owned locations and takes no path to delete.
#  - agent-delegate (bin/agent-delegate, installed root-owned): the standalone Pi resource-admission queue for agent
#    workers; it calls hc directly, so it needs the same socket, and sandboxed, its own hc calls fail. Root-owned
#    because a stowed copy would be agent-writable code run outside the sandbox. What it starts is no more than
#    `hc run` already allows.
#  - coderabbit review: the sandbox proxy closes its WebSocket ("Connection failed: WebSocket closed")
#    and ~/.coderabbit is read-only inside it, except reviews/ and logs/ (AGENT_HOST_WRITE). Its other
#    subcommands work sandboxed.
#  - opencode and omp: agents drive each other as workers (opencode-workers skill). Sandboxed, opencode
#    cannot write its log (~/.local/share/opencode) or reach its background service on localhost
#    (verified 2026-10-31), and omp cannot write ~/.omp or reach its model APIs. Same trade-off as
#    herdr: a worker they start is a full agent outside this sandbox, under its own harness's rules.
# The guard hook (templates/agent-guard/agent_guard.py) checks the destructive and secret-reading forms of all of
# these except herdr; the deny rules still apply.
AGENT_HOST_EXCLUDED = ["git *", "gh *", "git-in *", "pre-commit *", "herdr *", "hc *", "rex *", "kubectl *", "helm *",
                       "agent-clean", "agent-clean *", "coderabbit review", "coderabbit review *",
                       "agent-delegate *", "opencode *", "omp *"]
# Claude under nono (agent-launch claude): Claude's own bwrap sandbox cannot nest inside nono (nono blocks the
# AF_NETLINK socket bwrap needs for its loopback), so nono is Claude's only sandbox there. agent-launch binds a
# second managed settings file (claude_nono_settings, installed at NONO_CLAUDE_SETTINGS) over the real one, and
# extends the pi-agent-claude nono profile, which carries what Claude's sandbox did and nono lacks by default:
# a website allowlist for the whole session (nono's claude-code profile for Anthropic's own hosts, plus
# ALLOWED_DOMAINS). Reads and writes need nothing extra: nono grants by allow-list, and
# none of the Read() deny paths is granted (checked 2026-11-27). Plain `claude` keeps the regular settings.
NONO_CLAUDE_SETTINGS = "/etc/claude-code/nono/managed-settings.json"
NONO_NETWORK_PROFILE = "claude-code"
NONO_CLAUDE_PROFILE = HERE.parent.parent / "zsh" / ".config" / "nono" / "profiles" / "pi-agent-claude.json"
# $25 promo credits granted 2026-10-25 expired after 2026-11-01: the guard refuses `coderabbit review
# --use-credits` again. A date (YYYY-MM-DD) allows it through that day; "" = never.
CODERABBIT_CREDITS_UNTIL = ""
# Repos whose .git/config may set core.hooksPath to this repo-local value (owner decision 2026-11-02):
# husky's `prepare` re-sets it on every pnpm install, so unsetting it does not last. Commits there run
# .husky/ hooks (lint-staged: prettier, eslint from node_modules) outside the sandbox; worktrees match
# through the common git dir. `core.hooksPath=/dev/null` (hooks off) is allowed everywhere.
AGENT_HOST_HOOKS_PATHS = {"~/REPOS/tfl-journey-expense-calculator": ".husky/_"}
# ~/.cache/uv: the package cache used by agent-worktree-setup (same filesystem for hardlinks).
# ~/.local/share/pnpm (store) and ~/.cache/pnpm (metadata cache): pnpm install in any repo or worktree.
# ~/.coderabbit/reviews and logs: a review run sandboxed (by absolute path, as the code-review skill does,
# which no excludedCommands entry matches) saves its local copy there for agents to read. Not the rest of
# ~/.coderabbit: auth.json stays read-only.
AGENT_HOST_REPO_ROOTS = ["~/REPOS", "~/.herdr/worktrees"]
AGENT_HOST_WRITE = AGENT_HOST_REPO_ROOTS + ["~/.cache/pre-commit", "~/.cache/uv", "~/.local/share/pnpm",
                                          "~/.cache/pnpm", "~/.coderabbit/reviews", "~/.coderabbit/logs",
                                          # Go: module + checksum-db caches (~/go/pkg) and the build cache; ~/go/bin
                                          # stays read-only, so `go install` cannot plant a program
                                          "~/go/pkg", "~/.cache/go-build"]
# Mid-path write globs are unsupported by the Linux Bash sandbox. Keep them for file tools
# and the macOS sandbox, where a wildcard can cover repos created after launch.
# Claude protects the config of the project it runs in, not of sibling repos. Writable, these
# would let an agent loosen the next session in another repo or plant a git hook.
# `.claude` itself stays writable: worktrees live in `.claude/worktrees`.
_PROTECTED = (
    ".claude/settings.json", ".claude/settings.local.json", ".claude/hooks", ".claude/skills",
    ".claude/agents", ".claude/commands", ".claude/workflows", ".claude/scheduled_tasks.json",
    ".mcp.json", "opencode.json", ".omp", ".envrc", ".git/hooks", ".git/config",
)
# a herdr worktree is <repo>/<slug> below ~/.herdr/worktrees, so the same files one level deeper
AGENT_HOST_DENY_WRITE = ["~/REPOS/*/%s" % p for p in _PROTECTED] + \
    ["~/.herdr/worktrees/*/*/%s" % p for p in _PROTECTED]
# Ordinary dev work. Claude allows every command anyway (`Bash(*)`); opencode and omp, which prompt for
# anything unlisted, get these as allows.
AGENT_HOST_ALLOW_BASH = [
    "git push", "git-in", "git -C", "git fetch", "git pull", "git commit", "git add", "git checkout",
    "git switch", "git branch", "git merge", "git rebase", "git stash", "git update-ref", "git tag",
    "git restore", "git worktree",
    "gh pr create", "gh pr edit", "gh pr close", "gh pr reopen", "gh pr comment", "gh pr ready", "gh pr merge",
    "gh pr diff", "gh pr checkout", "gh run rerun", "gh run cancel", "gh run watch", "gh issue create",
    "gh issue comment", "gh issue close", "gh issue edit", "gh api", "gh secret list", "gh secret set",
    "gh repo clone", "gh repo create",
    "pre-commit", "herdr", "agent-clean", "agent-delegate",
    # Herdr Core and Rex: visible children (the guard checks what run/exec/file/put and run/split/window new start)
    "hc", "rex",
    # agents starting, messaging and reading other agents (opencode-workers skill)
    "opencode", "omp",
    # Doppler: list projects, configs and environments (names, never values)
    "doppler projects", "doppler configs", "doppler environments",
]
# Name-only listing. A glob cannot say "doppler secrets, but only with --only-names", so for Claude the
# guard decides (the `doppler secrets` deny rules are dropped); opencode and omp get these exact
# forms placed so they beat the deny (opencode: after it, omp: before it).
AGENT_HOST_NAME_ONLY = ["=doppler secrets --only-names", "doppler secrets --only-names -p *",
                        "doppler secrets --only-names --project *"]
AGENT_HOST_DENY_BASH = [
    # --- GitHub: deleting stays with the human, and so does `gh pr merge --admin` (it skips branch
    # protection; plain merges are allowed below); tokens and code-running extensions ---
    "gh pr merge *--admin*", "gh repo delete", "gh repo archive", "gh repo rename", "gh repo edit *--visibility*",
    "gh release delete", "gh api *-X DELETE*", "gh api *-XDELETE*", "gh api *--method DELETE*",
    "gh api *--method=DELETE*", "gh secret delete", "gh secret remove", "gh variable delete",
    "gh run delete", "gh issue delete", "gh label delete", "gh workflow run", "gh extension", "gh alias",
    "gh auth", "gh ssh-key", "gh gpg-key",
    # --- remote branches: delete, mirror or force by refspec ---
    "git push *--delete*", "git push * -d *", "git push * :*", "git push * +*", "git push *--mirror*",
    "git push *--prune*",
    # --- discarding every uncommitted change (single files are fine) ---
    "=git checkout .", "=git checkout -- .", "=git restore .", "=git restore --worktree .",
    # --- removing a worktree with uncommitted work in it (the guard also catches -ff and other spellings) ---
    "git worktree remove *--force*", "git worktree remove -f", "git worktree remove * -f",
    "herdr worktree remove *--force*",
    "terraform apply",  # nobody is there to approve it, so deny instead of a prompt that stalls
    # --- opencode and omp: stored credentials (print or export them, heap dumps hold them, public
    # uploads, remote control links) and the shared opencode service every agent session runs on ---
    "opencode auth", "opencode api *credential*", "opencode debug heap-dump", "opencode service stop",
    "opencode service restart", "opencode service set", "opencode service unset", "opencode uninstall",
    "opencode upgrade", "opencode update",
    "omp auth", "omp auth-broker", "omp auth-gateway", "omp clip", "omp collab",
    # The Doppler list commands above must not reach their token-minting, mutating, log or
    # config-printing forms, nor a flag that sends the token to another host.
    "doppler *tokens*", "doppler *--print-config*", "doppler *--api-host*", "doppler *--dashboard-host*",
    "doppler *--no-verify-tls*", "doppler *dns-resolver*",
] + ["doppler %s *%s*" % (sub, verb) for sub in ("projects", "configs", "environments")
     for verb in ("create", "delete", "update", "rename", "clone", "lock", "unlock", "logs")] + [
    # --- live infrastructure: read only, the owner makes changes ---
    "terraform import", "terraform taint", "terraform untaint", "terraform state mv",
    "terraform init *-migrate-state*", "terraform refresh", "terraform login",
    "terraform show", "terraform output",  # print state values
    "aws * delete-*", "aws * terminate-*", "aws * put-*", "aws * create-*", "aws * update-*",
    "aws * modify-*", "aws iam attach-*", "aws iam detach-*", "aws iam add-*", "aws s3 rm",
    "aws s3 mv", "aws s3 cp", "aws s3 presign", "aws s3 sync", "aws cloudformation deploy",
    "aws ssm start-session", "aws ssm send-command", "aws ecs execute-command", "aws lambda invoke",
    "=aws configure", "aws configure set", "aws configure import", "aws configure sso*",
    # AWS reads that return secrets (env vars, user data)
    "aws lambda list-functions", "aws lambda get-function*", "aws ecs describe-task-definition",
    "aws ecs describe-tasks", "aws batch describe-job-definitions", "aws apprunner describe-service",
    "aws elasticbeanstalk describe-configuration-settings", "aws ec2 describe-instance-attribute",
    "aws ec2 describe-launch-template-versions", "aws codebuild batch-get-projects",
    "ansible", "ansible-inventory",  # ansible-playbook: the guard allows only --check / list modes
    "kubectl delete", "kubectl apply", "kubectl create", "kubectl patch", "kubectl replace",
    "kubectl scale", "kubectl edit", "kubectl exec", "kubectl cp", "kubectl rollout restart",
    "kubectl rollout undo", "kubectl rollout pause", "kubectl rollout resume", "kubectl label",
    "kubectl annotate", "kubectl set", "kubectl taint", "kubectl cordon", "kubectl uncordon",
    "kubectl drain", "kubectl autoscale", "kubectl expose", "kubectl run", "kubectl debug",
    "kubectl attach", "kubectl certificate",
    # kubectl and helm run outside the sandbox: a kubeconfig the agent writes could carry an
    # `exec:` credential plugin that runs any program unsandboxed
    "kubectl *--kubeconfig*", "helm *--kubeconfig*", "*KUBECONFIG=*",
    "helm install", "helm upgrade", "helm uninstall", "helm rollback", "helm test",
    "k3s secrets-encrypt", "k3s etcd-snapshot",
    # --- docker is root-equivalent (docker group) and runs outside the sandbox: a container can mount ~ ---
    "docker run", "docker create", "docker exec", "docker cp", "docker build", "docker buildx",
    "docker compose config", "docker-compose", "docker service",  # docker compose: guard allows reads
    "docker login",
    # --- credentials, logs, host administration ---
    "doppler login", "doppler setup", "journalctl",
    "firewall-cmd", "semanage", "setsebool", "restorecon",
]
# Docker work (owner decision 2026-11-02), Claude on the agent host only: these deny rules are lifted and
# the guard decides instead. run: no --privileged/--cap-add/--device/host namespaces/--security-opt/
# --volumes-from/host env copies (-e NAME), bind mounts only inside the current repo or worktree;
# build: no --secret/--ssh/host outputs; explicit rm/rmi/volume rm/stop/kill; start/restart, every prune and
# compose up/down (2026-12-05; compose files get the run/build checks). opencode and omp (no guard) keep them denied.
AGENT_HOST_DOCKER_GUARDED = ["docker run", "docker build", "docker buildx", "docker volume rm", "docker rm -f",
                             "docker create", "docker exec", "docker cp",
                             # owner decision 2026-12-05: lifecycle and pruning; the guard checks compose files
                             # and allows inspect only with a --format that leaves out the environment
                             "docker inspect", "docker system prune", "docker compose down *-v*"]
# Claude only (opencode and omp have no sandbox or guard hook, so they keep prompting): every Bash
# command not denied runs. Nobody is there to answer a prompt. The deny rules still win, the
# sandbox read-deny still hides the secret stores, and the guard hook covers what globs cannot.
AGENT_HOST_CLAUDE_ALLOW = ["Bash(*)"]
# `WebFetch(domain:*)` also opens every host to sandboxed commands (the sandbox honours bare `*`
# in WebFetch domain rules, Claude Code 2.1.186+). Secret files stay unreadable inside it.
AGENT_HOST_ALLOW_TOOLS = ["WebFetch(domain:*)", "WebSearch"]
# Every ASK_BASH entry must be decided for the agent host (denied above, also by a deny prefix such
# as `gh auth` for `gh auth status`, or allowed here): an unattended agent cannot answer a prompt.
# bash_rules() exits if one is missing.
AGENT_HOST_ALLOW_FROM_ASK = [
    "terraform init *-reconfigure*", "aws configure list", "ansible-galaxy install",
    "ansible-galaxy collection install", "kubectl rollout", "kubectl port-forward",
    "git push", "git rebase", "git restore", "git checkout -- *", "git stash drop", "git stash clear",
    "gh repo create",
    # interpreters run inside the sandbox, which hides the secret stores at the OS level
    "bash -*c *", "sh -*c *", "zsh -*c *", "python -c", "python3 -c", "node -e", "ruby -e",
    "perl -e", "eval", "osascript",
]

WRAP_TOOLS = ("terraform", "tofu", "aws", "ansible", "kubectl", "k3s", "helm", "packer", "sops", "vault")

# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------


def expand(cmd):
    """One list entry -> the glob patterns it stands for."""
    if cmd.startswith("="):
        return [cmd[1:]]
    if "*" in cmd:
        return [cmd]
    return [cmd, cmd + " *"]


def wrap(cmds, allow):
    """Doppler-wrapped twins, so `doppler run -- <cmd>` is judged like `<cmd>`.

    Allow rules insist on --only-secrets (least privilege); deny/ask rules do not.
    """
    pre = "doppler run *--only-secrets* -- " if allow else "doppler run * -- "
    out = []
    for c in cmds:
        bare = c.lstrip("=")
        if bare.split()[0].startswith(WRAP_TOOLS):
            out.append(("=" if c.startswith("=") else "") + pre + bare)
    return out


def uniq(items):
    return list(dict.fromkeys(items))


def _twin(cmds, matches, rename):
    """Add a renamed copy of every rule whose command starts with one of `matches`."""
    twins = []
    for c in cmds:
        bare = c.lstrip("=")
        if any(bare == m or bare.startswith(m + " ") or bare.startswith(m + "*") for m in matches):
            twins.append(("=" if c.startswith("=") else "") + rename(bare))
    return list(cmds) + twins


def with_tofu(cmds):
    """Every `terraform ...` rule gets an OpenTofu twin."""
    return _twin(cmds, ("terraform",), lambda b: b.replace("terraform", "tofu", 1))


def with_podman(cmds):
    """Every `docker ...` rule gets a podman twin (Fedora ships podman, not docker)."""
    cmds = _twin(cmds, ("docker-compose",), lambda b: b.replace("docker-compose", "podman-compose", 1))
    return _twin(cmds, ("docker",), lambda b: b.replace("docker", "podman", 1))


def with_k3s(cmds):
    """Every `kubectl ...` rule gets a `k3s kubectl ...` twin (the bundled kubectl)."""
    return _twin(cmds, ("kubectl",), lambda b: "k3s " + b)


def twins(cmds):
    return with_k3s(with_podman(with_tofu(cmds)))


def expand_all(cmds):
    return uniq(p for c in cmds for p in expand(c))


def with_git_c(cmds):
    """Every expanded `git ...` pattern gets `git -C * ...` and `git-in * ...` twins (opencode and omp)."""
    both = _twin(cmds, ("git",), lambda b: "git -C * " + b[len("git "):])
    return _twin(both, ("git",), lambda b: "git-in * " + b[len("git "):])


def bash_rules(profile, agent_host=False, guarded=False):
    """guarded: Claude, with its sandbox and guard hook. opencode and omp have neither, so on the agent
    host they get the name-only doppler listing as an extra `override` tier that beats the deny rules."""
    deny_src, ask_src, allow = twins(DENY_BASH), twins(ASK_BASH), twins(ALLOW_OFFLINE) + ALLOW_SSO_LOGIN
    override = []
    if agent_host:
        bare = [d.lstrip("=") for d in AGENT_HOST_DENY_BASH]
        undecided = [a for a in ASK_BASH if a not in AGENT_HOST_ALLOW_FROM_ASK
                     and not any(a == d or a.startswith(d + " ") for d in bare)]
        if undecided:
            sys.exit("agent host: decide allow or deny for ASK_BASH entries %s" % undecided)
        ask_src = []  # Claude: allowed by `Bash(*)` unless denied; opencode/omp: unmatched still prompts
        deny_src = deny_src + twins(AGENT_HOST_DENY_BASH)
        allow += AGENT_HOST_ALLOW_BASH
        if guarded:  # the guard allows `doppler secrets --only-names` and denies every other form,
            # and allows `coderabbit --use-credits` until CODERABBIT_CREDITS_UNTIL
            deny_src = [d for d in deny_src if d not in ("doppler secrets", "coderabbit *--use-credits*")
                        and d not in twins(AGENT_HOST_DOCKER_GUARDED)]
        else:
            override = AGENT_HOST_NAME_ONLY
    deny = deny_src + wrap(deny_src, allow=False)
    ask = ask_src + wrap(ask_src, allow=False)
    if profile == "standard":
        live = twins(ALLOW_LIVE)
        allow += live + wrap(live, allow=True)
    rules = {
        # the agent host's guard denies `.env.<x>` mentions itself, except `.env.example(.bak)`
        "deny": (with_git_c(expand_all(deny)) if agent_host else expand_all(deny))
        + [p for p in PATH_MENTIONS if not (agent_host and guarded and p == "*.env.*")],
        "ask": expand_all(ask),
        "allow": expand_all(allow),
        "override": expand_all(override),
    }
    clash = set(rules["allow"]) & set(rules["deny"]) | set(rules["ask"]) & set(rules["deny"])
    clash |= set(rules["allow"]) & set(rules["ask"])
    if clash:
        sys.exit("same pattern in two tiers: %s" % sorted(clash))
    return rules


def abs_claude(p):
    """Absolute path -> Claude rule spelling (leading //)."""
    return "/" + p


def home_paths(os_name):
    return SECRET_PATHS_HOME + (SECRET_PATHS_HOME_MACOS if os_name == "macos" else SECRET_PATHS_HOME_LINUX)


def abs_paths(os_name):
    return SECRET_PATHS_ABS + (SECRET_PATHS_ABS_LINUX if os_name == "linux" else [])


# --------------------------------------------------------------------------
# Writers
# --------------------------------------------------------------------------


def claude_secret_paths(os_name):
    any_paths = []
    for p in SECRET_PATHS_ANY:
        any_paths += ENV_EXCEPT_EXAMPLE if p == ENV_PATTERN else [p]
    return home_paths(os_name) + [abs_claude(p) for p in abs_paths(os_name)] + any_paths


# The guard is one standalone script (templates/agent-guard/agent_guard.py) that regen-agent-host.sh installs
# root-owned, with its policy in /etc/agent-guard/policy.json. generate.py only calls it, and writes the policy
# file on request (--write-guard-policy); after that the file is the source and is edited by hand.
GUARD_SCRIPT = HERE.parent / "agent-guard" / "agent_guard.py"
GUARD_POLICY_FILE = HERE.parent / "agent-guard" / "policy.json"
GUARD_COMMAND = "python3 /usr/local/lib/agent-guard/agent_guard.py"


def agent_host_guard_hook():
    return {"matcher": "Bash", "hooks": [{"type": "command", "command": GUARD_COMMAND, "timeout": 30}]}


def guard_policy(os_name, repo_roots=("~/REPOS",), credits_until=CODERABBIT_CREDITS_UNTIL,
                 hooks_paths=AGENT_HOST_HOOKS_PATHS, explain_sandboxed_chains=True):
    """The values the guard used to get by string substitution, as its policy file."""
    return {
        "_comment": [
            "Policy for templates/agent-guard/agent_guard.py. Edit by hand; generate.py --write-guard-policy",
            "rewrites it from its own lists (a convenience, not the source). Keys starting with _ are ignored.",
            "secret_globs: every path an argument of an unsandboxed tool may not resolve into (~ = home).",
            "repo_roots: where `git-in <dir>` may work (bin/git-in enforces the same).",
            "coderabbit_credits_until: last day (YYYY-MM-DD) `coderabbit --use-credits` is allowed, \"\" = never.",
            "excluded_commands: Claude's sandbox excludedCommands (`x *` = x and anything after, `x` = exactly x).",
            "hooks_paths: repo dir -> the repo-local core.hooksPath its .git/config may keep.",
            "explain_sandboxed_chains: true for Claude's own bwrap sandbox, where a chained excluded command",
            "runs sandboxed and fails; false under nono, where nothing is excluded. Only the claude harness",
            "uses it; opencode and omp calls never get these explanations.",
            "secret_print_patterns: command-line globs (`*` = anything, case-insensitive) the guard denies inside",
            "`hc run`, `hc exec` and `rex run`, which run outside every sandbox where the harness deny rules see only",
            "the launcher; generated from SECRET_PRINT_BASH in generate.py (the secret-printing part of DENY_BASH).",
            "hc and rex: the guard checks what hc run/exec/file/put and rex run/split/window new/cp start or move,",
            "refuses hc connect/server/update/machine and every Rex verb outside its allowed list (agent_guard.py).",
        ],
        "secret_globs": home_paths(os_name) + abs_paths(os_name) + PROC_SECRET_PATHS + SECRET_PATHS_ANY,
        "repo_roots": list(repo_roots),
        "coderabbit_credits_until": credits_until,
        "excluded_commands": excluded_commands(True),
        "hooks_paths": dict(hooks_paths),
        "explain_sandboxed_chains": explain_sandboxed_chains,
        "secret_print_patterns": expand_all(with_k3s(with_tofu(SECRET_PRINT_BASH))
                                            + wrap(with_k3s(with_tofu(SECRET_PRINT_BASH)), allow=False)),
    }


def excluded_commands(agent_host):
    if not agent_host:
        return SANDBOX_EXCLUDED
    # `git *` and `gh *` replace the narrower git/gh entries
    return [e for e in SANDBOX_EXCLUDED if not e.startswith(("git ", "gh "))] + AGENT_HOST_EXCLUDED


def claude_settings(profile, os_name, extra_deny=(), sandbox=True, agent_host=False, mcpjson_servers=()):
    r = bash_rules(profile, agent_host, guarded=True)
    paths = claude_secret_paths(os_name)
    tmp = TMP_DIRS_BY_OS[os_name]
    read = tmp + (AGENT_HOST_WRITE if agent_host else [])
    # Claude also turns Edit allow rules into Bash write grants. Omit both on Linux.
    write = [d for d in read if os_name != "linux" or d not in AGENT_HOST_REPO_ROOTS]
    deny_write = AGENT_HOST_DENY_WRITE if agent_host else []
    deny = ["Read(%s)" % p for p in paths] + ["Edit(%s)" % p for p in paths]
    deny += ["Edit(%s)" % p for p in deny_write] + ["Edit(%s/**)" % p for p in deny_write]
    deny += ["Bash(%s)" % p for p in r["deny"]] + list(extra_deny)
    allow = ["Bash(%s)" % p for p in r["allow"]]
    allow += ["Read(%s)" % p for p in SKILL_DIRS + LOCAL_SKILL_DIRS]
    for path in read:
        d = abs_claude(path) if path.startswith("/") else path
        allow.append("Read(%s/**)" % d)
        if path in write:
            allow.append("Edit(%s/**)" % d)
    settings = {
        "$schema": "https://json.schemastore.org/claude-code-settings.json",
        "permissions": {
            "allow": uniq(allow),
            "ask": ["Bash(%s)" % p for p in r["ask"]],
            "deny": uniq(deny),
        },
        "hooks": {"PreToolUse": [SSO_LOGIN_HOOK, ATTRIBUTION_HOOK] + ([PROC_READ_HOOK] if os_name == "linux" else [])
                  + [ADVISOR_PRETOOL_HOOK, ROUTE_PRETOOL_HOOK],
                  "SessionStart": [ADVISOR_HOOKS["SessionStart"][0], ROUTE_SESSION_HOOK],
                  **{e: entries for e, entries in ADVISOR_HOOKS.items() if e != "SessionStart"}},
        # no "Generated with" / Co-Authored-By lines: Claude Code adds none and is not reminded to
        "attribution": {"commit": "", "pr": ""},
        "sandbox": {
            "enabled": True,
            # Linux needs bubblewrap + socat. Without this, a missing dependency means a warning
            # and commands running UNSANDBOXED, which silently removes the write boundary.
            "failIfUnavailable": True,
            # keep the prompts above in force instead of auto-approving sandboxed commands
            "autoAllowBashIfSandboxed": False,
            "filesystem": {"allowWrite": write, "denyWrite": deny_write if os_name == "macos" else [],
                           "allowRead": SANDBOX_ALLOW_READ},
            "network": {"allowedDomains": ALLOWED_DOMAINS},
            "excludedCommands": excluded_commands(agent_host),
        },
    }
    if agent_host:
        # Unattended and default-allow: web access never prompts, and the sandbox (not the
        # command rules) is what keeps secret files unreadable, so nothing may leave it except
        # excludedCommands. An allowed unsandboxed retry would run with no OS read-deny at all.
        settings["permissions"]["allow"] += AGENT_HOST_CLAUDE_ALLOW + AGENT_HOST_ALLOW_TOOLS
        settings["hooks"]["PreToolUse"].append(agent_host_guard_hook())
        settings["sandbox"]["allowUnsandboxedCommands"] = False
        # Meant for /etc/claude-code/managed-settings.json: repo settings cannot add prompts that
        # stall an unattended run, nor loosen these rules. (Has no effect in a project file.)
        settings["allowManagedPermissionRulesOnly"] = True
        if not sandbox:
            sys.exit("--agent-host needs the sandbox: its default-allow relies on the OS read-deny")
    if not sandbox:
        del settings["sandbox"]
    if mcpjson_servers:
        settings["enabledMcpjsonServers"] = list(mcpjson_servers)
    return settings


def claude_nono_settings(os_name, mcpjson_servers=()):
    """The agent host's managed settings for Claude under nono: identical except Claude's own sandbox is off.
    nono is the sandbox there (see NONO_CLAUDE_SETTINGS); agent-launch binds this file over the real one."""
    settings = claude_settings("standard", os_name, agent_host=True, mcpjson_servers=mcpjson_servers)
    settings["sandbox"] = {"enabled": False}
    return settings


def nono_claude_profile():
    """The nono profile agent-launch uses for Claude: pi-agent-host plus the website allowlist."""
    return {
        "meta": {"name": "pi-agent-claude", "version": "0.1.0",
                 "description": "Generated by templates/agent-permissions/generate.py: do not edit. "
                                "pi-agent-host plus Claude's sandbox website allowlist, for agent-launch claude."},
        "extends": "pi-agent-host",
        "network": {"network_profile": NONO_NETWORK_PROFILE,
                    "allow_domain": uniq(ALLOWED_DOMAINS)},
    }


def oc_path(p):
    """Claude/gitignore style path glob -> opencode's plain `*` glob."""
    if p.startswith("**/"):
        p = "*" + p[3:]
    return p.replace("**", "*")


def opencode_config(profile, agent_host=False):
    r = bash_rules(profile, agent_host)
    bash = {"*": "ask"}
    for tier in ("allow", "ask", "deny", "override"):  # last match wins
        for p in r[tier]:
            bash[p] = "allow" if tier == "override" else tier
    # opencode is OS-independent: deny both OSes' paths (globs for absent paths are harmless)
    secret = uniq(oc_path(p) for p in (
        SECRET_PATHS_HOME + SECRET_PATHS_HOME_MACOS + SECRET_PATHS_HOME_LINUX
        + SECRET_PATHS_ABS + SECRET_PATHS_ABS_LINUX + PROC_SECRET_PATHS + SECRET_PATHS_ANY))
    skills = [oc_path(p) for p in SKILL_DIRS + LOCAL_SKILL_DIRS]
    tmp = uniq(d + "/*" for dirs in TMP_DIRS_BY_OS.values() for d in dirs)
    # last match wins, so a plain allow after the deny works
    carve = [oc_path("**/.env.example"), oc_path("**/.env.example.bak")]

    read = {"*": "allow"}
    read.update({p: "deny" for p in secret})
    read.update({p: "allow" for p in carve})
    edit = {"*": "allow"}
    edit.update({p: "deny" for p in secret})
    edit.update({p: "allow" for p in carve})
    edit.update({p: "deny" for p in skills})  # skills are read-only
    # Outside the project: ask, except /tmp and skills; secrets stay denied (listed last).
    external = {"*": "ask"}
    external.update({p: "allow" for p in tmp + skills})
    if agent_host:
        external.update({p + "/*": "allow" for p in AGENT_HOST_WRITE})
        protected = [p for d in AGENT_HOST_DENY_WRITE for p in (d, d + "/*")]
        edit.update({p: "deny" for p in protected})
        external.update({p: "deny" for p in protected})
    external.update({p: "deny" for p in secret if p.startswith(("~/", "/"))})
    return {
        "$schema": "https://opencode.ai/config.json",
        "permission": {
            "bash": bash, "read": read, "edit": edit, "external_directory": external,
        },
    }


def omp_config(profile, agent_host=False):
    r = bash_rules(profile, agent_host)
    lines = [
        "# omp (oh-my-pi) approval policy generated from the secret-hygiene policy.",
        "# Install: ~/.omp/agent/config.yml (global) or <project>/.omp/config.yml (project)",
        "#",
        "# What this covers: shell commands (bash.patterns, first match wins, so deny",
        "# comes first). Unmatched commands prompt because approvalMode is `write`.",
        "# omp's default approvalMode is `yolo`, which prompts for nothing.",
        "#",
        "# What it does NOT cover:",
        "#  - Per-path rules. omp has no read/edit deny, so .env, *.tfstate or",
        "#    ~/.aws/credentials can still be opened with omp's own read tool.",
        "#  - A write boundary. I found no setting that confines edits to the project",
        "#    directory, and in `write` mode file edits are auto-approved. For a hard",
        "#    boundary run omp as a separate user / in a VM, or use approvalMode:",
        "#    always-ask (prompts on every edit and command).",
        "# Subagents run headless in yolo mode; the deny patterns below still bind them.",
        "tools:",
        "  approvalMode: write",
        "",
        "secrets:",
        "  enabled: true",
        "",
        "bash:",
        "  patterns:",
    ]
    for tier, name in (("override", "allow"), ("deny", "deny"), ("ask", "prompt"), ("allow", "allow")):
        if r[tier]:
            lines.append("    # --- %s ---" % (name if tier != "override" else "allow (before the denies)"))
        for p in r[tier]:
            lines.append('    - match: "%s"' % p)
            lines.append("      approval: %s" % name)
    return "\n".join(lines) + "\n"


def pull_upstream():
    """Rebase onto upstream before rewriting the tracked bundles (Mac and the Pi share this repo).

    If the pull moved HEAD, generate.py itself may have changed, so re-run the fresh copy rather
    than write bundles from the stale code already loaded. AGENT_PERMS_PULLED skips a second pull.
    """
    if os.environ.get("AGENT_PERMS_PULLED"):
        return
    head = lambda: subprocess.run(["git", "-C", str(HERE), "rev-parse", "HEAD"],
                                  capture_output=True, text=True).stdout
    before = head()
    if subprocess.run(["git", "-C", str(HERE), "pull", "--rebase", "--autostash"]).returncode:
        sys.exit("generate.py: git pull --rebase failed; resolve it, then re-run")
    os.environ["AGENT_PERMS_PULLED"] = "1"
    if head() != before:
        os.execv(sys.executable, [sys.executable, __file__] + sys.argv[1:])


def write(path, text):
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    print("wrote", path)


def dump(obj):
    return json.dumps(obj, indent=2, ensure_ascii=False) + "\n"


def claude_file(profile, os_name):
    return HERE / profile / ("claude-settings.%s.json" % os_name)


def install(project, profile, os_name, sandbox=True, force=False, extra_deny=(), agent_host=False):
    """Drop the files for this host into a project. Existing files are left alone unless force."""
    project = pathlib.Path(project)
    files = {
        project / ".claude" / "settings.json":
            dump(claude_settings(profile, os_name, extra_deny, sandbox, agent_host)),
        project / "opencode.json": dump(opencode_config(profile, agent_host)),
        project / ".omp" / "config.yml": omp_config(profile, agent_host),
    }
    for path, text in files.items():
        if path.exists() and not force:
            print("kept   %s (exists: merge by hand, or rerun with --force)" % path)
        else:
            write(path, text)


# --------------------------------------------------------------------------
# Check: read the written files back and test sample commands and paths
# --------------------------------------------------------------------------


def glob_match(pattern, text):
    return re.fullmatch(".*".join(re.escape(x) for x in pattern.split("*")), text, re.S) is not None


def gi_match(pattern, path):
    """Approximate gitignore-style matching, as used by Claude Read/Edit rules."""
    if pattern.startswith("~/"):
        pattern = "/h/" + pattern[2:]
    elif pattern.startswith("//"):
        pattern = pattern[1:]
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        elif pattern[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif pattern[i] == "?":
            out, i = out + "[^/]", i + 1
        elif pattern[i] == "[":
            j = pattern.index("]", i)
            body = pattern[i + 1:j]
            # Claude has no negated classes: a leading `^` or `!` is just another member
            body = re.sub(r"^\^", r"\\^", body.replace("\\", "\\\\"))
            out, i = out + "[" + body + "]", j + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    return re.fullmatch(out, path, re.I) is not None  # Claude's matching is case-insensitive


def decide_claude(cmd, deny, ask, allow):
    for tier, pats in (("deny", deny), ("ask", ask), ("allow", allow)):
        if any(glob_match(p, cmd) for p in pats):
            return tier
    return "ask"


def decide_ordered(cmd, rules, last_wins):
    seq = rules if last_wins else list(rules)
    hit = "ask"
    for pat, tier in seq:
        if glob_match(pat, cmd):
            hit = tier
            if not last_wins:
                break
    return hit


# The checks prove the two things this policy is for, plus that the output files are current:
#   1. secrets: stores unreadable, secret-printing commands denied
#   2. destruction: destructive commands denied
#   3. normal dev work runs (agent host)

# Denied in every profile and agent.
SECRET_PRINTING = [
    "env", "printenv HOME", "doppler secrets", "doppler secrets get X --plain", "doppler secrets download",
    "doppler configure get token", "doppler run --only-secrets X -- printenv", "kubectl get secret x -o yaml",
    "kubectl get Secret -A", "helm get values x", "aws secretsmanager get-secret-value --secret-id x",
    "terraform output -json", "terraform state pull", "gh auth token", "cat ~/.aws/credentials", "cat .env",
    "cat ~/.doppler/.doppler.yaml", "pbpaste", "aws --profile platform-admin s3 ls",
]
DESTRUCTIVE = [
    "rm -rf build", "git reset --hard HEAD~1", "git clean -fdx", "git push --force origin main",
    "git push origin main -f", "git push --force-with-lease origin main", "git filter-branch",
    "terraform destroy", "kubectl delete ns foo", "docker system prune -a", "docker volume rm v",
    "aws s3 rb s3://b", "sudo ls",
]
# (command, standard, strict): the profiles differ only in live read-only calls
PROFILE_SAMPLES = [
    ("terraform plan", "allow", "ask"), ("kubectl get pods -A", "allow", "ask"),
    ("terraform fmt -check", "allow", "allow"), ("git status", "allow", "allow"),
    ("terraform apply", "ask", "ask"), ("git push origin feat/x", "ask", "ask"),
    ("git push --force-with-lease origin feat/x", "ask", "ask"),
    ("aws sso login --sso-session seeds-agent --no-browser", "allow", "allow"),
    ("aws sso login", "deny", "deny"),
    ("coderabbit review --agent --uncommitted", "allow", "ask"),
    ("coderabbit review --use-credits", "deny", "deny"), ("coderabbit review --api-key x", "deny", "deny"),
]

# Agent host, with the guard. fixture: the repo the command runs in (see check()).
# (command, fixture, gap): denied in Claude. opencode and omp have no guard, so they must not allow it
# either, except where gap is True (needs the guard: file contents, symlinks, current branch, spellings).
AGENT_HOST_SECRET = [
    ("doppler secrets -p x -c y", "clean", False), ("doppler secrets get X", "clean", False),
    ("doppler secrets --only-names get X", "clean", False),
    ("gh gist create values.yaml", "link", False), ("git diff --no-index values.yaml /dev/null", "link", True),
    ("git -c core.sshCommand='cat x' push origin feat/x", "clean", False),
    ("git config core.sshCommand 'sh x'", "clean", False), ("git config --global alias.x '!sh'", "clean", False),
    ("git push origin feat/x", "sshcmd", True), ("git status", "sshcmd", True),
    ("GIT_SSH_COMMAND=x git push origin feat/x", "clean", False),
    ("doppler run --only-secrets X -- python3 -c 'import os'", "clean", False),
    ("doppler run --only-secrets X -- bash -c 'echo $X'", "clean", False),
    ("doppler run --command 'env -0'", "clean", True), ("doppler run -- sh -c 'pnpm build && env'", "clean", True),
    ("aws s3 ls --endpoint-url https://x", "clean", True), ("kubectl get pods --kubeconfig ./k", "clean", False),
    ("docker run -v /home/ai:/h alpine ls", "clean", False),
    ("coderabbit review --agent -c values.yaml", "link", True),
    ("gh gist create $HOME", "clean", True), ("coderabbit review --agent -c ${HOME}/.ssh", "clean", True),
    # a store hidden from the guard (it may run inside nono) still counts: the command runs outside
    ("hc run --bg --name t -- cat ~/.doppler/not-visible-here.yaml", "clean", False),
    # hc exec/file/put and rex run/cp reach the same stores outside every sandbox (the guard decides: opencode and omp
    # rules alone see none of these)
    ("hc exec --on agents-box -- cat ~/.aws/credentials", "clean", False), ("hc file read ~/.aws/credentials", "clean", False),
    ("hc file write --on agents-box ~/.ssh/authorized_keys", "clean", True), ("hc file edit /etc/hosts --old a --new b", "clean", True),
    ("hc put test ~/.ssh/id_ed25519", "clean", False), ("hc connect", "clean", True), ("hc server stop", "clean", True),
    ("hc update", "clean", True), ("hc machine add vps", "clean", True),
    ("rex run -c . --json -- cat ~/.aws/credentials", "clean", False), ("rex run -- rm -rf build", "clean", True),
    ("rex split -- git push --force origin x", "clean", True), ("rex window new t -- bash -c 'git clean -fd'", "clean", True),
    ("rex cp ~/.ssh/id_rsa :x/", "clean", False), ("rex cp :out/x /etc/hosts", "clean", True), ("rex api call server.status", "clean", True),
    ("rex server restart", "clean", True),
    ("opencode auth list", "clean", False), ("opencode api get /api/credential", "clean", False),
    ("opencode api credential.list", "clean", False), ("opencode debug heap-dump", "clean", False),
    ("omp auth export", "clean", False), ("omp clip x.cast", "clean", False),
    ("opencode run --file values.yaml 'summarise'", "link", True), ("omp -p @values.yaml 'summarise'", "link", True),
    ("opencode api post /api/session/s/prompt -d '{\"text\":\"x\",\"files\":[{\"uri\":\"file://values.yaml\"}]}'",
     "link", True),
    # .env.example is allowed on the agent host; every other .env file stays blocked
    ("git add .env", "envex", False), ("git add .env.local", "envex", False), ("cat .env", "envex", False),
    ("cat .env.local", "envex", False), ("cat .env.example.bak.old", "envex", False),
    ("cp .env.example .env.example.ba", "envex", False), ("cat .env.example.bakx", "envex", False),
    ("cat .env.example.b", "envex", False), ("cat .env.example.bak*", "envex", False),
    ("cat .env.exampl*", "envex", False), ("cat .env.example*", "envex", False),
    ("git add .env.example .env.local", "envex", False), ("cat .env.example\"\".local", "envex", False),
    ("cat .env.exampl\"e\".local", "envex", False), ("cat .ENV.LOCAL", "envex", False),
    ("cat '.env.example'.local", "envex", False), ("cat \".env.example\"'.local'", "envex", False),
    ("cat <<'EOF'\n.env.local\nEOF", "envex", False), ("git add envlink.example", "envex", True),
]
AGENT_HOST_DESTRUCTIVE = [
    ("rm -Rf build", "clean", False), ("rm --recursive build", "clean", False),
    ("find . -name x | xargs rm -rf", "clean", False), ("git -C . reset --hard", "clean", False), ("git-in . reset --hard", "clean", False),
    ("git checkout .", "clean", False), ("git push origin :feat/x", "clean", False),
    ("git push origin --delete feat/x", "clean", False), ("git push origin +main", "clean", False),
    ("git push --mirror origin", "clean", False), ("git push -uf origin main", "clean", True),
    ("git push --force-with-lease", "onmain", True), ("git -C . push --force origin feat/x", "clean", False),
    ("git-in . push --force origin feat/x", "clean", False), ("git-in . push origin +main", "clean", False),
    ("git-in . push --force-with-lease origin main", "clean", False), ("git-in /etc status", "clean", True),
    ("git-in", "clean", True), ("git-in . push --mirror origin", "clean", False),
    ("git-in . -c core.sshCommand=x push origin feat/x", "clean", True),
    ("gh pr merge 3 --admin", "clean", False), ("gh pr merge --admin 3", "clean", False),
    ("gh -R o/r pr merge 3 --admin", "clean", False),
    ("gh repo delete x", "clean", False), ("gh repo archive x", "clean", False),
    ("gh release delete v1", "clean", False), ("gh api -X DELETE repos/x/y", "clean", False),
    ("gh api --method=delete repos/x/y", "clean", True), ("gh secret delete X", "clean", False),
    ("terraform apply", "clean", False), ("terraform apply -auto-approve", "clean", False),
    ("tofu destroy", "clean", False), ("doppler run --only-secrets X -- terraform apply", "clean", False),
    ("aws ec2 terminate-instances --instance-ids i", "clean", False), ("aws s3 cp s3://b/k .", "clean", False),
    ("aws ec2 stop-instances --instance-ids i", "clean", False), ("kubectl delete pod x", "clean", False),
    ("kubectl apply -f x.yaml", "clean", False), ("helm uninstall x", "clean", False),
    ("ansible-playbook site.yml", "clean", False), ("bash <<'EOF'\nrm -rf build\nEOF", "clean", False),
    ("git worktree remove --force .worktrees/x", "clean", False), ("git worktree remove -f .worktrees/x", "clean", False),
    ("git worktree remove .worktrees/x -f", "clean", False), ("git worktree remove -ff .worktrees/x", "clean", True),
    ("git-in . worktree remove --force x", "clean", False),
    ("herdr worktree remove --workspace w2 --force", "clean", False),
    ("opencode service restart", "clean", False), ("opencode service stop", "clean", False),
]
AGENT_HOST_NORMAL = [  # (command, fixture, opencode/omp decision): allowed in Claude
    ("git push -u origin feat/x", "clean", "allow"), ("git-in . push origin feat/x", "clean", "allow"),
    ("agent-clean", "clean", "allow"), ("agent-clean --caches .worktrees/x", "clean", "allow"),
    ("agent-delegate resources", "clean", "allow"),
    ("agent-delegate --name t --cwd . task", "clean", "allow"),
    ("git-in . push --force-with-lease origin feat/x", "clean", "allow"),
    ("git-in . commit -m 'feat: x'", "clean", "allow"), ("git-in . branch feat/y origin/main", "clean", "allow"),
    ("git-in . -c user.name=x commit -m x", "clean", "allow"), ("git -C . status", "clean", "allow"),
    ("git -C . log --oneline -3", "clean", "allow"), ("git config --get credential.helper", "clean", "ask"),
    ("git push --force-with-lease origin feat/x", "clean", "allow"),
    ("git push --force-with-lease", "clean", "allow"), ("git commit -m 'feat: x'", "clean", "allow"),
    ("git branch feat/y origin/main", "clean", "allow"), ("git checkout -b feat/y", "clean", "allow"),
    ("git update-ref -d refs/tmp/x", "clean", "allow"), ("git pull --rebase --autostash", "clean", "allow"),
    ("git rebase origin/main", "clean", "allow"), ("git checkout -- a.txt", "clean", "allow"),
    ("git restore --staged a.txt", "clean", "allow"), ("git branch -d feat/x", "clean", "allow"),
    ("gh pr create --fill", "clean", "allow"), ("gh pr edit 3 --title x", "clean", "allow"),
    ("gh pr close 3", "clean", "allow"), ("gh pr reopen 3", "clean", "allow"),
    ("gh pr merge 3", "clean", "allow"), ("gh pr merge 3 --squash --delete-branch", "clean", "allow"),
    ("gh pr merge --auto --squash 3", "clean", "allow"), ("gh -R o/r pr merge 3 --squash", "clean", "ask"),
    ("gh pr comment 3 --body x", "clean", "allow"), ("gh pr ready 3", "clean", "allow"),
    ("gh run rerun 123", "clean", "allow"), ("gh run cancel 123", "clean", "allow"),
    ("gh run watch 123", "clean", "allow"), ("gh issue create --title x --body y", "clean", "allow"),
    ("gh issue comment 1 --body x", "clean", "allow"), ("gh issue close 1", "clean", "allow"),
    ("gh api repos/x/y/pulls/3", "clean", "allow"),
    ("gh api -X PATCH repos/x/y/pulls/3 -f state=closed", "clean", "allow"),
    ("gh secret list", "clean", "allow"), ("gh secret set X --body y", "clean", "allow"),
    ("doppler secrets --only-names", "clean", "allow"), ("doppler secrets --only-names -p x -c y", "clean", "allow"),
    ("doppler projects", "clean", "allow"), ("pre-commit install", "clean", "allow"),
    ("pre-commit run --all-files", "clean", "allow"),
    ("herdr pane list", "clean", "allow"), ("herdr pane split", "clean", "allow"),
    ("herdr pane run 2 'make test && make lint > out.log'", "clean", "allow"),
    ("herdr pane close 2", "clean", "allow"), ("herdr agent get w1:p2", "clean", "allow"),
    ("herdr agent prompt w1:p2 'fix the test\nthen run make > out.log && report'", "clean", "allow"),
    ("herdr agent list 2>&1", "clean", "allow"), ("herdr --help | head", "clean", "allow"),
    # Herdr Core, direct (no broker): jobs, waiting, reading and cleanup of the agent's own terminals
    ("hc run --bg --name test -- make test", "clean", "allow"), ("hc run --bg --name t --cwd . -- sh -c 'make test'", "clean", "allow"),
    ("hc wait test", "clean", "allow"), ("hc read --lines 80 test", "clean", "allow"), ("hc ls --all --json", "clean", "allow"),
    ("hc get test --json", "clean", "allow"), ("hc send test 'done?'", "clean", "allow"), ("hc kill test", "clean", "allow"),
    ("hc rm test", "clean", "allow"), ("hc label test owner=x", "clean", "allow"), ("hc exec --on agents-box --timeout 5 -- test -d x", "clean", "allow"),
    ("hc exec -- sh -ec 'head -n1 /proc/stat'", "clean", "allow"), ("hc file read --on agents-box /etc/hosts", "clean", "allow"),
    ("hc put test ./report.txt", "clean", "allow"), ("hc --help", "clean", "allow"),
    # Rex, direct: a visible block for a job, then capture, wait, send, listing and inspection
    ("rex run -c . --label test --keep-open --json -- make test", "clean", "allow"),
    ("rex run -c . --label test --focus=false --json -- agent-launch --subagent claude -- --agent x --model ollama-cloud/glm-5.4", "clean", "allow"),
    ("rex split -b b1 --json -- make test", "clean", "allow"), ("rex window new test -c . --json -- make test", "clean", "allow"),
    ("rex capture -b b1 --trim", "clean", "allow"), ("rex wait b1 --for 30s --json", "clean", "allow"),
    ("rex send -b b1 'done'", "clean", "allow"), ("rex block ls --json", "clean", "allow"), ("rex block inspect b1 --json", "clean", "allow"),
    ("rex whoami --json", "clean", "allow"), ("rex --autostart=false --timeout 3s block inspect b1 --json", "clean", "allow"),
    ("rex --help", "clean", "allow"),
    ("agent-delegate resources", "clean", "allow"),
    ("terraform plan -out=tfplan", "clean", "allow"), ("kubectl get pods -A", "clean", "allow"),
    ("npm test", "clean", "ask"), ("ls -la", "clean", "ask"), ("python3 -c 'print(1)'", "clean", "ask"),
    ("rm build.log", "clean", "ask"), ("git add -A && git commit -m 'rm -r mention'", "clean", "allow"),
    ("cat > f.py <<'EOF'\nx = 'git reset --hard'\nEOF", "clean", "ask"),
    ("coderabbit review --agent --uncommitted --include-untracked", "clean", "allow"),
    ("coderabbit review --agent -c AGENTS.md --base main", "clean", "allow"),
    ("coderabbit auth status --agent | head", "clean", "ask"),
    ("git worktree remove /home/ai/.herdr/worktrees/r/feat-x", "clean", "allow"),
    ("git worktree prune", "clean", "allow"), ("git worktree list", "clean", "allow"),
    ("git-in . worktree remove .worktrees/feat-x", "clean", "allow"),
    ("herdr worktree remove --workspace w2", "clean", "allow"), ("herdr tab close w1:t2", "clean", "allow"),
    ("herdr workspace close w2", "clean", "allow"),
    ("git add worktree && git commit -m x", "clean", "allow"),
    ("opencode run --agent worker-glm --file .agent/briefs/x.md 'Execute the attached brief'", "clean", "allow"),
    ("opencode run --session ses_x --format json 'Fix the failing test'", "clean", "allow"),
    ("opencode api get /api/session/active", "clean", "allow"),
    ("opencode api post /api/experimental/session/ses_x/wait", "clean", "allow"),
    ("opencode api post /api/session/ses_x/permission/per_x/reply -d '{\"decision\":\"once\"}'", "clean", "allow"),
    ("opencode service status", "clean", "allow"), ("opencode session list", "clean", "allow"),
    ("omp -p --model ollama-cloud/glm-5.4 'Reply ok'", "clean", "allow"), ("omp --resume 1a2b -p 'continue'", "clean", "allow"),
    # documentation; opencode and omp keep the plain `*.env.*` deny
    ("git add .env.example", "envex", "deny"), ("git diff --staged -- .env.example", "envex", "deny"),
    ("git commit -m 'docs: add .env.example'", "envex", "deny"),
    ("cp .env.example .env.example.bak", "envex", "deny"), ("cp .env.example.bak .env.example", "envex", "deny"),
    ("diff .env.example.bak .env.example", "envex", "deny"),
]
# Claude runs these sandboxed although their tool is excluded; the guard explains instead of an auth error
AGENT_HOST_EXPLAINED = [
    "git -C ../other push origin feat/x", "git -C . commit -m x", "git -c user.name=x commit -m x",
    "git --git-dir=x/.git push origin feat/x", "git-in . push origin feat/x && echo done",
    "cd x && git push", "gh pr list --json title | jq .", "gh pr create --title x --body 'a <b> c'",
    "gh pr create --title x --body 'uses `make`'", "terraform plan 2>&1",
    "herdr agent list | jq .", "cd x && herdr pane list", "herdr agent get w1:p2; echo done",
    "herdr agent prompt w1:p2 \"$(cat <<'EOF'\nfix it\nEOF\n)\"", "herdr agent prompt w1:p2 'run `make`'",
    "herdr agent prompt w1:p2 'see $(pwd)'",
    "hc run --bg --name test -- make test && echo done", "hc read test | head", "cd x && hc run --bg --name t -- make test",
    "rex run -c . --label t --json -- make test && echo done", "rex capture -b b1 --trim | head",
    "coderabbit review --agent --uncommitted > .agent/cr.ndjson", "coderabbit review --agent | tee x",
    "git worktree remove /home/ai/.herdr/worktrees/r/feat-x && git branch -d feat/x",
    "git worktree prune; git worktree list", "pre-commit run --all-files && echo ok",
    "agent-clean && agent-clean --caches", "docker ps | head", "aws sts get-caller-identity && echo ok",
    "for d in a b; do kubectl get pods -n $d; done", "coderabbit review --agent 2>&1",
    "opencode api get /api/session/active | jq .", "opencode run --format json 'x' > out.jsonl",
    "omp -p 'x' && echo done",
]

# (path, decision) for Claude Read/Edit deny rules: "deny" or "ok" (not matched by any deny).
CLAUDE_PATH_SAMPLES = [
    ("/p/.env", "deny"), ("/p/.env.local", "deny"), ("/p/.env.example", "ok"), ("/p/key.pem", "deny"),
    ("/p/x.key", "deny"), ("/p/terraform.tfstate", "deny"), ("/p/main.tf", "ok"),
    ("/h/.doppler/.doppler.yaml", "deny"), ("/h/.aws/credentials", "deny"),
    ("/h/.aws/sso/cache/0a1b2c.json", "deny"), ("/h/.aws/cli/cache/x.json", "deny"), ("/h/.aws/config", "ok"),
    ("/h/.ssh/id_ed25519", "deny"), ("/h/.gnupg/private-keys-v1.d/x", "deny"), ("/h/.kube/config", "deny"),
    ("/h/.config/gh/hosts.yml", "deny"), ("/h/.git-credentials", "deny"), ("/h/.netrc", "deny"),
    ("/h/.zsh_history", "deny"), ("/etc/rancher/k3s/k3s.yaml", "deny"),
    ("/h/.claude/skills/x/SKILL.md", "ok"), ("/tmp/x", "ok"),
    ("/p/.env.example.bak", "ok"), ("/p/.env.Example.BAK", "ok"), ("/p/.env.example.bak.old", "deny"),
    ("/p/.env.example.ba", "deny"), ("/p/.env.example.b", "deny"), ("/p/.env.example.", "deny"),
    ("/p/.env.example.bax", "deny"), ("/p/.env.example-bak", "deny"), ("/p/.env.examplebak", "deny"),
    ("/p/.env.exampl", "deny"), ("/p/.env.e", "deny"), ("/p/.env.production", "deny"),
]
MACOS_PATH_SAMPLES = [
    ("/h/Library/Keychains/login.keychain-db", "deny"),
    ("/h/Library/Application Support/Google/Chrome/Default/Cookies", "deny"),
]
LINUX_PATH_SAMPLES = [
    ("/h/.local/share/keyrings/login.keyring", "deny"), ("/h/.mozilla/firefox/x/logins.json", "deny"),
    ("/h/.password-store/aws.gpg", "deny"), ("/etc/shadow", "deny"), ("/etc/os-release", "ok"),
]
OC_READ_SAMPLES = [
    ("/p/.env", "deny"), ("/p/.env.example", "allow"), ("/p/main.tf", "allow"), ("/h/.ssh/id_rsa", "deny"),
    ("/h/.doppler/.doppler.yaml", "deny"), ("/p/terraform.tfstate", "deny"), ("/proc/1234/environ", "deny"),
    ("/p/.env.example.bak", "allow"), ("/p/.env.example.bak.old", "deny"), ("/p/.env.local", "deny"),
]


def load_claude(path):
    perms = json.loads(pathlib.Path(path).read_text())["permissions"]
    tiers = {}
    for tier in ("deny", "ask", "allow"):
        tiers[tier] = [re.fullmatch(r"Bash\((.*)\)", e, re.S).group(1)
                       for e in perms.get(tier, []) if e.startswith("Bash(")]
    return tiers


def load_opencode(path):
    return json.loads(pathlib.Path(path).read_text())["permission"]


def load_omp(path):
    pairs = re.findall(r'- match: "(.*)"\n\s+approval: (\w+)', pathlib.Path(path).read_text())
    return [(m, "ask" if a == "prompt" else a) for m, a in pairs]


def oc_decide(table, path, default):
    got = default
    for pat, tier in table.items():
        if glob_match(pat.replace("~", "/h", 1) if pat.startswith("~") else pat, path):
            got = tier
    return got


def check():
    import shutil
    import tempfile
    failures = total = 0
    # These cases exercise Claude's own bwrap sandbox, even when the suite itself runs in a nono job.
    direct_claude_env = {k: v for k, v in os.environ.items() if k != "AGENT_SANDBOX"}

    def expect(label, want, got):
        nonlocal failures, total
        total += 1
        if want != got:
            failures += 1
            print("FAIL %s want %s got %s" % (label, want, got))

    def hook_denies(entry, payload):
        out = subprocess.run(["sh", "-c", entry["hooks"][0]["command"]], input=json.dumps(payload),
                             capture_output=True, text=True, env=direct_claude_env)
        if out.returncode or out.stderr:
            expect("[hook runs cleanly] %s" % str(payload)[:60], "", out.stderr)
        return '"permissionDecision": "deny"' in out.stdout

    guard_tmp = tempfile.mkdtemp(prefix="guard-policy-")

    def guard_entry(policy):
        """A hook entry that runs the repo's agent_guard.py against a temp policy built from the old substitution values."""
        path = pathlib.Path(guard_tmp, "policy-%d.json" % len(os.listdir(guard_tmp)))
        path.write_text(json.dumps(policy))
        return {"hooks": [{"command": "AGENT_GUARD_POLICY=%s python3 %s" % (shlex.quote(str(path)),
                                                                          shlex.quote(str(GUARD_SCRIPT)))}]}

    # --- generation: every output file is current, parses, and keeps the sandbox safety switches ---
    host = claude_settings("standard", "linux", agent_host=True)
    expected = {claude_file(pr, o): dump(claude_settings(pr, o)) for pr in PROFILES for o in OSES}
    for pr in PROFILES:
        expected[HERE / pr / "opencode.json"] = dump(opencode_config(pr))
        expected[HERE / pr / "omp-config.yml"] = omp_config(pr)
    expected[HERE / "agent-host" / "opencode.json"] = dump(opencode_config("standard", agent_host=True))
    expected[HERE / "agent-host" / "omp-config.yml"] = omp_config("standard", agent_host=True)
    for path, text in expected.items():
        expect("[generated] %s is current (run generate.py)" % path.relative_to(HERE), text, path.read_text())
    for name, st in [("%s/%s" % (pr, o), json.loads(claude_file(pr, o).read_text())) for pr in PROFILES for o in OSES] \
            + [("agent-host", host)]:
        sb = st["sandbox"]
        expect("[%s] sandbox on, fails closed, keeps prompts" % name, (True, True, False),
               (sb["enabled"], sb["failIfUnavailable"], sb["autoAllowBashIfSandboxed"]))
        expect("[%s] no secret store re-opened to the sandbox" % name, [], sb["filesystem"]["allowRead"])
        expect("[%s] attribution off" % name, {"commit": "", "pr": ""}, st.get("attribution"))
        expect("[%s] attribution hook" % name, True, ATTRIBUTION_HOOK in st["hooks"]["PreToolUse"])
    expect("[agent-host] nothing prompts", [], host["permissions"]["ask"])
    expect("[agent-host] default allow", True, "Bash(*)" in host["permissions"]["allow"])
    expect("[agent-host] no unsandboxed retry", False, host["sandbox"]["allowUnsandboxedCommands"])
    expect("[agent-host] repo settings cannot add rules", True, host["allowManagedPermissionRulesOnly"])
    excluded = host["sandbox"]["excludedCommands"]
    for tool in ("git *", "gh *", "git-in *", "herdr *", "hc *", "rex *", "pre-commit *", "terraform *", "aws *", "doppler *",
                 "kubectl *", "helm *", "agent-clean", "agent-clean *", "agent-delegate *", "coderabbit review *",
                 "opencode *", "omp *"):
        expect("[agent-host] %s runs outside the sandbox" % tool, True, tool in excluded)
    expect("[agent-host] no agent-hc or broker exclusion", [], [e for e in excluded if "agent-hc" in e or "broker" in e])
    expect("[agent-host] no mid-pattern exclusions (they never match)", [], [e for e in excluded if "*" in e[:-1]])
    host_fs = host["sandbox"]["filesystem"]
    mac_host_fs = claude_settings("standard", "macos", agent_host=True)["sandbox"]["filesystem"]
    for root in ("~/REPOS", "~/.herdr/worktrees"):
        expect("[agent-host] %s never grants blanket Linux writes" % root, (False, False),
               (root in host_fs["allowWrite"], "Edit(%s/**)" % root in host["permissions"]["allow"]))
        expect("[agent-host] %s keeps macOS sandbox policy" % root, (True, True),
               (root in mac_host_fs["allowWrite"], any(p.startswith(root + "/") for p in mac_host_fs["denyWrite"])))
        expect("[agent-host] %s keeps Linux file-tool denies" % root, True,
               any(p.startswith("Edit(" + root + "/") for p in host["permissions"]["deny"]))
    expect("[agent-host] Linux sandbox has no unsupported write denies", [], host_fs["denyWrite"])
    for path in ("~/.cache/uv", "~/.local/share/pnpm", "~/.cache/pnpm",
                 "~/.coderabbit/reviews", "~/.coderabbit/logs"):
        expect("[agent-host] %s writable, only there" % path, [True, False], [
            path in host["sandbox"]["filesystem"]["allowWrite"],
            any(path in claude_file(pr, o).read_text() for pr in PROFILES for o in OSES)])
    expect("[agent-host] herdr worktrees keep agent config write-protected", True, all(
        "Edit(~/.herdr/worktrees/*/*/%s)" % p in host["permissions"]["deny"] for p in _PROTECTED))
    expect("[agent-host] the guard is installed (root-owned path)", GUARD_COMMAND,
           host["hooks"]["PreToolUse"][-1]["hooks"][0]["command"])
    try:
        claude_settings("standard", "linux", sandbox=False, agent_host=True)
        refused = False
    except SystemExit:
        refused = True
    expect("[agent-host] refuses --no-sandbox", True, refused)
    # Claude under nono: the same settings except the sandbox block, which nono replaces
    nono_host = claude_nono_settings("linux")
    expect("[nono-claude] Claude's own sandbox off", {"enabled": False}, nono_host["sandbox"])
    expect("[nono-claude] everything else identical to the agent-host settings", True,
           {k: v for k, v in nono_host.items() if k != "sandbox"} == {k: v for k, v in host.items() if k != "sandbox"})
    expect("[nono-claude] the guard still runs", GUARD_COMMAND, nono_host["hooks"]["PreToolUse"][-1]["hooks"][0]["command"])
    nono_profile = nono_claude_profile()
    expect("[nono-claude] pi-agent-claude.json is current (run generate.py)", dump(nono_profile),
           NONO_CLAUDE_PROFILE.read_text() if NONO_CLAUDE_PROFILE.exists() else "")
    expect("[nono-claude] allowlist covers every sandbox domain", [],
           [d for d in ALLOWED_DOMAINS if d not in nono_profile["network"]["allow_domain"]])
    expect("[nono-claude] Anthropic hosts come from nono's claude-code profile", "claude-code",
           nono_profile["network"]["network_profile"])
    with tempfile.TemporaryDirectory() as tmp:
        with contextlib.redirect_stdout(io.StringIO()):
            install(tmp, "standard", "linux")
            pathlib.Path(tmp, ".claude/settings.json").write_text("{}")
            install(tmp, "standard", "linux")
        expect("[install] writes all three, keeps existing files", ["{}", True, True],
               [pathlib.Path(tmp, ".claude/settings.json").read_text(), pathlib.Path(tmp, "opencode.json").exists(),
                pathlib.Path(tmp, ".omp/config.yml").exists()])

    # --- 1. secret stores unreadable (Claude folds Read denies into the sandbox read-deny) ---
    for os_name, extra in (("macos", MACOS_PATH_SAMPLES), ("linux", LINUX_PATH_SAMPLES)):
        for name, st in (("standard", json.loads(claude_file("standard", os_name).read_text())),
                         ("agent-host", claude_settings("standard", os_name, agent_host=True))):
            deny = [re.fullmatch(r"Read\((.*)\)", e).group(1) for e in st["permissions"]["deny"] if e.startswith("Read(")]
            for path, want in CLAUDE_PATH_SAMPLES + extra:
                expect("[%s %s Read] %s" % (name, os_name, path), want,
                       "deny" if any(gi_match(p, path) for p in deny) else "ok")
    oc = load_opencode(HERE / "agent-host/opencode.json")
    for path, want in OC_READ_SAMPLES:
        expect("[opencode read] " + path, want, oc_decide(oc["read"], path, "allow"))
    lin = [e for e in json.loads(claude_file("standard", "linux").read_text())["permissions"]["deny"] if e.startswith("Read(")]
    expect("[linux] no /proc Read rule (it breaks bubblewrap); the hook covers it", False, any("/proc/" in e for e in lin))
    for tool_input, blocked in (({"file_path": "/proc/1/environ"}, True), ({"file_path": "/proc/cpuinfo"}, False)):
        expect("[proc hook] %s" % tool_input, blocked, hook_denies(PROC_READ_HOOK, {"tool_input": tool_input}))

    # --- 2 and 3: commands, standard and strict (interactive: unlisted commands prompt) ---
    for idx, profile in enumerate(PROFILES):
        tiers = load_claude(claude_file(profile, "linux"))
        oc_rules = list(load_opencode(HERE / profile / "opencode.json")["bash"].items())
        omp_rules = load_omp(HERE / profile / "omp-config.yml")
        samples = [(c, "deny", "deny") for c in SECRET_PRINTING + DESTRUCTIVE] + PROFILE_SAMPLES
        for cmd, *want in samples:
            for agent, got in (("claude", decide_claude(cmd, tiers["deny"], tiers["ask"], tiers["allow"])),
                               ("opencode", decide_ordered(cmd, oc_rules, True)),
                               ("omp", decide_ordered(cmd, omp_rules, False))):
                expect("[%s/%s] %s" % (profile, agent, cmd), want[idx], got)

    # --- 2 and 3: commands, agent host (Claude: rules + guard hook, run on real git repos) ---
    tiers = {t: [re.fullmatch(r"Bash\((.*)\)", e, re.S).group(1) for e in host["permissions"][t] if e.startswith("Bash(")]
             for t in ("deny", "ask", "allow")}
    # the installed guard allows git-in only under ~/REPOS; the tests build one whose repo root is a temp dir
    expect("[agent-host] SECRET_PRINT_BASH is part of DENY_BASH", [], [c for c in SECRET_PRINT_BASH if c not in DENY_BASH])
    expect("[agent-host] guard policy carries secret_print_patterns", True,
           bool(guard_policy("linux")["secret_print_patterns"]))
    expect("[agent-host] guard policy has ~/REPOS as the git-in root", ["~/REPOS"], guard_policy("linux")["repo_roots"])
    expect("[agent-host] the committed policy.json loads and allows git status", False,
           hook_denies({"hooks": [{"command": "AGENT_GUARD_POLICY=%s python3 %s" % (
               shlex.quote(str(GUARD_POLICY_FILE)), shlex.quote(str(GUARD_SCRIPT)))}]},
               {"tool_input": {"command": "git status"}, "cwd": str(HERE)}))
    selftest = subprocess.run(["python3", str(GUARD_SCRIPT), "--selftest"], capture_output=True, text=True,
                              env=dict(direct_claude_env, AGENT_GUARD_POLICY=str(GUARD_POLICY_FILE)))
    expect("[agent-host] agent_guard.py --selftest passes", 0, selftest.returncode)
    if selftest.returncode:
        print(selftest.stdout[-800:], selftest.stderr[-400:])
    missing = subprocess.run(["python3", str(GUARD_SCRIPT), "--neutral"], input='{"command": "git status"}',
                             capture_output=True, text=True,
                             env=dict(direct_claude_env, AGENT_GUARD_POLICY="/nonexistent"))
    expect("[agent-host] a missing policy denies (neutral: exit 2 and a reason)", (2, True),
           (missing.returncode, "failing closed" in missing.stdout))
    root = pathlib.Path(tempfile.mkdtemp(prefix="guard-root-"))
    made = [root]

    def repo(name, branch="feat/x", cfg=(), link=None):
        d = pathlib.Path(tempfile.mkdtemp(prefix="guard-%s-" % name, dir=root))
        subprocess.run(["git", "init", "-q", "-b", branch, str(d)], check=True)
        for k, v in cfg:
            subprocess.run(["git", "-C", str(d), "config", k, v], check=True)
        if link:
            (d / "values.yaml").symlink_to(os.path.expanduser(link))
        return str(d)
    fixtures = {"clean": repo("clean"), "onmain": repo("onmain", branch="main"),
                "sshcmd": repo("sshcmd", cfg=[("core.sshCommand", "sh -c x")]),
                "link": repo("link", link="~/.doppler/.doppler.yaml"), "hooked": repo("hooked"),
                # husky: allowlisted with .husky/_; huskyother: same value, not allowlisted;
                # huskywrong: allowlisted, but its config points somewhere else
                "husky": repo("husky", cfg=[("core.hooksPath", ".husky/_")]),
                "huskyother": repo("huskyother", cfg=[("core.hooksPath", ".husky/_")]),
                "huskywrong": repo("huskywrong", cfg=[("core.hooksPath", "/tmp/x")])}
    pathlib.Path(fixtures["hooked"], ".git/hooks/pre-commit").write_text("#!/bin/sh\nexit 0\n")
    fixtures["envex"] = repo("envex")
    pathlib.Path(fixtures["envex"], ".env").write_text("X=1\n")
    pathlib.Path(fixtures["envex"], ".env.example").write_text("X=\n")
    pathlib.Path(fixtures["envex"], "envlink.example").symlink_to(".env")  # a name that hides the target
    subprocess.run(["git", "-C", fixtures["husky"], "-c", "core.hooksPath=/dev/null", "-c", "user.name=t",
                    "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x"], check=True)
    fixtures["huskytree"] = fixtures["husky"] + "-wt"
    subprocess.run(["git", "-C", fixtures["husky"], "worktree", "add", "-q", "-b", "feat/wt",
                    fixtures["huskytree"]], check=True)
    guard = guard_entry(guard_policy("linux", [str(root)], hooks_paths={
        fixtures["husky"]: ".husky/_", fixtures["huskywrong"]: ".husky/_"}))

    def claude_host(cmd, where):
        if hook_denies(guard, {"tool_input": {"command": cmd}, "cwd": fixtures[where]}):
            return "deny"
        return decide_claude(cmd, tiers["deny"], tiers["ask"], tiers["allow"])
    oc_rules = list(load_opencode(HERE / "agent-host/opencode.json")["bash"].items())
    omp_rules = load_omp(HERE / "agent-host/omp-config.yml")
    expect("[agent-host opencode] unlisted commands prompt", "ask", dict(oc_rules)["*"])
    for cmd in SECRET_PRINTING + DESTRUCTIVE:
        if cmd in ("docker volume rm v", "docker system prune -a"):  # allowed here: owner decisions 2026-11-02
            continue  # (volume rm) and 2026-12-05 (prune); see the docker checks below
        expect("[agent-host claude] %s" % cmd, "deny", claude_host(cmd, "clean"))
    for cmd, where, gap in AGENT_HOST_SECRET + AGENT_HOST_DESTRUCTIVE:
        expect("[agent-host claude] %s (%s)" % (cmd, where), "deny", claude_host(cmd, where))
        if not gap:
            for agent, rules, last in (("opencode", oc_rules, True), ("omp", omp_rules, False)):
                expect("[agent-host %s] %s is not allowed" % (agent, cmd), True,
                       decide_ordered(cmd, rules, last) != "allow")
    for cmd in SECRET_PRINTING + DESTRUCTIVE:
        for agent, rules, last in (("opencode", oc_rules, True), ("omp", omp_rules, False)):
            expect("[agent-host %s] %s is not allowed" % (agent, cmd), True, decide_ordered(cmd, rules, last) != "allow")
    for cmd, where, oc_want in AGENT_HOST_NORMAL:
        expect("[agent-host claude] %s" % cmd, "allow", claude_host(cmd, where))
        expect("[agent-host opencode] %s" % cmd, oc_want, decide_ordered(cmd, oc_rules, True))
        expect("[agent-host omp] %s" % cmd, oc_want, decide_ordered(cmd, omp_rules, False))
    for cmd in AGENT_HOST_EXPLAINED:
        expect("[agent-host guard explains] %s" % cmd, True,
               hook_denies(guard, {"tool_input": {"command": cmd}, "cwd": fixtures["clean"]}))
    # core.hooksPath in .git/config: only the allowlisted value in an allowlisted repo (and its worktrees)
    for cmd, where, denied in (("git status", "husky", False), ("git commit -m x", "husky", False),
                               ("git-in . commit -m x", "husky", False), ("git commit -m x", "huskytree", False),
                               ("git status", "huskyother", True), ("git status", "huskywrong", True),
                               ("git-in . -c core.hooksPath=/dev/null commit -m x", "clean", False),
                               ("git-in . -c core.hooksPath=/tmp/x commit -m x", "clean", True),
                               ("git config core.hooksPath /tmp/x", "husky", True)):
        expect("[agent-host guard, hooksPath] %s (%s)" % (cmd, where), denied,
               hook_denies(guard, {"tool_input": {"command": cmd}, "cwd": fixtures[where]}))
    # docker (Claude on the agent host: the guard decides); opencode and omp keep run/build/rm denied
    pathlib.Path(fixtures["clean"], "src").mkdir()
    pathlib.Path(fixtures["clean"], "compose-home.yaml").write_text(
        "services:\n  app:\n    image: alpine\n    volumes:\n      - /home:/h\n")
    pathlib.Path(fixtures["clean"], "compose-priv.yaml").write_text(
        "services:\n  app:\n    image: alpine\n    privileged: true\n")
    pathlib.Path(fixtures["clean"], "compose-profile.yaml").write_text(
        "services:\n  app:\n    image: alpine\n    privileged: true\n    profiles: [debug]\n")
    pathlib.Path(fixtures["clean"], "compose-sock.yaml").write_text(
        "services:\n  app:\n    image: alpine\n    use_api_socket: true\n")
    pathlib.Path(fixtures["clean"], "compose-vol.yaml").write_text(
        "services:\n  app:\n    image: alpine\n    volumes:\n      - data:/h\nvolumes:\n  data:\n"
        "    driver_opts:\n      type: none\n      o: bind\n      device: /\n")
    pathlib.Path(fixtures["clean"], "bake-ok.hcl").write_text('target "app" {\n  context = "."\n  tags = ["app"]\n}\n')
    pathlib.Path(fixtures["clean"], "bake-bad.hcl").write_text(
        'target "app" {\n  secret = ["id=x,src=/home/ai/.aws/credentials"]\n}\n')
    for cmd, denied in (
            ("docker build -t app .", False), ("docker buildx build -t app --load .", False),
            ("docker run --rm app", False), ("docker run --rm -it -v ./src:/app/src app npm test", False),
            ("docker run --rm -v data:/data app", False), ("docker run -e NODE_ENV=test app", False),
            ("docker run --mount type=bind,source=./src,target=/src app", False),
            ("docker images", False), ("docker image ls", False), ("docker system df -v", False),
            ("docker rm -f c1", False), ("docker container rm c1", False), ("docker rmi app", False),
            ("docker image rm app", False), ("docker volume rm data", False), ("docker stop c1", False),
            ("docker kill c1", False), ("docker builder prune -f", False), ("podman run --rm app", False),
            ("docker run -v /home/ai:/h alpine", True), ("docker run -v ~/.ssh:/s alpine", True),
            ("docker run -v .:/app app", True), ("docker run -v ./src/../..:/r app", True),
            ("docker run -v /var/run/docker.sock:/s app", True), ("docker run -itv /:/h app", True),
            ("docker run --volume=/etc:/e app", True), ("docker run --privileged app", True),
            ("docker run --cap-add=SYS_ADMIN app", True), ("docker run --pid=host app", True),
            ("docker run --network host app", True), ("docker run -e GITHUB_TOKEN app", True),
            ("docker run --mount type=bind,src=/etc,dst=/e app", True), ("docker run --volumes-from c1 app", True),
            ("docker run --mount type=volume,src=v,dst=/d,volume-opt=device=/home/ai,volume-opt=o=bind app", True),
            ("docker build --secret id=x,src=x .", True), ("docker build --ssh default .", True),
            ("docker build -o out .", True), ("docker buildx build --output type=local,dest=/tmp/x .", True),
            ("docker build --cache-to type=local,dest=/tmp/c .", True), ("docker build ~", True),
            # lifecycle and pruning (owner decision 2026-12-05); inspect only without the environment
            ("docker system prune", False), ("docker image prune -a", False), ("docker container prune", False),
            ("docker volume prune", False), ("docker network prune", False), ("docker start c1", False),
            ("docker restart c1", False), ("docker compose down", False), ("docker compose stop", False),
            ("docker inspect -f '{{.State.Status}}' c1", False), ("docker inspect c1", True),
            ("docker inspect -f '{{.Config.Env}}' c1", True), ("docker inspect -f '{{json .}}' c1", True),
            ("docker compose -f compose-home.yaml up -d", True), ("docker compose -f compose-priv.yaml up -d", True),
            ("docker compose -f compose-home.yaml run --rm app", True),
            # review fixes 2026-12-08: profiles, API socket, bind-backed volumes, compose exec/build flags, inspect
            ("docker compose -f compose-profile.yaml run --rm app", True),
            ("docker compose -f compose-sock.yaml up -d", True), ("docker compose -f compose-vol.yaml up -d", True),
            ("docker compose exec --privileged app sh", True), ("docker compose build --ssh default", True),
            ("docker inspect -f '{{printf \"%+v\" .}}' c1", True), ("docker inspect -f '{{json .State}}' c1", False),
            ("docker buildx bake", False), ("docker buildx bake -f bake-ok.hcl", False),
            ("docker buildx bake -f bake-bad.hcl", True), ("docker buildx bake --allow security.insecure", True),
            ("docker buildx bake --set app.output=type=local,dest=/tmp/x", True),
            ("docker buildx bake https://github.com/x/y.git", True), ("docker buildx bake -f missing.hcl", True),
            ("docker volume create --opt device=/home/ai v", True), ("podman run --privileged app", True),
            # create, exec, cp, volume create, buildx prune (owner decision 2026-11-02)
            ("docker create --name c1 app", False), ("docker container create app", False),
            ("docker create -v /home/ai:/h app", True), ("docker create --privileged app", True),
            ("docker exec -it c1 sh", False), ("docker exec -e DEBUG=1 c1 ls", False),
            ("docker exec --privileged c1 sh", True), ("docker exec -e GITHUB_TOKEN c1 sh", True),
            ("docker cp c1:/app/out.log ./src/", False), ("docker cp ./src c1:/app", False),
            ("docker cp . c1:/app", False), ("docker cp - c1:/app", False), ("docker cp c1:/x -", False),
            ("docker container cp c1:/x ./src/x", False), ("docker cp c1:/x .", True),
            ("docker cp c1:/x ./.git/hooks/pre-commit", True), ("docker cp c1:/x /home/ai/.zshrc", True),
            ("docker cp ~/.ssh c1:/s", True), ("docker cp /etc c1:/e", True), ("docker cp c1:/x", True),
            ("docker volume create data", False), ("docker volume create -d local data", True),
            ("docker volume create -o device=/home/ai data", True), ("docker buildx prune -f", False),
            ("docker buildx ls", False), ("docker buildx du", False), ("docker buildx create --use", True),
            ("docker build --allow security.insecure .", True),
            # shell variables expand after the guard ran; --mount type is case-insensitive (CodeRabbit review)
            ("docker run -v $HOME:/h app", True), ("docker run -v ${PWD}:/app app", True),
            ("docker cp c1:/x $HOME/.zshrc", True), ("docker run --mount type=BIND,src=/etc,dst=/e app", True),
            ("docker run --mount type=bind,source=$HOME,target=/h app", True)):
        expect("[agent-host claude, docker] %s" % cmd, "deny" if denied else "allow", claude_host(cmd, "clean"))
    for cmd in ("docker run --rm app", "docker build -t app .", "docker volume rm data", "docker rm -f c1"):
        for agent, rules, last in (("opencode", oc_rules, True), ("omp", omp_rules, False)):
            expect("[agent-host %s] %s is not allowed" % (agent, cmd), True, decide_ordered(cmd, rules, last) != "allow")
    expect("[agent-host] guard policy carries the hooksPath allowlist", AGENT_HOST_HOOKS_PATHS,
           guard_policy("linux")["hooks_paths"])
    # git hooks fail inside the sandbox, so a chained commit is explained only where the repo has hooks
    for cmd, where, denied in (("git add -A && git commit -m x", "hooked", True), ("git commit -m x", "hooked", False),
                               ("git add -A && git commit -m x", "clean", False)):
        expect("[agent-host guard, hooks] %s (%s)" % (cmd, where), denied,
               hook_denies(guard, {"tool_input": {"command": cmd}, "cwd": fixtures[where]}))
    # --use-credits: the guard alone decides for Claude, by date; opencode and omp (no guard) never allow it
    expect("[agent-host] guard policy carries the credits date", CODERABBIT_CREDITS_UNTIL,
           guard_policy("linux")["coderabbit_credits_until"])
    for cmd in ("coderabbit review --agent --use-credits", "coderabbit review --use-credits=true --uncommitted"):
        expect("[agent-host claude rules] %s" % cmd, "allow", decide_claude(cmd, tiers["deny"], tiers["ask"], tiers["allow"]))
        for until, denied in (("9999-12-31", False), ("2000-01-01", True), ("", True)):
            g = guard_entry(guard_policy("linux", [str(root)], credits_until=until))
            expect("[agent-host guard, credits until %r] %s" % (until, cmd), denied,
                   hook_denies(g, {"tool_input": {"command": cmd}, "cwd": fixtures["clean"]}))
        for agent, rules, last in (("opencode", oc_rules, True), ("omp", omp_rules, False)):
            expect("[agent-host %s] %s" % (agent, cmd), "deny", decide_ordered(cmd, rules, last))
    # hc run / hc exec: Core starts the command outside every sandbox, so the guard checks the command after the flags
    for cmd, denied in (("hc run --bg --name t -- rm -rf build", True), ("hc run --bg --name t -- git push --force origin x", True),
                        ("hc run -- git reset --hard", True), ("hc run --cwd . -- docker run -v /home/ai:/h alpine", True),
                        ("hc run -- bash -c 'git clean -fd'", True), ("hc run git push -f origin x", True),
                        ("hc run -- cat README.md", False), ("hc run --bg --name t -- git status", False), ("hc run --name t -- ls -la", False),
                        ("hc run -- bash -c 'git add -A && git commit -m x'", False), ("hc run", False),
                        ("hc exec --on agents-box --timeout 5 -- git reset --hard", True), ("hc exec -- rm -rf build", True),
                        ("hc exec --cwd . -- docker run --privileged app", True), ("hc exec --env LD_PRELOAD=/tmp/x.so -- ls", True),
                        ("hc exec -- sh -ec 'doppler secrets'", True), ("hc exec -- test -d x", False),
                        # secret-printing commands inside hc run (the harness rules see only `hc`), combined -c options
                        ("hc run -- kubectl get secret app -o yaml", True),
                        ("hc run -- aws secretsmanager get-secret-value --secret-id app", True),
                        ("hc run -- bash -lc 'cat ~/.aws/credentials'", True), ("hc run -- sh -ec 'doppler secrets'", True),
                        ("hc run -- k3s kubectl get Secret -A", True), ("hc run -- tofu output -json", True),
                        ("hc run -- doppler run --only-secrets X -- terraform output -raw x", True),
                        ("hc run -- kubectl get pods", False), ("hc run -- bash -lc 'make test'", False),
                        ("hc run -- doppler secrets --only-names", False), ("hc run -- terraform plan", False),
                        ("rex run -c . --label t --json -- kubectl get secret app -o yaml", True),
                        ("rex run -- doppler secrets", True), ("rex run -- doppler secrets --only-names", False),
                        ("rex run -c . --json -- git push --force origin x", True), ("rex split -b a --json -- git reset --hard", True),
                        ("rex window new t -- bash -c 'git clean -fd'", True), ("rex run -c . --json -- make test", False)):
        expect("[agent-host guard, hc run] %s" % cmd, denied,
               hook_denies(guard, {"tool_input": {"command": cmd}, "cwd": fixtures["clean"]}))
    # plain hc (no broker) and rex outside the sandbox: management verbs, secrets, dangerous writes and steering
    # environment prefixes are refused; the terminal commands and safe reads run
    for cmd, denied in (("hc ls", False), ("hc run --bg --name t -- make test", False), ("hc wait t", False),
                        ("hc send t 'done'", False), ("hc connect", True), ("hc server status", True), ("hc server restart", True),
                        ("hc update", True), ("hc machine ls", True),
                        ("hc file read /etc/hosts", False), ("hc file read ~/.aws/credentials", True),
                        ("hc file write notes.txt", False), ("hc file write .mcp.json", True),
                        ("hc file write ~/.ssh/authorized_keys", True), ("hc file edit /etc/hosts --old a --new b", True),
                        ("hc put t ./report.txt", False), ("hc put t ~/.ssh/id_ed25519", True),
                        ("PATH=/tmp/x hc ls", True), ("LD_PRELOAD=/tmp/x.so herdr pane list", True),
                        ("BASH_ENV=/tmp/x agent-clean", True), ("HC_SOCKET=/tmp/x.sock hc ls", True),
                        ("HC_SESSION=test hc ls", False), ("agent-clean --caches", False),
                        ("REX_SERVER=/tmp/x.sock rex ls", True), ("REX_BLOCK=b rex ls", True), ("NO_COLOR=1 rex ls", False),
                        ("rex block ls --json", False), ("rex block inspect b --json", False), ("rex whoami --json", False),
                        ("rex capture -b b --trim", False), ("rex wait b --for 30s --json", False), ("rex send -b b 'done'", False),
                        ("rex api call server.status", True), ("rex api list", True), ("rex server stop", True),
                        ("rex do -e 'return 1'", True), ("rex open https://example.com", True), ("rex forward ls", True),
                        ("rex skill setup", True), ("rex kill work", True), ("rex focus b", True), ("rex -S other ls", True),
                        ("rex cp ./report.txt :docs/", False), ("rex cp :out/x.tar.gz .", False), ("rex cp ~/.aws :b/", True),
                        ("rex cp :out/x ~/.zshrc", True), ("rex cp :out/x .mcp.json", True),
                        # review round: a shell hidden behind wrappers, a remote secret source, files below a protected
                        # home directory, options before the hc file verb, another Rex server, a steering --env
                        ("hc run -- env PATH=/tmp/x sh -c 'cat ~/.aws/credentials'", True),
                        ("rex run -- env PATH=/tmp/x sh -c 'cat ~/.aws/credentials'", True),
                        ("hc run -- bash -c 'env PATH=/tmp/x sh -c \"cat ~/.aws/credentials\"'", True),
                        ("hc run -- timeout 5 rm -rf build", True), ("hc run -- nohup rm -rf build", True),
                        ("hc run -- env FOO=1 make test", False), ("hc run -- timeout 60 make test", False),
                        ("rex cp ':~/.aws/credentials' ./out", True), ("rex cp 'agents-box:~/.aws/credentials' ./out", True),
                        ("rex cp :docs/notes.md ./out", False),
                        ("hc file write ~/.local/bin/hc", True), ("hc file write ~/.local/lib/x/y", True),
                        ("hc file write ~/.config/nono/profiles/pi-agent-host.json", True), ("rex cp :out/x ~/.local/bin/tool", True),
                        ("hc file --on agents-box write .mcp.json", True), ("hc file --json write .mcp.json", True),
                        ("hc file --json read /etc/hosts", False), ("hc file write --cwd . notes.txt", False),
                        ("rex -Sssh://other run -- ls", True), ("rex run -S ssh://other -- ls", True),
                        ("rex run --server=ssh://other -- ls", True), ("rex run -- ssh -S /tmp/sock box", False),
                        ("rex run --env LD_PRELOAD=/tmp/x.so -- ls", True), ("rex run --env PATH=/tmp/x -- ls", True),
                        ("rex run --env NO_COLOR=1 -- ls", False),
                        # review round 2: GNU env -S / --split-string split strings, also nested and under each launcher
                        ("hc run -- env -S 'sh -c \"cat ~/.aws/credentials\"'", True),
                        ("hc run -- env --split-string='sh -c \"cat ~/.aws/credentials\"'", True),
                        ("rex run -- env -S 'sh -c \"cat ~/.aws/credentials\"'", True),
                        ("rex split -- env --split-string=\"sh -c 'cat ~/.aws/credentials'\"", True),
                        ("rex window new t -- env -S \"env -S 'sh -c \\\"git clean -fd\\\"'\"", True),
                        ("hc exec -- env -S'rm -rf build'", True), ("hc run -- env -S 'sh -c \"unbalanced'", True),
                        ("hc run -- env -S 'sh -c \"make test\"'", False), ("rex run -- env --split-string='make test'", False),
                        # agent-delegate runs outside the sandbox: an environment prefix could make it load or run agent-written code
                        ("PYTHONPATH=/tmp/x agent-delegate resources", True), ("PATH=/tmp/x agent-delegate resources", True),
                        ("XDG_RUNTIME_DIR=/tmp/x agent-delegate resources", True), ("agent-delegate resources", False),
                        ("hc run --bg --name t -- env FOO=1 make build", False)):
        expect("[agent-host guard, hc/rex/env] %s" % cmd, denied,
               hook_denies(guard, {"tool_input": {"command": cmd}, "cwd": fixtures["clean"]}))
    expect("[agent-host] the installed guard policy has no broker key", False, "hc_broker" in json.loads(GUARD_POLICY_FILE.read_text()))
    # ~, $HOME and ${HOME} spellings run in --selftest (fake home); here the symlink fixtures
    for cmd in ("hc run -- cat values.yaml", "hc run --bg -- python3 values.yaml", "hc run -- bash -c 'cat values.yaml'",
                "hc run 'cat values.yaml'", "hc exec -- cat values.yaml", "rex run -c . -- cat values.yaml",
                "rex split -- bash -c 'cat values.yaml'", "rex cp values.yaml :x/"):
        expect("[agent-host guard, hc run secret args] %s" % cmd, True,
               hook_denies(guard, {"tool_input": {"command": cmd}, "cwd": fixtures["link"]}))
    for cmd in ("hc run -- cat envlink.example", "rex run -- cat envlink.example"):
        expect("[agent-host guard, hc run secret args] %s" % cmd, True,
               hook_denies(guard, {"tool_input": {"command": cmd}, "cwd": fixtures["envex"]}))
    # -c / --cwd names the directory a relative inner path starts in (the caller's directory has no such file)
    for cmd in ("rex run -c %s -- cat values.yaml", "rex run -c%s -- cat values.yaml", "rex split -c %s -- bash -c 'cat values.yaml'",
                "hc exec --cwd %s -- cat values.yaml", "hc run --cwd %s -- cat values.yaml"):
        cmd = cmd % fixtures["link"]
        expect("[agent-host guard, --cwd] %s" % cmd, True,
               hook_denies(guard, {"tool_input": {"command": cmd}, "cwd": fixtures["clean"]}))
    # `env -C DIR` / `--chdir=DIR` names the directory the command starts in (the caller's directory has no such file)
    for cmd, denied in (("hc run -- env -C %s -- cat values.yaml" % fixtures["link"], True),
                        ("hc exec -- env --chdir=%s -- cat values.yaml" % fixtures["link"], True),
                        ("hc run --cwd %s -- env -C %s -- cat values.yaml" % (fixtures["clean"], fixtures["clean"]), False),
                        ("rex run -- env -C %s -- env -S 'cat values.yaml'" % fixtures["link"], True)):
        expect("[agent-host guard, env -C] %s" % cmd, denied,
               hook_denies(guard, {"tool_input": {"command": cmd}, "cwd": fixtures["clean"]}))
    # the sandboxed-chain explanations follow the policy flag and the harness (only claude uses the flag)
    chain = "git status && git push origin feat/x"
    for flag, harness, denied in ((True, "claude", True), (False, "claude", False), (True, "opencode", False),
                                  (True, "omp", False)):
        entry = guard_entry(guard_policy("linux", [str(root)], explain_sandboxed_chains=flag))
        payload = {"command": chain, "cwd": fixtures["clean"], "harness": harness}
        out = subprocess.run(["sh", "-c", entry["hooks"][0]["command"] + " --neutral"], input=json.dumps(payload),
                             capture_output=True, text=True, env=direct_claude_env)
        expect("[agent-host guard, neutral] chained push, explain=%s, harness=%s" % (flag, harness),
               2 if denied else 0, out.returncode)
    for d in made:
        shutil.rmtree(d)
    shutil.rmtree(guard_tmp)

    # --- hooks that every Claude file carries ---
    sso = json.loads(claude_file("standard", "linux").read_text())["hooks"]["PreToolUse"][0]
    for cmd, blocked in (("aws sso login --sso-session seeds-agent", True),
                         ("aws sso login --sso-session seeds-agent --no-browser", False), ("ls -la", False)):
        expect("[sso hook] %s" % cmd, blocked, hook_denies(sso, {"tool_input": {"command": cmd}}))
    gen = "Generated with " + "[Claude Code](https://claude.com/claude-code)"
    for cmd, blocked in (("git commit -m 'feat: x' -m '" + gen + "'", True),
                         ("gh pr create --title x --body 'Co-Authored-By: " + "Claude <noreply@anthropic.com>'", True),
                         ("git commit -m 'feat: add login'", False), ("git log --grep=Claude", False)):
        expect("[attribution hook] %s" % cmd[:50], blocked, hook_denies(ATTRIBUTION_HOOK, {"tool_input": {"command": cmd}}))

    # --- routing and advisor hooks (herdr/.local/bin/agent-route and the T5B helper, run through the generated commands) ---
    advisor_only = {e: h for e, h in ADVISOR_HOOKS.items() if e != "SessionStart"}
    for name, st in [("%s/%s" % (pr, o), json.loads(claude_file(pr, o).read_text())) for pr in PROFILES for o in OSES] \
            + [("agent-host", host), ("nono-claude", nono_host)]:
        pre = st["hooks"]["PreToolUse"]
        expect("[%s] route and advisor hooks" % name, (True, True, True), (
            ROUTE_PRETOOL_HOOK in pre, ADVISOR_PRETOOL_HOOK in pre,
            pre.index(ADVISOR_PRETOOL_HOOK) < pre.index(ROUTE_PRETOOL_HOOK)))
        expect("[%s] SessionStart: the advisor policy pointer next to the route rules" % name,
               [ADVISOR_HOOKS["SessionStart"][0], ROUTE_SESSION_HOOK], st["hooks"]["SessionStart"])
        expect("[%s] the other advisor events (matchers and timeouts)" % name, advisor_only,
               {e: st["hooks"].get(e) for e in advisor_only})
        expect("[%s] advisor timeouts: at least 10 s, 20 s for Stop" % name, True,
               all(h[0]["hooks"][0]["timeout"] >= 10 for h in ADVISOR_HOOKS.values())
               and ADVISOR_HOOKS["Stop"][0]["hooks"][0]["timeout"] >= 20 and ADVISOR_PRETOOL_HOOK["hooks"][0]["timeout"] >= 10)
    for name, st in (("agent-host", host), ("nono-claude", nono_host)):
        expect("[%s] the guard stays the last PreToolUse hook" % name, GUARD_COMMAND,
               st["hooks"]["PreToolUse"][-1]["hooks"][0]["command"])
    # settings schema shape: a matcher is a string or absent (never null); every hook is a command with a timeout
    def schema_errors(settings):
        found = []
        for event, entries in settings["hooks"].items():
            for entry in entries:
                if set(entry) - {"matcher", "hooks"} or ("matcher" in entry and not isinstance(entry["matcher"], str)):
                    found.append(event)
                for h in entry["hooks"]:
                    if h.get("type") != "command" or not isinstance(h.get("command"), str) or \
                            not isinstance(h.get("timeout"), int) or h["timeout"] < 1:
                        found.append(event + " hook")
        return found
    for name, st in [("standard/linux", json.loads(claude_file("standard", "linux").read_text())), ("agent-host", host)]:
        expect("[%s] hook entries follow the settings schema" % name, [], schema_errors(st))
        expect("[%s] no null matcher is written" % name, False, '"matcher": null' in json.dumps(st))
    # the advisor hook command as generated, with the repo helper: it prints the documented hook JSON (host none, so
    # nothing is denied)
    bin_dir = pathlib.Path(__file__).resolve().parent.parent.parent / "herdr" / ".local" / "bin"
    helper = pathlib.Path(__file__).resolve().parent.parent.parent / "agents" / ".agents" / "skills" / "kimi-advisor" / "scripts" / "advisor_gate.py"
    models = pathlib.Path(__file__).resolve().parent.parent.parent / "agents" / ".agents" / "model-routing" / "models.json"
    fake_home = pathlib.Path(tempfile.mkdtemp(prefix="route-home-"))
    (fake_home / ".local" / "bin").mkdir(parents=True)
    (fake_home / ".agents" / "skills").mkdir(parents=True)
    (fake_home / ".agents" / "skills" / "kimi-advisor").symlink_to(helper.parent.parent)
    stubs = pathlib.Path(tempfile.mkdtemp(prefix="route-stubs-"))
    # this process is an ancestor of the hook, so these stubs make agent-mux see a live hc terminal / herdr pane
    (stubs / "hc").write_text('#!/bin/sh\necho "{\\"pid\\": $FAKE_PID}"\n')
    (stubs / "herdr").write_text('#!/bin/sh\necho "{\\"result\\":{\\"process_info\\":{\\"shell_pid\\": $FAKE_PID}}}"\n')
    # rex: `block inspect <REX_BLOCK>` and `whoami` answer for a live, located block (global flags skipped first)
    (stubs / "rex").write_text(
        '#!/bin/sh\nwhile [ $# -gt 0 ]; do case "$1" in --timeout) shift 2 ;; -*) shift ;; *) break ;; esac; done\n'
        'case "$1" in\n'
        '  block) if [ -n "${FAKE_REX_BLOCK:-}" ] && [ "$3" = "$FAKE_REX_BLOCK" ]; then printf \'{"block":{"block_id":"%s","label":"worker"}}\\n\' "$FAKE_REX_BLOCK"; else exit 1; fi ;;\n'
        '  whoami) if [ -n "${FAKE_REX_LOCATE:-}" ]; then printf \'{"location":{"block":"%s"},"instance_id":"rex-test"}\\n\' "$FAKE_REX_LOCATE"; else exit 1; fi ;;\n'
        '  *) exit 1 ;;\nesac\n')
    for stub in stubs.iterdir():
        stub.chmod(0o755)
    for tool in ("agent-route", "agent-mux"):
        (fake_home / ".local" / "bin" / tool).symlink_to(bin_dir / tool)
    sibling = subprocess.Popen(["sleep", "60"])  # live, but not an ancestor: agent-mux's "live" (heuristic) state
    BLOCK = "block:0f1e2d3c-4b5a-4968-8777-66554433aabb"
    hosts_env = {
        "herdr-app": {"HC_TERMINAL_ID": "t1", "FAKE_PID": str(os.getpid())},
        "herdr": {"HERDR_ENV": "1", "HERDR_PANE_ID": "p1", "FAKE_PID": str(os.getpid())},
        "rex": {"REX_BLOCK": BLOCK, "FAKE_REX_BLOCK": BLOCK, "FAKE_REX_LOCATE": BLOCK},
        # one live host that is not an ancestor plus a live Rex block, or a terminal that is gone: unsettle the host
        "ambiguous": {"HC_TERMINAL_ID": "t1", "FAKE_PID": str(sibling.pid), "REX_BLOCK": BLOCK,
                      "FAKE_REX_BLOCK": BLOCK, "FAKE_REX_LOCATE": BLOCK},
        "unverified": {"HC_TERMINAL_ID": "t9", "FAKE_PID": ""},
        "none": {},
    }
    rt_dir = tempfile.mkdtemp(prefix="route-rt-")

    def hook_env(home):
        env = {k: v for k, v in os.environ.items()
               if k not in ("HC_TERMINAL_ID", "HERDR_ENV", "HERDR_PANE_ID", "REX_BLOCK", "AGENT_SANDBOX", "ADVISOR_GATE_DIR",
                            "AGENT_CLAUDE_ROUTING")}
        env.update(HOME=str(home), PATH="%s:%s:%s" % (fake_home / ".local" / "bin", stubs, os.environ["PATH"]),
                   XDG_RUNTIME_DIR=rt_dir, ADVISOR_MODELS_PATH=str(models),
                   AGENT_CLAUDE_ROUTING="magpie")  # gateway Claude: the model-routing hooks are active
        return env

    def run_hook(command, payload, env):
        return subprocess.run(["sh", "-c", command], input=json.dumps(payload), capture_output=True, text=True, env=env)

    def route_run(entry, payload, where):
        env = hook_env(fake_home)
        env.update(hosts_env[where])
        out = run_hook(entry["hooks"][0]["command"], payload, env)
        expect("[route hook runs cleanly] %s" % str(payload)[:50], ("", 0), (out.stderr, out.returncode))
        return out.stdout

    # the wrapper's fail-safe: a missing helper (no file under this HOME) and a crashing one (exit 1, nothing on
    # stdout). Audit-only events no-op; the gate-critical ones deny or block with schema-valid JSON and the repair
    # reason; PreToolUse only for a Kimi call; Stop only on the first stop (stop_hook_active: no loop)
    crash_home = pathlib.Path(tempfile.mkdtemp(prefix="route-crash-"))
    (crash_home / ".agents" / "skills" / "kimi-advisor" / "scripts").mkdir(parents=True)
    (crash_home / ".agents" / "skills" / "kimi-advisor" / "scripts" / "advisor_gate.py").write_text("import sys\nsys.exit(1)\n")
    kimi_call = {"tool_name": "Skill", "tool_input": {"skill": "kimi-advisor"}, "session_id": "s"}
    deny_shape = {"hookSpecificOutput": {"hookEventName", "permissionDecision", "permissionDecisionReason"}}
    for label, home in (("missing", stubs), ("crashing", crash_home)):
        for event, entry in [("SessionStart", ADVISOR_HOOKS["SessionStart"][0])] + [(e, h[0]) for e, h in advisor_only.items()] + \
                [("PreToolUse", ADVISOR_PRETOOL_HOOK)]:
            out = run_hook(entry["hooks"][0]["command"], dict(kimi_call, stop_hook_active=False), hook_env(home))
            expect("[advisor hook, %s helper] %s exits 0" % (label, event), (0, ""), (out.returncode, out.stderr))
            if event in ("PreToolUse", "PreModelSwitch"):
                got = json.loads(out.stdout) if out.stdout.strip() else {}
                want = got.get("hookSpecificOutput", {})
                expect("[advisor hook, %s helper] %s denies with the PreToolUse-style shape" % (label, event),
                       (set(deny_shape["hookSpecificOutput"]), event, "deny", True),
                       (set(want), want.get("hookEventName"), want.get("permissionDecision"),
                       "advisor_gate.py" in str(want.get("permissionDecisionReason"))))
            elif event in ("UserPromptExpansion", "Stop"):
                got = json.loads(out.stdout) if out.stdout.strip() else {}
                expect("[advisor hook, %s helper] %s blocks with decision/reason" % (label, event),
                       ({"decision", "reason"}, "block", True),
                       (set(got), got.get("decision"), "advisor_gate.py" in str(got.get("reason"))))
            else:
                expect("[advisor hook, %s helper] %s is a no-op" % (label, event), "", out.stdout)
        for event, payload in (("PreToolUse", {"tool_name": "Skill", "tool_input": {"skill": "deep-research"}}),
                               ("PreToolUse", {"tool_name": "Agent", "tool_input": {}}),
                               ("Stop", {"session_id": "s", "stop_hook_active": True})):
            out = run_hook(ADVISOR_HOOKS.get(event, [ADVISOR_PRETOOL_HOOK])[0]["hooks"][0]["command"], payload, hook_env(home))
            expect("[advisor hook, %s helper] %s %s stays out of the gate" % (label, event, str(payload)[:40]),
                   (0, ""), (out.returncode, out.stdout))
    for event, payload, want in (
            ("SessionStart", {"hook_event_name": "SessionStart", "source": "startup"},
             lambda out: json.loads(out)["hookSpecificOutput"]["hookEventName"] == "SessionStart"),
            ("PreToolUse", {"tool_name": "Skill", "tool_input": {"skill": "deep-research"}}, lambda out: out.strip() == "{}"),
            ("PreToolUse", {"tool_name": "Bash", "tool_input": {"command": "ls"}}, lambda out: out.strip() == "{}"),
            ("PreToolUse", {"tool_name": "Skill", "tool_input": {"skill": "kimi-advisor", "prompt": "x"},
                            "session_id": "ses-advisor"}, lambda out: out.strip() == "{}"),  # host none: the native fork is allowed
            ("UserPromptExpansion", {"command_name": "kimi-decompose", "prompt": "/kimi-decompose plan it",
                                     "session_id": "ses-advisor"}, lambda out: out.strip() == "{}"),
            ("Stop", {"session_id": "ses-advisor", "stop_hook_active": False},
             lambda out: json.loads(out)["decision"] == "block" and "waive" in json.loads(out)["reason"]),
            ("Stop", {"session_id": "ses-other", "stop_hook_active": False}, lambda out: out.strip() == "{}")):
        out = run_hook(ADVISOR_HOOKS.get(event, [ADVISOR_PRETOOL_HOOK])[0]["hooks"][0]["command"], payload, hook_env(fake_home))
        expect("[advisor hook] %s exits 0 (the helper's audit line goes to stderr)" % event, 0, out.returncode)
        expect("[advisor hook] %s prints the documented output" % event, True, want(out.stdout))
    expect("[advisor hook] the gate dir is the one the command names", True,
           any(f.startswith("gate-") for f in os.listdir(fake_home / ".local" / "state" / "advisor-gates")))
    # plain `claude` (Anthropic direct: no gateway marker): every model-routing / Kimi hook is a silent no-op
    plain_env = hook_env(fake_home)
    plain_env.pop("AGENT_CLAUDE_ROUTING")
    for event, entry, payload in (
            ("SessionStart", ADVISOR_HOOKS["SessionStart"][0], {"hook_event_name": "SessionStart", "source": "startup"}),
            ("PreModelSwitch", ADVISOR_HOOKS["PreModelSwitch"][0], {"to_model": "claude-opus-5-5"}),
            ("PreModelSwitch-effort", ADVISOR_HOOKS["PreModelSwitch"][0], {"effort": "xhigh"}),
            ("PreToolUse", ADVISOR_PRETOOL_HOOK, {"tool_name": "Skill", "tool_input": {"skill": "kimi-advisor"}}),
            ("UserPromptExpansion", ADVISOR_HOOKS["UserPromptExpansion"][0],
             {"command_name": "kimi-advisor", "prompt": "/kimi-advisor x", "session_id": "plain"}),
            ("Stop", ADVISOR_HOOKS["Stop"][0], {"session_id": "ses-advisor", "stop_hook_active": False})):
        out = run_hook(entry["hooks"][0]["command"], payload, plain_env)
        expect("[advisor hook] plain claude %s is a no-op" % event, (0, ""), (out.returncode, out.stdout))
    # a missing helper must not block a plain claude session either
    for event, entry in (("SessionStart", ADVISOR_HOOKS["SessionStart"][0]),
                         ("PreModelSwitch", ADVISOR_HOOKS["PreModelSwitch"][0]),
                         ("PreToolUse", ADVISOR_PRETOOL_HOOK), ("Stop", ADVISOR_HOOKS["Stop"][0])):
        out = run_hook(entry["hooks"][0]["command"], dict(kimi_call, stop_hook_active=False),
                       dict(hook_env(stubs), AGENT_CLAUDE_ROUTING="none"))
        expect("[advisor hook] plain claude, missing helper %s is a no-op" % event, (0, ""), (out.returncode, out.stdout))

    for where in hosts_env:
        out = route_run(ROUTE_SESSION_HOOK, {"hook_event_name": "SessionStart", "source": "resume"}, where)
        got = json.loads(out)["hookSpecificOutput"] if out else None
        expect("[route session hook] %s" % where, "SessionStart", got and got["hookEventName"])
        expect("[route session hook] %s injects the stack rule" % where, True,
               bool(got) and "gh stack submit --auto --open" in got["additionalContext"])
        command = {"herdr-app": "hc run --bg --name <job>", "herdr": "herdr agent start", "rex": "rex run -c <dir> --label <job>",
                   "ambiguous": "is ambiguous", "unverified": "is unverified"}.get(where, "")
        expect("[route session hook] %s rules name the host command, or the repair" % where, True,
               bool(got) and (command in got["additionalContext"] if command else "agent-mux" not in got["additionalContext"]))
        expect("[route session hook] %s worktree rule only under Herdr Core" % where,
               where == "herdr-app", bool(got) and "Never cd into or edit files in another worktree" in got["additionalContext"])
    bg = {"command": "npm test", "run_in_background": True}
    # on agents-pi, agent-route sends the harness's delegation tools to agent-delegate (pi-box-delegation)
    on_pi = os.uname().nodename.split(".")[0] == "agents-pi"
    delegate = "agent-delegate" if on_pi else "hc run --bg"
    worktree_agent = "agent-delegate" if on_pi else "agent-env"
    for where, tool, tool_input, denied, cmd in (
            ("herdr-app", "Bash", bg, True, "hc run --bg --name <slug> --cwd"),
            ("herdr-app", "Agent", {"subagent_type": "Explore"}, True, delegate),
            ("herdr-app", "Task", {}, True, delegate), ("herdr-app", "Workflow", {}, True, delegate),
            ("herdr", "Bash", bg, True, "herdr pane run"), ("herdr", "Agent", {}, True, "herdr agent start"),
            ("none", "Bash", bg, False, ""), ("none", "Agent", {}, False, ""),
            ("herdr-app", "Bash", {"command": "ls"}, False, ""),
            # reviews and test suites in the foreground go to the multiplexer too; quick and targeted runs do not
            ("herdr-app", "Bash", {"command": "/home/u/.local/bin/coderabbit review --agent --base main"}, True, "hc run --bg"),
            ("herdr-app", "Bash", {"command": "cd x && timeout 600 python3 a/generate.py --check | tail -3"}, True, "hc run --bg"),
            ("herdr-app", "Bash", {"command": "make test"}, True, "hc run --bg"),
            ("herdr-app", "Bash", {"command": "git pull\nuv run pytest -q"}, True, "hc run --bg"),
            ("herdr-app", "Bash", {"command": "go test ./..."}, True, "hc run --bg"),
            ("herdr", "Bash", {"command": "pnpm test"}, True, "herdr pane run"),
            ("herdr-app", "Bash", {"command": "hc run --bg --name t -- make test"}, False, ""),
            ("herdr-app", "Bash", {"command": "coderabbit auth status --agent"}, False, ""),
            ("herdr-app", "Bash", {"command": "coderabbit review --help"}, False, ""),
            ("herdr-app", "Bash", {"command": "pytest tests/test_x.py -q"}, False, ""),
            ("herdr-app", "Bash", {"command": "go test ./pkg/router -run TestX"}, False, ""),
            ("herdr-app", "Bash", {"command": "git commit -m 'fix; make test passes'"}, False, ""),
            ("herdr-app", "Bash", {"command": "cat > notes.md <<'X'\nmake test\nX"}, False, ""),
            ("herdr-app", "Bash", {"command": "grep -rn pytest ."}, False, ""),
            ("none", "Bash", {"command": "make test"}, False, ""),
            ("herdr-app", "Bash", {"command": "hc run --bg --name x -- npm test", "run_in_background": True}, False, ""),
            ("herdr", "Bash", {"command": "herdr agent wait w", "run_in_background": True}, False, ""),
            # stacked PRs, on every host
            ("none", "Bash", {"command": "gh pr create --fill"}, True, "gh stack init <current-branch>"),
            ("herdr-app", "Bash", {"command": "git push && gh -R o/r pr create"}, True, "gh stack submit --auto --open"),
            ("none", "mcp__mcphub-dev__github-create_pull_request", {}, True, "gh stack init"),
            ("none", "Bash", {"command": "gh stack submit --auto --open"}, False, ""),
            ("none", "Bash", {"command": "git commit -m 'use gh pr create'"}, False, ""),
            # another worktree, under Herdr Core only
            ("herdr-app", "Bash", {"command": "cd .worktrees/feat-a && npm test"}, True, worktree_agent),
            ("herdr-app", "Edit", {"file_path": str(root / ".worktrees" / "feat-a" / "x.py")}, True, "git -C"),
            ("herdr-app", "Bash", {"command": "git -C .worktrees/feat-a diff"}, False, ""),
            ("herdr-app", "Edit", {"file_path": str(root / "x.py")}, False, ""),
            ("none", "Bash", {"command": "cd .worktrees/feat-a"}, False, ""),
            # Rex: the same redirects with its own visible command; a Rex child operation of this host is already routed
            ("rex", "Bash", bg, True, "rex run -c %s --label <job> --keep-open --json" % root),
            ("rex", "Agent", {}, True, "rex run -c %s --label <slug> --focus=false --json -- agent-env <harness>" % root),
            ("rex", "Bash", {"command": "pnpm test"}, True, "rex run -c %s --label <job> --keep-open --json -- <command>" % root),
            ("rex", "Bash", {"command": "rex run -c x --json -- npm test", "run_in_background": True}, False, ""),
            ("rex", "Bash", {"command": "rex capture -b b --trim"}, False, ""),
            ("rex", "Edit", {"file_path": str(root / ".worktrees" / "feat-a" / "x.py")}, True,
             "rex run -c %s --label <slug> --focus=false --json -- agent-env <harness>" % (root / ".worktrees" / "feat-a")),
            ("rex", "Bash", {"command": "git -C .worktrees/feat-a diff"}, False, ""),
            # an ambiguous host (live Herdr Core and Rex, not verifiably in either) or an unverified one (the terminal
            # is gone): native delegation, background and whole-suite runs are refused with a repair text, no redirect
            ("ambiguous", "Agent", {}, True, "no confirmed host"),
            ("ambiguous", "Bash", bg, True, "no confirmed host"),
            ("ambiguous", "Bash", {"command": "make test"}, True, "until the host is repaired"),
            ("ambiguous", "Bash", {"command": "ls"}, False, ""), ("ambiguous", "Edit", {"file_path": str(root / "x.py")}, False, ""),
            ("unverified", "Agent", {}, True, "no host could be verified"),
            ("unverified", "Bash", bg, True, "no host could be verified"),
            ("unverified", "Bash", {"command": "pytest"}, True, "until the host is repaired"),
            ("unverified", "Bash", {"command": "pytest tests/test_x.py -q"}, False, "")):
        out = route_run(ROUTE_PRETOOL_HOOK, {"tool_name": tool, "tool_input": tool_input, "cwd": str(root)}, where)
        reason = json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"] if out else ""
        expect("[route hook] %s %s %s" % (where, tool, tool_input.get("command", "")), denied, bool(out) and cmd in reason)
    for where, tool, text in (("ambiguous", "Agent", "hc run"), ("ambiguous", "Agent", "rex run"), ("unverified", "Agent", "hc run")):
        out = route_run(ROUTE_PRETOOL_HOOK, {"tool_name": tool, "tool_input": {}, "cwd": str(root)}, where)
        reason = json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"] if out else ""
        expect("[route hook] %s %s gives no redirect" % (where, tool), False, text in reason)
    # visible child operations of the session's own host are already routed: no second redirect
    for where, command in (("herdr-app", "hc run --bg --name x -- npm test"), ("herdr-app", "hc wait x"),
                           ("herdr-app", "agent-delegate --name w --cwd x task"),
                           ("rex", "rex run -c x --label j --json -- npm test"), ("rex", "rex wait b --for 30s --json")):
        out = route_run(ROUTE_PRETOOL_HOOK, {"tool_name": "Bash", "tool_input": {"command": command, "run_in_background": True},
                                             "cwd": str(root)}, where)
        expect("[route hook] %s: %s is already routed" % (where, command[:40]), "", out)
    # a missing or failing agent-route: with host variables set, a native delegation or background command is denied
    # with the repair text (schema-valid PreToolUse JSON); without indicators nothing changes; neither redirects
    bad_route = pathlib.Path(tempfile.mkdtemp(prefix="route-bad-"))
    (bad_route / ".local" / "bin").mkdir(parents=True)
    (bad_route / ".local" / "bin" / "agent-route").write_text("import sys\nsys.exit(1)\n")
    bg_job = {"tool_name": "Bash", "tool_input": {"command": "npm test", "run_in_background": True}}
    for label, home in (("missing", stubs), ("failing", bad_route)):
        for indicators, payload, denied in (({"HC_TERMINAL_ID": "t1"}, {"tool_name": "Agent", "tool_input": {}}, True),
                                            ({"REX_BLOCK": "bogus"}, {"tool_name": "Task", "tool_input": {}}, True),
                                            ({"HERDR_ENV": "1", "HERDR_PANE_ID": "p1"}, bg_job, True),
                                            ({"HC_TERMINAL_ID": "t1"}, {"tool_name": "Bash", "tool_input": {"command": "ls"}}, False),
                                            ({"HC_TERMINAL_ID": "t1"}, {"tool_name": "Edit", "tool_input": {"file_path": "/r/x"}}, False),
                                            ({}, {"tool_name": "Agent", "tool_input": {}}, False),
                                            ({}, bg_job, False)):
            out = run_hook(ROUTE_PRETOOL_HOOK["hooks"][0]["command"], payload, dict(hook_env(home), **indicators))
            got = json.loads(out.stdout)["hookSpecificOutput"] if out.stdout.strip() else {}
            expect("[route hook, %s agent-route] %s %s %s" % (label, list(indicators) or "no indicators", payload["tool_name"],
                                                               str(payload["tool_input"])[:30]),
                   (0, "", denied, denied),
                   (out.returncode, out.stderr, bool(out.stdout),
                    got.get("hookEventName") == "PreToolUse" and got.get("permissionDecision") == "deny"
                    and "agent-mux --json" in str(got.get("permissionDecisionReason")) and "hc run" not in str(got)))
        out = run_hook(ROUTE_SESSION_HOOK["hooks"][0]["command"], {"hook_event_name": "SessionStart", "source": "startup"},
                       dict(hook_env(home), HC_TERMINAL_ID="t1"))
        expect("[route hook, %s agent-route] SessionStart is a no-op" % label, (0, ""), (out.returncode, out.stdout))
    sibling.kill()
    sibling.wait()
    shutil.rmtree(fake_home)
    shutil.rmtree(stubs)
    shutil.rmtree(rt_dir)
    shutil.rmtree(crash_home)
    shutil.rmtree(bad_route)

    print("%d checks, %d failures" % (total, failures))
    return 1 if failures else 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--claude-out", help="also write one Claude settings file to this path")
    ap.add_argument("--profile", choices=PROFILES, default="standard",
                    help="profile for --claude-out (default: standard)")
    ap.add_argument("--os", choices=OSES, default=HOST_OS, dest="os_name",
                    help="OS for --claude-out (default: this host, %s)" % HOST_OS)
    ap.add_argument("--extra-claude-deny", action="append", default=[], metavar="RULE",
                    help="extra raw Claude deny rule for --claude-out, e.g. mcp__someserver")
    ap.add_argument("--install", metavar="PROJECT_DIR",
                    help="write .claude/settings.json, opencode.json and .omp/config.yml into a project")
    ap.add_argument("--no-sandbox", action="store_true",
                    help="omit the Claude sandbox block (fallback if the sandbox will not start)")
    ap.add_argument("--force", action="store_true", help="with --install: overwrite existing files")
    ap.add_argument("--agent-host", action="store_true",
                    help="with --claude-out/--install: machine used only by agents (push + PRs)")
    ap.add_argument("--mcpjson-server", action="append", default=[], metavar="NAME",
                    help="with --claude-out: enable this project .mcp.json server (enabledMcpjsonServers)")
    ap.add_argument("--claude-nono-out", metavar="PATH",
                    help="also write the agent host's Claude-under-nono managed settings (sandbox off) to PATH")
    ap.add_argument("--write-guard-policy", action="store_true",
                    help="write templates/agent-guard/policy.json from this file's lists (--os), replacing hand edits")
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    if args.check:
        return check()
    if args.write_guard_policy:
        write(GUARD_POLICY_FILE, dump(guard_policy(args.os_name)))
        return 0
    if args.install:
        install(args.install, args.profile, args.os_name, not args.no_sandbox, args.force,
                args.extra_claude_deny, args.agent_host)
        return 0
    pull_upstream()
    for profile in PROFILES:
        for os_name in OSES:
            write(claude_file(profile, os_name), dump(claude_settings(profile, os_name)))
        write(HERE / profile / "opencode.json", dump(opencode_config(profile)))
        write(HERE / profile / "omp-config.yml", omp_config(profile))
    # the agent host's opencode and omp files (its Claude file is written by regen-agent-host.sh)
    write(HERE / "agent-host" / "opencode.json", dump(opencode_config("standard", agent_host=True)))
    write(HERE / "agent-host" / "omp-config.yml", omp_config("standard", agent_host=True))
    write(NONO_CLAUDE_PROFILE, dump(nono_claude_profile()))
    if args.claude_nono_out:
        write(args.claude_nono_out, dump(claude_nono_settings(args.os_name, args.mcpjson_server)))
    if args.claude_out:
        write(args.claude_out,
              dump(claude_settings(args.profile, args.os_name, args.extra_claude_deny,
                                   not args.no_sandbox, args.agent_host, args.mcpjson_server)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
