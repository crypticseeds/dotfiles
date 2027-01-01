#!/usr/bin/env python3
"""Tests for advisor_gate.py. Stdlib only: PYTHONDONTWRITEBYTECODE=1 python3 test_advisor_gate.py"""
import concurrent.futures
import hashlib
import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "advisor_gate.py")
REGISTRY = os.path.normpath(os.path.join(HERE, "..", "..", "..", "model-routing", "models.json"))
KIMI_LOCAL = "ollama-cloud/kimi-k3.1-pro"
KIMI = "magpie/ollama-cloud/kimi-k3.1-pro"
PROMPT_MARKER = "PROMPT-MARKER-do-not-store z1Z9secret-value"
REQUIRED_FIELDS = {
    "schema_version", "gate_id", "session_id", "prompt_id", "task_id", "mode", "invocation",
    "trigger", "state", "host", "child_id", "block_id", "requested_model", "requested_effort",
    "resolved_model", "resolved_effort", "result_path", "result_sha256", "created_at", "updated_at",
    "attempt", "error",
}


def load_module():
    spec = importlib.util.spec_from_file_location("advisor_gate", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


GATE = load_module()


def run(*args, stdin=None, env=None, cwd=None):
    """Run the helper as a user does; returns (code, parsed stdout JSON or None when stdout is empty, stderr)."""
    return run_raw(*args, stdin=stdin, env=env, cwd=cwd)[:3]


def run_raw(*args, stdin=None, env=None, cwd=None):
    """Runs the helper and returns (code, parsed stdout JSON or None, stderr, raw stdout)."""
    environment = {k: v for k, v in os.environ.items() if k not in ("ADVISOR_GATE_DIR", "ADVISOR_MODELS_PATH",
                                                                      "AGENT_MUX", "XDG_RUNTIME_DIR", "AGENT_SANDBOX")}
    environment.update(env or {})
    result = subprocess.run([sys.executable, SCRIPT, *args], input=stdin, capture_output=True, text=True,
                           env=environment, cwd=cwd)
    try:
        output = json.loads(result.stdout)
    except ValueError:
        output = None
    return result.returncode, output, result.stderr, result.stdout


def hook(event, payload, env=None, gate_dir=None, extra=()):
    args = ["hook", event, *extra]
    if gate_dir:
        args += ["--gate-dir", gate_dir]
    return run(*args, stdin=json.dumps(payload), env=env)


def write_fake_mux(directory, name, body):
    path = os.path.join(directory, name)
    with open(path, "w") as handle:
        handle.write("#!/bin/sh\n" + body)
    os.chmod(path, 0o755)
    return path


def mux_for(directory, host):
    return write_fake_mux(directory, "mux-" + host, "printf '{\"host\":\"%s\",\"evidence\":\"verified\"}'\n" % host)


def record_fields(record):
    assert REQUIRED_FIELDS <= set(record), set(record) - REQUIRED_FIELDS
    assert set(record) - REQUIRED_FIELDS <= {"label", "waiver_reason"}, set(record) - REQUIRED_FIELDS


class GateCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="advisor-gate-test-", dir="/tmp/opencode" if os.path.isdir(
            "/tmp/opencode") else None)
        self.gates = os.path.join(self.tmp, "gates")
        self.env = {"ADVISOR_GATE_DIR": self.gates}

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def cli(self, *args, env=None):
        return run(*args, env={**self.env, **(env or {})})

    def create(self, session="s1", task="t1", mode="design-advice", trigger="explicit-user-request",
               host="none", invocation="manual", prompt=None, extra=(), env=None):
        args = ["create", "--session-id", session, "--task-id", task, "--mode", mode, "--invocation",
                invocation, "--trigger", trigger, "--host", host, *extra]
        if prompt is not None:
            args += ["--prompt-id", prompt]
        return self.cli(*args, env=env)

    def make(self, **kwargs):
        code, out, _ = self.create(**kwargs)
        assert code == 0, out
        return out["gate"]["gate_id"]

    def read_record(self, gate_id):
        with open(os.path.join(self.gates, "gate-%s.json" % gate_id[len("gate-"):])) as handle:
            return json.load(handle)


class CreateTest(GateCase):
    def test_create_record_and_schema(self):
        code, out, _ = self.create(prompt="p1")
        self.assertEqual(code, 0)
        self.assertTrue(out["created"])
        record = out["gate"]
        record_fields(record)
        self.assertEqual(record["state"], "required")
        self.assertEqual(record["requested_model"], KIMI)
        self.assertEqual(record["requested_effort"], "medium")
        self.assertEqual(record["attempt"], 1)
        self.assertEqual((record["session_id"], record["prompt_id"], record["task_id"]), ("s1", "p1", "t1"))
        self.assertEqual(record["schema_version"], 1)

    def test_create_is_idempotent_and_never_resets(self):
        first = self.make()
        gate_id = self.cli("claim", "--gate-id", first, "--host", "none", "--child-id", "c1")[1]["gate"]["gate_id"]
        code, out, _ = self.create()
        self.assertEqual(code, 0)
        self.assertFalse(out["created"])
        self.assertEqual(out["gate"]["gate_id"], gate_id)
        self.assertEqual(out["gate"]["state"], "launched")
        self.assertEqual(out["gate"]["child_id"], "c1")
        self.cli("waive", "--gate-id", gate_id, "--reason", "done elsewhere")
        self.assertEqual(self.create()[1]["gate"]["state"], "waived")

    def test_same_key_different_task_or_mode_is_a_new_gate(self):
        a = self.make(task="t1")
        b = self.make(task="t2")
        c = self.make(mode="decomposition", trigger="four-plus-dependent-tasks")
        self.assertEqual(len({a, b, c}), 3)
        self.assertEqual(len(self.cli("list")[1]["gates"]), 3)

    def test_prompt_and_task_dash_or_empty_mean_null(self):
        for value in ("-", ""):
            code, out, _ = self.cli("create", "--session-id", "s2", "--prompt-id", value, "--task-id", value,
                                    "--mode", "review", "--invocation", "automatic", "--trigger",
                                    "two-failed-cycles", "--host", "herdr-app")
            self.assertEqual(code, 0)
            self.assertIsNone(out["gate"]["prompt_id"])
            self.assertIsNone(out["gate"]["task_id"])
            self.assertEqual(out["gate"]["invocation"], "automatic")
        self.assertEqual(self.cli("create", "--session-id", "s2", "--mode", "review", "--invocation",
                                  "automatic", "--trigger", "two-failed-cycles", "--host", "herdr-app")
                         [1]["created"], False)

    def test_create_validation(self):
        cases = (
            ({"host": "bogus"}, "host"),
            ({"mode": "advise"}, "argument"),
            ({"invocation": "sometimes"}, "argument"),
            ({"trigger": "not-a-trigger"}, "trigger-unknown"),
            ({"mode": "design-advice", "trigger": "two-failed-cycles"}, "trigger-mode-invalid"),
            ({"mode": "decomposition", "trigger": "explicit-user-request"}, "ok"),
        )
        for override, expected in cases:
            code, out, _ = self.create(**override)
            if expected == "ok":
                self.assertEqual((code, out["ok"]), (0, True), override)
                continue
            self.assertEqual(code, 2, override)
            self.assertFalse(out["ok"])
            if expected:
                self.assertIn(expected, out["error"])
        code, out, _ = self.cli("create", "--session-id", " ", "--mode", "review", "--invocation", "manual",
                                "--trigger", "explicit-user-request", "--host", "none")
        self.assertEqual((code, out["ok"]), (2, False))
        code, out, _ = self.cli("create", "--session-id", "s3", "--mode", "review", "--invocation", "manual",
                                "--trigger", "explicit-user-request", "--host", "none",
                                "--prompt-id", "x" * 200)
        self.assertEqual((code, out["ok"]), (2, False))

    def test_registry_missing_or_invalid_fails_visibly(self):
        for path in (os.path.join(self.tmp, "missing.json"), REGISTRY.replace("models.json", "advisor-contract.md")):
            code, out, _ = self.create(env={"ADVISOR_MODELS_PATH": path})
            self.assertEqual(code, 2)
            self.assertIn("registry", out["error"])
        self.assertEqual(self.cli("list")[0], 0)  # commands that need no registry still work

    def test_registry_mode_alias(self):
        # models.json lists the design triggers under mode `design-advisor`; the gate mode is design-advice
        for trigger in ("new-architecture-schema-api-data-model", "security-auth-data-sensitivity",
                       "cross-cutting-multi-module", "ambiguity-high-rollback-cost"):
            self.assertEqual(self.create(trigger=trigger)[0], 0, trigger)
        self.assertEqual(self.create(mode="decomposition", trigger="security-auth-data-sensitivity")[0], 2)

    def test_gate_dir_resolution(self):
        with tempfile.TemporaryDirectory() as home:
            code, out, _ = run("list", env={"HOME": home})
            self.assertEqual(code, 0)
            self.assertTrue(os.path.isdir(os.path.join(home, ".cache", "agent-scratch", "advisor-gates")))
            runtime = os.path.join(home, "run")
            os.mkdir(runtime)
            run("list", env={"HOME": home, "XDG_RUNTIME_DIR": runtime})
            self.assertTrue(os.path.isdir(os.path.join(runtime, "advisor-gates")))
            self.assertFalse(os.path.exists(os.path.join(runtime, "home-only")))


