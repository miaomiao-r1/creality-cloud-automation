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
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")
LOG_PATH = os.path.join(BASE_DIR, "signin.log")

HOST = "https://www.crealitycloud.cn"
API_CHECK = "/api/cxy/v2/task/getLastCheckin"
API_SIGN = "/api/cxy/v2/task/checkinV2"
APP_VER = "7.3.28"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36")

# 业务返回码说明（依据前端代码与实测）
CODE_OK = 0
CODE_INVALID_TOKEN = 4

PLACEHOLDER_VALUES = {"YOUR_MODEL_TOKEN_HERE", "YOUR_MODEL_USER_ID_HERE"}
_PLACEHOLDER_RE = re.compile(r"^YOUR_[A-Z0-9_]+_HERE$", re.IGNORECASE)


def is_placeholder(value):
    """判断配置值是否为空或示例模板占位符。"""
    text = str(value or "").strip()
    if not text:
        return True
    upper = text.upper()
    return upper in PLACEHOLDER_VALUES or bool(_PLACEHOLDER_RE.match(upper))


def log(msg):
    line = "[%s] %s" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg)
    print(line)
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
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


def build_headers(cfg):
    return {
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Content-Type": "application/json",
        "Origin": HOST,
        "Referer": HOST + "/",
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


def call_api(cfg, path, payload=None):
    url = HOST + path
    body = json.dumps(payload or {}, separators=(",", ":")).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=build_headers(cfg), method="POST")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        log("HTTP 异常 %s：%s" % (e.code, raw[:200]))
        return {"code": -1, "msg": "HTTP %s" % e.code}
    except Exception as e:
        log("网络异常：%s" % e)
        return {"code": -1, "msg": str(e)}

    try:
        return json.loads(raw)
    except Exception:
        log("返回非 JSON：%s" % raw[:200])
        return {"code": -1, "msg": "应答解析失败"}


def query_state(cfg):
    return call_api(cfg, API_CHECK)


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


def do_sign(cfg):
    return call_api(cfg, API_SIGN)


def run_once(cfg, check_only=False):
    """执行一轮签到流程，返回退出码：0 成功/已签；2 凭证失效；3 其他失败"""
    log("用户 UID：%s" % cfg["model_user_id"])

    state = query_state(cfg)
    log("查询签到状态：%s" % json.dumps(state, ensure_ascii=False)[:400])

    if state.get("code") == CODE_INVALID_TOKEN:
        log("结果：登录凭证已失效（code=4）。请重新获取 model_token 并更新 config.json。")
        return 2
    if state.get("code") == -1:
        log("结果：网络异常，本轮失败")
        return 3

    if check_only:
        log("仅查询模式，结束。")
        return 0

    if already_signed_today(state):
        log("结果：今日已签到，无需重复操作（直接跳过，不发起签到请求）。")
        return 0

    result = do_sign(cfg)
    log("签到返回：%s" % json.dumps(result, ensure_ascii=False)[:500])

    code = result.get("code")
    if code == CODE_OK:
        log("结果：签到成功 ✅")
        return 0
    if code == CODE_INVALID_TOKEN:
        log("结果：登录凭证已失效（code=4），请更新 token。")
        return 2
    log("结果：签到未成功（code=%s, msg=%s）" % (code, result.get("msg")))
    return 3


def main():
    cfg = load_config()
    check_only = "--check" in sys.argv

    # 随机延迟：避免每天同一秒整点签到形成固定规律（计划任务触发时间不变）
    jitter_minutes = int(cfg.get("random_delay_minutes", 15) or 0)
    if jitter_minutes > 0 and not check_only:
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
        if exit_code in (0, 2):          # 成功 / 凭证失效，无需重试
            sys.exit(exit_code)
        if i < attempts:
            log("第 %d/%d 次尝试未成功，%d 秒后重试…" % (i, attempts, delay))
            time.sleep(delay)

    sys.exit(exit_code)


if __name__ == "__main__":
    main()
