# -*- coding: utf-8 -*-
"""说说功能的指令层：解析、校验、执行、回复。

集中放在独立模块，modules/private.py 只保留一行分发，避免它继续膨胀。
所有指令限 bot 自己的号私聊使用（由调用方做权限判断）。

设计要点
    * 改配置只允许 SCHEMA 里白名单内的键，逐个做类型与范围校验；
    * 写入前自动备份到 back_up/，原子替换，写完回读校验，任何一步失败就中止；
    * qzone.* 配置走 30 秒缓存，改完自动失效缓存，**无需重启**。
"""
import json
import os
import shutil
import threading
import time
from datetime import datetime

from services import group_archive, qzone_reporter
from services.qzone_service import (QzoneService, UGC_RIGHT_ALL, UGC_RIGHT_FRIEND,
                                    UGC_RIGHT_PARTIAL_INVISIBLE, UGC_RIGHT_PARTIAL_VISIBLE,
                                    UGC_RIGHT_PRIVATE, is_ok)

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(PROJECT_ROOT, "data", "config.json")
ALIAS_PATH = os.path.join(PROJECT_ROOT, "data", "group", "group_alias.json")
BACKUP_DIR = os.path.join(PROJECT_ROOT, "back_up")
PUBLISHED_FILE = os.path.join(PROJECT_ROOT, "data", "qzone", "published.json")

PREFIXES = ("素材群", "回执群", "可见", "归档", "说说")

VISIBILITY_CHOICES = {
    "所有人": UGC_RIGHT_ALL,
    "好友": UGC_RIGHT_FRIEND,
    "仅自己": UGC_RIGHT_PRIVATE,
    "部分可见": UGC_RIGHT_PARTIAL_VISIBLE,
    "部分不可见": UGC_RIGHT_PARTIAL_INVISIBLE,
}
VISIBILITY_DESC = {1: "所有人可见", 4: "好友可见", 16: "部分好友可见",
                   64: "仅自己可见", 128: "部分好友不可见"}

_pending_delete = {"tid": "", "ts": 0.0, "caption": ""}

# ---------- 可改配置白名单 ----------

SCHEMA = [
    {"key": "enable", "group": "开关", "label": "总开关", "type": "bool"},
    {"key": "mode", "group": "开关", "label": "发布模式", "type": "enum",
     "values": ("auto", "review"), "enum_desc": "auto=全自动 / review=半自动待审"},
    {"key": "dry_run", "group": "开关", "label": "试运行", "type": "bool",
     "enum_desc": "true=只出稿不发布"},
    {"key": "ugc_right", "group": "可见范围", "label": "可见范围", "type": "enum_int",
     "values": (1, 4, 16, 64, 128),
     "enum_desc": "1所有人 / 4好友 / 16部分可见 / 64仅自己 / 128部分不可见"},
    {"key": "target_uins", "group": "可见范围", "label": "权限名单", "type": "int_list",
     "enum_desc": "部分可见/部分不可见时生效的 QQ 号"},
    {"key": "post_times", "group": "时间", "label": "每日发布时间", "type": "time_list"},
    {"key": "source_groups", "group": "素材与回执", "label": "素材群", "type": "group_list"},
    {"key": "receipt_groups", "group": "素材与回执", "label": "回执群", "type": "group_list"},
    {"key": "want", "group": "选稿判据", "label": "要什么内容", "type": "text", "max_len": 200},
    {"key": "avoid", "group": "选稿判据", "label": "不要什么内容", "type": "text", "max_len": 200},
    {"key": "image_rule", "group": "选稿判据", "label": "图片判据", "type": "text", "max_len": 200},
    {"key": "signature", "group": "选稿判据", "label": "末尾署名", "type": "text", "max_len": 100},
    {"key": "max_images", "group": "产出", "label": "单条最多图片数", "type": "int",
     "min": 1, "max": 9},
    {"key": "text_pool_size", "group": "产出", "label": "送模型文字候选数", "type": "int",
     "min": 5, "max": 200},
    {"key": "image_pool_size", "group": "产出", "label": "送模型图片候选数", "type": "int",
     "min": 0, "max": 20},
    {"key": "max_picked_images", "group": "产出", "label": "单条最多挑几张图", "type": "int",
     "min": 0, "max": 9},
    {"key": "candidate_days", "group": "产出", "label": "候选来源天数", "type": "int",
     "min": 1, "max": 5, "enum_desc": ">1 时合并最近几天归档，避免跨零点素材作废"},
    {"key": "reasoning_effort", "group": "产出", "label": "推理强度", "type": "enum",
     "values": ("none", "minimal", "medium"), "enum_desc": "none 最省 token"},
    {"key": "allow_direct_post", "group": "产出", "label": "允许说说.直发", "type": "bool"},
    {"key": "daily_award.enable", "group": "每日签到", "label": "签到开关", "type": "bool"},
    {"key": "daily_award.count", "group": "每日签到", "label": "每次签到账号数", "type": "int",
     "min": 1, "max": 9},
    {"key": "daily_award.time", "group": "每日签到", "label": "签到时间", "type": "time"},
    {"key": "archive.image_keep_days", "group": "归档", "label": "图片保留天数", "type": "int",
     "min": 1, "max": 365},
]

