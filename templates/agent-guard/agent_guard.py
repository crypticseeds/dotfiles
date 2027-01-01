"""Agent guard: one standalone, harness-neutral command guard for agents (Claude, opencode, omp).

Policy lives in a JSON file, never in this script: $AGENT_GUARD_POLICY, else /etc/agent-guard/policy.json,
else policy.json next to this script. No readable, valid policy means deny (fail closed).

Input (stdin JSON): Claude's PreToolUse payload {tool_input: {command}, cwd}, or the neutral form
{"command": ..., "cwd": ..., "harness": "claude|opencode|omp"}.
Output: by default Claude's hookSpecificOutput JSON (deny only; allow prints nothing). With --neutral:
exit 0 and empty stdout = allow, exit 2 and the reason on stdout = deny. `--selftest` runs built-in samples.

The agent host allows every command its deny rules do not match. Glob rules cannot say "only these
subcommands" or look at files, so this guard covers what they cannot, for two concerns only:
  - secrets: tools that run OUTSIDE the sandbox (excluded_commands) can read every secret store, so
    their arguments may not resolve into one, they may not use a flag that sends credentials
    elsewhere, and git may not be pointed at a program (`-c`, `git config`, local config keys);
    `doppler secrets` only with --only-names;
  - destruction: recursive rm, git reset --hard / clean / history rewrites / force push (except
    --force-with-lease to a branch other than main/master), gh deletes and `pr merge --admin`, and the live
    infrastructure tools (terraform, aws, kubectl, helm, docker) limited to read-only subcommands.
`hc run [flags] -- <cmd>`, `hc exec [flags] -- <cmd>` and `rex run|split|window new [flags] -- <cmd>` (Herdr Core and
Rex start <cmd> outside any sandbox) get the same checks on <cmd>, plus the secret_print_patterns of the policy (the
harness deny rules only see `hc`/`rex`, not the command inside it). `hc file read <path>` may not read a secret store;
`hc file write|edit <path>` and `rex cp` may not write one, agent config or a system path; `hc connect`, `hc server`,
`hc update` and `hc machine` are denied (the raw protocol, the core's lifecycle, its binary, its machines). Rex allows
its read, capture, wait, send, run, split, window and block verbs and denies the rest (api, do, server, open, forward,
kill, ...: REX_ALLOWED).
Accident-level: shell commands that write agent config the sandbox cannot protect (.mcp.json, opencode.json,
.envrc, .omp/, .claude/ except .claude/worktrees/) are denied, so a missing file cannot be planted.
With policy flag explain_sandboxed_chains (Claude's own bwrap sandbox only) it also explains, instead of
letting them fail with an auth error, the commands Claude runs inside the sandbox although their tool is
excluded (in a chain or pipeline, or containing < > ` or $(). herdr's arguments are never checked (owner
decision); the guard only explains herdr calls that would run sandboxed, where its socket is blocked.
The guard only ever denies; what it passes still goes through the permission rules.
"""
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse

# Policy values, set by set_policy() from the policy file (see load_policy).
SECRET_GLOBS = []   # every secret path to deny
REPO_ROOTS = []     # where `git-in <dir>` may work (bin/git-in enforces it too)
CREDITS_UNTIL = ""  # last day (YYYY-MM-DD) `coderabbit --use-credits` is allowed; "" = never
EXCLUDED = []       # the Claude sandbox's excludedCommands
HOOKS_PATHS = {}    # repo dir -> the repo-local core.hooksPath its config may set
EXPLAIN = True      # explain chains that run sandboxed (policy flag, and only for the claude harness)
SECRET_RX = []
SECRET_DIRS = set()
SECRET_PRINT_PATTERNS = []  # command-line globs that print secrets (same semantics as the harness deny rules)
SECRET_PRINT_RX = []

HOME = os.path.expanduser("~")
# excludedCommands that this hook checks (herdr is excluded too, but never checked)
OUTSIDE = {"git", "gh", "pre-commit", "aws", "terraform", "tofu", "kubectl", "helm", "docker", "podman",
           "doppler", "coderabbit", "opencode", "omp"}
# git-in <dir> <git args> (bin/git-in) is the only way to run git in another repo outside the sandbox
OUTSIDE.add("git-in")
# agent-delegate runs outside the sandbox too: no VAR= prefix may steer it (PYTHONPATH, PATH, XDG_RUNTIME_DIR)
OUTSIDE.add("agent-delegate")
# hc and rex run outside the sandbox (their sockets are blocked inside it): check_hc / check_rex below
OUTSIDE.update(("hc", "rex"))
# Claude Code never exempts a git command with one of these global options from the sandbox
GIT_REDIRECT = ("-C", "-c", "--git-dir", "--work-tree")
GIT_READ_SUBS = {"status", "log", "diff", "show", "rev-parse", "rev-list", "ls-files", "ls-tree", "blame",
                 "describe", "cat-file", "show-ref", "grep", "shortlog", "diff-tree", "for-each-ref",
                 "name-rev", "merge-base"}
GIT_CONFIG_READ = {"--get", "--get-all", "--get-regexp", "--list", "-l", "--show-origin", "--show-scope"}
GIT_NETWORK = {"push", "pull", "fetch", "clone", "ls-remote"}
# git subcommands that run repo hooks, which fail inside the sandbox (pre-commit fetches, unix sockets)
GIT_HOOKED = {"commit", "merge", "rebase", "cherry-pick", "am", "revert"}
SEPARATORS = {";", ";;", "&", "&&", "|", "||", "|&", "(", ")"}
SHELL_KEYWORDS = {"do", "then", "else", "elif", "{", "!", "time", "if", "while", "until"}
MAIN = {"main", "master"}

# Live infrastructure: read-only subcommands, per tool ("verb" or "verb sub").
READ = {
    "kubectl": {"get", "describe", "logs", "top", "version", "api-resources", "api-versions", "explain",
                "cluster-info", "events", "wait", "port-forward", "completion", "auth can-i",
                "auth whoami", "rollout status", "rollout history", "config current-context",
                "config get-contexts", "config get-clusters", "config view"},
    "helm": {"list", "ls", "status", "history", "template", "lint", "version", "show", "inspect", "search",
             "pull", "fetch", "completion", "repo list", "repo add", "repo update", "dependency list",
             "dependency build", "dependency update", "dep list", "dep build", "dep update",
             "get notes", "get metadata", "plugin list"},
    # docker is root-equivalent here (the user is in the docker group): `docker run -v ~:/h` reads
    # every secret store, so only reads
    "docker": {"ps", "images", "pull", "logs", "version", "info", "stats", "top", "search", "history",
               "port", "events", "image ls", "image list", "image pull", "image history", "container ls",
               "container list", "container logs", "container top", "container port", "container stats",
               "network ls", "network list", "volume ls", "volume list", "system df", "system info",
               "compose ps", "compose ls", "compose logs", "compose images", "compose version",
               # owner decision 2026-11-02: these are checked by check_docker()
               "run", "build", "buildx build", "builder prune", "rm", "rmi", "container rm", "image rm",
               "volume rm", "stop", "kill", "container stop", "container kill", "create", "container create",
               "exec", "container exec", "cp", "container cp", "volume create", "buildx prune", "buildx ls",
               "buildx du", "buildx inspect", "buildx version", "buildx bake",
               # owner decision 2026-12-05: container lifecycle and pruning. compose up/create/run/build/watch:
               # the compose file is checked like docker run (check_compose); inspect: no environment output
               "start", "restart", "container start", "container restart", "inspect", "container inspect",
               "image inspect", "volume inspect", "network inspect", "container prune", "image prune",
               "volume prune", "network prune", "system prune", "compose up", "compose down", "compose start",
               "compose stop", "compose restart", "compose rm", "compose pull", "compose build", "compose create",
               "compose run", "compose exec", "compose watch", "compose top", "compose port", "compose events"},
    "terraform": {"plan", "init", "validate", "fmt", "version", "-version", "providers", "graph", "get",
                  "state list", "workspace list", "workspace show", "workspace select", "metadata"},
    "doppler": {"run", "projects", "configs", "environments", "secrets", "--version", "-v"},
}
READ["podman"], READ["tofu"] = READ["docker"], READ["terraform"]
# aws: the operation (second positional word) must be a read.
AWS_READ_OPS = re.compile(r"(describe|list|get|head|batch-get|lookup|search|filter-log-events)(-.*)?$")
AWS_READ_EXTRA = {("s3", "ls"), ("logs", "tail"), ("sts", "get-caller-identity"), ("sso", "login"),
                  ("sso", "logout"), ("configure", "list"), ("configure", "list-profiles")}
# gh: deletes, token prints, and things that install or run code (`pr merge --admin` is checked below)
GH_DENY = {"repo delete", "repo archive", "repo rename", "release delete", "secret delete",
           "secret remove", "variable delete", "run delete", "issue delete", "label delete", "workflow run",
           "auth token", "extension", "alias"}

# Global flags that take a value (so the value is not mistaken for the subcommand).
VALUE_FLAGS = {
    "aws": {"--profile", "--region", "--output", "--query", "--color", "--cli-read-timeout",
            "--cli-connect-timeout", "--cli-binary-format"},
    "kubectl": {"-n", "--namespace", "--context", "--cluster", "--user", "--request-timeout", "-v",
                "--v", "-l", "--selector", "-o", "--output", "--as", "--as-group"},
    "helm": {"-n", "--namespace", "--kube-context", "--registry-config", "--repository-cache",
             "--repository-config", "--burst-limit", "--qps"},
    "docker": {"--context", "-c", "--log-level", "-l", "-f", "--file", "-p", "--project-name",
               "--profile", "--env-file", "--project-directory"},
    "gh": {"-R", "--repo"},
    "terraform": set(),
    "doppler": {"-p", "--project", "-c", "--config", "--scope"},
}
VALUE_FLAGS["podman"], VALUE_FLAGS["tofu"] = VALUE_FLAGS["docker"], VALUE_FLAGS["terraform"]

