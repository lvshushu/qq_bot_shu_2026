# -*- coding: utf-8 -*-
"""WoD 战报定时推送与群指令。

调度模型：
- 锚点 `expect_next_at` = 最近战报真实时间 + 7h01m，是唯一的排期基准；
  锚点前 1.5 小时读一次页面 `next_dungeon` 倒计时把锚点收到分钟级；
- 检查点一律由锚点推导（`_arm`）：异常退避、抓取耗时、机器人停机重启
  都不会把锚点改成“此刻 + 周期”，因此推送时间不会随中断累积偏移；
- 投递游标 `last_pushed_id` 与抓取游标分离，抓完没发出去的下轮补发，发成功才推进；
- 每轮只 GET 一次列表页，只有新 report_id 才抓详情；
- 已归档战报只读本地，历史指令不产生网络请求。

转发模型：
- 与 core/draw_handler.py 的出图回执一致：send_forward_msg + node 列表；
- 统计表 / 获得物品用截图；详细战报放入嵌套 node（content 项 type=node），
  内层每层/每片一张长截图；
- 过长截图按高度切片，内层节点数或总容量超限时自动拆成多张卡片（source 带 1/N）。
"""
from __future__ import annotations

import re
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from services import wod_fetcher as wf

CYCLE_SECONDS = wf.CYCLE_SECONDS
NODE_NAME = "旅鼠"
NODE_UIN = ""

_started = False
_fetch_lock = threading.Lock()
_state_lock = threading.Lock()
_MAX_PUSH_FAILS = 5
# 锚点前 1.5 小时来读一次页面倒计时，把 7h01m 模型收到分钟级
COUNTDOWN_LEAD_SECONDS = 5400
# 倒计时与模型值相差超过这个范围就不采信（H:MM:SS 与 MM:SS 写法有歧义）
COUNTDOWN_AGREE_SECONDS = 45 * 60


def _file_url(path: Path) -> str:
    p = str(Path(path).resolve())
    if p.startswith("file://"):
        return p
    return "file://" + p.replace("\\", "/")


def _image_chunks(path: Path, max_height: int) -> list[tuple[Path, int, int]]:
    """把过长截图按高度切片；返回 [(文件, 序号, 总数)]。"""
    try:
        from PIL import Image
        with Image.open(path) as im:
            width, height = im.size
            if max_height <= 0 or height <= max_height:
                return [(path, 1, 1)]
            cache = path.parent / "_chunks"
            cache.mkdir(parents=True, exist_ok=True)
            total = (height + max_height - 1) // max_height
            out = []
            for i in range(total):
                top = i * max_height
                bottom = min(height, top + max_height)
                part = cache / f"{path.stem}_part{i + 1}{path.suffix}"
                if (not part.exists()) or part.stat().st_mtime < path.stat().st_mtime:
                    im.crop((0, top, width, bottom)).save(part)
                out.append((part, i + 1, total))
            return out
    except Exception:
        return [(path, 1, 1)]


def _outer_entries(meta: dict[str, Any],
                   cfg: dict[str, Any]) -> list[tuple[str, Any, str, int]]:
    """统计表 + 获得物品：放在卡片最前面。"""
    report_id = int(meta.get("report_id") or 0)
    base = Path(meta.get("archive_dir") or (wf.REPORTS_DIR / str(report_id)))
    date = str(meta.get("date") or "")
    dungeon = str(meta.get("dungeon") or "")
    max_height = int(cfg.get("max_image_height") or 8000)
    entries: list[tuple[str, Any, str, int]] = []

    stats = base / "stats.png"
    if stats.exists():
        for path, i, total in _image_chunks(stats, max_height):
            label = "统计表" if total == 1 else f"统计表 · {i}/{total}"
            entries.append(("image", path, label, path.stat().st_size))
        if entries:
            kind, payload, label, size = entries[0]
            entries[0] = (kind, payload,
                          f"{label} | {date} - {dungeon}".rstrip(" -"), size)

    items_png = base / "items.png"
    if items_png.exists():
        for path, i, total in _image_chunks(items_png, max_height):
            label = "获得物品" if total == 1 else f"获得物品 · {i}/{total}"
            entries.append(("image", path, label, path.stat().st_size))
    else:
        items_txt = base / "items.txt"
        if items_txt.exists():
            text = items_txt.read_text(encoding="utf-8").strip()
            if text:
                entries.append(("text", text, "", len(text.encode("utf-8"))))
    return entries


