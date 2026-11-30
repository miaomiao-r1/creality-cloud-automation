#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回归测试：设置支持关闭、开启系统通知（goods_watch.json 的 notify_enabled）。

运行：python -B tests/test_notify_toggle.py（退出码 0 = 全部通过）
仅依赖标准库，不发起真实网络请求或真实系统弹窗（call_api 与 notify 已被桩替换）。
"""

import http.client
import json
import os
import sys
import tempfile
import threading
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


_tmp = tempfile.mkdtemp(prefix="wg_notify_test_")
ui.WATCH_CFG_PATH = os.path.join(_tmp, "goods_watch.json")
wg.WATCH_CFG = ui.WATCH_CFG_PATH
wg.STATE_PATH = os.path.join(_tmp, "watch_state.json")
wg.LOG_PATH = os.path.join(_tmp, "watch.log")
ui.watch_state = lambda: wg.load_state()

notifies = []
wg.notify = lambda title, body, url="": notifies.append((title, body, url, wg.USE_POPUP)) or True


def write_cfg(cfg):
    with open(ui.WATCH_CFG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def read_cfg():
    with open(ui.WATCH_CFG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


# 1. 默认值与老配置兼容
check("DEFAULT_WATCH_CFG 默认开启通知", wg.DEFAULT_WATCH_CFG.get("notify_enabled") is True)
with open(os.path.join(BASE_DIR, "goods_watch.example.json"), "r", encoding="utf-8") as f:
    ex_cfg = json.load(f)
check("goods_watch.example.json 默认开启通知", ex_cfg.get("notify_enabled") is True)
check("老配置缺少 notify_enabled 时默认视为开启", wg.is_notify_enabled({}) is True)
check("notify_enabled=False 时识别为关闭", wg.is_notify_enabled({"notify_enabled": False}) is False)

# 2. do_toggle_notify 参数校验与持久化
write_cfg({"targets": [], "use_popup": True})
r_off = ui.do_toggle_notify(False)
check("do_toggle_notify(False) 返回成功", r_off.get("ok") is True and r_off.get("notify_enabled") is False)
check("notify_enabled=false 已写入 goods_watch.json", read_cfg().get("notify_enabled") is False)

r_on = ui.do_toggle_notify(True)
check("do_toggle_notify(True) 返回成功", r_on.get("ok") is True and r_on.get("notify_enabled") is True)
check("notify_enabled=true 已写入 goods_watch.json", read_cfg().get("notify_enabled") is True)

for bad in (None, "false", 1, 0):
    rb = ui.do_toggle_notify(bad)
    check("do_toggle_notify 拒绝非布尔值 %r" % (bad,), rb.get("ok") is False)

# 3. build_overview 回传 watch.notify_enabled（含老配置缺字段兼容）
ui.goods_cached = lambda: {"items": [], "err": None}
ui.sign_cached = lambda: {"hasDid": True, "days": 1, "error": None}
ui.account_cached = lambda: {"balance": 100, "coin": 10, "error": None}
ui.lottery_cached = lambda: {"error": None, "times": 0, "pool": [], "prizes": [], "active": False}
ui.boost_lottery_cached = lambda: {"error": None, "times": 0, "pool": [], "prizes": [], "active": False}
ui.boost_coupons_cached = lambda: {"available": 0, "next_expire": None, "error": None, "msg": ""}
ui.get_tasks = lambda: {
    "sign": {"exists": False, "state": "未创建", "last": "", "next": "", "trigger": "", "result": None},
    "watch": {"exists": False, "state": "未创建", "last": "", "next": ""},
}

write_cfg({"targets": [], "use_popup": True})
ov_legacy = ui.build_overview()
check("老配置缺少字段时 build_overview 返回 notify_enabled=True",
      (ov_legacy.get("watch") or {}).get("notify_enabled") is True)

ui.do_toggle_notify(False)
ov_off = ui.build_overview()
check("关闭后 build_overview 返回 notify_enabled=False",
      (ov_off.get("watch") or {}).get("notify_enabled") is False)

# 4. do_test_notify 受开关控制，并在开启时同步 use_popup
notifies.clear()
r_test_off = ui.do_test_notify()
check("通知关闭时测试通知被拒绝且不弹窗", r_test_off.get("ok") is False and len(notifies) == 0)

write_cfg({"targets": [], "notify_enabled": True, "use_popup": False})
wg.USE_POPUP = True
notifies.clear()
r_test_on = ui.do_test_notify()
check("通知开启时测试通知发送成功并同步 use_popup=False",
      r_test_on.get("ok") is True and len(notifies) == 1 and notifies[0][3] is False)

# 5. check_once 在 notify_enabled=False 下的全场景拦截（到货 / 下架 / token 失效 / 自动下单）
notifies.clear()
buy_calls = []


def fake_api_ok(cfg, path, payload=None):
    if path == wg.LIST_API:
        return {"code": 0, "result": {"list": [
            {"id": "g-instock", "name": "补货商品", "stockStatus": 1, "currentQuanity": 3, "kwBeans": 50},
        ], "totalCount": 1}}
    if path == wg.INFO_API:
        return {"code": 0, "result": {"walletUserInfo": {"kwbeans": 9999}}}
    if path == wg.ADDR_API:
        return {"code": 0, "result": {"list": [{"id": "addr-1", "isDefault": 2}]}}
    if path == wg.BUY_API:
        buy_calls.append(payload.get("id"))
        return {"code": 0, "msg": "ok"}
    return {"code": 0, "result": {}}


wg.call_api = fake_api_ok
wcfg_off = {
    "notify_enabled": False,
    "use_popup": True,
    "notify_cooldown": 0,
    "buy_cooldown": 0,
    "buy_daily_limit": 10,
    "open_url": "https://www.crealitycloud.cn/shop-center/eshop",
    "targets": [
        {"id": "g-instock", "name": "补货商品", "auto_buy": True},
        {"id": "g-delist", "name": "下架商品", "auto_buy": False},
    ],
}
state = {}
res_ok = wg.check_once({}, wcfg_off, state)
st_in = state.get("g-instock") or {}
st_dl = state.get("g-delist") or {}
check("通知关闭时 check_once 正常完成", res_ok == "ok")
check("通知关闭时到货仍更新 in_stock 且不写 notified_at",
      st_in.get("in_stock") is True and (st_in.get("notified_at") or 0) == 0)
check("通知关闭时自动购买仍正常执行且置 bought",
      buy_calls == ["g-instock"] and st_in.get("bought") is True)
check("通知关闭时下架仍记录 delisted/delisted_at/delisted_notified_at",
      st_dl.get("delisted") is True and (st_dl.get("delisted_at") or 0) > 0
      and (st_dl.get("delisted_notified_at") or 0) > 0)
check("通知关闭时到货/自动下单/下架均不触发 wg.notify", len(notifies) == 0)

# token 失效分支
notifies.clear()
wg.call_api = lambda cfg, path, payload=None: {"code": wg.CODE_INVALID_TOKEN, "msg": "invalid"}
check("通知关闭时 token 失效返回 token 且不弹窗",
      wg.check_once({}, wcfg_off, {}) == "token" and len(notifies) == 0)

# 6. run_scheduled_cycle 退避暂停分支
notifies.clear()
wg.call_api = lambda cfg, path, payload=None: {"code": -1, "msg": "HTTP 500"}
st_bk = {}
for _ in range(3):
    st_bk[wg.NEXT_CHECK_KEY] = 0
    wg.run_scheduled_cycle({}, wcfg_off, st_bk)
check("通知关闭时连续失败仍进入退避暂停且不弹窗",
      wg.backoff_remaining(st_bk) > 0 and len(notifies) == 0)

# 7. 手动兑换 do_buy 受 notify_enabled 控制
ui.cfg_or_none = lambda: {"model_token": "tok", "model_user_id": "uid", "device_id": "dev"}
ui.quiet_goods = lambda cfg: ({
    "g-buy": {"id": "g-buy", "name": "手动商品", "stockStatus": 1, "currentQuanity": 2, "kwBeans": 100}
}, None)
ui.quiet_call = lambda cfg, path, payload=None, method="POST", extra_headers=None: (
    {"code": 0, "result": {"walletUserInfo": {"kwbeans": 500}}} if path == wg.INFO_API
    else ({"code": 0, "result": {"list": [{"id": "addr-1", "isDefault": 1}]}} if path == wg.ADDR_API
          else {"code": 0, "msg": "ok"})
)

notifies.clear()
write_cfg({"notify_enabled": False, "use_popup": True, "targets": []})
r_buy_off = ui.do_buy("g-buy")
check("通知关闭时手动兑换成功且不弹窗", r_buy_off.get("ok") is True and len(notifies) == 0)

notifies.clear()
write_cfg({"notify_enabled": True, "use_popup": True, "targets": []})
r_buy_on = ui.do_buy("g-buy")
check("通知开启时手动兑换成功并发送通知", r_buy_on.get("ok") is True and len(notifies) == 1)

# 8. 重新开启通知后 check_once 恢复发送通知
notifies.clear()
wg.call_api = fake_api_ok
wcfg_on = dict(wcfg_off, notify_enabled=True, targets=[{"id": "g-instock", "name": "补货商品", "auto_buy": False}])
st_reopen = {}
wg.check_once({}, wcfg_on, st_reopen)
check("重新开启通知后恢复发送到货通知",
      len(notifies) == 1 and notifies[0][0] == "创想云到货提醒" and (st_reopen.get("g-instock") or {}).get("notified_at", 0) > 0)

# 9. /api/action HTTP 端到端检查（toggle_notify 正常请求与同源保护）
write_cfg({"notify_enabled": True, "use_popup": True, "targets": []})
_srv = ui.Server(("127.0.0.1", 0), ui.Handler)
_port = _srv.server_port
_t = threading.Thread(target=_srv.serve_forever, daemon=True)
_t.start()
try:
    def _post_action(body, headers):
        conn = http.client.HTTPConnection("127.0.0.1", _port, timeout=3)
        conn.request("POST", "/api/action", body=json.dumps(body).encode("utf-8"), headers=headers)
        resp = conn.getresponse()
        data = json.loads(resp.read().decode("utf-8"))
        conn.close()
        return resp.status, data

    st_ok, d_ok = _post_action(
        {"action": "toggle_notify", "value": False},
        {"Host": "127.0.0.1:%d" % _port, "Content-Type": "application/json"},
    )
    check("同源 JSON toggle_notify(False) 成功",
          st_ok == 200 and d_ok.get("ok") is True and read_cfg().get("notify_enabled") is False)

    st_host, d_host = _post_action(
        {"action": "toggle_notify", "value": True},
        {"Host": "evil.example", "Content-Type": "application/json"},
    )
    check("伪造 Host 拒绝 toggle_notify (403)", st_host == 403 and d_host.get("ok") is False)

    st_ct, d_ct = _post_action(
        {"action": "toggle_notify", "value": True},
        {"Host": "127.0.0.1:%d" % _port, "Content-Type": "text/plain"},
    )
    check("非 JSON Content-Type 拒绝 toggle_notify (403)", st_ct == 403 and d_ct.get("ok") is False)
finally:
    _srv.shutdown()
    _srv.server_close()

# 10. 前端页面关键结构钩子检查
with open(os.path.join(BASE_DIR, "ui", "index.html"), "r", encoding="utf-8") as f:
    html = f.read()
for marker in ("btnToggleNotify", "notifySwitchLabel", "toggle_notify", "notify_enabled"):
    check("ui/index.html 包含通知开关钩子：%s" % marker, marker in html)

print()
if fails:
    print("失败 %d 项：%s" % (len(fails), "; ".join(fails)))
    sys.exit(1)
print("全部通过")