# Flags that send credentials to another host, turn off TLS checks, or run a program unsandboxed.
_K8S = r"--(server|insecure-skip-tls-verify|kubeconfig|certificate-authority|enable-alpha-plugins|enable-exec|enable-helm)(=|$)"
BAD_FLAGS = {
    "aws": r"--(endpoint-url|ca-bundle|no-verify-ssl)(=|$)",
    "kubectl": _K8S + r"|-s$",
    "helm": _K8S + r"|--(post-renderer|kube-apiserver|kube-insecure-skip-tls-verify|kube-ca-file)",
    "docker": r"--config(=|$)|-H$|--host(=|$)",
    "terraform": r"-+plugin-dir(=|$)",
    "doppler": r"--(mount|token|config-dir|fallback)",  # --command: checked like sh -c (2026-12-05)
    "gh": r"--hostname(=|$)",
}
BAD_FLAGS["podman"], BAD_FLAGS["tofu"] = BAD_FLAGS["docker"], BAD_FLAGS["terraform"]
# VAR= prefixes allowed before a tool that runs outside the sandbox (others could point it at a
# config file or plugin the agent wrote). Admin profiles stay denied by the permission rules.
ENV_OK = re.compile(r"(AWS_PROFILE|AWS_REGION|AWS_DEFAULT_REGION|AWS_PAGER|TF_IN_AUTOMATION|TF_INPUT|"
                    r"TF_VAR_\w+|NO_COLOR|PAGER|GIT_PAGER|GH_PAGER|GH_REPO)=.*")
# git config keys that make git run a program. git runs outside the sandbox, and a sandboxed script
# can write a sibling repo's .git/config (Linux ignores the wildcard denyWrite), so these are refused
# on the command line (-c, git config) and in the repo's local config. Repo hooks are NOT covered:
# sandboxed code cannot write .git/hooks (Claude's built-in protection), but tracked hook definitions
# (.pre-commit-config.yaml, .husky/) are ordinary files; see the README trade-offs.
GIT_PROGRAM_KEY = re.compile(
    r"core\.(sshcommand|fsmonitor|pager|editor|askpass|gitproxy|hookspath)|sequence\.editor|"
    r"credential\..*|include\.path|includeif\..*|alias\..*|filter\..*|diff\.external|diff\..*\.(textconv|command)|"
    r"merge\..*\.driver|gpg\.(.*\.)?program|uploadpack\..*|remote\..*\.(uploadpack|receivepack|proxy)|"
    r"(http|https)\..*proxy|url\..*\.(push)?insteadof|.*\.helper", re.I)


class Denied(Exception):
    pass


def deny(why):
    raise Denied("agent host: %s (blocked by the agent-host guard)" % why)


def _regex(glob):
    glob = HOME + glob[1:] if glob.startswith("~/") else glob
    out, i = "", 0
    while i < len(glob):
        if glob.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif glob.startswith("**", i):
            out, i = out + ".*", i + 2
        elif glob[i] == "*":
            out, i = out + "[^/]*", i + 1
        else:
            out, i = out + re.escape(glob[i]), i + 1
    return re.compile(out, re.I)


def set_policy(p):
    global SECRET_GLOBS, REPO_ROOTS, CREDITS_UNTIL, EXCLUDED, HOOKS_PATHS, EXPLAIN, SECRET_RX, SECRET_DIRS
    global SECRET_PRINT_PATTERNS, SECRET_PRINT_RX
    SECRET_GLOBS, REPO_ROOTS = list(p["secret_globs"]), list(p["repo_roots"])
    CREDITS_UNTIL, EXCLUDED = p["coderabbit_credits_until"], list(p["excluded_commands"])
    HOOKS_PATHS, EXPLAIN = dict(p["hooks_paths"]), p["explain_sandboxed_chains"]
    SECRET_RX = [_regex(g) for g in SECRET_GLOBS]
    SECRET_PRINT_PATTERNS = list(p["secret_print_patterns"])
    # `*` matches anything (also across spaces), the rest is literal, the whole line must match; case-insensitive
    # so `kubectl get SECRET` cannot dodge a lower-case pattern
    SECRET_PRINT_RX = [re.compile(".*".join(re.escape(x) for x in g.split("*")), re.S | re.I)
                       for g in SECRET_PRINT_PATTERNS]
    # Directories above each absolute secret path (~/.aws, ~, /): an argument naming one reaches the secret.
    SECRET_DIRS = {os.path.dirname(re.split(r"[*?\[]", HOME + g[1:] if g.startswith("~/") else g)[0])
                   for g in SECRET_GLOBS if g.startswith(("~/", "/"))}


POLICY_TYPES = {"secret_globs": list, "repo_roots": list, "coderabbit_credits_until": str,
                "excluded_commands": list, "hooks_paths": dict, "explain_sandboxed_chains": bool,
                "secret_print_patterns": list}


def policy_path():
    """The env override wins and never falls through: a wrong path must fail, not load another policy."""
    if os.environ.get("AGENT_GUARD_POLICY"):
        return os.environ["AGENT_GUARD_POLICY"]
    for path in ("/etc/agent-guard/policy.json", os.path.join(os.path.dirname(os.path.realpath(__file__)),
                                                              "policy.json")):
        if os.path.isfile(path):
            return path
    return "/etc/agent-guard/policy.json"


def load_policy():
    path = policy_path()
    try:
        with open(path) as f:
            p = json.load(f)
    except (OSError, ValueError) as e:
        raise Denied("agent guard: cannot load policy %s (%s): failing closed" % (path, e))
    bad = [k for k, t in POLICY_TYPES.items() if not isinstance(p.get(k), t)] if isinstance(p, dict) else ["*"]
    if bad:
        raise Denied("agent guard: policy %s is missing or has a wrong type for %s: failing closed"
                     % (path, ", ".join(bad)))
    set_policy(p)


def reaches_secret(real):
    if os.path.basename(real).lower() in (".env.example", ".env.example.bak"):  # docs; a symlink resolves
        return False
    return any(rx.fullmatch(real) for rx in SECRET_RX) or \
        any(d == real or d.startswith(real.rstrip("/") + "/") for d in SECRET_DIRS)


def check_args(tool, args, cwd):
    """No flag that leaks credentials, no argument (or symlink) that resolves into a secret store."""
    for a in args:
        if re.match(BAD_FLAGS.get(tool, r"(?!)"), a):
            deny("flag %s" % a)
        if a.startswith("-out"):  # terraform plan -out=tfplan overwrites, it does not read
            continue
        cands = {a, a.split("=", 1)[-1], re.sub(r"^(fileb?://|@)", "", a.split("=", 1)[-1])}
        # $HOME/.ssh: the shell expands variables after this check, so check the expanded form too
        for cand in cands | {os.path.expandvars(c) for c in cands}:
            if not cand or cand.startswith("-"):
                continue
            p = os.path.join(cwd, os.path.expanduser(cand))
            # The written path counts even when it is not visible here: the guard may run inside a
            # sandbox that hides the store (nono), while the command runs outside it (hc run, opencode
            # shared server). Symlinks are resolved only where they can be seen.
            for real in {os.path.normpath(p)} | ({os.path.realpath(p)} if os.path.lexists(p) else set()):
                if reaches_secret(real) and real != os.path.realpath(cwd):
                    deny("%s resolves into a secret store" % cand)


def positionals(tool, args):
    out, i, flags = [], 0, VALUE_FLAGS.get(tool, set())
    while i < len(args) and len(out) < 2:
        a = args[i]
        if a.startswith("-") and not out and a in READ.get(tool, ()):
            out.append(a)
        elif a.startswith("-"):
            i += 1 if (a in flags and "=" not in a) else 0
        else:
            out.append(a)
        i += 1
    return out


