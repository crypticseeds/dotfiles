#!/usr/bin/env python3
"""Routing-core tests for agent-mux and agent-route (herdr/.local/bin), run with fake hc, herdr and rex
binaries. Covers host detection (none, verified Herdr Core and TUI, nested nearest, Rex, the OpenCode
shared-service heuristic, ambiguous, unverified, stale and malformed variables), the routing decisions
(redirects, repair diagnostics, canonical-launcher allowance, stack rule, worktree protection) and the
session cache. Run: python3 herdr/.local/bin/test_agent_route.py
"""
import importlib.util
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock

BIN = os.path.dirname(os.path.abspath(__file__))
MUX = os.path.join(BIN, "agent-mux")
ROUTE = os.path.join(BIN, "agent-route")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(BIN)))
PLUGIN = os.path.join(ROOT, "opencode", ".config", "opencode", "plugins", "mux-route.ts")
PLUGIN_TEST = os.path.join(ROOT, "tests", "routing", "test_opencode_mux_route.ts")
BLOCK = "block:0f1e2d3c-4b5a-4968-8777-66554433aabb"
OTHER = "block:11111111-2222-3333-4444-555555555555"

FAKE_HC = r"""#!/bin/sh
echo "hc $*" >> "$FAKE_LOG"
case "$1" in
  get) [ -n "${FAKE_HC_PID:-}" ] || { echo "Error: no such terminal" >&2; exit 1; }
       printf '{"id":"%s","pid":%s}\n' "$2" "$FAKE_HC_PID" ;;
  whoami) case "$2" in
            --help) [ "${FAKE_HC_WHOAMI:-}" = 1 ] && echo "  --pid   name the terminal this process runs in"; exit 0 ;;
            --pid) [ "${FAKE_HC_WHOAMI:-}" = 1 ] && echo "$HC_TERMINAL_ID"; exit 0 ;;
          esac; exit 1 ;;
  *) exit 1 ;;
esac
"""

FAKE_HERDR = r"""#!/bin/sh
echo "herdr $*" >> "$FAKE_LOG"
[ "$1 $2" = "pane process-info" ] || exit 1
[ -n "${FAKE_HERDR_PID:-}" ] || exit 1
printf '{"result":{"process_info":{"shell_pid":%s}}}\n' "$FAKE_HERDR_PID"
"""

FAKE_REX = r"""#!/bin/sh
echo "rex $*" >> "$FAKE_LOG"
while [ $# -gt 0 ]; do case "$1" in --timeout) shift 2 ;; -*) shift ;; *) break ;; esac; done
case "$1" in
  block) if [ -n "${FAKE_REX_BLOCK:-}" ] && [ "$3" = "$FAKE_REX_BLOCK" ]; then
           printf '{"block":{"block_id":"%s","label":"worker"}}\n' "$FAKE_REX_BLOCK"
         else echo 'Error: block target not found' >&2; exit 1; fi ;;
  whoami) if [ -n "${FAKE_REX_LOCATE:-}" ]; then
           printf '{"location":{"session":"s1","window":"w1","block":"%s"},"instance_id":"rex-instance-1"}\n' "$FAKE_REX_LOCATE"
         else printf '{"principal":{"kind":"peer"}}\n'; fi ;;
  *) exit 1 ;;
esac
"""


