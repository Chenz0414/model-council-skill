#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Model Council. Run named local CLIs, preserve each conversation and collect anonymous answers."""

import argparse
import datetime
import hashlib
import uuid
import json
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

SEATS = ("codex", "agy", "claude")
CODES = ["甲", "乙", "丙", "丁", "戊", "己", "庚", "辛", "壬", "癸"]
BUNDLE_NAME = "匿名汇总.md"
ERR_MAX = 400
UUID_RE = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"

_active_procs = set()
_active_lock = threading.Lock()


class UsageError(Exception):
    pass


# ---------------------------------------------------------------- 工具函数

def now_iso():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def read_text(path):
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def answer_name(seat):
    # macOS 默认卷不区分大小写，claude.md 会被当成 CLAUDE.md 指令。
    return "claude_reply.md" if seat == "claude" else seat + ".md"


def write_text(path, text):
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def atomic_write_json(path, data):
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", suffix=".json", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def summarize_error(text, limit=ERR_MAX):
    """压缩错误信息并去掉网址（避免把登录链接打印出来）。"""
    if not text:
        return None
    text = re.sub(r"https?://\S+", "<URL 已省略>", text)
    text = " ".join(text.split())
    if len(text) > limit:
        text = text[:limit] + "…"
    return text


def child_env(claude=False):
    # 避免用户的 Anthropic API 配置覆盖已核实的订阅，只对子进程生效。
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("ANTHROPIC_", "CLAUDE", "COUNCIL_"))}
    if claude and "CLAUDE_CONFIG_DIR" in os.environ:
        env["CLAUDE_CONFIG_DIR"] = os.environ["CLAUDE_CONFIG_DIR"]
    return env


def find_bin(seat):
    # 显式配置失效时不得静默改用另一份 CLI。
    binary = os.environ.get("COUNCIL_" + seat.upper() + "_BIN", seat)
    found = shutil.which(os.path.expanduser(binary))
    return os.path.abspath(found) if found else None


def kill_group(proc):
    if os.name != "posix":
        proc.kill()
        proc.wait()
        return
    try:
        pgid = os.getpgid(proc.pid)
    except (ProcessLookupError, OSError):
        pgid = None
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            if pgid is not None:
                os.killpg(pgid, sig)
            else:
                proc.send_signal(sig)
        except (ProcessLookupError, OSError):
            pass
        try:
            proc.wait(timeout=5)
            # 主进程已退出，再对进程组补一刀，清掉可能残留的孙进程
            if pgid is not None and sig == signal.SIGTERM:
                try:
                    os.killpg(pgid, signal.SIGKILL)
                except (ProcessLookupError, OSError):
                    pass
            return
        except subprocess.TimeoutExpired:
            continue


def run_proc(cmd, cwd, stdin_text, timeout, *, claude=False):
    """运行子进程（独立进程组）。返回 dict(rc, stdout, stderr, timed_out, elapsed)。

    stdout/stderr 写入临时文件而不是管道：agy 会派生一个脱离进程组的后台
    更新进程（agy --bg-updater）并继承输出句柄，若用管道等 EOF 会一直卡到超时。
    这里只等主进程退出。
    """
    t0 = time.time()
    out_f = tempfile.TemporaryFile()
    err_f = tempfile.TemporaryFile()
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        env=child_env(claude),
        stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
        stdout=out_f,
        stderr=err_f,
        start_new_session=True,
    )
    with _active_lock:
        _active_procs.add(proc)
    timed_out = False
    try:
        if stdin_text is not None:
            def feed():
                try:
                    proc.stdin.write(stdin_text.encode("utf-8"))
                except (BrokenPipeError, OSError):
                    pass
                finally:
                    try:
                        proc.stdin.close()
                    except OSError:
                        pass
            threading.Thread(target=feed, daemon=True).start()
        try:
            proc.wait(timeout=max(1, timeout))
        except subprocess.TimeoutExpired:
            timed_out = True
            kill_group(proc)
        except KeyboardInterrupt:
            # 恢复在主线程运行，不能等 finally 移出活动列表后才清理。
            kill_group(proc)
            raise
    finally:
        with _active_lock:
            _active_procs.discard(proc)
    out_f.seek(0)
    err_f.seek(0)
    out, err = out_f.read(), err_f.read()
    out_f.close()
    err_f.close()
    return {
        "rc": proc.returncode,
        "stdout": out.decode("utf-8", "replace"),
        "stderr": err.decode("utf-8", "replace"),
        "timed_out": timed_out,
        "elapsed": round(time.time() - t0, 1),
    }


def kill_all_active():
    with _active_lock:
        procs = list(_active_procs)
    for p in procs:
        kill_group(p)


# ---------------------------------------------------------------- 状态文件

class State:
    def __init__(self, run_dir):
        self.run_dir = run_dir
        self.path = os.path.join(run_dir, "state.json")
        self.lock = threading.Lock()
        if os.path.exists(self.path):
            with open(self.path, "r", encoding="utf-8") as f:
                self.data = json.load(f)
        else:
            self.data = {"version": 1, "created_at": now_iso(), "workdir": None,
                         "seats": {}, "rounds": {}}

    def save(self):
        atomic_write_json(self.path, self.data)

    def update(self, fn):
        with self.lock:
            fn(self.data)
            self.save()

    def max_round(self):
        rs = [int(k) for k in self.data.get("rounds", {}).keys()]
        return max(rs) if rs else 0


# ---------------------------------------------------------------- 单次调用

