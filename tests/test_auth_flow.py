#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""认证与首次登录引导回归测试：所有外部网络与浏览器均使用本地桩替换。"""

import base64
import hashlib
import json
import os
import shutil
import socket
import struct
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import creality_checkin as cc  # noqa: E402
import auth_manager as am      # noqa: E402
import watch_goods as wg       # noqa: E402
import ui_server as us         # noqa: E402

fails = []


def check(name, cond):
    print(("PASS" if cond else "FAIL") + " - " + name)
    if not cond:
        fails.append(name)


_tmp = tempfile.mkdtemp(prefix="cc_auth_test_")
_orig_cfg_path = cc.CONFIG_PATH
_orig_log_path = cc.LOG_PATH
_orig_watch_cfg_path = us.WATCH_CFG_PATH
_orig_wg_state_path = wg.STATE_PATH
_orig_wg_log_path = wg.LOG_PATH
_orig_quiet_call = us.quiet_call
_orig_login_mgr = am.login_manager
_orig_auto_setup = us.maybe_auto_setup_tasks

cc.LOG_PATH = os.path.join(_tmp, "signin.log")
us.WATCH_CFG_PATH = os.path.join(_tmp, "goods_watch.json")
wg.STATE_PATH = os.path.join(_tmp, "watch_state.json")
wg.LOG_PATH = os.path.join(_tmp, "watch.log")
us.maybe_auto_setup_tasks = lambda: {"ok": True, "skipped": True}


def cleanup_all():
    cc.CONFIG_PATH = _orig_cfg_path
    cc.LOG_PATH = _orig_log_path
    us.WATCH_CFG_PATH = _orig_watch_cfg_path
    wg.STATE_PATH = _orig_wg_state_path
    wg.LOG_PATH = _orig_wg_log_path
    us.quiet_call = _orig_quiet_call
    am.login_manager = _orig_login_mgr
    us.maybe_auto_setup_tasks = _orig_auto_setup
    shutil.rmtree(_tmp, ignore_errors=True)