def _detail_entries(meta: dict[str, Any],
                    cfg: dict[str, Any]) -> list[tuple[str, Any, str, int]]:
    """详细战报：每层/每片一张图，作为嵌套节点的内层 node。"""
    report_id = int(meta.get("report_id") or 0)
    base = Path(meta.get("archive_dir") or (wf.REPORTS_DIR / str(report_id)))
    max_height = int(cfg.get("max_image_height") or 8000)
    entries: list[tuple[str, Any, str, int]] = []
    pages: list[tuple[int, int, Path]] = []
    for p in base.glob("detail_layer_*.png"):
        # 回合过多时同一层会分页：detail_layer_5.png / detail_layer_5_page2.png
        m = re.match(r"detail_layer_(\d+)(?:_page(\d+))?\.png$", p.name)
        if m:
            pages.append((int(m.group(1)), int(m.group(2) or 1), p))
    for n, page_no, p in sorted(pages, key=lambda x: (x[0], x[1])):
        label = f"详细战报 · 层 {n}" + (f" · 第 {page_no} 页" if page_no > 1 else "")
        for path, i, total in _image_chunks(p, max_height):
            entries.append(("image", path,
                            label if total == 1 else f"{label} · {i}/{total}",
                            path.stat().st_size))
    return entries


def _node_uin(b_s):
    try:
        cfg = b_s.read_data("data/config.json") or {}
        return str(cfg.get("bot_qq") or NODE_UIN)
    except Exception:
        return NODE_UIN


def _make_entry_node(b_s: Any, entry: tuple[str, Any, str, int]) -> dict[str, Any]:
    kind, payload, label, _size = entry
    if kind == "image":
        chain = b_s.message_chain_make_image(_file_url(payload))
        if label:
            chain = b_s.message_chain_add_text(chain, label)
    else:
        chain = b_s.message_chain_make(str(payload))
    return b_s.make_node(NODE_NAME, _node_uin(b_s), chain)


def _split_entries(entries: list[tuple[str, Any, str, int]],
                   max_nodes: int, max_bytes: int) -> list[list[tuple[str, Any, str, int]]]:
    cards = []
    current = []
    size = 0
    for entry in entries:
        e_size = int(entry[3] or 0)
        if current and (len(current) >= max_nodes or size + e_size > max_bytes):
            cards.append(current)
            current = []
            size = 0
        current.append(entry)
        size += e_size
    if current:
        cards.append(current)
    return cards or [[]]


def build_cards(b_s: Any, meta: dict[str, Any],
                cfg: Optional[dict[str, Any]] = None) -> list[list[dict[str, Any]]]:
    """构造一张或多张合并转发卡片；详细战报放在嵌套 node 里。

    外层：统计表 / 获得物品；详细战报的每层（或每片）作为嵌套 node 的
    content 项（type=node）。内层节点数或体积超限时拆成多张卡片。
    """
    cfg = cfg or wf.load_config()
    max_nodes = max(1, int(cfg.get("max_nodes_per_card") or 20))
    max_bytes = max(1, int(cfg.get("max_card_mb") or 15)) * 1024 * 1024
    outer = _outer_entries(meta, cfg)
    details = _detail_entries(meta, cfg)
    outer_nodes = [_make_entry_node(b_s, e) for e in outer]
    outer_size = sum(int(e[3] or 0) for e in outer)
    if not details:
        return [outer_nodes] if outer_nodes else []

    # 第一张卡要扣掉统计表/获得物品的体积；所有详情组用同一保守预算
    detail_budget = max(1, max_bytes - outer_size)
    groups = _split_entries(details, max_nodes, detail_budget)
    cards: list[list[dict[str, Any]]] = []
    for i, group in enumerate(groups):
        inner = [_make_entry_node(b_s, e) for e in group]
        nested = b_s.make_node_nested(NODE_NAME, _node_uin(b_s), inner)
        nodes = list(outer_nodes) if i == 0 else []
        nodes.append(nested)
        cards.append(nodes)
    return cards


