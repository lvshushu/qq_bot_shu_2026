# -*- coding: utf-8 -*-
"""骰娘本地存储：JSON/JSONL、锁、损坏处理。"""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import threading

from core.dice.cards import now_iso
from core.dice.expr import DiceError


DEFAULT_SETTINGS = {
    "schema_version": 1,
    "master_qq": 0,
    "default_rule": "coc7",
    "default_die": 100,
    "limits": {
        "max_expr_len": 200,
        "max_dice_count": 100,
        "max_dice_sides": 1000,
        "max_coc_count": 5,
        "max_name_len": 32,
        "max_log_name_len": 32,
        "max_output_chars": 4000,
        "max_card_bytes": 65536,
        "max_attributes": 200,
        "max_cards_per_scope": 20,
        "cooldown_ms": 800,
    },
    "log": {
        "auto_delete_days": 0,
        "record_non_text": True,
        "max_entry_chars": 2000,
    },
}


class DiceStorage:
    def __init__(self, data_dir: str = "data/dice", logger=None):
        self.data_dir = Path(data_dir)
        self.logger = logger
        self._locks = {}
        self._locks_guard = threading.RLock()

    def _log(self, message, level="warning"):
        if self.logger:
            writer = getattr(self.logger, level, None)
            if writer:
                writer(message)

    def lock(self, key: str):
        with self._locks_guard:
            if key not in self._locks:
                self._locks[key] = threading.RLock()
            return self._locks[key]

    @contextmanager
    def locks(self, keys):
        ordered = sorted(set(keys))
        acquired = []
        try:
            for key in ordered:
                lock = self.lock(key)
                lock.acquire()
                acquired.append(lock)
            yield
        finally:
            for lock in reversed(acquired):
                lock.release()

    def _ensure_parent(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)

    def _backup_corrupt(self, path: Path):
        if not path.exists():
            return
        stamp = now_iso().replace(":", "").replace("+", "_")
        backup = path.with_name(path.name + ".corrupt." + stamp)
        try:
            os.replace(path, backup)
            self._log("骰娘数据损坏，已备份: %s -> %s" % (path, backup), "error")
        except OSError as exc:
            self._log("骰娘损坏备份失败: %s | %s" % (path, exc), "error")

    def _read_json(self, path: Path, default=None, repair: bool = False):
        if not path.exists():
            return default
        try:
            with path.open("r", encoding="utf-8") as handle:
                return json.load(handle)
        except (OSError, ValueError) as exc:
            if repair:
                self._backup_corrupt(path)
                return default
            raise DiceError("骰娘数据损坏，请稍后重试。") from exc

    def _write_json(self, path: Path, data):
        self._ensure_parent(path)
        temp = path.with_name("." + path.name + ".tmp")
        with temp.open("w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)

    def settings(self) -> dict:
        path = self.data_dir / "settings.json"
        with self.lock("global"):
            data = self._read_json(path, default=None, repair=True)
            if not isinstance(data, dict):
                data = json.loads(json.dumps(DEFAULT_SETTINGS))
                self._write_json(path, data)
                return data
            merged = json.loads(json.dumps(DEFAULT_SETTINGS))
            merged.update(data)
            limits = dict(DEFAULT_SETTINGS["limits"])
            limits.update(data.get("limits") or {})
            merged["limits"] = limits
            log_cfg = dict(DEFAULT_SETTINGS["log"])
            log_cfg.update(data.get("log") or {})
            merged["log"] = log_cfg
            return merged

    def master_qq(self) -> int:
        try:
            return int(self.settings().get("master_qq") or 0)
        except (TypeError, ValueError):
            return 0

    def group_path(self, group_id: int) -> Path:
        return self.data_dir / "groups" / ("%s.json" % int(group_id))

    def group_state(self, group_id: int) -> dict:
        path = self.group_path(group_id)
        with self.lock("group:%s" % int(group_id)):
            data = self._read_json(path, default=None, repair=True)
            if isinstance(data, dict):
                return data
            now = now_iso()
            state = {
                "schema_version": 1,
                "group_id": int(group_id),
                "enabled": False,
                "rule": "coc7",
                "default_die": 100,
                "house_rule": 0,
                "log_current": None,
                "created_at": now,
                "updated_at": now,
            }
            self._write_json(path, state)
            return state

    def save_group_state(self, state: dict):
        state["updated_at"] = now_iso()
        with self.lock("group:%s" % int(state["group_id"])):
            self._write_json(self.group_path(state["group_id"]), state)

    def _scope_dir(self, scope: str, owner_id: int, user_id: int) -> Path:
        if scope == "group":
            return self.data_dir / "cards" / "groups" / str(int(owner_id)) / str(int(user_id))
        return self.data_dir / "cards" / "private" / str(int(user_id))

    def _scope_lock(self, scope: str, owner_id: int, user_id: int) -> str:
        if scope == "group":
            return "group:%s" % int(owner_id)
        return "private:%s" % int(user_id)

    def index(self, scope: str, owner_id: int, user_id: int) -> dict:
        path = self._scope_dir(scope, owner_id, user_id) / "index.json"
        with self.lock(self._scope_lock(scope, owner_id, user_id)):
            data = self._read_json(path, default=None, repair=False)
            if isinstance(data, dict):
                return data
            return {
                "schema_version": 1,
                "scope": scope,
                "owner_id": int(owner_id),
                "user_id": int(user_id),
                "active_card_id": None,
                "cards": [],
                "updated_at": now_iso(),
            }

    def save_index(self, scope: str, owner_id: int, user_id: int, index: dict):
        path = self._scope_dir(scope, owner_id, user_id) / "index.json"
        index["updated_at"] = now_iso()
        with self.lock(self._scope_lock(scope, owner_id, user_id)):
            self._write_json(path, index)

    def card_path(self, scope: str, owner_id: int, user_id: int,
                  card_id: str) -> Path:
        return self._scope_dir(scope, owner_id, user_id) / ("%s.json" % card_id)

    def load_card(self, scope: str, owner_id: int, user_id: int,
                  card_id: str) -> dict:
        path = self.card_path(scope, owner_id, user_id, card_id)
        with self.lock(self._scope_lock(scope, owner_id, user_id)):
            if not path.exists():
                raise DiceError("角色卡数据损坏：卡文件不存在。")
            data = self._read_json(path, default=None, repair=False)
            if not isinstance(data, dict):
                raise DiceError("角色卡数据损坏。")
            return data

    def save_card(self, card: dict):
        scope = card["scope"]
        owner_id = int(card["owner_id"])
        user_id = int(card["user_id"])
        path = self.card_path(scope, owner_id, user_id, card["card_id"])
        with self.lock(self._scope_lock(scope, owner_id, user_id)):
            self._write_json(path, card)

    def delete_card(self, scope: str, owner_id: int, user_id: int, card_id: str):
        path = self.card_path(scope, owner_id, user_id, card_id)
        with self.lock(self._scope_lock(scope, owner_id, user_id)):
            try:
                if path.exists():
                    path.unlink()
            except OSError as exc:
                self._log("删除骰娘卡文件失败: %s | %s" % (path, exc), "error")

    def log_dir(self, group_id: int) -> Path:
        return self.data_dir / "logs" / str(int(group_id))

    def log_meta_path(self, group_id: int, log_id: str) -> Path:
        return self.log_dir(group_id) / ("%s.meta.json" % log_id)

    def log_file_path(self, group_id: int, log_id: str) -> Path:
        return self.log_dir(group_id) / ("%s.jsonl" % log_id)

    def load_log_meta(self, group_id: int, log_id: str) -> dict:
        path = self.log_meta_path(group_id, log_id)
        with self.lock("group:%s" % int(group_id)):
            data = self._read_json(path, default=None, repair=False)
            if not isinstance(data, dict):
                raise DiceError("日志数据损坏或日志不存在。")
            return data

    def save_log_meta(self, meta: dict):
        with self.lock("group:%s" % int(meta["group_id"])):
            self._write_json(
                self.log_meta_path(meta["group_id"], meta["log_id"]), meta)

    def append_log(self, group_id: int, log_id: str, entry: dict) -> dict:
        with self.lock("group:%s" % int(group_id)):
            meta = self.load_log_meta(group_id, log_id)
            path = self.log_file_path(group_id, log_id)
            self._ensure_parent(path)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            meta["entry_count"] = int(meta.get("entry_count") or 0) + 1
            meta["updated_at"] = now_iso()
            self._write_json(self.log_meta_path(group_id, log_id), meta)
            return meta
