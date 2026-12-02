#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""签到抽奖的只读数据整理与一键批量抽取。

真实抽奖接口只能由 ui_server 在用户显式确认后调用。本模块不自动重试
结果不确定的抽奖请求，避免网络超时时重复消耗次数。
"""

import random
import time

ACTIVITY_API = "/api/rest/lottery/tLottery/getBoostLottery"
CHECK_API = "/api/rest/lottery/tLottery/checkLottery"
DRAW_API = "/api/rest/lottery/tLottery/lottery"
TIMES_API = "/api/rest/lottery/tLottery/getMyLotteryTimes"
PRIZES_API = "/api/rest/lottery/tLottery/myPrize"

CHECKIN_LOTTERY_TYPE = 6
# 助力券使用成功后获得的「助力抽奖」活动（官网 boost-sign-in?activeChannel=5），
# 与签到抽奖（lotteryType=6）是两个独立活动，次数、奖池、奖品记录互不通用。
BOOST_LOTTERY_TYPE = 5

SOURCE_CHECKIN = "checkin"
SOURCE_BOOST = "boost"
DEFAULT_SOURCE = SOURCE_CHECKIN
LOTTERY_SOURCES = {
    SOURCE_CHECKIN: CHECKIN_LOTTERY_TYPE,
    SOURCE_BOOST: BOOST_LOTTERY_TYPE,
}
SOURCE_LABELS = {SOURCE_CHECKIN: "签到福利抽奖", SOURCE_BOOST: "助力抽奖"}
# 官方 H5 请求封装在未设置 lotteryChannel cookie 时使用数值 1。
LOTTERY_ACTION_HEADERS = {"__LOTTERY_CH_": "1"}
MAX_BATCH_COUNT = 100
DRAW_INTERVAL_SECONDS = 0.8

SPEED_MODE_HUMAN = "human"
SPEED_MODE_FAST = "fast"
DEFAULT_SPEED_MODE = SPEED_MODE_HUMAN
VALID_SPEED_MODES = (SPEED_MODE_HUMAN, SPEED_MODE_FAST)

FAST_INTERVAL_SECONDS = DRAW_INTERVAL_SECONDS  # 兼容旧引用，实际极速间隔取随机区间
FAST_INTERVAL_MIN = 0.8
FAST_INTERVAL_MAX = 1.4
HUMAN_INTERVAL_MIN = 5.0
HUMAN_INTERVAL_MAX = 9.0
SLEEP_SLICE_SECONDS = 0.25

STATUS_WIN = 1
STATUS_NO_WIN = 2
STATUS_ENDED = 3
STATUS_NO_TIMES = 4
ACTIVITY_DOING = 2
TOKEN_ERROR_CODES = {4, 5}


class LotteryError(Exception):
    def __init__(self, message, kind="error"):
        super().__init__(message)
        self.kind = kind


def validate_count(value):
    if isinstance(value, bool):
        raise LotteryError("抽奖次数应为整数", "invalid_count")
    try:
        count = int(value)
    except (TypeError, ValueError, OverflowError):
        raise LotteryError("抽奖次数应为整数", "invalid_count")
    if isinstance(value, float) and not value.is_integer():
        raise LotteryError("抽奖次数应为整数", "invalid_count")
    if count < 1:
        raise LotteryError("本次至少抽取 1 次", "invalid_count")
    if count > MAX_BATCH_COUNT:
        raise LotteryError("单次批量最多抽取 %d 次" % MAX_BATCH_COUNT, "invalid_count")
    return count


def validate_source(value):
    """校验抽奖次数来源（签到 / 助力），空值默认为签到。"""
    if value is None or value == "":
        return DEFAULT_SOURCE
    if isinstance(value, bool) or not isinstance(value, str):
        raise LotteryError("不支持的抽奖来源", "invalid_source")
    source = value.strip().lower()
    if source in LOTTERY_SOURCES:
        return source
    raise LotteryError("不支持的抽奖来源", "invalid_source")


def lottery_type_for_source(value):
    return LOTTERY_SOURCES[validate_source(value)]


def _source_for_type(lottery_type):
    for source, type_id in LOTTERY_SOURCES.items():
        if type_id == lottery_type:
            return source
    return DEFAULT_SOURCE


def validate_speed_mode(value):
    """校验抽奖速度模式，空值默认为拟人节奏。"""
    if value is None or value == "":
        return DEFAULT_SPEED_MODE
    if isinstance(value, bool) or not isinstance(value, str):
        raise LotteryError("不支持的抽奖速度模式", "invalid_speed_mode")
    mode = value.strip().lower()
    if mode in VALID_SPEED_MODES:
        return mode
    raise LotteryError("不支持的抽奖速度模式", "invalid_speed_mode")


def compute_draw_interval(speed_mode=DEFAULT_SPEED_MODE, rand=random.uniform):
    """根据速度模式计算两次抽奖之间的等待秒数。

    极速模式在 0.8–1.4 秒之间随机取值并钳位，避免恒定节拍形成零方差机器特征。
    """
    mode = validate_speed_mode(speed_mode)
    if mode == SPEED_MODE_FAST:
        delay = float(rand(FAST_INTERVAL_MIN, FAST_INTERVAL_MAX))
        return max(FAST_INTERVAL_MIN, min(FAST_INTERVAL_MAX, delay))
    delay = float(rand(HUMAN_INTERVAL_MIN, HUMAN_INTERVAL_MAX))
    return max(HUMAN_INTERVAL_MIN, min(HUMAN_INTERVAL_MAX, delay))


def _sleep_interruptible(seconds, should_stop, sleep):
    """支持在等待期间按切片提前响应停止请求。"""
    if seconds <= 0:
        return bool(should_stop and should_stop())
    if not should_stop:
        sleep(seconds)
        return False
    remaining = float(seconds)
    while remaining > 0:
        if should_stop():
            return True
        step = min(SLEEP_SLICE_SECONDS, remaining)
        sleep(step)
        remaining -= step
    return bool(should_stop())


def _raise_for_error(response, action_label="抽奖请求"):
    # 限流/风控优先于普通错误码判定：命中后立即熔断，不做任何重试。
    if response.get("http_status") == 429 or response.get("rate_limited"):
        raise LotteryError(
            "%s触发上游限流（HTTP 429），已立即停止，请稍后再试" % action_label,
            "ratelimit",
        )
    code = response.get("code")
    if code == 0:
        return
    message = str(response.get("msg") or "接口请求失败")
    if code in TOKEN_ERROR_CODES:
        kind = "token"
    elif code in (-1, -2):
        kind = "network"
    elif code == 2100579:
        kind = "no_times"
    else:
        kind = "api"
    raise LotteryError(message, kind)


def _activity(cfg, call, lottery_type=CHECKIN_LOTTERY_TYPE):
    response = call(cfg, ACTIVITY_API, {"lotteryType": lottery_type, "site": ""}, method="GET")
    _raise_for_error(response, "读取抽奖活动")
    result = response.get("result")
    if not isinstance(result, dict) or result.get("id") is None:
        label = SOURCE_LABELS[_source_for_type(lottery_type)]
        raise LotteryError("未获取到当前%s活动" % label, "data")
    return result


def _remaining(cfg, call, activity_id):
    response = call(cfg, TIMES_API, {"lotteryId": activity_id}, method="GET")
    _raise_for_error(response, "读取剩余抽奖次数")
    result = response.get("result")
    value = result.get("myLotteryTimes") if isinstance(result, dict) else None
    if value is None:
        raise LotteryError("未获取到剩余抽奖次数", "data")
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        raise LotteryError("剩余抽奖次数格式异常", "data")


def normalize_pool_award(award):
    is_thank = award.get("awardsType") == 1
    name = award.get("awardName") or award.get("awardLevel") or ("谢谢参与" if is_thank else "神秘奖品")
    return {
        "id": award.get("id"),
        "name": name,
        "level": award.get("awardLevel") or "",
        "picture": award.get("awardPicture") or award.get("awardIntroductionPicture") or "",
        "prize_type": award.get("prizeType"),
        "points": award.get("coolVidoNum") or 0,
        "is_thank": is_thank,
    }


def normalize_prize(prize):
    return {
        "award_id": prize.get("awardId"),
        "name": prize.get("awardName") or prize.get("awardValue") or "奖品",
        "value": prize.get("awardValue") or "",
        "picture": prize.get("prizePicture") or "",
        "prize_type": prize.get("prizeType"),
        "win_id": prize.get("winAwardNum") or "",
        "code_use_status": prize.get("codeUseStatus"),
        "create_time": prize.get("createTime"),
    }


def _overview_activity(activity, source=DEFAULT_SOURCE):
    activity_id = activity.get("id")
    return {
        "id": activity_id,
        "source": source,
        "name": activity.get("lotteryName") or SOURCE_LABELS[source],
        "active": activity.get("endState") == ACTIVITY_DOING,
        "end_state": activity.get("endState"),
        "pool": [normalize_pool_award(award) for award in (activity.get("lotteryAwards") or [])],
        "official_url": "https://share.crealitycloud.cn/my-prize?activeId=%s&activeColor=%s&channel=2" % (
            activity_id, activity.get("activeColor") or 1,
        ),
    }


def load_overview(cfg, call, source=DEFAULT_SOURCE):
    """读取活动、剩余次数、奖池与奖品记录；不调用任何抽奖动作接口。

    source 指定抽奖次数来源：签到（lotteryType=6）或助力（lotteryType=5），两者互相独立。
    """
    source = validate_source(source)
    try:
        activity = _activity(cfg, call, LOTTERY_SOURCES[source])
    except LotteryError as exc:
        return {
            "error": exc.kind, "msg": str(exc), "times": None, "source": source,
            "pool": [], "prizes": [], "active": False,
        }

    result = _overview_activity(activity, source)
    result.update({"error": None, "msg": "", "times": None, "prizes": []})
    try:
        result["times"] = _remaining(cfg, call, activity.get("id"))
    except LotteryError as exc:
        result["times_error"] = str(exc)

    try:
        response = call(cfg, PRIZES_API, {"id": activity.get("id")}, method="GET")
        _raise_for_error(response, "读取奖品记录")
        history = response.get("result") or []
        if isinstance(history, list):
            ordered = sorted(
                (item for item in history if isinstance(item, dict)),
                key=lambda item: int(item.get("createTime") or 0),
                reverse=True,
            )
            result["prizes"] = [normalize_prize(item) for item in ordered]
    except LotteryError as exc:
        result["prizes_error"] = str(exc)
    except (TypeError, ValueError, OverflowError):
        result["prizes_error"] = "奖品记录时间格式异常"
    return result


def _emit(progress, state):
    if not progress:
        return
    try:
        progress(state)
    except Exception:
        # 展示进度绝不能影响已经开始的抽取流程。
        pass


def run_batch(
    cfg, call, count, progress=None, should_stop=None,
    sleep=time.sleep, speed_mode=DEFAULT_SPEED_MODE, rand=random.uniform,
    lottery_type=CHECKIN_LOTTERY_TYPE,
):
    """在用户确认后连续抽取；任何异常都停止，绝不自动重试抽奖请求。

    lottery_type 决定消耗哪一类抽奖次数（签到 6 / 助力 5），默认保持签到抽奖。
    """
    count = validate_count(count)
    speed_mode = validate_speed_mode(speed_mode)
    source = _source_for_type(lottery_type)
    activity = _activity(cfg, call, lottery_type)
    if activity.get("endState") != ACTIVITY_DOING:
        raise LotteryError("当前%s活动已结束" % SOURCE_LABELS[source], "ended")

    activity_id = activity.get("id")
    activity_name = activity.get("lotteryName") or SOURCE_LABELS[source]
    remaining = _remaining(cfg, call, activity_id)
    if remaining <= 0:
        raise LotteryError("当前没有可用抽奖次数", "no_times")
    if count > remaining:
        raise LotteryError("当前仅剩 %d 次，不能启动 %d 次批量抽取" % (remaining, count), "no_times")

    check_response = call(
        cfg, CHECK_API, {"id": activity_id}, method="GET",
        extra_headers=LOTTERY_ACTION_HEADERS,
    )
    _raise_for_error(check_response, "抽奖资格检查")

    results = []
    wins = 0
    stopped = False
    failure = None
    _emit(progress, {
        "running": True, "requested": count, "completed": 0, "wins": 0,
        "results": [], "activity_name": activity_name, "error": None,
        "speed_mode": speed_mode,
    })

    for index in range(1, count + 1):
        if should_stop and should_stop():
            stopped = True
            break

        response = call(
            cfg, DRAW_API, {"id": activity_id}, method="GET",
            extra_headers=LOTTERY_ACTION_HEADERS,
        )
        try:
            _raise_for_error(response, "第 %d 次抽奖" % index)
            raw = response.get("result")
            if not isinstance(raw, dict):
                raise LotteryError("抽奖返回数据为空", "data")
            status = int(raw.get("lotteryStatus"))
        except LotteryError as exc:
            if exc.kind == "network":
                failure = LotteryError(
                    "第 %d 次请求失败，结果可能已产生；已停止且未自动重试，请核对剩余次数与奖品记录" % index,
                    "network",
                )
            else:
                # 含 kind == "ratelimit"：限流/风控熔断立即停批，绝不自动重试。
                failure = exc
            break
        except (TypeError, ValueError, OverflowError):
            failure = LotteryError("第 %d 次抽奖返回状态异常，已停止" % index, "data")
            break

        if status == STATUS_ENDED:
            failure = LotteryError("活动已结束，批量抽取已停止", "ended")
            break
        if status == STATUS_NO_TIMES:
            failure = LotteryError("抽奖次数已用完，批量抽取已停止", "no_times")
            break

        if status == STATUS_WIN:
            award = raw.get("winLottery") or {}
            normalized = normalize_pool_award(award)
            wins += 1
            entry = {
                "index": index, "status": "win", "name": normalized["name"],
                "picture": normalized["picture"], "prize_type": normalized["prize_type"],
                "points": normalized["points"],
            }
        elif status == STATUS_NO_WIN:
            entry = {"index": index, "status": "no_win", "name": "未中奖", "picture": "", "prize_type": None, "points": 0}
        else:
            failure = LotteryError("第 %d 次返回未知状态，已停止" % index, "data")
            break

        results.append(entry)
        _emit(progress, {
            "running": True, "requested": count, "completed": len(results),
            "wins": wins, "results": list(results), "activity_name": activity_name,
            "error": None, "speed_mode": speed_mode,
        })
        if index < count:
            delay = compute_draw_interval(speed_mode, rand=rand)
            if _sleep_interruptible(delay, should_stop, sleep):
                stopped = True
                break

    final_remaining = None
    try:
        final_remaining = _remaining(cfg, call, activity_id)
    except LotteryError:
        pass

    return {
        "ok": failure is None,
        "running": False,
        "requested": count,
        "completed": len(results),
        "wins": wins,
        "results": results,
        "remaining": final_remaining,
        "activity_name": activity_name,
        "source": source,
        "stopped": stopped,
        "speed_mode": speed_mode,
        "error": str(failure) if failure else None,
        "error_kind": failure.kind if failure else None,
    }