def build_nodes(b_s: Any, meta: dict[str, Any],
                cfg: Optional[dict[str, Any]] = None) -> list[dict[str, Any]]:
    """兼容旧调用：返回第一张卡片。"""
    cards = build_cards(b_s, meta, cfg)
    return cards[0] if cards else []


def send_report(b_s: Any, message_type: str, target_id: int,
                meta: dict[str, Any],
                cfg: Optional[dict[str, Any]] = None) -> list[Any]:
    cards = build_cards(b_s, meta, cfg)
    if not cards:
        return []
    source = "WoD战报"
    if meta.get("group_name"):
        source += f" · {meta['group_name']}"
    if meta.get("dungeon"):
        source += f" · {meta['dungeon']}"
    responses = []
    for i, nodes in enumerate(cards):
        title = source if len(cards) == 1 else f"{source}（{i + 1}/{len(cards)}）"
        responses.append(b_s.send_forward_msg(message_type, int(target_id), nodes,
                                              source=title))
        if i + 1 < len(cards):
            time.sleep(1.0)
    return responses


def _target_groups(b_s: Any) -> list[int]:
    try:
        cfg = b_s.read_data("data/group/config.json")
    except Exception:
        return []
    groups = ((cfg.get("功能") or {}).get("WOD战报") or [])
    out = []
    for g in groups:
        try:
            out.append(int(g))
        except Exception:
            continue
    return out


def _send_text(b_s: Any, is_group: bool, target_id: int, text: str) -> Any:
    chain = b_s.message_chain_make(text)
    if is_group:
        return b_s.sendmessage_group(int(target_id), chain)
    return b_s.sendmeassage_friend(int(target_id), chain)


def _sync_locked(cfg: dict[str, Any], state: dict[str, Any],
                 logger: Any = None) -> dict[str, Any]:
    """串行化抓取，并把 Playwright 关在一次性线程里。

    sync_playwright 绑定调用线程：线程内一旦残留未关闭的事件循环，之后每次
    start() 都会报 "inside the asyncio loop"，功能就此永久失效。每次抓取换个
    新线程，遗留状态随线程一起丢弃；定时器与群指令同时触发时仍只允许一个会话。
    """
    with _fetch_lock:
        box: dict[str, Any] = {}

        def _run() -> None:
            try:
                box["result"] = wf.sync_new(cfg, state, logger)
            except BaseException as exc:      # 原样抛回调用线程
                box["error"] = exc
                box["tb"] = exc.__traceback__

        worker = threading.Thread(target=_run, name="wod-fetch", daemon=True)
        worker.start()
        worker.join()
        if "error" in box:
            raise box["error"].with_traceback(box["tb"])
        return box["result"]


def _save_state(state: dict[str, Any]) -> None:
    # 定时器和群指令都会读写同一份 state，落盘要互斥，否则后写的会盖掉游标
    with _state_lock:
        wf.save_state(state)


def _advance_state(state: dict[str, Any], reports: list[dict[str, Any]],
                   archived: dict[int, dict[str, Any]],
                   now: float) -> Optional[dict[str, Any]]:
    """推进抓取游标，并用战报的真实时刻重锚下一次预期时间。"""
    cursor = int(state.get("last_report_id") or 0)
    above = sorted(
        [r for r in reports if int(r.get("report_id") or 0) > cursor],
        key=lambda r: int(r.get("report_id") or 0),
    )
    if not above or not all(int(r["report_id"]) in archived for r in above):
        return None
    top = above[-1]
    rid = int(top["report_id"])
    prev_ts = wf._to_epoch(state.get("last_report_at"))
    state["last_report_id"] = rid
    ts = _report_ts(archived.get(rid) or {}, top, now, prev_ts)
    if ts is not None:
        state["last_report_at"] = datetime.fromtimestamp(ts).isoformat(timespec="seconds")
    _roll_expect(state, now, ts)
    return top


def _expect_at(state: dict[str, Any]) -> Optional[float]:
    """下一场战报的预期时刻（epoch 秒）。"""
    try:
        value = float(state["expect_next_at"])
        if value > 0:
            return value
    except (KeyError, TypeError, ValueError):
        pass
    prev = wf._to_epoch(state.get("last_report_at"))
    return None if prev is None else prev + CYCLE_SECONDS