DEFAULTS = {
    "enable": True, "mode": "auto", "dry_run": False, "ugc_right": 64, "target_uins": [],
    "post_times": ["21:30"], "source_groups": [], "receipt_groups": [],
    "want": "有趣图片、表情包、风景图、疯狂星期四文案、吐槽文案、抽象语录",
    "avoid": "日常分享、游戏分享、碎碎念、技术讨论、接话、提问",
    "image_rule": "附图是候选里的图片，按「好看、不刻意丑化、或配文有意思」挑",
    "signature": "——该说说由疯鼠机器人整合群聊天发布(功能测试中)",
    "max_images": 3, "text_pool_size": 40, "image_pool_size": 6,
    "max_picked_images": 1, "candidate_days": 2,
    "reasoning_effort": "none", "allow_direct_post": False,
    "daily_award.enable": True, "daily_award.count": 3, "daily_award.time": "08:05",
    "archive.image_keep_days": 31,
}

SCHEMA_BY_KEY = {item["key"]: item for item in SCHEMA}


# ---------- 基础工具 ----------

def _reply(base_service, text, images=None, summary=None):
    if base_service is None:
        return False
    try:
        admin = group_archive.bot_qq()
        if not admin:
            return False
        chain = base_service.message_chain_make(text)
        for path in (images or []):
            if path and os.path.exists(path):
                url = "file://" + os.path.abspath(path).replace("\\", "/")
                try:
                    chain = base_service.message_chain_add_image(chain, url, summary)
                except TypeError:
                    chain = base_service.message_chain_add_image(chain, url)
        base_service.sendmeassage_friend(admin, chain)
        return True
    except Exception:
        return False


def _run_async(target, *args):
    thread = threading.Thread(target=target, args=args, daemon=True, name="qzone-cmd")
    thread.start()
    return thread


def _load_config():
    with open(CONFIG_PATH, encoding="utf-8") as handle:
        return json.load(handle)


def _save_config(cfg):
    """备份 -> 原子写 -> 回读校验。任何一步失败抛异常，调用方负责提示。"""
    os.makedirs(BACKUP_DIR, exist_ok=True)
    # 带毫秒，避免同一秒内多次修改互相覆盖备份
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
    shutil.copy2(CONFIG_PATH, os.path.join(BACKUP_DIR, "config_{}.json.bak".format(stamp)))
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(cfg, handle, ensure_ascii=False, indent=2)
    os.replace(tmp, CONFIG_PATH)
    with open(CONFIG_PATH, encoding="utf-8") as handle:
        json.load(handle)
    group_archive.invalidate_config_cache()


