#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
创想云兑换商城 - 到货监控 + Windows 通知（可选自动购买）

用法：
    python watch_goods.py --once      只检查一次（计划任务频繁唤起时由脚本自行节流）
    python watch_goods.py             常驻轮询
    python watch_goods.py --test-toast 仅测试通知是否正常

防风控节流（goods_watch.json）：
    poll_interval          基准轮询间隔秒（默认 180）
    poll_jitter            间隔随机抖动比例 ±（默认 0.3）
    quiet_start/quiet_end  夜间降频窗口小时（默认 0-7 点，相等视为关闭）
    quiet_interval         夜间窗口的最小间隔秒（默认 600）
    backoff_pause_minutes  连续失败后的基础暂停分钟（默认 10，逐次翻倍，由 backoff_max_minutes 封顶，默认 120）
自动购买（每个监控商品独立开关）：
    targets[].auto_buy     该商品是否自动下单（面板「监控中的商品」逐项开启，默认关闭）
    auto_buy               已废弃：仅兼容老配置——targets 缺少 auto_buy 时继承此值
    buy_cooldown           单商品下单失败后的冷却秒（默认 300）
    buy_daily_limit        单商品每日自动下单尝试上限（默认 10，<=0 会降级为 10，最高 20）
    stop_buy_after_success 已废弃：改为按商品处理——某商品兑换成功后仅该商品停买
通知设置（goods_watch.json）：
    notify_enabled         通知总开关（默认 true，关闭后跳过到货/下架/兑换/异常暂停桌面通知）
    use_popup              是否同时弹右下角置顶浮窗（默认 true）
