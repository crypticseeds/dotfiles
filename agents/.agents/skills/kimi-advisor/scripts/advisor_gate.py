#!/usr/bin/env python3
"""Kimi advisor gate helper: crash-safe gate records and deterministic Claude hook decisions.

Stdlib only. No network. Every command prints one JSON object on stdout and nothing else there,
except that a hook prints only its decision object (see Hooks below).
Gate records hold identifiers and metadata only: never a prompt, a diff, a file body or a secret.

Exit codes: 0 success, 2 invalid input, conflict or missing registry, 3 `status` of an
unfinished gate (required/launched/failed), 1 unexpected helper failure. A hook decision is
exit 0; a helper failure inside a hook prints its error on stderr and exits 1.

Gate directory: `--gate-dir`, else `ADVISOR_GATE_DIR`, else `$XDG_RUNTIME_DIR/advisor-gates` when
XDG_RUNTIME_DIR is set, else `$HOME/.cache/agent-scratch/advisor-gates`. Created mode 0700; records
mode 0600. Every transition runs under an exclusive `fcntl.flock` on `<gate-dir>/.lock` and is written
as a temp file that is `os.replace`d over `gate-<id>.json`, so a record is always complete JSON.
`gate_id` is `gate-` plus 16 hex characters derived from session, prompt, task, mode and trigger,
so the same request finds the same record.

Registry: `../../../model-routing/models.json` relative to this script, else `ADVISOR_MODELS_PATH`
(CLI) or `--models-path` (hooks). Triggers come from the registry only. The registry names the
trigger modes `design-advisor` where the gate mode is `design-advice`; the two are aliases here.

Commands (the schema is advisor-contract.md#gate-record; `label` and `waiver_reason` are the only
extra fields):
  create --session-id S [--prompt-id P] [--task-id T] --mode M --invocation manual|automatic
         --trigger ID --host HOST
     New record in state `required`. Same S/P/T/mode/trigger returns the existing record
     unchanged, whatever its state. P and T accept `-` or an empty string for null.
  show --gate-id ID | list [--session-id S]
  claim --gate-id ID --host HOST [--child-id ID] [--block-id ID] [--label LABEL] [--native]
     required -> launched. From `launched`, the same host/child/block is an idempotent return and
     any other child is refused (exit 2). Managed hosts (herdr-app, herdr, rex) need a child or
     block ID. Host `none` needs one too unless `--native` says the fork has no ID. Host
     `ambiguous` and `unverified` are refused. The claim records the given host, whatever the
     host recorded at creation.
  reconcile --gate-id ID --host HOST --child-id ID [--block-id ID] [--label LABEL]
     Records a child that was found on the host after a crash or timeout. It launches nothing.
     required -> launched (attempt unchanged); failed -> launched with attempt + 1; launched with
     the same child -> idempotent return; launched with a different child, completed or waived ->
     refused. Liveness is not checked (no host calls): a recorded child counts as live.
  complete --gate-id ID --result-path PATH [--resolved-model ID] [--resolved-effort LEVEL]
          [--result-sha256 HASH]
     PATH must be a readable regular file; its sha256 is computed and stored. A supplied hash must
     match. A supplied model must be the Kimi ID (registry or local Claude form) and a supplied
     effort must be `medium`; a mismatch is exit 2. Supplied values are stored as resolved_model
     and resolved_effort; when they are not supplied they stay null (not verified). Idempotent
     for the same path and hash; another completion of the same gate is refused.
  fail --gate-id ID --error TEXT        required, launched or failed -> failed. Text is capped
                                        at 280 characters, like a waiver reason.
  waive --gate-id ID --reason TEXT      required, launched or failed -> waived.
  status --gate-id ID                  the record; exit 0 for completed/waived, 3 while pending.

Hooks: `hook EVENT [--gate-dir DIR] [--models-path PATH]` reads one JSON payload from stdin and
prints exactly the documented hook decision object for the event on stdout, nothing else: `{}` to
allow or when there is nothing to decide, otherwise only the fields listed below. A helper failure
inside a hook (an unreadable registry, an unwritable gate directory, an unknown event) prints
nothing on stdout, the error on stderr and exits 1, which Claude Code reports without blocking.
Hooks deny, record and audit; none of them launches a worker. The only program they run is
`agent-mux --json` (path override `AGENT_MUX`; a timeout, a failure or an unknown answer is
`unverified`), and only for the calls that need the host. Payload fields are looked up by name
ignoring case, hyphens and underscores. An audit line goes to stderr; nothing from the payload is
written anywhere. Payload and output shapes follow the Claude Code hooks reference.

  UserPromptExpansion  A typed /kimi-* command bypasses PreToolUse, so it is handled here. The
                       command is `command_name` (aliases skill_name, skill), else the first word
                       of `prompt`. It creates (or finds) a required manual gate for the payload
                       session; prompt_id is the payload's, else a 16-hex hash of the prompt or
                       command_args (the text itself is never kept), else null. On `none` the
                       expansion is allowed (`{}`). On herdr-app, herdr and rex it is blocked with
                       {"decision": "block", "reason": ...} naming the gate ID and the exact
                       launcher, claim, read and complete commands. On ambiguous and unverified it
                       is blocked with the host repair text and the gate ID.
  PreToolUse            Skill, Agent or Task calls that would fork kimi-advisor/kimi-decompose:
                       managed hosts are denied with the visible-launcher and gate commands,
                       ambiguous/unverified with the host repair, and on `none` an explicit
                       non-Kimi model or non-medium effort override is denied.
  PreModelSwitch       denies a to_model outside the registry IDs and a forbidden effort level.
                       PreToolUse and PreModelSwitch deny with only
                       {"hookSpecificOutput": {"hookEventName": <event>, "permissionDecision": "deny",
                       "permissionDecisionReason": ...}}. The effort field is read as a string or
                       as the documented object {"level": ...}.
  PostModelSwitch      `{}`.
  PostToolUse          a finished Agent/Task/Skill call for kimi-advisor/kimi-decompose that
                       reports a child ID reconciles the session's one pending gate, provided the
                       documented response fields resolvedModel and modelsUsed, when present, name
                       only the approved Kimi model; the verified model is recorded as
                       resolved_model (the gate is not completed). A mismatch, any other skill or
                       agent type, or no child ID: audit only (`{}`). The response content is never
                       stored.
  SessionStart         only {"hookSpecificOutput": {"hookEventName": "SessionStart",
                       "additionalContext": ...}} with a one-line pointer to the shared policy.
  PreSkillShellCommand allow, `{}`.
  Stop                 pending gates for the payload session block the stop with only
                       {"decision": "block", "reason": ...} up to STOP_BLOCK_CAP times; the count
                       is kept in `<gate-dir>/.stop-blocks.json`; stop_hook_active, a waiver or the
                       cap allows (`{}`). A block reason tells the session to complete or waive the
                       gate.
"""
import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from datetime import datetime, timezone

