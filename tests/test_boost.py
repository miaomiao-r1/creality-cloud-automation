#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""助力券自动使用与抽奖分源回归测试：所有接口均为桩，不发起真实网络、助力或抽奖。"""

import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import boost as bt  # noqa: E402
import lottery as lg  # noqa: E402
import ui_server as us  # noqa: E402

fails = []


def check(name, condition):
    print(("PASS" if condition else "FAIL") + " - " + name)
    if not condition:
        fails.append(name)


def model(model_id, name=None, user_id=111, nick="作者"):
    return {
        "id": model_id, "groupName": name or ("作品" + model_id), "userId": user_id,
        "userInfo": {"nickName": nick}, "pcCovers": [{"url": "https://example.invalid/%s.png" % model_id}],
    }


class FakeApi:
    """模拟助力相关接口；permission/boost_result 可按作品 ID 指定 failType。"""

    def __init__(self, coupons=3, models=None, permission=None, boost_result=None,
                 coupon_list=None, boost_override=None):
        self.coupons = coupons
        self.models = list(models if models is not None else [])
        self.permission = permission or {}
        self.boost_result = boost_result or {}
        self.coupon_list = coupon_list
        self.boost_override = boost_override
        self.calls = []

    def __call__(self, cfg, path, payload=None, method="POST", extra_headers=None):
        self.calls.append((path, payload, method))
        if path == bt.COUNT_API:
            return {"code": 0, "result": {"count": self.coupons}}
        if path == bt.LIST_API:
            items = self.coupon_list if self.coupon_list is not None else [{"state": 1, "end": 1796788800}]
            return {"code": 0, "result": {"list": items, "count": len(items)}}
        if path == bt.USED_MODELS_API:
            page = payload["page"]
            size = bt.MODEL_PAGE_SIZE
            chunk = self.models[(page - 1) * size: page * size]
            return {"code": 0, "result": {"list": chunk, "count": len(self.models)}}
        if path == bt.CHECK_API:
            return {"code": 0, "result": {"failType": self.permission.get(payload["modelGroupId"], 0)}}
        if path == bt.BOOST_API:
            if self.boost_override is not None:
                return self.boost_override(payload)
            fail_type = self.boost_result.get(payload["modelId"], 0)
            if fail_type == 0:
                self.coupons -= 1
            return {"code": 0, "result": {"failType": fail_type}}
        raise AssertionError("未预期接口：" + path)


def boost_calls(api):
    return [call for call in api.calls if call[0] == bt.BOOST_API]


def run(api, count=None, **kw):
    kw.setdefault("sleep", lambda _: None)
    kw.setdefault("shuffle", lambda items: None)
    return bt.run_boost({}, api, count, **kw)


# ---- 只读总览 ----
api = FakeApi(coupons=8, coupon_list=[{"state": 1, "end": 300}, {"state": 1, "end": 200}, {"state": 1}])
overview = bt.load_overview({}, api)
check("总览返回可用助力券张数", overview["available"] == 8 and overview["error"] is None)
check("总览返回最近到期时间", overview["next_expire"] == 200)
check("总览不触发助力动作", not boost_calls(api))
check("总览接口失败时以 error 返回而不抛出", bt.load_overview({}, lambda *a, **k: {"code": 4, "msg": "x"})["error"] == "token")

# ---- 作品列表：去重、排除自己的作品、翻页 ----
many = [model("m%03d" % i) for i in range(45)] + [model("m000"), model("own", user_id=999)]
api = FakeApi(models=many)
listed = bt.list_used_models({}, api, own_uid="999")
check("作品按 ID 去重并跨页读取", len(listed) == 45 and len({m["id"] for m in listed}) == 45)
check("排除自己的作品", all(m["id"] != "own" for m in listed))
check("作品信息规范化", listed[0]["name"] == "作品m000" and listed[0]["author"] == "作者" and listed[0]["picture"].endswith("m000.png"))

# ---- 参数校验 ----
for value in (0, -1, 51, 1.5, True, "abc"):
    try:
        bt.validate_count(value)
        check("拒绝非法张数 %r" % (value,), False)
    except bt.BoostError as exc:
        check("拒绝非法张数 %r" % (value,), exc.kind == "invalid_count")

