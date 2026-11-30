#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""助力券自动使用。

创想云官方规则：助力券只能用于自己下载、云切片或云打印过的公开模型；
每使用一张助力券即获得 1 次「助力抽奖」机会（lotteryType=5），该次数与签到获得的
抽奖次数（lotteryType=6）完全独立。

本模块只负责：读取助力券余额、读取可助力作品、随机挑选作品逐张使用助力券。
真实的助力动作只能由 ui_server 在用户显式确认后调用；结果不确定（网络异常）时
不会自动重试，避免重复消耗助力券。
"""

import random
import time

from lottery import _sleep_interruptible

COUNT_API = "/api/cxy/v2/boost/count"
LIST_API = "/api/cxy/v2/boost/list"
CHECK_API = "/api/cxy/v2/boost/checkPermission"
BOOST_API = "/api/cxy/v2/boost/boost"
USED_MODELS_API = "/api/cxy/v3/model/listUsed"

COUPON_NOT_USED = 1
MAX_BATCH_COUNT = 50
MODEL_PAGE_SIZE = 20
MAX_MODEL_PAGES = 10
COUPON_LIST_PAGE_SIZE = 50

BOOST_INTERVAL_MIN = 3.0
BOOST_INTERVAL_MAX = 6.0
SKIP_INTERVAL_SECONDS = 0.4

# checkPermission / boost 返回的 failType（与官网前端一致）
FAIL_NOT_BOOST = 1        # 没有可用助力券
FAIL_NOT_USED_MODEL = 2   # 该模型未下载 / 云切片 / 云打印过
FAIL_PRIVATE_MODEL = 3    # 非公开上架模型
FAIL_OWNER_MODEL = 4      # 自己的模型
FAIL_BOOST_LIMIT = 5      # 同一模型助力次数已达上限
FAIL_NOT_SOURCE = 8       # 非原创模型

SKIP_REASONS = {
    FAIL_NOT_USED_MODEL: "该模型未使用过（下载、云切片或云打印）",
    FAIL_PRIVATE_MODEL: "非公开上架模型",
    FAIL_OWNER_MODEL: "自己的模型",
    FAIL_BOOST_LIMIT: "同一模型助力次数已达上限",
    FAIL_NOT_SOURCE: "非原创模型",
}

TOKEN_ERROR_CODES = {4, 5}
NO_MODEL_MESSAGE = "没有可用于助力的作品，请先浏览作品（下载、云切片或云打印）后再试"


class BoostError(Exception):
    def __init__(self, message, kind="error"):
        super().__init__(message)
        self.kind = kind


def validate_count(value, maximum=MAX_BATCH_COUNT):
    if isinstance(value, bool):
        raise BoostError("使用张数应为整数", "invalid_count")
    try:
        count = int(value)
    except (TypeError, ValueError, OverflowError):
        raise BoostError("使用张数应为整数", "invalid_count")
    if isinstance(value, float) and not value.is_integer():
        raise BoostError("使用张数应为整数", "invalid_count")
    if count < 1:
        raise BoostError("本次至少使用 1 张助力券", "invalid_count")
    if count > maximum:
        raise BoostError("单次最多使用 %d 张助力券" % maximum, "invalid_count")
    return count


def compute_interval(rand=random.uniform):
    """两次助力之间的随机等待秒数（钳位在 3–6 秒）。"""
    delay = float(rand(BOOST_INTERVAL_MIN, BOOST_INTERVAL_MAX))
    return max(BOOST_INTERVAL_MIN, min(BOOST_INTERVAL_MAX, delay))


def _raise_for_error(response):
    code = response.get("code")
    if code == 0:
        return
    message = str(response.get("msg") or "接口请求失败")
    if code in TOKEN_ERROR_CODES:
        kind = "token"
    elif code in (-1, -2):
        kind = "network"
    else:
        kind = "api"
    raise BoostError(message, kind)


def _as_int(value, default=0):
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return default


def count_available(cfg, call):
    response = call(cfg, COUNT_API, {"state": COUPON_NOT_USED})
    _raise_for_error(response)
    result = response.get("result")
    if not isinstance(result, dict) or result.get("count") is None:
        raise BoostError("未获取到助力券数量", "data")
    return _as_int(result.get("count"))


def load_overview(cfg, call):
    """只读：可用助力券张数与最近到期时间；任何失败都以 error 字段返回。"""
    try:
        available = count_available(cfg, call)
    except BoostError as exc:
        return {"available": None, "next_expire": None, "error": exc.kind, "msg": str(exc)}

    next_expire = None
    if available > 0:
        try:
            response = call(cfg, LIST_API, {
                "page": 1, "pageSize": COUPON_LIST_PAGE_SIZE, "state": COUPON_NOT_USED,
            })
            _raise_for_error(response)
            items = (response.get("result") or {}).get("list") or []
            ends = [_as_int(item.get("end")) for item in items if isinstance(item, dict) and item.get("end")]
            ends = [value for value in ends if value > 0]
            next_expire = min(ends) if ends else None
        except BoostError:
            next_expire = None
    return {"available": available, "next_expire": next_expire, "error": None, "msg": ""}


def _cover_url(item):
    for key in ("pcCovers", "covers", "editCovers"):
        covers = item.get(key)
        if isinstance(covers, list) and covers and isinstance(covers[0], dict):
            url = covers[0].get("url")
            if url:
                return url
    return ""


def normalize_model(item):
    info = item.get("userInfo") if isinstance(item.get("userInfo"), dict) else {}
    return {
        "id": str(item.get("id") or ""),
        "name": item.get("groupName") or "未命名作品",
        "author": info.get("nickName") or "",
        "user_id": str(item.get("userId") or ""),
        "picture": _cover_url(item),
    }


def list_used_models(cfg, call, own_uid=None):
    """读取「下载 / 云切片 / 云打印过」的作品；排除自己的作品，按作品 ID 去重。"""
    own_uid = str(own_uid or "")
    models = {}
    seen = set()
    for page in range(1, MAX_MODEL_PAGES + 1):
        response = call(cfg, USED_MODELS_API, {"page": page, "pageSize": MODEL_PAGE_SIZE})
        _raise_for_error(response)
        result = response.get("result")
        items = result.get("list") if isinstance(result, dict) else None
        if not items:
            break
        fresh = 0
        for item in items:
            if not isinstance(item, dict):
                continue
            model = normalize_model(item)
            if not model["id"] or model["id"] in seen:
                continue
            seen.add(model["id"])
            fresh += 1
            if own_uid and model["user_id"] == own_uid:
                continue
            models[model["id"]] = model
        total = result.get("count")
        if fresh == 0 or (isinstance(total, int) and len(seen) >= total):
            break
    return list(models.values())


def _emit(progress, state):
    if not progress:
        return
    try:
        progress(state)
    except Exception:
        # 展示进度绝不能影响已经开始的助力流程。
        pass


def _fail_message(fail_type):
    return SKIP_REASONS.get(fail_type) or "该作品暂不可助力"


def run_boost(
    cfg, call, count=None, progress=None, should_stop=None,
    sleep=time.sleep, rand=random.uniform, shuffle=random.shuffle, own_uid=None,
):
    """随机挑选可用作品逐张使用助力券。

    count 为空表示用完全部可用助力券（单次不超过 MAX_BATCH_COUNT）。
    每个作品在一次任务中最多助力一次；作品不可助力时自动换下一个。
    预检（凭证、助力券、可用作品）失败会直接抛 BoostError，不消耗任何助力券；
    进行中遇到异常即停，网络结果不确定时不自动重试。
    """
    available = count_available(cfg, call)
    if available <= 0:
        raise BoostError("当前没有可用助力券", "no_coupons")
    if count is None or count == "":
        count = min(available, MAX_BATCH_COUNT)
    else:
        count = validate_count(count)
        if count > available:
            raise BoostError("当前仅有 %d 张可用助力券，不能使用 %d 张" % (available, count), "no_coupons")

    models = list_used_models(cfg, call, own_uid=own_uid)
    if not models:
        raise BoostError(NO_MODEL_MESSAGE, "no_model")
    shuffle(models)

    results = []
    skipped = []
    stopped = False
    failure = None
    cursor = 0
    _emit(progress, {
        "running": True, "requested": count, "completed": 0, "results": [],
        "skipped": [], "candidates": len(models), "error": None,
    })

    while len(results) < count:
        if should_stop and should_stop():
            stopped = True
            break
        if cursor >= len(models):
            if results:
                failure = BoostError(
                    "已助力 %d 次；没有更多可用作品，请浏览更多作品（下载、云切片或云打印）后再试" % len(results),
                    "no_model",
                )
            else:
                failure = BoostError(NO_MODEL_MESSAGE, "no_model")
            break

        model = models[cursor]
        cursor += 1

        try:
            check = call(cfg, CHECK_API, {"modelGroupId": model["id"]})
            _raise_for_error(check)
            check_res = check.get("result")
            fail_type = _as_int(check_res.get("failType")) if isinstance(check_res, dict) else 0
            if fail_type == FAIL_NOT_BOOST:
                failure = BoostError("助力券已用完", "no_coupons")
                break
            if fail_type > 0:
                skipped.append({"model_id": model["id"], "name": model["name"], "reason": _fail_message(fail_type)})
                _emit(progress, {
                    "running": True, "requested": count, "completed": len(results),
                    "results": list(results), "skipped": list(skipped),
                    "candidates": len(models), "error": None,
                })
                if _sleep_interruptible(SKIP_INTERVAL_SECONDS, should_stop, sleep):
                    stopped = True
                    break
                continue
        except BoostError as exc:
            failure = exc
            break

        response = call(cfg, BOOST_API, {"modelId": model["id"]})
        try:
            _raise_for_error(response)
            boost_res = response.get("result")
            fail_type = _as_int(boost_res.get("failType")) if isinstance(boost_res, dict) else 0
        except BoostError as exc:
            if exc.kind == "network":
                failure = BoostError(
                    "第 %d 张助力券请求失败，结果可能已产生；已停止且未自动重试，请核对助力券数量" % (len(results) + 1),
                    "network",
                )
            else:
                failure = exc
            break

        if fail_type == FAIL_NOT_BOOST:
            failure = BoostError("助力券已用完", "no_coupons")
            break
        if fail_type > 0:
            skipped.append({"model_id": model["id"], "name": model["name"], "reason": _fail_message(fail_type)})
            _emit(progress, {
                "running": True, "requested": count, "completed": len(results),
                "results": list(results), "skipped": list(skipped),
                "candidates": len(models), "error": None,
            })
            if _sleep_interruptible(SKIP_INTERVAL_SECONDS, should_stop, sleep):
                stopped = True
                break
            continue

        results.append({
            "index": len(results) + 1, "status": "ok", "model_id": model["id"],
            "name": model["name"], "author": model["author"], "picture": model["picture"],
        })
        _emit(progress, {
            "running": True, "requested": count, "completed": len(results),
            "results": list(results), "skipped": list(skipped),
            "candidates": len(models), "error": None,
        })
        if len(results) < count:
            if _sleep_interruptible(compute_interval(rand), should_stop, sleep):
                stopped = True
                break

    remaining = None
    try:
        remaining = count_available(cfg, call)
    except BoostError:
        pass

    return {
        "ok": failure is None,
        "running": False,
        "requested": count,
        "completed": len(results),
        "results": results,
        "skipped": skipped,
        "candidates": len(models),
        "remaining": remaining,
        "stopped": stopped,
        "error": str(failure) if failure else None,
        "error_kind": failure.kind if failure else None,
    }