class QueryTest(GateCase):
    def test_show_list_status(self):
        gate_id = self.make()
        other = self.make(session="s2", task="t9")
        self.assertEqual(self.cli("show", "--gate-id", gate_id)[1]["gate"]["gate_id"], gate_id)
        self.assertEqual(self.cli("show", "--gate-id", "gate-0000000000000000")[0], 2)
        self.assertEqual(self.cli("show", "--gate-id", "../../etc/passwd")[0], 2)
        listed = self.cli("list")[1]
        self.assertEqual(listed["count"], 2)
        self.assertEqual([g["gate_id"] for g in listed["gates"]], sorted([gate_id, other]))
        self.assertEqual(self.cli("list", "--session-id", "s2")[1]["count"], 1)
        self.assertEqual(self.cli("list", "--session-id", "nobody")[1]["count"], 0)
        self.assertEqual(self.cli("list", "--session-id", "nobody")[0], 0)

    def test_status_exit_codes(self):
        gate_id = self.make()
        code, out, _ = self.cli("status", "--gate-id", gate_id)
        self.assertEqual((code, out["ok"], out["pending"]), (3, True, True))
        self.assertEqual(out["gate"]["state"], "required")
        for state, args in (("launched", ("claim", "--gate-id", gate_id, "--host", "none", "--child-id", "c")),
                            ("failed", ("fail", "--gate-id", gate_id, "--error", "worker exited"))):
            self.cli(*args)
            self.assertEqual(self.cli("status", "--gate-id", gate_id)[0], 3, state)
        self.cli("waive", "--gate-id", gate_id, "--reason", "owner decided")
        self.assertEqual(self.cli("status", "--gate-id", gate_id)[0], 0)
        self.assertEqual(self.cli("status", "--gate-id", "gate-0000000000000000")[0], 2)


class ClaimTest(GateCase):
    def claim(self, gate_id, host, *extra):
        return self.cli("claim", "--gate-id", gate_id, "--host", host, *extra)

    def test_required_to_launched(self):
        gate_id = self.make()
        code, out, _ = self.claim(gate_id, "herdr-app", "--child-id", "child-1", "--label", "kimi-advisor")
        self.assertEqual(code, 0)
        record = out["gate"]
        record_fields(record)
        self.assertEqual((record["state"], record["host"], record["child_id"], record["label"]),
                         ("launched", "herdr-app", "child-1", "kimi-advisor"))
        self.assertIsNone(record["block_id"])
        self.assertGreaterEqual(record["updated_at"], record["created_at"])
        self.assertEqual(self.read_record(gate_id)["state"], "launched")

    def test_same_child_is_idempotent(self):
        gate_id = self.make()
        first = self.claim(gate_id, "rex", "--block-id", "block:1")[1]["gate"]
        self.assertEqual(self.claim(gate_id, "rex", "--block-id", "block:1", "--label", "ignored")[1]["gate"], first)
        self.assertEqual(self.claim(gate_id, "none", "--native")[0], 2)  # another identity is no idempotent return

    def test_different_child_or_host_is_refused(self):
        gate_id = self.make()
        self.claim(gate_id, "herdr-app", "--child-id", "child-1")
        for args in ((gate_id, "herdr-app", "--child-id", "child-2"), (gate_id, "rex", "--block-id", "b"),
                     (gate_id, "herdr-app", "--child-id", "child-1", "--block-id", "b")):
            code, out, _ = self.claim(*args)
            self.assertEqual(code, 2, args)
            self.assertIn("already-launched", out["error"])
        self.assertEqual(self.read_record(gate_id)["child_id"], "child-1")

    def test_unsettled_hosts_refused(self):
        for host in ("ambiguous", "unverified"):
            gate_id = self.make()
            code, out, _ = self.claim(gate_id, host, "--child-id", "c")
            self.assertEqual(code, 2, host)
            self.assertIn("host-unsettled", out["error"])
            self.assertEqual(self.read_record(gate_id)["state"], "required")

    def test_child_required_on_managed_hosts(self):
        gate_id = self.make()
        for host in ("herdr-app", "herdr", "rex", "none"):
            code, out, _ = self.claim(gate_id, host)
            self.assertEqual(code, 2, host)
            self.assertIn("child-required", out["error"])
        self.assertEqual(self.claim(gate_id, "herdr-app", "--native")[0], 2)
        self.assertEqual(self.claim(gate_id, "none", "--native")[0], 0)

    def test_terminal_states_cannot_be_claimed(self):
        gate_id = self.make()
        self.cli("waive", "--gate-id", gate_id, "--reason", "skipped by owner")
        code, out, _ = self.claim(gate_id, "none", "--child-id", "c")
        self.assertEqual((code, "not-launchable" in out["error"]), (2, True))
        other = self.make(task="t2")
        self.cli("fail", "--gate-id", other, "--error", "launcher timeout")
        self.assertEqual(self.claim(other, "none", "--child-id", "c")[0], 2)

    def test_label_validation(self):
        gate_id = self.make()
        self.assertEqual(self.claim(gate_id, "none", "--child-id", "c", "--label", "not a label!")[0], 2)
        self.assertEqual(self.claim(gate_id, "none", "--child-id", "c", "--label", PROMPT_MARKER)[0], 2)
        self.assertEqual(self.read_record(gate_id)["state"], "required")

    def test_two_claims_race_only_one_wins(self):
        gate_id = self.make()

        def claim(child):
            return GATE.cmd_claim(SimpleNamespace(gate_dir=self.gates, gate_id=gate_id, host="herdr-app",
                                                  child_id=child, block_id=None, label=None, native=False))

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(claim, "child-%d" % i) for i in range(2)]
            # hold the lock briefly so both threads are inside the race window
            time.sleep(0.05)
            results = []
            for future in futures:
                try:
                    results.append(future.result()[0]["gate"]["child_id"])
                except GATE.GateError as exc:
                    results.append(str(exc))
        self.assertEqual(sum(1 for r in results if r.startswith("child-")), 1)
        self.assertEqual(sum(1 for r in results if "already-launched" in r), 1)
        self.assertEqual(self.read_record(gate_id)["child_id"], [r for r in results if r.startswith("child-")][0])

        other = self.make(task="t2")
        procs = [subprocess.Popen([sys.executable, SCRIPT, "claim", "--gate-id", other, "--host", "rex",
                                   "--block-id", "b%d" % i, "--gate-dir", self.gates],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE) for i in range(2)]
        codes = sorted(p.wait() for p in procs)
        self.assertEqual(codes, [0, 2])
        self.assertEqual(stat.S_IMODE(os.stat(self.gates).st_mode), 0o700)