# ---- 正常使用：按张数助力、每个作品最多一次、结果汇总 ----
api = FakeApi(coupons=3, models=[model("a"), model("b"), model("c"), model("d")])
progress = []
result = run(api, 2, progress=progress.append)
check("按指定张数助力", result["ok"] and result["completed"] == 2 and len(boost_calls(api)) == 2)
check("助力记录包含作品名与作者", result["results"][0]["name"] == "作品a" and result["results"][0]["author"] == "作者")
check("每个作品最多助力一次", len({c[1]["modelId"] for c in boost_calls(api)}) == 2)
check("进度逐张更新", [p["completed"] for p in progress if not p["skipped"]] == [0, 1, 2])
check("结束后重新读取剩余助力券", result["remaining"] == 1)
check("助力请求不携带多余字段", all(set(c[1]) == {"modelId"} for c in boost_calls(api)))

# ---- 默认用完全部可用助力券 ----
api = FakeApi(coupons=3, models=[model("a"), model("b"), model("c"), model("d")])
result = run(api)
check("未指定张数时用完全部可用助力券", result["completed"] == 3 and result["remaining"] == 0)

# ---- 随机性：顺序由 shuffle 决定 ----
api = FakeApi(coupons=2, models=[model("a"), model("b"), model("c")])
result = run(api, 2, shuffle=lambda items: items.reverse())
check("作品顺序由随机洗牌决定", [r["model_id"] for r in result["results"]] == ["c", "b"])

# ---- 不可用作品自动换下一个 ----
api = FakeApi(
    coupons=2, models=[model("a"), model("b"), model("c"), model("d")],
    permission={"a": bt.FAIL_NOT_USED_MODEL, "b": bt.FAIL_BOOST_LIMIT},
)
result = run(api, 2)
check("不可助力作品被跳过并记录原因", [s["model_id"] for s in result["skipped"]] == ["a", "b"] and result["skipped"][1]["reason"])
check("跳过后改用其他作品完成助力", result["ok"] and [r["model_id"] for r in result["results"]] == ["c", "d"])
check("不可助力作品不发起助力请求", {c[1]["modelId"] for c in boost_calls(api)} == {"c", "d"})

# ---- BOOST_API 返回 failType > 0 时的自动跳过、进度上报与间隔等待 ----
boost_skip_progress = []
boost_skip_sleeps = []
api = FakeApi(
    coupons=2, models=[model("a"), model("b")],
    boost_result={"a": bt.FAIL_BOOST_LIMIT},
)
result = bt.run_boost(
    {}, api, 1,
    progress=boost_skip_progress.append,
    sleep=boost_skip_sleeps.append,
    shuffle=lambda items: None,
)
check("助力接口返回不可助力时自动跳过并换下一作品", result["ok"] and [r["model_id"] for r in result["results"]] == ["b"])
check("助力接口跳过记录原因并上报进度", [s["model_id"] for s in result["skipped"]] == ["a"] and any(p["skipped"] for p in boost_skip_progress))
check("助力接口跳过后按间隔等待", len(boost_skip_sleeps) >= 1 and abs(sum(boost_skip_sleeps) - bt.SKIP_INTERVAL_SECONDS) < 1e-6)

# ---- 非 dict result 容错 ----
api = FakeApi(coupons=1, models=[model("a")])
orig_call = api
def non_dict_result_call(cfg, path, payload=None, method="POST", extra_headers=None):
    if path in (bt.CHECK_API, bt.BOOST_API):
        if path == bt.BOOST_API:
            api.coupons -= 1
        api.calls.append((path, payload, method))
        return {"code": 0, "result": None}
    return orig_call(cfg, path, payload, method, extra_headers)
result = bt.run_boost({}, non_dict_result_call, 1, sleep=lambda _: None, shuffle=lambda items: None)
check("检查与助力返回非 dict result 时不报错", result["ok"] and result["completed"] == 1)

# ---- 没有可用作品：提示浏览作品，且不消耗助力券 ----
api = FakeApi(coupons=3, models=[])
try:
    run(api, 1)
    check("无作品时提示浏览作品", False)
except bt.BoostError as exc:
    check("无作品时提示浏览作品", exc.kind == "no_model" and "浏览" in str(exc) and not boost_calls(api))

