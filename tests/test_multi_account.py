#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""多账号隔离管理回归测试：全本地桩替换，不发起真实网络请求、不启动浏览器。"""

import http.client
import json
import os
import shutil
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import account_store           # noqa: E402
import auth_manager as am      # noqa: E402
import creality_checkin as cc  # noqa: E402
import lottery as lt           # noqa: E402
import watch_goods as wg       # noqa: E402
import ui_server as us         # noqa: E402

fails = []


def check(name, cond):
    print(("PASS" if cond else "FAIL") + " - " + name)
    if not cond:
        fails.append(name)


_tmp = tempfile.mkdtemp(prefix="cc_multi_acct_")
_accounts_dir = os.path.join(_tmp, "accounts")
_legacy_dir = os.path.join(_tmp, "legacy")
_ui_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "ui")

_orig_accounts_dir = account_store.ACCOUNTS_DIR
_orig_quiet_call = us.quiet_call
_orig_auto_setup = us.maybe_auto_setup_tasks
_orig_tasks_remove = us.do_tasks_remove
_orig_get_tasks = us.get_tasks
_orig_login_mgr = am.login_manager
_orig_wg_call = wg.call_api
_orig_wg_notify = wg.notify
_orig_cc_call = cc.call_api
_orig_lottery_sleep = lt.time.sleep

account_store.ACCOUNTS_DIR = _accounts_dir
us.maybe_auto_setup_tasks = lambda: {"ok": True, "skipped": True}
us.do_tasks_remove = lambda: {"ok": True, "removed": []}
us.get_tasks = lambda: {
    "sign": {"exists": False, "state": "未创建", "next": "", "last": "", "result": None, "trigger": "", "matches_current_dir": False},
    "watch": {"exists": False, "state": "未创建", "next": "", "last": "", "result": None, "trigger": "", "matches_current_dir": False},
}
am.login_manager = am.BrowserLoginManager(browser_finder=lambda: (None, None))
wg.notify = lambda *a, **kw: True


def cleanup_all():
    account_store.ACCOUNTS_DIR = _orig_accounts_dir
    us.quiet_call = _orig_quiet_call
    us.maybe_auto_setup_tasks = _orig_auto_setup
    us.do_tasks_remove = _orig_tasks_remove
    us.get_tasks = _orig_get_tasks
    am.login_manager = _orig_login_mgr
    wg.call_api = _orig_wg_call
    wg.notify = _orig_wg_notify
    cc.call_api = _orig_cc_call
    lt.time.sleep = _orig_lottery_sleep
    us._set_task_notice(None)
    us._cache.clear()
    us._cancel_jobs_for_account(None)
    shutil.rmtree(_tmp, ignore_errors=True)


