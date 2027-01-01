#!/usr/bin/env python3
"""Host-aware preflight for the OpenCode /kimi-advisor and /kimi-decompose commands.

The command templates run this script as a shell interpolation. OpenCode evaluates shell blocks
before it creates a command child session, so a non-zero exit aborts the command and no hidden
native Kimi subagent is started.

Host behavior follows the shared routing contract:
- none: create the required gate record when the T5B helper is installed, then allow the pinned
  read-only native Kimi subagent.
- herdr-app / herdr / rex (verified or heuristic): create the required gate record when possible,
  print the exact visible launcher route and exit non-zero.
- ambiguous / unverified / detection failure: create the gate record when possible, request host
  repair, and exit non-zero. Never fall back to a native subagent.
"""

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

AGENT = "kimi-advisor"
MODEL = "magpie/ollama-cloud/kimi-k3.1-pro#medium"
MANAGED_HOSTS = ("herdr-app", "herdr", "rex")
VALID_HOSTS = ("none", "herdr-app", "herdr", "rex", "ambiguous", "unverified")


def _home() -> Path:
    return Path(os.environ.get("HOME", str(Path.home())))


def detect_host():
    """Return (host, evidence, detail) using the shared T4 agent-mux --json interface."""
    candidates = [
        os.environ.get("KIMI_AGENT_MUX"),
        str(_home() / ".local" / "bin" / "agent-mux"),
        shutil.which("agent-mux"),
    ]
    exe = next((path for path in candidates if path and Path(path).is_file()), None)
    if exe is None:
        return "unverified", "unverified", "agent-mux is unavailable"
    try:
        proc = subprocess.run(
            [exe, "--json"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return "unverified", "unverified", f"agent-mux failed: {exc}"
    if proc.returncode != 0:
        return "unverified", "unverified", f"agent-mux exited {proc.returncode}"
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return "unverified", "unverified", "agent-mux did not return JSON"
    host = data.get("host") if isinstance(data, dict) else None
    evidence = data.get("evidence") if isinstance(data, dict) else None
    if host not in VALID_HOSTS or evidence not in ("none", "verified", "heuristic", "ambiguous", "unverified"):
        return "unverified", "unverified", "agent-mux returned an invalid host state"
    if host == "none":
        return "none", "none", ""
    if host in MANAGED_HOSTS and evidence in ("verified", "heuristic"):
        return host, evidence, ""
    if host in MANAGED_HOSTS:
        return host, "unverified", f"managed host {host} has no verified or heuristic evidence"
    return host, evidence, ""


def gate_paths():
    helper = Path(
        os.environ.get(
            "ADVISOR_GATE_HELPER",
            str(_home() / ".agents" / "skills" / "kimi-advisor" / "scripts" / "advisor_gate.py"),
        )
    )
    state_home = Path(os.environ.get("XDG_STATE_HOME", str(_home() / ".local" / "state")))
    gate_dir = os.environ.get("ADVISOR_GATE_DIR") or str(state_home / "opencode" / "advisor-gates")
    return helper, gate_dir


def create_gate(helper: Path, gate_dir: str, mode: str, host: str):
    """Create the required manual gate record when the shared T5B helper is available."""
    if not helper.is_file():
        return None, f"gate helper not installed: {helper}"
    session_id = os.environ.get("OPENCODE_SESSION_ID") or os.environ.get("AGENT_ROUTE_SESSION_ID") or "opencode-command"
    prompt_id = os.environ.get("OPENCODE_MESSAGE_ID") or os.environ.get("OPENCODE_PROMPT_ID") or f"command-{mode}"
    task_id = os.environ.get("KIMI_ADVISOR_TASK_ID") or f"kimi-{mode}"
    trigger = os.environ.get("KIMI_ADVISOR_TRIGGER") or "explicit-user-request"
    command = [
        sys.executable,
        str(helper),
        "create",
        "--session-id",
        session_id,
        "--prompt-id",
        prompt_id,
        "--task-id",
        task_id,
        "--mode",
        mode,
        "--invocation",
        "manual",
        "--trigger",
        trigger,
        "--host",
        host,
        "--gate-dir",
        gate_dir,
    ]
    try:
        proc = subprocess.run(command, capture_output=True, text=True, timeout=20, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"gate helper failed: {exc}"
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip() or f"exit {proc.returncode}"
        return None, f"gate create failed: {detail}"
    try:
        record = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None, "gate helper did not return JSON"
    if isinstance(record, dict) and isinstance(record.get("gate"), dict):
        record = record["gate"]
    gate_id = record.get("gate_id") if isinstance(record, dict) else None
    if not isinstance(gate_id, str) or not gate_id:
        return None, "gate helper response has no gate_id"
    return gate_id, ""


def route_lines(host: str, evidence: str, cwd: str, gate_id, gate_dir: str, helper: Path):
    qcwd = shlex.quote(cwd)
    lines = [
        f"Kimi consultation refused on managed host {host} ({evidence}): OpenCode commands cannot launch a visible",
        "host worker directly, and hidden native Kimi subagents are forbidden on this host.",
        f"Use the pinned agent={AGENT} and model={MODEL} through the visible launcher:",
    ]
    sandboxed = os.environ.get("AGENT_SANDBOX") == "nono"
    opencode_worker = (
        f"agent-launch --subagent opencode -- run --session ses_kimi_advisor --agent {AGENT} --model {MODEL} \"<kimi request>\""
        if sandboxed
        else f"agent-env opencode run --session ses_kimi_advisor --agent {AGENT} --model {MODEL} \"<kimi request>\""
    )
    if host == "herdr-app":
        lines.append(f"  hc run --bg --name kimi-advisor --cwd {qcwd} {opencode_worker}")
        lines.append("  hc wait <child>; hc read --lines 80 <child>")
        child_note = "--child-id <hc-child>"
    elif host == "herdr":
        lines.append(
            f"  herdr pane run <pane> 'opencode run --session ses_kimi_advisor --agent {AGENT} "
            f"--model {MODEL} \"<kimi request>\"'"
        )
        lines.append("  Follow the delegate-visibly placement rules; never use the main tab.")
        child_note = "--child-id <herdr-child>"
    else:
        lines.append(
            f"  rex run -c {qcwd} --label kimi-advisor --focus=false --json -- {opencode_worker}"
        )
        lines.append("  rex capture -b <block> --trim")
        lines.append("  rex wait <block> --for 30s --json")
        child_note = "--child-id <rex-block>"
    lines.append(f"Required gate: {gate_id or 'not created'}; gate dir: {gate_dir}")
    if gate_id:
        lines.append(
            "Claim it after launch: python3 "
            + shlex.quote(str(helper))
            + " claim --gate-dir "
            + shlex.quote(gate_dir)
            + " --gate-id "
            + shlex.quote(gate_id)
            + f" --host {host} {child_note}"
        )
    return lines


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--mode",
        choices=("design-advice", "decomposition", "review"),
        default="design-advice",
    )
    args = parser.parse_args()
    host, evidence, detail = detect_host()
    helper, gate_dir = gate_paths()
    gate_id, gate_error = create_gate(helper, gate_dir, args.mode, host)

    if host == "none" and evidence == "none":
        if gate_error:
            print(
                f"kimi gate preflight failed: {gate_error}. Install the shared T5B advisor gate helper before "
                "invoking /kimi-advisor or /kimi-decompose.",
                file=sys.stderr,
            )
            return 1
        print(f"Kimi advisor gate {gate_id} is required (host=none).")
        return 0

    cwd = os.getcwd()
    if host in MANAGED_HOSTS and evidence in ("verified", "heuristic"):
        lines = route_lines(host, evidence, cwd, gate_id, gate_dir, helper)
    else:
        reason = detail or f"host={host} evidence={evidence}"
        lines = [
            f"Kimi consultation denied: {reason}.",
            "Run `agent-mux --json` to inspect host evidence, then repair the host and retry.",
            f"Required gate: {gate_id or 'not created'}; gate dir: {gate_dir}",
        ]
    if gate_error:
        lines.append(f"Gate record unavailable: {gate_error}")
    print("\n".join(lines), file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