# 白名单里的键都是「data/config.json 的 qzone 段」相对路径，读写统一加前缀
_QZONE_BASE = ("qzone",)


def _get(cfg, dotted, default=None):
    node = cfg
    for part in _QZONE_BASE + tuple(dotted.split(".")):
        if not isinstance(node, dict) or part not in node:
            return DEFAULTS.get(dotted, default)
        node = node[part]
    return node


def _set(cfg, dotted, value):
    parts = _QZONE_BASE + tuple(dotted.split("."))
    node = cfg
    for part in parts[:-1]:
        if not isinstance(node.get(part), dict):
            node[part] = {}
        node = node[part]
    node[parts[-1]] = value


def _group_aliases():
    try:
        with open(ALIAS_PATH, encoding="utf-8") as handle:
            return json.load(handle) or {}
    except Exception:
        return {}


def _parse_value(item, text):
    """按 schema 把用户输入解析成真正的值；不合法时抛 ValueError。"""
    kind = item["type"]
    raw = (text or "").strip()
    if kind == "bool":
        lowered = raw.lower()
        if lowered in ("开", "开启", "true", "1", "是", "on", "yes"):
            return True
        if lowered in ("关", "关闭", "false", "0", "否", "off", "no"):
            return False
        raise ValueError("只能是 开/关")
    if kind == "int":
        try:
            value = int(raw)
        except ValueError:
            raise ValueError("必须是整数")
        if not (item.get("min", 0) <= value <= item.get("max", 10 ** 9)):
            raise ValueError("取值需在 {}~{} 之间".format(item.get("min"), item.get("max")))
        return value
    if kind == "enum":
        if raw not in item["values"]:
            raise ValueError("只能是 {}".format(" / ".join(item["values"])))
        return raw
    if kind == "enum_int":
        try:
            value = int(raw)
        except ValueError:
            raise ValueError("必须是数字，可选 {}".format(" / ".join(map(str, item["values"]))))
        if value not in item["values"]:
            raise ValueError("可选值：{}".format(" / ".join(map(str, item["values"]))))
        return value
    if kind in ("int_list", "group_list"):
        tokens = [t.strip() for t in raw.replace("，", ",").replace("、", ",").split(",") if t.strip()]
        if not tokens:
            return []
        aliases = _group_aliases() if kind == "group_list" else {}
        out = []
        for token in tokens:
            token = token.lstrip("@")
            if token.lstrip("-").isdigit():
                value = int(token)
            elif token in aliases:
                value = int(aliases[token])
            else:
                raise ValueError("无法识别（既不是数字也不是群别名）：{}".format(token))
            if value not in out:
                out.append(value)
        return out
    if kind == "time":
        _parse_hhmm(raw)
        return raw
    if kind == "time_list":
        tokens = [t.strip() for t in raw.replace("，", ",").split(",") if t.strip()]
        if not tokens:
            raise ValueError("至少给一个时间，例如 21:30")
        for token in tokens:
            _parse_hhmm(token)
        return tokens
    if kind == "text":
        if not raw:
            raise ValueError("不能为空")
        if len(raw) > item.get("max_len", 200):
            raise ValueError("最长 {} 字".format(item.get("max_len", 200)))
        return raw
    raise ValueError("未知类型")


def _parse_hhmm(text):
    try:
        hour, minute = str(text).split(":")
        hour, minute = int(hour), int(minute)
    except (ValueError, AttributeError):
        raise ValueError("时间格式应为 HH:MM，例如 21:30")
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError("时间超出范围：{}".format(text))
    return hour, minute


def _fmt(value):
    if isinstance(value, bool):
        return "开" if value else "关"
    if isinstance(value, list):
        return "、".join(str(v) for v in value) if value else "（空）"
    return str(value)


# ---------- 各指令组 ----------

