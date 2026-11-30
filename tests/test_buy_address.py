#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回归测试：下单接口 /api/cxy/v2/goods/buy 的收货地址解析、面板预览与切换管理。

背景：
1. 2026-11-20 自动下单返回 {"code":1,"msg":"Invalid Parameter"}，根因是只传了地址 id 字符串，
   而官网前端 sureOrder 组件传的是 userAddressList 返回的整个地址对象（含 id/name/phone/province/city 等）。
2. 已核实官网前端生产包（address-management / sureOrder）：isDefault 枚举为 {default: 1, noDefault: 2}，
   默认地址应匹配 isDefault == 1；本测试同步覆盖这一语义与面板地址预览、切换、同步及同源校验。

运行：python -B tests/test_buy_address.py（退出码 0 = 全部通过）
仅依赖标准库，不发起真实网络请求（call_api / quiet_call 已被桩替换）。
"""

import http.client
import json
import os
import shutil
import sys
import tempfile
import threading

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import watch_goods as wg  # noqa: E402
import ui_server as ui    # noqa: E402

_tmp = tempfile.mkdtemp(prefix="wg_addr_test_")
_orig_wg_log = wg.LOG_PATH
_orig_wg_call = wg.call_api
_orig_ui_watch_cfg = ui.WATCH_CFG_PATH
_orig_ui_cfg_or_none = ui.cfg_or_none
_orig_ui_quiet_call = ui.quiet_call
_orig_ui_watch_state = ui.watch_state

wg.LOG_PATH = os.path.join(_tmp, "watch.log")
ui.WATCH_CFG_PATH = os.path.join(_tmp, "goods_watch.json")
ui.watch_state = lambda: {}

ADDRS = [
    {
        "id": "addr-1",
        "name": "张三",
        "phoneAreaCode": "86",
        "phoneNumber": "13800138001",
        "isDefault": 2,
        "country": "中国",
        "province": "广东省",
        "city": "深圳市",
        "area": "南山区",
        "detail": "科技园路1号",
    },
    {
        "id": "addr-2",
        "name": "李四",
        "phoneAreaCode": "86",
        "phoneNumber": "13900139002",
        "isDefault": 1,
        "country": "中国",
        "province": "上海市",
        "city": "上海市",
        "area": "浦东新区",
        "detail": "张江路2号",
    },
    {
        "id": "addr-3",
        "name": "Alice",
        "phoneAreaCode": "1",
        "phoneNumber": "5550100",
        "isDefault": 2,
        "country": "United States",
        "province": "California",
        "city": "San Jose",
        "area": "-",
        "detail": "100 Main St",
    },
]

buy_calls = []
addr_dataset = [ADDRS]
ui_addr_dataset = [ADDRS]


def fake_call_api(cfg, path, payload=None):
    if path == wg.ADDR_API:
        return {"code": 0, "result": {"list": addr_dataset[0]}}
    if path == wg.INFO_API:
        return {"code": 0, "result": {"walletUserInfo": {"kwbeans": 9999}}}
    if path == wg.BUY_API:
        buy_calls.append(payload)
        return {"code": 0, "msg": "ok"}
    raise AssertionError("未预期的接口调用: %s" % path)


def fake_quiet_call(cfg, path, payload=None, method="POST", extra_headers=None):
    if path == wg.ADDR_API:
        return {"code": 0, "result": {"list": ui_addr_dataset[0]}}
    if path == wg.INFO_API:
        return {"code": 0, "result": {"walletUserInfo": {"kwbeans": 888, "coin": 10}}}
    if path == wg.LIST_API:
        return {"code": 0, "result": {"list": [], "totalCount": 0}}
    if path == "/api/cxy/v3/user/getCheckinInfo":
        return {"code": 0, "result": {"hasDid": True, "lastCheckin": {"continueStep": 3}}}
    return {"code": 0, "result": {}}


fails = []
total_checks = 0


def check(name, cond):
    global total_checks
    total_checks += 1
    print(("PASS" if cond else "FAIL"), "-", name)
    if not cond:
        fails.append(name)


def run_buy(wcfg):
    """走真实调用链：resolve_buy_address → try_buy，返回所用地址对象"""
    buy_calls.clear()
    wg.call_api = fake_call_api
    addr = wg.resolve_buy_address({}, wcfg)
    g = {"id": "test-product-0001", "kwBeans": 50}
    wg.try_buy({}, g, addr)
    return addr


try:
    # 1. 未配置 address_id → 取 isDefault==1 的默认地址完整对象下发
    addr = run_buy({})
    check("未配置时取 isDefault==1 的地址对象", addr is ADDRS[1])
    check("payload.address 是完整对象（含 id）",
          isinstance(buy_calls[0].get("address"), dict)
          and buy_calls[0]["address"].get("id") == "addr-2")
    check("商品 id / buyNum 正确",
          buy_calls[0]["id"] == "test-product-0001" and buy_calls[0]["buyNum"] == 1)

    # 2. 配置的 address_id 命中 → 用对应地址对象
    addr = run_buy({"address_id": "addr-1"})
    check("配置 address_id 命中时用对应地址对象", addr is ADDRS[0])
    check("命中配置时 payload.address 为该对象",
          buy_calls[0]["address"].get("id") == "addr-1")

    # 3. 配置的 address_id 不存在 → 回退官网默认地址（isDefault==1）
    addr = run_buy({"address_id": "not-exist"})
    check("配置 address_id 未命中时回退默认地址", addr is ADDRS[1])

    # 4. 所有地址均非默认（isDefault==2）→ 回退首条地址
    non_def_list = [dict(ADDRS[0], isDefault=2), dict(ADDRS[1], isDefault=2)]
    sel_first, meta_first = wg.select_buy_address(non_def_list, "")
    check("无默认地址时回退首条地址", sel_first is non_def_list[0] and meta_first["mode"] == "first")

    # 5. 地址列表为空 → resolve 返回 None，且 try_buy 不下单
    addr_dataset[0] = []
    wg.call_api = fake_call_api
    check("无地址时 resolve_buy_address 返回 None",
          wg.resolve_buy_address({}, {}) is None)
    buy_calls.clear()
    r = wg.try_buy({}, {"id": "x", "kwBeans": 50}, None)
    check("无地址时不下单（code=-3）", r.get("code") == -3 and not buy_calls)
    addr_dataset[0] = ADDRS

    # 6. 地址文本与手机号格式化（普通省市、直辖市去重、非 86 区号）
    check("普通省市格式化省略中国前缀",
          wg.format_address_text(ADDRS[0]) == "广东省 深圳市 南山区 科技园路1号")
    check("直辖市格式化去重且不重复市名",
          wg.format_address_text(ADDRS[1]) == "上海市 浦东新区 张江路2号")
    check("86 区号手机号不重复前缀，非 86 保留区号",
          wg.format_address_phone(ADDRS[0]) == "13800138001"
          and wg.format_address_phone(ADDRS[2]) == "+1 5550100")

    # 7. official_address_url：数字 UID 直达地址管理页，异常 UID 兜底商城页
    check("数字 UID 生成官网地址管理直达链接",
          ui.official_address_url({"model_user_id": "12345678"})
          == "https://www.crealitycloud.cn/user-center/12345678/address-management")
    check("缺失或非数字 UID 兜底官方商城首页",
          ui.official_address_url(None) == "https://www.crealitycloud.cn/shop-center/eshop"
          and ui.official_address_url({"model_user_id": "abc"}) == "https://www.crealitycloud.cn/shop-center/eshop")

    # 8. ui_server 地址缓存、overview 结构（绝不泄露 token）与切换/同步动作
    with open(ui.WATCH_CFG_PATH, "w", encoding="utf-8") as f:
        json.dump({"targets": [], "address_id": ""}, f)
    ui.cfg_or_none = lambda: {"model_token": "SECRET_TOK_999", "model_user_id": "987654", "device_id": "dev-1"}
    ui.quiet_call = fake_quiet_call
    ui._cache.clear()
    ui._cache["lottery"] = (9999999999, {"error": None, "times": 0, "pool": [], "prizes": [], "active": False})
    ui._cache["tasks"] = (9999999999, {"sign": {"exists": False}, "watch": {"exists": False}})

    ov = ui.build_overview()
    ov_text = json.dumps(ov, ensure_ascii=False)
    addr_ov = ov.get("address") or {}
    check("build_overview 包含 address 结构且选中官网默认地址",
          addr_ov.get("mode") == "default"
          and (addr_ov.get("selected") or {}).get("id") == "addr-2"
          and addr_ov.get("count") == 3
          and addr_ov.get("manage_url") == "https://www.crealitycloud.cn/user-center/987654/address-management")
    check("build_overview 响应中不包含 model_token",
          "SECRET_TOK_999" not in ov_text)

    # 切换为指定地址 addr-1
    r_set1 = ui.do_set_buy_address("addr-1")
    with open(ui.WATCH_CFG_PATH, "r", encoding="utf-8") as f:
        saved_wcfg = json.load(f)
    check("do_set_buy_address 成功切换并持久化 address_id",
          r_set1.get("ok") is True
          and saved_wcfg.get("address_id") == "addr-1"
          and (r_set1.get("address") or {}).get("mode") == "configured"
          and ((r_set1.get("address") or {}).get("selected") or {}).get("id") == "addr-1")

    # 拒绝不存在的 address_id
    r_bad = ui.do_set_buy_address("addr-nonexistent")
    with open(ui.WATCH_CFG_PATH, "r", encoding="utf-8") as f:
        saved_after_bad = json.load(f)
    check("do_set_buy_address 拒绝不存在的 address_id 且不覆盖原配置",
          r_bad.get("ok") is False and saved_after_bad.get("address_id") == "addr-1")

    # 恢复跟随官网默认地址
    r_reset = ui.do_set_buy_address("")
    with open(ui.WATCH_CFG_PATH, "r", encoding="utf-8") as f:
        saved_after_reset = json.load(f)
    check("do_set_buy_address 空串恢复跟随官网默认地址",
          r_reset.get("ok") is True
          and saved_after_reset.get("address_id") == ""
          and (r_reset.get("address") or {}).get("mode") == "default"
          and ((r_reset.get("address") or {}).get("selected") or {}).get("id") == "addr-2")

    # do_refresh_addresses 清缓存并反映服务端最新地址列表
    ui_addr_dataset[0] = [ADDRS[0], ADDRS[1]]
    r_ref = ui.do_refresh_addresses()
    check("do_refresh_addresses 清缓存并同步最新列表",
          r_ref.get("ok") is True and (r_ref.get("address") or {}).get("count") == 2)
    ui_addr_dataset[0] = ADDRS

    # 9. /api/action 同源校验覆盖 set_buy_address 与 refresh_addresses
    srv = ui.Server(("127.0.0.1", 0), ui.Handler)
    port = srv.server_port
    t_srv = threading.Thread(target=srv.serve_forever, daemon=True)
    t_srv.start()
    try:
        def post_action(body, headers):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            conn.request("POST", "/api/action", body=json.dumps(body).encode("utf-8"), headers=headers)
            resp = conn.getresponse()
            data = json.loads(resp.read().decode("utf-8"))
            conn.close()
            return resp.status, data

        for act in ("set_buy_address", "refresh_addresses"):
            st_host, d_host = post_action(
                {"action": act},
                {"Host": "evil.example", "Content-Type": "application/json"},
            )
            check("伪造 Host 拒绝 %s (403)" % act, st_host == 403 and d_host.get("ok") is False)
            st_ct, d_ct = post_action(
                {"action": act},
                {"Host": "127.0.0.1:%d" % port, "Content-Type": "text/plain"},
            )
            check("非 JSON Content-Type 拒绝 %s (403)" % act, st_ct == 403 and d_ct.get("ok") is False)

        st_ok, d_ok = post_action(
            {"action": "set_buy_address", "address_id": "addr-1"},
            {
                "Host": "127.0.0.1:%d" % port,
                "Origin": "http://127.0.0.1:%d" % port,
                "Sec-Fetch-Site": "same-origin",
                "Content-Type": "application/json",
            },
        )
        check("同源 JSON 请求 set_buy_address 成功",
              st_ok == 200 and d_ok.get("ok") is True and d_ok.get("address_id") == "addr-1")
    finally:
        srv.shutdown()
        srv.server_close()

    # 10. ui/index.html 地址预览、选择弹窗与确认注入钩子校验
    html_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "ui", "index.html")
    with open(html_path, "r", encoding="utf-8") as f:
        html_txt = f.read()
    for hook in ("addressPreviewBar", "addressModal", "set_buy_address", "refresh_addresses", "addressConfirmLine", "autobuyAddrLine"):
        check("ui/index.html 包含地址功能钩子：%s" % hook, hook in html_txt)

finally:
    wg.LOG_PATH = _orig_wg_log
    wg.call_api = _orig_wg_call
    ui.WATCH_CFG_PATH = _orig_ui_watch_cfg
    ui.cfg_or_none = _orig_ui_cfg_or_none
    ui.quiet_call = _orig_ui_quiet_call
    ui.watch_state = _orig_ui_watch_state
    ui._cache.clear()
    shutil.rmtree(_tmp, ignore_errors=True)

print()
if fails:
    print("结果：失败 %d/%d 项" % (len(fails), total_checks))
    sys.exit(1)
print("结果：全部 %d 项检查通过" % total_checks)
sys.exit(0)
