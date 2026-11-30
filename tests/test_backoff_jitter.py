#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回归测试：监控节流（抖动/夜间降频）、失败退避与自动购买保险。

运行：python tests/test_backoff_jitter.py（退出码 0 = 全部通过）
仅依赖标准库，不发起真实网络请求（call_api 已被桩替换，日志与状态文件写入临时目录）。
"""

import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import watch_goods as wg  # noqa: E402

fails = []


def check(name, cond):
    print(("PASS" if cond else "FAIL"), "-", name)
    if not cond:
        fails.append(name)


# 统一桩：状态文件与日志写入临时目录，通知替换为记录器
_tmp = tempfile.mkdtemp(prefix="wg_test_")
wg.STATE_PATH = os.path.join(_tmp, "watch_state.json")
wg.LOG_PATH = os.path.join(_tmp, "watch.log")
notifies = []
wg.notify = lambda title, body, url="": notifies.append(title) or True


def fresh_state(**kv):
    st = {}
    st.update(kv)
    return st


# 1. 夜间窗口判断
check("0-7 点窗口：凌晨 3 点在窗口内", wg.in_quiet_hours({"quiet_start": 0, "quiet_end": 7}, 3))
check("0-7 点窗口：早上 8 点不在窗口内", not wg.in_quiet_hours({"quiet_start": 0, "quiet_end": 7}, 8))
check("跨午夜窗口 23-6：凌晨 2 点在窗口内", wg.in_quiet_hours({"quiet_start": 23, "quiet_end": 6}, 2))
check("跨午夜窗口 23-6：中午 12 点不在窗口内", not wg.in_quiet_hours({"quiet_start": 23, "quiet_end": 6}, 12))
check("起止相等视为关闭", not wg.in_quiet_hours({"quiet_start": 0, "quiet_end": 0}, 3))

# 2. 间隔计算：抖动与夜间放大
wcfg = {"poll_interval": 180, "poll_jitter": 0, "quiet_start": 0, "quiet_end": 7, "quiet_interval": 600}
iv, q = wg.next_interval(wcfg, now=time.mktime((2026, 11, 22, 3, 0, 0, 0, 0, -1)))
check("夜间窗口取 quiet_interval=600", abs(iv - 600) < 1 and q is True)
iv, q = wg.next_interval(wcfg, now=time.mktime((2026, 11, 22, 12, 0, 0, 0, 0, -1)))
check("白天取基准 180", abs(iv - 180) < 1 and q is False)

wcfg_j = {"poll_interval": 180, "poll_jitter": 0.3, "quiet_start": 0, "quiet_end": 0}
in_bounds = all(
    126 <= wg.next_interval(wcfg_j, now=time.mktime((2026, 11, 22, 12, 0, 0, 0, 0, -1)))[0] <= 234
    for _ in range(50)
)
check("±30% 抖动落在 [126, 234]", in_bounds)

# 3. schedule_next 写入 _next_check（夜间窗口已单独测试，这里固定为白天，避免测试随运行时刻漂移）
st = fresh_state()
wg.schedule_next(st, dict(wcfg, quiet_start=0, quiet_end=0))
check("schedule_next 设置未来时间戳", time.time() < st[wg.NEXT_CHECK_KEY] <= time.time() + 181)

# 4. 失败退避：连续 3 次进入暂停，时长指数翻倍，成功后清零
wcfg_b = {"backoff_pause_minutes": 10}
st = fresh_state()
first = wg.note_failure(st, wcfg_b)
second = wg.note_failure(st, wcfg_b)
check("第 1/2 次失败不进入暂停", not first[0] and not second[0])
entered, pause = wg.note_failure(st, wcfg_b)
check("第 3 次失败进入暂停 10 分钟", entered and pause == 10)
check("暂停剩余时间 > 9 分钟", wg.backoff_remaining(st) > 9 * 60)
wg.note_success(st)
check("成功后清空退避", wg.backoff_remaining(st) == 0)
# 暂停后继续失败（不经过成功）：回合时长按 2 倍递增
for _ in range(3):
    wg.note_failure(st, wcfg_b)
for _ in range(2):
    wg.note_failure(st, wcfg_b)
_, p2 = wg.note_failure(st, wcfg_b)
check("暂停后继续失败：第二个回合翻倍为 20 分钟", p2 == 20)
# 成功复位后，回合时长回到基础值
wg.note_success(st)
round3 = [False, 0]
for _ in range(3):
    round3 = wg.note_failure(st, wcfg_b)
check("成功复位后回合时长回到 10 分钟", round3[0] and round3[1] == 10)

# 5. run_scheduled_cycle：未到点跳过（不发起请求）
calls = []


def fake_skip(cfg, path, payload=None):
    calls.append(path)
    return {"code": 0, "result": {"list": []}}


wg.call_api = fake_skip
st = fresh_state(**{wg.NEXT_CHECK_KEY: time.time() + 999})
check("未到点返回 skip", wg.run_scheduled_cycle({}, wcfg, st) == "skip")
check("未到点不发起请求", calls == [])

# 6. 到点检查：目标在第 1 页即提前停止翻页；成功后推进 _next_check
GOODS_PAGE1 = {"code": 0, "result": {"list": [
    {"id": "target-1", "name": "测试商品", "stockStatus": 2, "currentQuanity": 0, "kwBeans": 100}]}}


def fake_list(cfg, path, payload=None):
    calls.append((path, payload.get("page") if isinstance(payload, dict) else None))
    if path == wg.LIST_API:
        return GOODS_PAGE1
    return {"code": 0, "result": {}}


wg.call_api = fake_list
wcfg_t = {"targets": [{"id": "target-1", "name": "测试商品"}], "poll_interval": 180, "poll_jitter": 0,
          "quiet_start": 0, "quiet_end": 0}
st = fresh_state()
status = wg.run_scheduled_cycle({}, wcfg_t, st)
check("到点执行返回 ok", status == "ok")
check("目标在第 1 页命中，只翻 1 页", sum(1 for p, _ in calls if p == wg.LIST_API) == 1)
check("_next_check 已推进约 180s", abs(st[wg.NEXT_CHECK_KEY] - time.time() - 180) < 5)

# 7. 网络失败退避：连续 3 次失败 → 暂停并通知，暂停期内跳过
notifies.clear()
wg.call_api = lambda cfg, path, payload=None: {"code": -1, "msg": "HTTP 520"}
st = fresh_state()
r1 = wg.run_scheduled_cycle({}, wcfg_t, st)
st[wg.NEXT_CHECK_KEY] = 0
r2 = wg.run_scheduled_cycle({}, wcfg_t, st)
st[wg.NEXT_CHECK_KEY] = 0
r3 = wg.run_scheduled_cycle({}, wcfg_t, st)
check("网络失败返回 network", r1 == "network" and r2 == "network" and r3 == "network")
check("连续 3 次失败后进入暂停", wg.backoff_remaining(st) > 0)
check("进入暂停时发送通知", any("暂停" in t for t in notifies))
st[wg.NEXT_CHECK_KEY] = 0
check("暂停期内跳过本轮", wg.run_scheduled_cycle({}, wcfg_t, st) == "skip")

# 8. 自动购买：按商品独立开关（冷却 / 已兑换 / 日限 / 老配置兼容）
TWO_GOODS = [
    {"id": "target-1", "name": "测试商品A", "stockStatus": 1, "currentQuanity": 5, "kwBeans": 100},
    {"id": "target-2", "name": "测试商品B", "stockStatus": 1, "currentQuanity": 3, "kwBeans": 200},
]
buy_log = []


def fake_buy_flow(cfg, path, payload=None):
    if path == wg.LIST_API:
        return {"code": 0, "result": {"list": [dict(g) for g in TWO_GOODS]}}
    if path == wg.INFO_API:
        return {"code": 0, "result": {"walletUserInfo": {"kwbeans": 9999}}}
    if path == wg.ADDR_API:
        return {"code": 0, "result": {"list": [{"id": "addr-1", "isDefault": 2}]}}
    if path == wg.BUY_API:
        buy_log.append(payload.get("id"))
        return {"code": 0, "msg": "ok"}
    return {"code": 0, "result": {}}


def state_in_stock(**over):
    """两个监控商品都在货、且都过了提醒冷却的状态"""
    st = {wg.NEXT_CHECK_KEY: 0}
    for gid in ("target-1", "target-2"):
        st[gid] = {"in_stock": True, "notified_at": int(time.time()) - 3600}
    st.update(over)
    return st


def wcfg_with(*flags, **over):
    ts = [{"id": gid, "name": gid, "auto_buy": on}
          for gid, on in zip(("target-1", "target-2"), flags)]
    cfg = {"targets": ts, "buy_cooldown": 300, "buy_daily_limit": 10}
    cfg.update(over)
    return cfg


wg.call_api = fake_buy_flow

# 8a. 只买开关打开的那个商品
buy_log.clear()
st = state_in_stock()
wg.run_scheduled_cycle({}, wcfg_with(True, False), st)
check("按商品开关：只下开启商品的单", buy_log == ["target-1"])
check("下单成功后该商品置 bought 标记", (st.get("target-1") or {}).get("bought") is True)

# 8b. 一个商品兑换成功不牵连其他商品：把 B 也打开，B 照常下单，A 不重复
buy_log.clear()
st = state_in_stock()
st["target-1"] = {"in_stock": True, "notified_at": int(time.time()) - 3600, "bought": True}
wg.run_scheduled_cycle({}, wcfg_with(True, True), st)
check("已兑换商品不重复下单，其他商品照常", buy_log == ["target-2"])
check("成功兑换不再写全局停购标记", wg.DISABLED_KEY not in st)

# 8c. 全部关闭：即使有货也不下单
buy_log.clear()
wg.run_scheduled_cycle({}, wcfg_with(False, False), state_in_stock())
check("全部关闭时不发起下单", buy_log == [])

# 8d. 下单冷却期内不再尝试
buy_log.clear()
st = state_in_stock()
st["target-1"] = {"in_stock": True, "notified_at": int(time.time()) - 3600,
                  "last_buy_at": int(time.time())}
wg.run_scheduled_cycle({}, wcfg_with(True, False), st)
check("下单冷却期内不再尝试下单", buy_log == [])

# 8e. 每日上限
buy_log.clear()
st = state_in_stock()
st["target-1"] = {"in_stock": True, "notified_at": int(time.time()) - 3600,
                  "buy_attempts": 10, "buy_attempts_date": time.strftime("%Y-%m-%d")}
wg.run_scheduled_cycle({}, wcfg_with(True, False), st)
check("达到每日上限后不再下单", buy_log == [])

# 8f. 老配置兼容：targets 没有 auto_buy 字段时继承全局 auto_buy
wcfg_legacy = {"targets": [{"id": "target-1", "name": "测试商品A"}],
               "auto_buy": True, "buy_cooldown": 300, "buy_daily_limit": 10}
buy_log.clear()
wg.run_scheduled_cycle({}, wcfg_legacy, state_in_stock())
check("老配置缺开关字段时继承全局 auto_buy=true 并下单", buy_log == ["target-1"])

# 8g. 老配置 + 旧版全局停购标记：保持升级前行为（不下单）
buy_log.clear()
st = state_in_stock()
st[wg.DISABLED_KEY] = {"at": 1, "gid": "target-1", "name": "测试商品A"}
wg.run_scheduled_cycle({}, wcfg_legacy, st)
check("老配置带旧全局停购标记时不下单", buy_log == [])

# 8h. 显式开关优先：单个商品开了就买，不受旧停购标记影响
buy_log.clear()
st = state_in_stock()
st[wg.DISABLED_KEY] = {"at": 1}
wg.run_scheduled_cycle({}, wcfg_with(True, False), st)
check("显式开启的单个商品不受旧停购标记影响", buy_log == ["target-1"])

# 8i. clear_buy_disabled 可清除旧标记
wg.clear_buy_disabled()
check("clear_buy_disabled 清除旧停购标记", wg.DISABLED_KEY not in wg.load_state())

print()
if fails:
    print("失败 %d 项：%s" % (len(fails), "; ".join(fails)))
    sys.exit(1)
print("全部通过")