def call_codex(bin_path, prompt, workdir, out_base, timeout, model, thread_id=None):
    """out_base 例如 round2/codex 或 round2/codex.fallback。"""
    ans_tmp = out_base + ".last.txt"
    if os.path.exists(ans_tmp):
        os.unlink(ans_tmp)
    if thread_id:
        # resume 子命令没有 -s，用配置项把沙箱固定为只读（只收紧，不放宽）
        cmd = [bin_path, "exec", "resume", "--skip-git-repo-check",
               "-c", 'sandbox_mode="read-only"', "--json", "-o", ans_tmp]
    else:
        cmd = [bin_path, "exec", "--skip-git-repo-check", "-s", "read-only",
               "--json", "-o", ans_tmp]
    if model:
        cmd += ["-m", model]
    if thread_id:
        cmd.append(thread_id)
    cmd.append("-")
    r = run_proc(cmd, workdir, prompt, timeout)
    tid, usage, errs = None, None, []
    for line in r["stdout"].splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        t = ev.get("type")
        if t == "thread.started" and ev.get("thread_id"):
            tid = ev["thread_id"]
        elif t == "turn.completed" and isinstance(ev.get("usage"), dict):
            usage = ev["usage"]
        elif t in ("error", "turn.failed"):
            msg = ev.get("message")
            if not msg and isinstance(ev.get("error"), dict):
                msg = ev["error"].get("message")
            errs.append(str(msg or ev))
    answer = ""
    if os.path.exists(ans_tmp):
        answer = read_text(ans_tmp)
        os.unlink(ans_tmp)
    err_text = "\n".join(errs) or (r["stderr"] if r["rc"] != 0 or not answer.strip() else "")
    status = classify(r, answer, err_text, structured=False)
    if thread_id and status == "ok" and tid != thread_id:
        status, err_text = "unverified_session", "无法确认接续了原 Codex 会话，不重复发送"
    if status == "timeout":
        err_text = "超时（%d 秒），已终止" % timeout
    if status == "failed" and re.search(r"not logged in|codex login|401 Unauthorized", err_text, re.I):
        status = "needs_login"
    return {"status": status, "answer": answer, "thread_id": tid, "usage": usage,
            "elapsed": r["elapsed"], "rc": r["rc"], "error": summarize_error(err_text) if status != "ok" else None,
            "timed_out": r["timed_out"]}


def call_agy(bin_path, prompt, workdir, out_base, timeout, model, conversation=None):
    log_path = out_base + ".log"
    if os.path.exists(log_path):
        os.unlink(log_path)
    cmd = [bin_path, "-p", prompt, "--add-dir", workdir, "--mode", "plan",
           "--print-timeout", "%ds" % timeout, "--log-file", log_path]
    if model:
        cmd += ["--model", model]
    if conversation:
        cmd += ["--conversation", conversation]
    try:
        r = run_proc(cmd, workdir, None, timeout)
        log = read_text(log_path) if os.path.exists(log_path) else ""
    finally:
        if os.path.isfile(log_path):
            os.unlink(log_path)
    created = re.findall(r"Created conversation (" + UUID_RE + ")", log)
    sent = re.findall(r"(?:Sending user message to|Forwarding user message to) conversation (" + UUID_RE + ")", log)
    tid = sent[-1] if sent else (created[-1] if created else None)
    answer = r["stdout"]
    status = classify(r, answer, r["stderr"])
    err = r["stderr"] or answer or "无有效回复"
    if status == "failed" and r["elapsed"] >= timeout - 1:
        status = "timeout"
    if status == "timeout":
        err = "超时（%d 秒），未取得完整回复" % timeout
    elif status == "ok" and conversation and tid != conversation:
        status, err = "unverified_session", "未确认接续到原 agy 会话，保留输出待核，不重发"
    if status != "ok" and answer:
        write_text(out_base + ".out.txt", answer)
    return {"status": status, "answer": answer, "thread_id": tid, "rc": r["rc"],
            "elapsed": r["elapsed"], "error": summarize_error(err) if status != "ok" else None}


def classify(r, answer, err_text, structured=True):
    """只识别通信错误。正常讨论里提到 quota、登录等字样不应导致丢稿。"""
    if r["timed_out"]:
        return "timeout"
    if not r["rc"] and answer.strip():
        # 仅识别明确的命令行错误信封，不能因正常答复引用报错而丢稿。
        marker = (r"^\s*(?:AGY_ERROR:|(?:error:\s*)?(?:Authentication required|"
                  r"Individual quota reached|Payment required|Account mismatch|RESOURCE_EXHAUSTED)\b)")
        if not structured or not (re.match(marker, answer, re.I)
                                  or re.search(r"(?im)^\s*AGY_ERROR:", err_text)):
            return "ok"
    if not err_text.strip() or re.match(r"^\s*(?:AGY_ERROR:|error:|Authentication required|Individual quota)", answer, re.I):
        err_text += "\n" + answer
    for status, pattern in (
        ("account_mismatch", r"account (?:mismatch|changed)|wrong account|账号不符"),
        ("billing_error", r"\bbilling\b|payment required|insufficient (?:funds|credits?)|扣费|余额不足"),
        ("needs_login", r"authentication required|not (?:logged|signed) in|login required|unauthenticated|401 unauthorized|请先登录"),
        ("quota_exhausted", r"\bquota\b|resource_exhausted|rate.limit|usage limit|too many requests|\b429\b|额度用尽"),
        ("session_missing", r"\b(?:conversation|thread|session)(?:(?: with id)?[ :'\"#]+[0-9a-f-]{8,}['\"]?)? (?:not found|does not exist|expired)\b|\bno (?:conversation|thread|session) found\b"),
    ):
        if re.search(pattern, err_text, re.I):
            return status
    return "failed"


def call_seat(seat, bin_path, prompt, workdir, out_base, timeout, model, thread_id=None):
    if seat == "codex":
        return call_codex(bin_path, prompt, workdir, out_base, timeout, model, thread_id)
    return call_agy(bin_path, prompt, workdir, out_base, timeout, model, thread_id)


