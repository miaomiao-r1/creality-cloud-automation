#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
创想云（Creality Cloud）每日自动签到
- 仅依赖 Python 标准库，无需 pip install
- 鉴权：Cookie(model_token + model_user_id) + __CXY_TOKEN_ / __CXY_UID_ 请求头
- 用法：
    python creality_checkin.py            执行签到（默认）
    python creality_checkin.py --check    只查询签到状态，不签到
"""

import json
import os
import random
import re
import sys
import time
import uuid
import urllib.request
import urllib.error
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import account_store  # noqa: E402

CONFIG_PATH = os.path.join(BASE_DIR, "config.json")
_DEFAULT_CONFIG_PATH = CONFIG_PATH
LOG_PATH = os.path.join(BASE_DIR, "signin.log")

INTER_ACCOUNT_MIN_SECONDS = 180
INTER_ACCOUNT_MAX_SECONDS = 720

HOST = "https://www.crealitycloud.cn"
API_CHECK = "/api/cxy/v2/task/getLastCheckin"
API_SIGN = "/api/cxy/v2/task/checkinV2"
APP_VER = "7.3.28"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36")

# 业务返回码说明（依据前端代码与实测）
CODE_OK = 0
CODE_INVALID_TOKEN = 4

# 风控/限流熔断退出码：命中后不得继续重试，避免加重平台风控
EXIT_RISK_BLOCKED = 4
# 返回 msg 中命中以下关键词即视为风控/限流拦截（小写匹配）
RISK_MSG_KEYWORDS = (
    "频繁", "风控", "验证", "滑块", "拦截", "异常", "黑名单", "限制",
    "captcha", "risk", "too many", "rate limit", "blocked",
)

PLACEHOLDER_VALUES = {"YOUR_MODEL_TOKEN_HERE", "YOUR_MODEL_USER_ID_HERE"}
_PLACEHOLDER_RE = re.compile(r"^YOUR_[A-Z0-9_]+_HERE$", re.IGNORECASE)


def is_placeholder(value):
    """判断配置值是否为空或示例模板占位符。"""
    text = str(value or "").strip()
    if not text:
        return True
    upper = text.upper()
    return upper in PLACEHOLDER_VALUES or bool(_PLACEHOLDER_RE.match(upper))


def log(msg, log_path=None):
    line = "[%s] %s" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg)
    try:
        if sys.stdout is not None:
            print(line)
    except Exception:
        pass
    target = log_path or LOG_PATH
    try:
        parent = os.path.dirname(os.path.abspath(target))
        if parent and not os.path.exists(parent):
            os.makedirs(parent, exist_ok=True)
        with open(target, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def load_config():
    if not os.path.exists(CONFIG_PATH):
        log("缺少配置文件：%s" % CONFIG_PATH)
        sys.exit(1)
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        cfg = json.load(f)

    token = str(cfg.get("model_token", "")).strip()
    uid = str(cfg.get("model_user_id", "")).strip()
    if is_placeholder(token) or is_placeholder(uid):
        log("config.json 中 model_token / model_user_id 为空或未替换示例占位符，请先登录。")
        sys.exit(1)
    if not cfg.get("device_id"):
        cfg["device_id"] = str(uuid.uuid4())
        try:
            with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
    return cfg


def parse_retry_after(value):
    """将 Retry-After 响应头解析为秒数（钳位到 0~3600），无效或缺失返回 None。"""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        seconds = float(text)
    except (TypeError, ValueError):
        return None
    if seconds != seconds or seconds in (float("inf"), float("-inf")):
        return None  # NaN / 无穷无法作为有效等待秒数
    seconds = min(3600.0, max(0.0, seconds))
    return int(seconds) if seconds.is_integer() else seconds


def is_risk_or_ratelimit_response(res):
    """判断应答是否命中风控/限流（429、rate_limited 标记或风控关键词）。"""
    if not isinstance(res, dict):
        return False
    if res.get("http_status") == 429 or res.get("rate_limited") is True:
        return True
    code = res.get("code")
    if code in (CODE_OK, CODE_INVALID_TOKEN, -1, -2):
        return False
    msg = str(res.get("msg") or "").lower()
    if not msg:
        return False
    return any(keyword in msg for keyword in RISK_MSG_KEYWORDS)


def default_referer(path=None):
    """按请求路径返回更贴近真实页面的 Referer，降低异常来源判定概率。"""
    text = str(path or "")
    if any(key in text for key in ("/goods/", "/eshop/", "userAddressList")):
        return HOST + "/shop-center/eshop"
    if "/api/rest/lottery/tLottery/" in text:
        return "https://share.crealitycloud.cn/"
    return HOST + "/"


def build_headers(cfg, method="POST", path=None):
    headers = {
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Origin": HOST,
        "Referer": default_referer(path),
        "User-Agent": UA,
        "Cookie": "model_token=%s; model_user_id=%s" % (
            cfg["model_token"], cfg["model_user_id"]),
        "__CXY_APP_ID_": "cxy-gen2",
        "__CXY_APP_VER_": APP_VER,
        "__CXY_BRAND_": "creality",
        "__CXY_PLATFORM_": "2",
        "__CXY_OS_VER_": "not set",
        "__CXY_OS_LANG_": "0",
        "__CXY_APP_CH_": "nuxt_proxy_pc",
        "__CXY_DUID_": str(cfg.get("device_id") or uuid.uuid4()),
        "__CXY_TIMEZONE_": "28800",
        "__CXY_REQUESTID_": str(uuid.uuid4()),
        "__CXY_TOKEN_": cfg["model_token"],
        "__CXY_UID_": cfg["model_user_id"],
    }
    # GET 请求不带请求体，不应声明 Content-Type，避免被判定为异常请求
    if str(method or "POST").upper() != "GET":
        headers["Content-Type"] = "application/json"
    return headers


def call_api(cfg, path, payload=None, log_path=None):
    url = HOST + path
    body = json.dumps(payload or {}, separators=(",", ":")).encode("utf-8")
    req = urllib.request.Request(
        url, data=body, headers=build_headers(cfg, method="POST", path=path), method="POST")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        log("HTTP 异常 %s：%s" % (e.code, raw[:200]), log_path=log_path)
        retry_after = parse_retry_after(e.headers.get("Retry-After") if e.headers else None)
        return {
            "code": -1,
            "msg": "HTTP %s" % e.code,
            "http_status": e.code,
            "rate_limited": e.code == 429,
            "retry_after": retry_after,
        }
    except Exception as e:
        log("网络异常：%s" % e, log_path=log_path)
        return {"code": -1, "msg": str(e)}

    try:
        return json.loads(raw)
    except Exception:
        log("返回非 JSON：%s" % raw[:200], log_path=log_path)
        return {"code": -1, "msg": "应答解析失败"}


def query_state(cfg, log_path=None):
    return call_api(cfg, API_CHECK, log_path=log_path)


def local_midnight(offset_hours=8):
    """当天 00:00（默认东八区）的时间戳，用于与 checkinDay 比对"""
    off = offset_hours * 3600
    return int((time.time() + off) // 86400 * 86400 - off)


def already_signed_today(state):
    """判断今日是否已签到。
    首选 result.hasDid（服务端直接给出）；
    其次比对 result.lastCheckin.checkinDay 是否为当天 00:00（东八区）。
    """
    result = state.get("result")
    if not isinstance(result, dict):
        return False
    if result.get("hasDid") is True:
        return True
    last = result.get("lastCheckin")
    if isinstance(last, dict):
        day = last.get("checkinDay")
        if isinstance(day, (int, float)) and day >= local_midnight():
            return True
    return False


def do_sign(cfg, log_path=None):
    return call_api(cfg, API_SIGN, log_path=log_path)


def run_once(cfg, check_only=False, log_path=None, account_label=""):
    """执行一轮签到流程，返回退出码：0 成功/已签；2 凭证失效；3 普通网络失败；4 风控熔断"""
    prefix = "[%s] " % account_label if account_label else ""
    log("%s用户 UID：%s" % (prefix, cfg["model_user_id"]), log_path=log_path)

    state = query_state(cfg, log_path=log_path)
    log("%s查询签到状态：%s" % (prefix, json.dumps(state, ensure_ascii=False)[:400]), log_path=log_path)

    if is_risk_or_ratelimit_response(state):
        retry_hint = state.get("retry_after")
        log("%s结果：查询签到状态触发平台风控/限流（HTTP=%s, code=%s, msg=%s, retry_after=%s），"
            "立即熔断，本轮及后续重试全部停止。"
            % (prefix, state.get("http_status"), state.get("code"), state.get("msg"), retry_hint),
            log_path=log_path)
        return EXIT_RISK_BLOCKED
    if state.get("code") == CODE_INVALID_TOKEN:
        log("%s结果：登录凭证已失效（code=4）。请重新登录更新凭证。" % prefix, log_path=log_path)
        return 2
    if state.get("code") in (-1, -2):
        log("%s结果：网络异常，本轮失败" % prefix, log_path=log_path)
        return 3

    if check_only:
        log("%s仅查询模式，结束。" % prefix, log_path=log_path)
        return 0

    if already_signed_today(state):
        log("%s结果：今日已签到，无需重复操作（直接跳过，不发起签到请求）。" % prefix, log_path=log_path)
        return 0

    result = do_sign(cfg, log_path=log_path)
    log("%s签到返回：%s" % (prefix, json.dumps(result, ensure_ascii=False)[:500]), log_path=log_path)

    code = result.get("code")
    if code == CODE_OK:
        log("%s结果：签到成功 ✅" % prefix, log_path=log_path)
        return 0
    if is_risk_or_ratelimit_response(result):
        log("%s结果：签到接口触发平台风控/限流（HTTP=%s, code=%s, msg=%s, retry_after=%s），"
            "立即熔断，绝不继续重试，以避免加重风控。"
            % (prefix, result.get("http_status"), code, result.get("msg"), result.get("retry_after")),
            log_path=log_path)
        return EXIT_RISK_BLOCKED
    if code == CODE_INVALID_TOKEN:
        log("%s结果：登录凭证已失效（code=4），请更新 token。" % prefix, log_path=log_path)
        return 2
    if code in (-1, -2):
        # 仅普通网络异常（非 429）允许按退避策略重试
        log("%s结果：网络异常（code=%s, msg=%s），本轮失败，可重试"
            % (prefix, code, result.get("msg")), log_path=log_path)
        return 3
    # 其余为服务端明确的业务拒绝码，继续重试只会加重风控，直接熔断
    log("%s结果：服务端明确拒绝（code=%s, msg=%s），判定为风控熔断，停止重试"
        % (prefix, code, result.get("msg")), log_path=log_path)
    return EXIT_RISK_BLOCKED


def _parse_cli_account(argv):
    for idx, arg in enumerate(argv):
        if arg.startswith("--account="):
            return arg.split("=", 1)[1].strip()
        if arg == "--account" and idx + 1 < len(argv):
            return str(argv[idx + 1]).strip()
    return None


def run_multi_checkin(
    accounts,
    check_only=False,
    no_delay=False,
    jitter_minutes=None,
    stagger_range=(INTER_ACCOUNT_MIN_SECONDS, INTER_ACCOUNT_MAX_SECONDS),
    sleep=time.sleep,
    shuffle=random.shuffle,
    randint=random.randint,
    runner=None,
):
    """按随机顺序与错峰间隔逐个执行多账号签到，单号失效不阻塞后续账号。"""
    order = list(accounts or [])
    if not order:
        return {
            "results": [], "ok_count": 0, "token_expired": [], "failed": [],
            "risk_blocked": [], "exit_code": 0,
        }

    shuffle(order)

    if not check_only and not no_delay:
        jm = int(
            jitter_minutes
            if jitter_minutes is not None
            else (order[0][1].get("random_delay_minutes", 15) or 0)
        )
        if jm > 0:
            sec = randint(0, jm * 60)
            if sec > 0:
                log("多账号签到随机延迟 %d 秒（0~%d 分钟窗口）后开始" % (sec, jm), log_path=order[0][2]["signin_log"])
                sleep(sec)

    results = []
    ok_count = 0
    token_expired = []
    failed = []
    risk_blocked = []
    smin, smax = stagger_range

    for idx, (meta, cfg, paths) in enumerate(order):
        label = account_store.display_name(meta)
        s_log = paths["signin_log"]

        if idx > 0 and not check_only and not no_delay and smax >= smin and smax > 0:
            wait_s = randint(int(smin), int(smax))
            if wait_s > 0:
                log("[%s] 错峰等待 %d 秒后开始签到" % (label, wait_s), log_path=s_log)
                sleep(wait_s)

        log("==== [%s] 创想云签到开始 ====" % label, log_path=s_log)
        attempts = max(1, int(cfg.get("retry_attempts", 6)))
        delay = max(10, int(cfg.get("retry_delay", 60)))

        exit_code = 3
        for i in range(1, attempts + 1):
            if runner is not None:
                exit_code = runner(meta, cfg, paths, check_only)
            else:
                exit_code = run_once(cfg, check_only=check_only, log_path=s_log, account_label=label)
            # 成功 / 凭证失效 / 风控熔断均立即停止重试，绝不继续 6×60s 重试
            if exit_code in (0, 2, EXIT_RISK_BLOCKED):
                break
            if i < attempts:
                log("[%s] 第 %d/%d 次尝试未成功，%d 秒后重试…" % (label, i, attempts, delay), log_path=s_log)
                sleep(delay)

        results.append({"id": meta["id"], "label": label, "code": exit_code})
        if exit_code == 0:
            ok_count += 1
        elif exit_code == 2:
            token_expired.append(meta["id"])
        elif exit_code == EXIT_RISK_BLOCKED:
            risk_blocked.append(meta["id"])
            log("[%s] ⚠ 命中风控/限流熔断，立即停止本次所有后续同 IP 账号签到，"
                "建议数小时后再试并降低签到频率。" % label, log_path=s_log)
            break
        else:
            failed.append(meta["id"])

    overall = EXIT_RISK_BLOCKED if risk_blocked else (3 if failed else (2 if token_expired else 0))
    return {
        "results": results,
        "ok_count": ok_count,
        "token_expired": token_expired,
        "failed": failed,
        "risk_blocked": risk_blocked,
        "exit_code": overall,
    }


def main():
    check_only = "--check" in sys.argv
    no_delay = "--no-delay" in sys.argv
    only_id = _parse_cli_account(sys.argv[1:])

    use_multi = (
        os.path.abspath(CONFIG_PATH) == os.path.abspath(_DEFAULT_CONFIG_PATH)
        and (only_id is not None or account_store.has_accounts())
    )
    if use_multi:
        try:
            accounts = account_store.get_signin_accounts(only_id=only_id)
        except account_store.AccountStoreError as exc:
            print(str(exc))
            sys.exit(1)
        if not accounts:
            if only_id:
                print("未找到指定账号或凭证无效：%s" % only_id)
                sys.exit(1)
            print("当前没有启用自动签到的账号，已跳过。")
            sys.exit(0)
        summary = run_multi_checkin(accounts, check_only=check_only, no_delay=no_delay)
        sys.exit(summary["exit_code"])

    cfg = load_config()

    # 随机延迟：避免每天同一秒整点签到形成固定规律（计划任务触发时间不变）
    jitter_minutes = int(cfg.get("random_delay_minutes", 15) or 0)
    if jitter_minutes > 0 and not check_only and not no_delay:
        sec = random.randint(0, jitter_minutes * 60)
        log("随机延迟 %d 秒（0~%d 分钟窗口）后开始，避免整点规律签到" % (sec, jitter_minutes))
        time.sleep(sec)

    log("==== 创想云签到开始 ====")

    # 失败重试：应对开机后网络未就绪（DNS 失败）等瞬时故障
    attempts = max(1, int(cfg.get("retry_attempts", 6)))
    delay = max(10, int(cfg.get("retry_delay", 60)))

    exit_code = 3
    for i in range(1, attempts + 1):
        exit_code = run_once(cfg, check_only)
        if exit_code in (0, 2, EXIT_RISK_BLOCKED):   # 成功 / 凭证失效 / 风控熔断，无需重试
            sys.exit(exit_code)
        if i < attempts:
            log("第 %d/%d 次尝试未成功，%d 秒后重试…" % (i, attempts, delay))
            time.sleep(delay)

    sys.exit(exit_code)


if __name__ == "__main__":
    main()
