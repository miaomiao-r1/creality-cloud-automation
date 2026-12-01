#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
多账号隔离存储与注册表管理（纯 Python 标准库实现）

职责：
1. 在 accounts/ 下为每个账号维护完全隔离的配置、状态与日志目录
2. 维护 accounts/registry.json（绝不保存或返回 model_token）
3. 自动从旧版根目录单账号配置迁移至 accounts/<uid>/ 并清理重复明文凭证
4. 强制执行个人/家庭隔离账号数量上限（MAX_ACCOUNTS = 5）
"""

import copy
import json
import os
import re
import shutil
import tempfile
import threading
import time
import uuid

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_DEFAULT_ACCOUNTS_DIR = os.path.join(BASE_DIR, "accounts")
ACCOUNTS_DIR = _DEFAULT_ACCOUNTS_DIR

MAX_ACCOUNTS = 5
MAX_LABEL_LEN = 24
SCHEMA_VERSION = 1

REGISTRY_FILENAME = "registry.json"
CHANNEL_STATE_FILENAME = "watch_channel_state.json"
CHANNEL_LOG_FILENAME = "watch_channel.log"

_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
}
_ACCOUNT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_PLACEHOLDER_VALUES = {"YOUR_MODEL_TOKEN_HERE", "YOUR_MODEL_USER_ID_HERE"}
_PLACEHOLDER_RE = re.compile(r"^YOUR_[A-Z0-9_]+_HERE$", re.IGNORECASE)

_DEFAULT_WATCH_CFG = {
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

_store_lock = threading.RLock()


class AccountStoreError(Exception):
    """账号存储与隔离管理异常。"""


class AccountLimitError(AccountStoreError):
    """超出允许的最大隔离账号数量限制。"""


def _is_placeholder(value):
    text = str(value or "").strip()
    if not text:
        return True
    upper = text.upper()
    return upper in _PLACEHOLDER_VALUES or bool(_PLACEHOLDER_RE.match(upper))


def mask_uid(uid):
    """对 UID 做脱敏展示，绝不暴露 model_token。"""
    text = str(uid or "").strip()
    if not text:
        return ""
    if len(text) <= 5:
        return text[0] + "***" if len(text) > 1 else "*"
    return text[:3] + "****" + text[-2:]


def sanitize_account_id(uid):
    """校验并规范化账号 ID，防止路径穿越与 Windows 保留文件名冲突。"""
    text = str(uid or "").strip()
    if not _ACCOUNT_ID_RE.match(text):
        raise AccountStoreError("无效的账号 ID（仅允许字母、数字、下划线与连字符）")
    if text.upper() in _RESERVED_NAMES:
        raise AccountStoreError("无效的账号 ID（系统保留名称）")
    return text


def display_name(meta):
    """返回用于日志与通知的账号展示名称（绝不含 token）。"""
    if not isinstance(meta, dict):
        return ""
    label = str(meta.get("label") or "").strip()
    uid_masked = str(meta.get("uid_masked") or "").strip() or mask_uid(meta.get("id") or "")
    if label:
        return "%s (%s)" % (label, uid_masked) if uid_masked else label
    return uid_masked or str(meta.get("id") or "")


def _resolve_accounts_dir(accounts_dir=None):
    return os.path.abspath(accounts_dir or ACCOUNTS_DIR)


def registry_path(accounts_dir=None):
    return os.path.join(_resolve_accounts_dir(accounts_dir), REGISTRY_FILENAME)


def channel_state_path(accounts_dir=None):
    return os.path.join(_resolve_accounts_dir(accounts_dir), CHANNEL_STATE_FILENAME)


def channel_log_path(accounts_dir=None):
    return os.path.join(_resolve_accounts_dir(accounts_dir), CHANNEL_LOG_FILENAME)


def account_dir(account_id, accounts_dir=None):
    aid = sanitize_account_id(account_id)
    return os.path.join(_resolve_accounts_dir(accounts_dir), aid)


def account_paths(account_id, accounts_dir=None):
    """返回指定账号全部隔离文件路径。"""
    adir = account_dir(account_id, accounts_dir)
    return {
        "dir": adir,
        "config": os.path.join(adir, "config.json"),
        "watch_cfg": os.path.join(adir, "goods_watch.json"),
        "watch_state": os.path.join(adir, "watch_state.json"),
        "signin_log": os.path.join(adir, "signin.log"),
        "watch_log": os.path.join(adir, "watch.log"),
    }


def _read_json_dict(path):
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _atomic_write_json(path, data):
    parent = os.path.dirname(os.path.abspath(path))
    if parent and not os.path.exists(parent):
        os.makedirs(parent, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _normalize_label(label):
    if label is None:
        return ""
    return str(label).strip()[:MAX_LABEL_LEN]


def _ensure_account_watch_cfg(watch_cfg_path, watch_example_path=None):
    """确保账号目录下存在安全的 goods_watch.json（默认 auto_buy=False）。"""
    if os.path.isfile(watch_cfg_path):
        return
    ex_path = watch_example_path or os.path.join(BASE_DIR, "goods_watch.example.json")
    data = _read_json_dict(ex_path)
    if data is None:
        data = copy.deepcopy(_DEFAULT_WATCH_CFG)
    else:
        data = copy.deepcopy(data)
    data["auto_buy"] = False
    if not isinstance(data.get("targets"), list):
        data["targets"] = []
    _atomic_write_json(watch_cfg_path, data)


def _normalize_entry(raw):
    if not isinstance(raw, dict):
        return None
    try:
        aid = sanitize_account_id(raw.get("id") or "")
    except AccountStoreError:
        return None
    now = int(time.time())
    return {
        "id": aid,
        "uid_masked": str(raw.get("uid_masked") or "").strip() or mask_uid(aid),
        "label": _normalize_label(raw.get("label")),
        "signin_enabled": True if raw.get("signin_enabled") is None else bool(raw.get("signin_enabled")),
        "watch_enabled": True if raw.get("watch_enabled") is None else bool(raw.get("watch_enabled")),
        "created_at": int(raw.get("created_at") or now),
        "updated_at": int(raw.get("updated_at") or now),
    }


def _normalize_registry(raw):
    reg = raw if isinstance(raw, dict) else {}
    seen = set()
    accounts = []
    for item in (reg.get("accounts") or []):
        entry = _normalize_entry(item)
        if not entry or entry["id"] in seen:
            continue
        seen.add(entry["id"])
        accounts.append(entry)

    ids = [a["id"] for a in accounts]
    active_id = str(reg.get("active_account_id") or "").strip()
    if active_id not in seen:
        active_id = ids[0] if ids else ""

    reader_id = str(reg.get("watch_reader_id") or "").strip()
    if reader_id not in seen:
        watch_ids = [a["id"] for a in accounts if a.get("watch_enabled")]
        reader_id = watch_ids[0] if watch_ids else (ids[0] if ids else "")

    return {
        "version": SCHEMA_VERSION,
        "active_account_id": active_id,
        "watch_reader_id": reader_id,
        "accounts": accounts,
    }


def _sanitized_meta(entry, active_id, reader_id, accounts_dir=None):
    paths = account_paths(entry["id"], accounts_dir)
    cfg = _read_json_dict(paths["config"])
    has_creds = bool(
        cfg
        and not _is_placeholder(cfg.get("model_token"))
        and not _is_placeholder(cfg.get("model_user_id"))
    )
    out = dict(entry)
    out["is_active"] = entry["id"] == active_id
    out["is_watch_reader"] = entry["id"] == reader_id
    out["has_credentials"] = has_creds
    out["display_name"] = display_name(out)
    return out


def migrate_legacy_if_needed(accounts_dir=None, legacy_root=None):
    """将旧版根目录单账号配置自动迁移为首个隔离账号并清理重复明文凭证。"""
    with _store_lock:
        acc_dir = _resolve_accounts_dir(accounts_dir)
        reg_file = registry_path(acc_dir)
        if os.path.exists(reg_file):
            return False

        if legacy_root is None:
            if acc_dir != os.path.abspath(_DEFAULT_ACCOUNTS_DIR):
                return False
            root = BASE_DIR
        else:
            root = os.path.abspath(legacy_root)

        legacy_cfg_path = os.path.join(root, "config.json")
        cfg = _read_json_dict(legacy_cfg_path)
        if not cfg:
            return False
        token = str(cfg.get("model_token") or "").strip()
        uid_raw = str(cfg.get("model_user_id") or "").strip()
        if _is_placeholder(token) or _is_placeholder(uid_raw):
            return False
        try:
            uid = sanitize_account_id(uid_raw)
        except AccountStoreError:
            return False

        cfg = copy.deepcopy(cfg)
        cfg["model_token"] = token
        cfg["model_user_id"] = uid
        if not str(cfg.get("device_id") or "").strip():
            cfg["device_id"] = str(uuid.uuid4())
        if "random_delay_minutes" not in cfg:
            cfg["random_delay_minutes"] = 15

        paths = account_paths(uid, acc_dir)
        os.makedirs(paths["dir"], exist_ok=True)
        _atomic_write_json(paths["config"], cfg)

        for src_name, dst_key in (
            ("goods_watch.json", "watch_cfg"),
            ("watch_state.json", "watch_state"),
            ("signin.log", "signin_log"),
            ("watch.log", "watch_log"),
        ):
            src = os.path.join(root, src_name)
            if os.path.isfile(src) and not os.path.exists(paths[dst_key]):
                try:
                    shutil.copy2(src, paths[dst_key])
                except Exception:
                    pass

        _ensure_account_watch_cfg(paths["watch_cfg"], os.path.join(root, "goods_watch.example.json"))

        now = int(time.time())
        reg = {
            "version": SCHEMA_VERSION,
            "active_account_id": uid,
            "watch_reader_id": uid,
            "accounts": [{
                "id": uid,
                "uid_masked": mask_uid(uid),
                "label": "",
                "signin_enabled": True,
                "watch_enabled": True,
                "created_at": now,
                "updated_at": now,
            }],
        }
        _atomic_write_json(reg_file, reg)

        # 确认目标凭证和注册表已完整落盘后，再清理根目录重复明文凭证
        saved_cfg = _read_json_dict(paths["config"])
        saved_reg = _read_json_dict(reg_file)
        if not saved_cfg or not saved_reg:
            return False

        for legacy_name in ("config.json", "goods_watch.json", "watch_state.json", "signin.log", "watch.log"):
            lp = os.path.join(root, legacy_name)
            for cand in (lp, lp + ".tmp"):
                if os.path.isfile(cand):
                    try:
                        os.remove(cand)
                    except Exception:
                        pass
        return True


def load_registry(accounts_dir=None, auto_migrate=True, legacy_root=None):
    with _store_lock:
        acc_dir = _resolve_accounts_dir(accounts_dir)
        if auto_migrate:
            migrate_legacy_if_needed(acc_dir, legacy_root=legacy_root)
        raw = _read_json_dict(registry_path(acc_dir))
        return _normalize_registry(raw)


def save_registry(reg, accounts_dir=None):
    with _store_lock:
        norm = _normalize_registry(reg)
        _atomic_write_json(registry_path(accounts_dir), norm)
        return norm


def has_accounts(accounts_dir=None, auto_migrate=True, legacy_root=None):
    reg = load_registry(accounts_dir, auto_migrate=auto_migrate, legacy_root=legacy_root)
    return len(reg["accounts"]) > 0


def list_accounts(accounts_dir=None, auto_migrate=True, legacy_root=None):
    with _store_lock:
        reg = load_registry(accounts_dir, auto_migrate=auto_migrate, legacy_root=legacy_root)
        active_id = reg["active_account_id"]
        reader_id = reg["watch_reader_id"]
        return [
            _sanitized_meta(entry, active_id, reader_id, accounts_dir)
            for entry in reg["accounts"]
        ]


def get_active_account_id(accounts_dir=None, auto_migrate=True, legacy_root=None):
    reg = load_registry(accounts_dir, auto_migrate=auto_migrate, legacy_root=legacy_root)
    return reg["active_account_id"]


def get_account(account_id, accounts_dir=None, auto_migrate=True):
    with _store_lock:
        try:
            aid = sanitize_account_id(account_id)
        except AccountStoreError:
            return None
        reg = load_registry(accounts_dir, auto_migrate=auto_migrate)
        for entry in reg["accounts"]:
            if entry["id"] == aid:
                return _sanitized_meta(entry, reg["active_account_id"], reg["watch_reader_id"], accounts_dir)
        return None


def load_account_config(account_id, accounts_dir=None):
    """读取指定账号的独立 config.json；缺失或为占位符时返回 None。"""
    with _store_lock:
        try:
            paths = account_paths(account_id, accounts_dir)
        except AccountStoreError:
            return None
        cfg = _read_json_dict(paths["config"])
        if not cfg:
            return None
        token = str(cfg.get("model_token") or "").strip()
        uid = str(cfg.get("model_user_id") or "").strip()
        if _is_placeholder(token) or _is_placeholder(uid):
            return None
        if not str(cfg.get("device_id") or "").strip():
            cfg["device_id"] = str(uuid.uuid4())
            try:
                _atomic_write_json(paths["config"], cfg)
            except Exception:
                pass
        return cfg


def get_existing_device_id(uid, accounts_dir=None):
    """只读获取指定账号已持久化的 device_id（缺失或无效返回空串，不触发迁移写入）。"""
    with _store_lock:
        try:
            paths = account_paths(uid, accounts_dir)
        except AccountStoreError:
            return ""
        cfg = _read_json_dict(paths["config"])
        if not isinstance(cfg, dict):
            return ""
        return str(cfg.get("device_id") or "").strip()


def upsert_account(
    token,
    uid,
    label=None,
    activate=True,
    accounts_dir=None,
    example_path=None,
    watch_example_path=None,
    device_id=None,
):
    """新增或更新一个隔离账号配置；新账号数量受 MAX_ACCOUNTS 限制。

    device_id：仅在该账号尚无已持久化的非空 device_id 时生效，
    用于复用登录校验阶段生成的设备指纹，避免每次重新随机生成。
    """
    with _store_lock:
        tok = str(token or "").strip()
        aid = sanitize_account_id(uid)
        if _is_placeholder(tok) or _is_placeholder(aid):
            raise AccountStoreError("凭证无效：缺少有效的 model_token 或 model_user_id")

        preferred_device_id = str(device_id or "").strip()

        acc_dir = _resolve_accounts_dir(accounts_dir)
        reg = load_registry(acc_dir, auto_migrate=True)
        existing = next((a for a in reg["accounts"] if a["id"] == aid), None)
        if existing is None and len(reg["accounts"]) >= MAX_ACCOUNTS:
            raise AccountLimitError(
                "已达到最多 %d 个隔离账号上限，请先移除不再使用的账号" % MAX_ACCOUNTS
            )

        paths = account_paths(aid, acc_dir)
        os.makedirs(paths["dir"], exist_ok=True)

        cfg = _read_json_dict(paths["config"])
        if cfg is None:
            ex = _read_json_dict(example_path or os.path.join(BASE_DIR, "config.example.json")) or {}
            cfg = {}
            for k, v in ex.items():
                if k not in ("model_token", "model_user_id", "device_id"):
                    cfg[k] = copy.deepcopy(v)
        cfg["model_token"] = tok
        cfg["model_user_id"] = aid
        # 每个账号必须使用独立且持久化的 device_id，避免与其他账号共用指纹
        if not str(cfg.get("device_id") or "").strip():
            cfg["device_id"] = preferred_device_id or str(uuid.uuid4())
        if "random_delay_minutes" not in cfg:
            cfg["random_delay_minutes"] = 15
        _atomic_write_json(paths["config"], cfg)

        _ensure_account_watch_cfg(paths["watch_cfg"], watch_example_path)

        now = int(time.time())
        if existing is None:
            entry = {
                "id": aid,
                "uid_masked": mask_uid(aid),
                "label": _normalize_label(label),
                "signin_enabled": True,
                "watch_enabled": True,
                "created_at": now,
                "updated_at": now,
            }
            reg["accounts"].append(entry)
        else:
            existing["uid_masked"] = mask_uid(aid)
            if label is not None:
                existing["label"] = _normalize_label(label)
            existing["updated_at"] = now
            entry = existing

        if activate or not reg.get("active_account_id"):
            reg["active_account_id"] = aid
        if not reg.get("watch_reader_id"):
            reg["watch_reader_id"] = aid

        saved = save_registry(reg, acc_dir)
        saved_entry = next(a for a in saved["accounts"] if a["id"] == aid)
        return _sanitized_meta(saved_entry, saved["active_account_id"], saved["watch_reader_id"], acc_dir)


def switch_account(account_id, accounts_dir=None):
    """切换当前面板激活视图账号。"""
    with _store_lock:
        aid = sanitize_account_id(account_id)
        acc_dir = _resolve_accounts_dir(accounts_dir)
        reg = load_registry(acc_dir, auto_migrate=True)
        entry = next((a for a in reg["accounts"] if a["id"] == aid), None)
        if entry is None:
            raise AccountStoreError("目标账号不存在")
        reg["active_account_id"] = aid
        saved = save_registry(reg, acc_dir)
        saved_entry = next(a for a in saved["accounts"] if a["id"] == aid)
        return _sanitized_meta(saved_entry, saved["active_account_id"], saved["watch_reader_id"], acc_dir)


def update_account(
    account_id,
    label=None,
    signin_enabled=None,
    watch_enabled=None,
    set_watch_reader=False,
    accounts_dir=None,
):
    """更新指定账号的备注、自动签到/监控开关或主监控通道标记。"""
    with _store_lock:
        aid = sanitize_account_id(account_id)
        acc_dir = _resolve_accounts_dir(accounts_dir)
        reg = load_registry(acc_dir, auto_migrate=True)
        entry = next((a for a in reg["accounts"] if a["id"] == aid), None)
        if entry is None:
            raise AccountStoreError("目标账号不存在")

        if label is not None:
            entry["label"] = _normalize_label(label)
        if signin_enabled is not None:
            entry["signin_enabled"] = bool(signin_enabled)
        if watch_enabled is not None:
            entry["watch_enabled"] = bool(watch_enabled)
        if set_watch_reader:
            reg["watch_reader_id"] = aid
        entry["updated_at"] = int(time.time())

        saved = save_registry(reg, acc_dir)
        saved_entry = next(a for a in saved["accounts"] if a["id"] == aid)
        return _sanitized_meta(saved_entry, saved["active_account_id"], saved["watch_reader_id"], acc_dir)


def _clean_temp_login_profiles():
    removed_temp = 0
    temp_root = tempfile.gettempdir()
    try:
        for name in os.listdir(temp_root):
            if not name.startswith("creality_login_"):
                continue
            full = os.path.join(temp_root, name)
            if os.path.isdir(full):
                try:
                    shutil.rmtree(full, ignore_errors=True)
                    if not os.path.exists(full):
                        removed_temp += 1
                except Exception:
                    pass
    except Exception:
        pass
    return removed_temp


def remove_account(account_id, accounts_dir=None, clean_temp_profiles=True):
    """移除指定账号及其本地目录（凭证、监控配置、状态与日志）。"""
    with _store_lock:
        aid = sanitize_account_id(account_id)
        acc_dir = _resolve_accounts_dir(accounts_dir)
        reg = load_registry(acc_dir, auto_migrate=True)
        remaining = [a for a in reg["accounts"] if a["id"] != aid]
        if len(remaining) == len(reg["accounts"]):
            raise AccountStoreError("目标账号不存在")

        paths = account_paths(aid, acc_dir)
        if os.path.isdir(paths["dir"]):
            shutil.rmtree(paths["dir"], ignore_errors=True)

        reg["accounts"] = remaining
        if reg.get("active_account_id") == aid:
            reg["active_account_id"] = remaining[0]["id"] if remaining else ""
        if reg.get("watch_reader_id") == aid:
            watch_ids = [a["id"] for a in remaining if a.get("watch_enabled")]
            reg["watch_reader_id"] = watch_ids[0] if watch_ids else (remaining[0]["id"] if remaining else "")

        saved = save_registry(reg, acc_dir)

        removed_temp = 0
        if not remaining:
            for p in (channel_state_path(acc_dir), channel_log_path(acc_dir)):
                for cand in (p, p + ".tmp"):
                    if os.path.isfile(cand):
                        try:
                            os.remove(cand)
                        except Exception:
                            pass
            if clean_temp_profiles:
                removed_temp = _clean_temp_login_profiles()

        return {
            "removed_id": aid,
            "remaining_count": len(saved["accounts"]),
            "next_active_id": saved["active_account_id"],
            "removed_temp_profiles": removed_temp,
        }


def get_signin_accounts(accounts_dir=None, only_id=None, auto_migrate=True):
    """返回待签到的 (meta, cfg, paths) 列表。"""
    with _store_lock:
        acc_dir = _resolve_accounts_dir(accounts_dir)
        reg = load_registry(acc_dir, auto_migrate=auto_migrate)
        active_id = reg["active_account_id"]
        reader_id = reg["watch_reader_id"]
        target_id = sanitize_account_id(only_id) if only_id else None

        out = []
        for entry in reg["accounts"]:
            if target_id is not None:
                if entry["id"] != target_id:
                    continue
            elif not entry.get("signin_enabled", True):
                continue
            cfg = load_account_config(entry["id"], acc_dir)
            if not cfg:
                continue
            meta = _sanitized_meta(entry, active_id, reader_id, acc_dir)
            out.append((meta, cfg, account_paths(entry["id"], acc_dir)))
        return out


def get_watch_accounts(accounts_dir=None, auto_migrate=True):
    """返回 (reader_candidates, watch_entries)。

    reader_candidates: [(meta, cfg)]，主监控通道账号排在首位，其余有效账号作故障转移备份。
    watch_entries: [(meta, cfg, paths)]，所有开启参与监控且凭证有效的账号。
    """
    with _store_lock:
        acc_dir = _resolve_accounts_dir(accounts_dir)
        reg = load_registry(acc_dir, auto_migrate=auto_migrate)
        active_id = reg["active_account_id"]
        reader_id = reg["watch_reader_id"]

        loaded = []
        for entry in reg["accounts"]:
            cfg = load_account_config(entry["id"], acc_dir)
            if not cfg:
                continue
            meta = _sanitized_meta(entry, active_id, reader_id, acc_dir)
            loaded.append((meta, cfg, account_paths(entry["id"], acc_dir)))

        # 主通道候选顺序：首选 watch_reader_id，其次开启监控的账号，再次其他有效账号
        readers = sorted(
            [(m, c) for m, c, _ in loaded],
            key=lambda pair: (
                0 if pair[0]["id"] == reader_id else (1 if pair[0].get("watch_enabled") else 2),
            ),
        )
        watch_entries = [(m, c, p) for m, c, p in loaded if m.get("watch_enabled", True)]
        return readers, watch_entries
