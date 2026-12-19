"""离线运行 python3 -B -m unittest discover -s tests。只替换外部进程。"""
import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/council/scripts"))
import council as c


class CouncilTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.config = self.root / "test-config"
        env = patch.dict(os.environ, HOME=str(self.root), CLAUDE_CONFIG_DIR=str(self.config))
        env.start()
        self.addCleanup(env.stop)
        self.run_dir = self.root / "hub"
        self.work = self.root / "materials"
        self.work.mkdir()
        self.pf = self.root / "question.md"
        self.pf.write_text("那明天呢？\n规则原文：普通券每天一次，新客券整个活动只能领一次。")
        self.packet = dict(scope_id="demo", project_name="活动复核", project_root=str(self.work),
                           target_root="仅活动规则", material_revision="1", title="测试｜活动",
                           message=self.pf.read_text())
        self.script = self.root / "input.json"
        self.calls = []
        self.cid = "11111111-2222-4444-8888-999999999999"
        self.agy_responses = []
        self.claude_responses = []
        self.claude_failure = False
        self.claude_user = "demo@example.invalid"
        self.auth_method = "claude.ai"
        self.wrong_id = False
        self.codex_failure = False
        self.old_mask = os.umask(0o077)
        self.addCleanup(os.umask, self.old_mask)
        bins = patch.object(c, "find_bin", side_effect=lambda s: s)
        runner = patch.object(c, "run_proc", side_effect=self.fake)
        bins.start()
        runner.start()
        self.addCleanup(bins.stop)
        self.addCleanup(runner.stop)

    def fake(self, cmd, cwd, stdin_text, timeout, *, claude=False):
        if cmd[:3] == ["claude", "auth", "status"]:
            auth = dict(loggedIn=True, authMethod=self.auth_method, subscriptionType="pro",
                        email=self.claude_user)
            return dict(rc=0, stdout=json.dumps(auth), stderr="", timed_out=False, elapsed=0.1)
        self.calls.append((cmd, cwd, stdin_text))
        result = dict(rc=0, stdout="", stderr="", timed_out=False, elapsed=0.4)
        actual = "aaaaaaaa-2222-4444-8888-999999999999" if self.wrong_id else self.cid
        if cmd[0] == "agy":
            if self.agy_responses:
                result.update(self.agy_responses.pop(0))
            else:
                result["stdout"] = "乙方答复，讨论 quota reached 与登录限制。"
                Path(cmd[cmd.index("--log-file")+1]).write_text("Sending user message to conversation " + actual)
        elif cmd[0] == "codex":
            if self.codex_failure:
                result.update(rc=1, stderr="not logged in")
            else:
                result["stdout"] = json.dumps(dict(type="thread.started", thread_id=actual))
                Path(cmd[cmd.index("-o")+1]).write_text("甲方答复")
        elif cmd[0] == "claude":
            assert claude and cmd[cmd.index("--tools")+1] == "" and "--strict-mcp-config" in cmd
            flag = "--resume" if "--resume" in cmd else "--session-id"
            sid = actual if self.wrong_id else cmd[cmd.index(flag)+1]
            if self.claude_responses:
                result.update(self.claude_responses.pop(0))
                return result
            result["stdout"] = json.dumps(dict(is_error=self.claude_failure, subtype="success",
                                              session_id=sid, result="丙方答复"))
        else:
            raise AssertionError(cmd)
        return result

    def cli(self, action, *args, rc=0, packet=False):
        argv = [action, "--run", str(self.run_dir)] + list(args)
        if action in ("ask", "reply"):
            if packet:
                self.script.write_text(json.dumps(self.packet, ensure_ascii=False))
                argv += ["--packet", str(self.script)]
            else:
                argv += ["--prompt-file", str(self.pf)]
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = c.main(argv)
        self.output = stdout.getvalue() + stderr.getvalue()
        self.assertEqual(code, rc, stdout.getvalue() + stderr.getvalue())
        if action != "bundle" and rc in (0, 1, 3):
            return json.loads(stdout.getvalue())
        return stdout.getvalue()

    def record(self, n, seat):
        return json.loads((self.run_dir / "state.json").read_text())["rounds"][str(n)]["seats"][seat]

    def timeout_claude(self, *, number=1, packet=False, others=False, **response):
        failure = dict(timed_out=True, rc=-15)
        failure.update(response)
        self.claude_responses.append(failure)
        extra = ["--only", "agy,claude", "--manual", "codex"] if others else ["--only", "claude"]
        self.cli("ask" if number == 1 else "reply", *extra, packet=packet, rc=3 if others else 1)
        cmd, cwd, prompt = next(call for call in reversed(self.calls) if call[0][0] == "claude")
        self.sid = cmd[cmd.index("--session-id" if number == 1 else "--resume") + 1]
        self.assertEqual(self.record(number, "claude")["session_id"], self.sid)
        self.transcript = self.config / "projects" / "test-project" / (self.sid + ".jsonl")
        self.transcript.parent.mkdir(parents=True, exist_ok=True)
        self.user_event = dict(type="user", sessionId=self.sid, cwd=cwd,
                               message=dict(role="user", content=prompt))
        self.history(self.user_event)

    def history(self, *events):
        self.transcript.write_text("".join(json.dumps(e) + "\n" for e in events))

    def claude_request_events(self):
        # Claude Code 2.1.353 纯文本请求的事件顺序，内容全部合成。
        kinds = ("attachment", "data-flow-records", "atis-latch", "api-request-shape",
                 "api-request-blob", "api-request", "last-prompt", "custom-title",
                 "agent-name", "session-owner", "api-request-route", "api-request-route")
        events = [dict(type=kind, sessionId=self.sid) for kind in kinds]
        events.append(dict(self.user_event, isMeta=True, message=dict(role="user", content="测试元信息")))
        return events

    def dns_error(self):
        return dict(type="system", subtype="api_error", sessionId=self.sid,
                    error=dict(message="Connection error.", connection=dict(code="ENOTFOUND")))

    def full_dns_error(self):
        # Claude Code 2.1.353 的完整诊断字段，合成会话。
        connection = dict(code="ENOTFOUND", message="getaddrinfo ENOTFOUND api.anthropic.com",
                          isSSLError=False)
        error = dict(message="Connection error.", connection=connection, isNetworkDown=True,
                     formatted="Can't reach the API server — check your internet or DNS (ENOTFOUND)",
                     rateLimits=None, noResponse=None)
        return dict(self.dns_error(), level="error", retryAttempt=1, maxRetries=10, error=error)

    def test_full_dns_retries_recover_original_session_only_once(self):
        self.timeout_claude()
        events = self.claude_request_events()
        for attempt in range(1, 4):
            events.extend([dict(type="api-request", sessionId=self.sid),
                           dict(self.full_dns_error(), retryAttempt=attempt)])
        self.history(self.user_event, *events)
        self.cli("recover-timeout")
        self.cli("recover-timeout", rc=2)
        self.assertEqual(len(self.calls), 2)
        cmd = self.calls[-1][0]
        self.assertEqual(cmd[cmd.index("--resume") + 1], self.sid)
        self.assertTrue(self.record(1, "claude")["resumed"])

    def test_dns_optional_diagnostics_and_empty_limits(self):
        self.timeout_claude()
        dns = self.full_dns_error()
        error = dict(dns["error"], rateLimits={}, noResponse="", formatted="DNS lookup failed (ENOTFOUND)",
                     connection=dict(code="ENOTFOUND", message="getaddrinfo ENOTFOUND api.example.invalid"))
        self.history(self.user_event, dict(dns, error=error))
        self.cli("recover-timeout")
        self.assertEqual(len(self.calls), 2)

    def test_full_dns_does_not_mask_other_failures(self):
        self.timeout_claude()
        dns = self.full_dns_error()
        error = dns["error"]
        connection = error["connection"]
        for change in (
            dict(rateLimits={"remaining": 0}), dict(noResponse={"reason": "timeout"}),
            dict(statusCode=503), dict(cause={"code": "ECONNRESET"}),
            dict(message="Wrong account"),
            dict(message="Connection error. Billing required"),
            dict(formatted=error["formatted"] + " QUOTA exceeded"),
            dict(formatted="Authentication required (ENOTFOUND)"),
            dict(formatted=error["formatted"] + " HTTP 403"),
            dict(connection=dict(connection, message=connection["message"] + " authentication failed")),
            dict(connection=dict(connection, isSSLError=True)),
            dict(connection=dict(connection, status=401)),
            dict(connection=dict(connection, code="ETIMEDOUT")),
            dict(connection=dict(connection, message="getaddrinfo EAI_AGAIN api.anthropic.com")),
            dict(connection=None),
        ):
            with self.subTest(change=change):
                mixed = dict(dns, error=dict(error, **change))
                self.history(self.user_event, dns, mixed, dict(type="api-request"), dns)
                self.cli("recover-timeout", rc=2)
                self.assertEqual(len(self.calls), 1)
                self.assertEqual(self.record(1, "claude")["attempts"], 1)

    def test_metadata_without_dns_neither_replaces_nor_proves_the_request(self):
        self.timeout_claude()
        events = self.claude_request_events()
        self.history(dict(self.user_event, isMeta=True), *events)
        self.cli("recover-timeout", rc=2)
        self.assertEqual(len(self.calls), 1)
        self.history(self.user_event, *events)
        self.cli("recover-timeout")
        self.assertEqual(len(self.calls), 2)

    def test_recover_claude_cli_metadata_and_repeated_dns_failure_once(self):
        self.timeout_claude(packet=True)
        events = self.claude_request_events()
        self.history(self.user_event, *events, self.dns_error(), *events, self.dns_error())
        self.assertEqual(len(self.calls), 1)
        self.cli("recover-timeout")
        self.cli("recover-timeout", rc=2)
        self.assertEqual(len(self.calls), 2)
        cmd, _, message = self.calls[-1]
        self.assertEqual(cmd[cmd.index("--resume") + 1], self.sid)
        self.assertIn("继续", message)
        self.assertLess(len(message), 100)
        self.assertNotIn(self.packet["message"], message)
        self.assertNotIn("测试元信息", message)
        self.assertTrue(self.record(1, "claude")["resumed"])

    def test_dns_and_metadata_never_clear_other_activity_or_mixed_errors(self):
        self.timeout_claude()
        dns = self.dns_error()
        events = self.claude_request_events()
        for extra in (
            dict(self.user_event, message=dict(role="user", content="追加问题")),
            self.user_event,
            dict(self.user_event, isMeta="true", message=dict(content="追加问题")),
            dict(type="assistant", message=dict(content=[])),
            dict(type="assistant", isMeta=True, message=dict(content="已答复")),
            dict(type="unknown-activity"), dict(type="system", subtype="unknown", error=dns["error"]),
            dict(type="api-request", error="Payment required"),
            dict(events[-1], isApiErrorMessage=True), dict(dns, is_error=True),
            dict(dns, error=dict(message="Authentication required")),
            dict(dns, error=dict(dns["error"], message="Connection error. Quota exceeded")),
            dict(dns, error=dict(dns["error"], status=402)),
            dict(dns, error=dict(dns["error"], connection=dict(code="ECONNRESET"))),
            dict(dns, status=429), dict(dns, details=dict(message="Payment required")),
        ):
            with self.subTest(extra=extra):
                self.history(self.user_event, *events, dns, extra, *events, dns)
                self.cli("recover-timeout", rc=2)
                self.assertEqual(len(self.calls), 1)
                self.assertEqual(self.record(1, "claude")["attempts"], 1)

    def test_recover_first_round_and_continue_same_thread(self):
        self.timeout_claude(others=True)
        rdir = self.run_dir / "round1"
        (rdir / "codex_seat.md").write_text("主持人初判")
        self.cli("bundle", rc=3)
        mapping = (self.run_dir / "mapping.json").read_text()
        agy = self.record(1, "agy")
        result = self.cli("recover-timeout", "--timeout", "42")
        self.assertEqual(result["round"], 1)
        self.assertEqual(result["succeeded"], ["claude"])
        self.assertEqual(len(self.calls), 3)
        cmd, cwd, message = self.calls[-1]
        self.assertEqual(cwd, self.user_event["cwd"])
        self.assertEqual(cmd[cmd.index("--resume")+1], self.sid)
        self.assertNotIn("--session-id", cmd)
        self.assertIn("--safe-mode", cmd)
        self.assertEqual(cmd[cmd.index("--permission-mode")+1], "plan")
        self.assertIn("继续", message)
        self.assertNotIn("普通券", str(cmd) + message)
        self.assertLess(len(message), 100)
        self.assertEqual(c.run_proc.call_args.args[3], 42)
        self.assertEqual(agy, self.record(1, "agy"))
        rec = self.record(1, "claude")
        self.assertEqual(rec["attempts"], 2)
        self.assertEqual([a["status"] for a in rec["attempt_log"]], ["timeout", "ok"])
        self.assertTrue(rec["resumed"])
        self.assertEqual(rec["thread_id"], self.sid)
        self.assertIsNone(rec["error"])
        self.assertEqual((rdir / "claude_reply.md").read_text(), "丙方答复")
        state = json.loads((self.run_dir / "state.json").read_text())
        self.assertEqual(list(state["rounds"]), ["1"])
        self.assertEqual(state["seats"]["claude"]["thread_id"], self.sid)
        self.assertEqual(state["seats"]["claude"]["account"], rec["account"])
        self.assertEqual(state["seats"]["claude"]["updated_round"], 1)
        self.assertNotIn(self.claude_user, str(state))
        self.cli("recover-timeout", rc=2)
        self.cli("bundle")
        self.assertEqual((self.run_dir / "mapping.json").read_text(), mapping)
        self.assertIn("丙方答复", (rdir / c.BUNDLE_NAME).read_text())
        self.assertEqual(len(self.calls), 3)
        self.pf.write_text("只讨论第二个例子")
        self.cli("reply", "--only", "claude")
        self.assertTrue(self.record(2, "claude")["resumed"])
        self.assertEqual(self.record(2, "claude")["thread_id"], self.sid)
        self.assertEqual(self.calls[-1][2], self.pf.read_text())

    def test_recover_reply_with_packet_default_config_and_prior_answer(self):
        os.environ.pop("CLAUDE_CONFIG_DIR")
        self.config = self.root / ".claude"
        self.cli("ask", "--only", "claude", packet=True)
        original = self.record(1, "claude")
        self.packet.update(message="第二轮只补例外", material_revision="2")
        self.timeout_claude(number=2, packet=True)
        text = self.user_event["message"]["content"]
        self.user_event["message"]["content"] = [dict(type="text", text=text)]
        self.history(dict(type="user", message=dict(content=self.calls[0][2])),
                     dict(type="progress"),
                     dict(type="assistant", message=dict(content="第一轮答复")), self.user_event)
        self.cli("recover-timeout")
        self.assertEqual(len(self.calls), 3)
        self.assertNotIn("第二轮只补例外", str(self.calls[-1]))
        self.assertEqual(self.record(1, "claude"), original)
        rec = self.record(2, "claude")
        self.assertEqual(rec["thread_id"], original["thread_id"])
        self.assertIsNone(rec["resume_error"])
        self.assertTrue(rec["resumed"])
        self.cli("bundle")
        self.assertIn("丙方答复", (self.run_dir / "round2" / c.BUNDLE_NAME).read_text())
        self.packet.update(message="第三轮", material_revision="3")
        self.cli("reply", packet=True)
        self.assertEqual(self.record(3, "claude")["thread_id"], self.sid)

    def test_timeout_with_output_or_uncertain_exit_never_resends(self):
        for i, response in enumerate((
            dict(rc=None), dict(stdout="partial"), dict(stdout='{"result":"已有答复"}'),
            dict(stderr="Payment required"), dict(stderr="Authentication required"),
            dict(stderr="Quota exceeded"), dict(stderr="Wrong account"), dict(stderr="Unknown error")
        )):
            with self.subTest(response=response):
                self.run_dir = self.root / str(i)
                self.timeout_claude(**response)
                self.cli("recover-timeout", rc=2)
                self.cli("ask", "--only", "claude", rc=2)
                self.assertEqual(len(self.calls), i+1)

    def test_answer_arriving_during_timeout_or_auth_is_preserved(self):
        rdir = self.run_dir / "round1"
        rdir.mkdir(parents=True)
        answer = rdir / "claude_reply.md"
        answer.write_text("已收件")
        self.timeout_claude()
        self.assertEqual(answer.read_text(), "已收件")
        self.cli("recover-timeout", rc=2)
        answer.unlink()

        def late_reply(cmd, *args, **kwargs):
            if "auth" in cmd:
                self.history(self.user_event, dict(type="assistant", message=dict(content="迟到")))
            return self.fake(cmd, *args, **kwargs)

        with patch.object(c, "run_proc", side_effect=late_reply):
            self.cli("recover-timeout", rc=2)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.record(1, "claude")["attempts"], 1)

    def test_recovery_requires_original_timeout_evidence_and_durable_reservation(self):
        self.timeout_claude()
        path = self.run_dir / "state.json"
        original = path.read_text()
        for key, value in (("session_id", self.cid), ("session_id", None),
                           ("timeout_fingerprint", None), ("status", "in_flight"),
                           ("finished_at", None), ("attempts", 2)):
            state = json.loads(original)
            state["rounds"]["1"]["seats"]["claude"][key] = value
            path.write_text(json.dumps(state))
            self.cli("recover-timeout", rc=2)
        path.write_text(original)
        with patch.object(c, "atomic_write_json", side_effect=OSError("disk full")):
            self.cli("recover-timeout", rc=2)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(path.read_text(), original)
        self.cli("recover-timeout")
        self.assertEqual(len(self.calls), 2)

    def test_no_recovery_for_unverified_history_or_existing_answer(self):
        self.timeout_claude()
        user = self.user_event
        for extra in (dict(type="assistant", message=dict(content="PRIVATE_TEST_REPLY")),
                      dict(type="assistant", message=dict(content=[])),
                      dict(type="system", subtype="api_error", error="billing"),
                      dict(type="user", sessionId=self.sid, message=dict(content="PRIVATE_TEST_CHANGE")),
                      dict(user, sessionId=self.cid), dict(user, cwd=str(self.root)),
                      dict(user, message=dict(content=[dict(type="image")]))):
            with self.subTest(extra=extra):
                self.history(user, extra)
                self.cli("recover-timeout", rc=2)
                self.assertNotIn("PRIVATE_TEST", self.output + (self.run_dir / "state.json").read_text())
        for raw in ("", "PRIVATE_TEST_INVALID", "null", "{"):
            self.transcript.write_text(raw)
            self.cli("recover-timeout", rc=2)
            self.assertNotIn("PRIVATE_TEST", self.output)
        self.transcript.unlink()
        self.cli("recover-timeout", rc=2)
        self.history(user)
        copy = self.transcript.parent.parent / "duplicate" / self.transcript.name
        copy.parent.mkdir()
        copy.write_text(self.transcript.read_text())
        self.cli("recover-timeout", rc=2)
        copy.unlink()
        answer = self.run_dir / "round1/claude_reply.md"
        answer.write_text("迟到的回答")
        self.cli("recover-timeout", rc=2)
        self.assertEqual(answer.read_text(), "迟到的回答")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.record(1, "claude")["attempts"], 1)

    def test_recovery_requires_same_inputs_identity_lock_and_last_round(self):
        self.timeout_claude(packet=True, others=True)
        lock = self.run_dir / ".sending"
        lock.write_text("123")
        self.cli("recover-timeout", rc=2)
        self.assertEqual(lock.read_text(), "123")
        lock.unlink()
        self.cli("recover-timeout", "--timeout", "0", rc=2)
        for name in ("prompt.md", "packet.json"):
            path = self.run_dir / "round1" / name
            original = path.read_text()
            path.write_text("{}")
            self.cli("recover-timeout", rc=2)
            path.write_text(original)
        with patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(self.root)):
            self.cli("recover-timeout", rc=2)
        self.auth_method = "api_key"
        self.cli("recover-timeout", rc=2)
        self.auth_method = "claude.ai"
        self.claude_user = "other@example.invalid"
        self.cli("recover-timeout", rc=2)
        self.claude_user = "demo@example.invalid"
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.record(1, "claude")["attempts"], 1)
        self.cli("reply", "--only", "agy", packet=True)
        self.cli("recover-timeout", rc=2)
        self.assertEqual(len(self.calls), 3)

    def test_recovery_failure_and_interruption_are_final(self):
        for case in ("timeout", "wrong_id", "interrupted"):
            with self.subTest(case=case):
                self.run_dir = self.root / case
                self.wrong_id = False
                self.timeout_claude()
                if case == "interrupted":
                    def interrupt(cmd, *args, **kwargs):
                        if "--resume" in cmd:
                            self.assertTrue((self.run_dir / ".sending").exists())
                            rec = self.record(1, "claude")
                            self.assertEqual(rec["attempts"], 2)
                            self.assertEqual(rec["attempt_log"][-1]["status"], "in_flight")
                            raise KeyboardInterrupt
                        return self.fake(cmd, *args, **kwargs)
                    with patch.object(c, "run_proc", side_effect=interrupt):
                        self.cli("recover-timeout", rc=130)
                else:
                    if case == "timeout":
                        self.claude_responses.append(dict(timed_out=True, rc=-9))
                    else:
                        self.wrong_id = True
                    self.cli("recover-timeout", rc=1)
                before = len(self.calls)
                self.cli("recover-timeout", rc=2)
                self.cli("ask", "--only", "claude", rc=2)
                self.cli("bundle", rc=1)
                self.assertEqual(len(self.calls), before)
                self.assertEqual(self.record(1, "claude")["attempts"], 2)
                self.assertFalse((self.run_dir / "round1/claude_reply.md").exists())

    def test_current_host_plus_two_same_text_and_resume(self):
        self.cli("ask", "--only", "agy,claude", "--manual", "codex", packet=True)
        self.packet.update(message="只讨论上一轮争点，不复述任务", material_revision="2")
        self.cli("reply", packet=True)
        self.assertEqual(len(self.calls), 4)
        for n in (1, 2):
            rnd = self.run_dir / ("round%d" % n)
            args = [v[0] for v in self.calls[2*n-2:2*n]]
            agy = next(v for v in args if v[0] == "agy")
            claude, _, message = next(v for v in self.calls[2*n-2:2*n] if v[0][0] == "claude")
            self.assertEqual(agy[2], message)
            packet = json.loads((rnd / "packet.json").read_text())
            self.assertEqual(agy[2], (rnd / "prompt.md").read_text())
            self.assertEqual(agy[2].split("\n\n", 1)[1], packet["message"])
            self.assertNotIn("甲方答复", agy[2])
            self.assertFalse((rnd / "claude.md").exists())
            self.assertIn("丙方答复", (rnd / "claude_reply.md").read_text())
            self.assertEqual("--resume" in claude, n == 2)
            self.assertEqual("--conversation" in agy, n == 2)
            if n == 2:
                self.assertNotIn("普通券", agy[2])
                self.assertTrue(self.record(n, "agy")["resumed"])
                self.assertTrue(self.record(n, "claude")["resumed"])
            (rnd / "codex_seat.md").write_text("主持人初判")
            (rnd / "notes.md").write_text("干扰笔记")
            (rnd / "claude_seat.md").write_text("干扰旧稿")
            self.cli("bundle", "--round", str(n))
            body = (rnd / c.BUNDLE_NAME).read_text()
            self.assertEqual(body.count("\n## "), 3)
            self.assertIn("主持人初判", body)
            self.assertNotIn("干扰", body)
        self.assertEqual(len(json.loads((self.run_dir / "mapping.json").read_text())), 3)

    def test_manual_selection(self):
        self.cli("ask", "--only", "codex,agy", "--manual", "claude")
        d = self.run_dir / "round1"
        self.cli("bundle", rc=3)
        (d / "claude_seat.md").write_text("手工分身")
        (d / "notes.md").write_text("干扰")
        self.cli("bundle")
        self.assertIn("手工分身", (d / c.BUNDLE_NAME).read_text())
        self.pf.write_text("只请反重力继续")
        self.cli("reply", "--only", "agy", "--no-manual")
        self.cli("bundle")
        self.assertEqual((self.run_dir / "round2" / c.BUNDLE_NAME).read_text().count("\n## "), 1)

    def test_quota_login_billing_and_uncertain_delivery_do_not_resend(self):
        for err, status in (("error: Individual quota reached.\nAGY_ERROR: {\"retryable\":true}", "quota_exhausted"),
                            ("Authentication required", "needs_login"), ("Wrong account", "account_mismatch"),
                            ("Payment required", "billing_error"), ("connection reset", "failed")):
            with self.subTest(status=status):
                self.run_dir = self.root / status
                self.cli("ask", "--only", "agy")
                self.agy_responses.append(dict(rc=1, stderr=err))
                before = len(self.calls)
                self.cli("reply", rc=1)
                rec = self.record(2, "agy")
                self.assertEqual(rec["status"], status)
                self.assertEqual(rec["attempts"], 1)
                self.assertEqual(len(self.calls) - before, 1)
                self.assertFalse((self.run_dir / "round2/agy.fallback_prompt.txt").exists())

    def test_quota_stdout_and_missing_seat_not_an_answer(self):
        self.agy_responses.append(dict(stdout='AGY_ERROR: {"status":"RESOURCE_EXHAUSTED"}'))
        result = self.cli("ask", "--only", "agy,codex", rc=3)
        self.assertEqual(result["missing"], ["agy"])
        self.assertEqual(self.record(1, "agy")["status"], "quota_exhausted")
        d = self.run_dir / "round1"
        (d / "agy.md").write_text("干扰旧答")
        (d / "claude_seat.md").write_text("干扰未邀请")
        self.cli("bundle", rc=3)
        self.assertNotIn("干扰", (d / c.BUNDLE_NAME).read_text())
        self.cli("reply")
        self.assertEqual(self.calls[-1][0][0], "codex")
        self.assertEqual(len(self.calls), 3)

    def test_session_missing_reconstructs_only_own_history_once(self):
        self.cli("ask", "--only", "codex,agy")
        self.pf.write_text("新增反例")
        self.agy_responses.append(dict(rc=1, stderr="conversation not found"))
        self.cli("reply", "--only", "agy")
        r = self.record(2, "agy")
        self.assertFalse(r["resumed"])
        self.assertEqual(r["attempts"], 2)
        self.assertEqual([a["status"] for a in r["attempt_log"]], ["session_missing", "ok"])
        msg = self.calls[-1][0][2]
        self.assertIn("新客券", msg)
        self.assertIn("乙方答复", msg)
        self.assertIn("新增反例", msg)
        self.assertNotIn("甲方答复", msg)

    def test_unverified_resume_no_resend(self):
        self.cli("ask", "--only", "codex,agy,claude", packet=True)
        self.wrong_id = True
        self.cli("reply", packet=True, rc=1)
        self.assertEqual(len(self.calls), 6)
        for s in ("agy", "codex", "claude"):
            self.assertEqual(self.record(2, s)["status"], "unverified_session")
        self.cli("bundle", rc=1)

    def test_scope_mismatch_and_double_send_stopped(self):
        self.cli("ask", "--only", "agy,claude", packet=True)
        self.cli("ask", "--only", "agy", packet=True, rc=2)
        self.packet["target_root"] = "另一个项目"
        self.cli("reply", packet=True, rc=2)
        self.cli("reply", rc=2)
        (self.run_dir / ".sending").write_text("111")
        self.cli("reply", packet=True, rc=2)
        self.assertEqual(len(self.calls), 2)

    def test_bad_claude_receipt_and_invalid_seat(self):
        self.cli("ask", "--only", "", rc=2)
        self.cli("ask", "--only", "claude", "--manual", "claude", packet=True, rc=2)
        self.claude_failure = True
        self.cli("ask", "--only", "claude", packet=True, rc=1)
        self.assertEqual(len(self.calls), 1)
        self.assertFalse((self.run_dir / "round1/claude_reply.md").exists())

    def test_only_unsuccessful_seat_can_be_retried(self):
        self.agy_responses.append(dict(rc=1, stderr="AGY_ERROR: Individual quota reached"))
        self.cli("ask", "--only", "codex,agy", rc=3)
        self.assertEqual(len(self.calls), 2)
        self.cli("ask", "--only", "agy")
        self.cli("bundle")
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(self.calls[-1][0][0], "agy")

    def test_only_listed_seats_are_collected(self):
        d = self.run_dir / "round1"
        d.mkdir(parents=True)
        (d / "notes.md").write_text("没有名单")
        self.cli("bundle", rc=2)
        (self.run_dir / "state.json").write_text(json.dumps({"rounds":{"1":{"seats":{"codex":{"status":"ok"}}}}}))
        (d / "codex.md").write_text("旧答")
        (d / "claude_seat.md").write_text("旧分身")
        self.cli("bundle")
        text = (d / c.BUNDLE_NAME).read_text()
        self.assertNotIn("旧分身", text)
        self.assertIn("旧答", text)
        self.assertNotIn("没有名单", text)

    def test_no_cross_seat_material_on_reconstruction(self):
        self.cli("ask", "--only", "codex,agy")
        self.pf.write_text("第二轮材料仅向 Codex 提供")
        self.cli("reply", "--only", "codex")
        self.pf.write_text("第三轮只请反重力")
        self.agy_responses.append(dict(rc=1, stderr="conversation not found"))
        self.cli("reply", "--only", "agy")
        rebuilt = self.calls[-1][0][2]
        self.assertNotIn("第二轮材料仅向 Codex 提供", rebuilt)
        self.assertIn("新客券", rebuilt)
        self.assertIn("第三轮只请反重力", rebuilt)

    def test_missing_history_does_not_send_half_a_question(self):
        self.cli("ask", "--only", "agy")
        (self.run_dir / "round1/agy.md").unlink()
        self.agy_responses.append(dict(rc=1, stderr="conversation not found"))
        self.cli("reply", rc=1)
        self.assertEqual(self.record(2, "agy")["status"], "history_missing")
        self.assertEqual(len(self.calls), 2)

    def test_partial_timeout_and_login_output(self):
        for name, response, expected in (
            ("timeout", dict(rc=1, timed_out=True, stdout="半篇答案"), "timeout"),
            ("login", dict(stdout="error: Authentication required"), "needs_login"),
            ("error", dict(rc=1, stderr="session file not found on disk"), "failed"),
            ("billing", dict(stdout="Payment required"), "billing_error"),
        ):
            with self.subTest(name=name):
                self.run_dir = self.root / name
                self.cli("ask", "--only", "agy")
                self.agy_responses.append(response)
                self.cli("reply", rc=1)
                self.assertEqual(self.record(2, "agy")["status"], expected)
                self.assertEqual(self.record(2, "agy")["attempts"], 1)
                self.assertFalse((self.run_dir / "round2/agy.md").exists())

    def test_failed_claude_does_not_block_other_seats(self):
        self.claude_failure = True
        self.cli("ask", "--only", "agy,claude", packet=True, rc=3)
        self.packet.update(material_revision="2", message="补充条件")
        self.cli("reply", "--only", "agy,claude", packet=True, rc=3)
        self.assertEqual(self.record(2, "claude")["status"], "skipped")
        self.assertTrue(self.record(2, "agy")["resumed"])
        self.assertEqual(len(self.calls), 3)

    def test_unchanged_text_prompt_with_one_invited_seat(self):
        self.cli("ask", "--only", "agy")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0][0][2], self.pf.read_text())
        (self.run_dir / "round1/claude_seat.md").write_text("串入的另一席")
        self.cli("bundle")
        self.assertNotIn("串入", (self.run_dir / "round1" / c.BUNDLE_NAME).read_text())

    def test_named_participants_share_one_packet_flow_without_extra_calls(self):
        for invited, host in (("claude", None), ("claude", "codex"), ("agy", None),
                              ("agy", "codex"), ("codex,agy", "claude"), ("codex,claude", "agy")):
            with self.subTest(invited=invited, host=host):
                self.run_dir = self.root / (invited + str(host))
                self.calls.clear()
                extra = ["--manual", host] if host else []
                self.cli("ask", "--only", invited, *extra, packet=True)
                self.cli("reply", packet=True)
                expected = invited.split(",")
                actual = [cmd[0] for cmd, _, _ in self.calls]
                self.assertCountEqual(actual, expected * 2)
                for n in (1, 2):
                    folder = self.run_dir / ("round%d" % n)
                    if host:
                        (folder / (host + "_seat.md")).write_text("独立回答")
                    for name in set(c.SEATS) - set(expected):
                        (folder / c.answer_name(name)).write_text("非受邀旧稿")
                    self.cli("bundle", "--round", str(n))
                    body = (folder / c.BUNDLE_NAME).read_text()
                    self.assertEqual(body.count("\n## "), len(expected) + int(bool(host)))
                    self.assertNotIn("非受邀旧稿", body)


    def test_claude_changed_identity_rejected_before_send(self):
        self.cli("ask", "--only", "claude")
        self.claude_user = "new@example.invalid"
        self.cli("reply", rc=1)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.record(2, "claude")["status"], "account_mismatch")
        self.assertNotIn("@example.invalid", (self.run_dir / "state.json").read_text())

    def test_no_api_key_fallback(self):
        self.auth_method = "api_key"
        self.cli("ask", "--only", "claude", rc=1)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.record(1, "claude")["attempts"], 0)
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY":"invalid", "CLAUDE_CONFIG_DIR":"local"}):
            self.assertNotIn("ANTHROPIC_API_KEY", c.child_env(True))
            self.assertEqual(c.child_env(True)["CLAUDE_CONFIG_DIR"], "local")
            self.assertNotIn("CLAUDE_CONFIG_DIR", c.child_env())


if __name__ == "__main__":
    unittest.main()