class ReconcileTest(GateCase):
    def test_reconcile_after_failed_increments_attempt(self):
        gate_id = self.make()
        self.cli("claim", "--gate-id", gate_id, "--host", "herdr-app", "--child-id", "c1")
        self.cli("fail", "--gate-id", gate_id, "--error", "launcher timeout")
        self.assertEqual(self.read_record(gate_id)["attempt"], 1)
        code, out, _ = self.cli("reconcile", "--gate-id", gate_id, "--host", "herdr-app", "--child-id", "c1",
                                "--label", "kimi-advisor")
        self.assertEqual(code, 0)
        record = out["gate"]
        self.assertEqual((record["state"], record["attempt"], record["error"], record["child_id"]),
                         ("launched", 2, None, "c1"))
        self.assertEqual(record["label"], "kimi-advisor")

    def test_reconcile_from_required_and_idempotent(self):
        gate_id = self.make()
        code, out, _ = self.cli("reconcile", "--gate-id", gate_id, "--host", "rex", "--child-id", "c",
                                "--block-id", "b")
        self.assertEqual((code, out["gate"]["attempt"], out["gate"]["state"]), (0, 1, "launched"))
        again = self.cli("reconcile", "--gate-id", gate_id, "--host", "rex", "--child-id", "c",
                         "--block-id", "b")[1]["gate"]
        self.assertEqual(again, out["gate"])

    def test_reconcile_refuses_a_second_child(self):
        gate_id = self.make()
        self.cli("claim", "--gate-id", gate_id, "--host", "herdr", "--child-id", "c1")
        code, out, _ = self.cli("reconcile", "--gate-id", gate_id, "--host", "herdr", "--child-id", "c2")
        self.assertEqual(code, 2)
        self.assertIn("already-launched", out["error"])
        self.assertEqual(self.read_record(gate_id)["child_id"], "c1")

    def test_reconcile_validation(self):
        gate_id = self.make()
        self.assertEqual(self.cli("reconcile", "--gate-id", gate_id, "--host", "none", "--child-id", "")[0], 2)
        for host in ("ambiguous", "unverified", "elsewhere"):
            self.assertEqual(self.cli("reconcile", "--gate-id", gate_id, "--host", host, "--child-id", "c")[0], 2)
        self.cli("waive", "--gate-id", gate_id, "--reason", "not needed")
        self.assertIn("not-reconcilable", self.cli("reconcile", "--gate-id", gate_id, "--host", "none",
                                                   "--child-id", "c")[1]["error"])


class CompleteFailWaiveTest(GateCase):
    def result(self, content=b"advice\n"):
        path = os.path.join(self.tmp, "result.md")
        with open(path, "wb") as handle:
            handle.write(content)
        return path

    def complete(self, gate_id, path, *extra):
        return self.cli("complete", "--gate-id", gate_id, "--result-path", path, *extra)

    def test_complete_records_hash_and_path(self):
        gate_id = self.make()
        path = self.result()
        code, out, _ = self.complete(gate_id, path)
        record = out["gate"]
        self.assertEqual(code, 0)
        record_fields(record)
        self.assertEqual((record["state"], record["result_path"], record["result_sha256"]),
                         ("completed", path, hashlib.sha256(b"advice\n").hexdigest()))
        self.assertIsNone(record["resolved_model"])
        self.assertEqual(self.cli("status", "--gate-id", gate_id)[0], 0)

    def test_complete_validates_hash_model_and_effort(self):
        gate_id = self.make()
        path = self.result()
        digest = hashlib.sha256(b"advice\n").hexdigest()
        self.assertEqual(self.complete(gate_id, path, "--result-sha256", digest.upper())[0], 0)
        bad = self.make(task="t2")
        self.assertIn("result-hash-mismatch", self.complete(bad, path, "--result-sha256", "0" * 64)[1]["error"])
        self.assertEqual(self.read_record(bad)["state"], "required")
        for extra in (("--resolved-model", "sonnet"), ("--resolved-model", KIMI_LOCAL.replace("kimi", "glm")),
                       ("--resolved-model", "ollama-cloud/glm-5.4"), ("--resolved-effort", "high"),
                       ("--resolved-effort", "low")):
            code, out, _ = self.complete(bad, path, *extra)
            self.assertEqual((code, out["ok"]), (2, False), extra)
            self.assertIn("mismatch", out["error"])
        code, out, _ = self.complete(bad, path, "--resolved-model", KIMI_LOCAL, "--resolved-effort", "medium")
        self.assertEqual(code, 0)
        self.assertEqual((out["gate"]["resolved_model"], out["gate"]["resolved_effort"]), (KIMI, "medium"))

    def test_complete_requires_a_readable_regular_file(self):
        gate_id = self.make()
        for path in (os.path.join(self.tmp, "missing.md"), self.tmp):
            code, out, _ = self.complete(gate_id, path)
            self.assertEqual((code, out["ok"]), (2, False))
        self.assertEqual(self.read_record(gate_id)["state"], "required")

    def test_complete_idempotent_and_conflict(self):
        gate_id = self.make()
        first = self.complete(gate_id, self.result())[1]["gate"]
        self.assertEqual(self.complete(gate_id, self.result())[1]["gate"], first)
        other = self.result(b"other advice")
        code, out, _ = self.complete(gate_id, other)
        self.assertEqual((code, "already-completed" in out["error"]), (2, True))
        waived = self.make(task="t2")
        self.cli("waive", "--gate-id", waived, "--reason", "owner waived")
        self.assertIn("waived", self.complete(waived, self.result())[1]["error"])

    def test_fail(self):
        gate_id = self.make()
        code, out, _ = self.cli("fail", "--gate-id", gate_id, "--error", "hc run refused the launch")
        self.assertEqual((code, out["gate"]["state"], out["gate"]["error"]), (0, "failed", "hc run refused the launch"))
        self.assertEqual(self.cli("fail", "--gate-id", gate_id, "--error", "hc run refused the launch")[1]["gate"],
                         out["gate"])
        self.cli("claim", "--gate-id", gate_id, "--host", "none", "--child-id", "c")
        self.assertEqual(self.cli("fail", "--gate-id", gate_id, "--error", "worker exited 1")[1]["gate"]["error"],
                         "worker exited 1")
        self.assertEqual(self.cli("status", "--gate-id", gate_id)[0], 3)
        done = self.make(task="t2")
        self.cli("waive", "--gate-id", done, "--reason", "x")
        self.assertIn("not-failable", self.cli("fail", "--gate-id", done, "--error", "late")[1]["error"])

    def test_waive_is_explicit(self):
        gate_id = self.make()
        code, out, _ = self.cli("waive", "--gate-id", gate_id, "--reason", "Owner: advice not needed")
        record = out["gate"]
        self.assertEqual((record["state"], record["waiver_reason"]), ("waived", "Owner: advice not needed"))
        record_fields(record)
        self.assertEqual(self.cli("waive", "--gate-id", gate_id, "--reason", "other")[1]["gate"], record)

    def test_text_fields_reject_prompts(self):
        gate_id = self.make()
        long_text = "word " * 200
        self.assertEqual(self.cli("fail", "--gate-id", gate_id, "--error", long_text)[0], 2)
        self.assertEqual(self.cli("waive", "--gate-id", gate_id, "--reason", long_text)[0], 2)
        self.assertEqual(self.read_record(gate_id)["state"], "required")
        self.cli("fail", "--gate-id", gate_id, "--error", "line one\nline two")
        self.assertEqual(self.read_record(gate_id)["error"], "line one line two")