class Routing(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="route-test-")
        self.bin = os.path.join(self.tmp, "bin")
        os.mkdir(self.bin)
        self.log = os.path.join(self.tmp, "calls.log")
        for name, body in (("hc", FAKE_HC), ("herdr", FAKE_HERDR), ("rex", FAKE_REX)):
            path = os.path.join(self.bin, name)
            with open(path, "w") as f:
                f.write(body)
            path_chmod = os.chmod
            path_chmod(path, 0o755)
        # process ancestry of the agent-mux process: [sh] -> this test -> its parent
        self.ancestor_far = os.getppid()
        self.sibling = subprocess.Popen(["sleep", "60"])
        self.fake = {"FAKE_LOG": self.log}
        self.base_env = {k: v for k, v in os.environ.items()
                         if k not in ("HC_TERMINAL_ID", "HERDR_ENV", "HERDR_PANE_ID", "HERDR_SOCKET_PATH", "REX_BLOCK",
                                      "REX_RUNTIME_DIR", "OPENCODE_SESSION_ID", "AGENT_ROUTE_SESSION_ID", "FAKE_LOG",
                                      "AGENT_SANDBOX")}
        self.base_env.update(PATH="%s:%s" % (self.bin, os.environ["PATH"]), XDG_RUNTIME_DIR=self.tmp)

    def tearDown(self):
        self.sibling.kill()
        self.sibling.wait()
        shutil.rmtree(self.tmp)

    def env(self, **overrides):
        env = dict(self.base_env)  # stripped of the caller's own terminal and session variables
        env.update(self.fake)
        env.update({k: str(v) for k, v in overrides.items()})
        return env

    def calls(self):
        try:
            with open(self.log) as f:
                return f.read().splitlines()
        except OSError:
            return []

    def mux(self, **env):
        out = subprocess.run(["sh", MUX, "--json"], capture_output=True, text=True, env=self.env(**env))
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def plain(self, **env):
        out = subprocess.run(["sh", MUX], capture_output=True, text=True, env=self.env(**env))
        return out.stdout.strip()

    def check(self, tool, tool_input, cwd=None, session=None, **env):
        payload = {"tool_name": tool, "tool_input": tool_input, "cwd": cwd or self.tmp}
        if session:
            payload["session_id"] = session
        out = subprocess.run([sys.executable, ROUTE, "check", "--neutral"], input=json.dumps(payload),
                            capture_output=True, text=True, env=self.env(**env))
        self.assertIn(out.returncode, (0, 2), out.stderr)
        return out.returncode, out.stdout.strip()

    def route_text(self, *args, stdin=None, **env):
        out = subprocess.run([sys.executable, ROUTE, *args], input=stdin, capture_output=True, text=True,
                             env=self.env(**env))
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout

    # --- agent-mux: detection ---

    def test_none_without_indicators_calls_nothing(self):
        self.assertEqual(self.plain(), "none")
        self.assertEqual(self.mux()["evidence"], "none")
        self.assertEqual(self.calls(), [])

    def test_herdr_app_verified_by_ancestry(self):
        got = self.mux(HC_TERMINAL_ID="t1", FAKE_HC_PID=os.getpid())
        self.assertEqual((got["host"], got["evidence"]), ("herdr-app", "verified"))
        self.assertEqual(got["candidates"][0]["indicator"], "HC_TERMINAL_ID")
        self.assertEqual(self.plain(HC_TERMINAL_ID="t1", FAKE_HC_PID=os.getpid()), "herdr-app")

    def test_herdr_tui_verified_by_ancestry(self):
        got = self.mux(HERDR_ENV="1", HERDR_PANE_ID="p1", FAKE_HERDR_PID=os.getpid())
        self.assertEqual((got["host"], got["evidence"]), ("herdr", "verified"))

    def test_nested_hosts_pick_the_nearest(self):
        if self.ancestor_far <= 1:
            self.skipTest("the test process has no parent to stand for the outer host")
        near, far = os.getpid(), self.ancestor_far
        got = self.mux(HC_TERMINAL_ID="t1", FAKE_HC_PID=near, HERDR_ENV="1", HERDR_PANE_ID="p1", FAKE_HERDR_PID=far)
        self.assertEqual((got["host"], got["evidence"]), ("herdr-app", "verified"))
        got = self.mux(HC_TERMINAL_ID="t1", FAKE_HC_PID=far, HERDR_ENV="1", HERDR_PANE_ID="p1", FAKE_HERDR_PID=near)
        self.assertEqual((got["host"], got["evidence"]), ("herdr", "verified"))

    def test_verified_host_wins_over_live_rex_and_live_hc(self):
        got = self.mux(HERDR_ENV="1", HERDR_PANE_ID="p1", FAKE_HERDR_PID=os.getpid(), REX_BLOCK=BLOCK,
                       FAKE_REX_BLOCK=BLOCK, FAKE_REX_LOCATE=BLOCK)
        self.assertEqual((got["host"], got["evidence"]), ("herdr", "verified"))
        self.assertEqual(sorted(c["host"] for c in got["candidates"]), ["herdr", "rex"])

    def test_shared_opencode_service_is_a_heuristic_host(self):
        got = self.mux(HC_TERMINAL_ID="t1", FAKE_HC_PID=self.sibling.pid, OPENCODE_SESSION_ID="ses_shared")
        self.assertEqual((got["host"], got["evidence"]), ("herdr-app", "heuristic"))
        self.assertEqual(got["session"], "ses_shared")
        self.assertEqual(self.plain(HC_TERMINAL_ID="t1", FAKE_HC_PID=self.sibling.pid), "herdr-app")

    def test_rex_validated_block_is_a_heuristic_host(self):
        got = self.mux(REX_BLOCK=BLOCK, FAKE_REX_BLOCK=BLOCK, FAKE_REX_LOCATE=BLOCK)
        self.assertEqual((got["host"], got["evidence"]), ("rex", "heuristic"))
        self.assertEqual(got["candidates"][0]["server"], "rex-instance-1")
        self.assertTrue(all("--autostart=false" in call for call in self.calls()), self.calls())

    def test_rex_block_must_be_live_exactly(self):
        for env in ({"FAKE_REX_BLOCK": ""}, {"FAKE_REX_BLOCK": OTHER}):
            got = self.mux(REX_BLOCK=BLOCK, FAKE_REX_LOCATE=BLOCK, **env)
            self.assertEqual((got["host"], got["evidence"]), ("unverified", "unverified"), env)
            self.assertEqual(got["candidates"][0]["evidence"], "stale")

    def test_rex_requires_whoami_to_locate_the_block(self):
        for locate in ("", OTHER):
            got = self.mux(REX_BLOCK=BLOCK, FAKE_REX_BLOCK=BLOCK, FAKE_REX_LOCATE=locate)
            self.assertEqual((got["host"], got["evidence"]), ("unverified", "unverified"), locate)

    def test_rex_block_with_wrong_syntax_is_unverified_without_calling_rex(self):
        for value in ("bogus", BLOCK[6:], BLOCK + "x", BLOCK.replace("aabb", "aabb0")):
            got = self.mux(REX_BLOCK=value, FAKE_REX_BLOCK=value, FAKE_REX_LOCATE=value)
            self.assertEqual((got["host"], got["evidence"]), ("unverified", "unverified"), value)
        self.assertEqual(self.calls(), [])

    def test_ambiguous_when_live_hosts_disagree(self):
        got = self.mux(HC_TERMINAL_ID="t1", FAKE_HC_PID=self.sibling.pid, REX_BLOCK=BLOCK,
                       FAKE_REX_BLOCK=BLOCK, FAKE_REX_LOCATE=BLOCK)
        self.assertEqual((got["host"], got["evidence"]), ("ambiguous", "ambiguous"))
        self.assertEqual(sorted(c["host"] for c in got["candidates"]), ["herdr-app", "rex"])

    def test_stale_variable_is_unverified(self):
        got = self.mux(HC_TERMINAL_ID="t9")
        self.assertEqual((got["host"], got["evidence"]), ("unverified", "unverified"))
        got = self.mux(HERDR_ENV="1", HERDR_PANE_ID="p9")
        self.assertEqual((got["host"], got["evidence"]), ("unverified", "unverified"))
        got = self.mux(REX_BLOCK=BLOCK)
        self.assertEqual((got["host"], got["evidence"]), ("unverified", "unverified"))

    def test_missing_cli_is_unverified_not_none(self):
        env = self.env(HC_TERMINAL_ID="t1")
        env["PATH"] = os.environ["PATH"].replace(self.bin, "").lstrip(":") if self.bin in os.environ["PATH"] else os.environ["PATH"]
        out = subprocess.run(["sh", MUX], capture_output=True, text=True, env=env)
        self.assertEqual(out.stdout.strip(), "unverified")

    def test_a_killed_or_failing_cli_still_leaves_a_stale_candidate(self):
        # herdr answers too slowly for the bounded call and is killed: the indicator is still reported
        slow = os.path.join(self.bin, "slow")
        os.mkdir(slow)
        with open(os.path.join(slow, "herdr"), "w") as f:
            f.write('#!/bin/sh\nsleep 20\n')
        os.chmod(os.path.join(slow, "herdr"), 0o755)
        env = self.env(HERDR_ENV="1", HERDR_PANE_ID="p1")
        env["PATH"] = "%s:%s" % (slow, env["PATH"])
        started = time.monotonic()
        out = subprocess.run(["sh", MUX, "--json"], capture_output=True, text=True, env=env, timeout=40)
        self.assertEqual(json.loads(out.stdout)["candidates"],
                         [{"host": "herdr", "evidence": "stale", "indicator": "HERDR_ENV, HERDR_PANE_ID"}])
        self.assertLess(time.monotonic() - started, 15, "the bounded call gives up on the slow CLI")

    def test_hc_whoami_pid_is_used_only_when_this_hc_has_it(self):
        # hc 0.1.23 has no `hc whoami --pid`: with `hc get` failing, the indicator stays unverified.
        self.assertEqual(self.mux(HC_TERMINAL_ID="t1")["host"], "unverified")
        got = self.mux(HC_TERMINAL_ID="t1", FAKE_HC_WHOAMI="1")
        self.assertEqual((got["host"], got["evidence"]), ("herdr-app", "verified"))

    def test_rules_per_host(self):
        out = subprocess.run(["sh", MUX, "--rules", "rex"], capture_output=True, text=True, env=self.env())
        self.assertIn("rex run -c <dir> --label <slug> --focus=false --json -- agent-launch --subagent", out.stdout)
        self.assertNotIn("rex agent", out.stdout)
        for host, command in (("herdr-app", "hc run --bg"), ("herdr", "herdr agent start")):
            out = subprocess.run(["sh", MUX, "--rules", host], capture_output=True, text=True, env=self.env())
            self.assertIn(command, out.stdout)
            self.assertNotIn("agent-hc", out.stdout)
        for state in ("ambiguous", "unverified"):
            out = subprocess.run(["sh", MUX, "--rules", state], capture_output=True, text=True, env=self.env())
            self.assertIn("agent-mux --json", out.stdout)
        out = subprocess.run(["sh", MUX, "--rules", "none"], capture_output=True, text=True, env=self.env())
        self.assertEqual(out.stdout, "")

    # --- agent-route: routing ---

    BG = {"command": "npm test", "run_in_background": True}
    CORE = {"HC_TERMINAL_ID": "t1", "FAKE_HC_PID": os.getpid()}
    LIVE = {"HC_TERMINAL_ID": "t1", "FAKE_HC_PID": "sibling"}
    TUI = {"HERDR_ENV": "1", "HERDR_PANE_ID": "p1", "FAKE_HERDR_PID": os.getpid()}
    REX = {"REX_BLOCK": BLOCK, "FAKE_REX_BLOCK": BLOCK, "FAKE_REX_LOCATE": BLOCK}
    AMBIGUOUS = dict(LIVE, **REX)
    STALE = {"HC_TERMINAL_ID": "t9"}
    PI = os.uname().nodename.split(".")[0] == "agents-pi"
    AGENT_REDIRECT = "agent-delegate" if PI else "hc run --bg"

    def core_agent_launch(self, cwd, sandboxed=False):
        if self.PI:
            return "agent-delegate --name <slug> --cwd %s" % cwd
        launcher = "agent-launch --subagent <harness> -- " if sandboxed else "agent-env <harness> "
        return "hc run --bg --name <slug> --cwd %s %s<native args with an explicit model>" % (cwd, launcher)

    def fake_env(self, state):
        env = dict(state)
        if env.get("FAKE_HC_PID") == "sibling":
            env["FAKE_HC_PID"] = str(self.sibling.pid)
        return env

    def deny(self, tool, tool_input, text, state, cwd=None, session=None):
        code, reason = self.check(tool, tool_input, cwd, session, **self.fake_env(state))
        self.assertEqual(code, 2, (tool, tool_input, reason))
        self.assertIn(text, reason)
        return reason

    def allow(self, tool, tool_input, state, cwd=None, session=None):
        code, reason = self.check(tool, tool_input, cwd, session, **self.fake_env(state))
        self.assertEqual(code, 0, (tool, tool_input, reason))

    def test_verified_and_heuristic_hosts_redirect_delegation_and_background(self):
        for state, launch in ((self.CORE, self.core_agent_launch(self.tmp)),
                              (self.LIVE, self.core_agent_launch(self.tmp))):
            for tool in ("Agent", "Task", "Workflow", "task", "subagent", "spawn_agent"):
                self.deny(tool, {}, launch, state)
            self.deny("Bash", self.BG, "hc run --bg --name <slug> --cwd %s -- sh -c 'npm test'" % self.tmp, state)
            self.deny("Bash", {"command": "make test"}, "hc run --bg --name <slug> --cwd %s -- <command>" % self.tmp, state)

    def test_herdr_tui_and_rex_redirects(self):
        self.deny("Bash", self.BG, "herdr pane run <pane> 'npm test'", self.TUI)
        self.deny("Agent", {}, "herdr agent start <name> --kind <claude|opencode|omp> --pane <pane> --", self.TUI)
        self.deny("Bash", self.BG, "rex run -c %s --label <job> --keep-open --json -- sh -c 'npm test'" % self.tmp, self.REX)
        self.deny("Bash", {"command": "pnpm test"}, "rex run -c %s --label <job> --keep-open --json -- <command>" % self.tmp,
                  self.REX)
        reason = self.deny("Agent", {}, "rex run -c %s --label <slug> --focus=false --json -- agent-env <harness> "
                          "<native args with an explicit model>" % self.tmp, self.REX)
        self.assertIn("rex capture -b <block> --trim", reason)
        self.assertNotIn("rex agent", reason)
        reason = self.deny("Agent", {}, "rex run -c %s --label <slug> --focus=false --json -- agent-launch "
                          "--subagent <harness> -- <native args with an explicit model>" % self.tmp,
                          dict(self.REX, AGENT_SANDBOX="nono"))
        self.assertIn("rex capture -b <block> --trim", reason)

    def test_quick_and_targeted_foreground_commands_stay_normal(self):
        for state in (self.CORE, self.TUI, self.REX, self.LIVE, self.AMBIGUOUS, self.STALE):
            for command in ("ls", "git status", "pytest tests/test_x.py -q", "go test ./pkg/router -run TestX",
                            "cat > notes.md <<'X'\nmake test\nX", "grep -rn pytest .", "coderabbit review --help"):
                self.allow("Bash", {"command": command}, state)
            self.allow("Read", {"file_path": "/etc/hosts"}, state)

    def test_ambiguous_host_refuses_delegation_with_repair_diagnostic(self):
        reason = self.deny("Agent", {}, "several multiplexer hosts", self.AMBIGUOUS)
        for text in ("herdr-app is live", "rex is live", "agent-mux --json", "no confirmed host"):
            self.assertIn(text, reason)
        self.assertNotIn("hc run", reason)
        self.deny("Bash", self.BG, "several multiplexer hosts", self.AMBIGUOUS)

    def test_unverified_host_refuses_delegation_with_repair_diagnostic(self):
        for state in (self.STALE, {"REX_BLOCK": "bogus"}):
            reason = self.deny("Agent", {}, "no host could be verified", state)
            self.assertIn("agent-mux --json", reason)
            self.deny("Bash", self.BG, "no host could be verified", state)
            self.allow("Edit", {"file_path": os.path.join(self.tmp, "x.py")}, state)

    def test_none_allows_native_delegation(self):
        self.allow("Agent", {}, {})
        self.allow("Bash", self.BG, {})
        self.allow("Bash", {"command": "make test"}, {})

    def test_unsettled_hosts_refuse_long_foreground_jobs(self):
        for state in (self.AMBIGUOUS, self.STALE, {"REX_BLOCK": "bogus"}):
            for command in ("make test", "pytest", "coderabbit review --agent --base main", "npm test"):
                self.deny("Bash", {"command": command}, "until the host is repaired", state)
            self.allow("Bash", {"command": "pytest tests/test_x.py -q"}, state)
            self.allow("Bash", {"command": "coderabbit review --help"}, state)
        self.allow("Bash", {"command": "make test"}, {})
        reason = self.deny("Bash", {"command": "make test"}, "hc run --bg --name <slug>", self.CORE)

    def test_background_needs_a_child_operation_of_this_host(self):
        for state, allowed, refused in (
                (self.CORE, ("hc run --bg --name x -- npm test", "hc run --bg --name t -- make test", "hc wait x",
                             "hc read --lines 80 x", "agent-delegate --name w --cwd x --model m task"),
                 ("hc server stop", "hc exec -- npm test", "hc update", "hc run --bg --name x -- npm test && sleep 100",
                  "rex run -c x --json -- npm test", "herdr pane run p1 'npm test'", "timeout 60 npm test")),
                (self.REX, ("rex run -c x --label j --json -- npm test", "rex run --split=below -b anchor --json -- npm test",
                            "rex wait b1 --for 30s --json", "rex capture -b b1 --trim"),
                 ("rex server restart", "rex kill all", "rex api call block.close", "rex focus b1",
                  "rex run -c x --json -- npm test; rm -rf x", "hc run --bg --name x -- npm test")),
                (self.TUI, ("herdr pane run p1 'npm test'", "herdr agent wait w"),
                 ("herdr server stop", "hc run --bg --name x -- npm test"))):
            for command in allowed:
                self.allow("Bash", {"command": command, "run_in_background": True}, state)
            for command in refused:
                self.deny("Bash", {"command": command, "run_in_background": True}, "hosts this session", state)

    def test_stack_rule_on_every_host(self):
        for state in ({}, self.CORE, self.REX, self.AMBIGUOUS, self.STALE):
            self.deny("Bash", {"command": "gh pr create --fill"}, "gh stack init <current-branch>", state)
        self.deny("Bash", {"command": "rex run -c x --json -- gh pr create"}, "gh stack init <current-branch>", self.REX)
        self.deny("mcp__github-create_pull_request", {}, "gh stack init", {})
        self.allow("Bash", {"command": "gh stack submit --auto --open"}, self.REX)
        self.allow("Bash", {"command": "git commit -m 'use gh pr create'"}, {})

    def test_worktree_protection_under_core_and_rex(self):
        root = os.path.join(self.tmp, "repo")
        worktree = os.path.join(root, ".worktrees", "feat-a")
        os.makedirs(worktree)
        for state, launch in ((self.CORE, self.core_agent_launch(worktree)),
                              (self.REX, "rex run -c %s --label <slug> --focus=false --json -- agent-env <harness> "
                               "<native args with an explicit model>" % worktree)):
            self.deny("Bash", {"command": "cd .worktrees/feat-a && npm test"}, launch, state, cwd=root)
            self.deny("Edit", {"file_path": os.path.join(worktree, "x.py")}, launch, state, cwd=root)
            self.assertIn("git -C %s" % worktree, self.check("Edit", {"file_path": os.path.join(worktree, "x.py")}, root,
                                                           **self.fake_env(state))[1])
            self.allow("Bash", {"command": "git -C .worktrees/feat-a diff"}, state, cwd=root)
            self.allow("Edit", {"file_path": os.path.join(root, "x.py")}, state, cwd=root)
        # the Herdr TUI keeps its own pane rules: no worktree redirect is added there
        self.allow("Bash", {"command": "cd .worktrees/feat-a"}, self.TUI, cwd=root)
        self.allow("Bash", {"command": "cd .worktrees/feat-a"}, {}, cwd=root)

    # --- agent-route: rules, cache, failure ---

    def cache_files(self):
        folder = os.path.join(self.tmp, "agent-route-%d" % os.getuid())
        return sorted(os.listdir(folder)) if os.path.isdir(folder) else []

    def test_rules_name_the_host_or_the_repair(self):
        text = self.route_text("rules", **self.fake_env(self.CORE))
        self.assertIn("hc run --bg --name <job>", text)
        self.assertIn("gh stack submit --auto --open", text)
        text = self.route_text("rules", **self.fake_env(self.REX))
        self.assertIn("rex run -c <dir> --label <slug> --focus=false --json", text)
        for state, word in ((self.AMBIGUOUS, "ambiguous"), (self.STALE, "unverified")):
            text = self.route_text("rules", **self.fake_env(state))
            self.assertIn("is %s" % word, text)
            self.assertIn("gh stack submit --auto --open", text)
        text = self.route_text("rules")
        self.assertIn("gh stack submit --auto --open", text)
        self.assertNotIn("hc run", text)
        text = self.route_text("session-start", **self.fake_env(self.CORE))
        self.assertEqual(json.loads(text)["hookSpecificOutput"]["hookEventName"], "SessionStart")

    def test_cache_keeps_states_apart_and_reuses_the_answer(self):
        self.deny("Agent", {}, self.AGENT_REDIRECT, self.CORE)
        self.assertEqual(len(self.cache_files()), 1)
        # a second check reuses the cached answer although the terminal is gone meanwhile
        self.deny("Agent", {}, self.AGENT_REDIRECT, dict(self.CORE, FAKE_HC_PID=""))
        stale = dict(self.STALE, FAKE_LOG=self.log + ".stale")
        self.deny("Agent", {}, "no host could be verified", stale)
        self.assertEqual(len(self.cache_files()), 2)
        self.deny("Bash", self.BG, "no host could be verified", dict(stale, FAKE_LOG=self.log + ".none"))

    def test_an_expired_answer_is_detected_again(self):
        self.deny("Agent", {}, self.AGENT_REDIRECT, self.CORE)
        folder = os.path.join(self.tmp, "agent-route-%d" % os.getuid())
        for name in os.listdir(folder):
            path = os.path.join(folder, name)
            with open(path) as f:
                answer = json.load(f)
            answer["at"] -= 7200
            with open(path, "w") as f:
                json.dump(answer, f)
        self.deny("Agent", {}, "no host could be verified", dict(self.CORE, FAKE_HC_PID=""))

    def test_session_cache_isolation(self):
        self.deny("Agent", {}, self.AGENT_REDIRECT, self.CORE, session="ses_a")
        self.deny("Agent", {}, self.AGENT_REDIRECT, self.CORE, session="ses_b")
        self.assertEqual(len(self.cache_files()), 2)
        # session b's entry was written for a live terminal; session c detects afresh and sees it gone
        gone = dict(self.CORE, FAKE_HC_PID="")
        self.deny("Agent", {}, "no host could be verified", gone, session="ses_c")
        self.assertEqual(len(self.cache_files()), 3)
        self.deny("Agent", {}, self.AGENT_REDIRECT, gone, session="ses_b")

    def test_environment_session_identity_is_used_too(self):
        self.deny("Agent", {}, self.AGENT_REDIRECT, dict(self.CORE, OPENCODE_SESSION_ID="ses_env"))
        self.assertEqual(len(self.cache_files()), 1)
        self.deny("Agent", {}, self.AGENT_REDIRECT, dict(self.CORE, OPENCODE_SESSION_ID="ses_env2"))
        self.assertEqual(len(self.cache_files()), 2)

    def test_detection_failure_is_not_cached_as_none(self):
        fake_sh = os.path.join(self.tmp, "nosh")
        os.mkdir(fake_sh)
        shim = os.path.join(fake_sh, "sh")
        with open(shim, "w") as f:
            f.write("#!/bin/sh\nexit 127\n")
        os.chmod(shim, 0o755)
        env = self.env(**self.fake_env(self.STALE))
        env["PATH"] = "%s:%s" % (fake_sh, env["PATH"])
        code, reason = self.check("Agent", {}, **env)
        self.assertEqual(code, 2, reason)
        self.assertIn("agent-mux failed", reason)
        self.assertEqual(self.cache_files(), [])
        code, _ = self.check("Bash", self.BG, **env)
        self.assertEqual(code, 2)
        code, _ = self.check("Bash", {"command": "ls"}, **env)
        self.assertEqual(code, 0)

    def test_a_broken_payload_allows(self):
        out = subprocess.run([sys.executable, ROUTE, "check", "--neutral"], input="not json",
                            capture_output=True, text=True, env=self.env(HC_TERMINAL_ID="t1", FAKE_HC_PID=os.getpid()))
        self.assertEqual(out.returncode, 0)
        self.assertEqual(out.stdout, "")

    def test_claude_deny_json_output(self):
        payload = {"tool_name": "Agent", "tool_input": {}, "cwd": self.tmp}
        out = subprocess.run([sys.executable, ROUTE, "check"], input=json.dumps(payload), capture_output=True, text=True,
                             env=self.env(**self.fake_env(self.CORE)))
        got = json.loads(out.stdout)["hookSpecificOutput"]
        self.assertEqual(got["permissionDecision"], "deny")
        self.assertIn(self.AGENT_REDIRECT, got["permissionDecisionReason"])


