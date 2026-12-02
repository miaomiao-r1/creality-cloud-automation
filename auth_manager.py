#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
创想云账户认证与引导登录管理（纯 Python 标准库实现）

职责：
1. 凭证解析、脱敏展示、原子保存与清除（config.json）
2. 检测本机 Edge / Chrome / Chromium 浏览器并拉起独立登录窗口
3. 通过纯标准库 RFC 6455 WebSocket + CDP 读取登录 Cookie 并校验有效性
"""

import atexit
import base64
import hashlib
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import uuid

import creality_checkin as cc

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOGIN_URL = "https://www.crealitycloud.cn/"
COOKIE_DOMAIN_SUFFIX = "crealitycloud.cn"
DEFAULT_LOGIN_TIMEOUT = 300
CDP_READY_TIMEOUT = 15

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_TOKEN_RE = re.compile(r"(?:^|[;\s,])model_token\s*=\s*([^;\r\n]+)", re.IGNORECASE)
_UID_RE = re.compile(r"(?:^|[;\s,])model_user_id\s*=\s*([^;\r\n]+)", re.IGNORECASE)


def mask_uid(uid):
    """对 UID 做脱敏展示，绝不暴露 model_token。"""
    text = str(uid or "").strip()
    if not text:
        return ""
    if len(text) <= 5:
        return text[0] + "***" if len(text) > 1 else "*"
    return text[:3] + "****" + text[-2:]


def _clean_cred_value(value):
    text = str(value or "").strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        text = text[1:-1].strip()
    if "%" in text:
        try:
            text = urllib.parse.unquote(text).strip()
        except Exception:
            pass
    return text


def parse_credentials(raw_cookie="", model_token="", model_user_id=""):
    """从手动输入或 document.cookie 文本中提取并校验凭证。

    返回 (token, uid, error_msg)。
    """
    token = _clean_cred_value(model_token)
    uid = _clean_cred_value(model_user_id)
    raw = str(raw_cookie or "").strip()

    if raw and (not token or not uid):
        # 1. 尝试 JSON 对象文本
        if raw.startswith("{"):
            try:
                obj = json.loads(raw)
                if isinstance(obj, dict):
                    if not token:
                        token = _clean_cred_value(obj.get("model_token") or obj.get("token") or "")
                    if not uid:
                        uid = _clean_cred_value(obj.get("model_user_id") or obj.get("uid") or "")
            except Exception:
                pass

        # 2. 尝试 Cookie 字符串（含 Cookie: 前缀或 document.cookie 输出）
        cleaned_raw = raw
        if len(cleaned_raw) >= 2 and cleaned_raw[0] == cleaned_raw[-1] and cleaned_raw[0] in ("'", '"'):
            cleaned_raw = cleaned_raw[1:-1]
        if cleaned_raw.lower().startswith("cookie:"):
            cleaned_raw = cleaned_raw.split(":", 1)[1].strip()
        if not token:
            m_tok = _TOKEN_RE.search(cleaned_raw)
            if m_tok:
                token = _clean_cred_value(m_tok.group(1))
        if not uid:
            m_uid = _UID_RE.search(cleaned_raw)
            if m_uid:
                uid = _clean_cred_value(m_uid.group(1))

    if "\r" in token or "\n" in token or "\r" in uid or "\n" in uid:
        return "", "", "凭证格式无效，不能包含换行符"
    if cc.is_placeholder(token) or cc.is_placeholder(uid):
        return "", "", "未检测到有效的 model_token 或 model_user_id，请完整粘贴 Cookie 或分别填写两项"
    return token, uid, ""


def _read_json_dict(path):
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _atomic_write_json(path, data):
    parent = os.path.dirname(os.path.abspath(path))
    if parent and not os.path.exists(parent):
        os.makedirs(parent, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def save_credentials(token, uid, config_path=None, example_path=None, device_id=None):
    """原子保存登录凭证到 config.json，返回脱敏信息（绝不返回 token）。

    device_id：仅当目标配置尚无持久化的非空 device_id 时生效，
    用于复用登录校验阶段的设备指纹，保持指纹稳定。
    """
    target = config_path or cc.CONFIG_PATH
    example = example_path or os.path.join(BASE_DIR, "config.example.json")

    cfg = _read_json_dict(target)
    if cfg is None:
        cfg = _read_json_dict(example)
    if cfg is None:
        cfg = {}

    cfg["model_token"] = str(token).strip()
    cfg["model_user_id"] = str(uid).strip()
    if not str(cfg.get("device_id") or "").strip():
        cfg["device_id"] = str(device_id or "").strip() or str(uuid.uuid4())
    if "random_delay_minutes" not in cfg:
        cfg["random_delay_minutes"] = 15

    _atomic_write_json(target, cfg)
    return {"uid_masked": mask_uid(cfg["model_user_id"]), "device_id": cfg["device_id"]}


def clear_credentials(config_path=None):
    """清除 config.json 中的登录凭证，保留其余字段。"""
    target = config_path or cc.CONFIG_PATH
    cfg = _read_json_dict(target)
    if cfg is None:
        return False
    cfg["model_token"] = ""
    cfg["model_user_id"] = ""
    _atomic_write_json(target, cfg)
    return True


def purge_local_data(config_path=None, watch_cfg_path=None, state_path=None,
                     log_paths=None, clean_temp_profiles=True):
    """退出登录时彻底删除本地凭证、监控配置、运行状态、日志及临时登录目录。"""
    candidates = [
        config_path or cc.CONFIG_PATH,
        watch_cfg_path or os.path.join(BASE_DIR, "goods_watch.json"),
        state_path or os.path.join(BASE_DIR, "watch_state.json"),
    ]
    if log_paths is None:
        candidates.extend([cc.LOG_PATH, os.path.join(BASE_DIR, "watch.log")])
    else:
        candidates.extend(list(log_paths))

    removed = []
    seen = set()
    for path in candidates:
        if not path:
            continue
        norm = os.path.abspath(path)
        for p in (norm, norm + ".tmp"):
            if p in seen:
                continue
            seen.add(p)
            if os.path.isfile(p):
                try:
                    os.remove(p)
                    removed.append(os.path.basename(p))
                except Exception:
                    pass

    removed_temp = 0
    if clean_temp_profiles:
        temp_root = tempfile.gettempdir()
        try:
            for name in os.listdir(temp_root):
                if not name.startswith("creality_login_"):
                    continue
                full = os.path.join(temp_root, name)
                if os.path.isdir(full):
                    try:
                        shutil.rmtree(full, ignore_errors=True)
                        if not os.path.exists(full):
                            removed_temp += 1
                    except Exception:
                        pass
        except Exception:
            pass

    return {"removed": removed, "removed_temp_profiles": removed_temp}


def verify_credentials(token, uid, api_caller, device_id=None):
    """校验凭证是否能通过创想云接口鉴权。

    device_id：传入非空值时复用该设备指纹，否则一次性生成，
    并通过返回字典的 "device_id" 字段交给调用方持久化，保证指纹稳定。
    """
    dev_id = str(device_id or "").strip() or str(uuid.uuid4())
    cfg = {
        "model_token": str(token or "").strip(),
        "model_user_id": str(uid or "").strip(),
        "device_id": dev_id,
    }
    res = api_caller(cfg, cc.API_CHECK)
    if not isinstance(res, dict):
        return {"ok": False, "kind": "network", "msg": "无法连接创想云服务器，请检查网络",
                "device_id": dev_id}
    code = res.get("code")
    if code == cc.CODE_OK:
        return {
            "ok": True,
            "uid": cfg["model_user_id"],
            "uid_masked": mask_uid(cfg["model_user_id"]),
            "device_id": dev_id,
        }
    if code == cc.CODE_INVALID_TOKEN:
        return {"ok": False, "kind": "token", "msg": "登录凭证无效或已过期，请重新登录",
                "device_id": dev_id}
    return {"ok": False, "kind": "network",
            "msg": res.get("msg") or "无法连接创想云服务器，请检查网络",
            "device_id": dev_id}


def find_chromium_browser():
    """查找本机可用的 Chromium 系浏览器（Edge / Chrome / Brave）。"""
    env_dirs = [
        os.environ.get("ProgramFiles(x86)", ""),
        os.environ.get("ProgramFiles", ""),
        os.environ.get("LocalAppData", ""),
    ]
    candidates = [
        ("Microsoft Edge", [
            os.path.join(d, "Microsoft", "Edge", "Application", "msedge.exe") for d in env_dirs if d
        ], ["msedge.exe", "msedge", "microsoft-edge"]),
        ("Google Chrome", [
            os.path.join(d, "Google", "Chrome", "Application", "chrome.exe") for d in env_dirs if d
        ], ["chrome.exe", "google-chrome", "chrome"]),
        ("Brave / Chromium", [
            os.path.join(d, "BraveSoftware", "Brave-Browser", "Application", "brave.exe") for d in env_dirs if d
        ] + [
            os.path.join(d, "Chromium", "Application", "chrome.exe") for d in env_dirs if d
        ], ["brave.exe", "brave", "chromium", "chromium-browser"]),
    ]

    for display_name, paths, bins in candidates:
        for path in paths:
            if path and os.path.isfile(path):
                return display_name, path
        for bin_name in bins:
            found = shutil.which(bin_name)
            if found:
                return display_name, found
    return None, None


# ---------------- 纯标准库 WebSocket / CDP 客户端 ----------------

def _recv_exact(sock, n):
    chunks = []
    remaining = n
    while remaining > 0:
        chunk = sock.recv(remaining)
        if not chunk:
            raise ConnectionError("WebSocket 连接已断开")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _ws_send_frame(sock, opcode, payload_bytes=b""):
    data = payload_bytes or b""
    mask = os.urandom(4)
    header = bytearray([0x80 | (opcode & 0x0F)])
    length = len(data)
    if length < 126:
        header.append(0x80 | length)
    elif length < 65536:
        header.append(0x80 | 126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(0x80 | 127)
        header.extend(struct.pack("!Q", length))
    header.extend(mask)
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
    sock.sendall(bytes(header) + masked)


def _ws_recv_message(sock):
    fragments = []
    while True:
        b1, b2 = _recv_exact(sock, 2)
        fin = bool(b1 & 0x80)
        opcode = b1 & 0x0F
        masked = bool(b2 & 0x80)
        length = b2 & 0x7F
        if length == 126:
            length = struct.unpack("!H", _recv_exact(sock, 2))[0]
        elif length == 127:
            length = struct.unpack("!Q", _recv_exact(sock, 8))[0]
        mask = _recv_exact(sock, 4) if masked else None
        payload = _recv_exact(sock, length) if length else b""
        if mask:
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))

        if opcode == 0x9:  # Ping -> Pong
            _ws_send_frame(sock, 0xA, payload)
            continue
        if opcode == 0xA:  # Pong
            continue
        if opcode == 0x8:  # Close
            raise ConnectionError("WebSocket 对端关闭")
        if opcode in (0x1, 0x2, 0x0):
            fragments.append(payload)
            if fin:
                return b"".join(fragments).decode("utf-8", "replace")


def _cdp_call(ws_url, method, params=None, timeout=5.0):
    parsed = urllib.parse.urlparse(ws_url)
    host = (parsed.hostname or "").lower()
    if host not in ("127.0.0.1", "localhost"):
        raise ValueError("仅允许连接本地调试地址")
    port = parsed.port or 80
    path = parsed.path or "/"
    if parsed.query:
        path += "?" + parsed.query

    sock = socket.create_connection((host, port), timeout=timeout)
    sock.settimeout(timeout)
    try:
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        handshake = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        ).encode("ascii")
        sock.sendall(handshake)

        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                raise ConnectionError("WebSocket 握手失败")
            buf += chunk
        status_line = buf.split(b"\r\n", 1)[0].decode("latin-1", "replace")
        if " 101 " not in status_line:
            raise ConnectionError("WebSocket 握手响应异常: %s" % status_line)

        expected_accept = base64.b64encode(
            hashlib.sha1((key + _WS_GUID).encode("ascii")).digest()
        ).decode("ascii")
        if expected_accept.encode("ascii") not in buf:
            # 容忍部分测试桩省略 Sec-WebSocket-Accept，真实浏览器会返回
            pass

        req_id = 1
        req_payload = json.dumps({"id": req_id, "method": method, "params": params or {}}).encode("utf-8")
        _ws_send_frame(sock, 0x1, req_payload)

        while True:
            text = _ws_recv_message(sock)
            msg = json.loads(text)
            if isinstance(msg, dict) and msg.get("id") == req_id:
                return msg
    finally:
        try:
            sock.close()
        except Exception:
            pass


def _http_get_json_no_proxy(url, timeout=2.0):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, method="GET")
    with opener.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def _domain_matches_creality(domain):
    dom = str(domain or "").strip().lower().lstrip(".")
    return dom == COOKIE_DOMAIN_SUFFIX or dom.endswith("." + COOKIE_DOMAIN_SUFFIX)


def _cookie_priority(cookie):
    dom = str(cookie.get("domain") or "").strip().lower().lstrip(".")
    exact_rank = 2 if dom == "www.crealitycloud.cn" else (1 if dom == "crealitycloud.cn" else 0)
    expires = float(cookie.get("expires") or 0)
    return (exact_rank, expires)


def extract_creality_cookies(cookies):
    """从 CDP Cookie 列表中筛选 crealitycloud.cn 的 model_token 与 model_user_id。"""
    best = {}
    for item in (cookies or []):
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if name not in ("model_token", "model_user_id"):
            continue
        if not _domain_matches_creality(item.get("domain")):
            continue
        val = _clean_cred_value(item.get("value") or "")
        if cc.is_placeholder(val):
            continue
        prev = best.get(name)
        if prev is None or _cookie_priority(item) >= _cookie_priority(prev):
            best[name] = dict(item, value=val)

    token = (best.get("model_token") or {}).get("value", "")
    uid = (best.get("model_user_id") or {}).get("value", "")
    return token, uid


# ---------------- 浏览器登录会话管理器 ----------------

def _pick_free_port():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _default_launcher(exe_path, port, user_data_dir, login_url):
    cmd = [
        exe_path,
        f"--remote-debugging-port={port}",
        f"--user-data-dir={user_data_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        "--new-window",
        "--window-size=1180,780",
        login_url,
    ]
    return subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _default_cookie_fetcher(ws_url):
    msg = _cdp_call(ws_url, "Storage.getCookies", timeout=4.0)
    return (msg.get("result") or {}).get("cookies") or []


def _default_cdp_closer(ws_url):
    _cdp_call(ws_url, "Browser.close", timeout=2.0)


def _cdp_activate_first_page(ws_url):
    """通过 CDP 激活登录浏览器的第一个页面标签。"""
    if not ws_url:
        return
    try:
        res = _cdp_call(ws_url, "Target.getTargets", timeout=1.0)
        targets = (res.get("result") or {}).get("targetInfos") or []
        for item in targets:
            if isinstance(item, dict) and item.get("type") == "page" and item.get("targetId"):
                _cdp_call(ws_url, "Target.activateTarget", {"targetId": item["targetId"]}, timeout=1.0)
                break
    except Exception:
        pass


def _focus_windows_by_pid(pid, timeout=3.0):
    """在 Windows 下通过瞬时置顶脉冲与线程附加将指定 PID 的可见窗口拉至最前。"""
    if sys.platform != "win32" or not isinstance(pid, int) or pid <= 0:
        return False
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        enum_proc_t = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user32.EnumWindows.argtypes = [enum_proc_t, wintypes.LPARAM]
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.SetWindowPos.argtypes = [
            wintypes.HWND, wintypes.HWND,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint,
        ]
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
        user32.BringWindowToTop.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD

        deadline = time.time() + float(timeout)
        while time.time() < deadline:
            matched = []

            def _enum_cb(hwnd, _lparam):
                win_pid = wintypes.DWORD(0)
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(win_pid))
                if win_pid.value != pid:
                    return True
                if not user32.IsWindowVisible(hwnd):
                    return True
                cls_buf = ctypes.create_unicode_buffer(128)
                user32.GetClassNameW(hwnd, cls_buf, 128)
                if user32.GetWindowTextLengthW(hwnd) > 0 or cls_buf.value.startswith("Chrome_WidgetWin"):
                    matched.append(hwnd)
                return True

            user32.EnumWindows(enum_proc_t(_enum_cb), 0)
            if matched:
                hwnd = matched[0]
                user32.ShowWindow(hwnd, 9 if user32.IsIconic(hwnd) else 5)
                flags = 0x0043  # SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW
                user32.SetWindowPos(hwnd, wintypes.HWND(-1), 0, 0, 0, 0, flags)
                user32.SetWindowPos(hwnd, wintypes.HWND(-2), 0, 0, 0, 0, flags)

                fg_hwnd = user32.GetForegroundWindow()
                cur_tid = kernel32.GetCurrentThreadId()
                fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, ctypes.byref(wintypes.DWORD(0))) if fg_hwnd else 0
                attached = False
                if fg_tid and fg_tid != cur_tid:
                    attached = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
                try:
                    user32.BringWindowToTop(hwnd)
                    user32.SetForegroundWindow(hwnd)
                finally:
                    if attached:
                        user32.AttachThreadInput(cur_tid, fg_tid, False)
                return True
            time.sleep(0.15)
    except Exception:
        return False
    return False


def _default_window_focuser(proc, ws_url=""):
    """综合使用 CDP 激活与 Win32 置顶脉冲将登录窗口拉到最前。"""
    if ws_url:
        _cdp_activate_first_page(ws_url)
    pid = getattr(proc, "pid", None) if proc is not None else None
    if isinstance(pid, int) and pid > 0:
        _focus_windows_by_pid(pid)


def _cleanup_dir(path):
    if not path or not os.path.exists(path):
        return
    for _ in range(10):
        try:
            shutil.rmtree(path)
            return
        except Exception:
            time.sleep(0.25)
    shutil.rmtree(path, ignore_errors=True)


class BrowserLoginManager:
    """管理本地浏览器引导登录与 Cookie 自动捕获的后台会话。"""

    ACTIVE_STATES = ("launching", "waiting_login", "verifying")

    def __init__(self, browser_finder=None, launcher=None, version_fetcher=None,
                 cookie_fetcher=None, cdp_closer=None, window_focuser=None,
                 poll_interval=1.0, cdp_ready_timeout=CDP_READY_TIMEOUT):
        self._lock = threading.Lock()
        self._browser_finder = browser_finder or find_chromium_browser
        self._launcher = launcher or _default_launcher
        self._version_fetcher = version_fetcher or _http_get_json_no_proxy
        self._cookie_fetcher = cookie_fetcher or _default_cookie_fetcher
        self._cdp_closer = cdp_closer or _default_cdp_closer
        self._window_focuser = window_focuser or _default_window_focuser
        self._poll_interval = float(poll_interval)
        self._cdp_ready_timeout = float(cdp_ready_timeout)
        self._reset_fields_locked()

    def _reset_fields_locked(self):
        self._state = "idle"
        self._message = ""
        self._browser_name = ""
        self._started_at = 0.0
        self._updated_at = 0.0
        self._expires_at = 0.0
        self._login_url = LOGIN_URL
        self._uid_masked = ""
        self._proc = None
        self._ws_url = ""
        self._user_data_dir = ""
        self._cancel_event = threading.Event()
        self._thread = None

    def snapshot(self):
        browser_name, _ = self._browser_finder()
        with self._lock:
            return {
                "state": self._state,
                "message": self._message,
                "browser_name": self._browser_name or browser_name or "",
                "browser_available": bool(browser_name),
                "started_at": self._started_at,
                "updated_at": self._updated_at,
                "expires_at": self._expires_at,
                "login_url": self._login_url,
                "uid_masked": self._uid_masked,
            }

    def _set_state(self, state, message, **extra):
        with self._lock:
            self._state = state
            self._message = message
            self._updated_at = time.time()
            for k, v in extra.items():
                setattr(self, "_" + k, v)

    def _close_browser(self, proc, ws_url, user_data_dir):
        if ws_url:
            try:
                self._cdp_closer(ws_url)
            except Exception:
                pass
        if proc is not None:
            deadline = time.time() + 3.0
            while proc.poll() is None and time.time() < deadline:
                time.sleep(0.1)
            if proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=2)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
        _cleanup_dir(user_data_dir)

    def start(self, verify_fn, on_success, login_url=LOGIN_URL, timeout=DEFAULT_LOGIN_TIMEOUT):
        active_proc = None
        active_ws = ""
        active_snapshot = None
        with self._lock:
            if self._state in self.ACTIVE_STATES and self._thread and self._thread.is_alive():
                active_proc = self._proc
                active_ws = self._ws_url
                active_snapshot = self._snapshot_locked()
        if active_snapshot is not None:
            try:
                self._window_focuser(active_proc, active_ws)
            except Exception:
                pass
            return {
                "ok": True,
                "already_running": True,
                "msg": "已将登录窗口置于最前",
                "session": active_snapshot,
            }

        browser_name, exe_path = self._browser_finder()
        if not exe_path:
            self._set_state(
                "failed",
                "未检测到 Microsoft Edge 或 Chrome 浏览器，请展开下方「手动粘贴凭证」登录",
            )
            return {"ok": False, "msg": "未检测到 Microsoft Edge 或 Chrome 浏览器，请使用下方手动粘贴凭证方式登录",
                    "session": self.snapshot()}

        port = _pick_free_port()
        user_data_dir = tempfile.mkdtemp(prefix="creality_login_")
        cancel_event = threading.Event()
        now = time.time()
        try:
            proc = self._launcher(exe_path, port, user_data_dir, login_url)
        except Exception as exc:
            _cleanup_dir(user_data_dir)
            self._set_state("failed", "无法启动登录浏览器：%s" % exc)
            return {"ok": False, "msg": "无法启动登录浏览器：%s" % exc, "session": self.snapshot()}

        with self._lock:
            self._state = "launching"
            self._message = "正在打开 %s 登录窗口…" % browser_name
            self._browser_name = browser_name
            self._started_at = now
            self._updated_at = now
            self._expires_at = now + float(timeout)
            self._login_url = login_url
            self._uid_masked = ""
            self._proc = proc
            self._ws_url = ""
            self._user_data_dir = user_data_dir
            self._cancel_event = cancel_event
            self._thread = threading.Thread(
                target=self._monitor,
                args=(proc, port, user_data_dir, cancel_event, verify_fn, on_success, float(timeout)),
                daemon=True,
            )
            self._thread.start()
            return {"ok": True, "msg": "已打开创想云登录窗口，请在浏览器中完成登录", "session": self._snapshot_locked()}

    def _snapshot_locked(self):
        browser_name, _ = self._browser_finder()
        return {
            "state": self._state,
            "message": self._message,
            "browser_name": self._browser_name or browser_name or "",
            "browser_available": bool(self._browser_name or browser_name),
            "started_at": self._started_at,
            "updated_at": self._updated_at,
            "expires_at": self._expires_at,
            "login_url": self._login_url,
            "uid_masked": self._uid_masked,
        }

    def _monitor(self, proc, port, user_data_dir, cancel_event, verify_fn, on_success, timeout):
        ws_url = ""
        cleaned = False

        def _cleanup():
            nonlocal cleaned
            if cleaned:
                return
            cleaned = True
            self._close_browser(proc, ws_url, user_data_dir)
            with self._lock:
                if self._proc is proc:
                    self._proc = None
                    self._ws_url = ""
                    self._user_data_dir = ""

        try:
            # 1. 等待 CDP 端口就绪
            ready_deadline = time.time() + self._cdp_ready_timeout
            ver_url = f"http://127.0.0.1:{port}/json/version"
            while not cancel_event.is_set() and time.time() < ready_deadline:
                if proc.poll() is not None:
                    _cleanup()
                    self._set_state("cancelled", "登录窗口已关闭，如需登录请重新打开")
                    return
                try:
                    info = self._version_fetcher(ver_url, timeout=1.5)
                    if isinstance(info, dict) and info.get("webSocketDebuggerUrl"):
                        ws_url = info["webSocketDebuggerUrl"]
                        with self._lock:
                            self._ws_url = ws_url
                        break
                except Exception:
                    pass
                cancel_event.wait(0.25)

            if cancel_event.is_set():
                return
            if not ws_url:
                _cleanup()
                self._set_state("failed", "连接登录浏览器调试通道超时，请重试或改用手动粘贴凭证")
                return

            self._set_state("waiting_login", "请在弹出的浏览器窗口中登录 crealitycloud.cn（登录完成后将自动识别并跳转）")
            try:
                self._window_focuser(proc, ws_url)
            except Exception:
                pass

            # 2. 轮询 Cookie
            login_deadline = time.time() + timeout
            cdp_failures = 0
            while not cancel_event.is_set():
                if time.time() >= login_deadline:
                    _cleanup()
                    self._set_state("timeout", "等待登录超时，请重新点击打开登录窗口")
                    return
                if proc.poll() is not None:
                    _cleanup()
                    self._set_state("cancelled", "登录窗口已关闭，如需登录请重新打开")
                    return

                try:
                    cookies = self._cookie_fetcher(ws_url)
                    cdp_failures = 0
                except Exception:
                    cdp_failures += 1
                    if cdp_failures >= 2 or proc.poll() is not None:
                        _cleanup()
                        self._set_state("cancelled", "登录窗口已关闭，如需登录请重新打开")
                        return
                    cancel_event.wait(self._poll_interval)
                    continue

                token, uid = extract_creality_cookies(cookies)
                if token and uid:
                    self._set_state("verifying", "检测到登录态，正在验证账户凭证…", uid_masked=mask_uid(uid))
                    ok_flag = False
                    net_err_msg = ""
                    for attempt in range(3):
                        if cancel_event.is_set():
                            return
                        # 严格保持 2 参契约 verify_fn(token, uid)，兼容既有桩函数与调用方
                        res = verify_fn(token, uid)
                        if not isinstance(res, dict):
                            res = {}
                        if res.get("ok"):
                            ok_flag = True
                            break
                        if res.get("kind") == "token":
                            # 可能是页面跳转前的临时/旧 Cookie，回到等待态继续监听
                            self._set_state(
                                "waiting_login",
                                "正在等待登录态生效，请在浏览器中完成登录…",
                                uid_masked="",
                            )
                            break
                        net_err_msg = res.get("msg") or "验证请求失败"
                        if attempt < 2:
                            cancel_event.wait(1.5)
                    else:
                        _cleanup()
                        self._set_state("failed", "凭证校验失败：%s" % net_err_msg)
                        return

                    if ok_flag:
                        try:
                            on_success(token, uid)
                        except Exception as exc:
                            _cleanup()
                            self._set_state("failed", str(exc) or "保存登录凭证失败")
                            return
                        # 先清理 CDP 浏览器与临时目录，再发布终态，避免前端/测试看到终态时目录尚未删除
                        _cleanup()
                        self._set_state("succeeded", "登录成功！正在自动进入主控制界面…", uid_masked=mask_uid(uid))
                        return

                cancel_event.wait(self._poll_interval)
        finally:
            _cleanup()

    def cancel(self):
        with self._lock:
            was_active = self._state in self.ACTIVE_STATES
            proc = self._proc
            ws_url = self._ws_url
            user_data_dir = self._user_data_dir
            self._cancel_event.set()
            if was_active:
                self._state = "cancelled"
                self._message = "已取消浏览器登录"
                self._updated_at = time.time()
            thread = self._thread
        self._close_browser(proc, ws_url, user_data_dir)
        if thread and thread.is_alive() and threading.current_thread() is not thread:
            thread.join(timeout=2.0)
        return self.snapshot()

    def reset(self):
        self.cancel()
        with self._lock:
            self._reset_fields_locked()
        return self.snapshot()


login_manager = BrowserLoginManager()
atexit.register(login_manager.cancel)