def _config_group(args, base_service):
    """说说.配置 [...]"""
    cfg = _load_config()
    if not args:
        lines = ["【说说配置】（改完 30 秒内生效，无需重启）"]
        group = None
        for item in SCHEMA:
            if item["group"] != group:
                group = item["group"]
                lines.append("")
                lines.append("〔{}〕".format(group))
            value = _get(cfg, item["key"])
            line = "  {} = {}   {}".format(item["key"], _fmt(value), item["label"])
            if item.get("enum_desc"):
                line += "（{}）".format(item["enum_desc"])
            lines.append(line)
        lines.append("")
        lines.append("改法：说说.配置.<键>=<值>　例：说说.配置.ugc_right=1")
        _reply(base_service, "\n".join(lines))
        return True

    sub = args[0]
    if sub == "检查":
        try:
            _load_config()
            _reply(base_service, "配置检查通过：JSON 合法。")
        except Exception as exc:
            _reply(base_service, "配置有问题：{}".format(exc))
        return True
    if sub == "备份":
        os.makedirs(BACKUP_DIR, exist_ok=True)
        name = "config_manual_{}.json.bak".format(datetime.now().strftime("%Y%m%d_%H%M%S"))
        shutil.copy2(CONFIG_PATH, os.path.join(BACKUP_DIR, name))
        _reply(base_service, "已备份到 back_up/{}".format(name))
        return True

    # 键可能带点（daily_award.enable=true），所以把剩余部分重新拼起来
    spec = ".".join(args)
    key, sep, value_text = spec.partition("=")
    key = key.strip()
    item = SCHEMA_BY_KEY.get(key)
    if not item:
        near = [k for k in SCHEMA_BY_KEY if key in k]
        tip = "；你是不是想找：{}".format(" / ".join(near)) if near else ""
        _reply(base_service, "「{}」不在可改清单里{}。发「说说.配置」看全部可改项。".format(key, tip))
        return True

    if not sep:
        _reply(base_service, "{} = {}   {}{}".format(
            key, _fmt(_get(cfg, key)), item["label"],
            "（{}）".format(item["enum_desc"]) if item.get("enum_desc") else ""))
        return True

    if value_text.strip() in ("默认", "default"):
        new_value = DEFAULTS.get(key)
    else:
        try:
            new_value = _parse_value(item, value_text)
        except ValueError as exc:
            _reply(base_service, "取值不合法：{}。{}".format(exc, item["label"]))
            return True

    old_value = _get(cfg, key)
    _set(cfg, key, new_value)
    try:
        _save_config(cfg)
    except Exception as exc:
        _reply(base_service, "写入失败，已保持原样：{}".format(exc))
        return True
    _reply(base_service, "{}：{} → {}　（30 秒内生效，无需重启）".format(
        key, _fmt(old_value), _fmt(new_value)))
    return True