def _roll_expect(state: dict[str, Any], now: float,
                 report_ts: Optional[float]) -> float:
    """锚点只按周期前进。

    用“此刻 + 周期”重锚会把一次停机、一次重试或一段耗时的抓取永久写进调度，
    下一轮就整体后移；真实战报时刻缺失时退回上一场战报时间 + 周期。
    """
    base = report_ts if report_ts is not None else wf._to_epoch(state.get("last_report_at"))
    expect = base + CYCLE_SECONDS if base is not None else now + CYCLE_SECONDS
    while expect <= now:
        expect += CYCLE_SECONDS
    state["expect_next_at"] = expect
    return expect


def _refine_expect(state: dict[str, Any], now: float, countdown: Any,
                   tol: float) -> None:
    """页面倒计时（距下一场地城）比 7h01m 模型准，采纳它把锚点收到分钟级。

    倒计时只有 H:MM:SS / HH:MM 两种写法，短值存在 MM:SS 歧义；用模型值做仲裁，
    偏差超过 tol 就不采信，宁可用回模型也不把锚点甩到错误的时刻。
    """
    left = wf.parse_countdown(str(countdown or ""))
    base = _expect_at(state)
    if left is None or base is None:
        return
    cand = now + left
    if cand <= now or abs(cand - base) > tol:
        return
    state["expect_next_at"] = cand


def _window_poll(cfg: dict[str, Any]) -> int:
    return int(cfg.get("window_poll_sec") or 120)


def _tolerance(cfg: dict[str, Any]) -> int:
    return int(cfg.get("poll_tolerance_sec") or 300)


def _arm(state: dict[str, Any], cfg: dict[str, Any], now: float,
         retry: Optional[float] = None) -> None:
    """下一次检查点一律由锚点推导：绝不晚于锚点，也不会把锚点后移。

    retry 是“最迟这么多秒后再来”的上限，用于异常重试和未完成的补发；不传就完全
    按锚点节奏走（锚点前只来读一次倒计时，锚点后到窗口尾按 window_poll 盯梢）。
    """
    expect = _expect_at(state)
    if expect is None:
        # 还没有锚点（首次启用/脏 state）：完全按重试间隔走
        state["next_check_at"] = now + (retry if retry is not None else 60.0)
        return
    lead = int(cfg.get("countdown_lead_sec") or COUNTDOWN_LEAD_SECONDS)
    if now < expect - lead:
        slot = expect - lead            # 锚点前只来读一次倒计时
    elif now < expect:
        slot = expect
    elif now <= expect + _tolerance(cfg):
        slot = now + _window_poll(cfg)   # 战报随时可能出现，短间隔盯梢
    else:
        slot = now + (retry if retry is not None else _window_poll(cfg))
    if retry is not None:
        slot = min(slot, now + retry)
    state["next_check_at"] = max(slot, now + 15.0)


def _in_window(state: dict[str, Any], cfg: dict[str, Any], now: float) -> bool:
    expect = _expect_at(state)
    return bool(expect) and now <= expect + _tolerance(cfg)


def _next_backoff(state: dict[str, Any], cfg: dict[str, Any]) -> float:
    level = int(state.get("backoff_level") or 0)
    delays = cfg.get("backoff_sec") or [900, 1800, 7200]
    state["backoff_level"] = level + 1
    return float(delays[min(level, len(delays) - 1)])


def _report_ts(meta: dict[str, Any], row: dict[str, Any], now: float,
               prev_ts: Optional[float]) -> Optional[float]:
    """战报真实时刻，带合理性校验。

    未来时刻、早于上一场、或超过 3 天的标签（相对日期跨天误判的典型症状）一律
    不采信，否则一条误解析的日期会把锚点整体推走一天。
    """
    if prev_ts is not None and prev_ts > now:
        prev_ts = None            # 锚点已被脏数据推到未来：放弃单调性校验，先自愈
    for dt in (wf.meta_report_time(meta) if meta else None,
               wf.parse_display_time(str(row.get("date") or ""))):
        if dt is None:
            continue
        ts = dt.timestamp()
        if ts > now + 120 or ts < now - 3 * 86400:
            continue
        if prev_ts is not None and ts < prev_ts - 1:
            continue
        return ts
    return None


