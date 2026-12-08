# -*- coding: utf-8 -*-
"""Draw debug log: user input, deepseek output, produced images."""
import os
import json
import time
import threading

_LOG_LOCK = threading.Lock()
_LOG_DIR = "data/log"
_LOG_FILE = "draw.log"


def _resolve(b_s):
    root = getattr(b_s, "root_dir", None) or getattr(b_s, "base_dir", None)
    if not root:
        try:
            cfg = b_s.read_data("data/config.json") or {}
            root = cfg.get("root_dir")
        except Exception:
            root = None
    return root or os.getcwd()


def log_draw(b_s, record):
    """Append one JSON line. Never raises."""
    try:
        root = _resolve(b_s)
        d = os.path.join(root, _LOG_DIR)
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, _LOG_FILE)
        record = dict(record)
        record.setdefault("ts", time.strftime("%Y-%m-%d %H:%M:%S"))
        line = json.dumps(record, ensure_ascii=False)
        with _LOG_LOCK:
            with open(path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
    except Exception:
        pass