SCHEMA_VERSION = 1
KIMI_MODEL = "magpie/ollama-cloud/kimi-k3.1-pro"
# Local gateway form: Claude Code's cc adapter drops the magpie/ provider prefix for the Magpie gateway.
KIMI_MODEL_LOCAL = "ollama-cloud/kimi-k3.1-pro"
KIMI_MODEL_LOCALS = (KIMI_MODEL, KIMI_MODEL_LOCAL)
KIMI_EFFORT = "medium"
MODES = ("design-advice", "decomposition", "review")
INVOCATIONS = ("manual", "automatic")
HOSTS = ("none", "herdr-app", "herdr", "rex", "ambiguous", "unverified")
MANAGED_HOSTS = ("herdr-app", "herdr", "rex")
UNSETTLED_HOSTS = ("ambiguous", "unverified")
PENDING_STATES = ("required", "launched", "failed")
KIMI_COMMANDS = {"kimi-advisor": "design-advice", "kimi-decompose": "decomposition"}
FORBIDDEN_EFFORTS = ("low", "xhigh", "max", "auto")
STOP_BLOCK_CAP = 3
MUX_TIMEOUT = 10.0

RECORD_FIELDS = (
    "schema_version", "gate_id", "session_id", "prompt_id", "task_id", "mode", "invocation",
    "trigger", "state", "host", "child_id", "block_id", "requested_model", "requested_effort",
    "resolved_model", "resolved_effort", "result_path", "result_sha256", "created_at",
    "updated_at", "attempt", "error",
)
# Registry trigger modes that name a gate mode differently.
MODE_ALIASES = {"design-advice": ("design-advice", "design-advisor")}
GATE_ID_RE = re.compile(r"^gate-[0-9a-f]{16}$")
LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
TEXT_CAP = 280
ID_CAP = 128


class GateError(Exception):
    """A refusal with its exit code: 2 invalid input, conflict or missing registry."""


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def clean_id(value, name):
    """An identifier: stripped, bounded, single line. Empty and `-` mean null."""
    text = "" if value is None else str(value).strip()
    if text in ("", "-"):
        return None
    if len(text) > ID_CAP or CONTROL_RE.search(text):
        raise GateError("invalid-%s: must be a single line of at most %d characters" % (name, ID_CAP))
    return text


def clean_text(value, name, cap=TEXT_CAP):
    """Free text (error, waiver reason): bounded so it cannot hold a prompt."""
    text = "" if value is None else " ".join(str(value).split())
    if not text:
        raise GateError("invalid-%s: required" % name)
    if len(text) > cap:
        raise GateError("invalid-%s: longer than %d characters; give a short summary, not content"
                        % (name, cap))
    return text


def clean_label(value):
    text = clean_id(value, "label")
    if text is not None and not LABEL_RE.match(text):
        raise GateError("invalid-label: letters, digits, dot, hyphen and underscore only")
    return text


def resolve_gate_dir(explicit):
    if explicit:
        return os.path.abspath(os.path.expanduser(explicit))
    env = os.environ.get("ADVISOR_GATE_DIR")
    if env:
        return os.path.abspath(os.path.expanduser(env))
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime:
        return os.path.abspath(os.path.join(runtime, "advisor-gates"))
    home = os.environ.get("HOME")
    if not home:
        raise GateError("gate-dir-unresolved: no --gate-dir, ADVISOR_GATE_DIR, XDG_RUNTIME_DIR or HOME")
    return os.path.abspath(os.path.join(home, ".cache", "agent-scratch", "advisor-gates"))


def atomic_write_json(path, data, mode=0o600):
    """Write JSON through a temp file in the target directory and os.replace it into place."""
    directory = os.path.dirname(path)
    tmp = os.path.join(directory, ".tmp-%d-%s" % (os.getpid(), os.urandom(4).hex()))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    with contextlib.suppress(OSError):
        dir_fd = os.open(directory, os.O_RDONLY)
        os.fsync(dir_fd)
        os.close(dir_fd)


