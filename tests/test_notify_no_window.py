#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回归测试：通知浮窗、WinRT Toast 与 msg 降级调用禁止弹出控制台窗口。

运行：python -B tests/test_notify_no_window.py（退出码 0 = 全部通过）
仅依赖标准库，所有子进程调用均使用本地桩替换，不会在宿主机真实弹窗。
"""

import os
import shutil
import subprocess
import sys
import tempfile

BASE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, BASE_DIR)

import watch_goods as wg  # noqa: E402

fails = []


def check(name, cond):
    print(("PASS" if cond else "FAIL"), "-", name)
    if not cond:
        fails.append(name)


_tmp = tempfile.mkdtemp(prefix="wg_notify_test_")
_orig_log_path = wg.LOG_PATH
_orig_use_popup = wg.USE_POPUP
_orig_popen = wg.subprocess.Popen
_orig_run = wg.subprocess.run

wg.LOG_PATH = os.path.join(_tmp, "watch.log")

NO_WINDOW_FLAG = getattr(subprocess, "CREATE_NO_WINDOW", 0)
popen_calls = []
run_calls = []
toast_mode = {"mode": "ok"}


class _FakeResult:
    def __init__(self, returncode=0, stderr=b""):
        self.returncode = returncode
        self.stderr = stderr


def fake_popen(cmd, **kwargs):
    popen_calls.append((cmd, kwargs))
    return object()


def fake_run(cmd, **kwargs):
    env = kwargs.get("env") or {}
    xml_path = env.get("TOAST_XML")
    run_calls.append((
        cmd,
        kwargs,
        bool(xml_path and os.path.exists(xml_path)),
        xml_path,
    ))
    if cmd and cmd[0] == "powershell.exe":
        if toast_mode["mode"] == "fail":
            return _FakeResult(returncode=1, stderr=b"toast error")
        if toast_mode["mode"] == "raise":
            raise RuntimeError("toast crashed")
    return _FakeResult(returncode=0)


try:
    wg.subprocess.Popen = fake_popen
    wg.subprocess.run = fake_run

    # 1. notify_popup 必须携带 CREATE_NO_WINDOW、stdin=DEVNULL、stdout/stderr=DEVNULL
    popen_calls.clear()
    wg.notify_popup("到货标题", "到货内容")
    check("notify_popup 调用了一次 Popen", len(popen_calls) == 1)
    cmd1, kw1 = popen_calls[0]
    check("notify_popup 调用 powershell.exe", bool(cmd1) and cmd1[0] == "powershell.exe")
    check("notify_popup 传入 CREATE_NO_WINDOW", kw1.get("creationflags") == NO_WINDOW_FLAG)
    check("notify_popup 重定向 stdin/stdout/stderr 到 DEVNULL",
          kw1.get("stdin") == subprocess.DEVNULL
          and kw1.get("stdout") == subprocess.DEVNULL
          and kw1.get("stderr") == subprocess.DEVNULL)
    check("notify_popup 通过环境变量传递标题与正文",
          (kw1.get("env") or {}).get("NOTIFY_TITLE") == "到货标题"
          and (kw1.get("env") or {}).get("NOTIFY_BODY") == "到货内容")

    # 2. notify（Toast 成功）：浮窗与 Toast 均带 CREATE_NO_WINDOW，且清理临时 XML
    popen_calls.clear()
    run_calls.clear()
    toast_mode["mode"] = "ok"
    wg.USE_POPUP = True
    ok2 = wg.notify("测试标题", "测试内容", "https://example.com")
    check("Toast 成功时 notify 返回 True", ok2 is True)
    check("USE_POPUP=True 时同时调用浮窗", len(popen_calls) == 1)
    check("Toast 成功时仅调用一次 subprocess.run", len(run_calls) == 1)
    rcmd2, rkw2, xml_existed2, xml_path2 = run_calls[0]
    check("Toast 传入 CREATE_NO_WINDOW 与 stdin=DEVNULL",
          rcmd2[0] == "powershell.exe"
          and rkw2.get("creationflags") == NO_WINDOW_FLAG
          and rkw2.get("stdin") == subprocess.DEVNULL)
    check("Toast 执行时 XML 存在且结束后已清理",
          xml_existed2 and bool(xml_path2) and not os.path.exists(xml_path2))

    # 3. notify（Toast 非零退出码降级为 msg）：msg 同样带 CREATE_NO_WINDOW 与 stdin=DEVNULL
    popen_calls.clear()
    run_calls.clear()
    toast_mode["mode"] = "fail"
    ok3 = wg.notify("降级标题", "降级内容")
    check("Toast 返回非零时降级 msg 成功返回 True", ok3 is True)
    check("Toast 非零降级时先后调用 powershell 与 msg",
          len(run_calls) == 2
          and run_calls[0][0][0] == "powershell.exe"
          and run_calls[1][0][0] == "msg")
    check("msg 降级调用传入 CREATE_NO_WINDOW 与 stdin=DEVNULL",
          run_calls[1][1].get("creationflags") == NO_WINDOW_FLAG
          and run_calls[1][1].get("stdin") == subprocess.DEVNULL)
    check("Toast 非零时临时 XML 同样已清理",
          bool(run_calls[0][3]) and not os.path.exists(run_calls[0][3]))

    # 4. notify（Toast 抛异常降级为 msg）：msg 同样带 CREATE_NO_WINDOW
    popen_calls.clear()
    run_calls.clear()
    toast_mode["mode"] = "raise"
    ok4 = wg.notify("异常标题", "异常内容")
    check("Toast 抛异常时降级 msg 成功返回 True", ok4 is True)
    check("Toast 异常降级时调用 msg 且携带 CREATE_NO_WINDOW",
          len(run_calls) == 2
          and run_calls[1][0][0] == "msg"
          and run_calls[1][1].get("creationflags") == NO_WINDOW_FLAG
          and run_calls[1][1].get("stdin") == subprocess.DEVNULL)

    # 5. USE_POPUP=False 时不触发 notify_popup
    popen_calls.clear()
    run_calls.clear()
    toast_mode["mode"] = "ok"
    wg.USE_POPUP = False
    ok5 = wg.notify("仅 Toast", "不弹浮窗")
    check("USE_POPUP=False 时仅执行 Toast 且不调用 notify_popup",
          ok5 is True and len(popen_calls) == 0 and len(run_calls) == 1)
finally:
    wg.subprocess.Popen = _orig_popen
    wg.subprocess.run = _orig_run
    wg.LOG_PATH = _orig_log_path
    wg.USE_POPUP = _orig_use_popup
    shutil.rmtree(_tmp, ignore_errors=True)

if fails:
    print(f"\n共 {len(fails)} 项失败：", fails)
    sys.exit(1)

print("\n结果：通知无终端窗口回归测试全部通过")
