#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""批量抽奖回归测试：所有接口均为桩，不发起真实网络或抽奖。"""

import os
import sys
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import lottery as lg  # noqa: E402
import ui_server as us  # noqa: E402

fails = []


def check(name, condition):
    print(("PASS" if condition else "FAIL") + " - " + name)
    if not condition:
        fails.append(name)


class FakeApi:
    def __init__(self, draws=None, times=None, history=None, check_response=None, activity=None):
        self.draws = list(draws or [])
        self.times = list(times if times is not None else [8])
        self.history = history if history is not None else []
        self.check_response = check_response or {"code": 0, "result": {}}
        self.activity = activity or {
            "id": 999, "lotteryName": "签到福利抽奖", "lotteryType": 6,
            "endState": 2, "activeColor": 1, "lotteryAwards": [],
        }
        self.calls = []

    def __call__(self, cfg, path, payload=None, method="POST", extra_headers=None):
        self.calls.append((path, payload, method, extra_headers))
        if path == lg.ACTIVITY_API:
            return {"code": 0, "result": self.activity}
        if path == lg.TIMES_API:
            value = self.times.pop(0) if len(self.times) > 1 else self.times[0]
            return {"code": 0, "result": {"myLotteryTimes": value}}
        if path == lg.PRIZES_API:
            return {"code": 0, "result": self.history}
        if path == lg.CHECK_API:
            return self.check_response
        if path == lg.DRAW_API:
            if not self.draws:
                raise AssertionError("发生了未预期的真实分支：抽奖调用次数过多")
            return self.draws.pop(0)
        raise AssertionError("未预期接口：" + path)


def draw_calls(api):
    return [call for call in api.calls if call[0] == lg.DRAW_API]


def win(award_id=1717, name="普通积分"):
    return {"code": 0, "result": {"lotteryStatus": 1, "winLottery": {
        "id": award_id, "awardsType": 2, "awardName": name,
        "awardPicture": "https://example.invalid/prize.png", "prizeType": 3,
        "coolVidoNum": 100, "awardsCode": ["敏感兑换码"],
    }}}


def no_win():
    return {"code": 0, "result": {"lotteryStatus": 2, "notWin": {"awardId": 1713}}}


# 只读总览：整理奖池/历史并剔除敏感字段
api = FakeApi(times=[8], history=[
    {"awardId": 1717, "awardName": "普通积分", "awardValue": "100 积分", "createTime": 100,
     "winAwardNum": "A-1", "volumeCode": "不应下发", "logisticsNum": "不应下发"},
    {"awardId": 1718, "awardName": "云空间", "awardValue": "云空间", "createTime": 200,
     "winAwardNum": "A-2", "volumeCode": "不应下发"},
])
api.activity["lotteryAwards"] = [{
    "id": 1717, "awardsType": 2, "awardName": "普通积分", "awardLevel": "积分",
    "awardPicture": "pic", "prizeType": 3, "coolVidoNum": 100,
    "awardsCode": ["不应下发"],
}]
overview = lg.load_overview({}, api)
check("总览返回剩余次数", overview["times"] == 8)
check("历史按时间倒序", overview["prizes"][0]["win_id"] == "A-2")
check("奖池不下发兑换码", "awardsCode" not in overview["pool"][0])
check("历史不下发兑换码和物流号", "volumeCode" not in overview["prizes"][0] and "logisticsNum" not in overview["prizes"][0])
check("官方领奖链接使用活动 ID", "activeId=999" in overview["official_url"])