def claude_account(bin_path, cwd, *, recovering=False):
    """只验证 Claude Code 的订阅身份。只记录同题续接用的指纹，不保存认证输出。"""
    r = run_proc([bin_path, "auth", "status", "--json"], cwd, None, 20, claude=True)
    if r["timed_out"] or r["rc"] != 0 or (recovering and r["stderr"].strip()):
        return None
    try:
        auth = json.loads(r["stdout"])
    except ValueError:
        return None
    if not isinstance(auth, dict) or not (auth.get("loggedIn") is True
            and auth.get("authMethod") == "claude.ai" and auth.get("subscriptionType")
            and auth.get("email")):
        return None
    if auth["subscriptionType"] in ("team", "enterprise") and not auth.get("orgId"):
        return None
    if recovering and (auth.get("error") or auth.get("is_error")):
        return None
    identity = [auth.get(k) for k in ("email", "orgId", "subscriptionType")]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def call_claude(bin_path, workdir, prompt, timeout, previous, title, before_send=None):
    start = time.monotonic()
    identity = claude_account(bin_path, workdir, recovering=before_send is not None)
    result = {"answer": "", "thread_id": None, "rc": None, "elapsed": round(time.monotonic()-start, 1),
              "account": identity, "sent": False}
    if not identity:
        return dict(result, status="needs_login", error="无法核实 Claude 订阅，请检查 claude auth status")
    if previous and identity != previous.get("account"):
        return dict(result, status="account_mismatch", error="Claude 订阅身份变更，未发送材料")
    tid = previous.get("thread_id") if previous else str(uuid.uuid4())
    if not tid:
        return dict(result, status="session_missing", error="没有有效 Claude 会话编号，未发送材料")
    cmd = [bin_path, "--safe-mode", "--tools", "", "--strict-mcp-config",
           "--permission-mode", "plan", "--output-format", "json"]
    if title:
        cmd += ["--name", title]
    cmd += ["--resume" if previous else "--session-id", tid, "-p"]
    if before_send:
        before_send()
    r = run_proc(cmd, workdir, prompt, timeout, claude=True)
    result.update(rc=r["rc"], elapsed=round(time.monotonic()-start, 1), sent=True)
    if r["timed_out"]:
        # 超时与输出、账号/费用错误可能同时出现。只保留核验信息，不保存原始诊断。
        reason = None
        if type(r["rc"]) is not int:
            reason = "原进程退出状态不明"
        elif r["stdout"].strip():
            reason = "已有输出，需核对原答复"
        elif r["stderr"].strip() and not re.fullmatch(r"timeout|timed out|超时", r["stderr"].strip(), re.I):
            reason = "另有 CLI 诊断，无法确认纯技术超时"
        return dict(result, status="timeout", session_id=tid, recoverable=reason is None,
                    error="Claude 超时，" + (reason or "进程已退出，仍需核对原会话"))
    try:
        data = json.loads(r["stdout"])
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    answer = data.get("result")
    if not isinstance(answer, str):
        answer = ""
    if r["rc"] != 0 or data.get("is_error") is not False or data.get("subtype") != "success":
        status = classify(dict(r, rc=r["rc"] or 1), "", r["stderr"] + "\n" + answer, structured=False)
        return dict(result, status=status, error="Claude 调用未成功，请核对 CLI 版本、订阅或额度")
    if not answer.strip() or data.get("session_id") != tid:
        return dict(result, status="unverified_session", error="Claude 回复为空或会话编号不符")
    return dict(result, status="ok", thread_id=tid, answer=answer, error=None)


def claude_config_dir(workdir):
    base = os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude"
    return os.path.realpath(os.path.join(workdir, os.path.expanduser(base)))


def timeout_fingerprint(state, number, sid, account, prompt, packet):
    # 绑定实际发出的输入。恢复时只核对本轮保存的副本，不重新取材。
    cwd = state.data["workdir"]
    fields = [state.run_dir, number, os.path.realpath(cwd), claude_config_dir(cwd),
              sid, account, state.data.get("scope"), state.data.get("title"), prompt, packet]
    return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()


CLAUDE_REQUEST_METADATA = (
    "file-history-snapshot", "attachment", "data-flow-records", "atis-latch",
    "api-request-shape", "api-request-blob", "api-request", "last-prompt",
    "custom-title", "agent-name", "session-owner", "api-request-route",
)


def claude_user_text(event):
    message = event.get("message")
    if not isinstance(message, dict) or message.get("role", "user") != "user":
        return None
    content = message.get("content")
    if isinstance(content, list) and len(content) == 1:
        block = content[0]
        if isinstance(block, dict) and block.get("type") == "text":
            return block.get("text")
    return content


def is_claude_dns_error(event):
    """只接受连接码为 ENOTFOUND 且没有其他故障的 API 错误。"""
    error = event.get("error")
    if not isinstance(error, dict):
        return False
    connection = error.get("connection")
    if not isinstance(connection, dict) or connection.get("code") != "ENOTFOUND":
        return False

    diagnostics = ("status", "statusCode", "httpStatus", "httpStatusCode", "response", "code",
                   "message", "cause", "errors", "details", "content", "formatted", "rateLimits",
                   "noResponse", "isSSLError", "billing", "quota", "authentication")
    if any(event.get(k) for k in diagnostics):
        return False
    if (error.keys() - {"message", "formatted", "connection", "isNetworkDown", "rateLimits", "noResponse"}
            or connection.keys() - {"code", "message", "isSSLError"}
            or error.get("rateLimits") or error.get("noResponse")
            or not isinstance(error.get("isNetworkDown", False), bool)
            or connection.get("isSSLError", False) is not False):
        return False

    # 诊断文字可省略。只认连接和解析提示，避免同一段文字夹带其他错误。
    dns_text = (r"(?:getaddrinfo\s+)?ENOTFOUND(?:\s+[\w-]+(?:\.[\w-]+)+\.?)?|"
                r"(?:Connection error|DNS (?:lookup|resolution) failed|"
                r"Can't reach the API server(?:\s*[—-]\s*check your internet or DNS)?)"
                r"\.?(?:\s*\(ENOTFOUND\))?")
    for text in (error.get("message"), error.get("formatted"), connection.get("message")):
        if text is None or text == "":
            continue
        if not isinstance(text, str) or not re.fullmatch(dns_text, text.strip(), re.I):
            return False
    return True