class SafetyTest(GateCase):
    def test_record_files_hold_no_prompt_and_only_schema_fields(self):
        gate_id = self.make(prompt="p1")
        self.cli("claim", "--gate-id", gate_id, "--host", "herdr-app", "--child-id", "c", "--label", "kimi-advisor")
        self.cli("fail", "--gate-id", gate_id, "--error", "worker failed")
        for name in os.listdir(self.gates):
            with open(os.path.join(self.gates, name)) as handle:
                handle.read()
        record = self.read_record(gate_id)
        record_fields(record)
        for key in record:
            self.assertNotIn("prompt", key.replace("prompt_id", ""))
        self.assertNotIn(PROMPT_MARKER, json.dumps(record))
        self.assertTrue(all(name.startswith(("gate-", ".")) for name in os.listdir(self.gates)), os.listdir(self.gates))

    def test_permissions(self):
        gate_id = self.make()
        self.assertEqual(stat.S_IMODE(os.stat(self.gates).st_mode), 0o700)
        record_path = os.path.join(self.gates, "gate-%s.json" % gate_id[len("gate-"):])
        self.assertEqual(stat.S_IMODE(os.stat(record_path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.gates, ".lock")).st_mode), 0o600)
        loose = os.path.join(self.tmp, "loose")
        os.mkdir(loose, 0o755)
        self.assertEqual(run("list", "--gate-dir", loose)[0], 0)
        self.assertEqual(stat.S_IMODE(os.stat(loose).st_mode), 0o700)

    def test_interrupted_write_leaves_valid_records(self):
        gate_id = self.make()
        record = self.read_record(gate_id)
        target = os.path.join(self.gates, "gate-%s.json" % gate_id[len("gate-"):])

        def torn_dump(data, handle, **kwargs):
            handle.write('{"gate_id": "gate-')
            raise OSError("simulated crash mid-write")

        with mock.patch.object(GATE.json, "dump", torn_dump):
            with self.assertRaises(OSError):
                GATE.atomic_write_json(target, {**record, "state": "launched"})
        self.assertEqual(self.read_record(gate_id), record)
        self.assertEqual([n for n in os.listdir(self.gates) if n.startswith(".tmp-")], [])
        # a leftover temp file and an unrelated file are never read as records
        with open(os.path.join(self.gates, ".tmp-1-dead"), "w") as handle:
            handle.write('{"gate_id": "gate-')
        with open(os.path.join(self.gates, "notes.txt"), "w") as handle:
            handle.write("x")
        self.assertEqual(len(self.cli("list")[1]["gates"]), 1)

    def test_repeated_transitions_stay_valid_json(self):
        ids = [self.make(task="t%d" % i) for i in range(4)]
        for index, gate_id in enumerate(ids):
            for step in range(6):
                host = ["herdr-app", "rex", "none"][index % 3]
                extra = ["--block-id", "b"] if host == "rex" else ["--child-id", "c%d" % step]
                if step % 2:
                    self.cli("reconcile", "--gate-id", gate_id, "--host", host, "--child-id", "c%d" % step,
                             *(["--block-id", "b"] if host == "rex" else []))
                elif step == 4:
                    self.cli("waive", "--gate-id", gate_id, "--reason", "r")
                else:
                    self.cli("claim", "--gate-id", gate_id, "--host", host, *extra)
        for name in os.listdir(self.gates):
            if name.endswith(".json"):
                with open(os.path.join(self.gates, name)) as handle:
                    json.load(handle)


class HostDetectionTest(GateCase):
    def detect(self, body, name="mux"):
        path = write_fake_mux(self.tmp, name, body)
        with mock.patch.dict(os.environ, {"AGENT_MUX": path}):
            return GATE.detect_host()

    def test_hosts(self):
        for host in ("none", "herdr-app", "herdr", "rex"):
            self.assertEqual(self.detect("printf '{\"host\":\"%s\"}'\n" % host), host)

    def test_unsettled_failure_and_unknown(self):
        self.assertEqual(self.detect("printf '{\"host\":\"ambiguous\"}'\n"), "ambiguous")
        self.assertEqual(self.detect("printf '{\"host\":\"unverified\"}'\n"), "unverified")
        self.assertEqual(self.detect("printf 'garbage'\n"), "unverified")
        self.assertEqual(self.detect("exit 3\n"), "unverified")
        self.assertEqual(self.detect("printf '{\"host\":\"herdr-app-extra\"}'\n"), "unverified")
        with mock.patch.dict(os.environ, {"AGENT_MUX": os.path.join(self.tmp, "absent")}):
            self.assertEqual(GATE.detect_host(), "unverified")

    def test_timeout_is_unverified(self):
        path = write_fake_mux(self.tmp, "slow", "sleep 5\n")
        with mock.patch.dict(os.environ, {"AGENT_MUX": path}), mock.patch.object(GATE, "MUX_TIMEOUT", 0.3):
            self.assertEqual(GATE.detect_host(), "unverified")

    def test_env_is_not_trusted_over_agent_mux(self):
        # HC_TERMINAL_ID set but agent-mux says none: the answer is agent-mux's
        path = mux_for(self.tmp, "none")
        with mock.patch.dict(os.environ, {"AGENT_MUX": path, "HC_TERMINAL_ID": "terminal-1"}):
            self.assertEqual(GATE.detect_host(), "none")