api = FakeApi(coupons=2, models=[model("a", user_id=999)])
try:
    bt.run_boost({}, api, 1, own_uid="999", sleep=lambda _: None)
    check("仅有自己的作品时视为无可用作品", False)
except bt.BoostError as exc:
    check("仅有自己的作品时视为无可用作品", exc.kind == "no_model" and not boost_calls(api))

api = FakeApi(coupons=2, models=[model("a"), model("b")], permission={"a": bt.FAIL_PRIVATE_MODEL, "b": bt.FAIL_NOT_SOURCE})
result = run(api, 1)
check("全部作品都不可助力时提示浏览作品", not result["ok"] and result["error_kind"] == "no_model" and "浏览" in result["error"] and not boost_calls(api))

api = FakeApi(coupons=3, models=[model("a"), model("b")], permission={"b": bt.FAIL_NOT_USED_MODEL})
result = run(api, 3)
check("作品用尽时保留已完成的助力并提示浏览更多作品", result["completed"] == 1 and result["error_kind"] == "no_model" and "已助力 1 次" in result["error"])

# ---- 没有助力券 / 张数超过余额 ----
api = FakeApi(coupons=0, models=[model("a")])
try:
    run(api, 1)
    check("无助力券时不助力", False)
except bt.BoostError as exc:
    check("无助力券时不助力", exc.kind == "no_coupons" and not boost_calls(api) and not any(c[0] == bt.USED_MODELS_API for c in api.calls))
api = FakeApi(coupons=1, models=[model("a")])
try:
    run(api, 2)
    check("张数超过余额时拒绝", False)
except bt.BoostError as exc:
    check("张数超过余额时拒绝", exc.kind == "no_coupons" and not boost_calls(api))

# ---- 服务端返回助力券已用完 ----
api = FakeApi(coupons=3, models=[model("a"), model("b")], permission={"b": bt.FAIL_NOT_BOOST})
result = run(api, 2)
check("服务端提示助力券用完即停", result["error_kind"] == "no_coupons" and result["completed"] == 1)

# ---- 网络结果不确定：停止且不自动重试 ----
calls = {"n": 0}
def flaky(payload):
    calls["n"] += 1
    if calls["n"] == 2:
        return {"code": -1, "msg": "timeout"}
    return {"code": 0, "result": {"failType": 0}}

api = FakeApi(coupons=3, models=[model("a"), model("b"), model("c")], boost_override=flaky)
result = run(api, 3)
check("助力网络异常立即停止", not result["ok"] and result["error_kind"] == "network" and result["completed"] == 1)
check("助力网络异常不自动重试", len(boost_calls(api)) == 2 and "未自动重试" in result["error"])

# ---- 凭证失效：预检直接抛出，不助力 ----
try:
    bt.run_boost({}, lambda *a, **k: {"code": 4, "msg": "token expired"}, 1, sleep=lambda _: None)
    check("凭证失效时不助力", False)
except bt.BoostError as exc:
    check("凭证失效时不助力", exc.kind == "token")

# ---- 用户停止：当前张结束后不再助力 ----
api = FakeApi(coupons=3, models=[model("a"), model("b"), model("c")])
result = run(api, 3, should_stop=lambda: len(boost_calls(api)) >= 1)
check("用户停止后不再助力", result["stopped"] and result["ok"] and len(boost_calls(api)) == 1)

# ---- 随机等待间隔 ----
sleeps = []
api = FakeApi(coupons=3, models=[model("a"), model("b"), model("c")])
result = run(api, 3, sleep=sleeps.append, rand=lambda lo, hi: 4.0, should_stop=lambda: False)
check("张与张之间按 3–6 秒随机间隔等待", abs(sum(sleeps) - 8.0) < 1e-6)
check("间隔钳位在 3–6 秒", bt.compute_interval(lambda a, b: 0.1) == 3.0 and bt.compute_interval(lambda a, b: 99) == 6.0)