仅依赖 Python 标准库。
"""

import copy
import json
import os
import random
import subprocess
import sys
import time
import tempfile
import urllib.request
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
WATCH_CFG = os.path.join(BASE_DIR, "goods_watch.json")
_DEFAULT_WATCH_CFG = WATCH_CFG
WATCH_CFG_EXAMPLE = os.path.join(BASE_DIR, "goods_watch.example.json")
STATE_PATH = os.path.join(BASE_DIR, "watch_state.json")
_DEFAULT_STATE_PATH = STATE_PATH
LOG_PATH = os.path.join(BASE_DIR, "watch.log")

INTER_ACCOUNT_BUY_MIN_SECONDS = 15.0
INTER_ACCOUNT_BUY_MAX_SECONDS = 45.0
INTRA_ACCOUNT_BUY_MIN_SECONDS = 2.0
INTRA_ACCOUNT_BUY_MAX_SECONDS = 5.0
MIN_POLL_INTERVAL_SECONDS = 30.0
MIN_BUY_COOLDOWN_SECONDS = 60
MAX_BUY_DAILY_LIMIT = 20
DEFAULT_BACKOFF_MAX_MINUTES = 120
BUY_BLOCKED_DATE_KEY = "buy_blocked_date"
BUY_BLOCKED_MSG_KEY = "buy_blocked_msg"
TOKEN_NOTIFY_COOLDOWN_SECONDS = 12 * 3600

DEFAULT_WATCH_CFG = {
    "poll_interval": 180,
    "poll_jitter": 0.3,
    "quiet_start": 0,
    "quiet_end": 7,
    "quiet_interval": 600,
    "backoff_pause_minutes": 10,
    "auto_buy": False,
    "buy_cooldown": 300,
    "buy_daily_limit": 10,
    "notify_enabled": True,
    "use_popup": True,
    "notify_cooldown": 600,
    "address_id": "",
    "open_url": "https://www.crealitycloud.cn/shop-center/eshop",
    "targets": [],
}

sys.path.insert(0, BASE_DIR)
import account_store  # noqa: E402
from creality_checkin import (  # noqa: E402
    load_config, call_api, build_headers, HOST, CODE_INVALID_TOKEN,
)

try:  # 风控/限流识别：优先复用签到模块的统一实现
    from creality_checkin import is_risk_or_ratelimit_response  # noqa: E402
except Exception:  # pragma: no cover - 兜底：旧版本缺少该函数时退化为本地关键词判断
    def is_risk_or_ratelimit_response(res):
        if not isinstance(res, dict):
            return False
        if res.get("http_status") == 429 or res.get("rate_limited") is True:
            return True
        code = res.get("code")
        if code in (0, CODE_INVALID_TOKEN, -1, -2):
            return False
        msg = str(res.get("msg") or "").lower()
        if not msg:
            return False
        keywords = (
            "频繁", "风控", "验证", "滑块", "拦截", "异常", "黑名单", "限制",
            "captcha", "risk", "too many", "rate limit", "blocked",
        )
        return any(k in msg for k in keywords)

LIST_API = "/api/rest/lottery/eshop/goods/list"
BUY_API = "/api/cxy/v2/goods/buy"
ADDR_API = "/api/cxy/v2/user/userAddressList"
INFO_API = "/api/cxy/v3/user/getInfo"
MAX_GOODS_PAGES = 20
ADDR_DEFAULT_VALUE = 1  # 官网 isDefault 枚举：1=默认，2=非默认
_MUNICIPALITIES = ("北京市", "天津市", "上海市", "重庆市")

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

USE_POPUP = True   # 是否同时弹置顶浮窗（由 goods_watch.json 的 use_popup 控制）

# ---------------- 防风控节流与自动购买保险：状态键 ----------------
NEXT_CHECK_KEY = "_next_check"      # 下次应发起真实检查的时间戳
BACKOFF_KEY = "_backoff"            # {"fails", "episodes", "pause_until"}
DISABLED_KEY = "_buy_disabled"      # 旧版全局停购标记：只用于兼容老配置，不再写入
MISSING_KEY = "_missing_logged"     # 商品缺失提醒去重 {gid: ts}
MAX_FAILURES = 3                    # 连续失败多少次进入暂停
_LAST_RETRY_AFTER = 0               # 最近一次 HTTP 429 返回的 Retry-After 秒数（供暂停时长兜底）


def log(msg, log_path=None):
    line = "[%s] %s" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg)
    target = log_path or LOG_PATH
    # 先落盘：pythonw 下无控制台，print 可能抛异常
    try:
        parent = os.path.dirname(os.path.abspath(target))
        if parent and not os.path.exists(parent):
            os.makedirs(parent, exist_ok=True)
        with open(target, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass
    try:
        if sys.stdout is not None:
            print(line)
    except Exception:
        pass


def ensure_watch_cfg(cfg_path=None, example_path=None):
    """若监控配置文件缺失，从示例模板或安全默认字典原子初始化。"""
    target = cfg_path or WATCH_CFG
    example = example_path or WATCH_CFG_EXAMPLE
    if os.path.exists(target):
        return None
    data = None
    if example and os.path.exists(example):
        try:
            with open(example, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            data = None
    if not isinstance(data, dict):
        data = copy.deepcopy(DEFAULT_WATCH_CFG)
    try:
        parent = os.path.dirname(os.path.abspath(target))
        if parent and not os.path.exists(parent):
            os.makedirs(parent, exist_ok=True)
        tmp = target + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, target)
        log("已从模板初始化 goods_watch.json")
    except Exception:
        return data
    return data


def load_watch_cfg(cfg_path=None):
    target = cfg_path or WATCH_CFG
    fallback = ensure_watch_cfg(target, WATCH_CFG_EXAMPLE)
    if os.path.exists(target):
        try:
            with open(target, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return fallback if isinstance(fallback, dict) else copy.deepcopy(DEFAULT_WATCH_CFG)


def load_state(state_path=None):
    target = state_path or STATE_PATH
    if os.path.exists(target):
        try:
            with open(target, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def save_state(state, state_path=None):
    target = state_path or STATE_PATH
    try:
        parent = os.path.dirname(os.path.abspath(target))
        if parent and not os.path.exists(parent):
            os.makedirs(parent, exist_ok=True)
        tmp = target + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        os.replace(tmp, target)
    except Exception:
        pass


# ---------------- Windows 通知 ----------------

TOAST_PS = r"""
$ErrorActionPreference = 'Stop'
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
$xmlText = [IO.File]::ReadAllText($env:TOAST_XML, [Text.Encoding]::UTF8)
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml($xmlText)
$toast = New-Object Windows.UI.Notifications.ToastNotification $xml
$appId = $env:TOAST_APPID
if (-not $appId) { $appId = 'CrealityCloudWatch' }
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($appId).Show($toast)
"""


POPUP_PS = r"""
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$title = $env:NOTIFY_TITLE
$body = $env:NOTIFY_BODY
$f = New-Object System.Windows.Forms.Form
$f.FormBorderStyle = 'None'
$f.StartPosition = 'Manual'
$f.TopMost = $true
$f.ShowInTaskbar = $false
$f.Width = 460; $f.Height = 168
$wa = [System.Windows.Forms.Screen]::PrimaryScreen.WorkingArea
$f.Left = $wa.Right - $f.Width - 24
$f.Top = $wa.Bottom - $f.Height - 24
$f.BackColor = [System.Drawing.Color]::FromArgb(30, 30, 34)
$t = New-Object System.Windows.Forms.Label
$t.Text = $title
$t.Font = New-Object System.Drawing.Font('Microsoft YaHei UI', 12, [System.Drawing.FontStyle]::Bold)
$t.ForeColor = [System.Drawing.Color]::FromArgb(90, 220, 160)
$t.AutoSize = $false; $t.Left = 18; $t.Top = 16; $t.Width = 424; $t.Height = 30
$b = New-Object System.Windows.Forms.Label
$b.Text = $body
$b.Font = New-Object System.Drawing.Font('Microsoft YaHei UI', 10)
$b.ForeColor = [System.Drawing.Color]::White
$b.AutoSize = $false; $b.Left = 18; $b.Top = 52; $b.Width = 424; $b.Height = 90
$f.Controls.Add($t); $f.Controls.Add($b)
$tm = New-Object System.Windows.Forms.Timer
$tm.Interval = 15000
$tm.Add_Tick({ $tm.Stop(); $f.Close() })
$f.Add_Shown({ $tm.Start(); [System.Media.SystemSounds]::Exclamation.Play() })
[void]$f.ShowDialog()
"""


def _xml_escape(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def notify_popup(title, body):
    """右下角置顶浮窗，15 秒自动关闭。不依赖通知中心，必定可见"""
    try:
        env = dict(os.environ)
        env["NOTIFY_TITLE"] = str(title)
        env["NOTIFY_BODY"] = str(body)
        # pythonw 下启动 powershell.exe 必须显式指定 CREATE_NO_WINDOW，避免闪出或滞留黑色终端窗口
        r = subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
             "-ExecutionPolicy", "Bypass", "-Command", POPUP_PS],
            env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return r
    except Exception as e:
        log("浮窗通知失败：%s" % e)
        return None


def notify(title, body, url=""):
    """系统通知：先弹置顶浮窗（必可见），再尝试 WinRT Toast"""
    if USE_POPUP:
        notify_popup(title, body)
    actions = ""
    if url:
        actions = ('<actions><action content="打开兑换商城" '
                   'activationType="protocol" arguments="%s"/></actions>' % _xml_escape(url))
    xml = (
        '<toast duration="long">'
        '<visual><binding template="ToastGeneric">'
        '<text>%s</text><text>%s</text>'
        '</binding></visual>'
        '<audio src="ms-winsoundevent:Notification.Reminder"/>'
        '%s</toast>' % (_xml_escape(title), _xml_escape(body), actions)
    )
    path = None
    try:
        fd, path = tempfile.mkstemp(suffix=".xml")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(xml)
        env = dict(os.environ, TOAST_XML=path)
        r = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive",
             "-ExecutionPolicy", "Bypass", "-Command", TOAST_PS],
            env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if r.returncode == 0:
            return True
        log("Toast 失败，降级为 msg：%s" % r.stderr.decode("utf-8", "replace")[:200])
    except Exception as e:
        log("Toast 异常：%s" % e)
    finally:
        if path and os.path.exists(path):
            try:
                os.remove(path)
            except Exception:
                pass
    try:
        subprocess.run(
            ["msg", "*", "/TIME:120", "%s - %s" % (title, body)],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return True
    except Exception as e:
        log("msg 也失败：%s" % e)
        return False


def is_notify_enabled(wcfg):
    """通知总开关：默认开启（老配置缺少 notify_enabled 字段时视为 True）。"""
    if not isinstance(wcfg, dict):
        return True
    val = wcfg.get("notify_enabled")
    return True if val is None else bool(val)


def send_notify(wcfg, title, body, url=""):
    """受 notify_enabled 控制的统一通知入口，并同步 use_popup 配置。"""
    global USE_POPUP
    if not is_notify_enabled(wcfg):
        return False
    if isinstance(wcfg, dict) and "use_popup" in wcfg:
        USE_POPUP = bool(wcfg.get("use_popup", True))
    return notify(title, body, url)


# ---------------- 数据获取 ----------------

def _fmt_ts(ts):
    if not ts:
        return ""
    return datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M:%S")


def fetch_goods(cfg, targets=None):
    """分页拉商品列表；给出 targets 时，凑齐目标商品即提前停止翻页。
    返回 (goods, err)：err 取值 None / "token" / "network" / "ratelimit"。"""
    global _LAST_RETRY_AFTER
    want = {str(t.get("id")) for t in (targets or []) if t.get("id")}
    goods = {}
    for page in range(1, MAX_GOODS_PAGES + 1):
        r = call_api(cfg, LIST_API, {"page": page, "pageSize": 20})
        if r.get("http_status") == 429 or r.get("rate_limited"):
            _LAST_RETRY_AFTER = int(r.get("retry_after") or 0)
            return None, "ratelimit"
        if r.get("code") == CODE_INVALID_TOKEN:
            return None, "token"
        if r.get("code") != 0:
            return None, "network"
        res = r.get("result") or {}
        lst = res.get("list") or []
        if not lst:
            break
        added = 0
        for g in lst:
            gid = g.get("id")
            if gid is None:
                continue
            if gid not in goods:
                added += 1
            goods[gid] = g
        if added == 0:
            break
        if want and want.issubset({str(k) for k in goods.keys()}):
            break
        total_count = res.get("totalCount")
        if isinstance(total_count, int) and total_count >= 0 and len(goods) >= total_count:
            break
    return goods, None


def fetch_all_goods(cfg):
    """兼容旧调用：分页拉全部商品"""
    return fetch_goods(cfg, None)


def is_delisted(g):
    """商品已从官方列表移除或 stockStatus=0 均视为已下架"""
    return g is None or g.get("stockStatus") == 0


def is_in_stock(g):
    """stockStatus=1 且剩余可兑数 > 0（部分商品 currentQuanity 为 null，以状态为准）"""
    if g.get("stockStatus") != 1:
        return False
    q = g.get("currentQuanity")
    return True if q is None else q > 0


def get_balance(cfg):
    res = (call_api(cfg, INFO_API, {}).get("result") or {}).get("walletUserInfo") or {}
    return res.get("kwbeans")


def fetch_addresses(cfg, caller=None):
    """拉取账号收货地址列表，返回 (items, err)。err 取值 None / "token" / "network"。"""
    fn = caller or call_api
    r = fn(cfg, ADDR_API, {"page": 1, "pageSize": 30})
    if not isinstance(r, dict):
        return [], "network"
    if r.get("code") == CODE_INVALID_TOKEN:
        return [], "token"
    if r.get("code") != 0:
        return [], "network"
    lst = (r.get("result") or {}).get("list") or []
    return [a for a in lst if isinstance(a, dict)], None


def select_buy_address(addresses, address_id=""):
    """从地址列表中解析下单地址，返回 (selected, meta)。"""
    items = [a for a in (addresses or []) if isinstance(a, dict)]
    want = str(address_id or "").strip()
    if not items:
        return None, {"mode": "none", "configured_id": want, "fallback": bool(want)}
    if want:
        for a in items:
            if str(a.get("id") or "") == want:
                return a, {"mode": "configured", "configured_id": want, "fallback": False}
    for a in items:
        if a.get("isDefault") == ADDR_DEFAULT_VALUE:
            return a, {
                "mode": "fallback_default" if want else "default",
                "configured_id": want,
                "fallback": bool(want),
            }
    return items[0], {
        "mode": "fallback_first" if want else "first",
        "configured_id": want,
        "fallback": bool(want),
    }


def format_address_phone(addr):
    """格式化收件人手机号，非 +86 区号时前置国际区号。"""
    if not isinstance(addr, dict):
        return ""
    phone = str(addr.get("phoneNumber") or addr.get("phone") or "").strip()
    code = str(addr.get("phoneAreaCode") or "").strip()
    code_digits = code.lstrip("+")
    if code_digits and code_digits != "86" and phone:
        return "+%s %s" % (code_digits, phone)
    return phone


def format_address_text(addr):
    """拼接地区与详细地址，兼容直辖市去重与中国大陆前缀省略。"""
    if not isinstance(addr, dict):
        return ""
    country = str(addr.get("country") or "").strip()
    province = str(addr.get("province") or "").strip()
    city = str(addr.get("city") or "").strip()
    area = str(addr.get("area") or addr.get("district") or "").strip()
    detail = str(addr.get("detail") or addr.get("address") or "").strip()

    parts = []
    if country and not (country in ("中国", "中国大陆") and province):
        parts.append(country)
    if province:
        parts.append(province)
    if city and city not in _MUNICIPALITIES and city != province:
        parts.append(city)
    if area:
        parts.append(area)
    if detail:
        parts.append(detail)
    return " ".join(parts)


def resolve_buy_address(cfg, wcfg, log_path=None):
    """取下单用的完整收货地址对象。

    官网前端（sureOrder 组件）下单时 address 传的是 userAddressList
    返回的整个地址对象（含 id/name/phone/province/city/... ），
    只传地址 id 会被服务端判定 Invalid Parameter（code=1）。
    优先使用 goods_watch.json 配置的 address_id 匹配，否则用默认地址。
    """
    items, _ = fetch_addresses(cfg, caller=call_api)
    want = wcfg.get("address_id") if isinstance(wcfg, dict) else ""
    selected, meta = select_buy_address(items, want)
    if meta["fallback"] and selected is not None:
        log("配置的 address_id=%s 未在地址列表中找到，改用默认地址" % meta["configured_id"], log_path=log_path)
    return selected


def try_buy(cfg, g, address, log_path=None, account_label=""):
    prefix = "[%s] " % account_label if account_label else ""
    cost = g.get("kwBeans") or 0
    bal = get_balance(cfg)
    log("%s下单前检查：积分余额=%s，商品需=%s" % (prefix, bal, cost), log_path=log_path)
    if bal is not None and bal < cost:
        log("%s积分不足，放弃下单" % prefix, log_path=log_path)
        return {"code": -2, "msg": "积分不足"}
    if not address or not address.get("id"):
        log("%s无收货地址，放弃下单" % prefix, log_path=log_path)
        return {"code": -3, "msg": "无收货地址"}
    r = call_api(cfg, BUY_API, {
        "id": g["id"], "address": address, "remark": "", "buyNum": 1,
    })
    log("%s下单返回（地址id=%s）：%s" % (prefix, address.get("id"),
        json.dumps(r, ensure_ascii=False)[:400]), log_path=log_path)
    return r


# ---------------- 节流与退避 ----------------

def in_quiet_hours(wcfg, hour=None):
    """是否处于夜间降频窗口（quiet_start..quiet_end，支持跨午夜；相等视为关闭）"""
    qs = wcfg.get("quiet_start", 0)
    qe = wcfg.get("quiet_end", 7)
    if qs is None or qe is None or int(qs) == int(qe):
        return False
    hour = time.localtime().tm_hour if hour is None else int(hour)
    qs, qe = int(qs), int(qe)
    if qs < qe:
        return qs <= hour < qe
    return hour >= qs or hour < qe


def next_interval(wcfg, now=None):
    """下一次检查间隔（秒）：基准 ± poll_jitter 抖动，夜间窗口放大到 quiet_interval。

    白天（非夜间窗口）下抖动结果不允许低于 MIN_POLL_INTERVAL_SECONDS，
    避免 poll_interval=30、poll_jitter=0.5 被压到 15s 而放大请求频率。
    """
    lt = time.localtime(now) if now else time.localtime()
    base = max(30, int(wcfg.get("poll_interval", 180)))
    quiet = in_quiet_hours(wcfg, lt.tm_hour)
    if quiet:
        base = max(base, int(wcfg.get("quiet_interval", 600)))
    jitter = min(0.5, max(0.0, float(wcfg.get("poll_jitter", 0.3))))
    interval = random.uniform(base * (1.0 - jitter), base * (1.0 + jitter))
    if base >= 30 and not quiet:
        interval = max(MIN_POLL_INTERVAL_SECONDS, interval)
    return interval, quiet


def schedule_next(state, wcfg):
    """写入下一次应检查的时间戳，返回 (间隔秒, 是否夜间窗口)"""
    interval, quiet = next_interval(wcfg)
    state[NEXT_CHECK_KEY] = int(time.time() + interval)
    return interval, quiet


def note_failure(state, wcfg, rand=random.uniform, immediate=False, min_pause_seconds=0):
    """记一次失败。

    - 旧调用 note_failure(state, wcfg) 完全兼容：连续 MAX_FAILURES 次进入暂停。
    - immediate=True（用于 HTTP 429 限流）：首次即直接进入暂停。
    暂停时长按回合指数翻倍并受 backoff_max_minutes（默认 120）封顶，
    实际写回的时间戳叠加 [0.85, 1.25] 随机抖动，且不低于 min_pause_seconds。
    返回 (是否进入暂停, 基准暂停分钟数)。
    """
    b = state.setdefault(BACKOFF_KEY, {})
    if not immediate:
        b["fails"] = int(b.get("fails") or 0) + 1
        if b["fails"] < MAX_FAILURES:
            return False, 0
    base = max(1, int(wcfg.get("backoff_pause_minutes", 10)))
    max_cap = max(base, int(wcfg.get("backoff_max_minutes", DEFAULT_BACKOFF_MAX_MINUTES)))
    episodes = int(b.get("episodes") or 0)
    pause = min(base * (2 ** episodes), max_cap)
    b["episodes"] = episodes + 1
    b["fails"] = 0
    jitter_factor = max(0.85, min(1.25, float(rand(0.85, 1.25))))
    pause_seconds = max(int(min_pause_seconds or 0), int(round(pause * 60 * jitter_factor)))
    b["pause_until"] = int(time.time()) + pause_seconds
    return True, pause


def note_success(state):
    """检查成功：清空退避计数；多回合退避时逐级衰减，避免 flapping 永远卡在最低档。"""
    b = state.get(BACKOFF_KEY)
    if not isinstance(b, dict):
        return
    episodes = int(b.get("episodes") or 0)
    if episodes > 1:
        b["episodes"] = episodes - 1
        b["fails"] = 0
        b["pause_until"] = 0
        return
    state.pop(BACKOFF_KEY, None)


def backoff_remaining(state):
    """退避暂停剩余秒数（0 表示未在暂停中）"""
    b = state.get(BACKOFF_KEY) or {}
    return max(0, int(b.get("pause_until") or 0) - int(time.time()))


def clear_buy_disabled(state_path=None):
    """清除旧版「成功兑换后全局停购」标记（面板开启任何商品自动购买时调用）"""
    state = load_state(state_path)
    if DISABLED_KEY in state:
        state.pop(DISABLED_KEY, None)
        save_state(state, state_path)
        return True
    return False


def target_auto_buy(wcfg, t, state=None):
    """单个商品是否开启自动购买。

    以 targets[].auto_buy 为准；老配置没有该字段时继承旧的全局 auto_buy，
    并受旧版全局停购标记影响，保持升级前的行为不变。
    """
    v = t.get("auto_buy")
    if v is not None:
        return bool(v)
    if isinstance(state, dict) and state.get(DISABLED_KEY):
        return False
    return bool(wcfg.get("auto_buy"))


def enabled_targets(wcfg, state=None):
    """已开启自动购买的监控目标"""
    return [t for t in (wcfg.get("targets") or []) if target_auto_buy(wcfg, t, state)]


def set_target_auto_buy(wcfg, gid, value, state=None):
    """设置单个商品的自动购买开关（只改内存中的配置，落盘由调用方负责）。

    顺带把老配置里靠全局 auto_buy 继承的项固化成显式值，
    避免之后调整全局字段时悄悄改变其他商品的开关。
    """
    targets = wcfg.get("targets") or []
    if not any(t.get("id") == gid for t in targets):
        return False
    for t in targets:
        if "auto_buy" not in t:
            t["auto_buy"] = target_auto_buy(wcfg, t, state)
        if t.get("id") == gid:
            t["auto_buy"] = bool(value)
    return True


def set_all_auto_buy(wcfg, value, state=None):
    """批量设置所有监控商品的自动购买开关，返回监控商品数量"""
    targets = wcfg.get("targets") or []
    for t in targets:
        if "auto_buy" not in t:
            t["auto_buy"] = target_auto_buy(wcfg, t, state)
        t["auto_buy"] = bool(value)
    return len(targets)


# ---------------- 主循环 ----------------

def evaluate_account_watch(
    cfg,
    wcfg,
    state,
    goods,
    account_label="",
    state_path=None,
    log_path=None,
    buy_stagger_fn=None,
    sleep=time.sleep,
    rand=random.uniform,
):
    """基于已拉取的商品快照判定单个账号的下架、到货、通知与自动下单。

    sleep / rand 可注入，便于测试批内等待；不传时默认 time.sleep / random.uniform。
    """
    prefix = "[%s] " % account_label if account_label else ""
    title_suffix = " · %s" % account_label if account_label else ""
    targets = wcfg.get("targets") or []

    if not goods:
        if targets:
            log("%s商品目录返回为空，跳过本轮库存与下架判定（防误报）" % prefix, log_path=log_path)
        return {"changed": False, "buy_attempted": False, "bought_count": 0}

    target_ids = {str(t.get("id")) for t in targets}
    changed = False
    buy_attempted = False
    bought_count = 0
    staggered = False
    now_ts = int(time.time())
    # 轮内地址复用：本轮首次真正需要下单时才解析一次地址，同轮后续商品复用
    resolved_addr = None
    addr_fetched = False
    # 同账号多商品批内下单计数：第二个商品起加入批内间隔
    account_buy_count = 0

    for t in targets:
        gid = t.get("id")
        g = goods.get(gid)
        st = state.setdefault(gid, {"in_stock": False, "notified_at": 0, "bought": False})
        name = (g.get("name") if isinstance(g, dict) else None) or t.get("name") or gid

        if is_delisted(g):
            if st.get("in_stock"):
                st["in_stock"] = False
                changed = True
            if not st.get("delisted") or not st.get("delisted_at"):
                detected_at = int(st.get("delisted_at") or now_ts)
                st["delisted"] = True
                st["delisted_at"] = detected_at
                changed = True
            if not st.get("delisted_notified_at"):
                detected_at = int(st.get("delisted_at") or now_ts)
                ts_text = _fmt_ts(detected_at)
                log("%s⚠ 检测到商品已下架：%s（%s，监测时间 %s）" % (prefix, name, gid, ts_text), log_path=log_path)
                if is_notify_enabled(wcfg):
                    send_notify(
                        wcfg,
                        "创想云商品下架提醒" + title_suffix,
                        "%s 已被官方下架（监测时间：%s）" % (name, ts_text),
                        wcfg.get("open_url", ""),
                    )
                else:
                    log("%s通知已关闭，跳过下架系统通知：%s" % (prefix, name), log_path=log_path)
                st["delisted_notified_at"] = now_ts
                changed = True
            continue

        if st.get("delisted") or st.get("delisted_at") or st.get("delisted_notified_at"):
            log("%s商品已重新上架：%s" % (prefix, name), log_path=log_path)
            st["delisted"] = False
            st["delisted_at"] = 0
            st["delisted_notified_at"] = 0
            changed = True

        stock = is_in_stock(g)
        remain = g.get("currentQuanity")

        if not stock:
            if st.get("in_stock"):
                log("%s%s 又缺货了" % (prefix, name), log_path=log_path)
                st["in_stock"] = False
                changed = True
            continue

        # 有货
        if not st.get("in_stock"):
            st["in_stock"] = True
            changed = True
            log("%s★ 检测到到货：%s，剩余 %s，需 %s 积分" % (prefix, name, remain, g.get("kwBeans")), log_path=log_path)
            if not is_notify_enabled(wcfg):
                log("%s通知已关闭，跳过到货系统通知：%s" % (prefix, name), log_path=log_path)
            else:
                cooldown = int(wcfg.get("notify_cooldown", 600))
                quiet = time.time() - int(st.get("notified_at") or 0) < cooldown
                if quiet:
                    log("%s距上次提醒 %d 秒，处于 %d 秒冷却期内，本轮不弹窗"
                        % (prefix, int(time.time() - int(st.get("notified_at") or 0)), cooldown), log_path=log_path)
                else:
                    send_notify(
                        wcfg,
                        "创想云到货提醒" + title_suffix,
                        "%s 已补货，剩余 %s 件，需 %s 积分" % (name, remain, g.get("kwBeans")),
                        wcfg.get("open_url", ""),
                    )
                    st["notified_at"] = int(time.time())

        if target_auto_buy(wcfg, t, state) and not st.get("bought"):
            today = time.strftime("%Y-%m-%d")
            if st.get(BUY_BLOCKED_DATE_KEY) == today:
                if st.get("blocked_logged_date") != today:
                    log("%s%s 今日自动下单已熔断（%s），跳过下单" % (prefix, name, st.get(BUY_BLOCKED_MSG_KEY) or ""), log_path=log_path)
                    st["blocked_logged_date"] = today
                    changed = True
                continue
            attempts = int(st.get("buy_attempts") or 0) if st.get("buy_attempts_date") == today else 0
            raw_limit = int(wcfg.get("buy_daily_limit", 10))
            if raw_limit <= 0:
                raw_limit = 10
            limit = min(raw_limit, MAX_BUY_DAILY_LIMIT)
            cooldown = max(MIN_BUY_COOLDOWN_SECONDS, int(wcfg.get("buy_cooldown", 300)))

            if attempts >= limit:
                if st.get("limit_logged") != today:
                    log("%s%s 今日自动下单尝试已达上限（%d 次），今天不再尝试" % (prefix, name, attempts), log_path=log_path)
                    st["limit_logged"] = today
                    changed = True
                continue
            if now_ts - int(st.get("last_buy_at") or 0) < cooldown:
                if not st.get("cooldown_logged"):
                    log("%s%s 距上次自动下单尝试不足 %d 秒，冷却中本轮跳过" % (prefix, name, cooldown), log_path=log_path)
                    st["cooldown_logged"] = True
                    changed = True
                continue

            if buy_stagger_fn is not None and not staggered:
                buy_stagger_fn()
                staggered = True

            # 同账号多商品批内间隔：首个商品（可能已由 buy_stagger_fn 错峰）之后再下单需等待
            if account_buy_count > 0:
                wait_s = max(
                    INTRA_ACCOUNT_BUY_MIN_SECONDS,
                    min(INTRA_ACCOUNT_BUY_MAX_SECONDS,
                        float(rand(INTRA_ACCOUNT_BUY_MIN_SECONDS, INTRA_ACCOUNT_BUY_MAX_SECONDS))),
                )
                log("%s同账号多商品批内下单等待 %.1f 秒" % (prefix, wait_s), log_path=log_path)
                sleep(wait_s)

            buy_attempted = True
            if not addr_fetched:
                if log_path is None and not account_label:
                    resolved_addr = resolve_buy_address(cfg, wcfg)
                else:
                    resolved_addr = resolve_buy_address(cfg, wcfg, log_path=log_path)
                addr_fetched = True
            addr = resolved_addr
            if log_path is None and not account_label:
                r = try_buy(cfg, g, addr)
            else:
                r = try_buy(cfg, g, addr, log_path=log_path, account_label=account_label)
            account_buy_count += 1

            st["buy_attempts_date"] = today
            st["buy_attempts"] = attempts + 1
            st["last_buy_at"] = int(time.time())
            st["cooldown_logged"] = False
            changed = True
            if r.get("code") == 0:
                st["bought"] = True
                bought_count += 1
                log("%s自动下单成功：%s（该商品自动购买已停止，其他商品不受影响）" % (prefix, name), log_path=log_path)
                if is_notify_enabled(wcfg):
                    send_notify(
                        wcfg,
                        "创想云自动兑换成功" + title_suffix,
                        "%s 已下单，扣除 %s 积分；该商品自动购买已停止" % (name, g.get("kwBeans")),
                        "",
                    )
                else:
                    log("%s通知已关闭，跳过自动兑换成功系统通知：%s" % (prefix, name), log_path=log_path)
            else:
                log("%s自动下单未成功：%s（%d 秒冷却后再试）" % (prefix, r.get("msg"), cooldown), log_path=log_path)
                # 下单命中风控/限流拦截码或 HTTP 429：当日熔断，停止本账号本轮剩余商品下单
                if is_risk_or_ratelimit_response(r):
                    st[BUY_BLOCKED_DATE_KEY] = today
                    st[BUY_BLOCKED_MSG_KEY] = str(r.get("msg") or "")
                    log("%s⛔ 自动下单命中风控/限流（%s），今日自动下单已熔断暂停，停止本账号本轮剩余商品下单"
                        % (prefix, st[BUY_BLOCKED_MSG_KEY]), log_path=log_path)
                    if is_notify_enabled(wcfg):
                        send_notify(
                            wcfg,
                            "创想云自动下单已熔断暂停" + title_suffix,
                            "%s 下单被平台风控/限流拦截（%s），今日自动下单已暂停" % (name, st[BUY_BLOCKED_MSG_KEY]),
                            "",
                        )
                    else:
                        log("%s通知已关闭，跳过熔断暂停系统通知：%s" % (prefix, name), log_path=log_path)
                    break

    missing_log = state.get(MISSING_KEY)
    if isinstance(missing_log, dict):
        pruned = {k: v for k, v in missing_log.items() if k in target_ids}
        if len(pruned) != len(missing_log):
            state[MISSING_KEY] = pruned
            changed = True

    if changed:
        save_state(state, state_path)
    return {"changed": changed, "buy_attempted": buy_attempted, "bought_count": bought_count}


def check_once(cfg, wcfg, state):
    """一轮真实检查。返回 "ok" / "network" / "token" / "ratelimit"。"""
    targets = wcfg.get("targets") or []
    goods, err = fetch_goods(cfg, targets)
    if err == "token":
        log("登录凭证失效（code=4），请更新 config.json 的 model_token")
        if is_notify_enabled(wcfg):
            send_notify(wcfg, "创想云监控已停止", "登录凭证已失效，请更新 config.json 中的 model_token", "")
        else:
            log("通知已关闭，跳过凭证失效系统通知")
        return "token"
    if err == "ratelimit":
        log("商品目录接口返回 HTTP 429 限流，本轮立即暂停")
        return "ratelimit"
    if err == "network":
        log("接口请求失败（网络异常/HTTP 5xx），本轮计入连续失败")
        return "network"

    evaluate_account_watch(cfg, wcfg, state, goods)
    return "ok"


def fetch_goods_shared(reader_candidates, all_targets, fetch_fn=None, log_fn=None):
    """单通道拉取商品目录：每轮只使用一个有效账号请求一次，token 失效时自动故障转移。"""
    fetch = fetch_fn or fetch_goods
    emit = log_fn or (lambda m: log(m))
    expired_ids = []
    last_used_id = None
    if not reader_candidates:
        return None, "token", None, []

    for meta, cfg in reader_candidates:
        aid = meta["id"]
        last_used_id = aid
        goods, err = fetch(cfg, all_targets)
        if err is None:
            return goods, None, aid, expired_ids
        if err == "token":
            expired_ids.append(aid)
            emit("监控通道账号 %s 凭证已失效（code=4），尝试切换下一个有效账号" % account_store.display_name(meta))
            continue
        if err == "ratelimit":
            return None, "ratelimit", aid, expired_ids
        return None, "network", aid, expired_ids

    return None, "token", last_used_id, expired_ids


def _notify_expired_accounts(expired_ids, loaded_entries, channel_log_path):
    if not expired_ids:
        return
    entry_map = {m["id"]: (m, c, p, wc, st) for m, c, p, wc, st in loaded_entries}
    now_ts = int(time.time())
    for eid in expired_ids:
        if eid in entry_map:
            meta, _, paths, wcfg, st = entry_map[eid]
            label = account_store.display_name(meta)
        else:
            meta = account_store.get_account(eid) or {"id": eid}
            paths = account_store.account_paths(eid)
            wcfg = load_watch_cfg(paths["watch_cfg"])
            st = load_state(paths["watch_state"])
            label = account_store.display_name(meta)
        log("[%s] 登录凭证已失效（code=4），请重新登录更新凭证" % label, log_path=paths["watch_log"])
        last_notified = int(st.get("_token_notified_at") or 0)
        if now_ts - last_notified >= TOKEN_NOTIFY_COOLDOWN_SECONDS and is_notify_enabled(wcfg):
            send_notify(
                wcfg,
                "创想云监控凭证失效 · %s" % label,
                "该账号登录凭证已失效，请重新登录以恢复其监控通道或自动下单能力",
                "",
            )
            st["_token_notified_at"] = now_ts
            save_state(st, paths["watch_state"])
        elif channel_log_path:
            log("[%s] 凭证失效（通知冷却中或通知已关闭）" % label, log_path=channel_log_path)


def run_multi_scheduled_cycle(
    reader_candidates,
    watch_entries,
    channel_state,
    channel_state_path=None,
    channel_log_path=None,
    fetch_fn=None,
    sleep=time.sleep,
    rand=random.uniform,
):
    """多账号单通道共享监控一轮调度：1x 拉取商品目录，逐账号隔离判定与错峰下单。"""
    if backoff_remaining(channel_state) > 0:
        return "skip"
    if time.time() < int(channel_state.get(NEXT_CHECK_KEY) or 0):
        return "skip"

    loaded_entries = []
    for meta, cfg, paths in (watch_entries or []):
        wcfg = load_watch_cfg(paths["watch_cfg"])
        st = load_state(paths["watch_state"])
        loaded_entries.append((meta, cfg, paths, wcfg, st))

    primary_reader_id = reader_candidates[0][0]["id"] if reader_candidates else ""
    chan_wcfg = next(
        (wc for m, _, _, wc, _ in loaded_entries if m["id"] == primary_reader_id),
        loaded_entries[0][3] if loaded_entries else copy.deepcopy(DEFAULT_WATCH_CFG),
    )

    schedule_next(channel_state, chan_wcfg)

    union_map = {}
    for _, _, _, wcfg, _ in loaded_entries:
        for t in (wcfg.get("targets") or []):
            gid = t.get("id")
            if gid and gid not in union_map:
                union_map[gid] = dict(t)
    union_targets = list(union_map.values())

    if not union_targets:
        save_state(channel_state, channel_state_path)
        return "ok"

    base = max(30, int(chan_wcfg.get("poll_interval", 180)))
    log(
        "==== 共享监控检查开始（基准 %ss%s，覆盖 %d 个账号 / %d 个目标商品）===="
        % (base, "，夜间降频窗口" if in_quiet_hours(chan_wcfg) else "", len(loaded_entries), len(union_targets)),
        log_path=channel_log_path,
    )

    try:
        goods, err, used_id, expired_ids = fetch_goods_shared(
            reader_candidates,
            union_targets,
            fetch_fn=fetch_fn,
            log_fn=lambda m: log(m, log_path=channel_log_path),
        )
    except Exception:
        import traceback
        log("共享监控通道异常：%s" % traceback.format_exc().replace("\n", " | ")[:600], log_path=channel_log_path)
        goods, err, used_id, expired_ids = None, "network", None, []

    _notify_expired_accounts(expired_ids, loaded_entries, channel_log_path)

    if err == "token":
        log("所有可用账号凭证均已失效，本轮监控停止", log_path=channel_log_path)
        save_state(channel_state, channel_state_path)
        return "token"

    if err == "ratelimit":
        retry_after = int(_LAST_RETRY_AFTER or 0)
        entered, pause = note_failure(channel_state, chan_wcfg, immediate=True, min_pause_seconds=retry_after)
        log("接口返回 429 限流，共享监控通道立即暂停 %d 分钟%s"
            % (pause, ("（Retry-After=%ss）" % retry_after) if retry_after else ""),
            log_path=channel_log_path)
        notify_cfg = next((wc for _, _, _, wc, _ in loaded_entries if is_notify_enabled(wc)), None)
        if notify_cfg is not None:
            send_notify(
                notify_cfg,
                "创想云监控已暂停",
                "接口返回 429 限流，已暂停 %d 分钟后自动恢复" % pause,
                "",
            )
        save_state(channel_state, channel_state_path)
        return "ratelimit"

    if err == "network":
        entered, pause = note_failure(channel_state, chan_wcfg)
        if entered:
            log("连续失败 %d 次，共享监控通道暂停 %d 分钟" % (MAX_FAILURES, pause), log_path=channel_log_path)
            notify_cfg = next((wc for _, _, _, wc, _ in loaded_entries if is_notify_enabled(wc)), None)
            if notify_cfg is not None:
                send_notify(
                    notify_cfg,
                    "创想云监控已暂停",
                    "连续 %d 次请求失败，暂停 %d 分钟后自动恢复" % (MAX_FAILURES, pause),
                    "",
                )
        save_state(channel_state, channel_state_path)
        return "network"

    note_success(channel_state)
    save_state(channel_state, channel_state_path)

    prev_buy_attempted = False
    for meta, cfg, paths, wcfg, st in loaded_entries:
        if not (wcfg.get("targets") or []):
            continue
        label = account_store.display_name(meta)

        def _make_stagger(had_prev, target_label, target_log):
            def _stagger():
                if not had_prev:
                    return
                wait_s = float(rand(INTER_ACCOUNT_BUY_MIN_SECONDS, INTER_ACCOUNT_BUY_MAX_SECONDS))
                log("[%s] 多账号错峰下单等待 %.1f 秒" % (target_label, wait_s), log_path=target_log)
                sleep(wait_s)
            return _stagger

        res = evaluate_account_watch(
            cfg,
            wcfg,
            st,
            goods,
            account_label=label,
            state_path=paths["watch_state"],
            log_path=paths["watch_log"],
            buy_stagger_fn=_make_stagger(prev_buy_attempted, label, paths["watch_log"]),
            sleep=sleep,
            rand=rand,
        )
        if res.get("buy_attempted"):
            prev_buy_attempted = True

    return "ok"


def only_instance():
    """单实例保护：Windows 命名互斥体，已有实例则返回 None"""
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.restype = wintypes.HANDLE
        k32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        handle = k32.CreateMutexW(None, False, "Local\\CrealityGoodsWatchMutex")
        if not handle:
            return None
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            return None
        return handle
    except Exception as e:
        log("单实例检测失败（忽略继续）：%s" % e)
        return True


def run_scheduled_cycle(cfg, wcfg, state):
    """一轮调度：退避/到点判断 → 真实检查 → 记账并保存状态。

    --once（计划任务每分钟唤起）与常驻轮询共用。未到点或退避中静默跳过，
    实际请求节奏由 watch_state.json 的 _next_check/_backoff 控制，
    因此外部调度器触发多频繁都不会放大对服务端的请求量。
    返回 "ok" / "network" / "token" / "ratelimit" / "skip"。
    """
    if backoff_remaining(state) > 0:
        return "skip"
    if time.time() < int(state.get(NEXT_CHECK_KEY) or 0):
        return "skip"

    schedule_next(state, wcfg)
    base = max(30, int(wcfg.get("poll_interval", 180)))
    log("==== 检查开始（基准 %ss%s）===="
        % (base, "，夜间降频窗口" if in_quiet_hours(wcfg) else ""))

    status = "network"
    try:
        status = check_once(cfg, wcfg, state)
    except Exception:
        import traceback
        log("本轮异常：%s" % traceback.format_exc().replace("\n", " | ")[:600])
        status = "network"

    if status == "token":
        return "token"
    if status == "ok":
        note_success(state)
    elif status == "ratelimit":
        retry_after = int(_LAST_RETRY_AFTER or 0)
        entered, pause = note_failure(state, wcfg, immediate=True, min_pause_seconds=retry_after)
        log("接口返回 429 限流，立即暂停 %d 分钟%s"
            % (pause, ("（Retry-After=%ss）" % retry_after) if retry_after else ""))
        if is_notify_enabled(wcfg):
            send_notify(wcfg, "创想云监控已暂停",
                        "接口返回 429 限流，已暂停 %d 分钟后自动恢复" % pause, "")
        else:
            log("通知已关闭，跳过限流暂停系统通知")
    else:
        entered, pause = note_failure(state, wcfg)
        if entered:
            log("连续失败 %d 次，进入 %d 分钟退避暂停" % (MAX_FAILURES, pause))
            if is_notify_enabled(wcfg):
                send_notify(wcfg, "创想云监控已暂停",
                            "连续 %d 次请求失败，暂停 %d 分钟后自动恢复" % (MAX_FAILURES, pause), "")
            else:
                log("通知已关闭，跳过退避暂停系统通知")
    save_state(state)
    return status


def _active_watch_cfg_for_cli():
    aid = account_store.get_active_account_id()
    if aid:
        return load_watch_cfg(account_store.account_paths(aid)["watch_cfg"])
    return copy.deepcopy(DEFAULT_WATCH_CFG)


def main():
    global USE_POPUP
    use_multi = (
        os.path.abspath(WATCH_CFG) == os.path.abspath(_DEFAULT_WATCH_CFG)
        and os.path.abspath(STATE_PATH) == os.path.abspath(_DEFAULT_STATE_PATH)
        and account_store.has_accounts()
    )
    if use_multi:
        wcfg_cli = _active_watch_cfg_for_cli()
        USE_POPUP = bool(wcfg_cli.get("use_popup", True))
        if "--test-toast" in sys.argv:
            if not is_notify_enabled(wcfg_cli):
                log("提示：当前配置已关闭通知（notify_enabled=false），仍执行手动命令行测试通知…")
            else:
                log("测试通知…")
            notify("创想云监控", "这是一条测试通知，看到说明系统通知正常", wcfg_cli.get("open_url", ""))
            return
        if "--test-popup" in sys.argv:
            log("测试浮窗…")
            notify_popup("创想云到货提醒", "示例商品已补货，剩余 10 件，需 100 积分")
            return

        chan_state_path = account_store.channel_state_path()
        chan_log_path = account_store.channel_log_path()
        # 单实例互斥提前到 --once 之前：--once 与常驻模式均只允许一个实例执行
        guard = only_instance()
        if guard is None:
            log("已有监控实例在运行，本轮跳过", log_path=chan_log_path)
            return
        if "--once" in sys.argv:
            readers, entries = account_store.get_watch_accounts()
            if not entries:
                return
            run_multi_scheduled_cycle(
                readers, entries, load_state(chan_state_path),
                channel_state_path=chan_state_path, channel_log_path=chan_log_path,
            )
            return

        chan_state = load_state(chan_state_path)
        log("==== 多账号单通道监控启动 ====", log_path=chan_log_path)
        while True:
            readers, entries = account_store.get_watch_accounts()
            if not readers:
                return
            status = run_multi_scheduled_cycle(
                readers, entries, chan_state,
                channel_state_path=chan_state_path, channel_log_path=chan_log_path,
            )
            if status == "token":
                return
            wait = backoff_remaining(chan_state)
            if wait <= 0:
                wait = max(5, int(chan_state.get(NEXT_CHECK_KEY) or 0) - time.time())
            time.sleep(min(wait, 1800))

    try:
        cfg = load_config()
    except SystemExit:
        if sys.stdout is None:
            log("未检测到有效的 config.json，监控已退出")
            try:
                wcfg_err = load_watch_cfg()
            except Exception:
                wcfg_err = {}
            send_notify(wcfg_err, "创想云监控未启动",
                        "未检测到有效的 config.json，请先启动 Web 控制台完成登录或参考 config.example.json 配置",
                        "")
        raise
    wcfg = load_watch_cfg()
    USE_POPUP = bool(wcfg.get("use_popup", True))

    if "--test-toast" in sys.argv:
        if not is_notify_enabled(wcfg):
            log("提示：当前配置已关闭通知（notify_enabled=false），仍执行手动命令行测试通知…")
        else:
            log("测试通知…")
        notify("创想云监控", "这是一条测试通知，看到说明系统通知正常", wcfg.get("open_url", ""))
        return

    if "--test-popup" in sys.argv:
        log("测试浮窗…")
        notify_popup("创想云到货提醒", "示例商品已补货，剩余 10 件，需 100 积分")
        return

    # 单实例互斥提前到 --once 之前：--once 与常驻模式均只允许一个实例执行
    guard = only_instance()
    if guard is None:
        log("已有监控实例在运行，本轮跳过")
        return

    if "--once" in sys.argv:
        run_scheduled_cycle(cfg, wcfg, load_state())
        return

    base = max(30, int(wcfg.get("poll_interval", 180)))
    state = load_state()
    targets = wcfg.get("targets") or []
    log("==== 监控启动，基准间隔 %ss（±%d%% 抖动，夜间 %s-%s 点降频），自动购买 %d/%d 个商品 ===="
        % (base, int(float(wcfg.get("poll_jitter", 0.3)) * 100),
           int(wcfg.get("quiet_start", 0)), int(wcfg.get("quiet_end", 7)),
           len(enabled_targets(wcfg, state)), len(targets)))
    while True:
        wcfg = load_watch_cfg()
        USE_POPUP = bool(wcfg.get("use_popup", True))
        status = run_scheduled_cycle(cfg, wcfg, state)
        if status == "token":
            return
        wait = backoff_remaining(state)
        if wait <= 0:
            wait = max(5, int(state.get(NEXT_CHECK_KEY) or 0) - time.time())
        time.sleep(min(wait, 1800))


if __name__ == "__main__":
    main()