# 正常批量：严格按设定次数执行并汇报每次进度
api = FakeApi(draws=[win(), no_win(), win(1718, "云空间")], times=[3, 0])
progress = []
result = lg.run_batch({}, api, 3, progress=progress.append, sleep=lambda _: None)
check("批量完成指定次数", result["completed"] == 3 and result["ok"])
check("中奖统计正确", result["wins"] == 2)
check("只调用三次抽奖", len(draw_calls(api)) == 3)
check("最终剩余次数已重新读取", result["remaining"] == 0)
check("进度逐次更新", [item["completed"] for item in progress] == [0, 1, 2, 3])
check("结果不包含兑换码", all("awardsCode" not in item for item in result["results"]))
check("所有接口均为 GET", all(call[2] == "GET" for call in api.calls))
check("资格检查携带官方渠道头", any(call[0] == lg.CHECK_API and call[3] == {"__LOTTERY_CH_": "1"} for call in api.calls))
check("每次抽取携带官方渠道头", bool(draw_calls(api)) and all(call[3] == {"__LOTTERY_CH_": "1"} for call in draw_calls(api)))

# 参数与可用次数校验：不得触发抽奖
for value in (0, -1, 101, 1.5, True, "abc"):
    try:
        lg.validate_count(value)
        check("拒绝非法次数 %r" % (value,), False)
    except lg.LotteryError as exc:
        check("拒绝非法次数 %r" % (value,), exc.kind == "invalid_count")
api = FakeApi(times=[1])
try:
    lg.run_batch({}, api, 2, sleep=lambda _: None)
    check("可用次数不足时停止", False)
except lg.LotteryError as exc:
    check("可用次数不足时停止", exc.kind == "no_times" and not draw_calls(api))

# 第二次网络结果不确定：停止且不自动重试第三次
api = FakeApi(draws=[win(), {"code": -1, "msg": "timeout"}, win()], times=[3, 2])
result = lg.run_batch({}, api, 3, sleep=lambda _: None)
check("网络异常立即停批", not result["ok"] and result["error_kind"] == "network")
check("网络异常不自动重试", len(draw_calls(api)) == 2 and result["completed"] == 1)
check("提示核对可能已产生的结果", "未自动重试" in result["error"])

# 上游限流（HTTP 429）：优先于普通错误码判定，立即熔断且绝不自动重试
api = FakeApi(draws=[
    win(),
    {"code": -1, "http_status": 429, "rate_limited": True, "msg": "HTTP 429"},
    win(),
], times=[3, 2])
result = lg.run_batch({}, api, 3, sleep=lambda _: None)
check("限流时立即停批", not result["ok"] and result["error_kind"] == "ratelimit")
check("限流不自动重试", len(draw_calls(api)) == 2 and result["completed"] == 1)
check("限流提示 HTTP 429 与稍后再试", "HTTP 429" in result["error"] and "稍后再试" in result["error"])
# 仅带 http_status=429（无 rate_limited 标记）同样熔断
api = FakeApi(draws=[{"code": 0, "http_status": 429, "msg": "HTTP 429"}], times=[1, 1])
result = lg.run_batch({}, api, 1, sleep=lambda _: None)
check("仅 http_status=429 也熔断", result["error_kind"] == "ratelimit" and len(draw_calls(api)) == 1)

# 用户停止：当前次结束后，不再发起下一次
api = FakeApi(draws=[win(), win(), win()], times=[3, 2])
result = lg.run_batch({}, api, 3, should_stop=lambda: len(draw_calls(api)) >= 1, sleep=lambda _: None)
check("用户停止后不再抽取", result["stopped"] and len(draw_calls(api)) == 1)
check("用户停止不算接口错误", result["ok"] and result["completed"] == 1)

# 服务端次数耗尽与凭证失效
api = FakeApi(draws=[{"code": 0, "result": {"lotteryStatus": 4}}], times=[2, 0])
result = lg.run_batch({}, api, 1, sleep=lambda _: None)
check("服务端次数耗尽即停", result["error_kind"] == "no_times" and result["completed"] == 0)
api = FakeApi(check_response={"code": 4, "msg": "token expired"})
try:
    lg.run_batch({}, api, 1, sleep=lambda _: None)
    check("凭证失效时不抽奖", False)
except lg.LotteryError as exc:
    check("凭证失效时不抽奖", exc.kind == "token" and not draw_calls(api))