try:
    # 1. 占位符检测与 load_config 拒绝
    check("占位符识别 YOUR_MODEL_TOKEN_HERE", cc.is_placeholder("YOUR_MODEL_TOKEN_HERE"))
    check("占位符识别空串与通用 YOUR_*_HERE", cc.is_placeholder("") and cc.is_placeholder("your_custom_here"))
    check("真实凭证不被误判为占位符", not cc.is_placeholder("real_token_abc123"))

    placeholder_cfg = os.path.join(_tmp, "placeholder_config.json")
    with open(placeholder_cfg, "w", encoding="utf-8") as f:
        json.dump({"model_token": "YOUR_MODEL_TOKEN_HERE", "model_user_id": "YOUR_MODEL_USER_ID_HERE"}, f)
    cc.CONFIG_PATH = placeholder_cfg
    rejected = False
    try:
        cc.load_config()
    except SystemExit as exc:
        rejected = exc.code == 1
    check("load_config 拒绝示例模板占位符", rejected and us.cfg_or_none() is None)

    # 2. parse_credentials 多种输入格式解析
    tok, uid, err = am.parse_credentials(raw_cookie="foo=1; model_token=tok%2B123; model_user_id='u998877'; bar=2")
    check("解析 document.cookie（含 URL 编码与引号）", tok == "tok+123" and uid == "u998877" and not err)

    tok, uid, err = am.parse_credentials(raw_cookie="Cookie: model_user_id=uid_01; model_token=tok_01")
    check("解析 Cookie: 请求头格式", tok == "tok_01" and uid == "uid_01" and not err)

    tok, uid, err = am.parse_credentials(raw_cookie='{"model_token":"jt","model_user_id":"ju"}')
    check("解析 JSON 文本格式", tok == "jt" and uid == "ju" and not err)

    tok, uid, err = am.parse_credentials(model_token="dtok", model_user_id="duid")
    check("直接填写 token + uid", tok == "dtok" and uid == "duid" and not err)

    _, _, err_missing = am.parse_credentials(raw_cookie="model_token=only_tok")
    check("缺少 model_user_id 时报错", bool(err_missing))

    _, _, err_ph = am.parse_credentials(model_token="YOUR_MODEL_TOKEN_HERE", model_user_id="123456")
    check("拒绝占位符输入", bool(err_ph))

    _, _, err_crlf = am.parse_credentials(model_token="abc\r\ndef", model_user_id="123456")
    check("拒绝含换行符的非法输入", bool(err_crlf))

    # 3. save_credentials 与 clear_credentials 原子写入与字段保留
    save_cfg = os.path.join(_tmp, "save_config.json")
    ex_cfg = os.path.join(_tmp, "config.example.json")
    with open(ex_cfg, "w", encoding="utf-8") as f:
        json.dump({
            "model_token": "YOUR_MODEL_TOKEN_HERE",
            "model_user_id": "YOUR_MODEL_USER_ID_HERE",
            "device_id": "dev-fixed-1",
            "random_delay_minutes": 9,
        }, f)
    res_save = am.save_credentials("secret_tok_99", "user12345678", save_cfg, ex_cfg)
    with open(save_cfg, "r", encoding="utf-8") as f:
        saved = json.load(f)
    check("save_credentials 返回脱敏信息且不含 token",
          "secret_tok_99" not in json.dumps(res_save) and res_save.get("uid_masked") == "use****78")
    check("save_credentials 保留 device_id 与 random_delay_minutes",
          saved["model_token"] == "secret_tok_99" and saved["model_user_id"] == "user12345678"
          and saved["device_id"] == "dev-fixed-1" and saved["random_delay_minutes"] == 9)

    am.clear_credentials(save_cfg)
    with open(save_cfg, "r", encoding="utf-8") as f:
        cleared = json.load(f)
    check("clear_credentials 清空凭证但保留其他配置",
          cleared["model_token"] == "" and cleared["model_user_id"] == "" and cleared["device_id"] == "dev-fixed-1")

    # 4. extract_creality_cookies 域名过滤与优先级
    t, u = am.extract_creality_cookies([
        {"domain": ".evil-crealitycloud.cn", "name": "model_token", "value": "bad_tok", "expires": 9999999999},
        {"domain": ".crealitycloud.cn", "name": "model_token", "value": "sub_tok", "expires": 100},
        {"domain": "www.crealitycloud.cn", "name": "model_token", "value": "www_tok", "expires": 50},
        {"domain": ".crealitycloud.cn", "name": "model_user_id", "value": "uid_real", "expires": 200},
    ])
    check("Cookie 过滤掉非 crealitycloud.cn 域并优先 www 主域", t == "www_tok" and u == "uid_real")

    # 5. 纯标准库 RFC 6455 WebSocket _cdp_call 测试（标准帧、>125B 扩展帧、事件跳过、Ping->Pong）
    def ws_send_server_frame(conn, opcode, payload_bytes):
        hdr = bytearray([0x80 | (opcode & 0x0F)])
        ln = len(payload_bytes)
        if ln < 126:
            hdr.append(ln)
        elif ln < 65536:
            hdr.append(126)
            hdr.extend(struct.pack("!H", ln))
        else:
            hdr.append(127)
            hdr.extend(struct.pack("!Q", ln))
        conn.sendall(bytes(hdr) + payload_bytes)

    def ws_recv_client_frame(conn):
        b1, b2 = am._recv_exact(conn, 2)
        op = b1 & 0x0F
        ln = b2 & 0x7F
        if ln == 126:
            ln = struct.unpack("!H", am._recv_exact(conn, 2))[0]
        elif ln == 127:
            ln = struct.unpack("!Q", am._recv_exact(conn, 8))[0]
        mask = am._recv_exact(conn, 4) if (b2 & 0x80) else None
        pl = am._recv_exact(conn, ln) if ln else b""
        if mask:
            pl = bytes(b ^ mask[i % 4] for i, b in enumerate(pl))
        return op, pl

    ws_server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    ws_server.bind(("127.0.0.1", 0))
    ws_server.listen(2)
    ws_port = ws_server.getsockname()[1]
    pong_received = []

    def mock_cdp_ws_server():
        conn, _ = ws_server.accept()
        try:
            buf = b""
            while b"\r\n\r\n" not in buf:
                buf += conn.recv(4096)
            key = ""
            for line in buf.decode("latin-1").split("\r\n"):
                if line.lower().startswith("sec-websocket-key:"):
                    key = line.split(":", 1)[1].strip()
            accept = base64.b64encode(hashlib.sha1((key + am._WS_GUID).encode("ascii")).digest()).decode("ascii")
            conn.sendall((
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
            ).encode("ascii"))
            op, req_pl = ws_recv_client_frame(conn)
            req_obj = json.loads(req_pl.decode("utf-8"))
            # 先发送一条 CDP 异步事件
            ws_send_server_frame(conn, 0x1, json.dumps({"method": "Target.targetCreated", "params": {}}).encode("utf-8"))
            # 发送 Ping，验证客户端自动回复 Pong
            ws_send_server_frame(conn, 0x9, b"ping1")
            pong_op, pong_pl = ws_recv_client_frame(conn)
            pong_received.append((pong_op, pong_pl))
            # 发送超过 125 字节的 126 扩展长度帧响应
            big_value = "v" * 260
            resp_obj = {"id": req_obj["id"], "result": {"cookies": [
                {"domain": "www.crealitycloud.cn", "name": "model_token", "value": big_value},
                {"domain": "www.crealitycloud.cn", "name": "model_user_id", "value": "uid_ws"},
            ]}}
            ws_send_server_frame(conn, 0x1, json.dumps(resp_obj).encode("utf-8"))
        finally:
            conn.close()

    t_ws = threading.Thread(target=mock_cdp_ws_server, daemon=True)
    t_ws.start()
    cdp_resp = am._cdp_call(f"ws://127.0.0.1:{ws_port}/devtools/browser/test", "Storage.getCookies", timeout=3.0)
    t_ws.join(timeout=2.0)
    ws_server.close()
    got_cookies = (cdp_resp.get("result") or {}).get("cookies") or []
    check("_cdp_call 跳过异步事件、回复 Pong 并正确读取 >125B 扩展帧",
          pong_received == [(0xA, b"ping1")] and len(got_cookies) == 2 and len(got_cookies[0]["value"]) == 260)

    # 6. BrowserLoginManager 完整生命周期测试（全本地桩，不启真实浏览器）
    class FakeProc:
        def __init__(self, exit_after_polls=None):
            self.code = None
            self.terminated = False
            self.exit_after_polls = exit_after_polls
            self.polls = 0

        def poll(self):
            return self.code

        def terminate(self):
            self.terminated = True
            self.code = 0

        def wait(self, timeout=None):
            return 0

        def kill(self):
            self.code = -9

    # 6a. 正常登录：空 Cookie -> 无效 token 继续等待 -> 有效 token 验证保存 -> 自动关闭浏览器并清理临时目录
    cookie_batches = [
        [],
        [{"domain": "www.crealitycloud.cn", "name": "model_token", "value": "stale_tok"},
         {"domain": "www.crealitycloud.cn", "name": "model_user_id", "value": "uid_live"}],
        [{"domain": "www.crealitycloud.cn", "name": "model_token", "value": "good_tok"},
         {"domain": "www.crealitycloud.cn", "name": "model_user_id", "value": "uid_live"}],
    ]
    launched_dirs = []
    closed_ws = []
    saved_creds = []
    focused_calls = []
    fake_proc_ok = FakeProc()

    def fake_cookie_fetcher(ws_url):
        if cookie_batches:
            return cookie_batches.pop(0)
        return []

    def fake_launcher(exe, port, udd, url):
        launched_dirs.append(udd)
        return fake_proc_ok

    mgr = am.BrowserLoginManager(
        browser_finder=lambda: ("MockEdge", "mock-edge.exe"),
        launcher=fake_launcher,
        version_fetcher=lambda url, timeout=1.5: {"webSocketDebuggerUrl": "ws://127.0.0.1:9999/b"},
        cookie_fetcher=fake_cookie_fetcher,
        cdp_closer=lambda ws: (closed_ws.append(ws), setattr(fake_proc_ok, "code", 0)),
        window_focuser=lambda proc, ws: focused_calls.append((proc, ws)),
        poll_interval=0.02,
        cdp_ready_timeout=1.0,
    )
    r_start = mgr.start(
        verify_fn=lambda t, u: {"ok": True} if t == "good_tok" else {"ok": False, "kind": "token"},
        on_success=lambda t, u: saved_creds.append((t, u)),
        timeout=5.0,
    )
    deadline = time.time() + 3.0
    while mgr.snapshot()["state"] in am.BrowserLoginManager.ACTIVE_STATES and time.time() < deadline:
        time.sleep(0.02)
    snap_ok = mgr.snapshot()
    check("BrowserLoginManager 成功捕获 Cookie、忽略旧 token 并自动完成",
          r_start["ok"] and snap_ok["state"] == "succeeded" and saved_creds == [("good_tok", "uid_live")])
    check("启动等待登录时自动触发窗口前置",
          len(focused_calls) >= 1 and focused_calls[0][1] == "ws://127.0.0.1:9999/b")
    check("登录成功后通过 CDP 关闭浏览器并清理临时目录",
          bool(closed_ws) and bool(launched_dirs) and not os.path.exists(launched_dirs[0]))

    # 6b. 用户主动关闭浏览器窗口 -> cancelled
    fake_proc_closed = FakeProc()
    mgr_closed = am.BrowserLoginManager(
        browser_finder=lambda: ("MockEdge", "mock-edge.exe"),
        launcher=lambda exe, port, udd, url: fake_proc_closed,
        version_fetcher=lambda url, timeout=1.5: {"webSocketDebuggerUrl": "ws://127.0.0.1:9999/c"},
        cookie_fetcher=lambda ws: (setattr(fake_proc_closed, "code", 0) or []),
        cdp_closer=lambda ws: None,
        window_focuser=lambda proc, ws: None,
        poll_interval=0.02,
        cdp_ready_timeout=1.0,
    )
    mgr_closed.start(verify_fn=lambda t, u: {"ok": True}, on_success=lambda t, u: None, timeout=5.0)
    deadline = time.time() + 2.0
    while mgr_closed.snapshot()["state"] in am.BrowserLoginManager.ACTIVE_STATES and time.time() < deadline:
        time.sleep(0.02)
    check("用户关闭登录窗口时状态转为 cancelled", mgr_closed.snapshot()["state"] == "cancelled")

    # 6c. 重复点击再次前置已有登录窗口 + 显式 cancel()
    fake_proc_cancel = FakeProc()
    recall_focused = []
    mgr_cancel = am.BrowserLoginManager(
        browser_finder=lambda: ("MockEdge", "mock-edge.exe"),
        launcher=lambda exe, port, udd, url: fake_proc_cancel,
        version_fetcher=lambda url, timeout=1.5: {"webSocketDebuggerUrl": "ws://127.0.0.1:9999/d"},
        cookie_fetcher=lambda ws: [],
        cdp_closer=lambda ws: setattr(fake_proc_cancel, "code", 0),
        window_focuser=lambda proc, ws: recall_focused.append((proc, ws)),
        poll_interval=0.05,
        cdp_ready_timeout=1.0,
    )
    mgr_cancel.start(verify_fn=lambda t, u: {"ok": True}, on_success=lambda t, u: None, timeout=5.0)
    deadline = time.time() + 2.0
    while mgr_cancel.snapshot()["state"] != "waiting_login" and time.time() < deadline:
        time.sleep(0.02)
    r_recall = mgr_cancel.start(verify_fn=lambda t, u: {"ok": True}, on_success=lambda t, u: None, timeout=5.0)
    check("等待态重复调用 start() 返回 already_running 并再次前置窗口",
          r_recall.get("ok") and r_recall.get("already_running") is True and len(recall_focused) >= 2)
    snap_cancel = mgr_cancel.cancel()
    check("显式 cancel() 正常中止等待会话", snap_cancel["state"] == "cancelled")
    am._default_window_focuser(FakeProc(), "")
    check("_default_window_focuser 对无 pid 桩对象安全返回", True)

    # 7. ui_server 认证状态与同源校验
    ui_cfg_path = os.path.join(_tmp, "ui_config.json")
    cc.CONFIG_PATH = ui_cfg_path
    us._cache.clear()
    am.login_manager = am.BrowserLoginManager(browser_finder=lambda: (None, None))

    st_no_cfg = us.get_auth_status()
    check("无 config.json 时返回 authenticated=False 且 reason=no_config",
          not st_no_cfg["authenticated"] and st_no_cfg["reason"] == "no_config")

    mock_mode = {"mode": "ok"}

    def fake_quiet_call(cfg, path, payload=None, method="POST"):
        if mock_mode["mode"] == "expired":
            return {"code": cc.CODE_INVALID_TOKEN, "msg": "token expired"}
        if mock_mode["mode"] == "network":
            return {"code": -1, "msg": "timeout"}
        return {"code": 0, "result": {"hasDid": False, "lastCheckin": {"continueStep": 3}}}

    us.quiet_call = fake_quiet_call

    r_manual = us.do_auth_manual_login(raw_cookie="model_token=manual_tok_xyz; model_user_id=uid_987654")
    st_after = us.get_auth_status(force_check=True)
    check("手动登录成功、状态变为 authenticated=True 且响应不含 token",
          r_manual["ok"] and st_after["authenticated"] and "manual_tok_xyz" not in json.dumps(st_after))

    # 7b. 登录链路消除 DUID 漂移：verify_credentials 复用传入 device_id，
    #     do_auth_manual_login 的校验阶段与落盘 config.json 使用完全一致的 device_id
    duid_probe = {}

    def capture_quiet_call(cfg, path, payload=None, method="POST", extra_headers=None):
        if path == cc.API_CHECK:
            duid_probe["device_id"] = cfg.get("device_id")
            duid_probe["header_duid"] = cc.build_headers(cfg, method="POST", path=path)["__CXY_DUID_"]
        return {"code": 0, "result": {"hasDid": False}}

    us.quiet_call = capture_quiet_call
    res_verified = am.verify_credentials("tok_dev_pin", "uid_dev_pin", capture_quiet_call,
                                         device_id="fixed-dev")
    check("verify_credentials 复用传入 device_id 并以其发送 __CXY_DUID_",
          res_verified.get("ok") is True
          and duid_probe.get("device_id") == "fixed-dev"
          and duid_probe.get("header_duid") == "fixed-dev")

    manual_cfg_path = os.path.join(_tmp, "manual_duid_cfg.json")
    cc.CONFIG_PATH = manual_cfg_path
    us._cache.clear()
    duid_probe.clear()
    r_duid = us.do_auth_manual_login(model_token="tok_manual_dev", model_user_id="uid_manual_dev")
    with open(manual_cfg_path, "r", encoding="utf-8") as f:
        saved_manual = json.load(f)
    saved_dev_id = saved_manual.get("device_id")
    check("do_auth_manual_login 校验阶段与落盘 config.json 的 device_id 完全一致（无 DUID 漂移）",
          r_duid.get("ok") is True
          and bool(duid_probe.get("device_id"))
          and duid_probe.get("header_duid") == duid_probe.get("device_id")
          and saved_dev_id == duid_probe.get("device_id")
          and saved_manual.get("model_user_id") == "uid_manual_dev")

    # 已有持久化 device_id 的账号重复登录：必须沿用旧指纹而不是重新随机
    prior_dev = saved_dev_id
    duid_probe.clear()
    us._cache.clear()
    us.do_auth_manual_login(model_token="tok_manual_dev2", model_user_id="uid_manual_dev")
    with open(manual_cfg_path, "r", encoding="utf-8") as f:
        after_relogin = json.load(f)
    check("已有 device_id 的账号重新登录时沿用原持久化指纹",
          duid_probe.get("device_id") == prior_dev
          and after_relogin.get("device_id") == prior_dev
          and after_relogin.get("model_token") == "tok_manual_dev2")

    # 还原 config 路径与桩，避免影响后续退出登录清理断言
    cc.CONFIG_PATH = ui_cfg_path
    us.quiet_call = fake_quiet_call

    mock_mode["mode"] = "expired"
    st_expired = us.get_auth_status(force_check=True)
    check("凭证失效时返回 authenticated=False 且 reason=expired",
          not st_expired["authenticated"] and st_expired["reason"] == "expired")

    mock_mode["mode"] = "network"
    st_net = us.get_auth_status(force_check=True)
    check("网络异常但存在配置时保持 authenticated=True 避免误退",
          st_net["authenticated"] and st_net["network_error"])

    for p, content in (
        (us.WATCH_CFG_PATH, '{"targets":[{"id":"x","name":"demo"}]}'),
        (wg.STATE_PATH, '{"x":{"bought":true}}'),
        (cc.LOG_PATH, "sample signin log\n"),
        (wg.LOG_PATH, "sample watch log\n"),
    ):
        with open(p, "w", encoding="utf-8") as f:
            f.write(content)

    r_logout = us.do_auth_logout()
    purged_paths = (ui_cfg_path, us.WATCH_CFG_PATH, wg.STATE_PATH, cc.LOG_PATH, wg.LOG_PATH)
    check("退出登录自动删除凭证、监控配置、状态与日志",
          r_logout["ok"] and all(not os.path.exists(p) for p in purged_paths))
    st_out = us.get_auth_status(force_check=True)
    check("退出登录后状态回到 no_config 且不重新生成日志或监控配置",
          not st_out["authenticated"] and st_out["reason"] == "no_config"
          and not os.path.exists(cc.LOG_PATH) and not os.path.exists(us.WATCH_CFG_PATH))

    valid_headers = {
        "Host": "127.0.0.1:8765", "Origin": "http://127.0.0.1:8765",
        "Sec-Fetch-Site": "same-origin", "Content-Type": "application/json",
    }
    check("认证同源校验放行合法请求", us.same_origin_request_error(valid_headers, 8765, "账户认证") is None)
    for k, v in (("Host", "evil.example"), ("Origin", "http://evil.example"), ("Sec-Fetch-Site", "cross-site"), ("Content-Type", "text/plain")):
        bad_h = dict(valid_headers)
        bad_h[k] = v
        check("认证同源校验拒绝伪造 " + k, us.same_origin_request_error(bad_h, 8765, "账户认证") is not None)

finally:
    cleanup_all()

print()
if fails:
    print("结果：失败 %d 项：%s" % (len(fails), "; ".join(fails)))
    sys.exit(1)
print("结果：认证与首次登录引导测试全部通过")
sys.exit(0)
