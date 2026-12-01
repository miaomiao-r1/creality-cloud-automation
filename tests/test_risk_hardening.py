#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Wave 2 风险加固回归测试：请求头来源、429 限流熔断、预热空闲暂停、
写操作动作锁与刷新节流、商品原始缓存复用、跨账号地址/手机号复用提示。

运行：python -B tests/test_risk_hardening.py（退出码 0 = 全部通过）
仅依赖标准库，不发起真实网络请求（urllib / 计划任务 / 上游接口全部本地桩替换）。
"""

import email.message
import http.client
import inspect
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import account_store              # noqa: E402
import creality_checkin as cc     # noqa: E402
import ui_server as us            # noqa: E402
import watch_goods as wg          # noqa: E402

fails = []


def check(name, cond):
    print(("PASS" if cond else "FAIL") + " - " + name)
    if not cond:
        fails.append(name)


_tmp = tempfile.mkdtemp(prefix="cc_risk_hardening_")

_orig_accounts_dir = account_store.ACCOUNTS_DIR
_orig_quiet_call = us.quiet_call
_orig_cfg_or_none = us.cfg_or_none
_orig_watch_cfg_path = us.WATCH_CFG_PATH
_orig_wg_state_path = wg.STATE_PATH
_orig_wg_log_path = wg.LOG_PATH
_orig_wg_notify = wg.notify
_orig_cc_call = cc.call_api
_orig_urlopen = urllib.request.urlopen
_orig_last_refresh_at = us._last_refresh_at
_orig_last_activity_at = us._last_ui_activity_at

# build_overview 隔离用桩（结束时还原）
_BASELINE_STUBS = ("get_tasks", "goods_cached", "sign_cached", "account_cached",
                   "lottery_cached", "boost_lottery_cached", "boost_coupons_cached",
                   "addresses_cached", "read_watch_cfg")
_orig_stubs = {name: getattr(us, name) for name in _BASELINE_STUBS}

_CFG = {"model_token": "RISK_TOK", "model_user_id": "900001", "device_id": "dev-risk-1"}


def _fake_http_error(code, retry_after=None, body=b'{"code":1,"msg":"too many requests"}'):
    """构造带响应头与可读 body 的 HTTPError，用于模拟上游 429 / 500。"""
    headers = email.message.Message()
    if retry_after is not None:
        headers["Retry-After"] = str(retry_after)
    return urllib.error.HTTPError(
        cc.HOST + "/mock", code, "Too Many Requests", headers, io.BytesIO(body))


try:
    # 全程把账号目录指向临时目录：既避免读写宿主机真实 accounts/，
    # 也让 _is_legacy_override() 返回 False（走多账号分桶路径）。
    _accounts_dir = os.path.join(_tmp, "accounts")
    account_store.ACCOUNTS_DIR = _accounts_dir

    # ------------------------------------------------------------------
    # 1. build_headers：GET 不带 Content-Type，按路径生成贴近真实页面的 Referer
    # ------------------------------------------------------------------
    get_h = cc.build_headers(_CFG, method="GET", path=cc.API_CHECK)
    post_h = cc.build_headers(_CFG, method="POST", path=cc.API_CHECK)
    check("build_headers 对 GET 省略 Content-Type、对 POST 保留 application/json",
          "Content-Type" not in get_h and post_h.get("Content-Type") == "application/json")
    check("build_headers 使用入参 method 判定（小写 get 同样省略 Content-Type）",
          "Content-Type" not in cc.build_headers(_CFG, method="get", path=cc.API_CHECK))

    goods_referer = cc.build_headers(_CFG, method="POST", path=wg.LIST_API)["Referer"]
    buy_referer = cc.build_headers(_CFG, method="POST", path=wg.BUY_API)["Referer"]
    addr_referer = cc.build_headers(_CFG, method="POST", path=wg.ADDR_API)["Referer"]
    lottery_referer = cc.build_headers(
        _CFG, method="POST", path="/api/rest/lottery/tLottery/draw")["Referer"]
    plain_referer = cc.build_headers(_CFG, method="POST", path=cc.API_CHECK)["Referer"]
    check("商品/下单/地址路径 Referer 指向官方商城页",
          goods_referer == cc.HOST + "/shop-center/eshop"
          and buy_referer == cc.HOST + "/shop-center/eshop"
          and addr_referer == cc.HOST + "/shop-center/eshop")
    check("抽奖路径 Referer 指向分享站",
          lottery_referer == "https://share.crealitycloud.cn/")
    check("普通路径 Referer 兜底为站点首页", plain_referer == cc.HOST + "/")
    check("device_id 原样进入 __CXY_DUID_ 请求头",
          cc.build_headers(_CFG)["__CXY_DUID_"] == "dev-risk-1")

    # ------------------------------------------------------------------
    # 2. call_api / quiet_call 捕获 HTTPError(429) 时保留限流元数据
    # ------------------------------------------------------------------
    def _raise_429(req, timeout=None):
        raise _fake_http_error(429, retry_after="45")

    urllib.request.urlopen = _raise_429
    cc_res = cc.call_api(dict(_CFG), cc.API_CHECK, log_path=os.path.join(_tmp, "signin.log"))
    ui_res = us.quiet_call(dict(_CFG), cc.API_CHECK, {"a": 1})
    check("cc.call_api 遇 HTTPError(429) 返回 http_status=429 / rate_limited=True / retry_after=45",
          cc_res.get("code") == -1 and cc_res.get("msg") == "HTTP 429"
          and cc_res.get("http_status") == 429
          and cc_res.get("rate_limited") is True
          and cc_res.get("retry_after") == 45)
    check("ui_server.quiet_call 遇 HTTPError(429) 同样保留 http_status / rate_limited / retry_after",
          ui_res.get("code") == -1 and ui_res.get("msg") == "HTTP 429"
          and ui_res.get("http_status") == 429
          and ui_res.get("rate_limited") is True
          and ui_res.get("retry_after") == 45)

    def _raise_500(req, timeout=None):
        raise _fake_http_error(500, retry_after=None)

    urllib.request.urlopen = _raise_500
    cc_res500 = cc.call_api(dict(_CFG), cc.API_CHECK, log_path=os.path.join(_tmp, "signin.log"))
    ui_res500 = us.quiet_call(dict(_CFG), cc.API_CHECK, {})
    check("非 429 的 HTTP 异常保留 http_status 但 rate_limited=False",
          cc_res500.get("http_status") == 500 and cc_res500.get("rate_limited") is False
          and cc_res500.get("retry_after") is None
          and ui_res500.get("http_status") == 500 and ui_res500.get("rate_limited") is False)
    urllib.request.urlopen = _orig_urlopen

    # ------------------------------------------------------------------
    # 3. run_once / run_multi_checkin 命中 429 或风控关键词立即熔断
    # ------------------------------------------------------------------
    sign_log = os.path.join(_tmp, "one_signin.log")
    cc.call_api = lambda cfg, path, payload=None, log_path=None: {
        "code": -1, "msg": "HTTP 429", "http_status": 429,
        "rate_limited": True, "retry_after": 45,
    }
    code_429 = cc.run_once(dict(_CFG), check_only=False, log_path=sign_log)
    check("run_once 查询阶段遇 429 返回 EXIT_RISK_BLOCKED(4)",
          code_429 == cc.EXIT_RISK_BLOCKED == 4)

    it_calls = []

    def _risk_branch(cfg, path, payload=None, log_path=None):
        it_calls.append(path)
        if path == cc.API_CHECK:
            return {"code": 0, "result": {"hasDid": False}}
        return {"code": 10086, "msg": "请求过于频繁，请稍后再试"}

    cc.call_api = _risk_branch
    code_kw = cc.run_once(dict(_CFG), check_only=False, log_path=os.path.join(_tmp, "kw.log"))
    check("run_once 签到阶段命中风控关键词（频繁）返回 EXIT_RISK_BLOCKED(4) 且不再重试",
          code_kw == cc.EXIT_RISK_BLOCKED and it_calls == [cc.API_CHECK, cc.API_SIGN])

    def _mk_accounts(uids):
        return [(
            {"id": uid, "label": "号" + uid, "uid_masked": account_store.mask_uid(uid)},
            {"model_token": "tok_" + uid, "model_user_id": uid,
             "device_id": "dev_" + uid, "retry_attempts": 3, "retry_delay": 10},
            {"signin_log": os.path.join(_tmp, "sign_%s.log" % uid)},
        ) for uid in uids]

    batch_calls = []

    def _batch_429(cfg, path, payload=None, log_path=None):
        batch_calls.append((cfg["model_user_id"], path))
        return {"code": -1, "msg": "HTTP 429", "http_status": 429,
                "rate_limited": True, "retry_after": 30}

    cc.call_api = _batch_429
    summary_429 = cc.run_multi_checkin(
        _mk_accounts(["950001", "950002", "950003"]),
        check_only=False, no_delay=True,
        sleep=lambda sec: None,
        shuffle=lambda lst: lst.sort(key=lambda x: x[0]["id"]),
    )
    check("run_multi_checkin 首个账号 429 后立即熔断并中止同批次后续账号",
          summary_429["risk_blocked"] == ["950001"]
          and summary_429["exit_code"] == cc.EXIT_RISK_BLOCKED
          and len(summary_429["results"]) == 1
          and batch_calls == [("950001", cc.API_CHECK)])

    def _batch_kw(cfg, path, payload=None, log_path=None):
        batch_calls.append((cfg["model_user_id"], path))
        return {"code": 40001, "msg": "操作异常，请稍后再试"}

    batch_calls.clear()
    cc.call_api = _batch_kw
    summary_kw = cc.run_multi_checkin(
        _mk_accounts(["960001", "960002"]),
        check_only=False, no_delay=True,
        sleep=lambda sec: None,
        shuffle=lambda lst: lst.sort(key=lambda x: x[0]["id"]),
    )
    check("run_multi_checkin 命中风控关键词立即熔断且不重试、不继续下一账号",
          summary_kw["risk_blocked"] == ["960001"]
          and summary_kw["exit_code"] == cc.EXIT_RISK_BLOCKED
          and batch_calls == [("960001", cc.API_CHECK)])

    retry_calls = []

    def _net_runner(meta, cfg, paths, check_only):
        retry_calls.append(meta["id"])
        return 3   # 普通网络失败：允许按 retry_attempts 重试

    cc.call_api = _orig_cc_call
    summary_net = cc.run_multi_checkin(
        _mk_accounts(["970001"]),
        check_only=False, no_delay=True,
        sleep=lambda sec: None,
        shuffle=lambda lst: None,
        runner=_net_runner,
    )
    check("普通网络失败仍按 retry_attempts=3 重试（区别于风控熔断）",
          retry_calls == ["970001", "970001", "970001"]
          and summary_net["failed"] == ["970001"]
          and summary_net["exit_code"] == 3)

    risk_runner_calls = []

    def _risk_runner(meta, cfg, paths, check_only):
        risk_runner_calls.append(meta["id"])
        return cc.EXIT_RISK_BLOCKED

    summary_risk_runner = cc.run_multi_checkin(
        _mk_accounts(["980001", "980002"]),
        check_only=False, no_delay=True,
        sleep=lambda sec: None,
        shuffle=lambda lst: lst.sort(key=lambda x: x[0]["id"]),
        runner=_risk_runner,
    )
    check("熔断退出码 4 立即终止重试循环（仅执行 1 次）并中止后续账号",
          risk_runner_calls == ["980001"]
          and summary_risk_runner["exit_code"] == cc.EXIT_RISK_BLOCKED)

    # ------------------------------------------------------------------
    # 4. prewarm 空闲暂停判定
    # ------------------------------------------------------------------
    base_now = 1_800_000_000.0
    us.mark_ui_activity(base_now)
    check("mark_ui_activity 后 should_run_prewarm 为 True（含边界 600s）",
          us.should_run_prewarm(base_now) is True
          and us.should_run_prewarm(base_now + us.PREWARM_IDLE_SECONDS) is True)
    check("空闲超过 PREWARM_IDLE_SECONDS(600s) 后 should_run_prewarm 返回 False",
          us.should_run_prewarm(base_now + us.PREWARM_IDLE_SECONDS + 1) is False
          and us.PREWARM_IDLE_SECONDS == 600)
    check("mark_ui_activity 可注入时间戳（now 参数）并写回模块变量",
          us._last_ui_activity_at == base_now)
    prewarm_src = inspect.getsource(us.prewarm)
    check("prewarm 循环内同时判断 should_run_prewarm() 与 cfg_or_none()",
          "should_run_prewarm()" in prewarm_src
          and "cfg_or_none() is not None" in prewarm_src)
    check("ui_server 定义了动作锁与刷新节流常量",
          hasattr(us._action_lock, "acquire") and hasattr(us._action_lock, "release")
          and us.REFRESH_COOLDOWN_SECONDS == 10
          and us.CACHE_FAIL_COOLDOWN == 60)

    # ------------------------------------------------------------------
    # 5. refresh 节流 / 商品原始缓存复用
    # ------------------------------------------------------------------
    us.WATCH_CFG_PATH = os.path.join(_tmp, "goods_watch.json")
    wg.STATE_PATH = os.path.join(_tmp, "watch_state.json")
    wg.LOG_PATH = os.path.join(_tmp, "watch.log")

    # 先注册两个隔离账号：既让后续分桶缓存有明确归属，也为第 6 节复用
    accounts_dir = os.path.join(_tmp, "accounts")
    account_store.ACCOUNTS_DIR = accounts_dir
    ex_cfg = os.path.join(_tmp, "config.example.json")
    ex_watch = os.path.join(_tmp, "goods_watch.example.json")
    with open(ex_cfg, "w", encoding="utf-8") as f:
        json.dump({
            "model_token": "YOUR_MODEL_TOKEN_HERE",
            "model_user_id": "YOUR_MODEL_USER_ID_HERE",
            "device_id": "",
            "random_delay_minutes": 15,
        }, f)
    with open(ex_watch, "w", encoding="utf-8") as f:
        json.dump({"poll_interval": 180, "auto_buy": False, "notify_enabled": True,
                   "address_id": "", "targets": []}, f)

    for uid, label in (("910001", "复用号A"), ("910002", "复用号B")):
        account_store.upsert_account(
            "tok_" + uid, uid, label=label, accounts_dir=accounts_dir,
            example_path=ex_cfg, watch_example_path=ex_watch)
    account_store.switch_account("910001", accounts_dir)

    def write_watch_cfg(cfg):
        path = us._active_paths()["watch_cfg"]
        parent = os.path.dirname(os.path.abspath(path))
        if parent and not os.path.exists(parent):
            os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False)

    write_watch_cfg({"targets": [], "address_id": ""})
    us._cache.clear()
    us._last_refresh_at = 0.0
    raw_key = us._acct_cache_key("goods_raw")

    list_calls = {"n": 0}
    GOODS_PAGE = {"code": 0, "result": {"totalCount": 2, "list": [
        {"id": "g-cache-1", "name": "缓存商品1", "stockStatus": 2,
         "currentQuanity": 0, "kwBeans": 100},
        {"id": "g-cache-2", "name": "缓存商品2", "stockStatus": 1,
         "currentQuanity": 4, "kwBeans": 50},
    ]}}

    def fake_ui_call(cfg, path, payload=None, method="POST", extra_headers=None):
        if path == wg.LIST_API:
            list_calls["n"] += 1
            return GOODS_PAGE
        if path == wg.INFO_API:
            return {"code": 0, "result": {"walletUserInfo": {"kwbeans": 9999, "coin": 99}}}
        if path == wg.ADDR_API:
            return {"code": 0, "result": {"list": [
                {"id": "addr-risk", "isDefault": 1, "name": "收件人",
                 "phoneNumber": "13800138001", "province": "广东省",
                 "city": "深圳市", "detail": "科技园路1号"}]}}
        if path == wg.BUY_API:
            return {"code": 0, "msg": "ok"}
        return {"code": 0, "result": {}}

    us.quiet_call = fake_ui_call
    wg.notify = lambda *a, **kw: True

    r_add1 = us.do_add_target("g-cache-1")
    after_first = list_calls["n"]
    r_add2 = us.do_add_target("g-cache-2")
    r_buy2 = us.do_buy("g-cache-2")
    check("do_add_target 首次回源后，后续 add_target / do_buy 复用 _goods_raw_cached 不再翻页",
          r_add1.get("ok") and r_add2.get("ok") and r_buy2.get("ok")
          and after_first == 1 and list_calls["n"] == 1)
    raw_entry = us._cache.get(raw_key)
    check("原始商品缓存按 _acct_cache_key('goods_raw') 分桶存放且含全部商品",
          bool(raw_key) and isinstance(raw_entry, tuple)
          and isinstance(raw_entry[1].get("map"), dict)
          and set(raw_entry[1]["map"]) == {"g-cache-1", "g-cache-2"})

    # 缓存命中但缺少目标商品时才允许回源一次（不得每次点击都全量翻页）
    r_missing = us.do_add_target("g-not-in-cache")
    check("缓存缺少目标商品时仅回源一次并返回失败",
          not r_missing.get("ok") and list_calls["n"] == after_first + 1)

    # 缓存被清空后再次点击应只重新拉一次
    us._cache.clear()
    write_watch_cfg({"targets": [], "address_id": ""})
    before_clear = list_calls["n"]
    r_again = us.do_add_target("g-cache-2")
    check("缓存清空后重新拉取一次并正常命中",
          r_again.get("ok") and list_calls["n"] == before_clear + 1)

    # 429 时 do_add_target 立即熔断，不把错误结果缓存成正常命中
    def _list_429(cfg, path, payload=None, method="POST", extra_headers=None):
        if path == wg.LIST_API:
            list_calls["n"] += 1
            return {"code": -1, "msg": "HTTP 429", "http_status": 429,
                    "rate_limited": True, "retry_after": 30}
        return fake_ui_call(cfg, path, payload, method, extra_headers)

    us.quiet_call = _list_429
    us._cache.clear()
    first_429 = us.do_add_target("g-cache-1")
    after_429 = list_calls["n"]
    us.do_add_target("g-cache-1")
    check("do_add_target 遇 429 立即返回限流提示且失败状态进入短冷却（不重复打上游）",
          not first_429.get("ok") and "限流" in first_429.get("msg", "")
          and list_calls["n"] == after_429)
    check("限流失败结果不会被当作正常缓存命中",
          isinstance(us._cache.get(raw_key), tuple)
          and us._cache[raw_key][1].get(us._CACHE_FAIL_MARK) is True)
    us.quiet_call = fake_ui_call
    us._cache.clear()

    # refresh 节流：冷却期内返回 throttled 且不清空 _cache
    srv = us.Server(("127.0.0.1", 0), us.Handler)
    port = srv.server_port
    t_srv = threading.Thread(target=srv.serve_forever, daemon=True)
    t_srv.start()
    try:
        def post_action(body):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            headers = {
                "Host": "127.0.0.1:%d" % port,
                "Origin": "http://127.0.0.1:%d" % port,
                "Sec-Fetch-Site": "same-origin",
                "Content-Type": "application/json",
            }
            conn.request("POST", "/api/action", body=json.dumps(body).encode("utf-8"),
                         headers=headers)
            resp = conn.getresponse()
            data = json.loads(resp.read().decode("utf-8"))
            conn.close()
            return resp.status, data

        us._last_refresh_at = 0.0
        us._cache.clear()
        us._cache["sentinel"] = (time.time(), {"keep": True})
        st_ok, d_ok = post_action({"action": "refresh"})
        cleared = "sentinel" not in us._cache
        us._cache["sentinel"] = (time.time(), {"keep": True})
        st_thr, d_thr = post_action({"action": "refresh"})
        kept = "sentinel" in us._cache
        check("首次 action=refresh 返回已刷新并清空缓存",
              st_ok == 200 and d_ok.get("ok") is True
              and d_ok.get("msg") == "已刷新" and cleared)
        check("冷却期内 action=refresh 被节流（throttled=True）且不清空 _cache",
              st_thr == 200 and d_thr.get("ok") is True
              and d_thr.get("throttled") is True
              and "刷新过于频繁" in d_thr.get("msg", "")
              and kept)

        us._last_refresh_at = time.time() - us.REFRESH_COOLDOWN_SECONDS - 1
        st_again, d_again = post_action({"action": "refresh"})
        check("超过 REFRESH_COOLDOWN_SECONDS 后可再次刷新",
              st_again == 200 and d_again.get("ok") is True
              and d_again.get("throttled") is None)
    finally:
        srv.shutdown()
        srv.server_close()

    # ------------------------------------------------------------------
    # 6. 跨账号收货地址/手机号复用提示（纯本地，零上游请求）
    # ------------------------------------------------------------------
    # 账号目录已在第 5 节指向临时目录，_is_legacy_override() 因此返回 False（走多账号路径）。
    # 这里同时还原 cfg_or_none，确保跨账号检测走真实的多账号读取逻辑。
    us.quiet_call = _orig_quiet_call
    us.cfg_or_none = _orig_cfg_or_none
    us._cache.clear()
    shared_addr = {
        "id": "addr-shared", "name": "张三", "phoneAreaCode": "86",
        "phoneNumber": "13800138001", "isDefault": 1, "country": "中国",
        "province": "广东省", "city": "深圳市", "area": "南山区",
        "detail": "科技园路1号",
    }
    other_addr = {
        "id": "addr-other", "name": "李四", "phoneAreaCode": "86",
        "phoneNumber": "13900139002", "isDefault": 1, "country": "中国",
        "province": "上海市", "city": "上海市", "area": "浦东新区",
        "detail": "张江路2号",
    }

    us._cache.clear()
    probe_calls = {"n": 0}

    def _probe_call(cfg, path, payload=None, method="POST", extra_headers=None):
        probe_calls["n"] += 1
        return {"code": 0, "result": {"list": [shared_addr, other_addr]}}

    us.quiet_call = _probe_call

    def _seed_address_cache(uid, addr):
        us._cache["%s:addresses" % uid] = (time.time(), {
            "raw": [dict(addr)], "items": [us.normalize_address(addr)], "err": None,
        })

    warn_txt = "相同的收货手机号或收货地址"
    _seed_address_cache("910001", shared_addr)
    _seed_address_cache("910002", shared_addr)
    warn_shared = us.detect_cross_account_address_reuse()
    check("两个账号共用同一收货手机号/地址文本时返回中文告警",
          bool(warn_shared) and warn_txt in warn_shared and "账号关联" in warn_shared)
    check("跨账号复用检测只读本地缓存，绝不发起任何上游请求", probe_calls["n"] == 0)

    _seed_address_cache("910002", other_addr)
    check("不同收货地址时返回空串",
          us.detect_cross_account_address_reuse() == "")

    _seed_address_cache("910002", dict(other_addr, phoneNumber="13800138001"))
    check("仅手机号相同也会告警",
          warn_txt in us.detect_cross_account_address_reuse())

    _seed_address_cache("910002", dict(shared_addr, phoneNumber="13700137003"))
    check("仅完整地址文本相同也会告警",
          warn_txt in us.detect_cross_account_address_reuse())

    us._cache.clear()
    check("地址缓存缺失时返回空串且不发请求",
          us.detect_cross_account_address_reuse() == "" and probe_calls["n"] == 0)

    # build_overview 输出中携带该提示字段（其余数据源全部桩替换）
    # 注意：不能替换 cfg_or_none，否则 _is_legacy_override() 变真，跨账号检测会被跳过。
    _seed_address_cache("910001", shared_addr)
    _seed_address_cache("910002", shared_addr)
    us.get_tasks = lambda: {
        "sign": {"exists": False, "state": "未创建", "next": "", "last": ""},
        "watch": {"exists": False, "state": "未创建", "next": "", "last": ""},
    }
    us.goods_cached = lambda: {"items": [], "err": None}
    us.sign_cached = lambda: {"hasDid": False, "error": None}
    us.account_cached = lambda: {"balance": 1, "coin": 0, "error": None}
    us.lottery_cached = lambda: {"error": None, "times": 0, "pool": [],
                                 "prizes": [], "active": False}
    us.boost_lottery_cached = lambda: {"error": None, "times": 0, "pool": [],
                                       "prizes": [], "active": False}
    us.boost_coupons_cached = lambda: {"available": 0, "next_expire": None,
                                       "error": None, "msg": ""}
    us.addresses_cached = lambda: {"raw": [], "items": [], "err": None}
    us.read_watch_cfg = lambda: {"targets": [], "address_id": ""}

    ov = us.build_overview()
    check("build_overview 返回字典包含非空 address_reuse_warning",
          isinstance(ov.get("address_reuse_warning"), str)
          and warn_txt in ov["address_reuse_warning"])

finally:
    account_store.ACCOUNTS_DIR = _orig_accounts_dir
    us.quiet_call = _orig_quiet_call
    us.cfg_or_none = _orig_cfg_or_none
    us.WATCH_CFG_PATH = _orig_watch_cfg_path
    wg.STATE_PATH = _orig_wg_state_path
    wg.LOG_PATH = _orig_wg_log_path
    wg.notify = _orig_wg_notify
    cc.call_api = _orig_cc_call
    urllib.request.urlopen = _orig_urlopen
    us._last_refresh_at = _orig_last_refresh_at
    us._last_ui_activity_at = _orig_last_activity_at
    for _name, _fn in _orig_stubs.items():
        setattr(us, _name, _fn)
    us._cache.clear()
    shutil.rmtree(_tmp, ignore_errors=True)

print()
if fails:
    print("结果：失败 %d 项：%s" % (len(fails), "; ".join(fails)))
    sys.exit(1)
print("结果：风险加固回归测试全部通过")
sys.exit(0)