class Store:
    """The gate directory: one gate-<id>.json per gate, a .lock and a .stop-blocks.json."""

    def __init__(self, directory):
        self.directory = directory

    def ensure(self):
        missing = []
        path = self.directory
        while not os.path.isdir(path):
            missing.append(path)
            parent = os.path.dirname(path)
            if parent == path:
                break
            path = parent
        for part in reversed(missing):
            os.mkdir(part, 0o700)
        info = os.lstat(self.directory)
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise GateError("gate-dir-invalid: not a directory: %s" % self.directory)
        if info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) != 0o700:
            os.chmod(self.directory, 0o700)

    @contextlib.contextmanager
    def lock(self):
        """Exclusive lock for every read-modify-write and for the create lookup."""
        self.ensure()
        fd = os.open(os.path.join(self.directory, ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    @staticmethod
    def check_id(gate_id):
        if not GATE_ID_RE.match(gate_id or ""):
            raise GateError("invalid-gate-id: expected gate-<16 hex>")

    def path(self, gate_id):
        self.check_id(gate_id)
        return os.path.join(self.directory, "gate-%s.json" % gate_id[len("gate-"):])

    def read(self, gate_id):
        try:
            with open(self.path(gate_id), encoding="utf-8") as handle:
                record = json.load(handle)
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            raise GateError("record-unreadable: %s (%s)" % (gate_id, type(exc).__name__))
        if not isinstance(record, dict) or record.get("gate_id") != gate_id:
            raise GateError("record-unreadable: %s is not a gate record" % gate_id)
        return record

    def write(self, record):
        atomic_write_json(self.path(record["gate_id"]), record)

    def load(self, gate_id):
        record = self.read(gate_id)
        if record is None:
            raise GateError("gate-not-found: %s" % gate_id)
        return record

    def records(self):
        found = []
        for name in os.listdir(self.directory):
            if not (name.startswith("gate-") and name.endswith(".json")):
                continue
            try:
                found.append(self.read(name[:-len(".json")]))
            except GateError:
                continue
        return sorted(found, key=lambda r: r["gate_id"])

    def stop_blocks(self):
        try:
            with open(os.path.join(self.directory, ".stop-blocks.json"), encoding="utf-8") as handle:
                data = json.load(handle)
        except FileNotFoundError:
            return {}
        return data if isinstance(data, dict) else {}

    def write_stop_blocks(self, counts):
        atomic_write_json(os.path.join(self.directory, ".stop-blocks.json"), counts)


def locate_registry(explicit=None):
    if explicit:
        return explicit
    env = os.environ.get("ADVISOR_MODELS_PATH")
    if env:
        return env
    return os.path.normpath(os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "model-routing", "models.json"))


def load_registry(path=None):
    location = locate_registry(path)
    try:
        with open(location, encoding="utf-8") as handle:
            registry = json.load(handle)
    except (OSError, ValueError) as exc:
        raise GateError("registry-unavailable: %s (%s)" % (location, type(exc).__name__))
    if not isinstance(registry, dict) or not isinstance(registry.get("kimi_triggers"), list):
        raise GateError("registry-invalid: %s has no kimi_triggers list" % location)
    return registry


def validate_trigger(registry, mode, trigger):
    """The trigger must exist in kimi_triggers and list the mode (through its aliases)."""
    for entry in registry["kimi_triggers"]:
        if isinstance(entry, dict) and entry.get("id") == trigger:
            modes = entry.get("modes")
            allowed = MODE_ALIASES.get(mode, (mode,))
            if isinstance(modes, list) and any(m in allowed for m in modes):
                return
            raise GateError("trigger-mode-invalid: trigger %s does not allow mode %s" % (trigger, mode))
    raise GateError("trigger-unknown: %s is not in kimi_triggers" % trigger)


def approved_model_ids(registry):
    """Registry model IDs in both forms: the registry's and Claude's local one without magpie/."""
    ids = set()
    models = registry.get("models")
    for model in models.values() if isinstance(models, dict) else []:
        if isinstance(model, dict) and isinstance(model.get("id"), str):
            ids.add(model["id"])
            ids.add(model["id"].removeprefix("magpie/"))
    return ids


def gate_key(session_id, prompt_id, task_id, mode, trigger):
    material = json.dumps([session_id, prompt_id, task_id, mode, trigger], separators=(",", ":"))
    return "gate-" + hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]


def new_record(gate_id, session_id, prompt_id, task_id, mode, invocation, trigger, host):
    stamp = now()
    return {
        "schema_version": SCHEMA_VERSION,
        "gate_id": gate_id,
        "session_id": session_id,
        "prompt_id": prompt_id,
        "task_id": task_id,
        "mode": mode,
        "invocation": invocation,
        "trigger": trigger,
        "state": "required",
        "host": host,
        "child_id": None,
        "block_id": None,
        "requested_model": KIMI_MODEL,
        "requested_effort": KIMI_EFFORT,
        "resolved_model": None,
        "resolved_effort": None,
        "result_path": None,
        "result_sha256": None,
        "created_at": stamp,
        "updated_at": stamp,
        "attempt": 1,
        "error": None,
    }


def create_gate(store, registry, session_id, prompt_id, task_id, mode, invocation, trigger, host):
    """Under the lock: find the record for this key or create it. Never resets an existing record."""
    if host not in HOSTS:
        raise GateError("invalid-host: %s is not one of %s" % (host, "|".join(HOSTS)))
    if mode not in MODES:
        raise GateError("invalid-mode: %s" % mode)
    if invocation not in INVOCATIONS:
        raise GateError("invalid-invocation: %s" % invocation)
    validate_trigger(registry, mode, trigger)
    gate_id = gate_key(session_id, prompt_id, task_id, mode, trigger)
    with store.lock():
        existing = store.read(gate_id)
        if existing is not None:
            return existing, False
        record = new_record(gate_id, session_id, prompt_id, task_id, mode, invocation, trigger, host)
        store.write(record)
    return record, True


def same_identity(record, host, child_id, block_id):
    return record["host"] == host and record["child_id"] == child_id and record["block_id"] == block_id