def _qzone(args, base_service):
    """说说.*"""
    if not args:
        return False
    sub = args[0]
    cfg = qzone_reporter.load_config()

    if sub == "状态":
        _reply(base_service, qzone_reporter.status_text())
        return True
    if sub == "菜单":
        _send_menu(base_service)
        return True
    if sub == "配置":
        return _config_group(args[1:], base_service)
    if sub == "记录":
        limit = 5
        if len(args) > 1 and args[1].isdigit():
            limit = max(1, min(20, int(args[1])))
        _reply(base_service, _published_text(limit))
        return True
    if sub in ("开", "关"):
        return _config_group(["enable={}".format("true" if sub == "开" else "false")], base_service)
    if sub == "全自动":
        return _config_group(["mode=auto"], base_service)
    if sub == "半自动":
        return _config_group(["mode=review"], base_service)
    if sub == "试运行":
        value = "true" if len(args) > 1 and args[1] in ("开", "true", "开启") else "false"
        return _config_group(["dry_run={}".format(value)], base_service)
    if sub == "时间":
        if len(args) < 2:
            _reply(base_service, "用法：说说.时间.21:30 或 说说.时间.12:30,21:30")
            return True
        return _config_group(["post_times={}".format(".".join(args[1:]))], base_service)
    if sub == "预览":
        _reply(base_service, "开始选稿，稍等…")
        _run_async(_do_preview, base_service)
        return True
    if sub == "立即发":
        _reply(base_service, "开始选稿并直接发表，稍等…")
        _run_async(_do_publish_now, base_service)
        return True
    if sub == "发布":
        _run_async(_do_publish_pending, base_service)
        return True
    if sub == "丢弃":
        try:
            if os.path.exists(qzone_reporter.PENDING_FILE):
                os.remove(qzone_reporter.PENDING_FILE)
            _reply(base_service, "已丢弃待审稿件。")
        except Exception as exc:
            _reply(base_service, "丢弃失败：{}".format(exc))
        return True
    if sub == "撤回":
        return _recall(args[1:], base_service)
    if sub == "改可见":
        return _change_visibility(args[1:], base_service)
    if sub == "直发":
        return _direct_post(".".join(args[1:]), base_service)
    return False


def _groups(args, key, base_service):
    """素材群.* / 回执群.*"""
    if not args:
        return False
    action = args[0]
    cfg = _load_config()
    current = _get(cfg, key) or []
    if action == "列表":
        aliases = {str(v): k for k, v in _group_aliases().items()}
        lines = ["{}（{} 个）：".format("素材群" if key == "source_groups" else "回执群",
                                    len(current))]
        for gid in current:
            lines.append("  {} {}".format(gid, aliases.get(str(gid), "")))
        if not current:
            lines.append("  （空）")
        _reply(base_service, "\n".join(lines))
        return True
    if action == "清空":
        return _set_list(key, [], base_service)
    if len(args) >= 2 and action in ("添加", "删除"):
        token = args[1].strip()
        item = {"type": "group_list"}
        try:
            gid = _parse_value(item, token)[0]
        except (ValueError, IndexError) as exc:
            _reply(base_service, "无法识别群号或群别名：{}（{}）".format(token, exc))
            return True
        values = list(current)
        if action == "添加":
            if gid not in values:
                values.append(gid)
        else:
            values = [v for v in values if v != gid]
        return _set_list(key, values, base_service)
    return False


def _set_list(key, values, base_service):
    cfg = _load_config()
    _set(cfg, key, values)
    try:
        _save_config(cfg)
    except Exception as exc:
        _reply(base_service, "写入失败：{}".format(exc))
        return True
    _reply(base_service, "{} 已更新为：{}".format(key, _fmt(values)))
    return True


def _visibility(args, base_service):
    """可见.* —— 友好版，等价于改 ugc_right"""
    if not args:
        cfg = _load_config()
        right = _get(cfg, "ugc_right")
        uins = _get(cfg, "target_uins") or []
        _reply(base_service, "当前可见范围：{}（ugc_right={}）\n名单：{}".format(
            VISIBILITY_DESC.get(right, "未知"), right, _fmt(uins)))
        return True
    name = args[0]
    if name not in VISIBILITY_CHOICES:
        _reply(base_service, "档位可选：{}".format(" / ".join(VISIBILITY_CHOICES)))
        return True
    right = VISIBILITY_CHOICES[name]
    cfg = _load_config()
    _set(cfg, "ugc_right", right)
    if name in ("部分可见", "部分不可见") and len(args) > 1:
        try:
            _set(cfg, "target_uins", _parse_value({"type": "int_list"}, ".".join(args[1:])))
        except ValueError as exc:
            _reply(base_service, "名单不合法：{}".format(exc))
            return True
    try:
        _save_config(cfg)
    except Exception as exc:
        _reply(base_service, "写入失败：{}".format(exc))
        return True
    _reply(base_service, "可见范围已设为：{}（ugc_right={}）".format(name, right))
    return True


