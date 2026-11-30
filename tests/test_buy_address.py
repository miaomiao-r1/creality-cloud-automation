#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回归测试：下单接口 /api/cxy/v2/goods/buy 的 address 参数必须传完整地址对象。

背景：2026-11-20 自动下单返回 {"code":1,"msg":"Invalid Parameter"}，
根因是脚本只传了地址 id 字符串，而官网前端 sureOrder 组件传的是
userAddressList 返回的整个地址对象（含 id/name/phone/province/city 等）。

运行：python tests/test_buy_address.py（退出码 0 = 全部通过）
仅依赖标准库，不发起真实网络请求（call_api 已被桩替换）。
"""

import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import watch_goods as wg  # noqa: E402

_tmp = tempfile.mkdtemp(prefix="wg_addr_test_")
wg.LOG_PATH = os.path.join(_tmp, "watch.log")

ADDRS = [
    {"id": "addr-1", "name": "张三", "isDefault": 2,
     "country": "中国", "province": "广东", "city": "深圳"},
    {"id": "addr-2", "name": "李四", "isDefault": 1,
     "country": "中国", "province": "上海", "city": "上海"},
]

buy_calls = []


def fake_call_api(cfg, path, payload=None):
    if path == wg.ADDR_API:
        return {"code": 0, "result": {"list": ADDRS}}
    if path == wg.INFO_API:
        return {"code": 0, "result": {"walletUserInfo": {"kwbeans": 9999}}}
    if path == wg.BUY_API:
        buy_calls.append(payload)
        return {"code": 0, "msg": "ok"}
    raise AssertionError("未预期的接口调用: %s" % path)


fails = []


def check(name, cond):
    print(("PASS" if cond else "FAIL"), "-", name)
    if not cond:
        fails.append(name)


def run_buy(wcfg):
    """走 真实调用链：resolve_buy_address → try_buy，返回所用地址对象"""
    buy_calls.clear()
    wg.call_api = fake_call_api
    addr = wg.resolve_buy_address({}, wcfg)
    g = {"id": "test-product-0001", "kwBeans": 50}
    wg.try_buy({}, g, addr)
    return addr


# 用例 1：未配置 address_id → 取默认地址的完整对象下发
addr = run_buy({})
check("未配置时取 isDefault==2 的地址对象", addr is ADDRS[0])
check("payload.address 是完整对象（含 id）",
      isinstance(buy_calls[0].get("address"), dict)
      and buy_calls[0]["address"].get("id") == "addr-1")
check("商品 id / buyNum 正确",
      buy_calls[0]["id"] == "test-product-0001" and buy_calls[0]["buyNum"] == 1)

# 用例 2：配置的 address_id 命中 → 用对应地址对象
addr = run_buy({"address_id": "addr-2"})
check("配置 address_id 命中时用对应地址对象", addr is ADDRS[1])
check("命中配置时 payload.address 为该对象",
      buy_calls[0]["address"].get("id") == "addr-2")

# 用例 3：配置的 address_id 不存在 → 回退默认地址（并记日志）
addr = run_buy({"address_id": "not-exist"})
check("配置 address_id 未命中时回退默认地址", addr is ADDRS[0])

# 用例 4：地址列表为空 → resolve 返回 None
wg.call_api = lambda cfg, path, payload=None: {"code": 0, "result": {"list": []}}
check("无地址时 resolve_buy_address 返回 None",
      wg.resolve_buy_address({}, {}) is None)

# 用例 5：无地址时 try_buy 不发起下单请求
buy_calls.clear()
wg.call_api = fake_call_api
r = wg.try_buy({}, {"id": "x", "kwBeans": 50}, None)
check("无地址时不下单（code=-3）", r.get("code") == -3 and not buy_calls)

print()
if fails:
    print("结果：失败 %d/%d 项" % (len(fails), 8))
    sys.exit(1)
print("结果：全部 8 项检查通过")
sys.exit(0)