# ---- 抽奖分源：签到(6) 与 助力(5) 使用各自活动，互不干扰 ----
class LotteryApi:
    def __init__(self):
        self.calls = []
        self.activities = {
            6: {"id": 259, "lotteryName": "签到福利抽奖", "lotteryType": 6, "endState": 2, "lotteryAwards": []},
            5: {"id": 258, "lotteryName": "助力模型 赢取机器", "lotteryType": 5, "endState": 2, "lotteryAwards": []},
        }
        self.times = {259: 8, 258: 4}

    def __call__(self, cfg, path, payload=None, method="POST", extra_headers=None):
        self.calls.append((path, payload))
        if path == lg.ACTIVITY_API:
            return {"code": 0, "result": self.activities[payload["lotteryType"]]}
        if path == lg.TIMES_API:
            return {"code": 0, "result": {"myLotteryTimes": self.times[payload["lotteryId"]]}}
        if path == lg.PRIZES_API:
            return {"code": 0, "result": []}
        if path == lg.CHECK_API:
            return {"code": 0, "result": {}}
        if path == lg.DRAW_API:
            return {"code": 0, "result": {"lotteryStatus": 2}}
        raise AssertionError("未预期接口：" + path)


api = LotteryApi()
checkin_overview = lg.load_overview({}, api)
boost_overview = lg.load_overview({}, api, lg.SOURCE_BOOST)
check("默认总览仍为签到抽奖", checkin_overview["times"] == 8 and checkin_overview["source"] == "checkin")
check("助力总览读取独立的助力抽奖次数", boost_overview["times"] == 4 and boost_overview["id"] == 258 and boost_overview["source"] == "boost")
check("两类抽奖使用不同 lotteryType", (lg.ACTIVITY_API, {"lotteryType": 5, "site": ""}) in api.calls and (lg.ACTIVITY_API, {"lotteryType": 6, "site": ""}) in api.calls)

api = LotteryApi()
result = lg.run_batch({}, api, 2, sleep=lambda _: None, lottery_type=lg.BOOST_LOTTERY_TYPE)
draws = [c for c in api.calls if c[0] == lg.DRAW_API]
check("助力抽奖只消耗助力活动", result["ok"] and result["source"] == "boost" and all(c[1] == {"id": 258} for c in draws) and len(draws) == 2)
check("助力抽奖检查的是助力活动次数", (lg.TIMES_API, {"lotteryId": 258}) in api.calls and (lg.TIMES_API, {"lotteryId": 259}) not in api.calls)

api = LotteryApi()
try:
    lg.run_batch({}, api, 5, sleep=lambda _: None, lottery_type=lg.BOOST_LOTTERY_TYPE)
    check("助力抽奖次数不足时不抽（不借用签到次数）", False)
except lg.LotteryError as exc:
    check("助力抽奖次数不足时不抽（不借用签到次数）", exc.kind == "no_times" and not [c for c in api.calls if c[0] == lg.DRAW_API])

api = LotteryApi()
lg.run_batch({}, api, 1, sleep=lambda _: None)
check("默认抽奖仍使用签到活动", [c for c in api.calls if c[0] == lg.DRAW_API][0][1] == {"id": 259})

for bad in ("vip", 5, True):
    try:
        lg.validate_source(bad)
        check("拒绝非法抽奖来源 %r" % (bad,), False)
    except lg.LotteryError as exc:
        check("拒绝非法抽奖来源 %r" % (bad,), exc.kind == "invalid_source")
check("来源空值默认签到并忽略大小写", lg.validate_source(None) == "checkin" and lg.validate_source(" BOOST ") == "boost")

# ---- ui_server 后台任务：真实线程生命周期，助力函数仍为模拟 ----
us.cfg_or_none = lambda: {"token": "test-only", "model_user_id": "42"}
finished = threading.Event()
seen = []

def fake_run_boost(cfg, call, count, progress=None, should_stop=None, own_uid=None, **kw):
    seen.append((count, own_uid))
    progress({"running": True, "requested": 2, "completed": 1, "results": [{"index": 1, "name": "x"}],
              "skipped": [], "candidates": 3, "error": None})
    finished.set()
    return {
        "ok": True, "running": False, "requested": 2, "completed": 2,
        "results": [{"index": 1, "name": "x"}, {"index": 2, "name": "y"}],
        "skipped": [], "candidates": 3, "remaining": 0, "stopped": False,
        "error": None, "error_kind": None,
    }