def _archive(args, base_service):
    """归档.*"""
    if not args:
        return False
    action = args[0]
    if action in ("统计", "状态"):
        _reply(base_service, qzone_reporter.status_text())
        return True
    if action == "补图":
        _reply(base_service, "开始补齐归档里缺失的图片，完成后会再通知你…")
        _run_async(_do_fetch_images, base_service)
        return True
    if action == "补转发":
        _reply(base_service, "开始补齐归档里合并转发的内容，完成后会再通知你…")
        _run_async(_do_fetch_forwards, base_service)
        return True
    if action == "清图":
        days = int(args[1]) if len(args) > 1 and args[1].isdigit() else 31
        removed = group_archive.cleanup_images(keep_days=days)
        _reply(base_service, "已清理 {} 个日期目录的图片副本（保留 {} 天）。".format(removed, days))
        return True
    return False


# ---------- 异步任务 ----------

def _do_preview(base_service):
    try:
        qzone_reporter.preview(base_service)
    except Exception as exc:
        _reply(base_service, "预览失败：{}".format(exc))


def _do_publish_now(base_service):
    try:
        result = qzone_reporter.run_once("manual", base_service=base_service, force=True)
        if not result.get("ok"):
            _reply(base_service, "未发布：{}".format(result.get("error") or result.get("reason")))
    except Exception as exc:
        _reply(base_service, "发布失败：{}".format(exc))


def _do_publish_pending(base_service):
    try:
        result = qzone_reporter.publish_pending(base_service)
        if not result.get("ok"):
            _reply(base_service, "发布失败：{}".format(result.get("error")))
    except Exception as exc:
        _reply(base_service, "发布失败：{}".format(exc))


def _do_fetch_images(base_service):
    try:
        stats = group_archive.download_missing_images(days=2, workers=6)
        _reply(base_service, "补图完成：待处理 {} 张，成功 {} 张，失败 {} 张。".format(
            stats["total"], stats["ok"], stats["failed"]))
    except Exception as exc:
        _reply(base_service, "补图失败：{}".format(exc))


def _do_fetch_forwards(base_service):
    try:
        cfg = qzone_reporter.load_config()
        days = int(cfg.get("candidate_days") or 2)
        stats = group_archive.fetch_pending_forwards(days=days)
        _reply(base_service, "补转发完成：待处理 {} 条，成功 {} 条，失败 {} 条。".format(
            stats["total"], stats["ok"], stats["failed"]))
    except Exception as exc:
        _reply(base_service, "补转发失败：{}".format(exc))


# ---------- 撤回 / 改可见 / 直发 ----------