def _archived_map() -> dict[int, dict[str, Any]]:
    out: dict[int, dict[str, Any]] = {}
    for meta in wf.list_archived():
        try:
            out[int(meta.get("report_id") or 0)] = meta
        except (TypeError, ValueError):
            continue
    return out


def _pending_ids(state: dict[str, Any], reports: list[dict[str, Any]],
                 archived: dict[int, dict[str, Any]],
                 cfg: dict[str, Any]) -> list[int]:
    cursor = int(state.get("last_pushed_id") or 0)
    ids = sorted(int(r["report_id"]) for r in reports
                 if int(r.get("report_id") or 0) > cursor
                 and int(r.get("report_id") or 0) in archived)
    limit = int(cfg.get("max_new_per_run") or 5)
    return ids[:limit] if limit > 0 else ids


def _deliver(b_s: Any, state: dict[str, Any], reports: list[dict[str, Any]],
             archived: dict[int, dict[str, Any]], cfg: dict[str, Any],
             logger: Any) -> list[int]:
    """投递未推送过的战报，返回仍待投递的编号。

    投递游标独立于抓取游标：抓取后崩溃、协议还没连上、或有人手动发过“战报”，
    都不会让这条战报被游标跳过而永久漏发。
    """
    pending = _pending_ids(state, reports, archived, cfg)
    if not pending:
        state["push_fails"] = 0
        return []
    groups = _target_groups(b_s)
    for rid in pending:
        meta = archived[rid]
        failed = False
        for gid in groups:
            try:
                responses = send_report(b_s, "group", gid, meta)
                bad = [r for r in (responses or [])
                       if not r or (isinstance(r, dict) and r.get("retcode") != 0)]
                if not responses or bad:
                    failed = True
                    if logger:
                        logger.error(f"WoD 战报推送返回异常 #{rid} group={gid}: {responses}")
            except Exception as exc:
                failed = True
                if logger:
                    logger.exception(f"WoD 战报推送失败 group={gid}", exc)
        if failed:
            fails = int(state.get("push_fails") or 0) + 1
            state["push_fails"] = fails
            if fails < _MAX_PUSH_FAILS:
                return [i for i in pending if i >= rid]
            if logger:
                logger.error(f"WoD 战报 #{rid} 连续 {fails} 次投递失败，跳过")
        else:
            state["push_fails"] = 0
        state["last_pushed_id"] = rid
        if logger:
            logger.info(f"WoD 战报{'已投递' if groups else '已归档（无目标群）'} "
                        f"#{rid} {meta.get('dungeon', '')} -> {groups}")
    return []


def tick(b_s: Any, logger: Any = None) -> None:
    cfg = wf.load_config()
    if not cfg.get("enable"):
        return
    state = wf.load_state()
    now = time.time()
    if "last_pushed_id" not in state:
        # 升级兼容：没有投递游标时对齐抓取游标，避免一次喷出历史战报
        state["last_pushed_id"] = int(state.get("last_report_id") or 0)
    next_at = float(state.get("next_check_at") or 0)
    if next_at and now < next_at:
        return

    try:
        result = _sync_locked(cfg, state, logger)
    except wf.WodAuthError as exc:
        now = time.time()
        if logger:
            logger.error(f"WoD 登录态失效：{exc}")
        state["backoff_level"] = 0
        # 登录态坏了要人来修，短间隔重试只是白烧会话；一小时后再探一次
        state["next_check_at"] = now + 3600
        _save_state(state)
        return
    except Exception as exc:
        now = time.time()       # 抓取可能耗时数分钟，排期必须用刷新后的时刻
        if logger:
            logger.exception("WoD 战报抓取失败", exc)
        step = _window_poll(cfg) if _in_window(state, cfg, now) else _next_backoff(state, cfg)
        _arm(state, cfg, now, step)
        _save_state(state)
        return

    now = time.time()
    reports = result.get("reports") or []
    if result.get("first_run"):
        # 首次启用只建立基线，不补发历史战报
        state["last_pushed_id"] = int(state.get("last_report_id") or 0)
        state["backoff_level"] = 0
        _roll_expect(state, now, None)
        _refine_expect(state, now, result.get("next_dungeon"), COUNTDOWN_AGREE_SECONDS)
        _arm(state, cfg, now)
        _save_state(state)
        if logger:
            logger.info("WoD 首次基线已建立，本轮不推送历史战报")
        return

    archived = _archived_map()
    remaining = _deliver(b_s, state, reports, archived, cfg, logger)
    now = time.time()           # 多张卡片之间含 sleep，同样会拖过原始时刻
    top = _advance_state(state, reports, archived, now)
    if top or remaining or result.get("fetched"):
        state["backoff_level"] = 0
    _refine_expect(state, now, result.get("next_dungeon"), COUNTDOWN_AGREE_SECONDS)
    if remaining:
        _arm(state, cfg, now, _window_poll(cfg))
    elif top or result.get("fetched") or _in_window(state, cfg, now):
        _arm(state, cfg, now)
    else:
        _arm(state, cfg, now, _next_backoff(state, cfg))
    _save_state(state)