def check_launch_host(host, child_id, block_id, native):
    if host not in HOSTS:
        raise GateError("invalid-host: %s is not one of %s" % (host, "|".join(HOSTS)))
    if host in UNSETTLED_HOSTS:
        raise GateError("host-unsettled: %s cannot host a Kimi launch; repair the host (agent-mux --json)"
                        % host)
    if child_id is None and block_id is None and not (native and host == "none"):
        raise GateError("child-required: pass --child-id or --block-id%s"
                        % (" or --native on host none" if host == "none" else ""))


def transition(store, gate_id, mutate):
    """Read, change and write one record under the lock. mutate(record) edits it or raises."""
    with store.lock():
        record = store.load(gate_id)
        if mutate(record):
            record["updated_at"] = now()
            store.write(record)
    return record


def cmd_create(args):
    session_id = clean_id(args.session_id, "session-id")
    if session_id is None:
        raise GateError("invalid-session-id: required")
    registry = load_registry()
    record, created = create_gate(
        Store(resolve_gate_dir(args.gate_dir)), registry, session_id,
        clean_id(args.prompt_id, "prompt-id"), clean_id(args.task_id, "task-id"),
        args.mode, args.invocation, clean_id(args.trigger, "trigger") or "", args.host)
    return {"ok": True, "command": "create", "created": created, "gate": record}, 0


def cmd_show(args):
    return {"ok": True, "command": "show",
            "gate": Store(resolve_gate_dir(args.gate_dir)).load(args.gate_id)}, 0


def cmd_list(args):
    store = Store(resolve_gate_dir(args.gate_dir))
    session_id = clean_id(args.session_id, "session-id")
    with store.lock():
        records = store.records()
    if session_id is not None:
        records = [r for r in records if r["session_id"] == session_id]
    return {"ok": True, "command": "list", "count": len(records), "gates": records}, 0


def cmd_claim(args):
    store = Store(resolve_gate_dir(args.gate_dir))
    host = args.host
    child_id = clean_id(args.child_id, "child-id")
    block_id = clean_id(args.block_id, "block-id")
    label = clean_label(args.label)
    check_launch_host(host, child_id, block_id, args.native)

    def mutate(record):
        if record["state"] == "launched":
            if same_identity(record, host, child_id, block_id):
                return False
            raise GateError("already-launched: gate %s is claimed by child %s block %s; reuse it or "
                            "reconcile, never launch another worker"
                            % (record["gate_id"], record["child_id"], record["block_id"]))
        if record["state"] != "required":
            raise GateError("not-launchable: gate %s is %s and cannot be claimed"
                            % (record["gate_id"], record["state"]))
        record.update(state="launched", host=host, child_id=child_id, block_id=block_id)
        if label is not None:
            record["label"] = label
        return True

    return {"ok": True, "command": "claim", "gate": transition(store, args.gate_id, mutate)}, 0


def reconcile_gate(store, gate_id, host, child_id, block_id, label, resolved_model=None):
    """Reconcile a child found on the host. resolved_model is recorded only when a caller supplies a
    model it has verified (the PostToolUse hook); the CLI leaves it null until `complete`."""

    def mutate(record):
        if record["state"] == "launched":
            if same_identity(record, host, child_id, block_id):
                return False
            raise GateError("already-launched: gate %s records child %s block %s; it is not replaced "
                            "by child %s" % (record["gate_id"], record["child_id"], record["block_id"],
                                             child_id))
        if record["state"] not in ("required", "failed"):
            raise GateError("not-reconcilable: gate %s is %s" % (record["gate_id"], record["state"]))
        if record["state"] == "failed":
            record["attempt"] += 1
        record.update(state="launched", error=None, host=host, child_id=child_id, block_id=block_id)
        if label is not None:
            record["label"] = label
        if resolved_model is not None:
            record["resolved_model"] = resolved_model
        return True

    return transition(store, gate_id, mutate)


def cmd_reconcile(args):
    child_id = clean_id(args.child_id, "child-id")
    if child_id is None:
        raise GateError("invalid-child-id: required")
    block_id = clean_id(args.block_id, "block-id")
    check_launch_host(args.host, child_id, block_id, False)
    record = reconcile_gate(Store(resolve_gate_dir(args.gate_dir)), args.gate_id, args.host, child_id,
                            block_id, clean_label(args.label))
    return {"ok": True, "command": "reconcile", "gate": record}, 0


def file_sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


def cmd_complete(args):
    store = Store(resolve_gate_dir(args.gate_dir))
    result_path = os.path.abspath(os.path.expanduser(args.result_path))
    if not os.path.isfile(result_path):
        raise GateError("result-missing: %s is not a regular file" % result_path)
    try:
        digest = file_sha256(result_path)
    except OSError as exc:
        raise GateError("result-unreadable: %s (%s)" % (result_path, type(exc).__name__))
    if args.result_sha256 is not None and args.result_sha256.strip().lower() != digest:
        raise GateError("result-hash-mismatch: the supplied sha256 does not match the file")
    for value, expected, name in ((args.resolved_model, KIMI_MODEL_LOCALS, "resolved-model"),
                                  (args.resolved_effort, (KIMI_EFFORT,), "resolved-effort")):
        if value is not None and str(value).strip() not in expected:
            raise GateError("%s-mismatch: %s is not the requested Kimi %s; a fallback is never recorded"
                            % (name, value, "medium" if name == "resolved-effort" else "model"))
    resolved_model = None if args.resolved_model is None else KIMI_MODEL
    resolved_effort = None if args.resolved_effort is None else KIMI_EFFORT

    def mutate(record):
        if record["state"] == "completed":
            if record["result_path"] == result_path and record["result_sha256"] == digest:
                return False
            raise GateError("already-completed: gate %s records another result" % record["gate_id"])
        if record["state"] == "waived":
            raise GateError("waived: gate %s was waived and cannot be completed" % record["gate_id"])
        record.update(state="completed", result_path=result_path, result_sha256=digest,
                      resolved_model=resolved_model, resolved_effort=resolved_effort, error=None)
        return True

    return {"ok": True, "command": "complete", "gate": transition(store, args.gate_id, mutate)}, 0