def _published_records():
    try:
        with open(PUBLISHED_FILE, encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _published_text(limit):
    records = _published_records()[-limit:]
    if not records:
        return "还没有发布记录。"
    lines = ["【最近 {} 条已发布】".format(len(records))]
    for item in records:
        lines.append("")
        lines.append("{} {}".format(item.get("date"), item.get("slot")))
        lines.append("  tid: {}".format(item.get("tid") or "（未知）"))
        lines.append("  文案: {}".format(str(item.get("caption") or "")[:60]))
    return "\n".join(lines)


def _recall(args, base_service):
    """说说.撤回.最新 / 说说.撤回.<tid> / 说说.撤回.确认"""
    if not args:
        _reply(base_service, "用法：说说.撤回.最新 或 说说.撤回.<tid>")
        return True
    if args[0] == "确认":
        if not _pending_delete["tid"] or time.time() - _pending_delete["ts"] > 120:
            _reply(base_service, "没有待确认的撤回（或已超时），请重新发起。")
            return True
        tid = _pending_delete["tid"]
        _pending_delete.update({"tid": "", "ts": 0.0, "caption": ""})
        _run_async(_do_delete, base_service, tid)
        return True

    if args[0] == "最新":
        records = _published_records()
        if not records:
            _reply(base_service, "没有已发布的说说。")
            return True
        target = records[-1]
        tid = str(target.get("tid") or "")
    else:
        tid = args[0]
        target = {}
    if not tid:
        _reply(base_service, "这条记录没有 tid，无法撤回（可试 说说.撤回.<tid>）。")
        return True
    _pending_delete.update({"tid": tid, "ts": time.time(),
                            "caption": str(target.get("caption") or "")})
    _reply(base_service, "即将撤回这条说说（删除后不可恢复）：\n{}\n\ntid: {}\n\n确认请回复：说说.撤回.确认".format(
        str(target.get("caption") or "")[:80] or "（按 tid 撤回）", tid))
    return True


def _do_delete(base_service, tid):
    try:
        body = QzoneService().delete_msg(tid)
        if is_ok(body):
            _reply(base_service, "已撤回 tid={}".format(tid))
            _mark_deleted(tid)
        else:
            _reply(base_service, "撤回失败：retcode={} {}".format(
                body.get("retcode"), body.get("message")))
    except Exception as exc:
        _reply(base_service, "撤回失败：{}".format(exc))


def _mark_deleted(tid):
    records = _published_records()
    changed = False
    for item in records:
        if str(item.get("tid")) == str(tid):
            item["deleted_at"] = datetime.now().isoformat(timespec="seconds")
            changed = True
    if changed:
        try:
            with open(PUBLISHED_FILE, "w", encoding="utf-8") as handle:
                json.dump(records, handle, ensure_ascii=False, indent=2)
        except OSError:
            pass


def _change_visibility(args, base_service):
    """说说.改可见.<最新|tid>.<档位>"""
    if len(args) < 2:
        _reply(base_service, "用法：说说.改可见.最新.好友　或　说说.改可见.<tid>.所有人")
        return True
    target, level = args[0], args[1]
    if level not in VISIBILITY_CHOICES:
        _reply(base_service, "档位可选：{}".format(" / ".join(VISIBILITY_CHOICES)))
        return True
    if target == "最新":
        records = _published_records()
        if not records:
            _reply(base_service, "没有已发布的说说。")
            return True
        tid = str(records[-1].get("tid") or "")
    else:
        tid = target
    if not tid:
        _reply(base_service, "没有可用的 tid。")
        return True
    cfg = _load_config()
    uins = _get(cfg, "target_uins") or []
    _run_async(_do_set_right, base_service, tid, VISIBILITY_CHOICES[level], uins)
    return True


def _do_set_right(base_service, tid, right, uins):
    try:
        body = QzoneService().set_msg_right(tid, right, target_uins=uins or None)
        if is_ok(body):
            _reply(base_service, "已把 tid={} 改成「{}」（ugc_right={}）".format(
                tid, VISIBILITY_DESC.get(right, right), right))
        else:
            _reply(base_service, "改可见失败：retcode={} {}".format(
                body.get("retcode"), body.get("message")))
    except Exception as exc:
        _reply(base_service, "改可见失败：{}".format(exc))


def _direct_post(content, base_service):
    cfg = qzone_reporter.load_config()
    if not cfg.get("allow_direct_post"):
        _reply(base_service, "直发未开启。先执行：说说.配置.allow_direct_post=开")
        return True
    if not content.strip():
        _reply(base_service, "用法：说说.直发.<要发布的文字>")
        return True
    _run_async(_do_direct_post, content, base_service)
    return True


def _do_direct_post(content, base_service):
    try:
        cfg = qzone_reporter.load_config()
        draft = {"caption": content.strip(), "images": [], "score": 0, "reason": "手动直发"}
        result = qzone_reporter.publish(
            datetime.now().strftime("%Y-%m-%d"), "manual",
            draft, cfg, dry_run=bool(cfg.get("dry_run")))
        _reply(base_service, "直发{}：{}".format("成功" if result.get("ok") else "失败",
                                            result.get("tid") or result.get("error")))
    except Exception as exc:
        _reply(base_service, "直发失败：{}".format(exc))


def _send_menu(base_service):
    try:
        from services.menu_render import render_menu
        from services.menu_summary import random_summary
        img_path = render_menu(command_menu(), output_dir="data/output/menu/qzone")
        _reply(base_service, "说说管理指令菜单：", images=[img_path],
               summary=random_summary())
        return True
    except Exception:
        pass
    lines = ["【说说管理指令】"]
    for section, items in COMMAND_HELP:
        lines.append("")
        lines.append("〔{}〕".format(section))
        for cmd, desc in items:
            lines.append("  {}  {}".format(cmd, desc))
    _reply(base_service, "\n".join(lines))
    return True


# ---------- 指令清单（菜单由它生成，避免菜单里有没实现的指令） ----------

COMMAND_HELP = [
    ("查看", [
        ("说说.状态", "开关/素材群/归档/下次发布"),
        ("说说.记录 [N]", "最近 N 条已发布"),
        ("说说.配置", "查看全部可改配置"),
        ("说说.菜单", "显示这张菜单"),
    ]),
    ("开关", [
        ("说说.开 / 说说.关", "总开关"),
        ("说说.全自动 / 说说.半自动", "发布模式"),
        ("说说.试运行.开 / .关", "只出稿不发布"),
        ("说说.时间.21:30", "改发布时间，可逗号分隔"),
    ]),
    ("可见范围", [
        ("可见", "查看当前可见设置"),
        ("可见.所有人 / .好友 / .仅自己", "一键切换"),
        ("可见.部分可见.<QQ,QQ>", "白名单可见"),
        ("可见.部分不可见.<QQ,QQ>", "黑名单不可见"),
        ("说说.改可见.最新.好友", "改已发布那条的可见范围"),
    ]),
    ("发布", [
        ("说说.预览", "选稿并发给你看（不发空间）"),
        ("说说.立即发", "立刻选稿并发表"),
        ("说说.发布 / 说说.丢弃", "半自动模式确认或丢弃"),
        ("说说.撤回.最新", "删除已发布的说说"),
    ]),
    ("素材与回执", [
        ("素材群.列表 / .添加.X / .删除.X", "管理素材群"),
        ("回执群.列表 / .添加.X / .删除.X", "管理回执群"),
    ]),
    ("归档", [
        ("归档.补图", "补齐缺失的本地图片"),
        ("归档.补转发", "读取合并转发里的文案"),
        ("归档.清图 [天数]", "清理旧图片副本"),
    ]),
    ("配置", [
        ("说说.配置.<键>=<值>", "改任意白名单配置"),
        ("说说.配置.<键>=默认", "恢复默认值"),
        ("说说.配置.检查 / .备份", "校验 / 手动备份"),
    ]),
]


def command_menu():
    return {"title": "说说管理指令",
            "sections": [{"section": name,
                          "items": [{"cmd": cmd, "desc": desc} for cmd, desc in items]}
                         for name, items in COMMAND_HELP]}


# ---------- 入口 ----------

def handle(parts, base_service, logger=None):
    """返回 True 表示这条指令已处理（调用方随后 return）。"""
    if not parts:
        return False
    head = parts[0]
    if head not in PREFIXES:
        return False
    args = [p.strip() for p in parts[1:]]
    try:
        if head == "素材群":
            return _groups(args, "source_groups", base_service)
        if head == "回执群":
            return _groups(args, "receipt_groups", base_service)
        if head == "可见":
            return _visibility(args, base_service)
        if head == "归档":
            return _archive(args, base_service)
        return _qzone(args, base_service)
    except Exception as exc:
        _reply(base_service, "指令执行失败：{}".format(exc))
        if logger is not None:
            logger.exception("说说指令失败 | {}".format(".".join(parts)), exc)
        return True
