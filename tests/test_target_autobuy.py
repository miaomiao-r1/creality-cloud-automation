#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回归测试：面板按商品切换自动购买开关（goods_watch.json 的 targets[].auto_buy）。

背景：原来只有一个全局自动购买开关，任一商品兑换成功还会全局停买；
改成每个监控商品独立开关后，既要能单独启停，也不能互相牵连，
同时要能兼容老配置（targets 里没有 auto_buy 字段）。

运行：python tests/test_target_autobuy.py（退出码 0 = 全部通过）
仅依赖标准库，不发起真实网络请求（配置与状态文件写入临时目录）。
"""

import http.client
import json
import os
import sys
import tempfile
import threading

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import watch_goods as wg   # noqa: E402
import ui_server as ui     # noqa: E402

fails = []


def check(name, cond):
    print(("PASS" if cond else "FAIL"), "-", name)
    if not cond:
        fails.append(name)


_tmp = tempfile.mkdtemp(prefix="wg_cfg_test_")
ui.WATCH_CFG_PATH = os.path.join(_tmp, "goods_watch.json")
wg.STATE_PATH = os.path.join(_tmp, "watch_state.json")
wg.LOG_PATH = os.path.join(_tmp, "watch.log")
ui.watch_state = lambda: wg.load_state()      # 面板读状态统一走临时文件


def write_cfg(cfg):
    with open(ui.WATCH_CFG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def read_cfg():
    with open(ui.WATCH_CFG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def sw(cfg, gid):
    for t in cfg.get("targets") or []:
        if t.get("id") == gid:
            return t.get("auto_buy")
    return None


# 1. 老配置：targets 没有 auto_buy 字段，改一个商品时把继承值固化，且互不影响
write_cfg({"auto_buy": True, "targets": [
    {"id": "t1", "name": "商品1"},
    {"id": "t2", "name": "商品2"},
]})
r = ui.do_toggle_target_autobuy("t2", False)
cfg = read_cfg()
check("关闭单个商品返回成功", r.get("ok") is True)
check("被操作的 t2 显式写为 false", sw(cfg, "t2") is False)
check("未操作的 t1 固化为继承值 true", sw(cfg, "t1") is True)

# 2. 开启单个商品 + 清除该商品的历史兑换标记（否则开关打开也不会下单）
wg.save_state({"t1": {"in_stock": True, "bought": True, "last_buy_at": 123}})
r = ui.do_toggle_target_autobuy("t1", True)
cfg = read_cfg()
check("开启单个商品写为 true", sw(cfg, "t1") is True)
check("开关由关转开时清除 bought 标记",
      (wg.load_state().get("t1") or {}).get("bought") is False)
check("提示中说明已清除兑换标记", "清除" in str(r.get("msg") or ""))

# 3. 操作不存在的商品
check("操作不存在的商品返回失败", ui.do_toggle_target_autobuy("nope", True).get("ok") is False)

# 4. 全部开启：所有商品置 true，并清除历史兑换标记与旧全局停购标记
write_cfg({"targets": [
    {"id": "t1", "name": "商品1", "auto_buy": False},
    {"id": "t2", "name": "商品2"},
]})
wg.save_state({"t1": {"bought": True}, "_buy_disabled": {"at": 1}})
r = ui.do_set_all_autobuy(True)
cfg = read_cfg()
st = wg.load_state()
check("全部开启后每个商品都是 true", sw(cfg, "t1") is True and sw(cfg, "t2") is True)
check("全部开启清除 bought 标记", (st.get("t1") or {}).get("bought") is False)
check("全部开启清除旧全局停购标记", wg.DISABLED_KEY not in st)

# 5. 全部关闭
ui.do_set_all_autobuy(False)
cfg = read_cfg()
check("全部关闭后每个商品都是 false",
      sw(cfg, "t1") is False and sw(cfg, "t2") is False)

# 6. 空监控列表
write_cfg({"targets": []})
check("监控列表为空时批量开启返回失败", ui.do_set_all_autobuy(True).get("ok") is False)

# 7. 面板列表逐项展示开关状态（老配置缺字段时按全局 auto_buy 换算）
wg.save_state({"t2": {"bought": True}})
write_cfg({"auto_buy": False, "targets": [
    {"id": "t1", "name": "商品1", "auto_buy": True},
    {"id": "t2", "name": "商品2"},
]})
items = [
    {"id": "t1", "name": "商品1", "stockStatus": 1, "currentQuanity": 2},
    {"id": "t2", "name": "商品2", "stockStatus": 2, "currentQuanity": 0},
]
rows = {row["id"]: row for row in ui.build_targets(read_cfg(), items)}
check("列表回传每个商品的开关状态", rows["t1"].get("auto_buy") is True)
check("老配置缺字段时按全局 auto_buy=false 展示", rows["t2"].get("auto_buy") is False)
check("列表回传已兑换标记", rows["t2"].get("bought") is True)

# 8. 首次运行缺失 goods_watch.json 时自动从模板初始化安全默认值
_init_tmp = tempfile.mkdtemp(prefix="wg_init_test_")
_orig_watch_cfg_path = ui.WATCH_CFG_PATH
ui.WATCH_CFG_PATH = os.path.join(_init_tmp, "goods_watch.json")
try:
    init_cfg = ui.read_watch_cfg()
    check("缺失 goods_watch.json 时自动初始化文件", os.path.exists(ui.WATCH_CFG_PATH))
    check("自动初始化配置默认安全（关自动买/空目标/空地址）",
          init_cfg.get("auto_buy") is False
          and init_cfg.get("targets") == []
          and init_cfg.get("address_id") == "")
finally:
    ui.WATCH_CFG_PATH = _orig_watch_cfg_path

# 9. /api/action 全量写接口同源校验端到端检查（绑定临时端口，不触碰 8765）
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

    for act in ("buy_goods", "toggle_all_autobuy", "test_notify", "shutdown"):
        st1, d1 = _post_action(
            {"action": act},
            {"Host": "evil.example", "Content-Type": "application/json"},
        )
        check("伪造 Host 拒绝 %s (403)" % act, st1 == 403 and d1.get("ok") is False)
        st2, d2 = _post_action(
            {"action": act},
            {"Host": "127.0.0.1:%d" % _port, "Content-Type": "text/plain"},
        )
        check("非 JSON Content-Type 拒绝 %s (403)" % act, st2 == 403 and d2.get("ok") is False)
finally:
    _srv.shutdown()
    _srv.server_close()

print()
if fails:
    print("失败 %d 项：%s" % (len(fails), "; ".join(fails)))
    sys.exit(1)
print("全部通过")