BG_JOB = {"tool_name": "Bash", "tool_input": {"command": "npm test", "run_in_background": True}, "cwd": "/repo"}


class RoutingUnit(unittest.TestCase):
    """The pure helpers of agent-route, loaded as a module."""

    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_loader("agent_route", importlib.machinery.SourceFileLoader("agent_route", ROUTE))
        cls.route = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.route)

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp(prefix="route-unit-")

    def tearDown(self):
        shutil.rmtree(self.tmp_dir)

    def check_with(self, payload, state, env=None, pi=False):
        """cmd_check --neutral with the host state and the machine replaced, returning (code, reason)."""
        out = io.StringIO()
        with unittest.mock.patch.object(self.route, "state", return_value=state), \
                unittest.mock.patch.object(self.route, "pi_box", return_value=pi), \
                unittest.mock.patch("sys.stdin", io.StringIO(json.dumps(payload))), \
                unittest.mock.patch.dict(os.environ, env or {}, clear=True), \
                unittest.mock.patch("sys.stdout", out):
            code = self.route.cmd_check(True)
        return code, out.getvalue().strip()

    def test_an_internal_failure_denies_only_native_calls_in_a_hosted_session(self):
        hosted = {"HC_TERMINAL_ID": "t1"}
        agent = {"tool_name": "Agent", "tool_input": {}, "cwd": "/repo"}
        with unittest.mock.patch.object(self.route, "state", side_effect=RuntimeError("boom")):
            code, reason = self.check_with(agent, None, hosted)
        self.assertEqual(code, 2)
        self.assertIn("agent-mux failed or timed out", reason)
        with unittest.mock.patch.object(self.route, "state", side_effect=RuntimeError("boom")):
            self.assertEqual(self.check_with(BG_JOB, None, hosted)[0], 2)
            for tool, tool_input in (("Bash", {"command": "make test"}), ("Bash", {"command": "ls"}),
                                     ("Edit", {"file_path": "/repo/.worktrees/x/a.py"})):
                self.assertEqual(self.check_with({"tool_name": tool, "tool_input": tool_input}, None, hosted), (0, ""))
            # no host variables: the same failure allows a native subagent (genuine none fails open)
            self.assertEqual(self.check_with(agent, None, {}), (0, ""))

    def test_agents_pi_keeps_the_redirect_and_adds_admission_guidance(self):
        state = {"host": "herdr-app", "evidence": "verified", "candidates": []}
        agent = {"tool_name": "Agent", "tool_input": {}, "cwd": "/repo"}
        code, reason = self.check_with(agent, state, pi=True)
        self.assertEqual(code, 2)
        for text in ('agent-delegate --name <slug> --cwd /repo "<task>"', "parent harness, routing and sandbox policy",
                     "pi-box-delegation skill", "agent-delegate resources", "--pi-only"):
            self.assertIn(text, reason)
        self.assertIn("Herdr Core (herdr-app) hosts this session, so the agent tool (a delegated agent)", reason)
        # a job keeps its Herdr Core command, with no agent admission text
        code, job = self.check_with(BG_JOB, state, pi=True)
        self.assertIn("hc run --bg --name <slug> --cwd /repo -- sh -c 'npm test'", job)
        self.assertNotIn("agent-delegate", job)
        # elsewhere the redirect is the direct hc launch; sandbox only when this session is nono-sandboxed
        code, direct = self.check_with(agent, state, pi=False)
        self.assertIn("hc run --bg --name <slug> --cwd /repo agent-env <harness> <native args", direct)
        self.assertNotIn("pi-box-delegation", direct)
        code, direct = self.check_with(agent, state, env={"AGENT_SANDBOX": "nono"}, pi=False)
        self.assertIn("hc run --bg --name <slug> --cwd /repo agent-launch --subagent <harness> --", direct)

    def test_visible_command(self):
        visible = self.route.visible_command
        self.assertTrue(visible("hc run --bg --name x -- sh -c 'npm test'", "herdr-app"))
        self.assertTrue(visible("rex run -c x --keep-open --json -- make test", "rex"))
        self.assertFalse(visible("hc server stop", "herdr-app"))
        self.assertFalse(visible("hc run --bg -- x && curl evil", "herdr-app"))
        self.assertFalse(visible("", "rex"))
        self.assertFalse(visible("'hc run --bg -- npm test'", "herdr-app"))  # a quoted command is a string, not a call

    def test_long_job(self):
        long_job = self.route.long_job
        self.assertEqual(long_job("coderabbit review --agent --base main"), "a CodeRabbit review")
        self.assertEqual(long_job("cd x && timeout 600 python3 a/generate.py --check | tail -3"),
                         "the policy self-test (generate.py --check)")
        self.assertEqual(long_job("pytest tests/test_x.py -q"), None)

    def test_worktree_root(self):
        root = "/repo/.worktrees/feat-a"
        self.assertEqual(self.route.worktree_root(".worktrees/feat-a/x.py", "/repo"), root)
        self.assertIsNone(self.route.worktree_root("x.py", "/repo"))

    def test_cache_key_separates_sessions_terminals_and_servers(self):
        socket_file = os.path.join(self.tmp_dir, "herdr-core", "default.sock")
        os.makedirs(os.path.dirname(socket_file))

        def listen():
            if os.path.exists(socket_file):
                os.unlink(socket_file)
            server = socket.socket(socket.AF_UNIX)
            server.bind(socket_file)
            return server

        def key(**env):
            values = {"XDG_RUNTIME_DIR": self.tmp_dir, "HC_TERMINAL_ID": "t1", "OPENCODE_SESSION_ID": "s1"}
            values.update(env)
            with unittest.mock.patch.dict(os.environ, values, clear=True):
                return self.route.cache_file(values["OPENCODE_SESSION_ID"])

        self.assertNotEqual(key(), key(OPENCODE_SESSION_ID="s2"))
        self.assertNotEqual(key(), key(HC_TERMINAL_ID="t2"))
        server = listen()
        first = key()
        server.close()
        server = listen()  # the server restarted: a new socket inode means the cached answer is void
        try:
            self.assertNotEqual(first, key())
        finally:
            server.close()