try:
    # ------------------------------------------------------------------
    # 1. account_store 隔离存储、唯一 device_id、防路径穿越与 5 账号上限
    # ------------------------------------------------------------------
    bad_ids = ("../etc", "CON", "aux", "bad/id", "a b", "")
    bad_rejected = True
    for bad in bad_ids:
        try:
            account_store.sanitize_account_id(bad)
            bad_rejected = False
        except account_store.AccountStoreError:
            pass
    check("account_store 拒绝路径穿越与 Windows 保留名", bad_rejected)

    store_dir = os.path.join(_tmp, "store_crud")
    ex_cfg = os.path.join(_tmp, "config.example.json")
    ex_watch = os.path.join(_tmp, "goods_watch.example.json")
    with open(ex_cfg, "w", encoding="utf-8") as f:
        json.dump({
            "model_token": "YOUR_MODEL_TOKEN_HERE",
            "model_user_id": "YOUR_MODEL_USER_ID_HERE",
            "device_id": "EXAMPLE-FIXED-DEVICE",
            "random_delay_minutes": 15,
        }, f)
    with open(ex_watch, "w", encoding="utf-8") as f:
        json.dump({"poll_interval": 180, "auto_buy": False, "notify_enabled": True, "targets": []}, f)

    created_metas = []
    for i in range(1, 6):
        m = account_store.upsert_account(
            "secret_token_%d" % i,
            "10000%d" % i,
            label="账号%d" % i,
            accounts_dir=store_dir,
            example_path=ex_cfg,
            watch_example_path=ex_watch,
        )
        created_metas.append(m)

    check("成功添加 5 个隔离账号且返回列表不含明文 token",
          len(created_metas) == 5 and "secret_token_1" not in json.dumps(account_store.list_accounts(store_dir)))

    dev_ids = {
        account_store.load_account_config("10000%d" % i, store_dir)["device_id"]
        for i in range(1, 6)
    }
    check("每个账号自动分配独立且不同于示例的 device_id",
          len(dev_ids) == 5 and "EXAMPLE-FIXED-DEVICE" not in dev_ids)

    limit_hit = False
    try:
        account_store.upsert_account("secret_token_6", "100006", accounts_dir=store_dir, example_path=ex_cfg, watch_example_path=ex_watch)
    except account_store.AccountLimitError:
        limit_hit = True
    check("第 6 个新账号被 AccountLimitError 拒绝", limit_hit)

    # 已有账号刷新凭证不触发上限
    refreshed = account_store.upsert_account(
        "secret_token_1_new", "100001", label=None,
        accounts_dir=store_dir, example_path=ex_cfg, watch_example_path=ex_watch,
    )
    check("已有账号刷新凭证允许通过且保留原备注与原 device_id",
          refreshed["label"] == "账号1"
          and account_store.load_account_config("100001", store_dir)["model_token"] == "secret_token_1_new"
          and account_store.load_account_config("100001", store_dir)["device_id"] in dev_ids)

    account_store.switch_account("100002", store_dir)
    check("switch_account 正确切换当前激活账号",
          account_store.get_active_account_id(store_dir) == "100002")

    upd = account_store.update_account("100002", label="家人号", signin_enabled=False, watch_enabled=False, set_watch_reader=True, accounts_dir=store_dir)
    check("update_account 正确更新备注、签到/监控开关及主监控通道",
          upd["label"] == "家人号" and upd["signin_enabled"] is False
          and upd["watch_enabled"] is False and upd["is_watch_reader"] is True)

    for i in range(1, 6):
        account_store.remove_account("10000%d" % i, accounts_dir=store_dir)
    check("remove_account 逐个清理后注册表与通道状态清空",
          not account_store.has_accounts(store_dir, auto_migrate=False)
          and not os.path.exists(account_store.channel_state_path(store_dir)))

    # ------------------------------------------------------------------
    # 2. 旧版根目录单账号自动迁移与重复凭证清理
    # ------------------------------------------------------------------
    os.makedirs(_legacy_dir, exist_ok=True)
    with open(os.path.join(_legacy_dir, "config.json"), "w", encoding="utf-8") as f:
        json.dump({"model_token": "legacy_tok_abc", "model_user_id": "88877766", "device_id": "legacy-dev-1"}, f)
    with open(os.path.join(_legacy_dir, "goods_watch.json"), "w", encoding="utf-8") as f:
        json.dump({"poll_interval": 180, "targets": [{"id": "g-leg", "name": "旧监控", "auto_buy": False}]}, f)
    with open(os.path.join(_legacy_dir, "watch_state.json"), "w", encoding="utf-8") as f:
        json.dump({"g-leg": {"in_stock": False, "bought": False}}, f)
    with open(os.path.join(_legacy_dir, "signin.log"), "w", encoding="utf-8") as f:
        f.write("[2026-12-01 08:30:00] legacy sign\n")

    mig_dir = os.path.join(_tmp, "migrated_accounts")
    migrated = account_store.migrate_legacy_if_needed(accounts_dir=mig_dir, legacy_root=_legacy_dir)
    mig_paths = account_store.account_paths("88877766", mig_dir)
    check("旧版根目录单账号自动迁移至 accounts/<uid>/ 并清理根目录重复文件",
          migrated
          and os.path.isfile(mig_paths["config"])
          and os.path.isfile(mig_paths["watch_cfg"])
          and os.path.isfile(mig_paths["watch_state"])
          and os.path.isfile(mig_paths["signin_log"])
          and not os.path.exists(os.path.join(_legacy_dir, "config.json"))
          and not os.path.exists(os.path.join(_legacy_dir, "goods_watch.json"))
          and account_store.get_active_account_id(mig_dir, auto_migrate=False) == "88877766")

    # ------------------------------------------------------------------
    # 3. 多账号随机错峰签到（独立日志 + 跳过关闭账号 + 单号失效不阻塞）
    # ------------------------------------------------------------------
    signin_store = os.path.join(_tmp, "signin_store")
    m1 = account_store.upsert_account("tok_s1", "200001", label="主号", accounts_dir=signin_store, example_path=ex_cfg, watch_example_path=ex_watch)
    m2 = account_store.upsert_account("tok_s2", "200002", label="副号", accounts_dir=signin_store, example_path=ex_cfg, watch_example_path=ex_watch)
    m3 = account_store.upsert_account("tok_s3", "200003", label="禁用号", accounts_dir=signin_store, example_path=ex_cfg, watch_example_path=ex_watch)
    account_store.update_account("200003", signin_enabled=False, accounts_dir=signin_store)

    signin_accounts = account_store.get_signin_accounts(accounts_dir=signin_store, auto_migrate=False)
    check("get_signin_accounts 跳过 signin_enabled=False 的账号",
          [m["id"] for m, _, _ in signin_accounts] == ["200001", "200002"])

    sleep_calls = []
    api_calls = []

    def fake_cc_call(cfg, path, payload=None, log_path=None):
        api_calls.append((cfg["model_user_id"], path, log_path))
        if cfg["model_user_id"] == "200001":
            return {"code": cc.CODE_INVALID_TOKEN, "msg": "expired"}
        if path == cc.API_CHECK:
            return {"code": 0, "result": {"hasDid": False}}
        return {"code": 0, "result": {}}

    cc.call_api = fake_cc_call
    summary = cc.run_multi_checkin(
        signin_accounts,
        check_only=False,
        no_delay=False,
        jitter_minutes=5,
        stagger_range=(180, 720),
        sleep=lambda sec: sleep_calls.append(sec),
        shuffle=lambda lst: lst.sort(key=lambda x: x[0]["id"]),  # 确定性顺序便于断言
        randint=lambda a, b: 300 if (a, b) == (180, 720) else 45,
    )
    p1 = account_store.account_paths("200001", signin_store)
    p2 = account_store.account_paths("200002", signin_store)
    check("多账号错峰签到：初始延迟 45s + 账号间错峰 300s，且单号 token 失效不阻塞后续账号",
          sleep_calls == [45, 300]
          and summary["ok_count"] == 1
          and summary["token_expired"] == ["200001"]
          and summary["exit_code"] == 2
          and os.path.isfile(p1["signin_log"])
          and os.path.isfile(p2["signin_log"])
          and "签到成功" in open(p2["signin_log"], encoding="utf-8").read()
          and "凭证已失效" in open(p1["signin_log"], encoding="utf-8").read())

    # ------------------------------------------------------------------
    # 4. 单通道共享监控（1x 拉取 + 故障转移 + 独立通知 + 错峰下单）
    # ------------------------------------------------------------------
    watch_store = os.path.join(_tmp, "watch_store")
    account_store.upsert_account("tok_w1", "300001", label="读号1", accounts_dir=watch_store, example_path=ex_cfg, watch_example_path=ex_watch)
    account_store.upsert_account("tok_w2", "300002", label="读号2", accounts_dir=watch_store, example_path=ex_cfg, watch_example_path=ex_watch)
    account_store.upsert_account("tok_w3", "300003", label="副号3", accounts_dir=watch_store, example_path=ex_cfg, watch_example_path=ex_watch)

    wp1 = account_store.account_paths("300001", watch_store)
    wp2 = account_store.account_paths("300002", watch_store)
    wp3 = account_store.account_paths("300003", watch_store)
    with open(wp1["watch_cfg"], "w", encoding="utf-8") as f:
        json.dump({"poll_interval": 180, "notify_enabled": True, "auto_buy": False, "targets": [
            {"id": "g-shared", "name": "共享商品", "auto_buy": True},
        ]}, f)
    with open(wp2["watch_cfg"], "w", encoding="utf-8") as f:
        json.dump({"poll_interval": 180, "notify_enabled": True, "auto_buy": False, "targets": [
            {"id": "g-shared", "name": "共享商品", "auto_buy": True},
            {"id": "g-only2", "name": "专属商品2", "auto_buy": False},
        ]}, f)
    with open(wp3["watch_cfg"], "w", encoding="utf-8") as f:
        json.dump({"poll_interval": 180, "notify_enabled": True, "auto_buy": False, "targets": [
            {"id": "g-delist", "name": "下架商品", "auto_buy": False},
        ]}, f)

    readers, w_entries = account_store.get_watch_accounts(accounts_dir=watch_store, auto_migrate=False)
    fetch_calls = []
    buy_calls = []
    notify_calls = []
    buy_sleeps = []

    def fake_fetch(cfg, targets):
        fetch_calls.append((cfg["model_user_id"], [t["id"] for t in targets]))
        return {
            "g-shared": {"id": "g-shared", "name": "共享商品", "stockStatus": 1, "currentQuanity": 5, "kwBeans": 100},
            "g-only2": {"id": "g-only2", "name": "专属商品2", "stockStatus": 2, "currentQuanity": 0, "kwBeans": 200},
        }, None

    def fake_wg_call(cfg, path, payload=None):
        uid = cfg["model_user_id"]
        if path == wg.ADDR_API:
            return {"code": 0, "result": {"list": [{"id": "addr-" + uid, "isDefault": 1, "name": "收件" + uid}]}}
        if path == wg.INFO_API:
            return {"code": 0, "result": {"walletUserInfo": {"kwbeans": 9999}}}
        if path == wg.BUY_API:
            buy_calls.append((uid, payload["id"], payload["address"]["id"]))
            return {"code": 0, "msg": "ok"}
        return {"code": 0, "result": {}}

    wg.call_api = fake_wg_call
    wg.notify = lambda title, body, url="": (notify_calls.append((title, body)), True)[1]

    chan_state_file = account_store.channel_state_path(watch_store)
    chan_log_file = account_store.channel_log_path(watch_store)
    chan_state = {}
    res_w = wg.run_multi_scheduled_cycle(
        readers,
        w_entries,
        chan_state,
        channel_state_path=chan_state_file,
        channel_log_path=chan_log_file,
        fetch_fn=fake_fetch,
        sleep=lambda sec: buy_sleeps.append(sec),
        rand=lambda a, b: 20.0,
    )
    st1 = wg.load_state(wp1["watch_state"])
    st2 = wg.load_state(wp2["watch_state"])
    st3 = wg.load_state(wp3["watch_state"])
    check("单通道共享监控：3 个账号仅发起 1 次目录请求（且去重汇总全部目标）",
          res_w == "ok" and len(fetch_calls) == 1
          and fetch_calls[0][0] == "300001"
          and set(fetch_calls[0][1]) == {"g-shared", "g-only2", "g-delist"})
    check("重叠开启自动购买的账号按各自凭证/地址依次下单且账号间错峰 20s",
          buy_calls == [("300001", "g-shared", "addr-300001"), ("300002", "g-shared", "addr-300002")]
          and buy_sleeps == [20.0]
          and st1.get("g-shared", {}).get("bought") is True
          and st2.get("g-shared", {}).get("bought") is True)
    check("各账号独立记录下架/到货状态并携带账号标识发送通知",
          st3.get("g-delist", {}).get("delisted") is True
          and any("读号1" in t for t, _ in notify_calls)
          and any("读号2" in t for t, _ in notify_calls)
          and any("副号3" in t for t, _ in notify_calls))

    # 主通道 token 失效时自动故障转移到下一个有效账号
    failover_calls = []

    def fake_fetch_failover(cfg, targets):
        failover_calls.append(cfg["model_user_id"])
        if cfg["model_user_id"] == "300001":
            return None, "token"
        return {"g-shared": {"id": "g-shared", "name": "共享商品", "stockStatus": 2, "currentQuanity": 0, "kwBeans": 100}}, None

    goods_fo, err_fo, used_fo, expired_fo = wg.fetch_goods_shared(readers, [{"id": "g-shared"}], fetch_fn=fake_fetch_failover)
    check("主通道账号 token 失效时自动故障转移到下一有效账号",
          err_fo is None and used_fo == "300002" and expired_fo == ["300001"] and failover_calls == ["300001", "300002"])

    # ------------------------------------------------------------------
    # 5. ui_server 多账号隔离、缓存分桶、防串号校验与互斥锁
    # ------------------------------------------------------------------
    us._cache.clear()
    us._cancel_jobs_for_account(None)

    def fake_ui_call(cfg, path, payload=None, method="POST", extra_headers=None):
        uid = cfg.get("model_user_id", "")
        if path == cc.API_CHECK:
            return {"code": 0, "result": {"hasDid": uid == "400001", "lastCheckin": {"continueStep": 10 if uid == "400001" else 2}}}
        if path == wg.INFO_API:
            return {"code": 0, "result": {"walletUserInfo": {"kwbeans": 1111 if uid == "400001" else 2222, "coin": 5}}}
        if path == wg.LIST_API:
            return {"code": 0, "result": {"totalCount": 1, "list": [{"id": "g-ui-1", "name": "UI测试商品", "stockStatus": 1, "currentQuanity": 3, "kwBeans": 100}]}}
        if path == wg.ADDR_API:
            return {"code": 0, "result": {"list": [{"id": "addr-ui-" + uid, "isDefault": 1, "name": "姓名" + uid}]}}
        if path == lt.ACTIVITY_API:
            return {"code": 0, "result": {"id": 900 + int(uid[-1]), "lotteryName": "抽奖", "endState": 2, "lotteryAwards": []}}
        if path == lt.TIMES_API:
            return {"code": 0, "result": {"myLotteryTimes": 5}}
        if path == lt.PRIZES_API:
            return {"code": 0, "result": []}
        if path == lt.CHECK_API:
            return {"code": 0, "result": {}}
        if path == lt.DRAW_API:
            time.sleep(0.06)
            return {"code": 0, "result": {"lotteryStatus": 2}}
        return {"code": 0, "result": {}}

    us.quiet_call = fake_ui_call

    r_l1 = us.do_auth_manual_login(model_token="ui_secret_tok_1", model_user_id="400001", label="主号A")
    r_l2 = us.do_auth_manual_login(model_token="ui_secret_tok_2", model_user_id="400002", label="副号B")
    check("手动登录添加两个隔离账号且当前激活为副号B",
          r_l1.get("ok") and r_l2.get("ok") and us._active_account_id() == "400002")

    ov_b = us.build_overview()
    check("build_overview 按当前激活账号 B 返回余额(2222)与地址且绝不泄露 token",
          ov_b["account"]["balance"] == 2222
          and ov_b["sign"]["hasDid"] is False
          and ov_b["address"]["selected"]["id"] == "addr-ui-400002"
          and "ui_secret_tok_1" not in json.dumps(ov_b)
          and "ui_secret_tok_2" not in json.dumps(ov_b))

    us.do_account_switch("400001")
    ov_a = us.build_overview()
    check("切换账号 A 后返回各自独立缓存数据（余额 1111 / 已签到 / 地址 addr-ui-400001）",
          ov_a["account"]["balance"] == 1111
          and ov_a["sign"]["hasDid"] is True
          and ov_a["address"]["selected"]["id"] == "addr-ui-400001")

    # 商品缓存按激活账号分桶：B 的商品缓存不能被 A 直接复用
    us._cache.clear()
    us.do_account_switch("400002")
    goods_b_first = us.goods_cached()
    us.do_account_switch("400001")
    goods_a = us.goods_cached()
    check("商品缓存按激活账号分桶存储（%s / %s 两把独立 key）"
          % (us._acct_cache_key("goods", "400001"), us._acct_cache_key("goods", "400002")),
          "400001:goods" in us._cache and "400002:goods" in us._cache
          and "goods" not in us._cache
          and us._cache["400001:goods"][1] is goods_a
          and us._cache["400002:goods"][1] is goods_b_first
          and us._cache["400001:goods"][1] is not us._cache["400002:goods"][1])

    # 切到 B 后必须拿到 B 自己的分桶缓存（objects 相同即命中 B 的桶，而非 A 的桶）
    us.do_account_switch("400002")
    goods_b_again = us.goods_cached()
    check("切号后 goods_cached() 命中各自账号分桶而非复用上一账号结果",
          goods_b_again is goods_b_first and goods_b_again is not goods_a
          and "goods" not in us._cache)
    # 恢复激活账号为 A，供后续跨账号防串号断言使用
    us.do_account_switch("400001")

    # 跨账号防串号：HTTP 接口测试
    srv = us.Server(("127.0.0.1", 0), us.Handler)
    port = srv.server_port
    t_srv = threading.Thread(target=srv.serve_forever, daemon=True)
    t_srv.start()
    try:
        def http_get(path):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            conn.request("GET", path)
            resp = conn.getresponse()
            data = json.loads(resp.read().decode("utf-8"))
            conn.close()
            return resp.status, data

        def http_post(body, extra_headers=None):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            hdrs = {
                "Host": "127.0.0.1:%d" % port,
                "Origin": "http://127.0.0.1:%d" % port,
                "Sec-Fetch-Site": "same-origin",
                "Content-Type": "application/json",
            }
            if extra_headers:
                hdrs.update(extra_headers)
            conn.request("POST", "/api/action", body=json.dumps(body).encode("utf-8"), headers=hdrs)
            resp = conn.getresponse()
            data = json.loads(resp.read().decode("utf-8"))
            conn.close()
            return resp.status, data

        st_code, accts_resp = http_get("/api/accounts")
        check("GET /api/accounts 返回脱敏列表且绝不含 token",
              st_code == 200
              and len(accts_resp.get("accounts") or []) == 2
              and "ui_secret_tok" not in json.dumps(accts_resp))

        # 携带过时 account_id=400002 请求写操作（当前激活为 400001）-> 拒绝 account_mismatch
        _, mismatch_resp = http_post({"action": "add_target", "id": "g-ui-1", "account_id": "400002"})
        check("携带过时 account_id 的写请求被 account_mismatch 拦截",
              not mismatch_resp.get("ok") and mismatch_resp.get("code") == "account_mismatch")

        # 抽奖一次性令牌随切号失效 + 跨账号并发互斥
        snap_a = us.lottery_job_snapshot(include_grant=True)
        us.do_account_switch("400002")
        stale_res = us.do_lottery_start(2, operation_id=snap_a["grant_operation_id"], token=snap_a["start_token"])
        check("切换账号后旧账号的抽奖授权令牌自动失效 (stale_grant)",
              not stale_res.get("ok") and stale_res.get("code") == "stale_grant")

        snap_b = us.lottery_job_snapshot(include_grant=True)
        start_b = us.do_lottery_start(2, operation_id=snap_b["grant_operation_id"], token=snap_b["start_token"], speed_mode="fast")
        us.do_account_switch("400001")
        snap_a2 = us.lottery_job_snapshot(include_grant=True)
        reject_a = us.do_lottery_start(1, operation_id=snap_a2["grant_operation_id"], token=snap_a2["start_token"], speed_mode="fast")
        check("账号 B 抽奖运行期间，禁止账号 A 并发启动批量抽奖",
              start_b.get("ok") and not reject_a.get("ok") and reject_a.get("code") == "running"
              and snap_a2.get("is_current_account") is False)
        us.do_lottery_stop()
        deadline = time.time() + 3.0
        while us.lottery_job_snapshot().get("running") and time.time() < deadline:
            time.sleep(0.02)

        # 第 6 个账号无论手动登录还是浏览器回调均拒绝
        for n in range(3, 6):
            us.do_auth_manual_login(model_token="ui_secret_tok_%d" % n, model_user_id="40000%d" % n)
        sixth_manual = us.do_auth_manual_login(model_token="ui_secret_tok_6", model_user_id="400006")
        check("第 6 个账号手动登录被拒绝并返回 account_limit",
              not sixth_manual.get("ok") and sixth_manual.get("code") == "account_limit")

        class _FakeProcLimit:
            def __init__(self):
                self.code = None
            def poll(self):
                return self.code
            def terminate(self):
                self.code = 0
            def wait(self, timeout=None):
                return 0
            def kill(self):
                self.code = -9

        fake_proc_lim = _FakeProcLimit()
        am.login_manager = am.BrowserLoginManager(
            browser_finder=lambda: ("MockEdge", "mock-edge.exe"),
            launcher=lambda exe, port, udd, url: fake_proc_lim,
            version_fetcher=lambda url, timeout=1.5: {"webSocketDebuggerUrl": "ws://127.0.0.1:9998/lim"},
            cookie_fetcher=lambda ws: [
                {"domain": "www.crealitycloud.cn", "name": "model_token", "value": "ui_secret_tok_6"},
                {"domain": "www.crealitycloud.cn", "name": "model_user_id", "value": "400006"},
            ],
            cdp_closer=lambda ws: setattr(fake_proc_lim, "code", 0),
            window_focuser=lambda proc, ws: None,
            poll_interval=0.02,
            cdp_ready_timeout=1.0,
        )
        us.do_auth_start_browser()
        lim_deadline = time.time() + 3.0
        while am.login_manager.snapshot()["state"] in am.BrowserLoginManager.ACTIVE_STATES and time.time() < lim_deadline:
            time.sleep(0.02)
        lim_snap = am.login_manager.snapshot()
        check("第 6 个账号浏览器回调被拒绝且会话状态转为 failed",
              lim_snap["state"] == "failed" and "上限" in (lim_snap.get("message") or ""))
        am.login_manager = am.BrowserLoginManager(browser_finder=lambda: (None, None))

        # 退出当前账号仅清理当前账号并回退到剩余账号
        cur_before_out = us._active_account_id()
        out_res = us.do_auth_logout(remove_tasks=False)
        check("退出当前账号仅移除该账号并保留其余账号",
              out_res.get("ok")
              and out_res.get("removed_id") == cur_before_out
              and out_res.get("remaining_count") == 4
              and us._active_account_id() != cur_before_out)

        # 验证 ui/index.html 前端钩子存在
        html = open(os.path.join(_ui_dir, "index.html"), "r", encoding="utf-8").read()
        for hook in ("quickAccountSelect", "accountModal", "inputAccountLabel", "account_switch", "account_update", "account_remove", "account_mismatch"):
            check("ui/index.html 包含多账号钩子：" + hook, hook in html)

    finally:
        srv.shutdown()
        srv.server_close()

finally:
    cleanup_all()

print()
if fails:
    print("结果：失败 %d 项：%s" % (len(fails), "; ".join(fails)))
    sys.exit(1)
print("结果：多账号隔离管理回归测试全部通过")
sys.exit(0)