def cmd_fail(args):
    error = clean_text(args.error, "error")

    def mutate(record):
        if record["state"] not in ("required", "launched", "failed"):
            raise GateError("not-failable: gate %s is %s" % (record["gate_id"], record["state"]))
        if record["state"] == "failed" and record["error"] == error:
            return False
        record.update(state="failed", error=error)
        return True

    return {"ok": True, "command": "fail",
            "gate": transition(Store(resolve_gate_dir(args.gate_dir)), args.gate_id, mutate)}, 0


def cmd_waive(args):
    reason = clean_text(args.reason, "reason")

    def mutate(record):
        if record["state"] == "waived":
            return False
        if record["state"] == "completed":
            raise GateError("completed: gate %s is completed and cannot be waived" % record["gate_id"])
        record.update(state="waived", waiver_reason=reason)
        return True

    return {"ok": True, "command": "waive",
            "gate": transition(Store(resolve_gate_dir(args.gate_dir)), args.gate_id, mutate)}, 0


def cmd_status(args):
    record = Store(resolve_gate_dir(args.gate_dir)).load(args.gate_id)
    pending = record["state"] not in ("completed", "waived")
    return {"ok": True, "command": "status", "pending": pending, "gate": record}, 3 if pending else 0


# Hooks


def field(payload, *names):
    """First present value among names, compared without case, hyphens and underscores. When two
    keys normalize to the same name (session_id and sessionId), snake_case keys win, then the first."""
    if not isinstance(payload, dict):
        return None
    table = {}
    for key in sorted(payload, key=lambda k: (0 if "_" in k else 1, k)):
        table.setdefault(str(key).replace("_", "").replace("-", "").lower(), payload[key])
    for name in names:
        value = table.get(name.replace("_", "").lower())
        if value is not None:
            return value
    return None


def mapping(payload, *names):
    value = field(payload, *names)
    return value if isinstance(value, dict) else {}


def kimi_command(value):
    if not isinstance(value, str):
        return None
    name = value.strip().split("\n", 1)[0].split(" ", 1)[0].strip().lstrip("/").lower()
    return name if name in KIMI_COMMANDS else None


def payload_command(payload, keys):
    for key in keys:
        name = kimi_command(field(payload, key))
        if name:
            return name
    return None


def truthy(value):
    return value is True or str(value).strip().lower() == "true"


def detect_host():
    """The host word from `agent-mux --json`. A timeout, failure or unknown answer is unverified."""
    mux = os.environ.get("AGENT_MUX") or shutil.which("agent-mux")
    if not mux:
        return "unverified"
    for command in ([mux, "--json"], ["sh", mux, "--json"]):
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=MUX_TIMEOUT)
        except OSError:
            continue
        except subprocess.SubprocessError:
            return "unverified"
        if result.returncode != 0:
            return "unverified"
        try:
            host = json.loads(result.stdout).get("host")
        except (ValueError, AttributeError):
            return "unverified"
        return host if host in HOSTS else "unverified"
    return "unverified"


def audit(event, **data):
    print(json.dumps({"advisor_gate_audit": event, **data}, sort_keys=True), file=sys.stderr)


def deny(reason, event="PreToolUse"):
    """The documented deny shape: hookSpecificOutput with the event's name and the reason."""
    return {"hookSpecificOutput": {"hookEventName": event, "permissionDecision": "deny",
                                   "permissionDecisionReason": reason}}


def block(reason):
    """The documented block shape for UserPromptExpansion and Stop: top-level decision and reason."""
    return {"decision": "block", "reason": reason}


def effort_level(value):
    """The common `effort` payload field: an object with `level`, or a plain string. None when absent."""
    if isinstance(value, dict):
        value = field(value, "level", "effort", "value")
    return None if value is None else str(value).strip().lower()


def redirect(host, label, gate_id="<id>"):
    """The visible-launcher and gate commands for a managed host, from the frozen launcher contract."""
    sandboxed = os.environ.get("AGENT_SANDBOX") == "nono"
    claude_worker = ("agent-launch --subagent -g claude -- " if sandboxed
                     else "agent-env --gateway claude ")
    launch, claim_arg, read = {
        "herdr-app": ("hc run --bg --name %s --cwd <dir> %s--agent kimi-advisor --model %s"
                      % (label, claude_worker, KIMI_MODEL_LOCAL),
                      "--child-id <child>", "hc wait <child> and `hc read --lines 80 <child>`"),
        "herdr": ("herdr agent start %s --kind claude --pane <pane> -- --agent kimi-advisor --model %s"
                  % (label, KIMI_MODEL_LOCAL), "--child-id <%s>" % label,
                  "`herdr agent prompt %s '<task>'`, then `herdr agent wait %s` or `herdr pane read <pane>`"
                  % (label, label)),
        "rex": ("rex run -c <dir> --label %s --focus=false --json -- %s--agent kimi-advisor --model %s; "
                "keep the printed .block_ids[0]" % (label, claude_worker, KIMI_MODEL_LOCAL),
                "--block-id <block>", "`rex capture -b <block> --trim` or `rex wait <block> --for 30s --json`"),
    }[host]
    return (
        "Launch it instead as a visible worker of host %s: (1) `%s`; (2) `advisor_gate.py claim "
        "--gate-id %s --host %s %s --label %s`; (3) read it with %s, write its report to a file and "
        "run `advisor_gate.py complete --gate-id %s --result-path <path>`."
        % (host, launch, gate_id, host, claim_arg, label, read, gate_id))


