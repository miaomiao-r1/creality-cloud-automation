#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回归测试：Windows 计划任务首次登录自动创建、冲突保护、Web 一键清除与退出联动。

所有 PowerShell 调用（ps_json）与外部接口均为本地桩替换，不会修改宿主机真实计划任务。
"""

import http.client
import json
import os
import shutil
import sys
import tempfile
import threading

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import auth_manager as am      # noqa: E402
import creality_checkin as cc  # noqa: E402
import ui_server as us         # noqa: E402
import watch_goods as wg       # noqa: E402

fails = []


def check(name, cond):
    print(("PASS" if cond else "FAIL") + " - " + name)
    if not cond:
        fails.append(name)


_tmp = tempfile.mkdtemp(prefix="cc_tasks_test_")
_orig_ps_json = us.ps_json
_orig_platform = us.sys.platform
_orig_cfg_path = cc.CONFIG_PATH
_orig_log_path = cc.LOG_PATH
_orig_watch_cfg_path = us.WATCH_CFG_PATH
_orig_wg_state_path = wg.STATE_PATH
_orig_wg_log_path = wg.LOG_PATH
_orig_quiet_call = us.quiet_call
_orig_login_mgr = am.login_manager
_orig_auto_setup = us.maybe_auto_setup_tasks
_orig_tasks_remove = us.do_tasks_remove

cc.LOG_PATH = os.path.join(_tmp, "signin.log")
us.WATCH_CFG_PATH = os.path.join(_tmp, "goods_watch.json")
wg.STATE_PATH = os.path.join(_tmp, "watch_state.json")
wg.LOG_PATH = os.path.join(_tmp, "watch.log")
am.login_manager = am.BrowserLoginManager(browser_finder=lambda: (None, None))


def cleanup_all():
    us.ps_json = _orig_ps_json
    us.sys.platform = _orig_platform
    cc.CONFIG_PATH = _orig_cfg_path
    cc.LOG_PATH = _orig_log_path
    us.WATCH_CFG_PATH = _orig_watch_cfg_path
    wg.STATE_PATH = _orig_wg_state_path
    wg.LOG_PATH = _orig_wg_log_path
    us.quiet_call = _orig_quiet_call
    am.login_manager = _orig_login_mgr
    us.maybe_auto_setup_tasks = _orig_auto_setup
    us.do_tasks_remove = _orig_tasks_remove
    us._set_task_notice(None)
    us._cache.clear()
    shutil.rmtree(_tmp, ignore_errors=True)


class FakeTaskScheduler:
    """模拟 Windows 任务计划程序，验证 ps_json 调用与环境变量传参。"""

    def __init__(self, initial=None):
        self.tasks = dict(initial or {})
        self.calls = []

    def __call__(self, script, timeout=20, env_extra=None):
        self.calls.append((script, timeout, dict(env_extra or {})))
        if "Get-ScheduledTask -TaskName" in script and "if(-not $t)" in script:
            for name in (us.TASK_SIGN, us.TASK_WATCH):
                if f"'{name}'" in script:
                    t = self.tasks.get(name)
                    if not t:
                        return {
                            "exists": False, "state": "未创建", "next": "", "last": "",
                            "result": None, "trigger": "", "execute": "",
                            "arguments": "", "workDir": "",
                        }
                    return dict(t, exists=True)
        if "Register-ScheduledTask" in script:
            env = env_extra or {}
            repo = env.get("CC_REPO", "")
            pyw = env.get("CC_PYW", "")
            sign_time = env.get("CC_SIGN_TIME", "08:30")
            targets = [x for x in (env.get("CC_TARGETS") or "").split(",") if x]
            created = []
            if "sign" in targets:
                self.tasks[us.TASK_SIGN] = {
                    "state": "Ready", "next": "2026-12-01 " + sign_time + ":00",
                    "last": "", "result": 0, "trigger": sign_time,
                    "execute": pyw,
                    "arguments": f'"{os.path.join(repo, "creality_checkin.py")}"',
                    "workDir": repo,
                }
                created.append(us.TASK_SIGN)
            if "watch" in targets:
                self.tasks[us.TASK_WATCH] = {
                    "state": "Ready", "next": "2026-12-01 00:05:00",
                    "last": "", "result": 0, "trigger": "",
                    "execute": pyw,
                    "arguments": f'"{os.path.join(repo, "watch_goods.py")}" --once',
                    "workDir": repo,
                }
                created.append(us.TASK_WATCH)
            return {"ok": True, "created": created[0] if len(created) == 1 else created}
        if "Unregister-ScheduledTask" in script:
            removed = []
            missing = []
            for name in (us.TASK_SIGN, us.TASK_WATCH):
                if name in self.tasks:
                    self.tasks.pop(name, None)
                    removed.append(name)
                else:
                    missing.append(name)
            return {
                "ok": True,
                "removed": removed[0] if len(removed) == 1 else removed,
                "missing": missing[0] if len(missing) == 1 else missing,
            }
        raise AssertionError("未预期的 PowerShell 脚本调用")


try:
    # 1. resolve_pythonw 优先选择项目内 venv\Scripts\pythonw.exe
    fake_repo = os.path.join(_tmp, "repo_venv")
    fake_pyw = os.path.join(fake_repo, "venv", "Scripts", "pythonw.exe")
    os.makedirs(os.path.dirname(fake_pyw), exist_ok=True)
    with open(fake_pyw, "wb") as f:
        f.write(b"mock")
    check("resolve_pythonw 优先返回本地 venv pythonw.exe",
          os.path.normcase(us.resolve_pythonw(fake_repo)) == os.path.normcase(fake_pyw))

    fake_portable = os.path.join(_tmp, "repo_portable")
    fake_runtime_pyw = os.path.join(fake_portable, "runtime", "pythonw.exe")
    os.makedirs(os.path.dirname(fake_runtime_pyw), exist_ok=True)
    with open(fake_runtime_pyw, "wb") as f:
        f.write(b"mock")
    check("resolve_pythonw 支持便携版 runtime\\pythonw.exe",
          os.path.normcase(us.resolve_pythonw(fake_portable)) == os.path.normcase(fake_runtime_pyw))

    # shutil.which 在模拟跨平台场景抛异常或不可用时应安全回退（不崩溃）
    _orig_which = us.shutil.which
    _orig_os_name = us.os.name
    try:
        us.os.name = "nt"
        us.shutil.which = lambda _cmd: (_ for _ in ()).throw(AttributeError("mock _winapi None"))
        fallback_empty = os.path.join(_tmp, "repo_empty")
        os.makedirs(fallback_empty, exist_ok=True)
        resolved_fb = us.resolve_pythonw(fallback_empty)
        check("resolve_pythonw 在 shutil.which 异常时安全回退而不崩溃",
              bool(resolved_fb) and (resolved_fb == us.sys.executable or os.path.isfile(resolved_fb)))
    finally:
        us.shutil.which = _orig_which
        us.os.name = _orig_os_name

    # 2. _task_targets_current_dir 路径匹配与跨目录识别
    cur_task = {
        "exists": True,
        "arguments": f'"{os.path.join(us.BASE_DIR, "creality_checkin.py")}"',
        "workDir": us.BASE_DIR,
    }
    other_task = {
        "exists": True,
        "arguments": '"C:\\other\\legacy_dir\\creality_checkin.py"',
        "workDir": "C:\\other\\legacy_dir",
    }
    check("_task_targets_current_dir 准确匹配当前目录任务",
          us._task_targets_current_dir(cur_task, "creality_checkin.py"))
    check("_task_targets_current_dir 识别其他目录任务为 False",
          not us._task_targets_current_dir(other_task, "creality_checkin.py"))

    posix_cur = {
        "exists": True,
        "arguments": '"/home/runner/app/creality_checkin.py"',
        "workDir": "/home/runner/app",
    }
    posix_other = {
        "exists": True,
        "arguments": '"/home/runner/other/creality_checkin.py"',
        "workDir": "/home/runner/other",
    }
    check("_task_targets_current_dir 兼容正斜杠 POSIX 路径匹配",
          us._task_targets_current_dir(posix_cur, "creality_checkin.py", base_dir="/home/runner/app"))
    check("_task_targets_current_dir 识别其他 POSIX 目录任务为 False",
          not us._task_targets_current_dir(posix_other, "creality_checkin.py", base_dir="/home/runner/app"))

    # 3. 首次登录自动创建（两个任务均不存在 -> 创建并记录 auto_created 通知）
    us.sys.platform = "win32"
    sched = FakeTaskScheduler()
    us.ps_json = sched
    us._set_task_notice(None)
    us._cache.clear()
    r_auto = us.maybe_auto_setup_tasks()
    notice = us._get_task_notice()
    reg_calls = [c for c in sched.calls if "Register-ScheduledTask" in c[0]]
    check("不存在任务时自动注册两个计划任务",
          r_auto.get("ok") and set(r_auto.get("created") or []) == {us.TASK_SIGN, us.TASK_WATCH})
    check("通过环境变量传参且默认签到时间 08:30",
          len(reg_calls) == 1 and reg_calls[0][2].get("CC_SIGN_TIME") == "08:30"
          and reg_calls[0][2].get("CC_REPO") == os.path.abspath(us.BASE_DIR))
    watch_repeat_ps = [c[0] for c in reg_calls
                       if "Register-ScheduledTask -TaskName 'CrealityGoodsWatch'" in c[0]]
    check("CrealityGoodsWatch 触发器按 1 分钟重复唤起（-Minutes 1，配合内部 _next_check 抖动）",
          len(watch_repeat_ps) == 1
          and "-RepetitionInterval (New-TimeSpan -Minutes 1)" in watch_repeat_ps[0]
          and "-Minutes 5" not in watch_repeat_ps[0])
    check("自动创建后生成 auto_created 顶部告知信息",
          isinstance(notice, dict) and notice.get("kind") == "auto_created"
          and "一键清除" in notice.get("msg", ""))

    # 4. 冲突保护：已存在指向其他目录的同名任务 -> 不静默覆盖，记录 conflict 通知
    sched_conflict = FakeTaskScheduler({
        us.TASK_SIGN: {
            "state": "Ready", "next": "", "last": "", "result": 0, "trigger": "08:00",
            "execute": "C:\\other\\pythonw.exe",
            "arguments": '"C:\\other\\legacy_dir\\creality_checkin.py"',
            "workDir": "C:\\other\\legacy_dir",
        },
        us.TASK_WATCH: {
            "state": "Ready", "next": "", "last": "", "result": 0, "trigger": "",
            "execute": "C:\\other\\pythonw.exe",
            "arguments": '"C:\\other\\legacy_dir\\watch_goods.py" --once',
            "workDir": "C:\\other\\legacy_dir",
        },
    })
    us.ps_json = sched_conflict
    us._set_task_notice(None)
    r_conflict = us.maybe_auto_setup_tasks()
    notice_c = us._get_task_notice()
    check("存在其他目录任务时不静默覆盖",
          r_conflict.get("ok") and r_conflict.get("created") == []
          and not any("Register-ScheduledTask" in c[0] for c in sched_conflict.calls))
    check("存在其他目录任务时生成 conflict 提示",
          isinstance(notice_c, dict) and notice_c.get("kind") == "conflict"
          and len(notice_c.get("conflicts") or []) == 2)

    # 5. 幂等性：任务已存在且指向当前目录 -> 不重复注册且不弹冗余横幅
    sched_cur = FakeTaskScheduler({
        us.TASK_SIGN: {
            "state": "Ready", "next": "", "last": "", "result": 0, "trigger": "08:30",
            "execute": "pythonw.exe",
            "arguments": f'"{os.path.join(us.BASE_DIR, "creality_checkin.py")}"',
            "workDir": us.BASE_DIR,
        },
        us.TASK_WATCH: {
            "state": "Ready", "next": "", "last": "", "result": 0, "trigger": "",
            "execute": "pythonw.exe",
            "arguments": f'"{os.path.join(us.BASE_DIR, "watch_goods.py")}" --once',
            "workDir": us.BASE_DIR,
        },
    })
    us.ps_json = sched_cur
    us._set_task_notice({"kind": "auto_created", "msg": "old"})
    r_idem = us.maybe_auto_setup_tasks()
    check("当前目录任务已存在时幂等跳过且清空旧横幅",
          r_idem.get("ok") and r_idem.get("created") == []
          and not any("Register-ScheduledTask" in c[0] for c in sched_cur.calls)
          and us._get_task_notice() is None)

    # 6. 手动一键创建/切换 + 非法时间拦截
    us.ps_json = sched_conflict
    bad_t = us.do_tasks_install(overwrite=True, sign_time="25:99")
    check("tasks_install 拒绝非法时间格式", not bad_t.get("ok"))
    ok_switch = us.do_tasks_install(overwrite=True, sign_time="09:15")
    check("tasks_install 显式切换目录并采用指定时间 09:15",
          ok_switch.get("ok")
          and sched_conflict.tasks[us.TASK_SIGN]["workDir"] == os.path.abspath(us.BASE_DIR)
          and sched_conflict.tasks[us.TASK_SIGN]["trigger"] == "09:15"
          and us._get_task_notice() is None)

    # 7. Web 一键清除计划任务
    r_rem = us.do_tasks_remove()
    check("do_tasks_remove 清除任务并清空横幅提示",
          r_rem.get("ok") and set(r_rem.get("removed") or []) == {us.TASK_SIGN, us.TASK_WATCH}
          and not sched_conflict.tasks and us._get_task_notice() is None)

    # 8. 关闭横幅提示
    us._set_task_notice({"kind": "auto_created", "msg": "test"})
    r_dis = us.do_tasks_notice_dismiss()
    check("do_tasks_notice_dismiss 清除提示横幅", r_dis.get("ok") and us._get_task_notice() is None)

    # 9. 手动登录联动 maybe_auto_setup_tasks（且异常不阻断登录成功）
    cfg_path = os.path.join(_tmp, "login_cfg.json")
    cc.CONFIG_PATH = cfg_path
    us.quiet_call = lambda cfg, path, payload=None, method="POST": {"code": 0, "result": {}}
    auto_called = []
    us.maybe_auto_setup_tasks = lambda: (auto_called.append(True), {"ok": True, "created": [us.TASK_SIGN, us.TASK_WATCH]})[1]
    r_login = us.do_auth_manual_login(model_token="tok_task_1", model_user_id="uid_task_1")
    check("手动登录成功后触发 maybe_auto_setup_tasks",
          r_login.get("ok") and len(auto_called) == 1 and (r_login.get("task_setup") or {}).get("ok"))

    def boom_setup():
        raise RuntimeError("mock setup failure")
    us.maybe_auto_setup_tasks = boom_setup
    r_login_err = us.do_auth_manual_login(model_token="tok_task_2", model_user_id="uid_task_2")
    check("计划任务初始化异常不阻断登录成功", r_login_err.get("ok") is True)

    # 10. 退出登录联动清除计划任务选项
    remove_calls = []
    us.do_tasks_remove = lambda: (remove_calls.append(True), {"ok": True, "removed": [us.TASK_SIGN]})[1]
    r_out_keep = us.do_auth_logout(remove_tasks=False)
    check("默认退出登录不清除系统计划任务", r_out_keep.get("ok") and len(remove_calls) == 0)
    r_out_rm = us.do_auth_logout(remove_tasks=True)
    check("勾选退出并清除时调用 do_tasks_remove",
          r_out_rm.get("ok") and len(remove_calls) == 1 and r_out_rm.get("tasks_removed") == [us.TASK_SIGN])

    # 11. HTTP 同源校验 & 非 Windows 平台保护
    us.maybe_auto_setup_tasks = _orig_auto_setup
    us.do_tasks_remove = _orig_tasks_remove
    us.ps_json = _orig_ps_json
    us.sys.platform = "linux"
    check("非 Windows 平台下 maybe_auto_setup_tasks 安全跳过",
          us.maybe_auto_setup_tasks().get("skipped") is True)
    check("非 Windows 平台下 do_tasks_remove 返回不支持",
          not us.do_tasks_remove().get("ok"))

    srv = us.Server(("127.0.0.1", 0), us.Handler)
    port = srv.server_port
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        def post_action(body, headers):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            conn.request("POST", "/api/action", body=json.dumps(body).encode("utf-8"), headers=headers)
            resp = conn.getresponse()
            data = json.loads(resp.read().decode("utf-8"))
            conn.close()
            return resp.status, data

        for act_name in ("tasks_install", "tasks_remove", "tasks_notice_dismiss"):
            st1, d1 = post_action({"action": act_name}, {"Host": "evil.example", "Content-Type": "application/json"})
            check(f"伪造 Host 拒绝 {act_name} (403)", st1 == 403 and d1.get("ok") is False)
            st2, d2 = post_action({"action": act_name}, {"Host": f"127.0.0.1:{port}", "Content-Type": "text/plain"})
            check(f"非 JSON Content-Type 拒绝 {act_name} (403)", st2 == 403 and d2.get("ok") is False)
    finally:
        srv.shutdown()
        srv.server_close()

finally:
    cleanup_all()

print()
if fails:
    print("结果：失败 %d 项：%s" % (len(fails), "; ".join(fails)))
    sys.exit(1)
print("结果：Windows 计划任务管理测试全部通过")
sys.exit(0)