def git_out(cwd, *a):
    r = subprocess.run(["git", "-C", cwd] + list(a), capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else ""


def program_key(key, val=""):
    if key.lower() == "core.fsmonitor" and val.lower() in ("true", "false", ""):
        return False  # the built-in monitor, not a program
    if key.lower() == "core.hookspath" and val == "/dev/null":
        return False  # turns hooks off
    return bool(GIT_PROGRAM_KEY.fullmatch(key))


def allowed_hooks_path(cwd, key, val):
    """core.hooksPath set to the owner-approved repo-local value (husky) of an allowlisted repo; the repo is
    found through the common git dir, so its worktrees are covered wherever they live."""
    if key.lower() != "core.hookspath":
        return False
    common = git_out(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")
    repo = os.path.dirname(os.path.realpath(common)) if common else ""
    return any(repo == os.path.realpath(os.path.expanduser(r)) and val == v for r, v in HOOKS_PATHS.items())


def check_git(args, cwd, wrapped=False):
    """wrapped: the call comes through git-in, so -c is fine (git-in itself runs outside the sandbox)."""
    i, cfg, redirect = 0, [], False
    while i < len(args) and args[i].startswith("-"):
        a = args[i]
        redirect = redirect or a in GIT_REDIRECT or a.startswith(("--git-dir", "--work-tree"))
        if a in ("-c", "-C") and i + 1 < len(args):
            if a == "-c":
                cfg.append(args[i + 1])
            else:
                cwd = os.path.join(cwd, os.path.expanduser(args[i + 1]))
        if a.startswith("--config-env="):
            cfg.append(a.split("=", 1)[1])
        if a.startswith("--exec-path="):
            deny("git --exec-path runs programs from another directory")
        i += 2 if a in ("-C", "-c", "--git-dir", "--work-tree", "--namespace") else 1
    for c in cfg:
        key, _, val = c.partition("=")
        if program_key(key, val):
            deny("git -c %s runs a program outside the sandbox" % key)
    for line in git_out(cwd, "config", "--local", "--list").splitlines():
        key, _, val = line.partition("=")
        if program_key(key, val) and not allowed_hooks_path(cwd, key, val):
            deny("this repo's .git/config sets %s, which would run a program outside the sandbox; "
                 "ask the owner to remove it" % key)
    if i >= len(args):
        return
    sub, rest = args[i], args[i + 1:]
    short = [a for a in rest if re.fullmatch(r"-[A-Za-z]+", a)]
    if redirect and not wrapped and sub not in GIT_READ_SUBS:
        deny("`git %s` with -C, -c, --git-dir or --work-tree always runs inside the sandbox (Claude Code never "
             "exempts those forms), without the doppler token, .git/config writes or network hooks: use "
             "`git-in <repo-dir> <git args>` (`.` for the current repo)" % sub)
    if sub == "config" and not set(rest) & GIT_CONFIG_READ:
        for n, a in enumerate(rest):
            if not a.startswith("-") and program_key(a, (rest[n + 1:] or [""])[0]):
                deny("git config %s runs a program outside the sandbox" % a)
    if sub in ("clean", "filter-branch", "filter-repo"):
        deny("git %s deletes work or rewrites history" % sub)
    if sub == "reset" and "--hard" in rest:
        deny("git reset --hard discards work")
    if sub == "worktree" and rest[:1] == ["remove"] and \
            any(a == "--force" or (a in short and "f" in a) for a in rest):
        deny("git worktree remove --force discards uncommitted work (commit or ask the owner first)")
    if sub in ("checkout", "restore") and "." in rest and "--staged" not in rest:
        deny("git %s . discards every uncommitted change (name the files instead)" % sub)
    if sub == "push":
        for a in rest:
            if (a in ("--force", "--delete", "--mirror", "--prune") or a.startswith(("+", ":", "--receive-pack", "--exec"))
                    or (a in short and ("f" in a or "d" in a))):
                deny("git push %s can delete or overwrite remote work (only --force-with-lease to a "
                     "feature branch is allowed)" % a)
        if any(a.startswith("--force-with-lease") for a in rest):
            refs = [a for a in rest if not a.startswith("-")][1:]
            lease = [a.split("=", 1)[1].split(":")[0] for a in rest if a.startswith("--force-with-lease=")]
            dests = [r.split(":")[-1] for r in refs] + lease or [git_out(cwd, "symbolic-ref", "--short", "HEAD")]
            if any(re.sub(r"^refs/heads/", "", d) in MAIN for d in dests):
                deny("force push to main/master")


# docker/podman (root-equivalent here): run and build flags that reach the host
DOCKER_RUN_DENY = ("--privileged", "--cap-add", "--device", "--device-cgroup-rule", "--security-opt",
                   "--volumes-from", "--cidfile", "--volume-driver", "--runtime")
DOCKER_HOST_NS = ("--pid", "--ipc", "--uts", "--userns", "--cgroupns", "--network", "--net")
DOCKER_BUILD_DENY = ("--secret", "--ssh", "--output", "--build-context", "--iidfile", "--metadata-file",
                     "--allow")  # --allow: entitlements (security.insecure, network.host)


BAKE_FILES = ("docker-bake.json", "docker-bake.override.json", "docker-bake.hcl", "docker-bake.override.hcl",
              "compose.yaml", "compose.yml", "docker-compose.yml", "docker-compose.yaml")
# bake definitions can carry what `docker build` flags may not: secrets, ssh, host outputs, extra contexts
BAKE_RISKY = re.compile(r"\b(secrets?|ssh|outputs?|contexts|entitlements|allow)\b", re.I)


def flag_values(args, longs, short=""):
    """Values of `--long X`, `--long=X` and, with short, `-sX`, `-s X` or a cluster like `-itsX`. Every argument
    is scanned, the container command included: a false match only over-denies."""
    out = []
    for n, a in enumerate(args):
        nxt = args[n + 1] if n + 1 < len(args) else ""
        for f in longs:
            if a == f:
                out.append(nxt)
            elif a.startswith(f + "="):
                out.append(a[len(f) + 1:])
        m = short and re.fullmatch(r"-[itdPq]*%s(.*)" % short, a)
        if m:
            out.append(m.group(1).lstrip("=") or nxt)
    return out


def check_bind(src, root, cwd, what="docker bind mount", volumes=True, writes=True):
    """A host path a container reads (writes=False) or can write: inside the current repo or worktree, and
    a writable one never reaching .git. volumes: a bare name is a named volume, not a path."""
    if re.search(r"[$`]", src):  # the shell expands it after this check, outside the sandbox
        deny("%s %s uses a shell variable or substitution the guard cannot resolve: write the path out"
             % (what, src))
    if not src or (volumes and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", src)):
        return  # anonymous or named volume
    real = os.path.realpath(os.path.join(cwd, os.path.expanduser(src)))
    top = os.path.realpath(root) if root else ""
    if not top or not (real == top or real.startswith(top + "/")):
        deny("%s %s is outside the current repo or worktree" % (what, src))
    if writes and (".git" in os.path.relpath(real, top).split(os.sep) or os.path.isdir(os.path.join(real, ".git"))):
        deny("%s %s reaches .git, where a container could plant a hook that git runs outside the sandbox: "
             "use a subdirectory, or work in a worktree" % (what, src))


COMPOSE_CHECKED = {"up", "create", "run", "build", "watch"}  # these create containers or images from the file


def check_compose(args, cwd):
    """docker compose up/create/run/build/watch: the resolved compose config gets the docker run and build
    checks (bind mounts inside the repo, no privileged/caps/devices/host namespaces, no build secrets).
    Known gap (review 2026-12-08, owner deferred): docker re-reads the compose file at launch, so a file changed
    between this check and the launch (by a job running at the same time) is not what was checked."""
    i = args.index("compose")
    rest = args[i + 1:]
    sub_at = next(n for n, a in enumerate(rest) if a in COMPOSE_CHECKED)
    if rest[sub_at] == "run":  # its own flags work like docker run's
        check_docker(["run"], rest[sub_at:], cwd)
    for a in rest[sub_at:]:  # compose build --ssh/--secret...: the same refusals as docker build
        if any(a == f or a.startswith(f + "=") for f in DOCKER_BUILD_DENY):
            deny("docker compose %s %s passes host secrets or writes to the host" % (rest[sub_at], a))
    try:
        r = subprocess.run(["docker", "compose", *rest[:sub_at], "--profile", "*", "config", "--format", "json"], cwd=cwd,
                           capture_output=True, text=True, timeout=30)
        conf = json.loads(r.stdout) if r.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        conf = None
    if not isinstance(conf, dict):
        deny("docker compose %s: the guard could not read the compose config to check it "
             "(`docker compose config` fails here)" % rest[sub_at])
    root = git_out(cwd, "rev-parse", "--show-toplevel")
    for name, svc in (conf.get("services") or {}).items():
        what = "compose service %s" % name
        if svc.get("privileged"):
            deny("%s is privileged, which gives the container the host" % what)
        if svc.get("use_api_socket"):
            deny("%s sets use_api_socket, which hands the container the docker socket" % what)
        for key in ("cap_add", "devices", "device_cgroup_rules", "security_opt", "volumes_from"):
            if svc.get(key):
                deny("%s sets %s, which reaches the host" % (what, key))
        for key in ("network_mode", "pid", "ipc", "uts", "userns_mode", "cgroup"):
            if str(svc.get(key) or "").startswith("host"):
                deny("%s uses the host %s" % (what, key))
        for v in svc.get("volumes") or []:
            if isinstance(v, dict) and v.get("type") == "bind":
                check_bind(v.get("source") or "/", root, cwd, what + " bind mount", volumes=False,
                           writes=not v.get("read_only"))
        build = svc.get("build")
        if isinstance(build, dict):
            if any(build.get(k) for k in ("secrets", "ssh", "additional_contexts", "entitlements")):
                deny("%s build uses secrets, ssh, extra contexts or entitlements" % what)
            if any("type=local" in str(c) for c in (build.get("cache_to") or []) + (build.get("cache_from") or [])):
                deny("%s build cache_to/cache_from type=local reads or writes host paths" % what)
            if build.get("context") and "://" not in str(build["context"]):
                check_bind(build["context"], root, cwd, what + " build context", volumes=False, writes=False)
    for name, vol in (conf.get("volumes") or {}).items():
        if not isinstance(vol, dict) or vol.get("external"):
            continue
        if vol.get("driver") not in (None, "", "local"):
            deny("compose volume %s uses the %s driver, which the guard cannot check" % (name, vol["driver"]))
        opts = vol.get("driver_opts") or {}
        if opts:  # local driver options can bind any host path (type: none, o: bind, device: /)
            if "bind" in str(opts.get("o", "")) and opts.get("device"):
                check_bind(str(opts["device"]), root, cwd, "compose volume %s" % name, volumes=False)
            else:
                deny("compose volume %s sets driver_opts, which can mount host paths or devices" % name)
    for kind in ("secrets", "configs"):
        for name, item in (conf.get(kind) or {}).items():
            if isinstance(item, dict) and item.get("file"):
                check_bind(item["file"], root, cwd, "compose %s %s" % (kind[:-1], name), volumes=False,
                           writes=False)


def check_docker(pos, args, cwd):
    if pos[:1] == ["compose"]:
        if pos[1:2] and pos[1] in COMPOSE_CHECKED:
            check_compose(args, cwd)
        if pos[1:2] == ["exec"]:  # --privileged and -e NAME, like docker exec
            check_docker(["exec"], args[args.index("exec"):], cwd)
        return
    if pos[:1] == ["inspect"] or pos[1:2] == ["inspect"]:
        # container environments hold secrets (e.g. API keys passed with -e): only a --format without them
        # every {{...}} a plain field path ({{.State.Status}}, {{json .NetworkSettings}}): no functions (printf,
        # range, index) and not the whole object, which print the environment too
        fmt = flag_values(args, ("--format",), "f")
        field = re.compile(r"\{\{\s*(?:json\s+)?\.[A-Za-z][\w.]*\s*\}\}")
        if not fmt or any(re.search(r"Env|Config", f) or re.search(r"\{\{|\}\}", field.sub("", f)) for f in fmt):
            deny("docker inspect prints container environments, which hold secrets: pick fields with --format, "
                 "for example docker inspect -f '{{.State.Status}} {{.NetworkSettings.IPAddress}}' NAME")
    sub = " ".join(pos[:2]) if pos[:1] in (["buildx"], ["builder"], ["container"], ["volume"]) \
        else " ".join(pos[:1])
    sub = sub.replace("container ", "", 1)
    if sub == "volume create" and any(re.fullmatch(r"--(opt|driver)(=.*)?|-[od].*", a) for a in args):
        deny("docker volume create --opt/--driver can bind any host path")
    if sub == "exec":
        if any(a == "--privileged" or a.startswith("--privileged=") for a in args):
            deny("docker exec --privileged gives the container the host")
        for v in flag_values(args, ("--env",), "e"):
            if "=" not in v:
                deny("docker exec -e %s copies a host environment variable into the container (pass NAME=value)" % v)
    if sub == "cp":  # the host side (not `container:path`, not `-` for a tar stream) stays in the repo
        root = git_out(cwd, "rev-parse", "--show-toplevel")
        paths = [a for a in args[args.index("cp") + 1:] if a == "-" or not a.startswith("-")]
        if len(paths) != 2:
            deny("docker cp takes exactly SRC DEST (container:path on one side)")
        for n, a in enumerate(paths):
            if a != "-" and not re.match(r"[A-Za-z0-9][A-Za-z0-9_.-]*:", a):
                check_bind(a, root, cwd, "docker cp host path", volumes=False, writes=n == 1)
    if sub == "buildx bake":
        for a in args:
            if a == "--allow" or a.startswith("--allow=") or "://" in a or a.startswith("git@"):
                deny("docker buildx bake %s: entitlements or a remote definition" % a)
        if any(BAKE_RISKY.search(v.split("=", 1)[0]) for v in flag_values(args, ("--set",))):
            deny("docker buildx bake --set of secrets, ssh, output, contexts or entitlements")
        for f in flag_values(args, ("--file",), "f") or [f for f in BAKE_FILES if os.path.isfile(os.path.join(cwd, f))]:
            try:
                text = open(os.path.join(cwd, os.path.expanduser(f))).read()
            except OSError:
                deny("docker buildx bake: cannot read %s to check it" % f)
            if BAKE_RISKY.search(text):
                deny("docker buildx bake: %s sets secrets, ssh, outputs, contexts or entitlements, which the "
                     "guard cannot check (use docker build)" % f)
    if sub == "create":
        sub = "run"
    if sub in ("build", "buildx build"):
        for a in args:
            if any(a == f or a.startswith(f + "=") for f in DOCKER_BUILD_DENY) or re.fullmatch(r"-o.*", a):
                deny("docker build %s passes host secrets or writes to the host" % a)
        if any("type=local" in v for v in flag_values(args, ("--cache-to", "--cache-from"))):
            deny("docker build --cache-to/--cache-from type=local reads or writes host paths")
    if sub != "run":
        return
    for a in args:
        if any(a == f or a.startswith(f + "=") for f in DOCKER_RUN_DENY):
            deny("docker run %s gives the container the host" % a)
    if "host" in flag_values(args, DOCKER_HOST_NS):
        deny("docker run with a host namespace (--pid/--ipc/--uts/--userns/--cgroupns/--network host)")
    for v in flag_values(args, ("--env",), "e"):
        if "=" not in v:
            deny("docker run -e %s copies a host environment variable into the container (pass NAME=value)" % v)
    root = git_out(cwd, "rev-parse", "--show-toplevel")
    for v in flag_values(args, ("--volume",), "v"):
        check_bind(v.split(":")[0] if ":" in v else "", root, cwd)
    for v in flag_values(args, ("--mount",)):
        kv = {k.lower(): val for k, _, val in (p.partition("=") for p in v.split(","))}
        if any(k.startswith("volume-opt") or k == "volume-driver" for k in kv):
            deny("docker run --mount volume options can bind any host path")
        if kv.get("type", "volume").lower() == "bind":
            check_bind(kv.get("source") or kv.get("src") or "/", root, cwd)


# hc run flags that take a value (`--flag=value` needs no skipping); hc exec: --on, --cwd, --env, --timeout
HC_VALUE_FLAGS = {"--name", "--cwd", "--on", "--label", "--parent", "--timeout"}
HC_EXEC_FLAGS = {"--on", "--cwd", "--env", "--timeout"}
# hc subcommands an agent may not use (hc 0.1.23), with the reason
HC_DENY = {
    "connect": "speaks the raw core protocol over stdin/stdout, which reaches every terminal and method",
    "server": "starts, stops or restarts the core: its lifecycle stays with the owner",
    "update": "swaps the hc binary and restarts",
    "machine": "adds, removes or updates the machines hc reaches over ssh",
}
# hc file write|edit and rex cp destinations: nothing may write here through a command that runs outside the
# sandbox, whatever the sandbox would say (accident level). System directories, the owner's config, shell
# and program directories, and any .git (a hook or config planted there runs unsandboxed).
SYSTEM_PREFIXES = ("/etc", "/usr", "/bin", "/sbin", "/lib", "/lib64", "/boot", "/proc", "/sys", "/dev", "/run",
                   "/var", "/opt", "/root", "/srv", "/mnt")
HOME_PREFIXES = (".ssh", ".gnupg", ".local/bin", ".local/lib", ".config", ".claude", ".agents", ".codex", ".omp",
                 ".herdr", ".zshrc", ".zshenv", ".zprofile", ".bashrc", ".bash_profile", ".profile", ".gitconfig")
SHELLS = re.compile(r"(ba|z|da|k)?sh")


def check_inner(inner, cwd):
    """The program `hc run|exec` or `rex run|split|window new` starts outside every sandbox: checked like any command
    here, plus the secret-print patterns (the harness rules saw only the launcher)."""
    if len(inner) == 1 and re.search(r"\s", inner[0]):  # one string: may be a whole command line
        check_command(inner[0], cwd, explain=False, outside=True)
    check_segment(inner, cwd, outside=True)
    plain = unwrap(inner)
    if plain and plain[0] and SHELLS.fullmatch(os.path.basename(plain[0][0])):
        body = shell_c_body(plain[0])
        if body is not None:
            check_command(body, chdir(cwd, plain[2]), explain=False, outside=True)


def launcher_parts(args, value_flags):
    """`[flags] [--] <cmd...>`: (the flags before `--`, the command after it; without `--` the words after the flags)."""
    if "--" in args:
        at = args.index("--")
        return args[:at], args[at + 1:]
    i = 0
    while i < len(args) and args[i].startswith("-"):
        i += 2 if args[i] in value_flags and "=" not in args[i] else 1
    return args[:i], args[i:]


def flag_cwd(flags, cwd):
    """The working directory a `--cwd` (hc run, hc exec, hc file) or `-c`/`--cwd` (rex run) flag names: the inner
    command runs there, so relative inner paths resolve against it."""
    i = 0
    while i < len(flags):
        a = flags[i]
        if a in ("--cwd", "-c") and i + 1 < len(flags):
            cwd = os.path.join(cwd, os.path.expanduser(flags[i + 1]))
            i += 1
        elif a.startswith("--cwd="):
            cwd = os.path.join(cwd, os.path.expanduser(a.split("=", 1)[1]))
        elif re.fullmatch(r"-c\S+", a):
            cwd = os.path.join(cwd, os.path.expanduser(a[2:]))
        i += 1
    return cwd


# Programs that run another program after their own flags: unwrapped (bounded) before a command is checked, so
# `env PATH=/tmp/x sh -c '...'` or `timeout 5 rm -rf x` is checked as the shell or rm it starts. Flags of these
# wrappers are skipped; a wrapper's value flags take the next word. `timeout` drops its duration word.
# GNU `env -S`/`--split-string 'CMD...'` carries the whole command line in one word: it is split like a shell
# would and spliced into the argv (a string that does not parse is denied), so `env -S 'sh -c "..."'` is checked
# as that shell. `env -C DIR`/`--chdir[=]DIR` names the directory the command starts in.
WRAPPERS = {"env", "command", "time", "nohup", "nice", "setsid", "exec", "builtin", "timeout", "xargs", "stdbuf"}
WRAPPER_VALUE_FLAGS = {"env": {"-u", "-C", "--unset", "--chdir"}, "time": {"-o", "-f", "--format"},
                       "nice": {"-n", "--adjustment"}, "timeout": {"-s", "-k", "--signal", "--kill-after"},
                       "xargs": {"-I", "-n", "-P", "-d", "-E", "-L", "-s", "-a", "--max-args", "--max-procs", "--arg-file"},
                       "setsid": {"-w"}, "stdbuf": {"-i", "-o", "-e", "--input", "--output", "--error"}}
ENV_ASSIGN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
DURATION = re.compile(r"\d+(\.\d+)?[smhd]?")


def env_split_strings(rest):
    """env's `-S X`, `-SX`, `--split-string X` and `--split-string=X`: the words of each split string replace the
    option in the argv, in place."""
    out, i = [], 0
    while i < len(rest):
        a = rest[i]
        if a in ("-S", "--split-string") and i + 1 < len(rest):
            value, step = rest[i + 1], 2
        elif a.startswith("--split-string="):
            value, step = a.split("=", 1)[1], 1
        elif a.startswith("-S") and a != "-S":
            value, step = a[2:], 1
        else:
            out.append(a)
            i += 1
            continue
        try:
            out += shlex.split(value)
        except ValueError:
            deny("env -S: cannot parse the split string (unbalanced quotes): write the command out")
        i += step
    return out


def unwrap(words, limit=8):
    """(the command the wrappers in `words` start, the VAR=value assignments given to them, the `env -C`
    directories they name), or None when no wrapper leads. Bounded: more than `limit` nested wrappers also return
    None (check_segment denies those)."""
    out, env, chdirs, depth = list(words), [], [], 0
    while out:
        while out and ENV_ASSIGN.match(out[0]):
            env.append(out.pop(0))
        if not out or os.path.basename(out[0]) not in WRAPPERS:
            return (out, env, chdirs) if depth else None
        depth += 1
        if depth > limit:
            return None
        name, rest = os.path.basename(out[0]), out[1:]
        if name == "env":
            rest = env_split_strings(rest)
        values = WRAPPER_VALUE_FLAGS.get(name, set())
        i = 0
        while i < len(rest) and rest[i].startswith("-"):
            a = rest[i]
            if name == "env" and a in ("-C", "--chdir") and i + 1 < len(rest):
                chdirs.append(rest[i + 1])
            elif name == "env" and a.startswith("--chdir="):
                chdirs.append(a.split("=", 1)[1])
            i += 2 if a in values and "=" not in a else 1
        rest = rest[i:]
        if name == "timeout" and rest and DURATION.fullmatch(rest[0]):
            rest = rest[1:]
        if not rest:  # the wrapper runs nothing (`env`, `nohup`): it is the command, and `env` prints the environment
            return out, env, chdirs
        out = rest
    return out, env, chdirs


def chdir(cwd, dirs):
    """The `env -C` directories, applied in order, for resolving relative paths of the command they precede."""
    for d in dirs:
        cwd = os.path.join(cwd, os.path.expanduser(d))
    return cwd


def check_hc_run(args, cwd):
    """`hc run [flags] [--] <cmd...>`: Herdr Core starts <cmd> outside every sandbox, so it gets the checks any
    command here gets. A bare `hc run` (the machine's shell) and a template name have nothing to check."""
    flags, inner = launcher_parts(args, HC_VALUE_FLAGS)
    if inner:
        check_inner(inner, flag_cwd(flags, cwd))


def check_hc_exec(args, cwd):
    """`hc exec [--on m] [--cwd d] [--env K=V] [--timeout s] [-i] [--] <cmd...>`: one program, no terminal, outside
    every sandbox: the same checks as hc run. `--env NAME=VALUE` sets a variable on top of the core's environment, so
    like a `NAME=` prefix only the harmless names are allowed."""
    flags, inner = launcher_parts(args, HC_EXEC_FLAGS)
    for v in flag_values(flags, ("--env",)):
        if not ENV_OK.fullmatch(v):
            deny("hc exec --env %s: it runs outside the sandbox, so it takes the environment as it is" % v)
    if inner:
        check_inner(inner, flag_cwd(flags, cwd))


def dangerous_destination(path, cwd):
    """Why <path> may not be written by hc file write|edit or rex cp, or None (see SYSTEM_PREFIXES). Every
    HOME_PREFIXES entry matches the path itself and anything below it (`~/.local/bin`, `~/.local/bin/hc`)."""
    if re.search(r"[$`]", path):  # the shell expands it after this check, outside the sandbox
        return "a shell variable or substitution the guard cannot resolve: write the path out"
    real = os.path.normpath(os.path.join(cwd, os.path.expanduser(path)))
    if real.startswith(HOME + os.sep):
        rel = real[len(HOME) + 1:]
        hit = next((p for p in HOME_PREFIXES if rel == p or rel.startswith(p + "/")), None)
        if hit:
            return "~/%s is the owner's config, shell or program directory" % hit
    if any(real == s or real.startswith(s + "/") for s in SYSTEM_PREFIXES):
        return "%s is a system directory" % ("/" + real.lstrip("/").split("/")[0])
    if ".git" in real.split(os.sep):
        return "it reaches .git, where a hook or config planted there runs outside the sandbox"
    return None


# their values are not the path (`--cwd`: where a relative path starts)
HC_FILE_FLAGS = ("--on", "--cwd", "--offset", "--limit", "--old", "--new")


def check_hc_file(args, cwd):
    """`hc file read|write|edit [--on m] [--cwd d] <path>`: a file here or on a machine (the options follow the
    verb; `hc file` itself takes only --json). read may not read a secret store; write and edit may not write one,
    agent config, or a system path."""
    args = list(args)
    while args and args[0] in ("--json", "-h", "--help"):
        args.pop(0)
    if args and args[0].startswith("-"):
        deny("hc file: --on, --cwd and the other options go after read, write or edit (`hc file write --on m <path>`)")
    if not args:
        return  # `hc file --help`
    verb = args[0]
    if verb not in ("read", "write", "edit"):
        deny("hc file %s is not read, write or edit" % verb)
    rest = args[1:]
    taken = flag_values(rest, HC_FILE_FLAGS)
    pos = [a for a in rest if not a.startswith("-") and a not in taken]
    if len(pos) != 1:
        deny("hc file %s takes exactly one path" % verb)
    path = pos[0]
    cwd = flag_cwd(rest, cwd)
    check_args("hc", [path], cwd)
    if verb == "read":
        return
    check_write_target(path, cwd)
    why = dangerous_destination(path, cwd)
    if why:
        deny("hc file %s %s: %s" % (verb, path, why))


def check_hc_put(args, cwd):
    """`hc put <terminal> <file>`: sends a local file beside a terminal. The file may not come from a secret store."""
    pos = [a for a in args if not a.startswith("-")]
    if len(pos) != 2:
        deny("hc put takes exactly TERMINAL FILE")
    if re.match(r"[/~.]", pos[0]):
        deny("hc put %s: the first argument is a terminal (t7, a name), not a path" % pos[0])
    check_args("hc", [pos[1]], cwd)


def check_hc(args, cwd):
    """`hc <sub> [args]`: run, exec, file and put are checked, connect, server, update and machine are denied, and the
    terminal commands (ls, get, read, send, wait, kill, rm, ...) run as they are: the owner keeps default hc."""
    i = 0
    while i < len(args) and args[i].startswith("-"):  # --json and the like before the verb
        i += 1
    rest = args[i:]
    if not rest or rest[0].startswith("-"):
        return  # `hc` (attach), `hc --help`
    sub = rest[0]
    if sub in HC_DENY:
        deny("hc %s %s (use hc run, exec, file, put and the terminal commands)" % (sub, HC_DENY[sub]))
    if sub == "run":
        check_hc_run(rest[1:], cwd)
    elif sub == "exec":
        check_hc_exec(rest[1:], cwd)
    elif sub == "file":
        check_hc_file(rest[1:], cwd)
    elif sub == "put":
        check_hc_put(rest[1:], cwd)


# rex (1.0.1): the verbs an agent may use. Everything else is denied: `api` and `do` call raw methods and run Lua,
# `server`, `skill`, `config`, `hosts` and `login-server` manage the server and its setup, `open` and `forward` act
# on the owner's desktop and ports (ssh-agent), `new`, `kill` and the session, window and layout verbs change what
# the owner sees. cp is checked on its own (check_rex_cp); run, split and window new start a program (check_rex_run).
REX_ALLOWED = {"ls", "list", "whoami", "version", "help", "completion", "actions", "events", "capture", "wait", "send",
               "send-key", "run", "split", "window ls", "window list", "window inspect", "window new",
               "block ls", "block list", "block inspect", "block types", "block new", "block send", "block send-key",
               "block capture", "block stream", "block rename", "block close"}
# global options before the verb; -S/--server (another Rex server) is denied
REX_GLOBAL_FLAGS = {"-C", "--client", "--timeout", "--color"}
# run/split/window new flags that take a value (`--flag=value` needs no skipping)
REX_RUN_FLAGS = {"--split", "--ratio", "-b", "--block", "-s", "--session", "-w", "--window", "-c", "--cwd", "--shell",
                 "--env", "--label"}


def check_rex(args, cwd):
    """`rex [global flags] <verb> [args]`."""
    before = args[:args.index("--")] if "--" in args else args
    if any(a in ("-S", "--server") or a.startswith(("-S", "--server=")) for a in before):
        deny("rex --server: agents work on this machine's own Rex server")
    i = 0
    while i < len(args) and args[i].startswith("-"):
        i += 2 if args[i] in REX_GLOBAL_FLAGS and "=" not in args[i] else 1
    rest = args[i:]
    if not rest or rest[0].startswith("-"):
        return  # `rex --help`
    verb, two = rest[0], " ".join(rest[:2])
    if verb == "cp":
        check_rex_cp(rest[1:], cwd)
    elif verb in ("run", "split") or two == "window new":
        check_rex_run(rest[1:] if verb != "window" else rest[2:], cwd)
    elif verb not in REX_ALLOWED and two not in REX_ALLOWED:
        deny("rex %s is not on the agent's Rex list (reads, capture, wait, send, run, split, window new, block ...): the "
             "owner manages the server, sessions and layout" % two)


def check_rex_run(args, cwd):
    """`rex run|split|window new [flags] [--] <cmd...>`: Rex starts <cmd> outside every sandbox, so it gets the
    checks any command here gets. Without a command (a shell, or window new's label alone) there is nothing to
    check. `--env NAME` copies a host variable into the terminal, `--shell <path>` would run a file as the login
    environment: both are refused."""
    flags, inner = launcher_parts(args, REX_RUN_FLAGS)
    for v in flag_values(flags, ("--env",)):  # the same names a `NAME=` prefix may set (PATH, LD_PRELOAD: no)
        if "=" not in v:
            deny("rex run --env %s copies a host environment variable into the terminal (pass NAME=value)" % v)
        if not ENV_OK.fullmatch(v):
            deny("rex run --env %s: it runs outside the sandbox, so it takes the environment as it is" % v)
    for v in flag_values(flags, ("--shell",)):
        if re.search(r"[/~]", v) or v.startswith("."):
            deny("rex run --shell %s runs a file as the terminal's login environment" % v)
    if inner:
        check_inner(inner, flag_cwd(flags, cwd))


def check_rex_cp(args, cwd):
    """`rex cp [-r] SRC... DEST`: exactly one side is on the server (`:path`, `host:path`). Every path of both
    sides is checked with its server prefix removed: a source may not read a secret store; a destination may not
    write one, agent config or a system path (the server's home is checked like this one's)."""
    pos = [a for a in args if not a.startswith("-")]
    if len(pos) < 2:
        deny("rex cp takes SRC... DEST")
    remote = [bool(re.match(r"[A-Za-z0-9_.-]*:", a)) for a in pos]
    if not (all(remote[:-1]) and not remote[-1] or not any(remote[:-1]) and remote[-1]):
        deny("rex cp: exactly one side must be on the server (`:path`), the other on this machine")
    paths = [re.sub(r"^[A-Za-z0-9_.-]*:", "", a) for a in pos]
    for src in paths[:-1]:
        check_args("rex", [src], cwd)
    check_args("rex", [paths[-1]], cwd)
    check_write_target(paths[-1], cwd)
    why = dangerous_destination(paths[-1], cwd)
    if why:
        deny("rex cp %s: %s" % (pos[-1], why))


def shell_c_body(words):
    """The command string of `sh -c X`, also with combined options (-lc, -ec, `-l -c`, -ic): the argument after
    the first one that is `-c` or a short-option cluster containing c. None if there is none."""
    for n, a in enumerate(words[1:], 1):
        if re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", a):
            return words[n + 1] if n + 1 < len(words) else None
    return None


# Agent config the sandbox protects only where the file exists (agent-launch binds existing ones read-only):
# a shell command may not create or change these either. Accident-level, not a barrier.
PROTECTED_NAMES = {".mcp.json", "opencode.json", ".envrc"}
WRITE_TOOLS = {"tee", "cp", "mv", "install", "ln", "touch", "sed"}


def protected_path(path, cwd):
    p = os.path.normpath(os.path.join(cwd, os.path.expanduser(path)))
    parts = p.split(os.sep)
    if parts[-1] in PROTECTED_NAMES:
        return True
    for n, part in enumerate(parts):
        if part in (".omp", ".claude") and not (part == ".claude" and parts[n + 1:n + 2] == ["worktrees"]):
            return True
    return False


def check_write_target(path, cwd):
    if path and protected_path(path, cwd):
        deny("%s is agent config (.mcp.json, opencode.json, .envrc, .omp/, .claude/ except .claude/worktrees/): "
             "shell commands may not write it, ask the owner to change it" % path)


def check_protected_writes(tool, args, cwd):
    """Destination of tee, cp, mv, install, ln, touch and `sed -i`. mv checks every operand (it removes sources)."""
    if tool not in WRITE_TOOLS or (tool == "sed" and not any(
            a == "--in-place" or a.startswith("--in-place=") or re.fullmatch(r"-[A-Za-z]*i.*", a) for a in args)):
        return
    pos = [a for a in args if not a.startswith("-")]
    dests = pos if tool in ("tee", "touch", "sed", "mv") else pos[-1:]
    for n, a in enumerate(args):
        if a in ("-t", "--target-directory") and n + 1 < len(args):
            dests = dests + [args[n + 1]]
        elif a.startswith("--target-directory="):
            dests = dests + [a.split("=", 1)[1]]
    for d in dests:
        check_write_target(d, cwd)


def check_segment(t, cwd, outside=False):
    env = []
    while t and re.match(r"[A-Za-z_][A-Za-z0-9_]*=", t[0]):
        env, t = env + [t[0]], t[1:]
    if not t:
        return
    plain = unwrap(t)
    if plain is None and os.path.basename(t[0]) in WRAPPERS:  # only the depth limit returns None for a wrapper
        deny("more than 8 wrappers (`env`, `timeout`, ...) before the command: write the command out")
    if plain:
        t, env, cwd = plain[0], env + plain[1], chdir(cwd, plain[2])
    if not t:
        return
    tool, args = os.path.basename(t[0]), t[1:]
    if outside:  # started by hc run or rex run: the harness rules saw only the launcher, so the secret-printing commands are checked here
        line = " ".join(t)
        if any(rx.fullmatch(line) for rx in SECRET_PRINT_RX):
            deny("`%s` prints secrets (hc run / rex run start it outside every sandbox)" % line)
    check_protected_writes(tool, args, cwd)
    # excluded too, but with no argument rules: PATH= and friends could still swap what runs outside the sandbox
    if tool in ("hc", "herdr", "agent-clean"):
        steer = [e for e in env if not (ENV_OK.fullmatch(e) or e.startswith("HC_SESSION="))]
    elif tool == "rex":  # REX_BLOCK, REX_SERVER and friends are set by Rex itself, never by the caller
        steer = [e for e in env if not ENV_OK.fullmatch(e)]
    if tool in ("hc", "herdr", "agent-clean", "rex") and steer:
        deny("%s= prefix on %s: it runs outside the sandbox, so it takes the environment as it is"
             % (steer[0].split("=")[0], tool))
    if tool == "rm" or (tool not in OUTSIDE and "rm" in args):
        tail = args[args.index("rm") + 1:] if tool != "rm" else args
        if any(a == "--recursive" or (re.fullmatch(r"-[A-Za-z]+", a) and re.search("[rR]", a)) for a in tail):
            deny("recursive rm: list the paths for the owner to delete")
    if outside and SHELLS.fullmatch(tool):  # a shell body started outside every sandbox, also behind wrappers
        body = shell_c_body(t)
        if body is not None:
            check_command(body, cwd, explain=False, outside=True)
    if tool == "ansible-playbook" and not set(args) & {"--check", "-C", "--syntax-check", "--list-tasks",
                                                      "--list-hosts", "--list-tags"}:
        deny("ansible-playbook only with --check, --syntax-check or --list-* (the owner applies)")
    if outside and tool not in OUTSIDE:  # started by hc run: outside every sandbox, so no argument may reach a secret
        check_args(tool, [t[0]] + args if "/" in t[0] else args, cwd)
    if tool not in OUTSIDE:
        return
    bad_env = [e for e in env if not ENV_OK.fullmatch(e) and not (tool == "hc" and e.startswith("HC_SESSION="))]
    if bad_env:
        deny("%s= prefix on %s: use a flag instead (git -C <dir>, --git-dir)" % (bad_env[0].split("=")[0], tool))
    check_args(tool, args, cwd)
    if tool in ("hc", "rex"):  # their own subcommands (check_hc, check_rex); the generic lists below are not theirs
        return check_hc(args, cwd) if tool == "hc" else check_rex(args, cwd)
    if tool == "git-in":
        target = os.path.realpath(os.path.join(cwd, os.path.expanduser(args[0]))) if args else ""
        roots = [os.path.realpath(os.path.expanduser(r)) for r in REPO_ROOTS]
        if len(args) < 2 or not os.path.isdir(target) or not any(target.startswith(r + "/") or target == r for r in roots):
            deny("git-in <repo-dir> <git args>: the repo must be under %s" % ", ".join(REPO_ROOTS))
        return check_git(args[1:], target, wrapped=True)
    if tool == "git":
        return check_git(args, cwd)
    if tool == "coderabbit" and any(a.startswith("--use-credits") for a in args) and \
            time.strftime("%Y-%m-%d") > CREDITS_UNTIL:
        deny("coderabbit --use-credits spends paid credits (allowed only until %s)" % (CREDITS_UNTIL or "never"))
    # coderabbit: `-c <file>` uploads it; opencode/omp: `--file F`, `@F` and file:// attach F to a prompt,
    # so check_args above matters. Their subcommand denies are permission rules.
    if tool == "opencode":  # attachments inside an API body (-d '{"files":[{"uri":"file://..."}]}') are
        # read before any opencode permission check (verified 2026-10-31)
        for a in args:
            for uri in re.findall(r"file://([^\"'\s?#]+)", a):
                check_args(tool, [urllib.parse.unquote(uri)], cwd)
    if tool in ("pre-commit", "coderabbit", "opencode", "omp", "agent-delegate", "hc", "rex"):
        return
    pos = positionals(tool, args)
    one, two = pos[:1], " ".join(pos[:2])
    if tool == "gh":
        if two in GH_DENY or (one and one[0] in GH_DENY):
            deny("gh %s: deleting and token or code handling stay with the owner" % two)
        if two == "pr merge" and "--admin" in args:
            deny("gh pr merge --admin skips branch protection (a plain `gh pr merge` is allowed)")
        if two == "repo edit" and any(a.startswith("--visibility") for a in args):
            deny("gh repo edit --visibility can publish a private repo")
        method = ""
        for n, a in enumerate(args):
            if a in ("-X", "--method") and n + 1 < len(args):
                method = args[n + 1]
            elif a.startswith("--method="):
                method = a.split("=", 1)[1]
            elif a.startswith("-X"):
                method = a[2:].lstrip("=")
        if one == ["api"] and method.upper() == "DELETE":
            deny("gh api DELETE")
        return
    if tool == "aws":
        if args in (["--version"], ["help"]):
            return
        if len(pos) < 2 or not (AWS_READ_OPS.match(pos[1]) or tuple(pos) in AWS_READ_EXTRA):
            deny("aws %s is not a read-only call (the owner makes changes)" % " ".join(pos))
        return
    if not (two in READ[tool] or (one and one[0] in READ[tool])):
        deny("%s %s is not on the agent host's read-only list (the owner changes live infrastructure)"
             % (tool, two))
    if tool in ("docker", "podman"):
        check_docker(pos, args, cwd)
    if tool == "doppler" and one == ["secrets"]:
        if "--only-names" not in args or len(pos) > 1:
            deny("doppler secrets prints values: use `doppler secrets --only-names`")
    if tool == "doppler" and one == ["run"]:
        before = args[:args.index("--")] if "--" in args else args
        command = flag_values(before, ("--command",))
        if command:  # `doppler run --command 'a && b'` is `doppler run -- sh -c 'a && b'`
            inner = ["sh", "-c", command[-1]]
        elif "--" in args and args[args.index("--") + 1:]:
            inner = args[args.index("--") + 1:]
        else:
            deny("doppler run only as `doppler run [--only-secrets NAME] -- <cmd>` or `--command '<cmd>'`")
        name = os.path.basename(inner[0])
        if name in ("env", "printenv", "export", "set", "declare") or \
                (re.fullmatch(r"python[0-9.]*|node|perl|ruby", name) and set(inner[1:]) & {"-c", "-e"}):
            deny("doppler run -- %s would print the injected secret" % name)
        if re.fullmatch(r"(ba|z|da|k)?sh", name) and "-c" in inner[1:]:
            # owner decision 2026-12-05: shell bodies run (`pnpm build && pnpm start`) unless they print variables
            body = inner[inner.index("-c") + 1] if inner.index("-c") + 1 < len(inner) else ""
            if PRINTS_ENV.search(body):
                deny("doppler run -- %s -c '%s' would print the injected secret" % (name, body))
            check_command(body, cwd, explain=False, outside=outside)
        else:
            check_segment(inner, cwd, outside=outside)


# a shell body (under doppler run) that prints the environment or a variable: env with only options (env -0),
# set/export/declare on their own,
# printenv, echo/printf of a $variable, /proc/*/environ
PRINTS_ENV = re.compile(r"(^|[;&|(]\s*)env(\s+-\S+)*\s*($|[;&|)])"
                        r"|(^|[;&|(]\s*)(set|export|declare|compgen)\s*($|[;&|)]|-[pxv]\b)|\bprintenv\b"
                        r"|\b(echo|printf)\b[^;&|]*\$|/proc/\S*environ")
ENV_MENTION = re.compile(r"\.env\.(?!example(?:\.bak)?['\"]*(?![^\s;&|)<>]))", re.I)
HEREDOC = re.compile(r"(?<!<)<<(?!<)-?\s*(['\"]?)([A-Za-z_]\w*)\1")
SHELL_LINE = re.compile(r"\s*(?:[A-Za-z_]\w*=\S*\s+)*(?:\S*/)?(?:ba|z|da|k)?sh\b")


def split_heredocs(cmd):
    """Drop heredoc bodies (data), except bodies fed to a shell, which are returned to be checked."""
    lines, out, shell_bodies, i = cmd.replace("\\\n", " ").split("\n"), [], [], 0
    while i < len(lines):
        line = lines[i]
        out.append(line)
        i += 1
        for _, tag in HEREDOC.findall(line):
            body = []
            while i < len(lines) and lines[i].strip() != tag:
                body.append(lines[i])
                i += 1
            i += 1
            if SHELL_LINE.match(line):
                shell_bodies.append("\n".join(body))
    return " ; ".join(out), shell_bodies


def command_words(words):
    return [w for w in words if w not in SHELL_KEYWORDS and not re.match(r"[A-Za-z_]\w*=", w)]


def excluded(words):
    """The command matches an excludedCommands entry (`x *`: x and anything after it, `x`: exactly x)."""
    for p in EXCLUDED:
        base = p[:-2].split() if p.endswith(" *") else p.split()
        if words[:len(base)] == base and (p.endswith(" *") or len(words) == len(base)):
            return True
    return False


def has_hooks(cwd):
    hooks = git_out(cwd, "rev-parse", "--git-path", "hooks")
    d = os.path.join(cwd, hooks) if hooks else ""
    return bool(d) and os.path.isdir(d) and any(not f.endswith(".sample") for f in os.listdir(d))


def needs_own_command(words, cwd):
    """True for commands that fail inside the sandbox: Claude runs an excluded command outside it only as a
    plain command of its own. herdr has its own check (talks_to_herdr)."""
    words = command_words(words)
    if not words:
        return False
    words = [os.path.basename(words[0])] + words[1:]
    if words[0] == "herdr":
        return False
    if words[0] != "git":
        return excluded(words)
    # sandboxed git works locally, except: no push credentials; ~/.herdr/worktrees and .git/worktrees are
    # read-only (worktree add/remove/move/prune); repo hooks fail
    sub = [w for w in words[1:] if not w.startswith("-")][:2]
    return bool(GIT_NETWORK & set(words)) or (sub[:1] == ["worktree"] and sub[1:] != ["list"]) or \
        (bool(sub) and sub[0] in GIT_HOOKED and has_hooks(cwd))


def talks_to_herdr(words):
    """herdr commands that need its server socket, which the sandbox blocks (help and version do not)."""
    words = command_words(words)
    return bool(words) and os.path.basename(words[0]) == "herdr" and \
        not set(words[1:]) & {"-h", "--help", "-V", "--version", "help"}


def check_command(cmd, cwd, explain=None, outside=False):
    """explain: None = the policy decides (EXPLAIN)."""
    explain = EXPLAIN if explain is None else explain
    raw = cmd
    # replaces the `*.env.*` deny rule here: any `.env.<x>` mention except exactly `.env.example` or
    # `.env.example.bak` (followed by
    # closing quotes, then the end, whitespace or ; & | ) < >, so globs, $ or `"".local` cannot spell another name)
    if ENV_MENTION.search(raw):
        deny("the command names a .env.* file (only .env.example is allowed)")
    cmd, shell_bodies = split_heredocs(cmd)
    for body in shell_bodies:
        check_command(body, cwd, explain, outside)
    try:
        lex = shlex.shlex(cmd, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        tokens = list(lex)
    except ValueError:
        tokens = None
    if tokens is None:  # unparseable: fail closed if it names anything this guard watches
        if re.search(r"\b(rm|ansible-playbook|%s)\b" % "|".join(OUTSIDE), cmd):
            deny("could not parse the command")
        return
    segs, seg = [], []
    for n, tok in enumerate(tokens):
        if tok in (">", ">>", "2>", "&>", ">|") and n + 1 < len(tokens):
            check_write_target(tokens[n + 1], cwd)
    for tok in tokens + [";"]:
        if tok in SEPARATORS or tok == "\n":
            if seg:
                segs.append([s for s in seg if s not in ("<", ">", ">>", "<<", "2>", "&>")])
            seg = []
        else:
            seg.append(tok)
    for s in segs:
        check_segment(s, cwd, outside)
    # Claude runs a command outside the sandbox only when it is a plain command of its own. In a loop,
    # pipeline or chain, or with < > ` $( anywhere in it (even quoted), it runs sandboxed and the
    # excluded tools fail with a confusing auth or permission error. Say so up front, with the fix.
    # herdr: quoted < > && are fine, but a pipe, chain, ` or $( (even in single quotes) puts it in the
    # sandbox (verified 2026-10-24)
    if not explain:
        return
    if any(talks_to_herdr(s) for s in segs) and (len(segs) > 1 or re.search(r"`|\$\(", raw)):
        deny("run `herdr ...` as its own Bash command, with no pipe, chain, ` or $( anywhere (even in single "
             "quotes): otherwise it runs inside the sandbox, which blocks the herdr socket "
             "(Operation not permitted). Pass prompt text as one single-quoted argument (newlines are fine, "
             "write ' as '\\'') and read the JSON output directly instead of piping it")
    hit = [s for s in segs if needs_own_command(s, cwd)]
    why = ""
    if hit and len(segs) > 1:
        why = "it is chained with other commands (&&, ||, ;, |, a loop or a subshell)"
    elif hit and re.search(r"[<>`]|\$\(", raw):
        why = "the command contains < > ` or $( (even inside quotes)"
    if why:
        name = " ".join(command_words(hit[0])[:3])
        deny("`%s` would fail here: %s, so Claude runs it inside the sandbox, where it has no credentials, "
             "cannot write outside the project and cannot run git hooks. Do not chain it. Fix: run `%s ...` as "
             "its own Bash call with no pipe, redirect, ` or $(, and run the other commands in separate calls. "
             "Read its output directly instead of piping it (gh --jq, -q), save output to a file in a later "
             "call, put long text in a file (gh --body-file F, git commit -F F), and use "
             "`git-in <repo-dir> <git args>` instead of cd or -C for another repo" % (name, why, name))


def decide(cmd, cwd, harness="claude"):
    """The deny reason for cmd, or None. Only the claude harness gets the sandboxed-chain explanations, and
    only if the policy asks for them: nono and the other harnesses run everything inside one sandbox.
    AGENT_SANDBOX=nono (set by the pi-agent-host nono profile) means Claude's own sandbox is off there."""
    try:
        check_command(cmd, cwd, explain=EXPLAIN and harness == "claude" and os.environ.get("AGENT_SANDBOX") != "nono")
    except Denied as e:
        return str(e)
    return None


def emit(reason, neutral):
    if not reason:
        return 0
    if neutral:
        print(reason)
        return 2
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                             "permissionDecisionReason": reason}}))
    return 0