def unsettled_what(host):
    if host == "ambiguous":
        return ("several multiplexer variables are set and each names a live host, but this session "
                "is verifiably in none of them")
    return ("multiplexer variables are set, but the terminal or block each names is not live or "
            "cannot be checked (inherited variables)")


def expansion_command(payload):
    """The Kimi skill a UserPromptExpansion payload names: `command_name` first, then skill-like
    aliases, then the first word of the expanded prompt (`prompt`, or `expanded_prompt` as an alias)."""
    command = payload_command(payload, ("command_name", "skill_name", "skill", "command"))
    return command or payload_command(payload, ("prompt", "expanded_prompt", "expanded"))


def expansion_prompt_id(payload):
    """The payload's `prompt_id`, else a short hash of the prompt or command arguments (the raw text
    is never kept), else None: distinct requests get distinct gates and a repeat stays idempotent."""
    prompt_id = clean_id(field(payload, "prompt_id"), "prompt-id")
    if prompt_id is not None:
        return prompt_id
    for text in (field(payload, "prompt", "expanded_prompt"), field(payload, "command_args", "args")):
        if isinstance(text, str) and text.strip():
            return "h-" + hashlib.sha256(text.strip().encode("utf-8")).hexdigest()[:16]
    return None


def hook_user_prompt_expansion(payload, args):
    """A typed /kimi-* command bypasses PreToolUse, so this is where a hidden fork is prevented:
    the gate is recorded, and on any host but `none` the expansion is blocked with the way forward."""
    command = expansion_command(payload)
    if not command:
        return {}
    event = "UserPromptExpansion"
    session_id = clean_id(field(payload, "session_id"), "session-id")
    if session_id is None:
        audit(event, command=command, created=False, error="payload has no session_id")
        return {}
    host = detect_host()
    record, created = create_gate(
        Store(resolve_gate_dir(args.gate_dir)), load_registry(args.models_path), session_id,
        expansion_prompt_id(payload), clean_id(field(payload, "task_id"), "task-id"),
        KIMI_COMMANDS[command], "manual", "explicit-user-request", host)
    gate_id = record["gate_id"]
    audit(event, command=command, host=host, created=created, gate_id=gate_id, state=record["state"],
          blocked=host != "none")
    if host in MANAGED_HOSTS:
        return block(
            "/%s was not expanded: this host runs Kimi as a visible worker, not as the native fork the "
            "skill starts. Gate %s is recorded for this request (state %s). Give the worker the task brief, "
            "mode %s and a registry trigger ID, because it does not see this conversation. %s"
            % (command, gate_id, record["state"], KIMI_COMMANDS[command], redirect(host, command, gate_id)))
    if host in UNSETTLED_HOSTS:
        return block(
            "/%s was not expanded: the multiplexer host of this session is %s (%s), and Kimi is not "
            "launched in any form until the host is repaired. Gate %s is recorded and stays `required`. "
            "Run `agent-mux --json`, show the evidence to the user, and ask to restart the session from "
            "the terminal that should host it or to unset the stale variable. To drop the request, run "
            "`advisor_gate.py waive --gate-id %s --reason <reason>`."
            % (command, host, unsettled_what(host), gate_id, gate_id))
    return {}


def hook_pre_tool_use(payload, args):
    tool = str(field(payload, "tool_name", "tool") or "").strip().lower()
    if tool not in ("skill", "agent", "task"):
        return {}
    tool_input = mapping(payload, "tool_input", "input", "parameters")
    if tool == "skill":
        command = payload_command(tool_input, ("skill", "skill_name", "name", "command"))
    else:
        command = payload_command(tool_input, ("subagent_type", "agent_type", "subagent", "agent"))
    if not command:
        return {}
    host = detect_host()
    if host in MANAGED_HOSTS:
        audit("PreToolUse", tool=tool, command=command, host=host, decision="deny")
        return deny("A native %s call would fork %s and hide the Kimi worker from the host. Do not "
                     "fork: a hook never launches a worker, and a gate gets one child only. %s "
                     "A gate for this session usually exists (`advisor_gate.py list --session-id <S>`); "
                     "otherwise `advisor_gate.py create --session-id <S> --mode <mode> --invocation "
                     "manual --trigger <trigger-id> --host %s --task-id <T>` records one first."
                     % (tool, command, redirect(host, command), host))
    if host in UNSETTLED_HOSTS:
        audit("PreToolUse", tool=tool, command=command, host=host, decision="deny")
        return deny(
            "A native %s call would fork %s, but the multiplexer host of this session is %s: %s. "
            "Kimi is not launched in any form until the host is repaired. Run `agent-mux --json`, "
            "show the evidence to the user, and ask to restart the session from the terminal that "
            "should host it or to unset the stale variable. If the gate cannot be finished, "
            "`advisor_gate.py waive --gate-id <id> --reason <reason>` records an explicit waiver."
            % (tool, command, host, unsettled_what(host)))
    model = field(tool_input, "model", "model_id")
    effort = effort_level(field(tool_input, "effort", "effort_level", "reasoning_effort"))
    if (model is not None and str(model).strip() not in KIMI_MODEL_LOCALS) or (
            effort is not None and effort != KIMI_EFFORT):
        audit("PreToolUse", tool=tool, command=command, host=host, decision="deny")
        return deny("The %s call for %s overrides the pinned Kimi binding. The Kimi advisor runs only "
                    "as %s at effort %s; drop the override instead of substituting another model or "
                    "effort." % (tool, command, KIMI_MODEL_LOCAL, KIMI_EFFORT))
    audit("PreToolUse", tool=tool, command=command, host=host, decision="allow")
    return {}


