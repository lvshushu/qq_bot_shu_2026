# -*- coding: utf-8 -*-
"""WoD（World of Dungeons）战报抓取与本地归档。

设计约束：
- 只抓“新”战报：已归档的 report_id 永不重复请求，历史查询只读本地。
- 登录态保存在 data/wod/storage_state.json，失效才重新登录。
- 统计表 / 每层详细战报用 Playwright 元素截图；获得物品解析为文本。
  单层回合过多时页面按 REPORT_PAGE 分页（每页 30 回合），逐页截图存
  detail_layer_<层>_page<页>.png。
- 本模块可独立运行（CLI），也可被 services/wod_reporter.py 调用。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

from bs4 import BeautifulSoup
from bs4.element import Tag

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data" / "wod"
REPORTS_DIR = DATA_DIR / "reports"
STORAGE_PATH = DATA_DIR / "storage_state.json"
STATE_PATH = DATA_DIR / "state.json"
CONFIG_PATH = ROOT / "data" / "config.json"

DEFAULT_BASE = "https://delta.world-of-dungeons.org"
DEFAULT_WORLD = "CD"
REPORT_PATH = "/wod/spiel/dungeon/report.php"
LOGIN_PATH = "/wod/spiel/account/login.php"
CYCLE_SECONDS = 7 * 3600 + 60  # 7h01m

DEFAULTS: dict[str, Any] = {
    "enable": False,
    "base_url": DEFAULT_BASE,
    "world": DEFAULT_WORLD,
    "hero_id": 0,
    "poll_tolerance_sec": 300,
    "window_poll_sec": 120,
    "countdown_lead_sec": 5400,
    "backoff_sec": [900, 1800, 3600],
    "archive_keep": 200,
    "archive_keep_days": 60,
    "archive_max_mb": 500,
    "max_new_per_run": 5,
    "max_image_height": 8000,
    "max_nodes_per_card": 20,
    "max_card_mb": 15,
    "auth": {"username": "", "password": "", "cookie": ""},
}


class WodAuthError(RuntimeError):
    """登录态缺失或失效。"""


def load_config() -> dict[str, Any]:
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception:
        cfg = {}
    wod = json.loads(json.dumps(DEFAULTS))
    wod.update(cfg.get("wod") or {})
    auth = dict(DEFAULTS["auth"])
    auth.update(wod.get("auth") or {})
    wod["auth"] = auth
    return wod


def ensure_dirs() -> None:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)


def load_state() -> dict[str, Any]:
    ensure_dirs()
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(state: dict[str, Any]) -> None:
    ensure_dirs()
    tmp = STATE_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(tmp, STATE_PATH)


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _usable_storage_state(path: Path, logger: Any = None) -> bool:
    """storage_state 必须能完整解析才能交给 Playwright。

    进程被强杀时可能留下全 NUL / 半截文件，直接传给 new_context 会让整个
    会话在 __enter__ 里崩溃；先把坏文件改名隔离，本次改走账号密码重登。
    """
    if not path.exists():
        return False
    try:
        json.loads(path.read_text(encoding="utf-8"))
        return True
    except Exception:
        bad = path.with_name(
            f"{path.stem}.corrupt-{datetime.now():%Y%m%d%H%M%S}{path.suffix}")
        try:
            path.replace(bad)
        except OSError:
            try:
                path.unlink()
            except OSError:
                pass
        if logger:
            logger.warning(f"WoD storage_state 无法解析，已隔离为 {bad.name}，将重新登录")
        return False


def _to_epoch(value: Any) -> Optional[float]:
    try:
        return datetime.fromisoformat(str(value)).timestamp()
    except (TypeError, ValueError):
        return None


def parse_display_time(text: str, now: Optional[datetime] = None) -> Optional[datetime]:
    """把列表页的相对/绝对时间转成 datetime。失败返回 None。"""
    now = now or datetime.now()
    text = (text or "").strip()
    m = re.match(r"(\d{4})年(\d{1,2})月(\d{1,2})日\s+(\d{1,2}):(\d{2})", text)
    if m:
        return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)),
                        int(m.group(4)), int(m.group(5)))
    m = re.match(r"昨天\s+(\d{1,2}):(\d{2})", text)
    if m:
        d = now - timedelta(days=1)
        return d.replace(hour=int(m.group(1)), minute=int(m.group(2)),
                         second=0, microsecond=0)
    m = re.match(r"今天\s+(\d{1,2}):(\d{2})", text)
    if m:
        return now.replace(hour=int(m.group(1)), minute=int(m.group(2)),
                          second=0, microsecond=0)
    m = re.match(r"(\d{1,2}):(\d{2})", text)
    if m:
        return now.replace(hour=int(m.group(1)), minute=int(m.group(2)),
                          second=0, microsecond=0)
    return None


def meta_report_time(meta: dict[str, Any]) -> Optional[datetime]:
    """归档战报的真实时间。

    相对标签（“今天 09:19”/“昨天 16:27”）必须在抓取当刻解析；事后重新解析会落到
    错误的日期，把调度锚点带偏最多一天，所以优先读绝对 report_at，旧归档退回
    以 fetched_at 为基准解析。
    """
    raw = str(meta.get("report_at") or "")
    if raw:
        try:
            return datetime.fromisoformat(raw)
        except ValueError:
            pass
    ref: Optional[datetime]
    try:
        ref = datetime.fromisoformat(str(meta.get("fetched_at")))
    except (TypeError, ValueError):
        ref = None
    return parse_display_time(str(meta.get("date") or ""), ref)


def parse_countdown(text: str) -> Optional[int]:
    """把“距下一场地城”的倒计时解析成剩余秒数。

    页面写法是 H:MM 或 H:MM:SS；不足一小时时也可能是 M:SS，这种歧义交给调用方
    用周期模型裁决，这里只按最长写法返回。
    """
    m = re.match(r"^(\d{1,3}):(\d{2})(?::(\d{2}))?$", (text or "").strip())
    if not m:
        return None
    hour, minute, second = m.group(1), m.group(2), m.group(3)
    if second is None:
        return int(hour) * 3600 + int(minute) * 60
    return int(hour) * 3600 + int(minute) * 60 + int(second)


def parse_report_list(html: str) -> dict[str, Any]:
    """解析战报列表页。返回 reports / hero_id / post_id / post_world / next_dungeon。"""
    soup = BeautifulSoup(html, "html.parser")
    form = soup.find("form", attrs={"name": "the_form"})
    result: dict[str, Any] = {
        "reports": [],
        "hero_id": None,
        "post_id": None,
        "post_world": None,
        "next_dungeon": None,
    }
    if not form:
        return result

    action = form.get("action") or ""
    m = re.search(r"session_hero_id=(\d+)", action)
    if m:
        result["hero_id"] = int(m.group(1))

    for inp in form.find_all("input", attrs={"type": "hidden"}):
        name = inp.get("name") or ""
        if name == "wod_post_id":
            result["post_id"] = inp.get("value")
        elif name == "wod_post_world":
            result["post_world"] = inp.get("value")

    for tr in form.find_all("tr"):
        rid = None
        row = None
        for inp in tr.find_all("input", attrs={"type": "hidden"}):
            mm = re.match(r"report_id\[(\d+)\]", inp.get("name") or "")
            if mm:
                rid = inp.get("value")
                row = int(mm.group(1))
                break
        if not rid:
            continue
        spans = tr.find_all("span")
        date_text = spans[0].get_text(" ", strip=True) if len(spans) >= 1 else ""
        dungeon = spans[1].get_text(" ", strip=True) if len(spans) >= 2 else ""
        result["reports"].append({
            "report_id": int(rid),
            "row": row,
            "date": date_text,
            "dungeon": dungeon,
        })

    nd = soup.find(id="gadgetNextdungeonTime")
    if nd:
        result["next_dungeon"] = nd.get_text(strip=True)
    return result


def parse_group_name(html: str) -> str:
    m = re.search(r"<h1>[^<]*:\s*<i>([^<]+)</i>", html)
    return m.group(1).strip() if m else ""


def parse_items_text(html: str, date: str = "", dungeon: str = "") -> str:
    """把“获得物品”页按成员压成文本：金币 + 战利品列表。"""
    soup = BeautifulSoup(html, "html.parser")

    def _is_loot_h3(tag: Any) -> bool:
        return (getattr(tag, "name", None) == "h3"
                and tag.get_text(" ", strip=True) == "战利品")

    lines: list[str] = []
    seen: set[str] = set()
    for h2 in soup.find_all("h2"):
        # 成员标题形如 <h2><a name="#222819">抹茗旗喵</a></h2>
        if not h2.find("a", attrs={"name": True}):
            continue
        name = h2.get_text(" ", strip=True)
        if not name or name in ("已装备物品", "战利品") or name in seen:
            continue
        # 物品页所有成员共用一个外层 td，用 <h2> 到下一个 <h2> 切块
        chunk = []
        for sib in h2.next_siblings:
            if getattr(sib, "name", None) == "h2":
                break
            chunk.append(sib)
        loot_h3 = None
        for sib in chunk:
            if isinstance(sib, Tag):
                found = sib.find(_is_loot_h3)
                if found:
                    loot_h3 = found
                    break
        if not loot_h3:
            continue
        seen.add(name)
        loot_table = loot_h3.find_next("table")
        items: list[str] = []
        stash = False
        if loot_table:
            for tr in loot_table.find_all("tr"):
                row_text = tr.get_text(" ", strip=True)
                if "放入宝库" in row_text:
                    stash = True
                    continue
                cells = tr.find_all("td")
                if len(cells) >= 2:
                    item = cells[1].get_text(" ", strip=True)
                    if item:
                        items.append(item)
        chunk_text = " ".join(
            sib.get_text(" ", strip=True) if hasattr(sib, "get_text") else str(sib)
            for sib in chunk
        )
        gold_m = re.search(r"找到\s*([\d,]+)", chunk_text)
        gold = gold_m.group(1) if gold_m else "?"
        loot_text = "、".join(items) if items else "无"
        suffix = "（部分放入宝库）" if stash else ""
        lines.append(f"{name}：{gold} 金币；战利品：{loot_text}{suffix}")

    header = "获得物品"
    if date or dungeon:
        header += f" | {date} - {dungeon}".rstrip(" -")
    if not lines:
        return header + "\n（未解析到成员物品，详见游戏页面）"
    return header + "\n" + "\n".join(lines)


def list_archived() -> list[dict[str, Any]]:
    ensure_dirs()
    rows: list[dict[str, Any]] = []
    for d in REPORTS_DIR.iterdir():
        if not d.is_dir():
            continue
        meta_path = d / "meta.json"
        if not meta_path.exists():
            continue
        try:
            with open(meta_path, encoding="utf-8") as f:
                meta = json.load(f)
            meta["archive_dir"] = str(d)
            rows.append(meta)
        except Exception:
            continue
    rows.sort(key=lambda m: int(m.get("report_id") or 0), reverse=True)
    return rows


def get_archived(report_id: int) -> Optional[dict[str, Any]]:
    for m in list_archived():
        if int(m.get("report_id") or 0) == int(report_id):
            return m
    return None


def _dir_size_bytes(path: Path) -> int:
    total = 0
    try:
        for p in path.rglob("*"):
            if p.is_file():
                total += p.stat().st_size
    except Exception:
        pass
    return total


def prune_archive(keep: int = 200, keep_days: int = 0,
                  max_mb: int = 0) -> int:
    """按条数 / 天数 / 总容量清理旧归档，返回删除条数。"""
    removed = 0
    rows = list_archived()
    if keep > 0:
        for meta in rows[keep:]:
            d = Path(meta.get("archive_dir") or "")
            if d.is_dir() and REPORTS_DIR in d.parents:
                shutil.rmtree(d, ignore_errors=True)
                removed += 1

    if keep_days > 0:
        cutoff = datetime.now() - timedelta(days=keep_days)
        for meta in list_archived():
            dt = meta_report_time(meta)
            if dt is None:
                try:
                    dt = datetime.fromisoformat(str(meta.get("fetched_at")))
                except (TypeError, ValueError):
                    dt = None
            if dt and dt < cutoff:
                d = Path(meta.get("archive_dir") or "")
                if d.is_dir() and REPORTS_DIR in d.parents:
                    shutil.rmtree(d, ignore_errors=True)
                    removed += 1

    if max_mb > 0:
        budget = int(max_mb) * 1024 * 1024
        rows = list_archived()
        total = sum(_dir_size_bytes(Path(m.get("archive_dir") or "")) for m in rows)
        for meta in reversed(rows):  # 旧 → 新，先删最旧
            if total <= budget:
                break
            d = Path(meta.get("archive_dir") or "")
            if d.is_dir() and REPORTS_DIR in d.parents:
                total -= _dir_size_bytes(d)
                shutil.rmtree(d, ignore_errors=True)
                removed += 1
    return removed


def _prune_from_cfg(cfg: dict[str, Any]) -> int:
    return prune_archive(
        int(cfg.get("archive_keep") or 200),
        int(cfg.get("archive_keep_days") or 0),
        int(cfg.get("archive_max_mb") or 0),
    )


def format_list_text(limit: int = 20) -> str:
    rows = list_archived()
    if not rows:
        return "WoD 战报归档：暂无。"
    limit = max(1, min(int(limit or 20), 100))
    shown = rows[:limit]
    lines = [f"WoD 战报归档（共 {len(rows)} 条，显示最新 {len(shown)} 条）："]
    for i, m in enumerate(shown, 1):
        lines.append(f"{i}. {m.get('date', '')} · {m.get('dungeon', '')} · #{m.get('report_id')}")
    if len(rows) > len(shown):
        lines.append(f"……其余 {len(rows) - len(shown)} 条已省略；"
                     f"发 `战报.列表 <N>` 查看（最多 100 条）。")
    return "\n".join(lines)


def format_status_text(cfg: dict[str, Any], state: dict[str, Any]) -> str:
    rows = list_archived()
    total_mb = (sum(_dir_size_bytes(Path(m.get("archive_dir") or "")) for m in rows)
                / 1024 / 1024)

    def _clock(value: Any) -> str:
        try:
            return datetime.fromtimestamp(float(value)).strftime("%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError, OSError):
            return str(value) if value else "未排期"

    expect = state.get("expect_next_at")
    if expect is None:
        try:
            expect = datetime.fromisoformat(str(state["last_report_at"])).timestamp() + CYCLE_SECONDS
        except (KeyError, TypeError, ValueError):
            expect = None
    lines = [
        f"WoD战报：{'开启' if cfg.get('enable') else '关闭'}",
        f"最近战报：#{state.get('last_report_id', '无')} {state.get('last_report_at', '')}",
        f"预期战报：{_clock(expect) if expect else '未锚定'}",
        f"下次检查：{_clock(state.get('next_check_at'))}",
        f"已投递：#{state.get('last_pushed_id', '无')}",
        f"本地归档：{len(rows)} 条",
        f"归档占用：{total_mb:.1f} MB",
        (f"保留策略：{cfg.get('archive_keep', 200)} 条 / "
         f"{cfg.get('archive_keep_days', 0)} 天 / "
         f"{cfg.get('archive_max_mb', 0)} MB"),
        f"登录态文件：{'存在' if STORAGE_PATH.exists() else '不存在'}",
    ]
    return "\n".join(lines)


class WodSession:
    """一次抓取会话：Playwright + 系统 Edge + 本地 storage_state。"""

    def __init__(self, cfg: dict[str, Any], logger: Any = None):
        self.cfg = cfg
        self.logger = logger
        self._pw = None
        self._browser = None
        self._ctx = None
        self.page = None
        self._ok = False
        # session_hero_id 随登录轮换，沿用旧值会被站点跳转 needhero；每次会话重新发现
        self._hero_id = 0

    def __enter__(self) -> "WodSession":
        from playwright.sync_api import sync_playwright

        ensure_dirs()
        try:
            self._pw = sync_playwright().start()
            self._browser = self._pw.chromium.launch(channel="msedge", headless=True)
            ctx_kwargs: dict[str, Any] = {
                "locale": "zh-CN",
                "timezone_id": "Asia/Shanghai",
                "viewport": {"width": 1280, "height": 900},
            }
            if _usable_storage_state(STORAGE_PATH, self.logger):
                ctx_kwargs["storage_state"] = str(STORAGE_PATH)
            self._ctx = self._browser.new_context(**ctx_kwargs)

            cookie = str((self.cfg.get("auth") or {}).get("cookie") or "").strip()
            if cookie:
                self._add_cookie_header(cookie)

            self.page = self._ctx.new_page()
            self.page.set_default_timeout(45000)
            return self
        except BaseException:
            # 半途退出必须回收：Playwright 的事件循环一旦泄漏在线程里，
            # 该线程之后所有 sync_playwright() 都会报 "inside the asyncio loop"。
            self.__exit__(None, None, None)
            raise

    def _add_cookie_header(self, cookie: str) -> None:
        cookies = []
        for part in cookie.split(";"):
            if "=" not in part:
                continue
            name, value = part.split("=", 1)
            name, value = name.strip(), value.strip()
            if not name:
                continue
            for domain in (".world-of-dungeons.org", "delta.world-of-dungeons.org"):
                cookies.append({
                    "name": name,
                    "value": value,
                    "domain": domain,
                    "path": "/",
                })
        if cookies:
            self._ctx.add_cookies(cookies)

    def _url(self, path: str) -> str:
        base = str(self.cfg.get("base_url") or DEFAULT_BASE).rstrip("/")
        return base + path

    def _report_url(self) -> str:
        url = self._url(REPORT_PATH)
        if self._hero_id > 0:
            url += f"?session_hero_id={self._hero_id}"
        return url

    def _page_html(self) -> str:
        try:
            return self.page.content()
        except Exception:
            # 站点偶尔会在加载后自动跳转，等页面稳定再读一次
            self.page.wait_for_load_state("load", timeout=15000)
            self.page.wait_for_timeout(1000)
            return self.page.content()

    def _goto(self, url: str) -> None:
        # 登录/跳转链未结束时 goto 会被打断，稍等重试一次
        for attempt in range(2):
            try:
                self.page.goto(url, wait_until="domcontentloaded")
                return
            except Exception:
                if attempt:
                    raise
                self.page.wait_for_timeout(2000)

    def _adopt_hero(self) -> None:
        try:
            hero_id = int(parse_report_list(self._page_html()).get("hero_id") or 0)
        except Exception:
            return
        if hero_id > 0:
            self._hero_id = hero_id

    def _logged_in(self) -> bool:
        try:
            html = self._page_html()
        except Exception:
            return False
        return ("登陆过期" not in html
                and "cookies disabled" not in html
                and "战报" in html)

    def ensure_login(self) -> None:
        # 首次进列表页不带 session_hero_id，落地后再用页面给出的当前值
        self._goto(self._url(REPORT_PATH))
        self._adopt_hero()
        if not self._logged_in():
            self.login()
            self._goto(self._report_url())
            self._adopt_hero()
            if not self._logged_in():
                raise WodAuthError(
                    "WoD 登录失败：请检查 data/config.json 的 wod.auth 账号密码或 cookie。"
                )
        self._ok = True
        self.save_storage()

    def login(self) -> None:
        auth = self.cfg.get("auth") or {}
        username = str(auth.get("username") or "").strip()
        password = str(auth.get("password") or "")
        if not username or not password:
            if str(auth.get("cookie") or "").strip():
                raise WodAuthError(
                    "WoD Cookie 无效或已过期；请重新复制 Cookie，或配置账号密码。"
                )
            raise WodAuthError(
                "WoD 登录态失效，且未配置 wod.auth.username / wod.auth.password（或 cookie）。"
            )
        self._goto(self._url(LOGIN_PATH))
        form_name = "login" + str(self.cfg.get("world") or DEFAULT_WORLD)
        # 世界登录表单是隐藏的（由首页脚本填充后提交），只能等 DOM 挂载
        try:
            self.page.wait_for_selector(f'form[name="{form_name}"]',
                                        state="attached", timeout=15000)
        except Exception:
            self._goto(self._url(REPORT_PATH))
            self._adopt_hero()
            if self._logged_in():
                return
            raise WodAuthError(f"未找到 WoD 登录表单 {form_name}")
        try:
            ok = self.page.evaluate(
                """([formName, user, pwd]) => {
                    const f = document.forms[formName];
                    if (!f) return false;
                    f.USERNAME.value = user;
                    f.PASSWORT.value = pwd;
                    f.submit();
                    return true;
                }""",
                [form_name, username, password],
            )
        except Exception:
            ok = True  # 表单提交触发导航，evaluate 可能被打断
        if not ok:
            raise WodAuthError(f"未找到 WoD 登录表单 {form_name}")
        try:
            # 提交后站点会跳回世界首页，等跳转链结束再做下一步导航
            self.page.wait_for_url(lambda url: "login.php" not in url, timeout=30000)
        except Exception:
            pass
        try:
            self.page.wait_for_load_state("load", timeout=45000)
        except Exception:
            pass
        time.sleep(1.0)

    def save_storage(self) -> None:
        if not self._ok or not self._ctx:
            return
        ensure_dirs()
        # 直写目标文件时被杀会留下半截 JSON，后续会话全部起不来；先写临时文件再替换
        tmp = STORAGE_PATH.with_suffix(".tmp")
        self._ctx.storage_state(path=str(tmp))
        os.replace(tmp, STORAGE_PATH)

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            self.save_storage()
        except Exception:
            pass
        for obj in (self._ctx, self._browser):
            try:
                if obj is not None:
                    obj.close()
            except Exception:
                pass
        try:
            if self._pw is not None:
                self._pw.stop()
        except Exception:
            pass

    def fetch_list(self) -> dict[str, Any]:
        self._goto(self._report_url())
        html = self._page_html()
        data = parse_report_list(html)
        if data["hero_id"]:
            self._hero_id = int(data["hero_id"])
        if not data["reports"] and "登陆过期" in html:
            raise WodAuthError("WoD 登录态已失效。")
        return data

    def _layer_numbers(self) -> set[int]:
        nums: set[int] = set()
        for el in self.page.locator('input[name^="level["]').all():
            name = el.get_attribute("name") or ""
            m = re.search(r"level\[(\d+)\]", name)
            if m:
                nums.add(int(m.group(1)))
        return nums

    def _layer_page_links(self, layer: int) -> list[tuple[int, str]]:
        """当前层除第 1 页外的翻页地址（回合过多时页面按 REPORT_PAGE 分页）。"""
        pages: dict[int, str] = {}
        for el in self.page.locator("a.paginator").all():
            href = el.get_attribute("href") or ""
            m = re.search(r"REPORT_PAGE=(\d+)", href)
            if not m:
                continue
            lv = re.search(r"current_level=(\d+)", href)
            if lv and int(lv.group(1)) != int(layer):
                continue
            num = int(m.group(1))
            if num > 1:
                pages.setdefault(num, href)
        return sorted(pages.items())

    def _goto_path(self, href: str) -> None:
        base = str(self.cfg.get("base_url") or DEFAULT_BASE).rstrip("/")
        url = base + href if href.startswith("/") else href
        self._goto(url)

    def _log(self, message: str) -> None:
        if self.logger:
            self.logger.info(message)
        else:
            print(message)

    def _visible_content(self):
        """只取可见的 content_table；隐藏的空占位表会让 wait_for_selector 卡死。"""
        return self.page.locator("table.content_table:visible").last

    def _wait_content(self, timeout: int = 45000):
        loc = self._visible_content()
        loc.wait_for(state="visible", timeout=timeout)
        return loc

    def _click(self, selector: str) -> None:
        self.page.locator(selector).first.click()
        try:
            self.page.wait_for_load_state("load", timeout=45000)
        except Exception:
            pass
        try:
            self.page.wait_for_selector('form[name="the_form"]', timeout=45000)
        except Exception:
            pass

    def _screenshot_content(self, path: Path) -> None:
        # 详细资料页有两个 content_table：第一个是地城描述，最后一个是战报正文
        loc = self._visible_content()
        try:
            if loc.count() == 0:
                raise RuntimeError("no visible content_table")
            loc.screenshot(path=str(path))
        except Exception:
            # 极端长页面回退到整页截图
            self.page.screenshot(path=str(path), full_page=True)

    def fetch_report(self, report_id: int, row: int) -> dict[str, Any]:
        report_id = int(report_id)
        out = REPORTS_DIR / str(report_id)
        out.mkdir(parents=True, exist_ok=True)

        # 抓完一条后会停留在详情页；下一条必须先回列表页
        self._goto(self._report_url())
        self.page.wait_for_selector(f'input[name="stats[{row}]"]', timeout=45000)

        # 统计表
        self._click(f'input[name="stats[{row}]"]')
        self._wait_content(45000)
        stats_html = self.page.content()
        group_name = parse_group_name(stats_html)
        heading_date = ""
        heading_dungeon = ""
        m = re.search(r"<h2>([^<]+)</h2>", stats_html)
        if m:
            sub = m.group(1).strip()
            if " - " in sub:
                heading_date, heading_dungeon = sub.split(" - ", 1)
        stats_png = out / "stats.png"
        self._screenshot_content(stats_png)

        # 获得物品（截图为主，文本保留作降级）
        self._click('input[name="items[0]"]')
        self._wait_content(45000)
        items_html = self.page.content()
        items_text = parse_items_text(items_html, heading_date, heading_dungeon)
        (out / "items.txt").write_text(items_text, encoding="utf-8")
        items_png = out / "items.png"
        self._screenshot_content(items_png)

        # 详细资料
        self._click('input[name="details[0]"]')
        self._wait_content(45000)
        details_html = self.page.content()
        if not group_name:
            group_name = parse_group_name(details_html)
        layer_nums = self._layer_numbers() | {1}
        current = 1
        layer_files: list[str] = []
        layer_pages: dict[str, int] = {}
        for n in sorted(layer_nums):
            if n != current:
                self._click(f'input[name="level[{n}]"]')
                try:
                    self._wait_content(12000)
                except Exception:
                    # 导航里有 level[N] 按钮但页面没有可见正文：幻影层，停止翻层
                    self._log(
                        f"WoD 战报 #{report_id} 层 {n} 无可见内容，"
                        f"停止翻层（已抓 {current} 层）"
                    )
                    break
                current = n
            p = out / f"detail_layer_{n}.png"
            self._screenshot_content(p)
            layer_files.append(p.name)
            layer_pages[str(n)] = 1
            # 回合太多时战报按 REPORT_PAGE 分页（每页 30 回合），后续页必须逐页抓
            for num, href in self._layer_page_links(n):
                try:
                    self._goto_path(href)
                    self._wait_content(45000)
                except Exception:
                    self._log(
                        f"WoD 战报 #{report_id} 层 {n} 第 {num} 页无可见内容，跳过"
                    )
                    break
                page_png = out / f"detail_layer_{n}_page{num}.png"
                self._screenshot_content(page_png)
                layer_files.append(page_png.name)
                layer_pages[str(n)] = num

        heading_at = parse_display_time(heading_date)
        meta = {
            "report_id": report_id,
            "date": heading_date,
            "report_at": heading_at.isoformat(timespec="seconds") if heading_at else "",
            "dungeon": heading_dungeon,
            "group_name": group_name,
            "layers": len(layer_pages),
            "layer_pages": layer_pages,
            "fetched_at": now_iso(),
            "stats": stats_png.name,
            "items": "items.txt",
            "items_png": "items.png",
            "detail": layer_files,
        }
        with open(out / "meta.json", "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
        return meta


def sync_new(cfg: dict[str, Any], state: dict[str, Any],
             logger: Any = None) -> dict[str, Any]:
    """检查列表页，抓取未归档的新战报。已归档的编号绝不重复请求。"""
    with WodSession(cfg, logger=logger) as session:
        session.ensure_login()
        data = session.fetch_list()
        reports = data["reports"]
        if not reports:
            return {"fetched": [], "reports": [], "hero_id": data.get("hero_id"),
                    "next_dungeon": data.get("next_dungeon")}

        last_id = int(state.get("last_report_id") or 0)
        if last_id <= 0:
            archived = list_archived()
            if archived:
                last_id = max(int(m.get("report_id") or 0) for m in archived)
                state["last_report_id"] = last_id
                top_meta = max(archived, key=lambda m: int(m.get("report_id") or 0))
                dt = meta_report_time(top_meta)
                if dt:
                    state["last_report_at"] = dt.isoformat(timespec="seconds")
            else:
                latest = reports[0]
                meta = session.fetch_report(latest["report_id"], latest["row"])
                state["last_report_id"] = int(meta["report_id"])
                dt = meta_report_time(meta)
                state["last_report_at"] = (dt.isoformat(timespec="seconds")
                                           if dt else now_iso())
                _prune_from_cfg(cfg)
                return {"fetched": [meta], "reports": reports,
                        "hero_id": data.get("hero_id"),
                        "next_dungeon": data.get("next_dungeon"),
                        "first_run": True}

        new_rows = [r for r in reports if int(r["report_id"]) > last_id]
        new_rows.sort(key=lambda r: int(r["report_id"]))
        limit = int(cfg.get("max_new_per_run") or 5)
        if len(new_rows) > limit:
            if logger:
                logger.warning(f"WoD 单轮新战报 {len(new_rows)} 条，本轮先抓最旧 {limit} 条")
            new_rows = new_rows[:limit]

        fetched = []
        for r in new_rows:
            if get_archived(int(r["report_id"])):
                continue
            fetched.append(session.fetch_report(r["report_id"], r["row"]))
        _prune_from_cfg(cfg)
        return {"fetched": fetched, "reports": reports,
                "hero_id": data.get("hero_id"),
                "next_dungeon": data.get("next_dungeon")}


def fetch_one(cfg: dict[str, Any], report_id: int) -> dict[str, Any]:
    with WodSession(cfg) as session:
        session.ensure_login()
        data = session.fetch_list()
        target = next((r for r in data["reports"]
                       if int(r["report_id"]) == int(report_id)), None)
        if not target:
            raise KeyError(f"当前列表页没有战报 #{report_id}")
        meta = session.fetch_report(target["report_id"], target["row"])
        _prune_from_cfg(cfg)
        return meta


def refresh_items_screenshot(cfg: dict[str, Any], report_id: int) -> str:
    """只重抓某条战报的“获得物品”截图，不动其他已归档文件。"""
    with WodSession(cfg) as session:
        session.ensure_login()
        data = session.fetch_list()
        target = next((r for r in data["reports"]
                       if int(r["report_id"]) == int(report_id)), None)
        if not target:
            raise KeyError(f"当前列表页没有战报 #{report_id}")
        row = target["row"]
        session._goto(session._report_url())
        session.page.wait_for_selector(f'input[name="items[{row}]"]', timeout=45000)
        session._click(f'input[name="items[{row}]"]')
        session._wait_content(45000)
        out = REPORTS_DIR / str(report_id)
        out.mkdir(parents=True, exist_ok=True)
        p = out / "items.png"
        session._screenshot_content(p)
        meta_path = out / "meta.json"
        if meta_path.exists():
            with open(meta_path, encoding="utf-8") as f:
                meta = json.load(f)
            meta["items_png"] = "items.png"
            with open(meta_path, "w", encoding="utf-8") as f:
                json.dump(meta, f, ensure_ascii=False, indent=2)
        return str(p)


def upgrade_items(cfg: dict[str, Any], delay: float = 3.0,
                  logger: Any = None) -> dict[str, Any]:
    """给已归档但还没有 items.png 的战报补截图（一次性升级）。"""
    with WodSession(cfg, logger=logger) as session:
        session.ensure_login()
        data = session.fetch_list()
        done = []
        for r in sorted(data["reports"], key=lambda x: int(x["report_id"])):
            out = REPORTS_DIR / str(r["report_id"])
            meta_path = out / "meta.json"
            if not meta_path.exists() or (out / "items.png").exists():
                continue
            row = r["row"]
            session._goto(session._report_url())
            session.page.wait_for_selector(f'input[name="items[{row}]"]', timeout=45000)
            session._click(f'input[name="items[{row}]"]')
            session._wait_content(45000)
            session._screenshot_content(out / "items.png")
            with open(meta_path, encoding="utf-8") as f:
                meta = json.load(f)
            meta["items_png"] = "items.png"
            with open(meta_path, "w", encoding="utf-8") as f:
                json.dump(meta, f, ensure_ascii=False, indent=2)
            done.append(r["report_id"])
            if logger:
                logger.info(f"WoD items 截图补齐 #{r['report_id']}")
            time.sleep(max(0.0, float(delay)))
        return {"upgraded": done, "reports": data["reports"]}


def backfill(cfg: dict[str, Any], delay: float = 3.0,
             logger: Any = None) -> dict[str, Any]:
    """一次性补齐当前列表页里尚未归档的战报（手动执行，非定时任务）。"""
    with WodSession(cfg, logger=logger) as session:
        session.ensure_login()
        data = session.fetch_list()
        fetched = []
        for r in sorted(data["reports"], key=lambda x: int(x["report_id"])):
            if get_archived(int(r["report_id"])):
                continue
            fetched.append(session.fetch_report(r["report_id"], r["row"]))
            if logger:
                logger.info(f"WoD 回填 #{r['report_id']} {r.get('dungeon', '')}")
            time.sleep(max(0.0, float(delay)))
        _prune_from_cfg(cfg)
        return {"fetched": fetched, "reports": data["reports"]}


def main() -> int:
    parser = argparse.ArgumentParser(description="WoD 战报抓取/归档工具")
    parser.add_argument("--list", action="store_true", help="列出本地归档")
    parser.add_argument("--status", action="store_true", help="显示配置与调度状态")
    parser.add_argument("--sync", action="store_true", help="检查并抓取新战报")
    parser.add_argument("--latest", action="store_true", help="确保最新战报已归档")
    parser.add_argument("--fetch", type=int, default=0, help="抓取指定 report_id")
    parser.add_argument("--items-shot", type=int, default=0,
                        help="只补某条战报的获得物品截图")
    parser.add_argument("--upgrade-items", action="store_true",
                        help="给所有已归档战报补获得物品截图")
    parser.add_argument("--backfill", action="store_true",
                        help="一次性补齐当前列表页所有未归档战报")
    parser.add_argument("--delay", type=float, default=3.0,
                        help="回填时每条之间的间隔秒数（默认 3）")
    parser.add_argument("--login", action="store_true", help="验证/建立登录态")
    parser.add_argument("--cookie", default="",
                        help="浏览器 Cookie 请求头；验证通过后写入 storage_state")
    args = parser.parse_args()

    cfg = load_config()
    state = load_state()
    if args.list:
        print(format_list_text())
        return 0
    if args.status:
        print(format_status_text(cfg, state))
        return 0
    if args.cookie:
        tmp = json.loads(json.dumps(cfg))
        tmp["auth"]["cookie"] = args.cookie
        try:
            with WodSession(tmp) as session:
                session.ensure_login()
            print("登录态已写入 data/wod/storage_state.json")
            return 0
        except WodAuthError as exc:
            print(f"登录态错误：{exc}")
            return 2
    if args.login:
        try:
            with WodSession(cfg) as session:
                session.ensure_login()
            print("登录态 OK")
            return 0
        except WodAuthError as exc:
            print(f"登录态错误：{exc}")
            return 2
    if args.fetch:
        try:
            meta = fetch_one(cfg, args.fetch)
            print(json.dumps(meta, ensure_ascii=False, indent=2))
            return 0
        except WodAuthError as exc:
            print(f"登录态错误：{exc}")
            return 2
    if args.items_shot:
        try:
            p = refresh_items_screenshot(cfg, args.items_shot)
            print(f"items.png 已更新：{p}")
            return 0
        except WodAuthError as exc:
            print(f"登录态错误：{exc}")
            return 2
    if args.upgrade_items:
        try:
            result = upgrade_items(cfg, delay=args.delay)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        except WodAuthError as exc:
            print(f"登录态错误：{exc}")
            return 2
    if args.sync or args.latest:
        try:
            result = sync_new(cfg, state)
            if result.get("fetched") or state.get("last_report_id"):
                newest = max(list_archived(),
                             key=lambda m: int(m.get("report_id") or 0), default=None)
                dt = meta_report_time(newest) if newest else None
                anchor = (dt.timestamp() if dt
                          else _to_epoch(state.get("last_report_at")))
                if anchor is None:
                    anchor = time.time()
                expect = anchor + CYCLE_SECONDS
                while expect <= time.time():
                    expect += CYCLE_SECONDS
                state["expect_next_at"] = expect
                state["next_check_at"] = expect
                state["backoff_level"] = 0
            save_state(state)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        except WodAuthError as exc:
            print(f"登录态错误：{exc}")
            return 2
    if args.backfill:
        try:
            result = backfill(cfg, delay=args.delay)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        except WodAuthError as exc:
            print(f"登录态错误：{exc}")
            return 2
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