# 未知状态：保护性停止，不继续消耗
api = FakeApi(draws=[{"code": 0, "result": {"lotteryStatus": 99}}], times=[1, 1])
result = lg.run_batch({}, api, 1, sleep=lambda _: None)
check("未知状态保护性停止", result["error_kind"] == "data" and result["completed"] == 0)

# 速度模式校验、间隔计算与可中断等待
check("默认速度模式为 human", lg.validate_speed_mode(None) == "human" and lg.validate_speed_mode("") == "human")
check("速度模式大小写及空白归一化", lg.validate_speed_mode(" FAST ") == "fast" and lg.validate_speed_mode("Human") == "human")
for bad_mode in ("turbo", 123, True):
    try:
        lg.validate_speed_mode(bad_mode)
        check("拒绝非法速度模式 %r" % (bad_mode,), False)
    except lg.LotteryError as exc:
        check("拒绝非法速度模式 %r" % (bad_mode,), exc.kind == "invalid_speed_mode")

rand_calls = []
def fake_rand(lo, hi):
    rand_calls.append((lo, hi))
    return 6.4

check("拟人模式调用随机区间", lg.compute_draw_interval("human", rand=fake_rand) == 6.4 and rand_calls == [(5.0, 9.0)])
check("拟人模式对极端随机值进行钳位", lg.compute_draw_interval("human", rand=lambda a, b: 1.0) == 5.0 and lg.compute_draw_interval("human", rand=lambda a, b: 99.0) == 9.0)
rand_calls.clear()
fast_rand_calls = []
def fake_fast_rand(lo, hi):
    fast_rand_calls.append((lo, hi))
    return 1.1

check("极速模式调用 (0.8, 1.4) 随机区间", lg.compute_draw_interval("fast", rand=fake_fast_rand) == 1.1 and fast_rand_calls == [(0.8, 1.4)])
check("极速模式对极端随机值进行钳位", lg.compute_draw_interval("fast", rand=lambda a, b: 0.1) == 0.8 and lg.compute_draw_interval("fast", rand=lambda a, b: 99.0) == 1.4)
check("极速模式不再恒定 0.8s", lg.FAST_INTERVAL_MIN == 0.8 and lg.FAST_INTERVAL_MAX == 1.4 and lg.FAST_INTERVAL_SECONDS == 0.8)

human_sleeps = []
api = FakeApi(draws=[win(), no_win(), win()], times=[3, 0])
result = lg.run_batch({}, api, 3, should_stop=lambda: False, sleep=human_sleeps.append, rand=lambda a, b: 7.2)
check("拟人批量返回速度模式", result["ok"] and result["speed_mode"] == "human" and len(draw_calls(api)) == 3)
check("拟人批量按随机间隔切片睡眠", abs(sum(human_sleeps) - 14.4) < 1e-6 and all(0 < s <= lg.SLEEP_SLICE_SECONDS + 1e-9 for s in human_sleeps))

fast_sleeps = []
api = FakeApi(draws=[win(), no_win(), win()], times=[3, 0])
result = lg.run_batch({}, api, 3, sleep=fast_sleeps.append, speed_mode="fast", rand=lambda a, b: 1.0)
check("极速批量返回速度模式", result["ok"] and result["speed_mode"] == "fast" and len(draw_calls(api)) == 3)
check("极速批量 3 连抽总睡眠为 2.0s", abs(sum(fast_sleeps) - 2.0) < 1e-6)

interrupt_sleeps = []
def stop_after_two_slices():
    return len(interrupt_sleeps) >= 2

api = FakeApi(draws=[win(), win(), win()], times=[3, 2])
result = lg.run_batch({}, api, 3, should_stop=stop_after_two_slices, sleep=interrupt_sleeps.append, rand=lambda a, b: 8.0)
check("等待期间停止可提前中断", result["ok"] and result["stopped"] and len(draw_calls(api)) == 1)
check("提前中断不等待完整动画时长", abs(sum(interrupt_sleeps) - 0.5) < 1e-6)