def hook_pre_model_switch(payload, args):
    event = "PreModelSwitch"

    def refuse(reason):
        audit(event, decision="deny")
        return deny(reason, event)

    try:
        approved = approved_model_ids(load_registry(args.models_path))
    except GateError:
        return refuse("The model registry (%s) cannot be read, so the target cannot be checked against "
                       "the approved IDs; the switch is refused." % locate_registry(args.models_path))
    # `requested_model` is the alias the request named (sonnet, opus), not the resolved target
    target = field(payload, "to_model", "model", "new_model", "target")
    if isinstance(target, dict):
        target = field(target, "id", "name", "model")
    if target is not None and str(target).strip().removeprefix("magpie/") not in approved:
        return refuse("Model %s is not in the approved model registry; the switch is refused. Approved "
                      "IDs: %s." % (target, ", ".join(sorted(approved))))
    effort = effort_level(field(payload, "effort", "effort_level", "to_effort", "new_effort",
                                "reasoning_effort"))
    if effort in FORBIDDEN_EFFORTS:
        return refuse("Effort %s is forbidden (forbidden: %s); the switch is refused."
                      % (effort, ", ".join(FORBIDDEN_EFFORTS)))
    audit(event, decision="allow")
    return {}


def hook_post_model_switch(payload, args):
    audit("PostModelSwitch", decision="allow")
    return {}


def kimi_id(value):
    """True when a tool response field names the approved Kimi model (local or registry form)."""
    if isinstance(value, dict):
        value = field(value, "id", "model", "name")
    return isinstance(value, str) and value.strip() in KIMI_MODEL_LOCALS


def verified_model(tool_response):
    """(validated model or None, mismatch or None) from the documented PostToolUse response fields
    `resolvedModel` and `modelsUsed`. A field that is present must name only the approved Kimi
    model; another model there is a silent fallback and is reported as a mismatch."""
    resolved = field(tool_response, "resolved_model", "resolvedmodel")
    if resolved is not None and not kimi_id(resolved):
        return None, "resolved-model-mismatch"
    used = field(tool_response, "models_used", "modelsused")
    checked = []
    if used is not None:
        checked = used if isinstance(used, list) else [used]
        if any(not kimi_id(entry) for entry in checked):
            return None, "models-used-mismatch"
    if resolved is None and not checked:
        return None, None
    return KIMI_MODEL, None


def hook_post_tool_use(payload, args):
    """Audit only, except one thing: when the session's one pending Kimi gate gets its child ID from
    the finished Agent/Skill/Task call, and the response names only the approved Kimi model (or names
    none), the gate is reconciled with that child and model. Nothing else is recorded."""
    tool = str(field(payload, "tool_name", "tool") or "").strip().lower()
    if tool not in ("skill", "agent", "task"):
        return {}
    tool_input = mapping(payload, "tool_input", "input", "parameters")
    tool_response = mapping(payload, "tool_response", "output", "result")
    if tool == "skill":
        name = field(tool_input, "skill", "skill_name", "name", "command")
    else:
        name = field(tool_input, "subagent_type", "agent_type", "subagent", "agent")
    command = kimi_command(name)
    if not command:  # another skill or agent type is not a Kimi consultation, whatever its child ID
        return {}
    child = clean_id(field(tool_input, "agent_id", "subagent_id", "child_id")
                     or field(tool_response, "agent_id", "subagent_id", "child_id"), "child-id")
    session_id = clean_id(field(payload, "session_id"), "session-id")
    store = Store(resolve_gate_dir(args.gate_dir))
    report = {"tool": tool, "command": command, "pending": 0, "child_found": child is not None}
    model, mismatch = verified_model(tool_response)
    if mismatch:
        audit("PostToolUse", reconciled=False, model_mismatch=mismatch, **report)
        return {}
    report["model_verified"] = model is not None
    if not os.path.isdir(store.directory):
        audit("PostToolUse", reconciled=None, **report)
        return {}
    with store.lock():
        pending = [r for r in store.records() if r["session_id"] == session_id
                   and r["state"] in ("required", "failed")]
    report["pending"] = len(pending)
    reconciled = None
    if child is None or session_id is None or len(pending) != 1:
        audit("PostToolUse", reconciled=None, **report)
        return {}
    try:
        reconcile_gate(store, pending[0]["gate_id"], pending[0]["host"], child, pending[0]["block_id"],
                       None, model)
        reconciled = pending[0]["gate_id"]
    except GateError as exc:
        audit("PostToolUse", reconciled=False, error=str(exc), **report)
        return {}
    audit("PostToolUse", reconciled=reconciled, **report)
    return {}