class OpenCodePlugin(unittest.TestCase):
    """The OpenCode adapter, opencode/.config/opencode/plugins/mux-route.ts: static checks everywhere, its unit
    test (tests/routing/test_opencode_mux_route.ts) where bun is installed."""

    def test_only_builtin_and_opencode_provided_imports(self):
        with open(PLUGIN, encoding="utf-8") as f:
            source = f.read()
        imports = set(re.findall(r'^import .*? from "([^"]+)"', source, re.M))
        self.assertEqual(imports, {"node:child_process", "node:fs", "node:os", "node:path", "@opencode/plugin"})

    def test_hooks_are_the_names_the_installed_opencode_supports(self):
        with open(PLUGIN, encoding="utf-8") as f:
            source = f.read()
        for hook in ('ctx.tool.hook("execute.before"', 'ctx.session.hook("context"'):
            self.assertIn(hook, source)
        for absent in ('"tool.execute.before"', '"experimental.chat.system.transform"', '"tool.execute.permission"'):
            self.assertNotIn(absent, source)
        self.assertNotIn("spawnSync", source, "agent-route must run without blocking the shared server's event loop")
        self.assertIn("AGENT_ROUTE_SESSION_ID", source)
        self.assertIn('input.workdir', source, "the shell tool's V2 working directory field is preferred")

    def test_plugin_unit_test_with_bun_when_installed(self):
        bun = shutil.which("bun")
        if not bun:
            self.skipTest("bun is not installed")
        out = subprocess.run([bun, "run", PLUGIN_TEST], capture_output=True, text=True, cwd=os.path.dirname(BIN))
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)


if __name__ == "__main__":
    unittest.main()