us.boost_engine.run_boost = fake_run_boost
bad = us.do_boost_start(0)
check("非法张数被拒绝且不启动", not bad["ok"] and not seen)
started = us.do_boost_start(2)
check("助力任务成功启动", started["ok"] and "助力券" in started["msg"])
check("助力任务已执行并透传自己的 UID", finished.wait(2) and seen == [(2, "42")])
deadline = time.time() + 2
while us.boost_job_snapshot()["running"] and time.time() < deadline:
    time.sleep(0.01)
job = us.boost_job_snapshot()
check("助力任务完成状态与结果一致", not job["running"] and job["completed"] == 2 and job["error"] is None and job["finished_at"] > 0)

release = threading.Event()
def slow_run_boost(cfg, call, count, progress=None, should_stop=None, own_uid=None, **kw):
    release.wait(2)
    return {"ok": True, "running": False, "requested": 1, "completed": 0, "results": [], "skipped": [],
            "candidates": 0, "remaining": 1, "stopped": bool(should_stop()), "error": None, "error_kind": None}

us.boost_engine.run_boost = slow_run_boost
first = us.do_boost_start()
second = us.do_boost_start()
check("助力任务执行中拒绝重复启动", first["ok"] and not second["ok"] and second.get("code") == "running")
stop = us.do_boost_stop()
check("可请求停止执行中的助力任务", stop["ok"] and us.boost_job_snapshot()["cancel_requested"])
release.set()
deadline = time.time() + 2
while us.boost_job_snapshot()["running"] and time.time() < deadline:
    time.sleep(0.01)
check("停止后任务正常结束", not us.boost_job_snapshot()["running"] and us.boost_job_snapshot()["stopped"])
check("无任务时停止返回失败", not us.do_boost_stop()["ok"])

def failing_run_boost(cfg, call, count, **kw):
    raise bt.BoostError(bt.NO_MODEL_MESSAGE, "no_model")

us.boost_engine.run_boost = failing_run_boost
us.do_boost_start(1)
deadline = time.time() + 2
while us.boost_job_snapshot()["running"] and time.time() < deadline:
    time.sleep(0.01)
job = us.boost_job_snapshot()
check("无可用作品时任务以 no_model 结束并提示浏览作品", job["error_kind"] == "no_model" and "浏览" in job["error"] and not job["running"])

# ---- ui_server：抽奖任务携带来源并透传 lottery_type ----
lottery_calls = []
lottery_done = threading.Event()
def fake_batch(cfg, call, count, progress=None, should_stop=None, sleep=time.sleep,
               speed_mode=lg.DEFAULT_SPEED_MODE, lottery_type=lg.CHECKIN_LOTTERY_TYPE):
    lottery_calls.append(lottery_type)
    lottery_done.set()
    return {"ok": True, "running": False, "requested": count, "completed": 0, "wins": 0,
            "results": [], "remaining": 0, "activity_name": "x", "stopped": False,
            "speed_mode": speed_mode, "error": None, "error_kind": None,
            "source": "boost" if lottery_type == lg.BOOST_LOTTERY_TYPE else "checkin"}

us.lottery_engine.run_batch = fake_batch
grant = us.lottery_job_snapshot(include_grant=True)
bad_source = us.do_lottery_start(1, grant["grant_operation_id"], grant["start_token"], source="vip")
check("非法来源被拒绝且不消耗凭证", not bad_source["ok"] and "来源" in bad_source["msg"])
started = us.do_lottery_start(1, grant["grant_operation_id"], grant["start_token"], source="boost")
check("助力来源抽奖任务启动并标记来源", started["ok"] and started["job"]["source"] == "boost" and "助力抽奖" in started["msg"])
check("助力来源透传助力 lotteryType", lottery_done.wait(2) and lottery_calls == [lg.BOOST_LOTTERY_TYPE])
deadline = time.time() + 2
while us.lottery_job_snapshot()["running"] and time.time() < deadline:
    time.sleep(0.01)
check("抽奖任务终态保留来源", us.lottery_job_snapshot()["source"] == "boost")

lottery_done.clear()
grant = us.lottery_job_snapshot(include_grant=True)
us.do_lottery_start(1, grant["grant_operation_id"], grant["start_token"])
lottery_done.wait(2)
check("未指定来源默认为签到抽奖", lottery_calls[-1] == lg.CHECKIN_LOTTERY_TYPE)