def main(argv):
    neutral = "--neutral" in argv
    try:
        load_policy()
        data = json.load(sys.stdin)
        if not isinstance(data, dict):
            raise ValueError("input is not a JSON object")
        if "tool_input" in data:  # Claude's PreToolUse payload
            cmd, harness = (data["tool_input"] or {}).get("command", ""), "claude"
        else:
            cmd, harness = data.get("command", ""), data.get("harness") or "neutral"
        reason = decide(cmd or "", data.get("cwd") or os.getcwd(), harness)
    except Denied as e:
        reason = str(e)
    except Exception as e:  # a guard that crashes must not allow
        reason = "agent guard: internal error (%s: %s): failing closed" % (type(e).__name__, e)
    return emit(reason, neutral)


def selftest():
    """A representative subset of generate.py's guard samples, run against a temp repo and the loaded policy
    (with the repo root, credits date and hooksPath allowlist replaced by test values)."""
    load_policy()
    # Exercise Claude's bwrap behavior even when this test itself runs in a nono job.
    os.environ.pop("AGENT_SANDBOX", None)
    root = os.path.realpath(tempfile.mkdtemp(prefix="agent-guard-selftest-"))
    # a fake home with a fake secret, so the samples hold on any host (~, $HOME and ${HOME} resolve to it)
    global HOME
    home = HOME = os.path.join(root, "home")
    os.makedirs(os.path.join(home, ".doppler"))
    open(os.path.join(home, ".doppler/.doppler.yaml"), "w").close()
    os.environ["HOME"] = home
    repo = os.path.join(root, "repo")
    subprocess.run(["git", "init", "-q", "-b", "feat/x", repo], check=True)
    os.mkdir(os.path.join(repo, "src"))
    os.symlink(os.path.join(home, ".doppler/.doppler.yaml"), os.path.join(repo, "values.yaml"))
    policy = dict(secret_globs=SECRET_GLOBS, repo_roots=[root], coderabbit_credits_until="",
                  excluded_commands=EXCLUDED, hooks_paths={}, explain_sandboxed_chains=True,
                  secret_print_patterns=SECRET_PRINT_PATTERNS)
    set_policy(policy)
    # (command, harness, denied)
    samples = [
        # normal work
        ("git status", "claude", False), ("git commit -m x", "claude", False),
        ("git push origin feat/x", "claude", False), ("git push --force-with-lease origin feat/x", "claude", False),
        ("gh pr create --title x --body y", "claude", False), ("ls | head", "claude", False),
        ("doppler secrets --only-names", "claude", False), ("terraform plan", "claude", False),
        ("docker run --rm app", "claude", False), ("docker run --rm -v ./src:/app/src app", "claude", False),
        ("hc run --bg --name t -- git status", "claude", False), ("hc run", "claude", False),
        ("git-in %s status" % repo, "claude", False),
        # plain hc (no broker): the terminal commands and a child job run; connect, server, update and machine do not
        ("hc ls", "claude", False), ("hc run --bg --name t -- make test", "claude", False), ("hc wait t", "claude", False),
        ("hc --json read --lines 80 t", "claude", False),
        ("hc connect", "claude", True), ("hc server stop", "claude", True), ("hc server status", "claude", True),
        ("hc update", "claude", True), ("hc machine add vps", "claude", True),
        # hc exec: one program, no terminal, outside every sandbox
        ("hc exec --on agents-box --timeout 5 -- sh -ec 'head -n1 /proc/stat'", "claude", False),
        ("hc exec -- git reset --hard", "claude", True), ("hc exec -- rm -rf build", "opencode", True),
        ("hc exec -- kubectl get secret x -o yaml", "omp", True), ("hc exec -- cat values.yaml", "claude", True),
        ("hc exec --env LD_PRELOAD=/tmp/x.so -- ls", "claude", True), ("hc exec --env NO_COLOR=1 -- ls", "claude", False),
        # hc file: no secret read, no secret, agent-config or system write
        ("hc file read ~/.aws/credentials", "claude", True), ("hc file read --on agents-box /etc/hosts", "claude", False),
        ("hc file read values.yaml", "opencode", True),
        ("hc file write ~/.ssh/authorized_keys", "claude", True), ("hc file edit /etc/hosts --old a --new b", "claude", True),
        ("hc file write .mcp.json", "claude", True), ("hc file write notes.txt", "claude", False),
        ("hc file delete x", "claude", True),
        # hc put <terminal> <file>: the file may not come from a secret store
        ("hc put t1 ~/.ssh/id_ed25519", "claude", True), ("hc put t1 ./report.txt", "claude", False),
        ("hc put ./report.txt t1", "claude", True),
        # rex: run, split and window new start the program outside every sandbox (same checks as hc run)
        ("rex run -c . --label t --focus=false --json -- make test", "claude", False),
        ("rex run -c . --label t --json -- git push --force origin x", "claude", True),
        ("rex run -c . --json -- rm -rf build", "opencode", True), ("rex run -- cat values.yaml", "claude", True),
        ("rex run -- kubectl get secret x -o yaml", "claude", True), ("rex run 'git clean -fd'", "claude", True),
        ("rex split -b anchor --json -- make test", "claude", False), ("rex split -- docker run --privileged app", "claude", True),
        ("rex window new t -c . --json -- make test", "claude", False),
        ("rex window new t -- bash -c 'git clean -fd'", "claude", True), ("rex split", "claude", False),
        ("rex run --env GITHUB_TOKEN -- make test", "claude", True), ("rex run --shell /tmp/env.sh -- make test", "claude", True),
        # rex: reads, capture, wait and send run; raw api, server and setup management, the owner's desktop and
        # layout, other servers and unsafe copies do not
        ("rex block ls --json", "claude", False), ("rex block inspect b1 --json", "claude", False),
        ("rex --autostart=false --timeout 3s block inspect b1 --json", "claude", False),
        ("rex whoami --json", "claude", False), ("rex capture -b b1 --trim", "claude", False),
        ("rex wait b1 --for 30s --json", "claude", False), ("rex send -b b1 'done'", "claude", False),
        ("rex window inspect w1 --json", "claude", False), ("rex block close b1", "claude", False),
        ("rex api call server.status", "claude", True), ("rex api list", "claude", True),
        ("rex server status", "claude", True), ("rex server restart", "claude", True), ("rex do -e 'return 1'", "claude", True),
        ("rex open https://example.com", "claude", True), ("rex forward ssh-agent", "claude", True),
        ("rex skill setup", "claude", True), ("rex kill work", "claude", True), ("rex focus b1", "claude", True),
        ("rex session new", "claude", True), ("rex -S other ls", "claude", True),
        ("rex cp ~/.ssh/id_rsa :x/", "claude", True), ("rex cp -r ~/.aws :b/", "claude", True),
        ("rex cp ./report.txt :docs/", "claude", False), ("rex cp :out/x.tar.gz .", "claude", False),
        ("rex cp :out/x.tar.gz ~/.zshrc", "claude", True), ("rex cp :out/x .mcp.json", "claude", True),
        ("rex cp :out/x /etc/hosts", "claude", True),
        # env prefixes on what runs outside the sandbox (HC_SESSION is hc's own addressing)
        ("PATH=/tmp/x hc ls", "claude", True), ("HC_SOCKET=/tmp/x.sock hc ls", "claude", True),
        ("HC_SESSION=t1 hc ls", "claude", False), ("REX_SERVER=/tmp/x.sock rex ls", "claude", True),
        ("NO_COLOR=1 rex ls", "claude", False), ("PATH=/tmp/x agent-delegate resources", "claude", True),
        ("agent-delegate resources", "claude", False),
        # wrappers before the command (env, timeout, nohup, nice), GNU env -S split strings, env -C: the command
        # they start is what is checked
        ("hc run -- env PATH=/tmp/x sh -c 'cat ~/.aws/credentials'", "claude", True),
        ("rex run -- env PATH=/tmp/x sh -c 'cat ~/.aws/credentials'", "claude", True),
        ("hc run -- bash -c 'env PATH=/tmp/x sh -c \"cat ~/.aws/credentials\"'", "claude", True),
        ("hc run -- env -S 'sh -c \"cat ~/.aws/credentials\"'", "claude", True),
        ("hc run -- env --split-string='sh -c \"cat ~/.aws/credentials\"'", "claude", True),
        ("rex run -- env -S 'sh -c \"cat ~/.aws/credentials\"'", "claude", True),
        ("rex split -- env --split-string=\"sh -c 'cat ~/.aws/credentials'\"", "claude", True),
        ("rex window new t -- env -S \"env -S 'sh -c \\\"git clean -fd\\\"'\"", "claude", True),
        ("hc exec -- env -S'rm -rf build'", "claude", True),
        ("hc run -- env -S 'sh -c \"unbalanced'", "claude", True),
        ("hc run -- env -S 'sh -c \"make test\"'", "claude", False), ("rex run -- env --split-string='make test'", "claude", False),
        ("hc run -- env -C /nonexistent -- cat README.md", "claude", False),
        ("hc run -- timeout 5 rm -rf build", "claude", True), ("hc run -- nohup sh -c 'git clean -fd'", "claude", True),
        ("hc exec -- nice -n 5 rm -rf x", "claude", True), ("rex split -- env -i FOO=1 make test", "claude", False),
        ("hc run -- timeout 60 make test", "claude", False),
        # protected home directories match everything below them
        ("hc file write ~/.local/bin/hc", "claude", True), ("hc file write ~/.local/lib/x/y", "claude", True),
        ("hc file write ~/.config/nono/profiles/p.json", "claude", True), ("rex cp :out/x ~/.local/bin/tool", "claude", True),
        # hc file: options follow the verb (live `hc file write --on m <path>`); --json may come first
        ("hc file --on agents-box write .mcp.json", "claude", True), ("hc file --json write .mcp.json", "claude", True),
        ("hc file --json read /etc/hosts", "claude", False), ("hc file write --cwd %s notes.txt" % repo, "claude", False),
        # rex: another server is refused wherever -S/--server appears (before the command's `--`)
        ("rex -Sssh://other run -- ls", "claude", True), ("rex run -S ssh://other -- ls", "claude", True),
        ("rex run --server=ssh://other -- ls", "claude", True), ("rex run -- ssh -S /tmp/sock box", "claude", False),
        # rex --env: the names a `NAME=` prefix may set, nothing that steers the program
        ("rex run --env LD_PRELOAD=/tmp/x.so -- ls", "claude", True), ("rex run --env PATH=/tmp/x -- ls", "claude", True),
        ("rex run --env NO_COLOR=1 -- ls", "claude", False),
        # rex -c: relative inner paths resolve against the requested directory (values.yaml is a secret symlink here)
        ("rex run -c %s -- cat values.yaml" % repo, "claude", True), ("rex run -c /nonexistent -- cat README.md", "claude", False),
        ("rex run -c%s -- cat values.yaml" % repo, "claude", True),
        # rex cp: a remote source path is checked with its server prefix removed
        ("rex cp ':~/.aws/credentials' ./out", "claude", True), ("rex cp 'agents-box:~/.aws/credentials' ./out", "claude", True),
        ("rex cp :docs/notes.md ./out", "claude", False),
        # secrets
        ("doppler secrets", "claude", True), ("gh auth token", "claude", True),
        ("git add values.yaml", "claude", True), ("git add .env.local", "claude", True),
        ("git -c core.sshCommand=x fetch", "claude", True), ("git-in /etc status", "claude", True),
        # destructive
        ("rm -rf build", "claude", True), ("rm -Rf build", "opencode", True),
        ("git push --force origin x", "claude", True), ("git push --force origin x", "opencode", True),
        ("git push -uf origin x", "omp", True), ("git reset --hard", "claude", True), ("git clean -fd", "claude", True),
        ("gh pr merge --admin", "claude", True), ("terraform apply", "claude", True),
        ("kubectl delete pod x", "claude", True), ("aws s3 rm s3://b/k", "claude", True),
        # docker
        ("docker run -v %s:/h alpine" % home, "claude", True), ("docker run --privileged app", "claude", True),
        ("docker run -e GITHUB_TOKEN app", "claude", True), ("docker run -v /:/h app", "opencode", True),
        # hc run: Core starts these outside every sandbox
        ("hc run --bg --name t -- rm -rf build", "claude", True),
        ("hc run --bg --name t -- git push --force origin x", "opencode", True),
        ("hc run --name t -- docker run -v %s:/h alpine" % home, "claude", True),
        ("hc run -- bash -c 'git reset --hard'", "claude", True), ("hc run 'git clean -fd'", "claude", True),
        ("hc run --cwd %s -- doppler secrets" % repo, "claude", True),
        # hc run, any program: no argument may resolve into a secret store (~, $HOME, ${HOME}, symlinks, --cwd)
        ("hc run -- cat values.yaml", "opencode", True), ("hc run --cwd %s -- python3 values.yaml" % repo, "omp", True),
        ("hc run -- bash -c 'cat values.yaml'", "opencode", True), ("hc run 'cat values.yaml'", "omp", True),
        ("hc run -- cat README.md", "opencode", False), ("hc run -- cat README.md", "omp", False),
        # hc run: the harness rules see only `hc`, so secret-printing commands inside it are denied here;
        # the same commands run directly are the harness's job (the guard does not see them as secret prints)
        ("hc run -- kubectl get secret app -o yaml", "claude", True), ("kubectl get secret app -o yaml", "claude", False),
        ("hc run -- aws secretsmanager get-secret-value --secret-id app", "opencode", True),
        ("aws secretsmanager get-secret-value --secret-id app", "claude", False),
        ("hc run -- bash -lc 'cat ~/.aws/credentials'", "claude", True),
        ("hc run -- sh -ec 'doppler secrets'", "claude", True), ("hc run -- zsh -ic 'printenv'", "omp", True),
        ("hc run -- bash -l -c 'env'", "claude", True), ("hc run -- doppler run -- printenv", "claude", True),
        ("hc run -- kubectl get Secret -A", "claude", True), ("hc run -- terraform output -json", "claude", True),
        ("hc run -- gh auth token", "claude", True), ("hc run -- helm get values x", "claude", True),
        ("hc run -- kubectl get pods", "claude", False), ("hc run -- bash -lc 'make test'", "claude", False),
        ("hc run -- doppler secrets --only-names", "claude", False), ("hc run -- terraform plan", "claude", False),
        # agent config: no shell writes (accident-level; agent-launch binds the existing files read-only)
        ("echo '{}' > .mcp.json", "claude", True), ("cp x .claude/settings.local.json", "claude", True),
        ("tee opencode.json", "claude", True), ("sed -i s/a/b/ .envrc", "claude", True),
        ("touch .omp/config.yml", "claude", True), ("mv x .claude/hooks", "claude", True),
        ("cp -t .claude x", "claude", True), ("echo x >> sub/.mcp.json", "opencode", True),
        ("cat .mcp.json", "claude", False), ("git worktree add .claude/worktrees/x", "claude", False),
        ("cp x .claude/worktrees/y", "claude", False), ("sed s/a/b/ .envrc", "claude", False),
        ("echo x > notes.txt", "claude", False),
        # chained excluded commands: explained only for Claude when the policy says its sandbox applies
        ("git status && git push origin feat/x", "claude", True),
        ("git status && git push origin feat/x", "opencode", False),
        ("git status && git push origin feat/x", "neutral", False),
    ]
    for c in ("cat ~/.doppler/.doppler.yaml", "cp $HOME/.doppler/.doppler.yaml x",
              "cat ${HOME}/.doppler/.doppler.yaml", "bash -c 'cat ~/.doppler/.doppler.yaml'"):
        samples += [("hc run --bg --name t -- " + c, "opencode", True), ("hc run -- " + c, "omp", True)]
    failures = 0
    for cmd, harness, denied in samples:
        got = decide(cmd, repo, harness) is not None
        failures += got != denied
        print("%s [%s] %s -> %s" % ("ok  " if got == denied else "FAIL", harness, cmd, "deny" if got else "allow"))
    set_policy(dict(policy, explain_sandboxed_chains=False))
    got = decide("git status && git push origin feat/x", repo, "claude") is not None
    failures += got
    print("%s [claude, explain_sandboxed_chains=false] chained push -> %s" % ("ok  " if not got else "FAIL",
                                                                            "deny" if got else "allow"))
    print("%d samples, %d failures" % (len(samples) + 1, failures))
    shutil.rmtree(root, ignore_errors=True)
    return 1 if failures else 0


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        try:
            sys.exit(selftest())
        except Denied as e:
            print(e)
            sys.exit(1)
    sys.exit(main(sys.argv[1:]))
