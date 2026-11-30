#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回归测试：监控商品官方下架监测、系统通知与 Web 展示状态。

运行：python -B tests/test_delisted_watch.py（退出码 0 = 全部通过）
仅依赖标准库，不发起真实网络请求（call_api 与通知已被桩替换，状态写入临时目录）。
"""

import os
import sys
import tempfile
import time

BASE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, BASE_DIR)

import watch_goods as wg  # noqa: E402
import ui_server as ui    # noqa: E402

fails = []


def check(name, cond):
    print(("PASS" if cond else "FAIL"), "-", name)
    if not cond:
        fails.append(name)


_tmp = tempfile.mkdtemp(prefix="wg_delist_test_")
wg.STATE_PATH = os.path.join(_tmp, "watch_state.json")
wg.LOG_PATH = os.path.join(_tmp, "watch.log")

notifies = []
wg.notify = lambda title, body, url="": notifies.append((title, body, url)) or True

buy_calls = []


def set_goods_response(lst):
    def fake_api(cfg, path, payload=None):
        if path == wg.LIST_API:
            return {"code": 0, "result": {"list": [dict(x) for x in lst], "totalCount": len(lst)}}
        if path == wg.INFO_API:
            return {"code": 0, "result": {"walletUserInfo": {"kwbeans": 99999}}}
        if path == wg.ADDR_API:
            return {"code": 0, "result": {"list": [{"id": "addr-1", "isDefault": 2}]}}
        if path == wg.BUY_API:
            buy_calls.append(payload.get("id"))
            return {"code": 0, "msg": "ok"}
        return {"code": 0, "result": {}}

    wg.call_api = fake_api


OTHER_ITEM = {"id": "other-1", "name": "在架对照商品", "stockStatus": 2, "currentQuanity": 0, "kwBeans": 100}
WCFG_SINGLE = {
    "targets": [{"id": "t-1", "name": "限定打印机", "auto_buy": True}],
    "open_url": "https://www.crealitycloud.cn/shop-center/eshop",
    "notify_cooldown": 0,
    "buy_cooldown": 0,
    "buy_daily_limit": 10,
}

# 1. 监控商品从列表消失：标记 delisted=True、记录 delisted_at、发送下架通知、复位 in_stock
notifies.clear()
buy_calls.clear()
set_goods_response([OTHER_ITEM])
state = {"t-1": {"in_stock": True, "notified_at": 1000, "bought": False}}
res = wg.check_once({}, WCFG_SINGLE, state)
st1 = state.get("t-1") or {}
first_delisted_at = st1.get("delisted_at") or 0
check("商品消失时 check_once 返回 ok", res == "ok")
check("商品消失时标记 delisted=True 并复位 in_stock=False",
      st1.get("delisted") is True and st1.get("in_stock") is False)
check("商品消失时记录 delisted_at 与 delisted_notified_at",
      first_delisted_at > 0 and (st1.get("delisted_notified_at") or 0) > 0)
check("商品消失时发送「创想云商品下架提醒」通知且含商品名与监测时间",
      len(notifies) == 1
      and notifies[0][0] == "创想云商品下架提醒"
      and "限定打印机" in notifies[0][1]
      and wg._fmt_ts(first_delisted_at) in notifies[0][1])

# 2. 后续轮询持续下架：不再重复发通知，保留首次 delisted_at
notifies.clear()
time.sleep(1.1)
wg.check_once({}, WCFG_SINGLE, state)
st2 = state.get("t-1") or {}
check("持续下架时不重复发送通知", len(notifies) == 0)
check("持续下架时保留首次 delisted_at", st2.get("delisted_at") == first_delisted_at)

# 3. stockStatus == 0（显式已下架）：同样触发下架判定与通知，且不触发自动下单
notifies.clear()
buy_calls.clear()
set_goods_response([
    OTHER_ITEM,
    {"id": "t-0", "name": "显式下架商品", "stockStatus": 0, "currentQuanity": 10, "kwBeans": 50},
])
state0 = {}
wg.check_once({}, {"targets": [{"id": "t-0", "name": "显式下架商品", "auto_buy": True}]}, state0)
st0 = state0.get("t-0") or {}
check("stockStatus=0 时判定为已下架并通知",
      st0.get("delisted") is True and len(notifies) == 1 and "显式下架商品" in notifies[0][1])
check("stockStatus=0 时不触发自动下单", buy_calls == [])

# 4. 目录返回为空（疑似接口抖动）：防误报保护生效
notifies.clear()
set_goods_response([])
state_empty = {"t-1": {"in_stock": False, "notified_at": 0, "bought": False}}
wg.check_once({}, WCFG_SINGLE, state_empty)
check("空目录时不误标 delisted 也不发通知",
      not (state_empty.get("t-1") or {}).get("delisted") and len(notifies) == 0)

# 5. 商品重新上架（有货）→ 清零下架状态并触发到货提醒；之后再次下架 → 记录新时间并再次通知
notifies.clear()
buy_calls.clear()
set_goods_response([
    {"id": "t-1", "name": "限定打印机", "stockStatus": 1, "currentQuanity": 5, "kwBeans": 100},
])
wg.check_once({}, {"targets": [{"id": "t-1", "name": "限定打印机", "auto_buy": False}]}, state)
st_re = state.get("t-1") or {}
check("重新上架后清零 delisted/delisted_at/delisted_notified_at",
      st_re.get("delisted") is False
      and st_re.get("delisted_at") == 0
      and st_re.get("delisted_notified_at") == 0)
check("重新上架且有货时正常触发到货提醒",
      len(notifies) == 1 and notifies[0][0] == "创想云到货提醒")

notifies.clear()
time.sleep(1.1)
set_goods_response([OTHER_ITEM])
wg.check_once({}, WCFG_SINGLE, state)
st_re_delist = state.get("t-1") or {}
check("重新上架后再次下架会记录新监测时间并再次发通知",
      st_re_delist.get("delisted") is True
      and (st_re_delist.get("delisted_at") or 0) > first_delisted_at
      and len(notifies) == 1
      and notifies[0][0] == "创想云商品下架提醒")

# 6. Web 先发现下架、后台后轮询：build_targets 写入 delisted_at（delisted_notified_at=0），随后 check_once 补发通知且沿用同一 delisted_at
wg.save_state({})
wcfg_web = {"targets": [{"id": "t-web", "name": "Web先发现商品", "auto_buy": False}]}
items_ok = [ui.normalize_goods(OTHER_ITEM)]
rows = {r["id"]: r for r in ui.build_targets(wcfg_web, items_ok, goods_err=None)}
web_row = rows["t-web"]
web_delisted_at = web_row.get("delistedAt") or 0
persisted = wg.load_state().get("t-web") or {}
check("Web 首次发现缺失时返回已下架状态与监测时间",
      web_row.get("delisted") is True
      and web_row.get("statusText") == "已下架"
      and web_row.get("statusKind") == "bad"
      and web_delisted_at > 0)
check("Web 落盘 delisted_at 且不提前标为已通知",
      persisted.get("delisted") is True
      and persisted.get("delisted_at") == web_delisted_at
      and (persisted.get("delisted_notified_at") or 0) == 0)

notifies.clear()
time.sleep(1.1)
set_goods_response([OTHER_ITEM])
state_after_web = wg.load_state()
wg.check_once({}, wcfg_web, state_after_web)
check("后台随后轮询仍补发一次下架通知且沿用 Web 首次监测时间",
      len(notifies) == 1
      and notifies[0][0] == "创想云商品下架提醒"
      and (state_after_web.get("t-web") or {}).get("delisted_at") == web_delisted_at
      and wg._fmt_ts(web_delisted_at) in notifies[0][1])

# 7. 接口失败（goods_err="network", items=[]）：不误标已下架，但保留已有真实下架状态
wg.save_state({
    "t-new": {"in_stock": False},
    "t-old": {"in_stock": False, "delisted": True, "delisted_at": 1700000000},
})
wcfg_err = {"targets": [
    {"id": "t-new", "name": "未下架商品"},
    {"id": "t-old", "name": "此前已下架商品"},
]}
rows_err = {r["id"]: r for r in ui.build_targets(wcfg_err, [], goods_err="network")}
st_after_err = wg.load_state()
check("接口失败时不误标未下架商品为已下架",
      rows_err["t-new"].get("delisted") is False
      and rows_err["t-new"].get("statusText") == "待刷新"
      and not (st_after_err.get("t-new") or {}).get("delisted"))
check("接口失败时保留此前已记录的下架状态与时间",
      rows_err["t-old"].get("delisted") is True
      and rows_err["t-old"].get("statusText") == "已下架"
      and rows_err["t-old"].get("delistedAt") == 1700000000)

# 8. 前端页面关键结构钩子检查
html_path = os.path.join(BASE_DIR, "ui", "index.html")
with open(html_path, "r", encoding="utf-8") as f:
    html = f.read()
for marker in ("delistedBanner", "delistedAt", "fmtDateTime", "delisted-time", "is-delisted"):
    check("ui/index.html 包含下架展示钩子：%s" % marker, marker in html)

print()
if fails:
    print("失败 %d 项：%s" % (len(fails), "; ".join(fails)))
    sys.exit(1)
print("全部通过")