def hook_session_start(payload, args):
    pointer = ("Kimi advisor policy: /kimi-advisor and /kimi-decompose are manual gates recorded by "
               "advisor_gate.py under the shared contract at ~/.agents/model-routing/"
               "advisor-contract.md and models.json; on a managed host the Kimi worker is a visible "
               "host worker, never a native fork. Host routing rules come from agent-route.")
    audit("SessionStart", decision="allow")
    return {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": pointer}}


def hook_pre_skill_shell_command(payload, args):
    audit("PreSkillShellCommand", decision="allow")
    return {}


def hook_stop(payload, args):
    store = Store(resolve_gate_dir(args.gate_dir))
    if not os.path.isdir(store.directory):
        return {}  # no gate directory yet: nothing to block, and nothing is created
    session_id = clean_id(field(payload, "session_id"), "session-id")
    if session_id is None:
        return {}
    with store.lock():
        pending = [r for r in store.records() if r["session_id"] == session_id and r["state"] in PENDING_STATES]
        counts = {r["gate_id"]: store.stop_blocks().get(r["gate_id"], 0) for r in pending}
        blocked = max(counts.values(), default=0)
        if not pending:
            decision = "allow"  # stale counts of finished gates stay in the file and are never read again
        elif truthy(field(payload, "stop_hook_active")):
            decision = "allow: stop_hook_active"
        elif blocked >= STOP_BLOCK_CAP:
            decision = "allow: block cap reached"
        else:
            counts = {gate_id: blocked + 1 for gate_id in counts}
            store.write_stop_blocks(counts)
            decision = "block"
    audit("Stop", pending=len(pending), decision=decision, blocks=counts)
    if decision != "block":
        return {}
    gates = ", ".join("%s (%s, %s, attempt %d)" % (r["gate_id"], r["mode"], r["state"], r["attempt"])
                     for r in pending)
    return block(
        "Kimi advisor gate pending: %s. Complete it or waive it before stopping; a stop hook never "
        "launches a worker. If its result is written to a file, run `advisor_gate.py complete "
        "--gate-id <id> --result-path <path>`; otherwise run `advisor_gate.py waive --gate-id <id> "
        "--reason <reason>` and tell the user the reason. Gate stop block %d of %d."
        % (gates, blocked + 1, STOP_BLOCK_CAP))


HOOKS = {name: handler for name, handler in (
    ("UserPromptExpansion", hook_user_prompt_expansion),
    ("PreToolUse", hook_pre_tool_use),
    ("PreModelSwitch", hook_pre_model_switch),
    ("PostModelSwitch", hook_post_model_switch),
    ("PostToolUse", hook_post_tool_use),
    ("SessionStart", hook_session_start),
    ("PreSkillShellCommand", hook_pre_skill_shell_command),
    ("Stop", hook_stop),
)}


def cmd_hook(args):
    names = {name.lower(): name for name in HOOKS}
    if args.event.lower() not in names:
        raise HookFailure("unknown-event: %s is not a hook event handled here" % args.event)
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        payload = {}
    try:
        return HOOKS[names[args.event.lower()]](payload if isinstance(payload, dict) else {}, args), 0
    except GateError as exc:
        raise HookFailure(str(exc)) from exc


class HookFailure(Exception):
    """A helper failure inside a hook: nothing on stdout, the error on stderr, exit 1."""


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise GateError("argument: %s" % message)


def add_gate_dir(parser):
    parser.add_argument("--gate-dir")


def build_parser():
    parser = Parser(prog="advisor_gate.py", description=__doc__,
                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("create")
    p.add_argument("--session-id", required=True)
    p.add_argument("--prompt-id")
    p.add_argument("--task-id")
    p.add_argument("--mode", choices=MODES, required=True)
    p.add_argument("--invocation", choices=INVOCATIONS, required=True)
    p.add_argument("--trigger", required=True)
    p.add_argument("--host", choices=HOSTS, required=True)
    add_gate_dir(p)
    p.set_defaults(func=cmd_create)
    for name, func in (("show", cmd_show), ("claim", cmd_claim), ("reconcile", cmd_reconcile),
                       ("complete", cmd_complete), ("fail", cmd_fail), ("waive", cmd_waive),
                       ("status", cmd_status)):
        p = sub.add_parser(name)
        p.add_argument("--gate-id", required=True)
        if name == "claim":
            p.add_argument("--host", choices=HOSTS, required=True)
            p.add_argument("--child-id")
            p.add_argument("--block-id")
            p.add_argument("--label")
            p.add_argument("--native", action="store_true")
        if name == "reconcile":
            p.add_argument("--host", choices=HOSTS, required=True)
            p.add_argument("--child-id", required=True)
            p.add_argument("--block-id")
            p.add_argument("--label")
        if name == "complete":
            p.add_argument("--result-path", required=True)
            p.add_argument("--resolved-model")
            p.add_argument("--resolved-effort")
            p.add_argument("--result-sha256")
        if name == "fail":
            p.add_argument("--error", required=True)
        if name == "waive":
            p.add_argument("--reason", required=True)
        add_gate_dir(p)
        p.set_defaults(func=func)
    p = sub.add_parser("list")
    p.add_argument("--session-id")
    add_gate_dir(p)
    p.set_defaults(func=cmd_list)
    p = sub.add_parser("hook")
    p.add_argument("event")
    add_gate_dir(p)
    p.add_argument("--models-path")
    p.set_defaults(func=cmd_hook)
    return parser


def main(argv=None):
    parser = build_parser()
    args = None
    try:
        args = parser.parse_args(argv)
        output, code = args.func(args)
    except GateError as exc:
        output = {"ok": False, "command": getattr(args, "command", None), "error": str(exc)}
        code = 2
    except Exception as exc:  # a hook failure or a helper failure
        output = None
        code = 1
        if getattr(args, "command", None) == "hook":
            # a failed hook prints nothing on stdout (nothing that is not hook JSON) and exits 1
            print("advisor_gate.py hook %s: %s" % (getattr(args, "event", None), exc if isinstance(exc, HookFailure)
                                                   else "helper-failure: %s" % type(exc).__name__), file=sys.stderr)
        else:
            output = {"ok": False, "command": getattr(args, "command", None),
                      "error": "helper-failure: %s" % type(exc).__name__}
    if output is not None:
        print(json.dumps(output, sort_keys=True))
    return code


if __name__ == "__main__":
    sys.exit(main())
