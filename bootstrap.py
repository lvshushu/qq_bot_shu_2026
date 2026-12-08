# -*- coding: utf-8 -*-
"""首次运行引导：配置文件、SnowLuma 协议端、缺失信息提示。

设计约束：
- 只依赖标准库，保证在装依赖之前也能运行；
- 所有“缺东西”的情况只提示，不终止机器人；
- 真实凭据永远只写本机 data/，不进入版本库。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser
import zipfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
LOG_DIR = DATA_DIR / "log"
CONFIG_PATH = DATA_DIR / "config.json"
CONFIG_EXAMPLE = DATA_DIR / "config.example.json"
GROUP_DIR = DATA_DIR / "group"
GROUP_CONFIG = GROUP_DIR / "config.json"
GROUP_EXAMPLE = GROUP_DIR / "config.example.json"
ALIAS_CONFIG = GROUP_DIR / "group_alias.json"
ALIAS_EXAMPLE = GROUP_DIR / "group_alias.example.json"
SNOWLUMA_DIR = ROOT / "snowluma"
VENDOR_DIR = ROOT / "vendor"
VENV_DIR = ROOT / ".venv"
VENV_PY = VENV_DIR / "Scripts" / "python.exe"
REQUIREMENTS = ROOT / "requirements.txt"

SNOWLUMA_WEBUI_PORT = 5099
ONEBOT_HTTP_PORT = 3000
ONEBOT_WS_PORT = 3001
PIP_MIRROR = "https://pypi.tuna.tsinghua.edu.cn/simple"

ONEBOT_GLOBAL_CONFIG = {
    "mode": "overlay",
    "networks": {
        "httpServers": [{
            "name": "http-default",
            "accessToken": "",
            "messageFormat": "array",
            "reportSelfMessage": False,
            "host": "127.0.0.1",
            "port": ONEBOT_HTTP_PORT,
            "path": "/",
            "enableWebSocket": False,
        }],
        "httpClients": [],
        "wsServers": [{
            "name": "ws-default",
            "accessToken": "",
            "messageFormat": "array",
            "reportSelfMessage": False,
            "host": "127.0.0.1",
            "port": ONEBOT_WS_PORT,
            "path": "/",
            "role": "Universal",
        }],
        "wsClients": [],
    },
    "statusCommand": {"enabled": True, "swallow": False,
                      "cooldownSeconds": 5, "trigger": "#sl"},
    "historySync": {"enabled": False},
    "notifications": {"channelIds": []},
}

SNOWLUMA_RUNTIME_CONFIG = {
    "webuiPort": SNOWLUMA_WEBUI_PORT,
    "webuiHost": "127.0.0.1",
    "webuiTls": {"enabled": False},
    "hookAutoLoad": False,
}

_SNOWLUMA_ZIP_PATTERNS = (
    "vendor/*snowluma*.zip",
    "vendor/*.zip",
    "snowluma*.zip",
)


def log(message=""):
    print(message, flush=True)


def _say(tag, message):
    log("[%s] %s" % (tag, message))


def _read_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _write_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _backup_broken(path):
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup = path.with_name(path.name + ".broken_" + stamp)
    shutil.copy2(path, backup)
    return backup


def _display(path):
    try:
        return str(path.relative_to(ROOT)).replace("\\", "/")
    except ValueError:
        return str(path)


def _port_open(host, port, timeout=0.4):
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


# ---------------------------------------------------------------------------
# 配置文件
# ---------------------------------------------------------------------------
def _repair_config(data):
    """修正顶层字段类型；只改类型，不改用户填的值。返回是否有改动。"""
    changed = False
    if not isinstance(data.get("logging"), dict):
        data["logging"] = {"max_lines": 20000, "backup_count": 5,
                           "log_dir": "data/log", "default_level": "ERROR"}
        changed = True
    for key in ("network", "runtime", "draw", "gpu", "qzone", "wod",
                "rvc", "xiangbao"):
        if key in data and not isinstance(data[key], dict):
            data.pop(key)
            changed = True
    try:
        int(data.get("bot_qq") or 0)
    except (TypeError, ValueError):
        data["bot_qq"] = 0
        changed = True
    return changed


def _repair_group_config(data):
    """修正群配置结构：功能必须是 dict[str, list]，打卡群必须是 dict。"""
    changed = False
    funcs = data.get("功能")
    if not isinstance(funcs, dict):
        data["功能"] = {}
        changed = True
    else:
        for name, groups in list(funcs.items()):
            if not isinstance(groups, list):
                funcs[name] = []
                changed = True
    if not isinstance(data.get("打卡群"), dict):
        data["打卡群"] = {}
        changed = True
    like_cfg = data.get("like_config")
    if like_cfg is not None and not isinstance(like_cfg, dict):
        data.pop("like_config", None)
        changed = True
    elif isinstance(like_cfg, dict) and not isinstance(
            like_cfg.get("records"), dict):
        like_cfg["records"] = {}
        changed = True
    if "菜单" in data and not isinstance(data["菜单"], dict):
        data.pop("菜单", None)
        changed = True
    return changed


def _load_or_recreate(path, example, fallback, fix=None, repair=None):
    """返回 (数据, 提示列表)。缺失或损坏时自动生成，绝不抛给调用方。"""
    notes = []
    if path.exists():
        try:
            data = _read_json(path)
            if isinstance(data, dict):
                if repair and repair(data):
                    _write_json(path, data)
                    notes.append("%s 存在字段类型错误，已自动修正（未改动有效值）。"
                                 % _display(path))
                return data, notes
            raise ValueError("根节点不是 JSON 对象")
        except Exception as exc:
            backup = _backup_broken(path)
            notes.append("%s 无法解析（%s），已备份到 %s，将重新生成。"
                         % (_display(path), exc, backup.name))
    elif not example.exists() and fallback is None:
        notes.append("缺少模板 %s，无法生成 %s。"
                     % (_display(example), _display(path)))
        return {}, notes

    if fallback is not None:
        data = fallback
    else:
        try:
            data = _read_json(example)
        except Exception as exc:
            notes.append("模板 %s 读取失败（%s）。" % (example.name, exc))
            return {}, notes
    if fix:
        fix(data)
    _write_json(path, data)
    notes.append("已根据模板生成 %s。" % _display(path))
    return data, notes


def _fix_group_config(data):
    funcs = data.get("功能")
    if isinstance(funcs, dict):
        for name in list(funcs):
            funcs[name] = []
    data["打卡群"] = {}
    like_cfg = data.get("like_config")
    if isinstance(like_cfg, dict):
        like_cfg["records"] = {}
    menu = data.get("菜单")
    if isinstance(menu, dict):
        menu.pop("extra_sections", None)


def ensure_data_files():
    """确保 data 下必需的配置文件存在，返回提示列表。"""
    notes = []
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "output").mkdir(parents=True, exist_ok=True)
    GROUP_DIR.mkdir(parents=True, exist_ok=True)

    _, cfg_notes = _load_or_recreate(
        CONFIG_PATH, CONFIG_EXAMPLE, None, repair=_repair_config)
    notes.extend(cfg_notes)

    _, group_notes = _load_or_recreate(
        GROUP_CONFIG, GROUP_EXAMPLE, fallback=None,
        fix=_fix_group_config, repair=_repair_group_config)
    notes.extend(group_notes)

    if ALIAS_CONFIG.exists():
        try:
            if not isinstance(_read_json(ALIAS_CONFIG), dict):
                raise ValueError("根节点不是 JSON 对象")
        except Exception as exc:
            backup = _backup_broken(ALIAS_CONFIG)
            _write_json(ALIAS_CONFIG, {})
            notes.append("群代号文件损坏（%s），已备份到 %s 并重置为空。"
                         % (exc, backup.name))
    else:
        _write_json(ALIAS_CONFIG, {})
        notes.append("已生成空的群代号文件 data/group/group_alias.json。")
    return notes


# ---------------------------------------------------------------------------
# SnowLuma
# ---------------------------------------------------------------------------
def find_snowluma_zip():
    for pattern in _SNOWLUMA_ZIP_PATTERNS:
        matches = sorted(ROOT.glob(pattern), key=lambda p: p.stat().st_size,
                         reverse=True)
        for path in matches:
            if path.is_file() and zipfile.is_zipfile(path):
                return path
    return None


def _safe_extract(zip_path, dest):
    dest = Path(dest).resolve()
    with zipfile.ZipFile(zip_path) as zf:
        for member in zf.infolist():
            target = (dest / member.filename).resolve()
            if dest not in target.parents and target != dest:
                raise RuntimeError("压缩包包含非法路径：%s" % member.filename)
        zf.extractall(dest)


def _find_runtime_root(extract_dir):
    direct = extract_dir / "snowluma"
    if (direct / "index.mjs").exists():
        return direct
    for path in extract_dir.rglob("index.mjs"):
        return path.parent
    return None


def _seed_snowluma_config():
    cfg_dir = SNOWLUMA_DIR / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    onebot = cfg_dir / "onebot.json"
    if not onebot.exists():
        _write_json(onebot, ONEBOT_GLOBAL_CONFIG)
        _say("协议端", "已写入 OneBot 配置：HTTP 127.0.0.1:%d，WS 127.0.0.1:%d。"
             % (ONEBOT_HTTP_PORT, ONEBOT_WS_PORT))
    runtime = cfg_dir / "runtime.json"
    if not runtime.exists():
        _write_json(runtime, SNOWLUMA_RUNTIME_CONFIG)


def ensure_snowluma():
    """SnowLuma 目录不存在时从内置压缩包自动安装。返回是否可用。"""
    if (SNOWLUMA_DIR / "index.mjs").exists():
        _seed_snowluma_config()
        return True

    zip_path = find_snowluma_zip()
    if not zip_path:
        _say("协议端", "未找到 SnowLuma 安装包（vendor/*.zip）。")
        _say("协议端", "请把 SnowLuma 压缩包放进 vendor/ 目录后重新启动；"
                       "机器人会继续运行并等待协议端。")
        return False

    _say("协议端", "首次运行：正在安装 SnowLuma（%s）..." % zip_path.name)
    tmp_dir = ROOT / "_snowluma_extract_tmp"
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir)
    try:
        tmp_dir.mkdir(parents=True)
        _safe_extract(zip_path, tmp_dir)
        runtime_root = _find_runtime_root(tmp_dir)
        if not runtime_root:
            raise RuntimeError("压缩包里没有找到 index.mjs")
        if SNOWLUMA_DIR.exists():
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            backup = ROOT / ("snowluma.incomplete_" + stamp)
            shutil.move(str(SNOWLUMA_DIR), str(backup))
            _say("协议端", "发现不完整的 snowluma 目录，已备份到 %s。" % backup.name)
        shutil.move(str(runtime_root), str(SNOWLUMA_DIR))
        _say("协议端", "SnowLuma 已安装到 %s" % SNOWLUMA_DIR.name)
        _seed_snowluma_config()
        return True
    except Exception as exc:
        _say("协议端", "安装失败：%s" % exc)
        _say("协议端", "机器人会继续运行，但无法收发 QQ 消息；"
                       "可手动把压缩包解压到项目根目录并保持文件夹名为 snowluma。")
        return False
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


_INITIAL_CRED_RE = re.compile(
    r"initial credentials:\s*user=(\S+)\s+password=(\S+)")


def _read_new_snowluma_log(log_path, offset):
    try:
        with open(log_path, "r", encoding="utf-8", errors="replace") as f:
            f.seek(offset)
            return f.read()
    except OSError:
        return ""


def _show_snowluma_credentials(log_path):
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return
    matches = _INITIAL_CRED_RE.findall(text)
    if not matches:
        return
    user, password = matches[-1]
    cred_file = LOG_DIR / "协议端初始凭据.txt"
    cred_file.write_text(
        "SnowLuma WebUI\n地址: http://127.0.0.1:%d\n用户名: %s\n密码: %s\n"
        "首次登录后请立即修改密码；修改后本文件可删除。\n"
        % (SNOWLUMA_WEBUI_PORT, user, password), encoding="utf-8")
    log("")
    log("=" * 64)
    log("  SnowLuma 协议端已启动，首次登录凭据：")
    log("    地址：http://127.0.0.1:%d" % SNOWLUMA_WEBUI_PORT)
    log("    用户名：%s    密码：%s" % (user, password))
    log("  请在弹出的浏览器页面同意条款并用手机 QQ 扫码登录。")
    log("  登录成功后，机器人会自动连接；初始密码也保存在：")
    log("    %s" % cred_file)
    log("=" * 64)
    log("")


def start_snowluma(open_browser=True, wait_seconds=30):
    """启动协议端；已在运行则跳过。返回 'running'/'started'/'missing'/'failed'。"""
    if _port_open("127.0.0.1", SNOWLUMA_WEBUI_PORT):
        _say("协议端", "SnowLuma 已在运行（http://127.0.0.1:%d）。"
             % SNOWLUMA_WEBUI_PORT)
        cred = LOG_DIR / "协议端初始凭据.txt"
        if cred.exists():
            _say("协议端", "WebUI 初始凭据见 %s（改密后可删除）。" % cred)
        return "running"

    node = SNOWLUMA_DIR / "node.exe"
    entry = SNOWLUMA_DIR / "index.mjs"
    if not entry.exists():
        return "missing"
    if not node.exists():
        found = shutil.which("node")
        if not found:
            _say("协议端", "SnowLuma 缺少内置 node.exe，系统也没有 Node.js；"
                           "请重新解压完整压缩包。")
            return "failed"
        node = Path(found)

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_path = LOG_DIR / "snowluma.log"
    offset = log_path.stat().st_size if log_path.exists() else 0
    log_handle = open(log_path, "ab", buffering=0)
    flags = 0
    if os.name == "nt":
        flags = (subprocess.DETACHED_PROCESS
                 | subprocess.CREATE_NEW_PROCESS_GROUP
                 | subprocess.CREATE_NO_WINDOW)
    try:
        subprocess.Popen(
            [str(node), "index.mjs"],
            cwd=str(SNOWLUMA_DIR),
            stdin=subprocess.DEVNULL,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            creationflags=flags,
            close_fds=True,
        )
    except Exception as exc:
        _say("协议端", "启动失败：%s" % exc)
        return "failed"
    finally:
        log_handle.close()

    _say("协议端", "正在启动 SnowLuma ...")
    deadline = time.time() + max(5, int(wait_seconds))
    while time.time() < deadline:
        if _port_open("127.0.0.1", SNOWLUMA_WEBUI_PORT):
            break
        time.sleep(0.5)
    else:
        _say("协议端", "等待 WebUI 超时，请查看 data/log/snowluma.log。")
        return "failed"

    _show_snowluma_credentials(log_path)
    if open_browser:
        try:
            webbrowser.open("http://127.0.0.1:%d" % SNOWLUMA_WEBUI_PORT)
        except Exception:
            pass
    return "started"


# ---------------------------------------------------------------------------
# 机器人 QQ 自动识别
# ---------------------------------------------------------------------------
def _post_json(url, payload, timeout=3):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def discover_bot_qq(config=None):
    """协议端登录后读取机器人 QQ，写入 data/config.json。返回 (qq, 昵称) 或 None。"""
    if config is None:
        try:
            config = _read_json(CONFIG_PATH)
        except Exception:
            config = {}
    try:
        if int(config.get("bot_qq") or 0) > 0:
            return None
    except (TypeError, ValueError):
        pass
    try:
        body = _post_json(
            "http://127.0.0.1:%d/get_login_info" % ONEBOT_HTTP_PORT, {})
    except Exception:
        return None
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, dict):
        return None
    try:
        qq = int(data.get("user_id") or 0)
    except (TypeError, ValueError):
        return None
    if qq <= 0:
        return None
    nickname = str(data.get("nickname") or "")
    try:
        latest = _read_json(CONFIG_PATH)
        if int(latest.get("bot_qq") or 0) <= 0:
            latest["bot_qq"] = qq
            _write_json(CONFIG_PATH, latest)
    except Exception:
        return qq, nickname
    return qq, nickname


# ---------------------------------------------------------------------------
# 缺失信息提示
# ---------------------------------------------------------------------------
def collect_missing_items(cfg):
    items = []
    try:
        bot_qq = int(cfg.get("bot_qq") or 0)
    except (TypeError, ValueError):
        bot_qq = 0
    if bot_qq <= 0:
        items.append(("机器人 QQ", "首次扫码登录后会自动识别并写入 data/config.json。"))

    if not str(cfg.get("deepseek_api_key") or "").strip():
        items.append(("deepseek_api_key", "只影响生图提示词优化与说说文案；不填也能启动。"))
    if not str(cfg.get("网易云cookie") or "").strip():
        items.append(("网易云 cookie", "只影响网易云点歌；不填也能启动。"))

    qzone = cfg.get("qzone") or {}
    if qzone.get("enable") and not str(cfg.get("deepseek_api_key") or "").strip():
        items.append(("说说自动发布", "已启用但缺少 DeepSeek 密钥，将无法生成文案。"))

    wod = cfg.get("wod") or {}
    auth = wod.get("auth") or {}
    if wod.get("enable") and not (
            str(auth.get("username") or "").strip()
            or str(auth.get("cookie") or "").strip()):
        items.append(("WoD 账号", "wod.enable=true 但未填账号密码/Cookie，战报无法抓取。"))

    award = qzone.get("daily_award") or {}
    if award.get("enable") and not (DATA_DIR / "香包" / "data.json").exists():
        items.append(("香包账号", "已启用每日签到，但 data/香包/data.json 不存在。"))

    if not (DATA_DIR / "bilibili_cookie.txt").exists():
        items.append(("B 站 Cookie（可选）", "解析高画质视频可能需要；不填也能解析基础信息。"))

    voice_cfg = DATA_DIR / "voice_config.json"
    if not voice_cfg.exists():
        items.append(("语音音色（可选）", "data/voice_config.json 不存在；TTS 功能会自动跳过。"))

    draw = cfg.get("draw") or {}
    gpu = cfg.get("gpu") or {}
    if not str(draw.get("comfy_output_dir") or "").strip() \
            and not str(gpu.get("comfy_launcher") or "").strip():
        items.append(("生图后端（可选）", "未配置 ComfyUI；「画.」相关功能会提示后端未就绪。"))

    group_cfg = {}
    try:
        group_cfg = _read_json(GROUP_CONFIG)
    except Exception:
        pass
    if not isinstance(group_cfg, dict):
        group_cfg = {}
    funcs = group_cfg.get("功能")
    if not isinstance(funcs, dict):
        funcs = {}
    enabled_any = any(isinstance(v, list) and v for v in funcs.values())
    if not enabled_any:
        items.append(("群功能白名单", "尚未启用任何群功能；进群后发送「启用功能.天气」"
                                     "或「启用全部功能」即可。"))
    return items


def print_startup_hints(cfg):
    items = collect_missing_items(cfg)
    if not items:
        _say("提示", "配置齐全，未发现缺失项。")
        return
    log("")
    log("-" * 64)
    log("  以下信息尚未配置。程序会继续运行，相关功能自动跳过：")
    for name, hint in items:
        log("  · %s：%s" % (name, hint))
    log("  填写位置：data/config.json（真实凭据只保存在本机，不会被提交）。")
    log("-" * 64)
    log("")


# ---------------------------------------------------------------------------
# 安装 / 启动
# ---------------------------------------------------------------------------
def _check_python():
    if sys.version_info < (3, 10):
        _say("安装", "检测到 Python %d.%d，版本过低。请安装 Python 3.11 或 3.12。"
             % sys.version_info[:2])
        return False
    return True


def _run(cmd, **kwargs):
    _say("安装", "执行：%s" % " ".join(str(x) for x in cmd))
    return subprocess.call([str(x) for x in cmd], **kwargs)


def run_setup():
    if not _check_python():
        return 1
    notes = ensure_data_files()
    for note in notes:
        _say("配置", note)

    if not VENV_PY.exists():
        _say("安装", "创建虚拟环境 .venv ...")
        code = _run([sys.executable, "-m", "venv", str(VENV_DIR)])
        if code != 0 or not VENV_PY.exists():
            _say("安装", "虚拟环境创建失败。")
            return 1

    if not REQUIREMENTS.exists():
        _say("安装", "缺少 requirements.txt，无法安装依赖。")
        return 1

    pip_base = [VENV_PY, "-m", "pip", "install", "-r", REQUIREMENTS]
    _say("安装", "安装依赖（国内镜像，可能需要几分钟）...")
    code = _run(pip_base + ["-i", PIP_MIRROR])
    if code != 0:
        _say("安装", "镜像安装失败，改用官方源重试 ...")
        code = _run(pip_base)
    if code != 0:
        _say("安装", "依赖安装失败，请检查网络后重新运行启动脚本。")
        return 1

    ensure_snowluma()
    _say("安装", "安装完成。")
    return 0


def run_start():
    if not VENV_PY.exists():
        _say("提示", "尚未安装依赖环境，请先运行 启动.bat（或 python bootstrap.py --setup）。")
        return 1
    notes = ensure_data_files()
    for note in notes:
        _say("配置", note)
    ensure_snowluma()
    status = start_snowluma(open_browser=True)
    if status == "missing":
        _say("提示", "未安装 SnowLuma，暂时无法连接 QQ；机器人仍会启动并持续重试。")
    elif status == "failed":
        _say("提示", "SnowLuma 未能在预期时间内就绪；机器人仍会启动并持续重试，"
                      "请查看 data/log/snowluma.log。")

    try:
        cfg = _read_json(CONFIG_PATH)
    except Exception:
        cfg = {}
    print_startup_hints(cfg)
    _say("启动", "正在启动机器人主程序 ...")

    env = dict(os.environ)
    env["QQBOT_BOOTSTRAPPED"] = "1"
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return subprocess.call([str(VENV_PY), str(ROOT / "main.py")],
                           cwd=str(ROOT), env=env)


def main(argv=None):
    parser = argparse.ArgumentParser(description="qq_bot 首次运行引导")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--setup", action="store_true",
                       help="创建虚拟环境并安装依赖")
    group.add_argument("--run", action="store_true",
                       help="准备配置与协议端，然后启动机器人")
    args = parser.parse_args(argv)

    if args.setup:
        return run_setup()
    if args.run:
        return run_start()
    notes = ensure_data_files()
    for note in notes:
        _say("配置", note)
    ensure_snowluma()
    return 0


if __name__ == "__main__":
    sys.exit(main())