# ---- ui_server：总览分别缓存签到/助力数据 ----
us._cache.clear()
seen_sources = []
us.lottery_engine.load_overview = lambda cfg, call, source="checkin": seen_sources.append(source) or {"times": 1, "source": source, "error": None}
us.boost_engine.load_overview = lambda cfg, call: {"available": 5, "next_expire": 1, "error": None, "msg": ""}
pack = us.boost_lottery_cached()
check("助力抽奖总览单独缓存", seen_sources == ["boost"] and "lottery_boost" in us._cache and "lottery" not in us._cache)
us.clear_lottery_cache("boost")
check("可只清除助力抽奖缓存", "lottery_boost" not in us._cache)
us.lottery_cached()
us.boost_lottery_cached()
us.clear_lottery_cache()
check("默认清除两类抽奖缓存", "lottery" not in us._cache and "lottery_boost" not in us._cache)
check("助力券缓存可读取", us.boost_coupons_cached()["available"] == 5)

# ---- ui/index.html 关键 DOM 与 JS 钩子 ----
ui_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "ui", "index.html")
with open(ui_path, "r", encoding="utf-8") as f:
    ui_html = f.read()
for marker in (
    "签到获取", "助力获取", "lotterySources", "boostPanel", "boostNotice",
    "boost_start", "boost_stop", "/api/boost/job", "lottery_boost", 'data-source="boost"',
):
    check("ui/index.html 包含钩子：" + marker, marker in ui_html)

# ---- ui_server HTTP 路由与同源校验 ----
srv = us.Server(("127.0.0.1", 0), us.Handler)
port = srv.server_address[1]
srv_thread = threading.Thread(target=srv.serve_forever, daemon=True)
srv_thread.start()
try:
    us.boost_engine.run_boost = lambda cfg, call, count, **kw: {
        "ok": True, "running": False, "requested": count or 1, "completed": count or 1,
        "results": [], "skipped": [], "candidates": 1, "remaining": 0, "stopped": False,
        "error": None, "error_kind": None,
    }
    base_url = "http://127.0.0.1:%d" % port
    with urllib.request.urlopen(base_url + "/api/boost/job", timeout=5) as resp:
        job_data = json.loads(resp.read().decode("utf-8"))
        check("GET /api/boost/job 返回任务快照", resp.status == 200 and "running" in job_data and "skipped" in job_data)

    same_origin_headers = {
        "Content-Type": "application/json",
        "Origin": base_url,
        "Sec-Fetch-Site": "same-origin",
    }
    req = urllib.request.Request(
        base_url + "/api/action",
        data=json.dumps({"action": "boost_start", "count": 1}).encode("utf-8"),
        headers=same_origin_headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=5) as resp:
        start_resp = json.loads(resp.read().decode("utf-8"))
        check("POST /api/action boost_start 同源启动成功", resp.status == 200 and start_resp["ok"])

    deadline = time.time() + 2
    while us.boost_job_snapshot()["running"] and time.time() < deadline:
        time.sleep(0.01)

    req_stop = urllib.request.Request(
        base_url + "/api/action",
        data=json.dumps({"action": "boost_stop"}).encode("utf-8"),
        headers=same_origin_headers,
        method="POST",
    )
    with urllib.request.urlopen(req_stop, timeout=5) as resp:
        stop_resp = json.loads(resp.read().decode("utf-8"))
        check("POST /api/action boost_stop 路由可达", resp.status == 200 and not stop_resp["ok"])

    req_cross = urllib.request.Request(
        base_url + "/api/action",
        data=json.dumps({"action": "boost_start", "count": 1}).encode("utf-8"),
        headers={"Content-Type": "application/json", "Origin": "https://attacker.example", "Sec-Fetch-Site": "cross-site"},
        method="POST",
    )
    try:
        urllib.request.urlopen(req_cross, timeout=5)
        check("跨源 boost_start 请求被 403 拦截", False)
    except urllib.error.HTTPError as exc:
        body = json.loads(exc.read().decode("utf-8"))
        check("跨源 boost_start 请求被 403 拦截", exc.code == 403 and not body.get("ok"))
finally:
    srv.shutdown()
    srv.server_close()

print()
if fails:
    print("结果：失败 %d 项" % len(fails))
    sys.exit(1)
print("结果：助力券与抽奖分源测试全部通过")
sys.exit(0)