def _loop(b_s: Any, logger: Any = None) -> None:
    if logger:
        logger.info("WoD 战报调度线程已启动")
    while True:
        try:
            tick(b_s, logger)
        except Exception as exc:
            if logger:
                logger.exception("WoD 调度循环异常", exc)
        time.sleep(30)


def _recover_schedule(logger: Any = None) -> None:
    """重启自愈：停机前的退避档位和排期都不再作数，开机立即对齐锚点。"""
    state = wf.load_state()
    state["backoff_level"] = 0
    state["push_fails"] = 0
    if "last_pushed_id" not in state:
        state["last_pushed_id"] = int(state.get("last_report_id") or 0)
    # 立即检查一次：补发停机期间的战报，顺便用页面倒计时重锚下一次
    state["next_check_at"] = 0
    _save_state(state)
    expect = _expect_at(state)
    if logger and expect:
        logger.info("WoD 调度恢复：锚点 "
                    f"{datetime.fromtimestamp(expect).strftime('%m-%d %H:%M')}")


def start_scheduler(b_s: Any = None, logger: Any = None) -> Optional[threading.Thread]:
    global _started
    if _started:
        return None
    _started = True
    try:
        _recover_schedule(logger)
    except Exception as exc:
        if logger:
            logger.exception("WoD 调度恢复失败", exc)
    t = threading.Thread(target=_loop, args=(b_s, logger), daemon=True,
                         name="wod-reporter")
    t.start()
    return t


def handle_command(b_s: Any, logger: Any, is_group: bool, target_id: int,
                   raw: str) -> bool:
    text = (raw or "").strip()
    if not text.startswith("战报"):
        return False

    m = re.match(r"^战报[. ]列表(?:\s+(\d+))?$", text)
    if m:
        limit = int(m.group(1) or 20)
        _send_text(b_s, is_group, target_id, wf.format_list_text(limit))
        return True
    if text in ("战报.状态", "战报 状态"):
        _send_text(b_s, is_group, target_id,
                   wf.format_status_text(wf.load_config(), wf.load_state()))
        return True

    if text == "战报":
        cfg = wf.load_config()
        state = wf.load_state()
        result: dict[str, Any] = {}
        try:
            result = _sync_locked(cfg, state, logger)
        except wf.WodAuthError as exc:
            if logger:
                logger.error(f"WoD 登录态失效：{exc}")
        except Exception as exc:
            if logger:
                logger.exception("WoD 战报实时检查失败", exc)
        # 只推进抓取游标：手动查一次不该改动定时器排期，也不占用自动投递游标
        _advance_state(state, result.get("reports") or [], _archived_map(), time.time())
        _save_state(state)
        archived = wf.list_archived()
        if not archived:
            _send_text(b_s, is_group, target_id,
                       "暂无归档战报。请检查 data/config.json 的 wod.auth 登录态。")
            return True
        send_report(b_s, "group" if is_group else "private", target_id, archived[0])
        return True

    arg = text[len("战报"):].strip(" .")
    if not arg:
        return True
    archived = wf.list_archived()
    meta = None
    if arg.isdigit():
        n = int(arg)
        if len(arg) <= 3 and 1 <= n <= len(archived):
            meta = archived[n - 1]
        else:
            meta = next((m for m in archived
                         if int(m.get("report_id") or 0) == n), None)
    if not meta:
        _send_text(b_s, is_group, target_id, f"未归档：{arg}")
        return True
    send_report(b_s, "group" if is_group else "private", target_id, meta)
    return True