def is_claude_request_trace(event):
    """原文之后只允许请求元数据和已核实的纯 DNS 诊断。"""
    kind = event.get("type")
    if kind == "system" and event.get("subtype") == "api_error":
        return is_claude_dns_error(event)
    meta_user = kind == "user" and event.get("isMeta") is True
    return not event.get("error") and (meta_user or kind in CLAUDE_REQUEST_METADATA)


def check_claude_request(workdir, sid, prompt):
    """只打开唯一匹配的项目主会话，不扫描其他会话内容或传出记录。"""
    projects = os.path.join(claude_config_dir(workdir), "projects")
    matches = []
    with os.scandir(projects) as dirs:
        for folder in dirs:
            if folder.is_dir(follow_symlinks=False):
                path = os.path.join(folder.path, sid + ".jsonl")
                if os.path.lexists(path):
                    matches.append(path)
    if len(matches) != 1 or os.path.islink(matches[0]) or not os.path.isfile(matches[0]):
        raise UsageError("无法唯一确认 Claude 原会话，未发送")

    matched = False
    expected = (prompt, prompt.rstrip("\r\n"))
    with open(matches[0], encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            event = json.loads(line)
            if not isinstance(event, dict) or event.get("sessionId", sid) != sid:
                raise UsageError("Claude 会话记录不匹配，未发送")
            if not matched:
                if (event.get("type") != "user" or event.get("isMeta") is True
                        or claude_user_text(event) not in expected):
                    continue  # 原请求之前可以有已结束的历史轮次。
                if (event.get("sessionId") != sid or event.get("isSidechain")
                        or event.get("isMeta") or event.get("error")
                        or os.path.realpath(event.get("cwd", workdir)) != os.path.realpath(workdir)):
                    raise UsageError("无法确认 Claude 原请求，未发送")
                matched = True
            elif not is_claude_request_trace(event):
                # 一旦出现追问（即使同文）、助手记录或未知活动，后续元数据不能清除它。
                raise UsageError("Claude 请求后还有未核实的活动，未发送")
            if event.get("isApiErrorMessage") or event.get("is_error"):
                raise UsageError("Claude 请求存在其他错误，未发送")
    if not matched:
        raise UsageError("未找到与本轮材料一致的 Claude 用户请求，未发送")


# ---------------------------------------------------------------- 轮次执行

def build_fallback_prompt(run_dir, state_data, seat, cur_round, cur_prompt):
    parts = ["（说明：之前的对话无法接续，下面把完整上下文重新提供给你。"
             "其中“你的回答”是你本人在前几轮给出的回答。请在此基础上回答本轮讨论稿。）\n"]
    for n in range(1, cur_round):
        rdir = os.path.join(run_dir, "round%d" % n)
        p = os.path.join(rdir, "prompt.md")
        a = os.path.join(rdir, answer_name(seat))
        record = state_data["rounds"].get(str(n), {}).get("seats", {}).get(seat, {})
        if record.get("status") != "ok":
            continue  # 不把未邀请该席或该席未成功参与的材料补给它
        ptxt = read_text(p)
        atxt = read_text(a)
        if not ptxt.strip() or not atxt.strip():
            raise UsageError("缺少可核实的历史原文，不能重建该席上下文")
        title = "第 1 轮任务书" if n == 1 else "第 %d 轮讨论稿" % n
        parts.append("===== %s =====\n%s\n" % (title, ptxt.strip()))
        parts.append("===== 你在第 %d 轮的回答 =====\n%s\n" % (n, atxt.strip()))
    parts.append("===== 第 %d 轮讨论稿（请回答这一部分）=====\n%s\n" % (cur_round, cur_prompt.strip()))
    return "\n".join(parts)


def seat_has_history(state_data, seat, upto_round):
    for n in range(1, upto_round):
        info = state_data.get("rounds", {}).get(str(n), {}).get("seats", {}).get(seat)
        if info and info.get("status") == "ok":
            return True
    return False


def run_seat(state, seat, round_no, rdir, prompt, workdir, timeout, model, mode, packet=None):
    bin_path = find_bin(seat)
    ans_path = os.path.join(rdir, answer_name(seat))
    rec = {"status": None, "started_at": now_iso(), "answer_file": ans_path}
    if not bin_path:
        rec.update(status="failed", error="找不到 %s 程序" % seat, elapsed_sec=0)
        _store(state, round_no, seat, rec, None)
        return
    out_base = os.path.join(rdir, seat)
    previous = state.data["seats"].get(seat, {}) if mode == "reply" else {}
    old_tid = previous.get("thread_id")
    rec.update(resumed=None if mode == "ask" else False, attempts=0, attempt_log=[])

    def invoke(kind, fn, *args):
        rec["attempts"] += 1
        result = fn(*args)
        rec["attempt_log"].append({"kind": kind, "status": result["status"],
                                   "elapsed_sec": result["elapsed"]})
        return result

    if seat == "claude":
        title = state.data.get("title", "讨论｜独立研判")
        res = invoke(mode, call_claude, bin_path, workdir, prompt, timeout, previous, title)
        if not res["sent"]:
            rec.update(attempts=0, attempt_log=[])
        rec["account"] = res["account"]
        if res["status"] == "timeout":
            rec["session_id"] = res["session_id"]
            rec["attempt_log"][0]["rc"] = res["rc"]
            if res["recoverable"]:
                rec["timeout_fingerprint"] = timeout_fingerprint(
                    state, round_no, res["session_id"], res["account"], prompt, packet)
    elif mode == "ask" or old_tid:
        res = invoke(mode, call_seat, seat, bin_path, prompt, workdir, out_base, timeout, model, old_tid)
    else:
        res = {"status": "session_missing", "error": "没有对话编号", "elapsed": 0}
    if mode == "reply":
        rec["resumed"] = bool(old_tid and res["status"] == "ok" and res["thread_id"] == old_tid)
        if not rec["resumed"]:
            rec["resume_error"] = res.get("error")
        # 仅在能确定原会话不存在时重建；额度、登录、超时、未知送达均不重发。
        if seat != "claude" and res["status"] == "session_missing":
            remaining = int(timeout - res["elapsed"])
            if remaining < 10:
                res.update(status="timeout", answer="", thread_id=None, rc=None, error="剩余时间不足，未重发")
            else:
                try:
                    full = build_fallback_prompt(state.run_dir, state.data, seat, round_no, prompt)
                except (OSError, UsageError, UnicodeError) as e:
                    res.update(status="history_missing", answer="", thread_id=None, rc=None,
                               error=summarize_error(str(e)))
                else:
                    write_text(out_base + ".fallback_prompt.txt", full)
                    res = invoke("fallback", call_seat, seat, bin_path, full, workdir,
                                 out_base + ".fallback", remaining, model)
                    res["elapsed"] = round(sum(a["elapsed_sec"] for a in rec["attempt_log"]), 1)
    finish_seat(state, round_no, seat, rec, res)


def finish_seat(state, round_no, seat, rec, res, *, recovery=False):
    ans_path = rec["answer_file"]
    if res["status"] == "ok":
        with open(ans_path, "x" if recovery else "w", encoding="utf-8") as f:
            f.write(res["answer"])
    elif not recovery and not (seat == "claude" and res["status"] == "timeout") and os.path.exists(ans_path):
        os.unlink(ans_path)  # 不留下旧的/不完整的答案
    rec.update(status=res["status"], elapsed_sec=res["elapsed"], usage=res.get("usage"),
               error=res.get("error"), thread_id=res.get("thread_id"),
               answer_chars=len(res["answer"].strip()) if res["status"] == "ok" else 0,
               finished_at=now_iso())
    _store(state, round_no, seat, rec, res.get("thread_id") if res["status"] == "ok" else None)


def _store(state, round_no, seat, rec, new_tid):
    def fn(d):
        r = d.setdefault("rounds", {}).setdefault(str(round_no), {"seats": {}})
        r.setdefault("seats", {})[seat] = rec
        if rec["status"] == "ok":
            s = d.setdefault("seats", {}).setdefault(seat, {})
            s["thread_id"] = new_tid
            s["updated_round"] = round_no
            if rec.get("account"):
                s["account"] = rec["account"]
    state.update(fn)


def recover_timeout(args, run_dir):
    """在与 ask/reply 共用的锁内，只补末轮的 Claude CLI 席。"""
    state = State(run_dir)
    number = state.max_round()
    info = state.data["rounds"].get(str(number), {})
    rec = info.get("seats", {}).get("claude", {})
    log = rec.get("attempt_log", [])
    mode = "ask" if number == 1 else "reply"
    if (not number or info.get("kind") != mode or info.get("manual") == "claude"
            or rec.get("status") != "timeout" or rec.get("attempts") != 1
            or len(log) != 1 or log[0].get("kind") != mode or log[0].get("status") != "timeout"):
        raise UsageError("末轮没有可首次恢复的 Claude CLI 超时，未发送")
    sid, account = rec.get("session_id"), rec.get("account")
    if (not rec.get("timeout_fingerprint") or not rec.get("finished_at") or type(log[0].get("rc")) is not int
            or not isinstance(log[0].get("elapsed_sec"), (int, float))
            or not isinstance(sid, str) or not re.fullmatch(UUID_RE, sid) or not account):
        raise UsageError("缺少可核实的纯技术超时记录，未发送")
    previous = state.data["seats"].get("claude", {})
    if number > 1 and (previous.get("thread_id") != sid or previous.get("account") != account):
        raise UsageError("续轮记录与原 Claude 会话或账号不符，未发送")

    workdir = state.data.get("workdir")
    rdir = os.path.join(run_dir, "round%d" % number)
    question = os.path.join(rdir, "prompt.md")
    answer = os.path.join(rdir, answer_name("claude"))
    if (not workdir or not os.path.isdir(workdir) or info.get("prompt_file") != question
            or rec.get("answer_file") != answer or os.path.islink(rdir)):
        raise UsageError("原工作目录或轮次不符，未发送")
    binary = find_bin("claude")
    if not binary:
        raise UsageError("找不到 Claude CLI，未发送")

    def reserve():
        # 登录态校验可能耗时，临发送再核对落盘材料、会话及迟到的答复。
        packet_path = os.path.join(rdir, "packet.json")
        if os.path.islink(question) or os.path.islink(packet_path):
            raise UsageError("本轮材料路径已变化，未发送")
        prompt = read_text(question)
        packet = json.loads(read_text(packet_path)) if os.path.exists(packet_path) else None
        if timeout_fingerprint(state, number, sid, account, prompt, packet) != rec["timeout_fingerprint"]:
            raise UsageError("原轮材料、范围或 Claude 配置目录已变化，未发送")
        try:
            check_claude_request(workdir, sid, prompt)
        except (OSError, ValueError, TypeError):
            raise UsageError("无法读取或核实 Claude 原会话，未发送") from None
        if os.path.lexists(answer) or rec.get("answer_chars") != 0:
            raise UsageError("本轮已有 Claude 答案记录，未发送")
        log.append({"kind": "recover-timeout", "status": "in_flight"})
        rec.update(status="in_flight", attempts=2, error=None, finished_at=None)
        del rec["timeout_fingerprint"]
        state.save()  # 先占用唯一机会。即使随后中断也不能再次发送。

    instruction = "请按本会话上一条用户请求和已有材料继续完成原任务，直接给出完整答复。不要使用工具或再次派发。"
    res = call_claude(binary, workdir, instruction, args.timeout,
                      {"account": account, "thread_id": sid}, None, before_send=reserve)
    if not res["sent"]:
        raise UsageError(res["error"])
    log[-1].update(status=res["status"], rc=res["rc"], elapsed_sec=res["elapsed"])
    res["elapsed"] = round(sum(a["elapsed_sec"] for a in log), 1)
    rec.update(resumed=res["status"] == "ok", resume_error=res.get("error"))
    finish_seat(state, number, "claude", rec, res, recovery=True)
    return round_summary(state, number, ["claude"])


def parse_only(val):
    if val is None:
        return list(SEATS)
    seats = [s.strip() for s in val.split(",") if s.strip()]
    bad = [s for s in seats if s not in SEATS]
    if bad or not seats:
        raise UsageError("--only 只能是 %s 的组合，收到：%s" % (",".join(SEATS), val))
    return list(dict.fromkeys(seats))


def read_packet(path, number):
    try:
        with open(os.path.expanduser(path), encoding="utf-8") as f:
            packet = json.load(f)
    except (OSError, ValueError) as e:
        raise UsageError("材料包无法读取：%s" % e)
    required = ("scope_id", "project_name", "project_root", "title", "material_revision", "message")
    if not isinstance(packet, dict) or any(not isinstance(packet.get(k), str) or not packet[k].strip()
                                          for k in required):
        raise UsageError("材料包必须包含非空字符串 " + ", ".join(required))
    root = os.path.expanduser(packet["project_root"])
    if not os.path.isabs(root) or not os.path.isdir(root) or "｜" not in packet["title"] or "\n" in packet["title"]:
        raise UsageError("材料目录需为已存在的绝对路径，标题使用 类型｜目标")
    packet["project_root"] = os.path.realpath(root)
    # 所有参与者收到同一份范围说明和问题正文。
    scope = {k: v for k, v in packet.items() if k != "message"}
    scope.update(round=number, max_rounds=3)
    prompt = "[本轮范围]\n" + json.dumps(scope, ensure_ascii=False, indent=2) + "\n\n" + packet["message"]
    return packet, prompt


def run_round(args, mode):
    run_dir = os.path.abspath(os.path.expanduser(args.run))
    if args.timeout <= 0:
        raise UsageError("--timeout 必须大于 0")
    if mode == "ask":
        os.makedirs(run_dir, mode=0o700, exist_ok=True)
    elif not os.path.isdir(run_dir):
        raise UsageError("请先 ask")
    lock = os.path.join(run_dir, ".sending")
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        raise UsageError("本目录有在途或未核实的调用，请先核对 .sending 和记录，勿重复发送")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(str(os.getpid()))
        if mode == "recover-timeout":
            return recover_timeout(args, run_dir)
        return _run_round(args, mode, run_dir)
    finally:
        os.unlink(lock)


def _run_round(args, mode, run_dir):
    state = State(run_dir)
    round_no = 1 if mode == "ask" else state.max_round() + 1
    packet = None
    if args.packet:
        packet, prompt = read_packet(args.packet, round_no)
    else:
        pf = os.path.abspath(os.path.expanduser(args.prompt_file))
        if not os.path.isfile(pf):
            raise UsageError("找不到任务书文件：%s" % pf)
        prompt = read_text(pf)
        if not prompt.strip():
            raise UsageError("任务书为空：%s" % pf)
    first = state.data["rounds"].get("1", {})
    last = state.data["rounds"].get(str(state.max_round()), {})
    seats = parse_only(args.only)
    if not args.only and last:
        if mode == "ask":
            raise UsageError("已有首轮记录。仅补跑失败席时请明确 --only")
        seats = [s for s, info in last["seats"].items() if info["status"] == "ok"]
        if not seats:
            raise UsageError("上轮没有可接续的脚本席位")
    manual = None if args.no_manual else (args.manual or last.get("manual"))
    if manual in seats or (first and "manual" in first and args.manual and manual != first.get("manual")):
        raise UsageError("手工席须与脚本席不同，不能在同一会诊中更换身份")
    if first and bool(packet) != bool(state.data.get("scope")):
        raise UsageError("同题须沿用首次材料格式")
    if packet:
        scope = {k: packet.get(k) for k in ("scope_id", "project_name", "project_root", "target_root")}
        if first and scope != state.data["scope"]:
            raise UsageError("同题项目、工作区或范围标识不匹配")
        state.data["scope"] = scope
        state.data["title"] = packet["title"]
    if mode == "ask":
        if state.max_round() > 1:
            raise UsageError("该运行目录已有第 %d 轮，不能再 ask；请用 reply 或换新运行目录" % state.max_round())
        old_prompt = os.path.join(run_dir, "round1", "prompt.md")
        if os.path.exists(old_prompt) and read_text(old_prompt) != prompt:
            raise UsageError("round1 已存在且任务书不同；如要补跑某席请用相同任务书，否则换新运行目录")
        if first and any(first["seats"].get(s, {}).get("status") in ("ok", "in_flight") for s in seats):
            raise UsageError("不能重复发送已成功或送达不明的席位")
        claude = first.get("seats", {}).get("claude", {})
        if "claude" in seats and (claude.get("status") == "timeout" or
                                   any(a["kind"] == "recover-timeout" for a in claude.get("attempt_log", []))):
            raise UsageError("Claude 超时后不能重发任务书。仅可按条件执行一次 recover-timeout")
        if args.workdir or packet or state.data.get("workdir"):
            workdir = os.path.abspath(os.path.expanduser(args.workdir or state.data.get("workdir") or packet["project_root"]))
            if not os.path.isdir(workdir):
                raise UsageError("--workdir 不是目录：%s" % workdir)
        else:
            workdir = os.path.join(run_dir, "workspace")
            os.makedirs(workdir, exist_ok=True)
        if state.data.get("workdir") and state.data["workdir"] != workdir:
            raise UsageError("该运行目录已记录不同的 workdir：%s" % state.data["workdir"])
        if packet and os.path.realpath(workdir) != packet["project_root"]:
            raise UsageError("材料包与 CLI 的执行目录不一致，请把业务项目另记为 target_root")
        def init(d):
            d["workdir"] = workdir
            for s in seats:
                m = getattr(args, s + "_model", None)
                seat = d.setdefault("seats", {}).setdefault(s, {})
                if m is not None or "model" not in seat:
                    seat["model"] = m
        state.update(init)
    else:
        if not os.path.exists(state.path) or state.max_round() < 1:
            raise UsageError("运行目录里没有 state.json 或第 1 轮，请先 ask")
        workdir = state.data.get("workdir")
        if not workdir or not os.path.isdir(workdir):
            raise UsageError("state.json 里的 workdir 不存在：%s" % workdir)

    rdir = os.path.join(run_dir, "round%d" % round_no)
    os.makedirs(rdir, exist_ok=True)
    write_text(os.path.join(rdir, "prompt.md"), prompt)
    if packet:
        atomic_write_json(os.path.join(rdir, "packet.json"), packet)

    skipped = {}
    to_run = []
    for s in seats:
        if mode == "reply" and not seat_has_history(state.data, s, round_no):
            skipped[s] = "该席此前从未成功回答，已跳过"
        else:
            to_run.append(s)

    def init_round(d):
        r = d.setdefault("rounds", {}).setdefault(str(round_no), {"seats": {}})
        r["kind"] = mode
        r["prompt_file"] = os.path.join(rdir, "prompt.md")
        r["started_at"] = now_iso()
        r["timeout_sec"] = args.timeout
        r["manual"] = manual
        for s in to_run:
            r.setdefault("seats", {})[s] = {"status": "in_flight"}
        for s, why in skipped.items():
            r.setdefault("seats", {})[s] = {"status": "skipped", "error": why}
    state.update(init_round)

    threads = []
    for s in to_run:
        model = state.data.get("seats", {}).get(s, {}).get("model")
        t = threading.Thread(target=_safe_run_seat,
                             args=(state, s, round_no, rdir, prompt, workdir, args.timeout, model, mode, packet),
                             daemon=True)
        t.start()
        threads.append(t)
    try:
        for t in threads:
            t.join()
    except KeyboardInterrupt:
        kill_all_active()
        raise

    return round_summary(state, round_no, seats)


def round_summary(state, round_no, seats):
    rinfo = state.data["rounds"][str(round_no)]
    summary = {"round": round_no, "run": state.run_dir, "workdir": state.data["workdir"], "seats": {}}
    succeeded = []
    for s in seats:
        info = rinfo.get("seats", {}).get(s, {})
        st = info.get("status")
        if st == "ok":
            succeeded.append(s)
        item = {"status": st, "elapsed_sec": info.get("elapsed_sec"),
                "answer_file": info.get("answer_file") if st == "ok" else None,
                "answer_chars": info.get("answer_chars"), "error": info.get("error")}
        if (rinfo["kind"] == "reply" or info.get("resumed")) and st != "skipped":
            item["resumed"] = info.get("resumed")
            item["resume_error"] = info.get("resume_error")
        if info.get("usage"):
            item["usage"] = info["usage"]
        item["attempts"] = info.get("attempts", 0)
        summary["seats"][s] = item
    summary.update(succeeded=succeeded, missing=[s for s in seats if s not in succeeded],
                   manual=rinfo.get("manual"), all_requested_cli_ok=len(succeeded) == len(seats))
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if len(succeeded) == len(seats) else (3 if succeeded else 1)


def _safe_run_seat(state, seat, round_no, rdir, *rest):
    try:
        run_seat(state, seat, round_no, rdir, *rest)
    except Exception as e:  # 一席内部出错不影响另一席
        rec = {"status": "failed", "error": summarize_error("脚本内部错误：%r" % e),
               "answer_file": os.path.join(rdir, answer_name(seat)), "finished_at": now_iso()}
        try:
            _store(state, round_no, seat, rec, None)
        except Exception:
            pass


# ---------------------------------------------------------------- 子命令

def cmd_check(args):
    """仅探测路径和可查的登录状态，不发模型请求或输出认证数据。"""
    output = {}
    for seat in parse_only(args.only):
        binary = find_bin(seat)
        row = output[seat] = {"found": bool(binary), "binary": binary}
        if not binary:
            continue
        try:
            if seat == "codex":
                r = run_proc([binary, "login", "status"], os.getcwd(), None, 20)
                text = (r["stdout"] + r["stderr"]).lower()
                row["logged_in"] = r["rc"] == 0 and "logged in" in text and "not logged in" not in text
            elif seat == "claude":
                row["logged_in"] = bool(claude_account(binary, os.getcwd()))
            else:
                row["note"] = "仅确认 agy 路径，尚未核实账号或额度"
        except OSError:
            row["error"] = "无法启动该 CLI"
    ready = all(item["found"] and item.get("logged_in", True) and "error" not in item
                for item in output.values())
    print(json.dumps({"seats": output, "ok": ready}, ensure_ascii=False, indent=2))
    return 0 if ready else 1


def cmd_bundle(args):
    run_dir = os.path.abspath(os.path.expanduser(args.run))
    if args.round is not None:
        round_no = args.round
    else:
        nums = []
        if os.path.isdir(run_dir):
            for name in os.listdir(run_dir):
                m = re.match(r"^round(\d+)$", name)
                if m and os.path.isdir(os.path.join(run_dir, name)):
                    nums.append(int(m.group(1)))
        if not nums:
            raise UsageError("运行目录里没有任何 roundN 目录：%s" % run_dir)
        round_no = max(nums)
    rdir = os.path.join(run_dir, "round%d" % round_no)
    if not os.path.isdir(rdir):
        raise UsageError("找不到 %s" % rdir)

    if os.path.exists(os.path.join(run_dir, ".sending")):
        raise UsageError("调用尚未结束，请等本轮收件后再汇总")
    info = State(run_dir).data["rounds"].get(str(round_no))
    if not info:
        raise UsageError("没有该轮的邀请记录，不能从目录猜测答题人")
    invited = {s: answer_name(s) for s in info["seats"] if s in SEATS}
    manual = info.get("manual")
    if manual in SEATS:
        invited[manual + "_seat"] = manual + "_seat.md"
    answers = {}
    for seat, filename in invited.items():
        if seat in info["seats"] and info["seats"][seat]["status"] != "ok":
            continue
        path = os.path.join(rdir, filename)
        if os.path.isfile(path) and not os.path.islink(path):
            txt = read_text(path).strip()
            if txt:
                answers[seat] = txt

    map_path = os.path.join(run_dir, "mapping.json")
    if os.path.exists(map_path):
        with open(map_path, "r", encoding="utf-8") as f:
            mapping = json.load(f)
    else:
        mapping = {}
    used = set(mapping.values())
    new = [s for s in invited if s not in mapping]
    random.SystemRandom().shuffle(new)
    for s in new:
        free = [c for c in CODES if c not in used]
        code = free[0] if free else "席%d" % (len(used) + 1)
        mapping[s] = code
        used.add(code)
    if new or not os.path.exists(map_path):
        atomic_write_json(map_path, mapping)

    def order_key(item):
        code = item[1]
        return (CODES.index(code) if code in CODES else len(CODES), code)

    lines = ["# 第 %d 轮匿名汇总" % round_no, "",
             "本轮邀请 %d 席，收到 %d 份回答。代号与席位的对应关系不在本文件中。" %
             (len(invited), len(answers)), ""]
    for seat, code in sorted(mapping.items(), key=order_key):
        if seat not in invited:
            continue
        lines.append("## %s" % code)
        lines.append("")
        if seat in answers:
            lines.append(answers[seat].strip())
        else:
            lines.append("（本轮无回答）")
        lines.append("")
    out_path = os.path.join(rdir, BUNDLE_NAME)
    write_text(out_path, "\n".join(lines))
    print(out_path)
    print("收到 %d/%d 份回答" % (len(answers), len(invited)))
    missing = sorted(set(invited) - set(answers))
    if missing:
        print("缺席：" + ", ".join(missing))
    return 0 if answers and not missing else (3 if answers else 1)


# ---------------------------------------------------------------- 入口

class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        sys.stderr.write("参数错误：%s\n" % message)
        sys.exit(2)


def main(argv=None):
    os.umask(0o077)
    p = Parser(prog="council.py", description="多模型讨论：按名单调用、续接、生成匿名汇总")
    sub = p.add_subparsers(dest="cmd", parser_class=Parser)
    sub.required = True
    check = sub.add_parser("check", help="检查选中 CLI 与可验证的登录状态，不调用模型")
    check.add_argument("--only", help="仅检查所需的 CLI，例如 claude,agy")
    a = sub.add_parser("ask", help="第 1 轮：按指定席位独立作答")
    a.add_argument("--workdir")
    a.add_argument("--codex-model")
    a.add_argument("--agy-model")
    r = sub.add_parser("reply", help="下一轮：接续对话继续讨论")
    for action in (a, r):
        action.add_argument("--run", required=True)
        source = action.add_mutually_exclusive_group(required=True)
        source.add_argument("--prompt-file", help="纯文本任务书")
        source.add_argument("--packet", help="可选的带资料范围和版本的 UTF-8 JSON")
        action.add_argument("--only", required=action is a, help="明确指定 CLI 名单，如 claude,agy。续轮默认仅上轮成功席")
        extra = action.add_mutually_exclusive_group()
        extra.add_argument("--manual", choices=SEATS, help="主持人另收的一席，写入 roundN/<席位>_seat.md")
        extra.add_argument("--no-manual", action="store_true", help="不含另行收取的席位")
        action.add_argument("--timeout", type=int, default=900)
    recovery = sub.add_parser("recover-timeout", help="核实末轮 Claude CLI 超时，仅在原会话继续一次")
    recovery.add_argument("--run", required=True)
    recovery.add_argument("--timeout", type=int, default=900)
    b = sub.add_parser("bundle", help="把某轮答案匿名打乱写成汇总")
    b.add_argument("--run", required=True)
    b.add_argument("--round", type=int)
    args = p.parse_args(argv)
    try:
        if args.cmd == "check":
            return cmd_check(args)
        if args.cmd in ("ask", "reply", "recover-timeout"):
            return run_round(args, args.cmd)
        if args.cmd == "bundle":
            return cmd_bundle(args)
    except (UsageError, OSError, ValueError) as e:
        sys.stderr.write("输入或文件错误：%s\n" % e)
        return 2
    except KeyboardInterrupt:
        kill_all_active()
        sys.stderr.write("已中断，子进程已清理\n")
        return 130
    return 2


if __name__ == "__main__":
    sys.exit(main())