class HookTest(GateCase):
    DENY_KEYS = {"hookSpecificOutput"}
    SPECIFIC_DENY_KEYS = {"hookEventName", "permissionDecision", "permissionDecisionReason"}
    BLOCK_KEYS = {"decision", "reason"}

    def payload(self, **fields):
        return {"session_id": "hook-session", "cwd": self.tmp, **fields}

    def hook_env(self, host):
        return {**self.env, "AGENT_MUX": mux_for(self.tmp, host)}

    def decision(self, event, payload, host, **kwargs):
        """Runs a hook and asserts it succeeded with exactly the documented keys; returns the object."""
        code, out, _ = hook(event, payload, self.hook_env(host), **kwargs)
        self.assertEqual(code, 0, (event, out))
        self.assertIsInstance(out, dict, event)
        return out

    def assert_deny(self, out, event, *reason_parts):
        self.assertEqual(set(out), self.DENY_KEYS)
        specific = out["hookSpecificOutput"]
        self.assertEqual(set(specific), self.SPECIFIC_DENY_KEYS)
        self.assertEqual((specific["hookEventName"], specific["permissionDecision"]), (event, "deny"))
        for part in reason_parts:
            self.assertIn(part, specific["permissionDecisionReason"])

    def assert_block(self, out, *reason_parts):
        self.assertEqual(set(out), self.BLOCK_KEYS)
        self.assertEqual(out["decision"], "block")
        for part in reason_parts:
            self.assertIn(part, out["reason"])

    def assert_allow(self, out):
        self.assertEqual(out, {})

    def session_gates(self, session=None):
        args = ["list"] + (["--session-id", session] if session else [])
        return self.cli(*args)[1]["gates"]

    def expansion(self, host, **fields):
        return self.decision("UserPromptExpansion", self.payload(**fields), host)

    def test_user_prompt_expansion_documented_payload_creates_the_gate(self):
        payload = self.payload(expansion_type="slash_command", command_name="kimi-advisor",
                               command_args="review %s" % PROMPT_MARKER,
                               prompt="/kimi-advisor review %s" % PROMPT_MARKER, prompt_id="prompt-uuid-1",
                               command_source="user")
        code, out, err = hook("UserPromptExpansion", payload, self.hook_env("herdr-app"))
        self.assertEqual(code, 0)
        self.assert_block(out)
        record = self.session_gates("hook-session")[0]
        record_fields(record)
        self.assertEqual((record["state"], record["mode"], record["trigger"], record["host"],
                          record["invocation"], record["prompt_id"]),
                         ("required", "design-advice", "explicit-user-request", "herdr-app", "manual",
                          "prompt-uuid-1"))
        # the same payload is idempotent
        self.assertEqual(hook("UserPromptExpansion", payload, self.hook_env("herdr-app"))[0], 0)
        self.assertEqual(len(self.session_gates()), 1)
        for name in os.listdir(self.gates):
            with open(os.path.join(self.gates, name)) as handle:
                self.assertNotIn(PROMPT_MARKER, handle.read())
        self.assertNotIn(PROMPT_MARKER, err)
        self.assertIn("advisor_gate_audit", err)

    def test_user_prompt_expansion_none_allows_and_managed_and_unsettled_block(self):
        self.assert_allow(self.expansion("none", command_name="kimi-advisor"))
        self.assertEqual(self.session_gates("hook-session")[0]["host"], "none")
        launches = {
            "herdr-app": "hc run --bg --name kimi-advisor --cwd <dir> agent-env --gateway claude "
                         "--agent kimi-advisor --model %s" % KIMI_LOCAL,
            "herdr": "herdr agent start kimi-advisor --kind claude --pane <pane> -- --agent kimi-advisor "
                     "--model %s" % KIMI_LOCAL,
            "rex": "rex run -c <dir> --label kimi-advisor --focus=false --json -- agent-env --gateway claude "
                   "--agent kimi-advisor --model %s" % KIMI_LOCAL,
        }
        for host, launch in launches.items():
            session = "expansion-" + host
            out = self.decision("UserPromptExpansion", self.payload(session_id=session, command_name="kimi-advisor",
                                                                   prompt="/kimi-advisor"), host)
            gate_id = self.session_gates(session)[0]["gate_id"]
            self.assert_block(out, "was not expanded", gate_id, launch, "advisor_gate.py claim --gate-id %s" % gate_id,
                              "--host %s" % host, "advisor_gate.py complete --gate-id %s" % gate_id)
            self.assertEqual(self.read_record(gate_id)["state"], "required")  # blocked, not launched
        for host in ("ambiguous", "unverified"):
            session = "expansion-" + host
            out = self.decision("UserPromptExpansion", self.payload(session_id=session, command_name="kimi-decompose",
                                                                   prompt="/kimi-decompose"), host)
            gate_id = self.session_gates(session)[0]["gate_id"]
            self.assert_block(out, "was not expanded", host, gate_id, "agent-mux --json",
                              "advisor_gate.py waive --gate-id %s" % gate_id)
            self.assertNotIn("hc run", out["reason"])
            self.assertNotIn("rex run", out["reason"])
        # a repeated typed command on a managed host is blocked again and still has one gate
        session = "expansion-rex"
        before = len(self.session_gates(session))
        self.assert_block(self.expansion("rex", session_id=session, command_name="kimi-advisor",
                                          prompt="/kimi-advisor"))
        self.assertEqual(len(self.session_gates(session)), before)

    def test_user_prompt_expansion_prompt_id_fallback(self):
        # no prompt_id: a hash of the prompt keeps requests apart without keeping the text
        first = self.expansion("none", command_name="kimi-advisor", prompt="/kimi-advisor review the auth module %s"
                               % PROMPT_MARKER)
        second = self.expansion("none", command_name="kimi-advisor",
                                prompt="/kimi-advisor review the auth module again")
        repeat = self.expansion("none", command_name="kimi-advisor", prompt="/kimi-advisor review the auth module %s"
                                % PROMPT_MARKER)
        self.assert_allow(first)
        self.assert_allow(second)
        self.assert_allow(repeat)
        gates = self.session_gates("hook-session")
        self.assertEqual(len(gates), 2)
        ids = {g["prompt_id"] for g in gates}
        self.assertTrue(all(re.fullmatch(r"h-[0-9a-f]{16}", value) for value in ids), ids)
        self.assertNotIn(PROMPT_MARKER, json.dumps(gates))
        for name in os.listdir(self.gates):
            with open(os.path.join(self.gates, name)) as handle:
                self.assertNotIn("review the auth module", handle.read())
        # command_args alone also separates requests
        self.expansion("none", session_id="args-session", command_name="kimi-decompose", command_args="split feature A")
        self.expansion("none", session_id="args-session", command_name="kimi-decompose", command_args="split feature B")
        self.assertEqual(len(self.session_gates("args-session")), 2)
        # neither prompt nor arguments: prompt_id is null and the gate is keyed on session and mode
        self.expansion("none", session_id="bare-session", command_name="kimi-advisor")
        self.expansion("none", session_id="bare-session", command_name="kimi-advisor")
        gates = self.session_gates("bare-session")
        self.assertEqual([g["prompt_id"] for g in gates], [None])
        # the payload's prompt_id wins over the hash
        self.expansion("none", session_id="id-session", command_name="kimi-advisor", prompt="/kimi-advisor x",
                        prompt_id="uuid-7")
        self.assertEqual([g["prompt_id"] for g in self.session_gates("id-session")], ["uuid-7"])

    def test_user_prompt_expansion_field_aliases(self):
        cases = (
            ({"skill_name": "kimi-decompose"}, "decomposition"),
            ({"expanded_prompt": "/kimi-decompose split this"}, "decomposition"),
            ({"expandedPrompt": "/kimi-decompose split this", "sessionId": "hook-session"}, "decomposition"),
            ({"expanded_prompt": "/kimi-advisor\nlong body"}, "design-advice"),
            ({"prompt": "/kimi-advisor first word only"}, "design-advice"),
        )
        for index, (fields, mode) in enumerate(cases):
            session = "hook-session-%d" % index
            self.assert_allow(self.decision("UserPromptExpansion", {"session_id": session, **fields}, "none"))
            self.assertEqual([g["mode"] for g in self.session_gates(session)], [mode])

    def test_user_prompt_expansion_ignores_other_commands(self):
        for fields in ({"command_name": "deep-research", "prompt": "/deep-research x"},
                       {"command_name": "deploy", "command_args": "prod"},
                       {"prompt": "please run /kimi-advisor for me"},
                       {"command_args": "kimi-advisor"}):
            self.assert_allow(self.expansion("unverified", **fields))
        self.assertEqual(self.session_gates(), [])
        self.assert_allow(self.decision("UserPromptExpansion", {"prompt": "/kimi-advisor"}, "none"))
        self.assertEqual(self.session_gates(), [])

    def test_hook_helper_failure_is_stderr_only(self):
        missing = os.path.join(self.tmp, "none.json")
        code, out, err, raw = run_raw("hook", "UserPromptExpansion", "--gate-dir", self.gates, "--models-path", missing,
                                     stdin=json.dumps(self.payload(command_name="kimi-advisor")),
                                     env=self.hook_env("none"))
        self.assertEqual((code, out, raw), (1, None, ""))
        self.assertIn("registry", err)
        unwritable = os.path.join(self.tmp, "not-a-dir")
        with open(unwritable, "w") as handle:
            handle.write("file")
        code, out, err, raw = run_raw("hook", "UserPromptExpansion", "--gate-dir", unwritable,
                                     stdin=json.dumps(self.payload(command_name="kimi-advisor")),
                                     env={k: v for k, v in self.hook_env("none").items() if k != "ADVISOR_GATE_DIR"})
        self.assertEqual((code, out, raw), (1, None, ""))
        self.assertIn("advisor_gate.py hook UserPromptExpansion", err)
        self.assertEqual(self.session_gates(), [])

    def test_managed_host_launch_follows_parent_sandbox(self):
        templates = {
            "herdr-app": "hc run --bg --name kimi-advisor --cwd <dir> agent-launch --subagent -g claude -- "
                         "--agent kimi-advisor --model %s" % KIMI_LOCAL,
            "rex": "rex run -c <dir> --label kimi-advisor --focus=false --json -- agent-launch "
                   "--subagent -g claude -- --agent kimi-advisor --model %s" % KIMI_LOCAL,
        }
        for host, launch in templates.items():
            out = hook("PreToolUse", self.payload(tool_name="Skill", tool_input={"skill": "kimi-advisor"}),
                       {**self.hook_env(host), "AGENT_SANDBOX": "nono"})
            self.assertEqual(out[0], 0)
            self.assert_deny(out[1], "PreToolUse", launch,
                             "advisor_gate.py claim --gate-id <id> --host %s" % host)

    def test_pre_tool_use_managed_hosts_deny_with_redirect(self):
        templates = {
            "herdr-app": "hc run --bg --name {label} --cwd <dir> agent-env --gateway claude "
                         "--agent kimi-advisor --model %s" % KIMI_LOCAL,
            "rex": "rex run -c <dir> --label {label} --focus=false --json -- agent-env --gateway claude "
                   "--agent kimi-advisor --model %s" % KIMI_LOCAL,
            "herdr": "herdr agent start {label} --kind claude --pane <pane> -- --agent kimi-advisor "
                     "--model %s" % KIMI_LOCAL,
        }
        for host, template in templates.items():
            for tool, tool_input in (("Skill", {"skill": "kimi-advisor"}), ("Skill", {"skill": "/kimi-decompose"}),
                                     ("Agent", {"subagent_type": "kimi-advisor", "prompt": PROMPT_MARKER}),
                                     ("Task", {"subagent_type": "kimi-decompose"})):
                label = "kimi-decompose" if "kimi-decompose" in json.dumps(tool_input) else "kimi-advisor"
                code, out, err = hook("PreToolUse", self.payload(tool_name=tool, tool_input=tool_input),
                                      self.hook_env(host))
                self.assertEqual(code, 0, (host, tool))
                self.assert_deny(out, "PreToolUse", template.format(label=label),
                                 "advisor_gate.py claim --gate-id <id> --host %s" % host,
                                 "advisor_gate.py complete --gate-id <id>")
                self.assertNotIn(PROMPT_MARKER, out["hookSpecificOutput"]["permissionDecisionReason"] + err)
        reason = self.decision("PreToolUse", self.payload(tool_name="Skill", tool_input={"skill": "kimi-advisor"}),
                               "rex")["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn("rex capture -b <block> --trim", reason)
        self.assertIn("--block-id <block>", reason)
        reason = self.decision("PreToolUse", self.payload(toolName="Skill", toolInput={"name": "kimi-advisor"}),
                               "herdr")["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn("herdr agent prompt kimi-advisor '<task>'", reason)

    def test_pre_tool_use_unsettled_hosts_deny_with_repair(self):
        for host in ("ambiguous", "unverified"):
            payload = self.payload(tool_name="Agent", tool_input={"subagent_type": "kimi-advisor"})
            reason = self.decision("PreToolUse", payload, host)["hookSpecificOutput"]["permissionDecisionReason"]
            self.assertIn("agent-mux --json", reason)
            self.assertIn(host, reason)
            self.assertNotIn("hc run", reason)
        self.assertEqual(self.session_gates(), [])

    def test_pre_tool_use_standalone_host(self):
        for tool_input in ({"skill": "kimi-advisor"}, {"skill": "kimi-decompose", "model": KIMI_LOCAL},
                           {"subagent_type": "kimi-advisor"}, {"subagent_type": "kimi-advisor", "effort": "medium"},
                           {"subagent_type": "kimi-advisor", "effort": {"level": "medium"}}):
            payload = self.payload(tool_name="Agent" if "subagent_type" in tool_input else "Skill",
                                   tool_input=tool_input, effort={"level": "high"})
            self.assert_allow(self.decision("PreToolUse", payload, "none"))
        for tool_input in ({"subagent_type": "kimi-advisor", "model": "sonnet"},
                           {"subagent_type": "kimi-advisor", "model": "ollama-cloud/glm-5.4"},
                           {"subagent_type": "kimi-advisor", "effort": "high"},
                           {"subagent_type": "kimi-advisor", "effort": {"level": "xhigh"}},
                           {"skill": "kimi-advisor", "model": "opus"}):
            out = self.decision("PreToolUse", self.payload(tool_name="Agent" if "subagent_type" in tool_input
                                                           else "Skill", tool_input=tool_input), "none")
            self.assert_deny(out, "PreToolUse", "overrides the pinned Kimi binding")

    def test_other_tools_and_other_skills_are_allowed_without_detection(self):
        marker = write_fake_mux(self.tmp, "mux-trap", "touch %s\n" % os.path.join(self.tmp, "mux-was-run"))
        for payload in (self.payload(tool_name="Bash", tool_input={"command": "hc run --bg -- true"}),
                        self.payload(tool_name="Edit", tool_input={"file_path": "/x"}),
                        self.payload(tool_name="Skill", tool_input={"skill": "deep-research"}),
                        self.payload(tool_name="Agent", tool_input={"subagent_type": "code-reviewer"}),
                        {"tool_name": "Agent", "tool_input": "not a map", "subagent_type": "kimi-advisor"},
                        {}):
            code, out, _ = hook("PreToolUse", payload, {**self.env, "AGENT_MUX": marker})
            self.assertEqual(code, 0)
            self.assert_allow(out)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "mux-was-run")))

    def test_pre_model_switch(self):
        allowed = (
            {"to_model": KIMI_LOCAL, "source": "command"},
            {"to_model": KIMI, "source": "/model"},
            {"to_model": "ollama-cloud/deepseek-v4.1-flash:1214"},
            {"to_model": "ollama-cloud/glm-5.4", "effort": "high"},
            {"to_model": "ollama-cloud/inkling-2-small", "effort": {"level": "high"}},
            {"from_model": "a", "requested_model": "opus"},
            {"to_model": {"id": KIMI_LOCAL}},
        )
        for fields in allowed:
            self.assert_allow(self.decision("PreModelSwitch", fields, "none"))
        refused = (
            ({"to_model": "sonnet"}, "not in the approved model registry"),
            ({"to_model": "ollama-cloud/deepseek-v4.1-flash:sunset"}, "not in the approved model registry"),
            ({"to_model": "magpie/ollama-cloud/unknown"}, "not in the approved model registry"),
            ({"to_model": KIMI_LOCAL, "effort": "low"}, "forbidden"),
            ({"effort": "xhigh"}, "forbidden"),
            ({"to_model": KIMI_LOCAL, "effort": {"level": "max"}}, "forbidden"),
            ({"to_model": KIMI_LOCAL, "effort": {"level": "Auto"}}, "forbidden"),
        )
        for fields, expected in refused:
            self.assert_deny(self.decision("PreModelSwitch", fields, "none"), "PreModelSwitch", expected)
        self.assert_deny(self.decision("PreModelSwitch", {"to_model": "sonnet"}, "none",
                                      extra=("--models-path", os.path.join(self.tmp, "none"))),
                         "PreModelSwitch", "cannot be read")

    def test_audit_only_events_print_the_empty_object(self):
        for event, payload in (("PostModelSwitch", {"from_model": "a", "to_model": "b"}),
                               ("PreSkillShellCommand", {"command": "echo hi", "skill": "kimi-advisor"}),
                               ("PreSkillShellCommand", {})):
            self.assert_allow(self.decision(event, payload, "none"))
        self.assertEqual(self.session_gates(), [])

    def test_post_tool_use_reconciles_only_with_a_child(self):
        env = self.hook_env("none")
        self.expansion("none", command_name="kimi-advisor")
        gate_id = self.session_gates("hook-session")[0]["gate_id"]
        self.assert_allow(self.decision("PostToolUse",
                                       self.payload(tool_name="Bash", tool_input={"command": "ls"}), "none"))
        self.assertEqual(self.read_record(gate_id)["state"], "required")
        response = {"agent_id": "agent-abc", "output": "agent report body %s" % PROMPT_MARKER}
        payload = self.payload(tool_name="Agent",
                               tool_input={"subagent_type": "kimi-advisor", "prompt": PROMPT_MARKER},
                               tool_response=response)
        self.assert_allow(self.decision("PostToolUse", payload, "none"))
        record = self.read_record(gate_id)
        self.assertEqual((record["state"], record["child_id"], record["host"]), ("launched", "agent-abc", "none"))
        record_fields(record)
        for name in os.listdir(self.gates):
            with open(os.path.join(self.gates, name)) as handle:
                self.assertNotIn(PROMPT_MARKER, handle.read())
        # several pending gates for the session: audit only
        self.expansion("none", session_id="hook-session-2", command_name="kimi-decompose")
        self.expansion("none", session_id="hook-session-2", command_name="kimi-advisor", task_id="second")
        payload = {"session_id": "hook-session-2", "tool_name": "Agent",
                   "tool_input": {"subagent_type": "kimi-advisor"},
                   "tool_response": {"agent_id": "agent-x"}}
        self.assert_allow(self.decision("PostToolUse", payload, "none"))
        self.assertEqual({g["state"] for g in self.session_gates("hook-session-2")}, {"required"})
        # a response without model fields leaves resolved_model unverified
        self.assertIsNone(self.read_record(gate_id)["resolved_model"])

    def test_post_tool_use_requires_a_kimi_call_and_the_kimi_model(self):
        body = "agent report body %s" % PROMPT_MARKER
        cases = (
            ("explore", {"subagent_type": "Explore"}, {"agent_id": "a1", "output": body}, "required", None),
            ("code-reviewer", {"subagent_type": "code-reviewer"}, {"agent_id": "a1"}, "required", None),
            ("other-skill", {"skill": "deep-research"}, {"agent_id": "a1"}, "required", None),
            ("resolved-mismatch", {"subagent_type": "kimi-advisor"},
             {"agent_id": "a1", "resolvedModel": "ollama-cloud/glm-5.4"}, "required", None),
            ("resolved-alias", {"subagent_type": "kimi-advisor"}, {"agent_id": "a1", "resolvedModel": "sonnet"},
             "required", None),
            ("used-mismatch", {"subagent_type": "kimi-advisor"},
             {"agent_id": "a1", "modelsUsed": [KIMI_LOCAL, "ollama-cloud/glm-5.4"]}, "required", None),
            ("used-single", {"subagent_type": "kimi-advisor"}, {"agent_id": "a1", "modelsUsed": "opus"},
             "required", None),
            ("used-mismatch-without-child", {"subagent_type": "kimi-advisor"}, {"modelsUsed": ["sonnet"]},
             "required", None),
            ("resolved-ok", {"subagent_type": "kimi-advisor"}, {"agent_id": "a1", "resolvedModel": KIMI_LOCAL},
             "launched", KIMI),
            ("resolved-registry-form", {"subagent_type": "kimi-advisor"}, {"agent_id": "a1", "resolvedModel": KIMI},
             "launched", KIMI),
            ("used-ok", {"subagent_type": "kimi-advisor"}, {"agent_id": "a1", "modelsUsed": [KIMI_LOCAL]},
             "launched", KIMI),
            ("both-ok", {"skill": "kimi-decompose"}, {"agent_id": "a1", "resolvedModel": KIMI_LOCAL,
                                                       "modelsUsed": [KIMI_LOCAL]},
             "launched", KIMI),
        )
        for session, tool_input, response, state, model in cases:
            self.expansion("none", session_id=session, command_name="kimi-advisor")
            gate_id = self.session_gates(session)[0]["gate_id"]
            code, out, err = hook("PostToolUse", self.payload(session_id=session, tool_name="Skill" if "skill" in
                                                              tool_input else "Agent",
                                                              tool_input=tool_input, tool_response=response),
                                  self.hook_env("none"))
            self.assertEqual((code, out), (0, {}), session)
            record = self.read_record(gate_id)
            self.assertEqual((record["state"], record["resolved_model"]), (state, model), session)
            record_fields(record)
            if "mismatch" in session:
                self.assertIn('"model_mismatch"', err)
                self.assertNotIn('"reconciled": true', err)
            for name in os.listdir(self.gates):
                with open(os.path.join(self.gates, name)) as handle:
                    self.assertNotIn("agent report body", handle.read())
            self.assertNotIn("agent report body", err)

    def test_session_start(self):
        out = self.decision("SessionStart", {"session_id": "s", "source": "startup"}, "none")
        self.assertEqual(set(out), {"hookSpecificOutput"})
        specific = out["hookSpecificOutput"]
        self.assertEqual(set(specific), {"hookEventName", "additionalContext"})
        self.assertEqual(specific["hookEventName"], "SessionStart")
        self.assertIn("/kimi-advisor", specific["additionalContext"])
        self.assertNotIn("\n", specific["additionalContext"])
        self.assertNotIn("hc run", specific["additionalContext"])
        self.assertEqual(self.session_gates(), [])

    def test_stop_blocks_then_caps_and_allows(self):
        env = self.hook_env("none")
        self.expansion("none", command_name="kimi-advisor")
        gate_id = self.session_gates("hook-session")[0]["gate_id"]
        self.assert_allow(self.decision("Stop", {"session_id": "other"}, "none"))
        for expected in (1, 2, 3):
            self.assert_block(self.decision("Stop", {"session_id": "hook-session"}, "none"),
                              "advisor_gate.py complete --gate-id <id>", "advisor_gate.py waive --gate-id <id>",
                              "Gate stop block %d of 3" % expected)
            self.assertEqual(self.read_record(gate_id)["state"], "required")
        for _ in range(2):
            self.assert_allow(self.decision("Stop", {"session_id": "hook-session"}, "none"))
        with open(os.path.join(self.gates, ".stop-blocks.json")) as handle:
            self.assertEqual(json.load(handle), {gate_id: 3})

    def test_stop_loop_protection_and_waiver_allow(self):
        env = self.hook_env("none")
        self.expansion("none", command_name="kimi-advisor")
        gate_id = self.session_gates("hook-session")[0]["gate_id"]
        self.assert_block(self.decision("Stop", {"session_id": "hook-session"}, "none"))
        for value in (True, "true"):
            self.assert_allow(self.decision("Stop", {"session_id": "hook-session", "stop_hook_active": value}, "none"))
        counter = os.path.join(self.gates, ".stop-blocks.json")
        with open(counter) as handle:
            self.assertEqual(json.load(handle), {gate_id: 1})
        self.cli("waive", "--gate-id", gate_id, "--reason", "owner skipped the advice")
        self.assert_allow(self.decision("Stop", {"session_id": "hook-session"}, "none"))
        # a second gate in the same session starts from its own count, and completing it ends the block
        self.expansion("none", command_name="kimi-decompose")
        second = [g for g in self.session_gates("hook-session") if g["mode"] == "decomposition"][0]["gate_id"]
        self.assert_block(self.decision("Stop", {"session_id": "hook-session"}, "none"), "Gate stop block 1 of 3")
        self.cli("complete", "--gate-id", second, "--result-path", self.result())
        self.assert_allow(self.decision("Stop", {"session_id": "hook-session"}, "none"))

    def test_stop_pending_gate_states(self):
        for state in ("launched", "failed"):
            session = "stop-" + state
            self.decision("UserPromptExpansion", {"session_id": session, "command_name": "kimi-advisor"}, "none")
            gate_id = self.session_gates(session)[0]["gate_id"]
            if state == "launched":
                self.cli("claim", "--gate-id", gate_id, "--host", "none", "--child-id", "c")
            else:
                self.cli("fail", "--gate-id", gate_id, "--error", "x")
            self.assert_block(self.decision("Stop", {"session_id": session}, "none"))
            self.cli("complete", "--gate-id", gate_id, "--result-path", self.result())
            self.assert_allow(self.decision("Stop", {"session_id": session}, "none"))

    def result(self):
        path = os.path.join(self.tmp, "r-%s.md" % threading.get_ident())
        with open(path, "w") as handle:
            handle.write("advice")
        return path

    def test_hooks_launch_nothing(self):
        """The only program any hook runs is agent-mux --json; nothing is launched for any event."""
        calls = []
        mux = os.path.join(self.tmp, "mux-recorder")

        def recorder(command, **kwargs):
            calls.append(command)
            return subprocess.CompletedProcess(command, 0, stdout='{"host":"none"}', stderr="")

        self.expansion("none", command_name="kimi-advisor")
        gate_id = self.session_gates("hook-session")[0]["gate_id"]
        args = SimpleNamespace(gate_dir=self.gates, models_path=None)
        payloads = {
            "UserPromptExpansion": {"session_id": "hook-session", "command_name": "kimi-decompose"},
            "PreToolUse": self.payload(tool_name="Skill", tool_input={"skill": "kimi-advisor"}),
            "PreModelSwitch": {"to_model": "sonnet"},
            "PostModelSwitch": {},
            "PostToolUse": {"session_id": "hook-session", "tool_name": "Agent",
                            "tool_input": {"subagent_type": "kimi-advisor"}, "tool_response": {"agent_id": "a"}},
            "SessionStart": {},
            "PreSkillShellCommand": {},
            "Stop": {"session_id": "hook-session"},
        }
        with mock.patch.dict(os.environ, {"AGENT_MUX": mux}), mock.patch.object(GATE.subprocess, "run", recorder):
            for event, payload in payloads.items():
                GATE.HOOKS[event](payload, args)
        self.assertEqual({tuple(command[:2]) for command in calls}, {(mux, "--json")})
        self.assertNotIn(gate_id, [command for command in calls])
        self.assertEqual(self.read_record(gate_id)["state"], "required")

    def test_hooks_without_a_gate_directory_create_nothing(self):
        for event, payload in (("Stop", {"session_id": "s"}), ("SessionStart", {}),
                               ("PostToolUse", {"session_id": "s", "tool_name": "Agent",
                                                "tool_input": {"subagent_type": "kimi-advisor"},
                                                "tool_response": {"agent_id": "a"}})):
            out = self.decision(event, payload, "none")
            self.assertNotIn("decision", out)
        self.assertFalse(os.path.exists(self.gates))

    def test_hook_events_are_case_tolerant_and_reject_unknown(self):
        self.assert_allow(self.decision("pretooluse", {"tool_name": "Bash"}, "none"))
        code, out, err, raw = run_raw("hook", "NoSuchEvent", stdin="{}")
        self.assertEqual((code, out, raw), (1, None, ""))
        self.assertIn("NoSuchEvent", err)
        self.assert_allow(self.decision("Stop", {}, "none"))
        self.assert_allow(hook("Stop", {}, self.hook_env("none"))[1])
        code, out, _ = run("hook", "Stop", stdin="not json")
        self.assertEqual((code, out), (0, {}))

if __name__ == "__main__":
    unittest.main(verbosity=2)
