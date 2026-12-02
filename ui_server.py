#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
创想云自动化 · 本地可视化面板

用法：
    python ui_server.py            启动并自动打开浏览器
    python ui_server.py --no-open  只启动服务

访问：http://127.0.0.1:8765
仅监听 127.0.0.1，不对局域网暴露。凭证仍由 config.json 读取，页面不返回任何 token。
"""

import concurrent.futures
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, urlencode

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import account_store                    # noqa: E402
import creality_checkin as cc          # noqa: E402
import watch_goods as wg               # noqa: E402
import lottery as lottery_engine        # noqa: E402
import boost as boost_engine            # noqa: E402
import auth_manager                     # noqa: E402

PORT = 8765
UI_DIR = os.path.join(BASE_DIR, "ui")
WATCH_CFG_PATH = os.path.join(BASE_DIR, "goods_watch.json")

_DEFAULT_CONFIG_PATH = cc.CONFIG_PATH
_DEFAULT_WATCH_CFG_PATH = WATCH_CFG_PATH
_DEFAULT_STATE_PATH = wg.STATE_PATH
_DEFAULT_SIGNIN_LOG = cc.LOG_PATH
_DEFAULT_WATCH_LOG = wg.LOG_PATH

TASK_SIGN = "CrealityDailySignin"
TASK_WATCH = "CrealityGoodsWatch"
DEFAULT_SIGN_TIME = "08:30"
# 计划任务每分钟唤起一次 watch_goods.py --once，
# 真正的请求节奏由 watch_state.json 的 _next_check（180s ± 30% 抖动）决定，
# 因此外部触发再频繁也不会放大对服务端的请求量。
DEFAULT_WATCH_INTERVAL_MIN = 1

PREWARM_IDLE_SECONDS = 600   # 面板无任何 API 交互超过该时长后暂停预热，避免无人值守空转
REFRESH_COOLDOWN_SECONDS = 10  # 手动「刷新」最小间隔，避免连点放大上游请求
CACHE_FAIL_COOLDOWN = 60     # loader 失败后的短冷却，冷却期内不再穿透打上游

_lock = threading.Lock()
_cache_lock = threading.Lock()
_action_lock = threading.Lock()   # 高敏写动作（下单/加监控/签到/刷新）串行执行
_cache = {}          # key -> (ts, value)
CACHE_TTL = 300   # 面板数据缓存 TTL：降低对服务端的请求频率（页面"刷新"按钮会强制清缓存）
# 失败短冷却标记：写在缓存项的值里，_cache.clear() 时一并失效，不产生额外全局状态
_CACHE_FAIL_MARK = "_ui_cache_failed"
_last_refresh_at = 0.0
_last_ui_activity_at = time.time()
_task_notice = None
_task_notice_lock = threading.Lock()

STATUS_TEXT = {1: "有货", 2: "补货中", 0: "已下架"}
STATUS_KIND = {1: "ok", 2: "warn", 0: "bad"}


# ---------------- 基础设施 ----------------

def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def say(msg):
    """pythonw 下 sys.stdout 为 None，直接 print 会抛异常"""
    try:
        if sys.stdout is not None:
            print(msg)
            sys.stdout.flush()
    except Exception:
        pass


def mark_ui_activity(now=None):
    """记录一次真实的界面交互，用于判断面板是否仍有人在使用。"""
    global _last_ui_activity_at
    _last_ui_activity_at = float(now if now is not None else time.time())
    return _last_ui_activity_at


def should_run_prewarm(now=None):
    """面板空闲超过 PREWARM_IDLE_SECONDS 后返回 False，暂停后台预热。"""
    now_ts = float(now if now is not None else time.time())
    return (now_ts - _last_ui_activity_at) <= PREWARM_IDLE_SECONDS


def _is_legacy_override():
    """兼容旧版回归测试：若测试桩覆写了根目录路径或 cfg_or_none，则保持单文件兼容行为。"""
    if os.path.abspath(account_store.ACCOUNTS_DIR) != os.path.abspath(account_store._DEFAULT_ACCOUNTS_DIR):
        return False
    return (
        cfg_or_none is not _ORIG_CFG_OR_NONE
        or os.path.abspath(cc.CONFIG_PATH) != os.path.abspath(_DEFAULT_CONFIG_PATH)
        or os.path.abspath(WATCH_CFG_PATH) != os.path.abspath(_DEFAULT_WATCH_CFG_PATH)
        or os.path.abspath(wg.STATE_PATH) != os.path.abspath(_DEFAULT_STATE_PATH)
        or os.path.abspath(cc.LOG_PATH) != os.path.abspath(_DEFAULT_SIGNIN_LOG)
        or os.path.abspath(wg.LOG_PATH) != os.path.abspath(_DEFAULT_WATCH_LOG)
    )


def _active_account_id():
    if _is_legacy_override():
        return ""
    return account_store.get_active_account_id()


def _active_paths(aid=None):
    if _is_legacy_override():
        return {
            "dir": BASE_DIR,
            "config": cc.CONFIG_PATH,
            "watch_cfg": WATCH_CFG_PATH,
            "watch_state": wg.STATE_PATH,
            "signin_log": cc.LOG_PATH,
            "watch_log": wg.LOG_PATH,
        }
    target_id = aid if aid is not None else _active_account_id()
    if target_id:
        return account_store.account_paths(target_id)
    return {
        "dir": BASE_DIR,
        "config": cc.CONFIG_PATH,
        "watch_cfg": WATCH_CFG_PATH,
        "watch_state": wg.STATE_PATH,
        "signin_log": cc.LOG_PATH,
        "watch_log": wg.LOG_PATH,
    }


def _acct_cache_key(name, aid=None):
    target = aid if aid is not None else _active_account_id()
    return "%s:%s" % (target, name) if target else name


def _clear_account_cache(aid=None):
    with _cache_lock:
        if aid:
            prefix = "%s:" % aid
            for key in list(_cache.keys()):
                if key.startswith(prefix):
                    _cache.pop(key, None)
        else:
            for key in ("sign", "account", "lottery", "lottery_boost",
                        "boost_coupons", "addresses", "goods", "goods_raw"):
                _cache.pop(key, None)


def cfg_or_none():
    """静默读取有效配置；缺失或未填凭证时不写 signin.log。"""
    if not _is_legacy_override():
        target_id = _active_account_id()
        if not target_id:
            return None
        return account_store.load_account_config(target_id)

    path = cc.CONFIG_PATH
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception:
        return None
    if not isinstance(cfg, dict):
        return None
    token = str(cfg.get("model_token", "")).strip()
    uid = str(cfg.get("model_user_id", "")).strip()
    if cc.is_placeholder(token) or cc.is_placeholder(uid):
        return None
    if str(cfg.get("device_id") or "").strip():
        return cfg
    try:
        return cc.load_config()
    except SystemExit:
        return None
    except Exception:
        return None


_ORIG_CFG_OR_NONE = cfg_or_none


def quiet_call(cfg, path, payload=None, method="POST", extra_headers=None):
    """与 cc.call_api 行为一致，但不写 signin.log，避免面板查询污染签到日志"""
    import urllib.error
    import urllib.request
    method = method.upper()
    url = cc.HOST + path
    body = None
    if method == "GET":
        query = urlencode(payload or {})
        if query:
            url += ("&" if "?" in url else "?") + query
    else:
        body = json.dumps(payload or {}, separators=(",", ":")).encode("utf-8")
    headers = cc.build_headers(cfg, method=method, path=path)
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        # 保留 HTTP 状态与 Retry-After，供上层判定 429 限流并立即熔断
        return {
            "code": -1,
            "msg": "HTTP %s" % e.code,
            "http_status": e.code,
            "rate_limited": e.code == 429,
            "retry_after": cc.parse_retry_after(e.headers.get("Retry-After") if e.headers else None),
        }
    except Exception as e:
        return {"code": -1, "msg": str(e)}
    try:
        return json.loads(raw)
    except Exception:
        return {"code": -1, "msg": "应答解析失败"}


def quiet_goods(cfg):
    """分页拉全部商品，返回 {id: goods}"""
    goods = {}
    for page in range(1, wg.MAX_GOODS_PAGES + 1):
        r = quiet_call(cfg, wg.LIST_API, {"page": page, "pageSize": 20})
        # 429 限流：立即停手并上抛 ratelimit，由上层熔断而不是继续翻页/换号重试
        if r.get("http_status") == 429 or r.get("rate_limited"):
            return None, "ratelimit"
        if r.get("code") == cc.CODE_INVALID_TOKEN:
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
        total_count = res.get("totalCount")
        if isinstance(total_count, int) and total_count >= 0 and len(goods) >= total_count:
            break
    return goods, None


def _cache_failed(entry):
    """判断缓存项是否为「loader 抛异常」的失败标记项。"""
    return (
        isinstance(entry, tuple) and len(entry) == 2
        and isinstance(entry[1], dict) and entry[1].get(_CACHE_FAIL_MARK) is True
    )


def cached(key, ttl, loader):
    """带 TTL 的单值缓存；loader 异常时返回旧值，并在 CACHE_FAIL_COOLDOWN 内不穿透重打上游。

    失败状态同样写进 _cache[key]，因此 _cache.clear() / 切号清理会一并把冷却标记清掉，
    不会残留到下一次真实请求。
    """
    now = time.time()
    with _cache_lock:
        hit = _cache.get(key)
    if hit and _cache_failed(hit):
        # 失败冷却：冷却期内直接复用失败结果，不再穿透调用 loader
        if now - hit[0] < CACHE_FAIL_COOLDOWN:
            return hit[1]
        hit = None
    if hit and now - hit[0] < ttl:
        return hit[1]
    try:
        val = loader()
        with _cache_lock:
            _cache[key] = (time.time(), val)
        return val
    except Exception as e:
        if hit:
            # 已有旧缓存时续期返回旧值，避免上游异常时被高频点击打爆
            with _cache_lock:
                _cache[key] = (time.time(), hit[1])
            return hit[1]
        failed = {_CACHE_FAIL_MARK: True, "error": str(e)}
        with _cache_lock:
            _cache[key] = (time.time(), failed)
        return failed


def read_tail(path, n=10):
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
        return [x.rstrip("\n") for x in lines[-n:]]
    except Exception:
        return []


def last_log_time(path):
    tail = read_tail(path, 1)
    if not tail:
        return None
    line = tail[0]
    if line.startswith("[") and "]" in line:
        return line[1:line.index("]")]
    return None


def _get_task_notice():
    with _task_notice_lock:
        return dict(_task_notice) if isinstance(_task_notice, dict) else None


def _set_task_notice(notice):
    global _task_notice
    with _task_notice_lock:
        _task_notice = dict(notice) if isinstance(notice, dict) else None


def _as_str_list(val):
    if isinstance(val, list):
        return [str(x) for x in val if x]
    if isinstance(val, str) and val:
        return [val]
    return []


def ps_json(script, timeout=20, env_extra=None):
    """执行 PowerShell 片段并解析其 JSON 输出"""
    utf8_prefix = (
        "[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false);"
        "$OutputEncoding=[System.Text.UTF8Encoding]::new($false);"
    )
    env = None
    if env_extra:
        env = dict(os.environ)
        for k, v in env_extra.items():
            env[str(k)] = str(v)
    try:
        r = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive",
             "-ExecutionPolicy", "Bypass", "-Command", utf8_prefix + script],
            capture_output=True, timeout=timeout, env=env,
            # 关键：pythonw 下启动控制台程序会闪终端窗口，必须显式禁止
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        out = r.stdout.decode("utf-8", "replace").strip()
        if not out:
            return None
        return json.loads(out)
    except Exception:
        return None


def resolve_pythonw(base_dir=None):
    """定位用于后台静默运行计划任务的 pythonw.exe。"""
    root = os.path.abspath(base_dir or BASE_DIR)
    which_pyw = ""
    if os.name == "nt":
        try:
            which_pyw = shutil.which("pythonw.exe") or ""
        except Exception:
            which_pyw = ""
    candidates = [
        os.path.join(root, "venv", "Scripts", "pythonw.exe"),
        os.path.join(root, ".venv", "Scripts", "pythonw.exe"),
        os.path.join(root, "runtime", "pythonw.exe"),
        os.path.join(os.path.dirname(os.path.abspath(sys.executable)), "pythonw.exe"),
        which_pyw,
    ]
    for cand in candidates:
        if cand and os.path.isfile(cand):
            return cand
    return sys.executable


def _task_targets_current_dir(task_dict, script_name, base_dir=None):
    """判断已存在的计划任务是否指向当前工作目录中的目标脚本。"""
    if not isinstance(task_dict, dict) or not task_dict.get("exists") or not script_name:
        return False
    # 当测试显式传入正斜杠或盘符风格 base_dir 时，保持原生拼接语义后再统一转正斜杠比对
    raw_base = base_dir if base_dir is not None else BASE_DIR
    root = os.path.abspath(raw_base)
    root_fwd = os.path.normpath(raw_base).replace("\\", "/").rstrip("/").lower()
    if not (raw_base.startswith("/") or (len(raw_base) >= 2 and raw_base[1] == ":")):
        root_fwd = os.path.normpath(root).replace("\\", "/").rstrip("/").lower()
    expected_script = (root_fwd + "/" + script_name.lstrip("/\\")).lower()

    args_raw = str(task_dict.get("arguments") or "")
    args_norm = args_raw.replace("\\", "/").lower()
    if expected_script in args_norm:
        return True

    wd_raw = str(task_dict.get("workDir") or "").strip().strip('"')
    if wd_raw:
        wd_norm = os.path.normpath(wd_raw.replace("\\", "/")).replace("\\", "/").rstrip("/").lower()
        if wd_norm == root_fwd and script_name.lower() in args_norm:
            return True
    return False


def task_info(name, script_name=None):
    if sys.platform != "win32":
        return {
            "exists": False, "state": "仅限 Windows", "next": "", "last": "",
            "result": None, "trigger": "", "execute": "", "arguments": "",
            "workDir": "", "matches_current_dir": False,
        }
    ps = (
        "$ErrorActionPreference='SilentlyContinue';"
        "$t=Get-ScheduledTask -TaskName '%s';"
        "if(-not $t){ [pscustomobject]@{exists=$false;state='未创建';next='';last='';result=$null;trigger='';execute='';arguments='';workDir=''} | ConvertTo-Json -Compress; exit }"
        "$i=Get-ScheduledTaskInfo -TaskName '%s';"
        "$n=''; if($i.NextRunTime){$n=$i.NextRunTime.ToString('yyyy-MM-dd HH:mm:ss')}"
        "$l=''; if($i.LastRunTime){$l=$i.LastRunTime.ToString('yyyy-MM-dd HH:mm:ss')}"
        "$tr=''; $tg=$t.Triggers | Select-Object -First 1;"
        "if($tg -and $tg.StartBoundary){$tr=([datetime]$tg.StartBoundary).ToString('HH:mm')}"
        "$ac=$t.Actions | Select-Object -First 1;"
        "$ex=''; if($ac -and $ac.Execute){$ex=[string]$ac.Execute}"
        "$ar=''; if($ac -and $ac.Arguments){$ar=[string]$ac.Arguments}"
        "$wd=''; if($ac -and $ac.WorkingDirectory){$wd=[string]$ac.WorkingDirectory}"
        "$o=[pscustomobject]@{exists=$true;state=$t.State.ToString();next=$n;last=$l;result=$i.LastTaskResult;trigger=$tr;execute=$ex;arguments=$ar;workDir=$wd};"
        "$o | ConvertTo-Json -Compress"
    ) % (name, name)
    data = ps_json(ps)
    if not isinstance(data, dict):
        return {
            "exists": None, "state": "未知", "next": "", "last": "",
            "result": None, "trigger": "", "execute": "", "arguments": "",
            "workDir": "", "matches_current_dir": False,
        }
    exists = bool(data.get("exists"))
    data["exists"] = exists
    data["matches_current_dir"] = _task_targets_current_dir(data, script_name) if exists else False
    return data


def get_tasks():
    return cached("tasks", 30, lambda: {
        "sign": task_info(TASK_SIGN, "creality_checkin.py"),
        "watch": task_info(TASK_WATCH, "watch_goods.py"),
    })


# ---------------- 数据采集 ----------------

def load_goods_map():
    if _is_legacy_override():
        cfg = cfg_or_none()
        if not cfg:
            return None, "no_config"
        return quiet_goods(cfg)

    aid = _active_account_id()
    cfg = cfg_or_none()
    tried = set()
    if cfg:
        tried.add(aid)
        goods, err = quiet_goods(cfg)
        if err == "ratelimit":
            # 429 限流：直接熔断，绝不盲目轮询故障转移到其他账号
            return None, "ratelimit"
        if err != "token":
            return goods, err

    readers, _ = account_store.get_watch_accounts()
    for meta, cand_cfg in readers:
        if meta["id"] in tried:
            continue
        tried.add(meta["id"])
        goods, err = quiet_goods(cand_cfg)
        if err == "ratelimit":
            return None, "ratelimit"
        if err != "token":
            return goods, err

    return None, "token" if tried else "no_config"


def goods_cached():
    aid = _active_account_id()

    def loader():
        goods, err = load_goods_map()
        return {"items": [normalize_goods(g) for g in (goods or {}).values()], "err": err}
    pack = cached(_acct_cache_key("goods", aid), CACHE_TTL, loader)
    if not isinstance(pack, dict):
        return {"items": [], "err": "network"}
    if pack.get(_CACHE_FAIL_MARK):
        # 失败冷却中的占位项不直接外泄给页面，统一按网络失败呈现
        return {"items": [], "err": "network", "error": pack.get("error")}
    return pack


def _fetch_goods_for_cache(cfg=None):
    """取商品原始字典：显式给出 cfg 时只查该账号，否则走 load_goods_map()（含多账号故障转移）。"""
    if cfg is not None:
        return quiet_goods(cfg)
    return load_goods_map()


def _goods_raw_cached(cfg=None):
    """按当前激活账号缓存原始商品字典 {gid: raw_goods}，TTL = CACHE_TTL。

    点击「加入监控 / 立即兑换」时优先命中该缓存，避免每次点击都全量翻页拉 20 页目录。
    返回 (map_or_None, err)：err 取值 None / "token" / "network" / "ratelimit" / "no_config" / "fail"。
    ratelimit 与拉取失败的结果都不会被当作正常命中缓存返回。
    """
    aid = _active_account_id()

    def loader():
        goods, err = _fetch_goods_for_cache(cfg)
        if err or not isinstance(goods, dict) or not goods:
            # 错误/空失败结果绝不缓存成正常命中：抛出以走 CACHE_FAIL_COOLDOWN 短冷却
            raise RuntimeError(err or "network")
        return {"map": goods, "err": None}

    pack = cached(_acct_cache_key("goods_raw", aid), CACHE_TTL, loader)
    if not isinstance(pack, dict):
        return None, "fail"
    if pack.get(_CACHE_FAIL_MARK):
        # 失败/限流都不会作为正常命中返回，只把真实失败原因上抛给调用方
        reason = str(pack.get("error") or "").strip()
        if reason in ("ratelimit", "token", "network", "no_config"):
            return None, reason
        return None, "fail"
    err = pack.get("err")
    if err:
        return None, err
    gmap = pack.get("map")
    if not isinstance(gmap, dict) or not gmap:
        # 空结果是失败，不得当作正常命中缓存
        return None, "fail"
    return gmap, None


def _lookup_goods_raw(gid, cfg=None):
    """按 gid 取单个原始商品字典；仅当缓存未命中或缺少目标 gid 时才回源一次。

    返回 (raw_goods_or_None, err)。回源同样只发一次请求，并把结果写回按账号分桶的缓存。
    """
    aid = _active_account_id()
    gmap, err = _goods_raw_cached(cfg)
    if isinstance(gmap, dict) and gid in gmap:
        return gmap.get(gid), err
    if not isinstance(gmap, dict):
        # 拉取失败 / 限流 / 无凭证：直接上抛，绝不在失败后再补打一次上游
        return None, err or "fail"
    # 缓存命中完整字典但缺少目标商品（列表已更新/商品下架）：回源一次并刷新缓存
    fresh, fresh_err = _fetch_goods_for_cache(cfg)
    if fresh_err == "ratelimit":
        with _cache_lock:
            _cache[_acct_cache_key("goods_raw", aid)] = (
                time.time(), {_CACHE_FAIL_MARK: True, "error": "ratelimit"})
        return None, "ratelimit"
    if isinstance(fresh, dict) and fresh:
        with _cache_lock:
            _cache[_acct_cache_key("goods_raw", aid)] = (
                time.time(), {"map": fresh, "err": None})
    if isinstance(fresh, dict) and gid in fresh:
        return fresh.get(gid), fresh_err
    return None, fresh_err or "fail"


def normalize_goods(g):
    st = g.get("stockStatus")
    q = g.get("currentQuanity")
    # payMethod 2 = 云币(coin) 计价，否则为积分(kwBeans)
    if g.get("payMethod") == 2:
        cost, currency = g.get("coin") or 0, "coin"
    else:
        cost, currency = g.get("kwBeans") or 0, "beans"
    return {
        "id": g.get("id"),
        "name": g.get("name") or "",
        "pic": g.get("pic") or g.get("compressPic") or "",
        "cost": cost,
        "currency": currency,
        "remain": q,
        "total": g.get("quantity"),
        "stockStatus": st,
        "in_stock": wg.is_in_stock(g),
        "statusText": STATUS_TEXT.get(st, "未知"),
        "statusKind": STATUS_KIND.get(st, "off"),
        "dayLimit": g.get("dayLimit"),
    }


def sign_cached():
    aid = _active_account_id()

    def loader():
        cfg = cfg_or_none()
        if not cfg:
            return {"error": "no_config"}
        r = quiet_call(cfg, cc.API_CHECK)
        if r.get("code") == cc.CODE_INVALID_TOKEN:
            return {"error": "token"}
        if r.get("code") != 0:
            return {"error": r.get("msg") or "请求失败"}
        res = r.get("result") or {}
        last = res.get("lastCheckin") or {}
        return {
            "hasDid": bool(res.get("hasDid")),
            "days": last.get("continueStep"),
            "checkinDay": last.get("checkinDay"),
            "isMend": last.get("isMend"),
            "error": None,
        }
    return cached(_acct_cache_key("sign", aid), CACHE_TTL, loader)


def account_cached():
    aid = _active_account_id()

    def loader():
        cfg = cfg_or_none()
        if not cfg:
            return {"error": "no_config"}
        r = quiet_call(cfg, wg.INFO_API, {})
        if r.get("code") == cc.CODE_INVALID_TOKEN:
            return {"error": "token"}
        wallet = (r.get("result") or {}).get("walletUserInfo") or {}
        return {"balance": wallet.get("kwbeans"), "coin": wallet.get("coin"), "error": None}
    return cached(_acct_cache_key("account", aid), 300, loader)


LOTTERY_CACHE_KEYS = {
    lottery_engine.SOURCE_CHECKIN: "lottery",
    lottery_engine.SOURCE_BOOST: "lottery_boost",
}


def _empty_lottery(source, error="no_config"):
    return {
        "error": error, "times": None, "pool": [], "prizes": [],
        "active": False, "source": source,
    }


def _lottery_pack(source):
    aid = _active_account_id()

    def loader():
        cfg = cfg_or_none()
        if not cfg:
            return _empty_lottery(source)
        return lottery_engine.load_overview(cfg, quiet_call, source)
    return cached(_acct_cache_key(LOTTERY_CACHE_KEYS[source], aid), 300, loader)


def lottery_cached(source=lottery_engine.SOURCE_CHECKIN):
    """签到抽奖（默认）总览；助力抽奖请用 boost_lottery_cached。"""
    return _lottery_pack(source)


def boost_lottery_cached():
    """助力抽奖总览：独立的活动、次数、奖池与奖品记录。"""
    return _lottery_pack(lottery_engine.SOURCE_BOOST)


def boost_coupons_cached():
    aid = _active_account_id()

    def loader():
        cfg = cfg_or_none()
        if not cfg:
            return {"available": None, "next_expire": None, "error": "no_config", "msg": ""}
        return boost_engine.load_overview(cfg, quiet_call)
    return cached(_acct_cache_key("boost_coupons", aid), 300, loader)


def clear_lottery_cache(source=None, aid=None):
    """清除抽奖缓存；source 为空时同时清除签到与助力两类。"""
    keys = [LOTTERY_CACHE_KEYS[source]] if source else list(LOTTERY_CACHE_KEYS.values())
    with _cache_lock:
        for key in keys:
            _cache.pop(_acct_cache_key(key, aid), None)


def official_address_url(cfg=None):
    """返回创想云官网收货地址管理页 URL；无有效数字 UID 时兜底商城首页。"""
    uid = str((cfg or {}).get("model_user_id") or "").strip()
    if uid.isdigit():
        return "%s/user-center/%s/address-management" % (cc.HOST, uid)
    return "%s/shop-center/eshop" % cc.HOST


def normalize_address(a):
    """把官网 userAddressList 条目规范化为安全的面板展示结构。"""
    if not isinstance(a, dict):
        return None
    aid = str(a.get("id") or "").strip()
    if not aid:
        return None
    return {
        "id": aid,
        "name": str(a.get("name") or "").strip(),
        "phone": wg.format_address_phone(a),
        "phoneNumber": str(a.get("phoneNumber") or a.get("phone") or "").strip(),
        "phoneAreaCode": str(a.get("phoneAreaCode") or "").strip(),
        "country": str(a.get("country") or "").strip(),
        "province": str(a.get("province") or "").strip(),
        "city": str(a.get("city") or "").strip(),
        "area": str(a.get("area") or a.get("district") or "").strip(),
        "detail": str(a.get("detail") or a.get("address") or "").strip(),
        "fullAddress": wg.format_address_text(a),
        "isDefault": a.get("isDefault") == wg.ADDR_DEFAULT_VALUE,
    }


def addresses_cached():
    aid = _active_account_id()

    def loader():
        cfg = cfg_or_none()
        if not cfg:
            return {"raw": [], "items": [], "err": "no_config"}
        raw_list, err = wg.fetch_addresses(cfg, caller=quiet_call)
        items = [x for x in (normalize_address(a) for a in raw_list) if x]
        return {"raw": raw_list, "items": items, "err": err}
    pack = cached(_acct_cache_key("addresses", aid), CACHE_TTL, loader)
    if not isinstance(pack, dict):
        return {"raw": [], "items": [], "err": "network"}
    if pack.get(_CACHE_FAIL_MARK):
        return {"raw": [], "items": [], "err": "network", "error": pack.get("error")}
    return pack


def build_address_summary(wcfg, addr_pack, cfg=None):
    """结合 goods_watch.json 的 address_id 组装面板地址预览与可选列表。"""
    pack = addr_pack if isinstance(addr_pack, dict) else {}
    raw_list = pack.get("raw") or []
    norm_items = pack.get("items") or []
    err = pack.get("err")
    want = str((wcfg or {}).get("address_id") or "").strip()
    selected_raw, meta = wg.select_buy_address(raw_list, want)
    selected_norm = None
    if selected_raw:
        sid = str(selected_raw.get("id") or "").strip()
        selected_norm = next((item for item in norm_items if item.get("id") == sid), None)
        if selected_norm is None:
            selected_norm = normalize_address(selected_raw)
    return {
        "configured_id": meta["configured_id"],
        "mode": meta["mode"],
        "fallback": meta["fallback"],
        "selected": selected_norm,
        "items": norm_items,
        "count": len(norm_items),
        "err": err,
        "manage_url": official_address_url(cfg),
    }


def _cached_address_pack(aid):
    """只读取该账号已缓存（未过期）的 addresses 分包，绝不触发上游请求。"""
    key = _acct_cache_key("addresses", aid)
    with _cache_lock:
        entry = _cache.get(key)
    if not entry or _cache_failed(entry):
        return None
    if time.time() - entry[0] >= CACHE_TTL:
        return None
    pack = entry[1]
    return pack if isinstance(pack, dict) else None


def detect_cross_account_address_reuse():
    """跨账号收货地址/手机号复用提示：纯本地扫描已缓存地址，绝不发起任何上游请求。

    仅比较每个账号「当前实际会用于下单」的那一条地址（watch_cfg 的 address_id 命中项，
    否则为官网默认地址，再否则首条），若 ≥2 个不同账号出现相同非空手机号或相同非空完整
    地址文本，则返回简洁中文告警；否则返回空串。
    """
    if _is_legacy_override():
        return ""
    try:
        accounts = account_store.list_accounts()
    except Exception:
        return ""
    if len(accounts) < 2:
        return ""

    picked = []   # [(aid, label, addr)]
    for meta in accounts:
        aid = meta.get("id")
        if not aid:
            continue
        pack = _cached_address_pack(aid)
        if not pack:
            continue
        raw_list = [a for a in (pack.get("raw") or []) if isinstance(a, dict)]
        if not raw_list:
            continue
        wcfg = account_store._read_json_dict(
            account_store.account_paths(aid)["watch_cfg"]) or {}
        want = str(wcfg.get("address_id") or "").strip()
        selected, _ = wg.select_buy_address(raw_list, want)
        if isinstance(selected, dict):
            picked.append((aid, account_store.display_name(meta), selected))

    if len(picked) < 2:
        return ""

    groups = {}
    for aid, label, addr in picked:
        phone = str(wg.format_address_phone(addr) or "").strip()
        text = str(wg.format_address_text(addr) or "").strip()
        if phone:
            groups.setdefault(("phone", phone), set()).add((aid, label))
        if text:
            groups.setdefault(("addr", text), set()).add((aid, label))

    hits = {frozenset(ids) for _, ids in groups.items() if len(ids) >= 2}
    if not hits:
        return ""
    labels = []
    for group in hits:
        for _, label in sorted(group):
            if label and label not in labels:
                labels.append(label)
    who = "、".join(labels) if labels else "多个账号"
    return (
        "检测到%s使用了相同的收货手机号或收货地址。平台侧收件信息是账号实名属性，"
        "多号共用同一收货信息会形成很强的账号关联证据，建议为每个账号使用独立收货信息。" % who
    )


def read_watch_cfg():
    if not _is_legacy_override() and not _active_account_id():
        return json.loads(json.dumps(wg.DEFAULT_WATCH_CFG))
    path = _active_paths()["watch_cfg"]
    if not os.path.exists(path):
        fallback = wg.ensure_watch_cfg(path, wg.WATCH_CFG_EXAMPLE)
        if not os.path.exists(path) and isinstance(fallback, dict):
            return fallback
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def write_watch_cfg(cfg):
    if not _is_legacy_override() and not _active_account_id():
        return
    path = _active_paths()["watch_cfg"]
    parent = os.path.dirname(os.path.abspath(path))
    if parent and not os.path.exists(parent):
        os.makedirs(parent, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    # 监控目标变化只影响列表组装，不清理商品原始缓存（goods_raw），
    # 否则每次「加入监控」都会让下一次点击重新全量翻页。
    _cache.pop("goods", None)
    _cache.pop(_acct_cache_key("goods"), None)


def watch_state():
    if not _is_legacy_override() and not _active_account_id():
        return {}
    return wg.load_state(_active_paths()["watch_state"])


def build_targets(wcfg, items, goods_err=None):
    """用已缓存的商品快照组装监控列表，避免重复请求接口。"""
    gmap = {g["id"]: g for g in items}
    target_state_path = _active_paths()["watch_state"] if (_is_legacy_override() or _active_account_id()) else None
    state = watch_state()
    catalog_ok = (goods_err is None) and bool(items)
    now_ts = int(time.time())
    state_changed = False
    out = []
    for t in (wcfg.get("targets") or []):
        gid = t.get("id")
        g = gmap.get(gid)
        raw_st = state.get(gid)
        st = raw_st if isinstance(raw_st, dict) else {}
        auto_buy = wg.target_auto_buy(wcfg, t, state)
        bought = bool(st.get("bought"))

        if g is not None and g.get("stockStatus") != 0:
            if st.get("delisted") or st.get("delisted_at") or st.get("delisted_notified_at"):
                rec = state.setdefault(gid, dict(st))
                rec["delisted"] = False
                rec["delisted_at"] = 0
                rec["delisted_notified_at"] = 0
                state_changed = True
            item = dict(g)
            item["name"] = g.get("name") or t.get("name") or gid
            item["notifiedAt"] = st.get("notified_at") or 0
            item["auto_buy"] = auto_buy
            item["bought"] = bought
            item["missing"] = False
            item["delisted"] = False
            item["delistedAt"] = 0
            out.append(item)
            continue

        if (g is None and catalog_ok) or (g is not None and g.get("stockStatus") == 0):
            delisted_at = int(st.get("delisted_at") or 0)
            if not delisted_at or not st.get("delisted") or st.get("in_stock"):
                if not delisted_at:
                    delisted_at = now_ts
                rec = state.setdefault(gid, {
                    "in_stock": False,
                    "notified_at": int(st.get("notified_at") or 0),
                    "bought": bought,
                })
                rec["in_stock"] = False
                rec["delisted"] = True
                rec["delisted_at"] = delisted_at
                rec.setdefault("delisted_notified_at", int(st.get("delisted_notified_at") or 0))
                state_changed = True
            if g is None:
                item = {
                    "id": gid, "name": t.get("name") or gid, "pic": "",
                    "cost": None, "remain": None, "total": None,
                    "in_stock": False, "statusText": "已下架", "statusKind": "bad",
                    "notifiedAt": st.get("notified_at") or 0,
                    "auto_buy": auto_buy, "bought": bought,
                    "missing": True, "delisted": True, "delistedAt": delisted_at,
                }
            else:
                item = dict(g)
                item["name"] = g.get("name") or t.get("name") or gid
                item["in_stock"] = False
                item["statusText"] = "已下架"
                item["statusKind"] = "bad"
                item["notifiedAt"] = st.get("notified_at") or 0
                item["auto_buy"] = auto_buy
                item["bought"] = bought
                item["missing"] = False
                item["delisted"] = True
                item["delistedAt"] = delisted_at
            out.append(item)
            continue

        if st.get("delisted"):
            status_text, status_kind, is_delisted, delisted_at = (
                "已下架", "bad", True, int(st.get("delisted_at") or 0)
            )
        else:
            status_text, status_kind, is_delisted, delisted_at = "待刷新", "off", False, 0
        out.append({
            "id": gid, "name": t.get("name") or gid, "pic": "",
            "cost": None, "remain": None, "total": None,
            "in_stock": False, "statusText": status_text, "statusKind": status_kind,
            "notifiedAt": st.get("notified_at") or 0,
            "auto_buy": auto_buy, "bought": bought,
            "missing": True, "delisted": is_delisted, "delistedAt": delisted_at,
        })

    if state_changed and target_state_path:
        wg.save_state(state, target_state_path)
    return out


def get_accounts_payload():
    """返回隔离账号列表与统计信息（绝不暴露 model_token）。"""
    if _is_legacy_override():
        return {
            "max_accounts": account_store.MAX_ACCOUNTS,
            "active_account_id": "",
            "watch_reader_id": "",
            "accounts": [],
        }
    reg = account_store.load_registry()
    accounts = account_store.list_accounts()
    for item in accounts:
        p = account_store.account_paths(item["id"])
        wcfg = account_store._read_json_dict(p["watch_cfg"]) or {}
        targets = wcfg.get("targets") or []
        item["target_count"] = len(targets)
        item["auto_buy_count"] = len([t for t in targets if wg.target_auto_buy(wcfg, t)])
    return {
        "max_accounts": account_store.MAX_ACCOUNTS,
        "active_account_id": reg.get("active_account_id") or "",
        "watch_reader_id": reg.get("watch_reader_id") or "",
        "accounts": accounts,
    }


def build_overview():
    aid = _active_account_id()
    paths = _active_paths(aid)
    cfg = cfg_or_none()
    wcfg = read_watch_cfg()
    wstate = watch_state()
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        f_tasks = pool.submit(get_tasks)
        f_goods = pool.submit(goods_cached)
        f_sign = pool.submit(sign_cached)
        f_acct = pool.submit(account_cached)
        f_lot = pool.submit(lottery_cached)
        f_boost_lot = pool.submit(boost_lottery_cached)
        f_boost_coupons = pool.submit(boost_coupons_cached)
        f_addr = pool.submit(addresses_cached)

        tasks = f_tasks.result()
        goods_pack = f_goods.result()
        sign = f_sign.result()
        acct = f_acct.result()
        lottery_pack = f_lot.result()
        boost_lottery_pack = dict(
            f_boost_lot.result(),
            coupons=f_boost_coupons.result(),
        )
        addr_pack = f_addr.result()
    items = goods_pack.get("items") or []
    targets = build_targets(wcfg, items, goods_err=goods_pack.get("err"))

    in_stock = [g for g in items if g["in_stock"]]
    watched_ids = {t["id"] for t in targets}

    multi_mode = not _is_legacy_override() and account_store.has_accounts()
    chan_state = wg.load_state(account_store.channel_state_path()) if multi_mode else wstate
    acct_payload = get_accounts_payload()
    cur_meta = next((a for a in acct_payload["accounts"] if a["id"] == aid), None) if aid else None
    reader_meta = next((a for a in acct_payload["accounts"] if a["id"] == acct_payload["watch_reader_id"]), None)
    watch_log_path = paths["watch_log"]

    return {
        "now": now_str(),
        "error": goods_pack.get("err"),
        "current_account": cur_meta,
        "accounts_summary": {
            "total": len(acct_payload["accounts"]),
            "max_accounts": acct_payload["max_accounts"],
            "signin_enabled_count": len([a for a in acct_payload["accounts"] if a.get("signin_enabled")]),
            "watch_enabled_count": len([a for a in acct_payload["accounts"] if a.get("watch_enabled")]),
            "watch_reader_id": acct_payload["watch_reader_id"],
            "watch_reader_label": reader_meta.get("display_name") if reader_meta else "",
            "accounts": acct_payload["accounts"],
        },
        "sign": dict(sign, **{
            "lastRun": tasks["sign"].get("last"),
            "nextRun": tasks["sign"].get("next"),
            "trigger": tasks["sign"].get("trigger"),
            "taskState": tasks["sign"].get("state"),
            "taskResult": tasks["sign"].get("result"),
            "log": read_tail(paths["signin_log"], 8),
        }),
        "account": acct,
        "address": build_address_summary(wcfg, addr_pack, cfg),
        "address_reuse_warning": detect_cross_account_address_reuse(),
        "lottery": lottery_pack,
        "lottery_boost": boost_lottery_pack,
        "watch": {
            "auto_buy_on": len([t for t in targets if t.get("auto_buy")]),
            "auto_buy_total": len(targets),
            "delisted_count": len([t for t in targets if t.get("delisted")]),
            "open_url": wcfg.get("open_url", ""),
            "poll_interval": wcfg.get("poll_interval", 180),
            "next_check": int(chan_state.get(wg.NEXT_CHECK_KEY) or 0),
            "backoff_remain": wg.backoff_remaining(chan_state),
            "notify_enabled": wg.is_notify_enabled(wcfg),
            "use_popup": bool(wcfg.get("use_popup", True)),
            "notify_cooldown": wcfg.get("notify_cooldown", 600),
            "lastRun": tasks["watch"].get("last"),
            "nextRun": tasks["watch"].get("next"),
            "taskState": tasks["watch"].get("state"),
            "lastCheck": last_log_time(watch_log_path) or (last_log_time(account_store.channel_log_path()) if multi_mode else None),
            "log": read_tail(watch_log_path, 8),
            "targets": targets,
        },
        "market": {
            "total": len(items),
            "inStockTotal": len(in_stock),
            "watched": len(watched_ids),
            "samples": [g for g in items if g["in_stock"]][:6],
        },
        "tasks": {
            "supported": sys.platform == "win32",
            "repo_dir": os.path.abspath(BASE_DIR),
            "sign": tasks["sign"],
            "watch": tasks["watch"],
            "notice": _get_task_notice(),
        },
    }


# ---------------- 动作 ----------------

def _new_lottery_job():
    return {
        "running": False, "requested": 0, "completed": 0, "wins": 0,
        "results": [], "remaining": None, "activity_name": "",
        "source": lottery_engine.DEFAULT_SOURCE,
        "speed_mode": lottery_engine.DEFAULT_SPEED_MODE,
        "error": None, "error_kind": None, "stopped": False,
        "cancel_requested": False, "started_at": 0, "finished_at": 0,
        "operation_id": None, "account_id": "", "account_label": "",
    }


_lottery_job = _new_lottery_job()
_lottery_job_lock = threading.Lock()
_lottery_grant = None
_lottery_used_grants = {}
LOTTERY_GRANT_TTL = 300


def _lottery_job_snapshot_locked(current_aid=""):
    snap = dict(_lottery_job, results=[dict(item) for item in _lottery_job["results"]])
    job_aid = str(snap.get("account_id") or "")
    snap["is_current_account"] = (not job_aid) or (not current_aid) or (job_aid == current_aid)
    return snap


def _ensure_lottery_grant_locked(aid=""):
    global _lottery_grant
    now = time.time()
    if not _lottery_grant or now >= _lottery_grant["expires"] or _lottery_grant.get("account_id", "") != aid:
        _lottery_grant = {
            "token": secrets.token_urlsafe(32),
            "operation_id": secrets.token_hex(16),
            "expires": now + LOTTERY_GRANT_TTL,
            "account_id": aid,
        }
    return _lottery_grant


def lottery_job_snapshot(include_grant=False):
    current_aid = _active_account_id()
    with _lottery_job_lock:
        snapshot = _lottery_job_snapshot_locked(current_aid)
        if include_grant:
            grant = _ensure_lottery_grant_locked(current_aid)
            snapshot.update({
                "start_token": grant["token"],
                "grant_operation_id": grant["operation_id"],
                "grant_expires": grant["expires"],
            })
        return snapshot


def _lottery_job_update(**fields):
    with _lottery_job_lock:
        if "results" in fields:
            fields["results"] = [dict(item) for item in fields["results"]]
        _lottery_job.update(fields)


def do_lottery_start(value, operation_id=None, token=None, speed_mode=None, source=None):
    global _lottery_job, _lottery_grant, _lottery_used_grants
    try:
        count = lottery_engine.validate_count(value)
        mode = lottery_engine.validate_speed_mode(speed_mode)
        lottery_source = lottery_engine.validate_source(source)
    except lottery_engine.LotteryError as exc:
        return {"ok": False, "msg": str(exc)}
    lottery_type = lottery_engine.LOTTERY_SOURCES[lottery_source]
    source_label = lottery_engine.SOURCE_LABELS[lottery_source]
    aid = _active_account_id()
    cfg = cfg_or_none()
    if not cfg:
        return {"ok": False, "msg": "config.json 缺失或凭证为空"}
    meta = account_store.get_account(aid) if aid else None
    account_label = account_store.display_name(meta) if meta else ""

    with _lottery_job_lock:
        if operation_id and token and _lottery_used_grants.get(token) == operation_id:
            return {
                "ok": True, "duplicate": True, "msg": "该启动请求已受理，未重复执行",
                "job": _lottery_job_snapshot_locked(aid),
            }
        grant = _lottery_grant
        if (
            not grant or not operation_id or not token
            or token != grant["token"] or operation_id != grant["operation_id"]
            or time.time() >= grant["expires"]
            or grant.get("account_id", "") != aid
        ):
            return {
                "ok": False, "code": "stale_grant", "msg": "操作凭证已失效，请刷新任务状态后重试",
                "job": _lottery_job_snapshot_locked(aid),
            }
        if _lottery_job["running"]:
            running_aid = str(_lottery_job.get("account_id") or "")
            if running_aid and running_aid != aid:
                running_label = _lottery_job.get("account_label") or running_aid
                return {
                    "ok": False,
                    "code": "running",
                    "msg": "账号「%s」正在执行批量抽奖，同一时刻仅允许单账号运行" % running_label,
                    "job": _lottery_job_snapshot_locked(aid),
                }
            return {"ok": False, "code": "running", "msg": "已有批量抽奖任务正在执行", "job": _lottery_job_snapshot_locked(aid)}

        _lottery_used_grants[token] = operation_id
        if len(_lottery_used_grants) > 64:
            _lottery_used_grants.pop(next(iter(_lottery_used_grants)))
        _lottery_grant = None
        _lottery_job = _new_lottery_job()
        _lottery_job.update({
            "running": True, "requested": count, "started_at": time.time(),
            "operation_id": operation_id, "speed_mode": mode, "source": lottery_source,
            "account_id": aid, "account_label": account_label,
        })

    def should_stop():
        with _lottery_job_lock:
            return bool(_lottery_job.get("cancel_requested"))

    def worker():
        try:
            result = lottery_engine.run_batch(
                cfg, quiet_call, count,
                progress=lambda state: _lottery_job_update(**state),
                should_stop=should_stop,
                speed_mode=mode,
                lottery_type=lottery_type,
            )
            _lottery_job_update(**dict(result, finished_at=time.time()))
        except lottery_engine.LotteryError as exc:
            _lottery_job_update(
                running=False, error=str(exc), error_kind=exc.kind,
                finished_at=time.time(),
            )
        except Exception as exc:
            _lottery_job_update(
                running=False, error="批量任务异常：%s" % exc,
                error_kind="error", finished_at=time.time(),
            )
        finally:
            clear_lottery_cache(lottery_source, aid=aid)
            _cache.pop(_acct_cache_key("account", aid), None)

    threading.Thread(target=worker, daemon=True).start()
    mode_label = "极速模式" if mode == lottery_engine.SPEED_MODE_FAST else "拟人节奏"
    return {
        "ok": True,
        "msg": "已启动 %d 次%s批量抽取（%s），可随时停止后续次数" % (count, source_label, mode_label),
        "job": lottery_job_snapshot(),
    }


def do_lottery_stop():
    with _lottery_job_lock:
        if not _lottery_job["running"]:
            return {"ok": False, "msg": "当前没有正在执行的批量抽奖任务"}
        _lottery_job["cancel_requested"] = True
    return {"ok": True, "msg": "已请求停止，将在当前次结束后停止后续抽取", "job": lottery_job_snapshot()}


# ---------------- 助力券自动使用 ----------------

def _new_boost_job():
    return {
        "running": False, "requested": 0, "completed": 0,
        "results": [], "skipped": [], "candidates": 0, "remaining": None,
        "error": None, "error_kind": None, "stopped": False,
        "cancel_requested": False, "started_at": 0, "finished_at": 0,
        "account_id": "", "account_label": "",
    }


_boost_job = _new_boost_job()
_boost_job_lock = threading.Lock()


def _boost_job_snapshot_locked(current_aid=""):
    snap = dict(
        _boost_job,
        results=[dict(item) for item in _boost_job["results"]],
        skipped=[dict(item) for item in _boost_job["skipped"]],
    )
    job_aid = str(snap.get("account_id") or "")
    snap["is_current_account"] = (not job_aid) or (not current_aid) or (job_aid == current_aid)
    return snap


def boost_job_snapshot():
    current_aid = _active_account_id()
    with _boost_job_lock:
        return _boost_job_snapshot_locked(current_aid)


def _boost_job_update(**fields):
    with _boost_job_lock:
        for key in ("results", "skipped"):
            if key in fields:
                fields[key] = [dict(item) for item in fields[key]]
        _boost_job.update(fields)


def do_boost_start(value=None):
    """自动随机使用助力券；value 为空表示用完全部可用助力券。"""
    global _boost_job
    try:
        count = None if value in (None, "") else boost_engine.validate_count(value)
    except boost_engine.BoostError as exc:
        return {"ok": False, "msg": str(exc)}
    aid = _active_account_id()
    cfg = cfg_or_none()
    if not cfg:
        return {"ok": False, "msg": "config.json 缺失或凭证为空"}
    meta = account_store.get_account(aid) if aid else None
    account_label = account_store.display_name(meta) if meta else ""

    with _boost_job_lock:
        if _boost_job["running"]:
            running_aid = str(_boost_job.get("account_id") or "")
            if running_aid and running_aid != aid:
                running_label = _boost_job.get("account_label") or running_aid
                return {
                    "ok": False, "code": "running",
                    "msg": "账号「%s」正在使用助力券，同一时刻仅允许单账号运行" % running_label,
                    "job": _boost_job_snapshot_locked(aid),
                }
            return {
                "ok": False, "code": "running", "msg": "已有助力任务正在执行",
                "job": _boost_job_snapshot_locked(aid),
            }
        _boost_job = _new_boost_job()
        _boost_job.update({
            "running": True, "requested": count or 0, "started_at": time.time(),
            "account_id": aid, "account_label": account_label,
        })

    def should_stop():
        with _boost_job_lock:
            return bool(_boost_job.get("cancel_requested"))

    def worker():
        try:
            result = boost_engine.run_boost(
                cfg, quiet_call, count,
                progress=lambda state: _boost_job_update(**state),
                should_stop=should_stop,
                own_uid=cfg.get("model_user_id"),
            )
            _boost_job_update(**dict(result, finished_at=time.time()))
        except boost_engine.BoostError as exc:
            _boost_job_update(
                running=False, error=str(exc), error_kind=exc.kind,
                finished_at=time.time(),
            )
        except Exception as exc:
            _boost_job_update(
                running=False, error="助力任务异常：%s" % exc,
                error_kind="error", finished_at=time.time(),
            )
        finally:
            _cache.pop(_acct_cache_key("boost_coupons", aid), None)
            clear_lottery_cache(lottery_engine.SOURCE_BOOST, aid=aid)

    threading.Thread(target=worker, daemon=True).start()
    label = "全部可用" if count is None else str(count)
    return {
        "ok": True,
        "msg": "已开始自动使用助力券（%s 张），随机选择可助力作品，可随时停止后续助力" % label,
        "job": boost_job_snapshot(),
    }


def do_boost_stop():
    with _boost_job_lock:
        if not _boost_job["running"]:
            return {"ok": False, "msg": "当前没有正在执行的助力任务"}
        _boost_job["cancel_requested"] = True
    return {"ok": True, "msg": "已请求停止，将在当前张结束后停止后续助力", "job": boost_job_snapshot()}


def do_signin():
    aid = _active_account_id()
    cfg = cfg_or_none()
    if not cfg:
        return {"ok": False, "msg": "config.json 缺失或凭证为空"}
    paths = _active_paths(aid)
    meta = account_store.get_account(aid) if aid else None
    label = account_store.display_name(meta) if meta else ""
    if paths["signin_log"] == _DEFAULT_SIGNIN_LOG and not label:
        code = cc.run_once(cfg, check_only=False)
    else:
        code = cc.run_once(cfg, check_only=False, log_path=paths["signin_log"], account_label=label)
    _cache.pop(_acct_cache_key("sign", aid), None)
    _cache.pop(_acct_cache_key("account", aid), None)
    clear_lottery_cache(aid=aid)
    if code == 0:
        return {"ok": True, "msg": "签到完成（若今日已签会直接跳过）"}
    if code == 2:
        return {"ok": False, "msg": "登录凭证已失效，请重新登录更新凭证"}
    return {"ok": False, "msg": "签到失败，详见签到日志"}


def _clear_bought(gid=None, aid=None):
    """清除「已兑换成功」标记，返回清除的条数。

    bought 一旦为真，check_once 就再也不会给该商品下单；
    所以开关从关转为开时必须一并清掉，否则开关打开也不会真正下单。
    """
    state_path = _active_paths(aid)["watch_state"] if (_is_legacy_override() or aid or _active_account_id()) else None
    st = wg.load_state(state_path)
    cleared = 0
    for key, rec in st.items():
        if not isinstance(rec, dict) or not rec.get("bought"):
            continue
        if gid is not None and key != gid:
            continue
        rec["bought"] = False
        rec["last_buy_at"] = 0
        rec["cooldown_logged"] = False
        cleared += 1
    if cleared:
        wg.save_state(st, state_path)
    return cleared


def do_toggle_target_autobuy(gid, value):
    """按商品切换自动购买开关"""
    if not gid:
        return {"ok": False, "msg": "缺少商品 id"}
    aid = _active_account_id()
    paths = _active_paths(aid)
    state_path = paths["watch_state"] if (_is_legacy_override() or aid) else None
    value = bool(value)
    wcfg = read_watch_cfg()
    st = wg.load_state(state_path)
    if not wg.set_target_auto_buy(wcfg, gid, value, st):
        return {"ok": False, "msg": "监控列表中不存在该商品"}
    write_watch_cfg(wcfg)
    name = next((str(t.get("name") or gid) for t in (wcfg.get("targets") or []) if t.get("id") == gid), gid)
    extra = ""
    if value:
        wg.clear_buy_disabled(state_path)
        if _clear_bought(gid, aid=aid):
            extra = "（已清除该商品的历史兑换标记）"
    return {"ok": True, "id": gid, "auto_buy": value,
            "msg": "「%s」自动购买已%s%s" % (name, "开启" if value else "关闭", extra)}


def do_set_all_autobuy(value):
    """批量开启 / 关闭所有监控商品的自动购买"""
    aid = _active_account_id()
    paths = _active_paths(aid)
    state_path = paths["watch_state"] if (_is_legacy_override() or aid) else None
    value = bool(value)
    wcfg = read_watch_cfg()
    count = wg.set_all_auto_buy(wcfg, value, wg.load_state(state_path))
    if not count:
        return {"ok": False, "msg": "监控列表为空，先添加要监控的商品"}
    write_watch_cfg(wcfg)
    extra = ""
    if value:
        wg.clear_buy_disabled(state_path)
        cleared = _clear_bought(aid=aid)
        if cleared:
            extra = "（已清除 %d 个商品的历史兑换标记）" % cleared
    return {"ok": True, "auto_buy": value, "count": count,
            "msg": "已%s全部 %d 个商品的自动购买%s" % ("开启" if value else "关闭", count, extra)}


def do_add_target(gid):
    # 优先复用按账号分桶的原始商品缓存，仅未命中/缺该商品时才回源一次，避免每次点击全量翻页
    raw, err = _lookup_goods_raw(gid)
    if err == "ratelimit":
        return {"ok": False, "msg": "接口已限流，请稍后再试（本轮不再重试）"}
    if err == "token":
        return {"ok": False, "msg": "登录凭证已失效，请重新登录更新凭证"}
    if not raw:
        return {"ok": False, "msg": "商品不存在或列表已刷新，请重试"}
    gid_name = raw.get("name") or gid
    aid = _active_account_id()
    paths = _active_paths(aid)
    state_path = paths["watch_state"] if (_is_legacy_override() or aid) else None
    wcfg = read_watch_cfg()
    ids = {t.get("id") for t in wcfg.get("targets") or []}
    if gid in ids:
        return {"ok": False, "msg": "该商品已在监控列表中"}
    # 新加入的商品默认关闭自动购买：花积分且不可撤销，必须逐个显式开启
    wcfg.setdefault("targets", []).append(
        {"id": gid, "name": gid_name, "auto_buy": False})
    write_watch_cfg(wcfg)
    st = wg.load_state(state_path)
    rec = st.get(gid)
    if isinstance(rec, dict) and (rec.get("delisted") or rec.get("delisted_at") or rec.get("delisted_notified_at")):
        rec["delisted"] = False
        rec["delisted_at"] = 0
        rec["delisted_notified_at"] = 0
        wg.save_state(st, state_path)
    return {"ok": True, "msg": "已加入监控：%s" % gid_name}


def do_remove_target(gid):
    aid = _active_account_id()
    wcfg = read_watch_cfg()
    before = len(wcfg.get("targets") or [])
    wcfg["targets"] = [t for t in (wcfg.get("targets") or []) if t.get("id") != gid]
    if len(wcfg["targets"]) == before:
        return {"ok": False, "msg": "监控列表中不存在该商品"}
    write_watch_cfg(wcfg)
    return {"ok": True, "msg": "已移出监控"}


def do_toggle_notify(value):
    """开启或关闭桌面通知总开关（持久化到当前账号 goods_watch.json）。"""
    if not isinstance(value, bool):
        return {"ok": False, "msg": "通知开关参数必须为布尔值"}
    aid = _active_account_id()
    wcfg = read_watch_cfg()
    wcfg["notify_enabled"] = value
    write_watch_cfg(wcfg)
    return {
        "ok": True,
        "notify_enabled": value,
        "msg": "系统通知已%s" % ("开启" if value else "关闭"),
    }


def do_test_notify():
    aid = _active_account_id()
    wcfg = read_watch_cfg()
    if not wg.is_notify_enabled(wcfg):
        return {"ok": False, "msg": "系统通知已关闭，请先开启通知后再测试"}
    meta = account_store.get_account(aid) if aid else None
    suffix = " · %s" % account_store.display_name(meta) if meta else ""
    wg.send_notify(wcfg, "创想云监控 · 测试" + suffix, "如果你看到这条，通知通道正常", wcfg.get("open_url", ""))
    return {"ok": True, "msg": "已发送测试通知"}


_srv_ref = {"srv": None}


TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def cost_label(cost, currency):
    if cost is None:
        return "—"
    if not cost:
        return "免费"
    return "%s %s" % (format(cost, ","), "云币" if currency == "coin" else "积分")


def do_buy(gid):
    """面板手动兑换：前置校验库存、余额、地址后调用下单接口（不可撤销）"""
    aid = _active_account_id()
    cfg = cfg_or_none()
    if not cfg:
        return {"ok": False, "msg": "config.json 缺失或凭证为空"}
    # 优先复用按账号分桶的原始商品缓存，仅未命中/缺该商品时才回源一次，避免每次点击全量翻页
    g, g_err = _lookup_goods_raw(gid, cfg)
    if g_err == "ratelimit":
        return {"ok": False, "msg": "接口已限流，请稍后再试（本轮不再重试）"}
    if g_err == "token":
        return {"ok": False, "msg": "登录凭证已失效，请重新登录更新凭证"}
    if not g:
        if g_err in ("network", "fail"):
            return {"ok": False, "msg": "商品列表获取失败，请稍后重试"}
        return {"ok": False, "msg": "商品不存在或已下架"}
    if not wg.is_in_stock(g):
        return {"ok": False, "msg": "该商品当前无货，未下单"}

    if g.get("payMethod") == 2:
        cost, cur_key, cur_name = g.get("coin") or 0, "coin", "云币"
    else:
        cost, cur_key, cur_name = g.get("kwBeans") or 0, "kwbeans", "积分"
    wallet = (quiet_call(cfg, wg.INFO_API, {}).get("result") or {}).get("walletUserInfo") or {}
    bal = wallet.get(cur_key)
    if bal is not None and bal < cost:
        return {"ok": False,
                "msg": "%s不足：需 %s，当前余额 %s，未下单" % (cur_name, cost_label(cost, cur_key), bal)}

    wcfg = read_watch_cfg()
    raw_addrs, addr_err = wg.fetch_addresses(cfg, caller=quiet_call)
    if addr_err == "token":
        return {"ok": False, "msg": "登录凭证已失效，请重新登录更新凭证"}
    if addr_err:
        return {"ok": False, "msg": "获取收货地址失败，请稍后重试"}
    addr, _ = wg.select_buy_address(raw_addrs, wcfg.get("address_id") or "")
    if not addr or not addr.get("id"):
        return {"ok": False, "msg": "账号无收货地址，请先前往创想云官网添加后再下单"}

    # address 必须传完整地址对象（与官网前端一致），只传 id 会返回 Invalid Parameter
    r = quiet_call(cfg, wg.BUY_API, {"id": gid, "address": addr, "remark": "", "buyNum": 1})
    paths = _active_paths(aid)
    meta = account_store.get_account(aid) if aid else None
    label = account_store.display_name(meta) if meta else ""
    prefix = "[%s] " % label if label else ""
    wg.log(
        "%s[UI兑换] %s | %s %s | 返回 %s" % (
            prefix, g.get("name"), cost_label(cost, cur_key), cur_name,
            json.dumps(r, ensure_ascii=False)[:200],
        ),
        log_path=paths["watch_log"] if paths["watch_log"] != _DEFAULT_WATCH_LOG else None,
    )
    if r.get("code") == 0:
        suffix = " · %s" % label if label else ""
        wg.send_notify(wcfg, "创想云兑换成功" + suffix, "%s 已下单，扣除 %s" % (g.get("name"), cost_label(cost, cur_key)), "")
        return {"ok": True, "msg": "兑换成功：%s（已扣 %s）" % (g.get("name"), cost_label(cost, cur_key))}
    return {"ok": False, "msg": "下单未成功（code=%s, msg=%s）" % (r.get("code"), r.get("msg"))}


def do_set_buy_address(address_id=""):
    """切换本地自动购买与手动兑换使用的收货地址（空串表示跟随官网默认地址）。"""
    aid_acct = _active_account_id()
    cfg = cfg_or_none()
    aid = str(address_id or "").strip()
    if not aid:
        wcfg = read_watch_cfg()
        wcfg["address_id"] = ""
        write_watch_cfg(wcfg)
        summary = build_address_summary(wcfg, addresses_cached(), cfg)
        return {
            "ok": True,
            "address_id": "",
            "address": summary,
            "msg": "已切换为自动跟随创想云官网默认地址",
        }

    pack = addresses_cached()
    matched = next((item for item in (pack.get("items") or []) if item.get("id") == aid), None)
    if matched is None:
        _cache.pop(_acct_cache_key("addresses", aid_acct), None)
        pack = addresses_cached()
        matched = next((item for item in (pack.get("items") or []) if item.get("id") == aid), None)

    if pack.get("err"):
        return {"ok": False, "msg": "无法校验收货地址，请检查网络或登录状态"}
    if matched is None:
        return {"ok": False, "msg": "未在当前账号中找到该收货地址，请先点击同步地址"}

    wcfg = read_watch_cfg()
    wcfg["address_id"] = aid
    write_watch_cfg(wcfg)
    summary = build_address_summary(wcfg, pack, cfg)
    return {
        "ok": True,
        "address_id": aid,
        "address": summary,
        "msg": "已切换自动购买与兑换收货地址：%s" % (matched.get("name") or aid),
    }


def do_refresh_addresses():
    """强制清缓存并重新同步创想云官网收货地址列表。"""
    aid = _active_account_id()
    _cache.pop(_acct_cache_key("addresses", aid), None)
    cfg = cfg_or_none()
    pack = addresses_cached()
    summary = build_address_summary(read_watch_cfg(), pack, cfg)
    err = pack.get("err")
    if err == "token":
        return {"ok": False, "address": summary, "msg": "登录凭证已失效，请重新登录"}
    if err:
        return {"ok": False, "address": summary, "msg": "同步收货地址失败，请稍后重试"}
    count = summary.get("count") or 0
    msg = (
        "已同步创想云收货地址（共 %d 条）" % count
        if count > 0
        else "已同步，当前账号尚未在官网设置收货地址"
    )
    return {"ok": True, "address": summary, "msg": msg}


def do_set_schedule(hhmm):
    """修改签到任务的每日触发时间（写回 Windows 计划任务触发器）"""
    if sys.platform != "win32":
        return {"ok": False, "msg": "Windows 计划任务仅支持 Windows 系统"}
    hhmm = str(hhmm or "").strip()
    if not TIME_RE.match(hhmm):
        return {"ok": False, "msg": "时间格式应为 HH:MM（24 小时制，如 08:30）"}
    cur = task_info(TASK_SIGN, "creality_checkin.py")
    if cur.get("exists") is False:
        return {"ok": False, "msg": "尚未创建 CrealityDailySignin 计划任务，请先点击「一键创建计划任务」"}
    ps = (
        "$ErrorActionPreference='Stop';"
        "try{"
        "  $trg=New-ScheduledTaskTrigger -Daily -At '%s';"
        "  Set-ScheduledTask -TaskName '%s' -Trigger $trg | Out-Null;"
        "  $i=Get-ScheduledTaskInfo -TaskName '%s';"
        "  $n=''; if($i.NextRunTime){$n=$i.NextRunTime.ToString('yyyy-MM-dd HH:mm:ss')}"
        "  [pscustomobject]@{ok=$true;next=$n} | ConvertTo-Json -Compress"
        "}catch{"
        "  [pscustomobject]@{ok=$false;msg=$_.Exception.Message} | ConvertTo-Json -Compress"
        "}"
    ) % (hhmm, TASK_SIGN, TASK_SIGN)
    data = ps_json(ps, timeout=45)
    _cache.pop("tasks", None)
    if not isinstance(data, dict):
        return {"ok": False, "msg": "修改失败：无法调用任务计划程序"}
    if data.get("ok"):
        return {"ok": True,
                "msg": "签到时间已改为每天 %s（下次运行 %s）" % (hhmm, data.get("next") or "—")}
    return {"ok": False, "msg": "修改失败：%s" % str(data.get("msg"))[:160]}


def _register_windows_tasks(sign_time=None, base_dir=None, overwrite=False):
    """注册或更新本项目的 Windows 计划任务（当前用户级，不静默覆盖其他目录任务）。"""
    if sys.platform != "win32":
        return {
            "ok": False, "supported": False, "created": [], "already_current": [],
            "conflict_other_dir": [], "msg": "Windows 计划任务仅支持 Windows 系统",
        }
    explicit_time = str(sign_time or "").strip()
    if explicit_time and not TIME_RE.match(explicit_time):
        return {
            "ok": False, "supported": True, "created": [], "already_current": [],
            "conflict_other_dir": [], "msg": "时间格式应为 HH:MM（24 小时制，如 08:30）",
        }

    repo_dir = os.path.abspath(base_dir or BASE_DIR)
    cur_sign = task_info(TASK_SIGN, "creality_checkin.py")
    cur_watch = task_info(TASK_WATCH, "watch_goods.py")

    effective_sign_time = explicit_time
    if not effective_sign_time:
        existing_trigger = str(cur_sign.get("trigger") or "").strip()
        if overwrite and cur_sign.get("exists") and TIME_RE.match(existing_trigger):
            effective_sign_time = existing_trigger
        else:
            effective_sign_time = DEFAULT_SIGN_TIME

    to_create = []
    already_current = []
    conflict_other_dir = []
    for key, name, info in (("sign", TASK_SIGN, cur_sign), ("watch", TASK_WATCH, cur_watch)):
        if overwrite:
            to_create.append(key)
            continue
        if info.get("exists") is None:
            return {
                "ok": False, "supported": True, "created": [], "already_current": [],
                "conflict_other_dir": [], "repo_dir": repo_dir,
                "msg": "无法查询 Windows 任务计划程序状态",
            }
        if info.get("exists"):
            if info.get("matches_current_dir"):
                already_current.append(name)
            else:
                conflict_other_dir.append({
                    "name": name,
                    "arguments": info.get("arguments") or "",
                    "workDir": info.get("workDir") or "",
                })
        else:
            to_create.append(key)

    if not to_create:
        return {
            "ok": True, "supported": True, "created": [],
            "already_current": already_current,
            "conflict_other_dir": conflict_other_dir,
            "sign_time": effective_sign_time, "repo_dir": repo_dir,
            "msg": "未新建计划任务",
        }

    pyw = resolve_pythonw(repo_dir)
    ps = (
        "$ErrorActionPreference='Stop';"
        "try{"
        "  $pyw=$env:CC_PYW;"
        "  $repo=$env:CC_REPO;"
        "  $signTime=$env:CC_SIGN_TIME;"
        "  $targets=$env:CC_TARGETS -split ',';"
        "  $created=@();"
        "  $set=New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable;"
        "  if($targets -contains 'sign'){"
        "    $act=New-ScheduledTaskAction -Execute $pyw -Argument ('\"' + (Join-Path $repo 'creality_checkin.py') + '\"') -WorkingDirectory $repo;"
        "    $trg=New-ScheduledTaskTrigger -Daily -At $signTime;"
        "    Register-ScheduledTask -TaskName 'CrealityDailySignin' -Action $act -Trigger $trg -Settings $set -Description '创想云每日自动签到' -Force | Out-Null;"
        "    $created+='CrealityDailySignin';"
        "  }"
        "  if($targets -contains 'watch'){"
        "    $act=New-ScheduledTaskAction -Execute $pyw -Argument ('\"' + (Join-Path $repo 'watch_goods.py') + '\" --once') -WorkingDirectory $repo;"
        "    $trg=New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 1);"
        "    Register-ScheduledTask -TaskName 'CrealityGoodsWatch' -Action $act -Trigger $trg -Settings $set -Description '创想云商城库存监控' -Force | Out-Null;"
        "    $created+='CrealityGoodsWatch';"
        "  }"
        "  [pscustomobject]@{ok=$true;created=$created} | ConvertTo-Json -Compress"
        "}catch{"
        "  [pscustomobject]@{ok=$false;msg=$_.Exception.Message} | ConvertTo-Json -Compress"
        "}"
    )
    data = ps_json(ps, timeout=45, env_extra={
        "CC_PYW": pyw,
        "CC_REPO": repo_dir,
        "CC_SIGN_TIME": effective_sign_time,
        "CC_TARGETS": ",".join(to_create),
    })
    _cache.pop("tasks", None)
    if not isinstance(data, dict):
        return {
            "ok": False, "supported": True, "created": [],
            "already_current": already_current,
            "conflict_other_dir": conflict_other_dir,
            "repo_dir": repo_dir,
            "msg": "无法调用 Windows 任务计划程序",
        }
    if not data.get("ok"):
        return {
            "ok": False, "supported": True, "created": [],
            "already_current": already_current,
            "conflict_other_dir": conflict_other_dir,
            "repo_dir": repo_dir,
            "msg": str(data.get("msg") or "注册失败")[:160],
        }
    created = _as_str_list(data.get("created"))
    return {
        "ok": True, "supported": True, "created": created,
        "already_current": already_current,
        "conflict_other_dir": conflict_other_dir,
        "sign_time": effective_sign_time, "repo_dir": repo_dir,
        "msg": "已创建计划任务：%s" % "、".join(created),
    }


def maybe_auto_setup_tasks():
    """登录成功后自动检查并创建缺失的 Windows 计划任务，并记录界面告知信息。"""
    if sys.platform != "win32":
        return {"ok": True, "supported": False, "skipped": True}
    repo_dir = os.path.abspath(BASE_DIR)
    res = _register_windows_tasks(sign_time=None, base_dir=repo_dir, overwrite=False)
    if not res.get("ok"):
        _set_task_notice({
            "kind": "error",
            "repo_dir": repo_dir,
            "msg": "首次登录自动创建 Windows 计划任务失败：%s（您可点击重试，或参考 README 手动创建）"
            % (res.get("msg") or "未知错误"),
        })
    elif res.get("conflict_other_dir"):
        names = "、".join(c["name"] for c in res["conflict_other_dir"])
        _set_task_notice({
            "kind": "conflict",
            "conflicts": res["conflict_other_dir"],
            "created": res.get("created") or [],
            "repo_dir": repo_dir,
            "msg": "检测到系统中已存在指向其他目录的计划任务（%s），为避免覆盖已有配置已跳过自动修改；您可选择切换到当前目录或保持原样。"
            % names,
        })
    elif res.get("created"):
        sign_time = res.get("sign_time") or DEFAULT_SIGN_TIME
        _set_task_notice({
            "kind": "auto_created",
            "created": res["created"],
            "sign_time": sign_time,
            "repo_dir": repo_dir,
            "msg": "已为您自动创建 Windows 后台计划任务（%s）：每日 %s 自动签到、每 %d 分钟静默检查库存。如不需要，可随时一键清除。"
            % ("、".join(res["created"]), sign_time, DEFAULT_WATCH_INTERVAL_MIN),
        })
    else:
        _set_task_notice(None)
    return res


def do_tasks_install(overwrite=True, sign_time=None):
    """由用户在 Web 控制台手动触发创建或切换 Windows 计划任务。"""
    res = _register_windows_tasks(sign_time=sign_time, overwrite=overwrite)
    if res.get("ok"):
        _set_task_notice(None)
        names = res.get("created") or [TASK_SIGN, TASK_WATCH]
        return {
            "ok": True,
            "created": res.get("created") or [],
            "repo_dir": res.get("repo_dir"),
            "msg": "已创建/更新 Windows 计划任务（%s）" % "、".join(names),
        }
    return {"ok": False, "msg": "创建计划任务失败：%s" % (res.get("msg") or "未知错误")}


def do_tasks_remove():
    """在 Web 控制台一键清除本项目的 Windows 计划任务。"""
    if sys.platform != "win32":
        return {"ok": False, "supported": False, "msg": "Windows 计划任务仅支持 Windows 系统"}
    ps = (
        "$ErrorActionPreference='Stop';"
        "try{"
        "  $removed=@(); $missing=@();"
        "  foreach($n in @('CrealityDailySignin','CrealityGoodsWatch')){"
        "    $t=Get-ScheduledTask -TaskName $n -ErrorAction SilentlyContinue;"
        "    if($t){ Unregister-ScheduledTask -TaskName $n -Confirm:$false; $removed+=$n }"
        "    else { $missing+=$n }"
        "  }"
        "  [pscustomobject]@{ok=$true;removed=$removed;missing=$missing} | ConvertTo-Json -Compress"
        "}catch{"
        "  [pscustomobject]@{ok=$false;msg=$_.Exception.Message} | ConvertTo-Json -Compress"
        "}"
    )
    data = ps_json(ps, timeout=45)
    _cache.pop("tasks", None)
    _set_task_notice(None)
    if not isinstance(data, dict):
        return {"ok": False, "msg": "清除失败：无法调用任务计划程序"}
    if not data.get("ok"):
        return {"ok": False, "msg": "清除失败：%s" % str(data.get("msg") or "")[:160]}
    removed = _as_str_list(data.get("removed"))
    missing = _as_str_list(data.get("missing"))
    if removed:
        return {"ok": True, "removed": removed, "missing": missing,
                "msg": "已清除 Windows 计划任务：%s" % "、".join(removed)}
    return {"ok": True, "removed": [], "missing": missing,
            "msg": "当前未检测到本项目的 Windows 计划任务"}


def do_tasks_notice_dismiss():
    """关闭顶部计划任务提示横幅。"""
    _set_task_notice(None)
    return {"ok": True, "msg": "已关闭提示"}


def _invalidate_lottery_grant():
    global _lottery_grant
    with _lottery_job_lock:
        _lottery_grant = None


def _cancel_jobs_for_account(aid=None):
    global _lottery_grant
    with _lottery_job_lock:
        if not aid or not _lottery_job.get("account_id") or _lottery_job.get("account_id") == aid:
            if _lottery_job.get("running"):
                _lottery_job["cancel_requested"] = True
            else:
                _lottery_job.clear()
                _lottery_job.update(_new_lottery_job())
            _lottery_grant = None
            _lottery_used_grants.clear()
        elif _lottery_grant and _lottery_grant.get("account_id") == aid:
            _lottery_grant = None
    with _boost_job_lock:
        if not aid or not _boost_job.get("account_id") or _boost_job.get("account_id") == aid:
            if _boost_job.get("running"):
                _boost_job["cancel_requested"] = True
            else:
                _boost_job.clear()
                _boost_job.update(_new_boost_job())


def do_account_switch(account_id):
    """切换当前面板激活视图账号，并使旧账户的操作授权失效。"""
    if _is_legacy_override():
        return {"ok": False, "msg": "当前为单配置兼容模式"}
    try:
        meta = account_store.switch_account(account_id)
    except account_store.AccountStoreError as exc:
        return {"ok": False, "msg": str(exc)}
    _invalidate_lottery_grant()
    return {
        "ok": True,
        "msg": "已切换到账号：%s" % account_store.display_name(meta),
        "active_account_id": meta["id"],
        "account": meta,
    }


def do_account_update(account_id=None, label=None, signin_enabled=None, watch_enabled=None, set_watch_reader=False):
    """更新指定账号的备注、自动签到/监控开关或主监控通道。"""
    if _is_legacy_override():
        return {"ok": False, "msg": "当前为单配置兼容模式"}
    target_id = str(account_id or "").strip() or _active_account_id()
    if not target_id:
        return {"ok": False, "msg": "当前没有可编辑的账号"}
    try:
        meta = account_store.update_account(
            target_id,
            label=label,
            signin_enabled=signin_enabled,
            watch_enabled=watch_enabled,
            set_watch_reader=bool(set_watch_reader),
        )
    except account_store.AccountStoreError as exc:
        return {"ok": False, "msg": str(exc)}
    return {
        "ok": True,
        "msg": "已更新账号「%s」设置" % account_store.display_name(meta),
        "account": meta,
        "accounts": get_accounts_payload(),
    }


def do_account_remove(account_id=None, remove_tasks=False):
    """移除指定（或当前激活）账号的本地凭证、监控配置、状态与日志。"""
    if _is_legacy_override():
        return do_auth_logout(remove_tasks=remove_tasks)

    target_id = str(account_id or "").strip() or _active_account_id()
    if not target_id:
        return {"ok": False, "msg": "当前没有可移除的账号"}

    auth_manager.login_manager.reset()
    _cancel_jobs_for_account(target_id)
    try:
        res = account_store.remove_account(target_id, clean_temp_profiles=True)
    except account_store.AccountStoreError as exc:
        return {"ok": False, "msg": str(exc)}

    _clear_account_cache(target_id)
    tasks_removed = []
    if remove_tasks and sys.platform == "win32":
        try:
            t_res = do_tasks_remove()
            tasks_removed = t_res.get("removed") or []
        except Exception:
            tasks_removed = []
    if res.get("remaining_count", 0) == 0:
        _set_task_notice(None)
        _cache.clear()

    msg = "已移除账号并清理本地数据"
    if tasks_removed:
        msg += "，并清除计划任务：%s" % "、".join(tasks_removed)
    return {
        "ok": True,
        "msg": msg,
        "removed_id": res["removed_id"],
        "remaining_count": res["remaining_count"],
        "next_active_id": res["next_active_id"],
        "tasks_removed": tasks_removed,
    }


def get_auth_status(force_check=False):
    """返回当前登录态与引导登录会话状态（绝不返回 token）。"""
    aid = _active_account_id()
    cfg = cfg_or_none()
    session = auth_manager.login_manager.snapshot()
    acct_payload = get_accounts_payload() if not _is_legacy_override() else {
        "max_accounts": account_store.MAX_ACCOUNTS,
        "active_account_id": "",
        "accounts": [],
    }
    cur_meta = next((a for a in acct_payload["accounts"] if a["id"] == aid), None) if aid else None

    if not cfg:
        return {
            "authenticated": False,
            "reason": "no_config",
            "uid_masked": "",
            "active_account_id": aid,
            "account_label": (cur_meta or {}).get("label") or "",
            "accounts": acct_payload["accounts"],
            "max_accounts": acct_payload["max_accounts"],
            "network_error": False,
            "session": session,
        }
    uid_masked = auth_manager.mask_uid(cfg.get("model_user_id", ""))
    if force_check:
        _cache.pop(_acct_cache_key("sign", aid), None)
    sign = sign_cached()
    if sign.get("error") == "token":
        return {
            "authenticated": False,
            "reason": "expired",
            "uid_masked": uid_masked,
            "active_account_id": aid,
            "account_label": (cur_meta or {}).get("label") or "",
            "accounts": acct_payload["accounts"],
            "max_accounts": acct_payload["max_accounts"],
            "network_error": False,
            "session": session,
        }
    return {
        "authenticated": True,
        "reason": None,
        "uid_masked": uid_masked,
        "active_account_id": aid,
        "account_label": (cur_meta or {}).get("label") or "",
        "accounts": acct_payload["accounts"],
        "max_accounts": acct_payload["max_accounts"],
        "network_error": bool(sign.get("error")),
        "session": session,
    }


def _existing_device_id(uid):
    """只读获取账号已持久化的 device_id（缺失/无效/异常时返回空串，绝不生成新指纹）。

    多账号模式读 accounts/<uid>/config.json；旧版单文件兼容模式读当前 config.json。
    """
    target = str(uid or "").strip()
    try:
        if _is_legacy_override():
            path = cc.CONFIG_PATH
            if not path or not os.path.exists(path):
                return ""
            with open(path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            if not isinstance(cfg, dict):
                return ""
            saved_uid = str(cfg.get("model_user_id") or "").strip()
            if target and saved_uid and saved_uid != target:
                return ""
            return str(cfg.get("device_id") or "").strip()
        return str(account_store.get_existing_device_id(target) or "").strip()
    except Exception:
        return ""


def _save_account_credentials(token, uid, label="", device_id=None):
    example_path = os.path.join(BASE_DIR, "config.example.json")
    watch_example_path = os.path.join(BASE_DIR, "goods_watch.example.json")
    if _is_legacy_override():
        auth_manager.save_credentials(token, uid, cc.CONFIG_PATH, example_path, device_id=device_id)
        _cache.clear()
        return None
    clean_label = str(label or "").strip()
    existing = account_store.get_account(uid)
    eff_label = clean_label if clean_label else (None if existing else "")
    meta = account_store.upsert_account(
        token,
        uid,
        label=eff_label,
        activate=True,
        example_path=example_path,
        watch_example_path=watch_example_path,
        # 透传登录校验阶段实际使用的 device_id，避免落盘时再生成新指纹（DUID 漂移）
        device_id=device_id,
    )
    _clear_account_cache(meta["id"])
    _cache.pop("goods", None)
    _cache.pop(_acct_cache_key("goods_raw", meta["id"]), None)
    _invalidate_lottery_grant()
    return meta


def do_auth_start_browser(label=""):
    """启动本地浏览器窗口引导用户登录 crealitycloud.cn。"""
    # 同一会话内按 UID 复用同一个 device_id：校验与落盘使用完全一致的设备指纹
    session_device_ids = {}

    def _session_device_id(uid):
        dev_id = (
            session_device_ids.get(uid)
            or _existing_device_id(uid)
            or str(uuid.uuid4())
        )
        session_device_ids[uid] = dev_id
        return dev_id

    def verify_fn(token, uid):
        return auth_manager.verify_credentials(
            token, uid, quiet_call, device_id=_session_device_id(uid))

    def on_success(token, uid):
        _save_account_credentials(
            token, uid, label=label,
            device_id=session_device_ids.get(uid) or _session_device_id(uid))
        try:
            maybe_auto_setup_tasks()
        except Exception:
            pass

    return auth_manager.login_manager.start(verify_fn, on_success)


def do_auth_cancel_browser():
    """取消进行中的浏览器登录会话。"""
    session = auth_manager.login_manager.cancel()
    return {"ok": True, "msg": "已取消浏览器登录", "session": session}


def do_auth_manual_login(raw_cookie="", model_token="", model_user_id="", label=""):
    """校验并保存手动粘贴的登录凭证。"""
    token, uid, err = auth_manager.parse_credentials(raw_cookie, model_token, model_user_id)
    if err:
        return {"ok": False, "msg": err}
    # 先取该账号已持久化的 device_id（没有才新生成），校验与落盘全程复用同一个指纹
    dev_id = _existing_device_id(uid) or str(uuid.uuid4())
    res = auth_manager.verify_credentials(token, uid, quiet_call, device_id=dev_id)
    if not res.get("ok"):
        return {"ok": False, "msg": res.get("msg") or "凭证验证失败", "kind": res.get("kind")}
    auth_manager.login_manager.cancel()
    try:
        meta = _save_account_credentials(token, uid, label=label, device_id=dev_id)
    except account_store.AccountLimitError as exc:
        return {"ok": False, "code": "account_limit", "msg": str(exc)}
    except account_store.AccountStoreError as exc:
        return {"ok": False, "msg": str(exc)}
    task_setup = None
    try:
        task_setup = maybe_auto_setup_tasks()
    except Exception:
        task_setup = None
    return {
        "ok": True,
        "msg": "登录验证成功，正在进入控制台…",
        "uid_masked": auth_manager.mask_uid(uid),
        "account_id": meta["id"] if meta else uid,
        "account": meta,
        "task_setup": task_setup,
    }


def do_auth_logout(remove_tasks=False):
    """退出当前账户并彻底清理本地凭证、监控配置、状态与运行日志。"""
    if not _is_legacy_override() and _active_account_id():
        return do_account_remove(account_id=None, remove_tasks=remove_tasks)

    auth_manager.login_manager.reset()
    _set_task_notice(None)
    _cancel_jobs_for_account(None)
    cleaned = auth_manager.purge_local_data(
        config_path=cc.CONFIG_PATH,
        watch_cfg_path=WATCH_CFG_PATH,
        state_path=wg.STATE_PATH,
        log_paths=[cc.LOG_PATH, wg.LOG_PATH],
        clean_temp_profiles=True,
    )
    tasks_removed = []
    if remove_tasks and sys.platform == "win32":
        try:
            t_res = do_tasks_remove()
            tasks_removed = t_res.get("removed") or []
        except Exception:
            tasks_removed = []
    _cache.clear()
    msg = "已退出登录并清理本地账户数据"
    if tasks_removed:
        msg += "，并清除计划任务：%s" % "、".join(tasks_removed)
    return {
        "ok": True,
        "msg": msg,
        "removed": cleaned.get("removed") or [],
        "tasks_removed": tasks_removed,
    }


def do_refresh_cache():
    """手动刷新面板缓存，带 REFRESH_COOLDOWN_SECONDS 节流（节流时不清空缓存）。"""
    global _last_refresh_at
    now_ts = time.time()
    if now_ts - _last_refresh_at < REFRESH_COOLDOWN_SECONDS:
        return {"ok": True, "msg": "刷新过于频繁，请稍后再试", "throttled": True}
    _last_refresh_at = now_ts
    _cache.clear()
    return {"ok": True, "msg": "已刷新"}


def do_shutdown():
    """停掉面板进程（pythonw 启动后没有控制台可关，只能从页面停）"""
    auth_manager.login_manager.cancel()

    def worker():
        time.sleep(0.5)
        srv = _srv_ref.get("srv")
        if srv:
            srv.shutdown()
    threading.Thread(target=worker, daemon=True).start()
    return {"ok": True, "msg": "面板已停止"}


# ---------------- HTTP ----------------
def same_origin_request_error(headers, port, label="该操作"):
    """只允许本面板同源 JSON 请求，阻止跨站表单与 DNS rebinding。"""
    allowed_hosts = {"127.0.0.1:%s" % port, "localhost:%s" % port}
    host = (headers.get("Host") or "").strip().lower()
    if host not in allowed_hosts:
        return "已拒绝非本机面板地址的%s请求" % label
    origin = (headers.get("Origin") or "").strip().lower().rstrip("/")
    allowed_origins = {"http://" + item for item in allowed_hosts}
    if origin and origin not in allowed_origins:
        return "已拒绝跨来源的%s请求" % label
    fetch_site = (headers.get("Sec-Fetch-Site") or "").strip().lower()
    if fetch_site and fetch_site != "same-origin":
        return "已拒绝跨站点的%s请求" % label
    content_type = (headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
    if content_type != "application/json":
        return "%s只接受 application/json 请求" % label
    return None


def lottery_request_error(headers, port):
    """只允许本面板同源 JSON 请求启动抽奖，阻止跨站表单与 DNS rebinding。"""
    err = same_origin_request_error(headers, port, "抽奖")
    if err and err.startswith("抽奖只接受"):
        return "抽奖启动只接受 application/json 请求"
    return err


_ACCOUNT_SCOPED_ACTIONS = {
    "signin", "lottery_start", "lottery_stop", "boost_start", "boost_stop",
    "toggle_target_autobuy", "toggle_all_autobuy", "toggle_auto_buy",
    "add_target", "remove_target", "toggle_notify", "test_notify",
    "buy_goods", "set_buy_address", "refresh_addresses",
}

# 高敏写动作：下单、加入监控、签到、刷新缓存均串行执行，避免并发/连点叠加出副作用
_ACTION_LOCKED_ACTIONS = {"buy_goods", "add_target", "signin", "refresh"}


def _account_mismatch_error(payload):
    if _is_legacy_override():
        return None
    req_aid = str((payload or {}).get("account_id") or "").strip()
    if not req_aid:
        return None
    cur_aid = _active_account_id()
    if cur_aid and req_aid != cur_aid:
        return {
            "ok": False,
            "code": "account_mismatch",
            "msg": "当前激活账号已切换，请刷新页面后重试",
        }
    return None


class Handler(BaseHTTPRequestHandler):
    server_version = "CrealityUI/1.0"

    def log_message(self, *args):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    def do_GET(self):
        path = urlparse(self.path).path
        if path.startswith("/api/"):
            mark_ui_activity()
        if path in ("/", "/index.html"):
            fp = os.path.join(UI_DIR, "index.html")
            if not os.path.exists(fp):
                return self._send(500, "缺少 ui/index.html", "text/plain; charset=utf-8")
            with open(fp, "rb") as f:
                return self._send(200, f.read(), "text/html; charset=utf-8")
        if path == "/favicon.ico":
            fp = os.path.join(UI_DIR, "favicon.ico")
            if os.path.exists(fp):
                with open(fp, "rb") as f:
                    return self._send(200, f.read(), "image/x-icon")
            return self._send(204, b"", "image/x-icon")
        if path == "/api/accounts":
            with _lock:
                return self._json(get_accounts_payload())
        if path == "/api/auth/status":
            qs = parse_qs(urlparse(self.path).query)
            force = ((qs.get("force") or [""])[0]).strip().lower() in ("1", "true", "yes")
            with _lock:
                return self._json(get_auth_status(force_check=force))
        if path == "/api/overview":
            with _lock:
                return self._json(build_overview())
        if path == "/api/lottery/job":
            return self._json(lottery_job_snapshot(include_grant=True))
        if path == "/api/boost/job":
            return self._json(boost_job_snapshot())
        if path == "/api/goods":
            q = (parse_qs(urlparse(self.path).query).get("q") or [""])[0].strip()
            with _lock:
                pack = goods_cached()
            items = pack.get("items") or []
            if q:
                items = [g for g in items if q.lower() in g["name"].lower()]
            return self._json({"items": items[:80], "err": pack.get("err")})
        return self._send(404, "Not Found", "text/plain; charset=utf-8")

    def do_POST(self):
        mark_ui_activity()
        path = urlparse(self.path).path
        if path != "/api/action":
            return self._send(404, "Not Found", "text/plain; charset=utf-8")
        try:
            n = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
        except Exception:
            payload = {}
        action = payload.get("action")
        if action == "lottery_start":
            request_error = lottery_request_error(self.headers, self.server.server_port)
        elif action in (
            "auth_start_browser", "auth_cancel_browser", "auth_manual_login",
            "auth_logout", "account_switch", "account_update", "account_remove",
        ):
            request_error = same_origin_request_error(self.headers, self.server.server_port, "账户认证")
        else:
            request_error = same_origin_request_error(self.headers, self.server.server_port)
        if request_error:
            return self._json({"ok": False, "msg": request_error}, 403)
        if action in _ACCOUNT_SCOPED_ACTIONS:
            mismatch = _account_mismatch_error(payload)
            if mismatch:
                return self._json(mismatch)
        if action in _ACTION_LOCKED_ACTIONS:
            # 高敏写动作串行执行：避免连点/并发请求叠加出多笔下单或重复刷新
            with _action_lock:
                return self._dispatch_action(action, payload)
        return self._dispatch_action(action, payload)

    def _dispatch_action(self, action, payload):
        try:
            if action == "account_switch":
                return self._json(do_account_switch(payload.get("account_id", "")))
            if action == "account_update":
                return self._json(do_account_update(
                    account_id=payload.get("account_id"),
                    label=payload.get("label"),
                    signin_enabled=payload.get("signin_enabled"),
                    watch_enabled=payload.get("watch_enabled"),
                    set_watch_reader=bool(payload.get("set_watch_reader", False)),
                ))
            if action == "account_remove":
                return self._json(do_account_remove(
                    account_id=payload.get("account_id"),
                    remove_tasks=bool(payload.get("remove_tasks", False)),
                ))
            if action == "auth_start_browser":
                return self._json(do_auth_start_browser(label=payload.get("label", "")))
            if action == "auth_cancel_browser":
                return self._json(do_auth_cancel_browser())
            if action == "auth_manual_login":
                return self._json(do_auth_manual_login(
                    payload.get("raw_cookie", ""),
                    payload.get("model_token", ""),
                    payload.get("model_user_id", ""),
                    label=payload.get("label", ""),
                ))
            if action == "auth_logout":
                return self._json(do_auth_logout(remove_tasks=bool(payload.get("remove_tasks", False))))
            if action == "tasks_install":
                return self._json(do_tasks_install(
                    overwrite=bool(payload.get("overwrite", True)),
                    sign_time=payload.get("time"),
                ))
            if action == "tasks_remove":
                return self._json(do_tasks_remove())
            if action == "tasks_notice_dismiss":
                return self._json(do_tasks_notice_dismiss())
            if action == "signin":
                return self._json(do_signin())
            if action == "lottery_start":
                return self._json(do_lottery_start(
                    payload.get("count"), payload.get("operation_id"),
                    self.headers.get("X-Creality-Lottery-Token"),
                    speed_mode=payload.get("speed_mode"),
                    source=payload.get("source"),
                ))
            if action == "lottery_stop":
                return self._json(do_lottery_stop())
            if action == "boost_start":
                return self._json(do_boost_start(payload.get("count")))
            if action == "boost_stop":
                return self._json(do_boost_stop())
            if action == "toggle_target_autobuy":
                return self._json(do_toggle_target_autobuy(payload.get("id"), payload.get("value")))
            if action == "toggle_all_autobuy":
                return self._json(do_set_all_autobuy(payload.get("value")))
            if action == "toggle_auto_buy":   # 兼容旧页面脚本：等同全部开启/全部关闭
                return self._json(do_set_all_autobuy(payload.get("value")))
            if action == "add_target":
                return self._json(do_add_target(payload.get("id")))
            if action == "remove_target":
                return self._json(do_remove_target(payload.get("id")))
            if action == "toggle_notify":
                return self._json(do_toggle_notify(payload.get("value")))
            if action == "test_notify":
                return self._json(do_test_notify())
            if action == "shutdown":
                return self._json(do_shutdown())
            if action == "set_schedule":
                return self._json(do_set_schedule(payload.get("time")))
            if action == "buy_goods":
                return self._json(do_buy(payload.get("id")))
            if action == "set_buy_address":
                return self._json(do_set_buy_address(payload.get("address_id", "")))
            if action == "refresh_addresses":
                return self._json(do_refresh_addresses())
            if action == "refresh":
                return self._json(do_refresh_cache())
            return self._json({"ok": False, "msg": "未知操作：%s" % action}, 400)
        except Exception as e:
            return self._json({"ok": False, "msg": "执行异常：%s" % e}, 500)


def prewarm():
    """后台预热，避免首屏等待网络请求；仅预热当前激活账号，绝不静默轮询其他账号。

    面板无任何 API 交互超过 PREWARM_IDLE_SECONDS 后自动暂停预热，
    避免用户离开后仍在无人值守地周期性打上游接口。
    """
    while True:
        try:
            if should_run_prewarm() and cfg_or_none() is not None:
                with _lock:
                    build_overview()
        except Exception:
            pass
        time.sleep(120)


class Server(ThreadingHTTPServer):
    # Windows 下默认的 SO_REUSEADDR 允许重复绑定同一端口，
    # 关闭它才能让"重复启动"被正确检测到（抛 WinError 10048）
    allow_reuse_address = False


def main():
    if not os.path.isdir(UI_DIR):
        say("缺少 ui/index.html")
        sys.exit(1)
    url = "http://127.0.0.1:%d" % PORT
    try:
        srv = Server(("127.0.0.1", PORT), Handler)
    except OSError:
        # 端口被占用：已有面板在运行，直接打开浏览器即可
        say("面板已在运行中：%s" % url)
        if "--no-open" not in sys.argv:
            webbrowser.open(url)
        return
    _srv_ref["srv"] = srv
    threading.Thread(target=prewarm, daemon=True).start()
    say("面板已启动：%s" % url)
    if "--no-open" not in sys.argv:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        say("已停止")
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