# 后台任务管理器：真实线程生命周期，但抽取函数仍为模拟
finished = threading.Event()
job_calls = []
def fake_job_batch(cfg, call, count, progress=None, should_stop=None, sleep=time.sleep, speed_mode=lg.DEFAULT_SPEED_MODE, **_kw):
    outcome = {
        "ok": True, "running": False, "requested": count, "completed": 1, "wins": 1,
        "results": [{"index": 1, "status": "win", "name": "模拟奖品", "picture": "", "prize_type": 3, "points": 100}],
        "remaining": 0, "activity_name": "模拟活动", "stopped": False,
        "speed_mode": speed_mode,
        "error": None, "error_kind": None,
    }
    job_calls.append((count, speed_mode))
    finished.set()
    return outcome

us.cfg_or_none = lambda: {"token": "test-only"}
us.lottery_engine.run_batch = fake_job_batch
grant = us.lottery_job_snapshot(include_grant=True)
bad_speed = us.do_lottery_start(1, grant["grant_operation_id"], grant["start_token"], speed_mode="invalid")
check("非法速度模式被拒绝且不消耗凭证", (not bad_speed["ok"]) and "速度模式" in bad_speed["msg"])
started = us.do_lottery_start(1, grant["grant_operation_id"], grant["start_token"])
duplicate = us.do_lottery_start(1, grant["grant_operation_id"], grant["start_token"])
check("后台任务成功启动", started["ok"] and started["job"]["speed_mode"] == "human")
check("重复启动请求保持幂等", duplicate.get("duplicate") and len(job_calls) == 1)
check("后台模拟任务已执行", finished.wait(2))
deadline = time.time() + 2
while us.lottery_job_snapshot()["running"] and time.time() < deadline:
    time.sleep(0.01)
job = us.lottery_job_snapshot()
check("后台完成状态不被误标为异常", not job["running"] and job["error"] is None and job["finished_at"] > 0)
check("后台结果与进度一致", job["completed"] == 1 and job["wins"] == 1 and job["speed_mode"] == "human")
check("终态保留操作 ID", job["operation_id"] == grant["grant_operation_id"])
rejected = us.do_lottery_start(1, "different-operation", "invalid-token")
check("无效操作凭证不得启动", not rejected["ok"] and rejected.get("code") == "stale_grant" and len(job_calls) == 1)

finished.clear()
grant2 = us.lottery_job_snapshot(include_grant=True)
started_fast = us.do_lottery_start(2, grant2["grant_operation_id"], grant2["start_token"], speed_mode="fast")
check("极速模式启动透传至后台任务", started_fast["ok"] and started_fast["job"]["speed_mode"] == "fast" and "极速模式" in started_fast["msg"])
check("极速模式模拟任务已执行", finished.wait(2))
deadline = time.time() + 2
while us.lottery_job_snapshot()["running"] and time.time() < deadline:
    time.sleep(0.01)
job2 = us.lottery_job_snapshot()
check("极速模式任务快照保留 speed_mode", job2["speed_mode"] == "fast" and job_calls[-1] == (2, "fast"))

valid_headers = {
    "Host": "127.0.0.1:8765", "Origin": "http://127.0.0.1:8765",
    "Sec-Fetch-Site": "same-origin", "Content-Type": "application/json; charset=utf-8",
}
check("本面板同源 JSON 请求通过校验", us.lottery_request_error(valid_headers, 8765) is None)
for name, value in (
    ("Host", "attacker.example"), ("Origin", "https://attacker.example"),
    ("Sec-Fetch-Site", "cross-site"), ("Content-Type", "text/plain"),
):
    headers = dict(valid_headers)
    headers[name] = value
    check("拒绝伪造请求头 " + name, us.lottery_request_error(headers, 8765) is not None)

print()
if fails:
    print("结果：失败 %d 项" % len(fails))
    sys.exit(1)
print("结果：批量抽奖测试全部通过")
sys.exit(0)
