"""日流程：抓取 → 按管理层动态的北京时间自然日归档 → 渲染看板。
仅写每日快照与网页，不调用任何群推送。周报仍读取 data/daily。"""
from collections import defaultdict
from datetime import date, datetime, time, timedelta

from common import (
    BEIJING, DAILY_DIR, beijing_date_key, now_beijing, read_json, save_state,
    write_json, log,
)
from fetch import parse_created_at, run_fetch
from interpret import interpret_daily, interpret_keywords
from render import render_daily, refresh_recent_daily_pages

ARCHIVE_LOOKBACK_DAYS = 14
ARCHIVE_START_DATE = date(2026, 11, 1)  # 旧版更早历史保持原状，不主动迁移。
ARCHIVE_BASIS = "created_at_beijing_day"
KINDS = ("post", "retweet", "quote", "reply")


def _item_date(item: dict) -> str:
    """使用管理层本人帖的 created_at，绝不使用 source_tweet 的发帖时间。"""
    created = parse_created_at(item.get("created_at") or "")
    if not created or created.tzinfo is None or not item.get("id"):
        raise ValueError(f"动态缺少可验证的 ID/created_at，不能归档: {item.get('id')}")
    return beijing_date_key(created)


def _load_archive_history(first_date: date, last_date: date, fetched: list[dict]) -> dict[str, dict]:
    """读取回看期旧快照；若旧运行日快照含更早日期的帖，连目的日一并读取。

    读取是只读的；超过范围或碰到无法判定时间的旧记录时整体停止，避免丢帖。
    """
    archived = sorted(p.stem for p in DAILY_DIR.glob("*.json")
                      if ARCHIVE_START_DATE.isoformat() <= p.stem <= last_date.isoformat())
    # 超过 API 完整回看窗口的漏跑期不能凭有限抓取断言“没有动态”。
    if archived and archived[-1] < (first_date - timedelta(days=1)).isoformat():
        raise RuntimeError("日归档缺口已超出完整回看窗口；停止自动生成空快照，请人工核对")
    # 窗口内每个缺失自然日都要建档，包括两份已有快照之间的空白日期。
    pending = set()
    cursor = first_date
    while cursor <= last_date:
        pending.add(cursor.isoformat())
        cursor += timedelta(days=1)
    for acc in fetched:
        for item in acc["items"]:
            actual = _item_date(item)
            if ARCHIVE_START_DATE.isoformat() <= actual <= last_date.isoformat():
                pending.add(actual)
    history: dict[str, dict] = {}
    while pending:
        if len(history) + len(pending) > 90:
            raise RuntimeError("待整理的历史日期超过 90 天；停止自动迁移，请先核对正式快照")
        key = pending.pop()
        if key in history:
            continue
        snap = read_json(DAILY_DIR / f"{key}.json")
        if snap is None:
            history[key] = {}
            continue
        if snap.get("date") != key:
            raise ValueError(f"快照 {key} 的内部日期不一致，停止自动迁移")
        history[key] = snap
        for acc in snap.get("accounts", []):
            for item in acc.get("items", []):
                actual = _item_date(item)
                if actual < ARCHIVE_START_DATE.isoformat():
                    continue  # 11/1 前的帖子不作为新口径历史归档输入。
                if actual > last_date.isoformat():
                    raise ValueError(f"{key} 快照中含尚未结束的 {actual} 动态，停止自动迁移")
                if actual not in history:
                    pending.add(actual)
    return history


def _merge_item(existing: dict | None, incoming: dict) -> dict:
    merged = {**(existing or {}), **incoming}
    # 重读 API 时更新互动量和原文，但不能丢掉之前已翻译的中文。
    if existing and existing.get("text_zh") and not incoming.get("text_zh"):
        merged["text_zh"] = existing["text_zh"]
    return merged


def build_archive_updates(fetched: list[dict], history: dict[str, dict],
                          completed_date: date, generated_at: str,
                          topic_builder=None) -> dict[str, dict]:
    """无写入地重分桶并按账号+管理层帖 ID 去重，返回需覆盖的每日快照。"""
    completed_key = completed_date.isoformat()
    account_info = {a["handle"]: a for a in fetched}
    buckets: dict[str, dict[str, dict[str, dict]]] = defaultdict(lambda: defaultdict(dict))

    for original_date in sorted(history):
        for acc in history[original_date].get("accounts", []):
            handle = acc["handle"]
            account_info.setdefault(handle, acc)
            for item in acc.get("items", []):
                actual = _item_date(item)
                if actual < ARCHIVE_START_DATE.isoformat():
                    continue
                if actual > completed_key or actual not in history:
                    raise ValueError(f"{original_date} 中的 {item['id']} 无可写入的目标日 {actual}")
                key = str(item["id"])
                buckets[actual][handle][key] = _merge_item(buckets[actual][handle].get(key), item)

    # API 最新记录最后合并，保留已有译文，并在互动数据变化时更新该帖。
    for acc in fetched:
        handle = acc["handle"]
        for item in acc["items"]:
            actual = _item_date(item)
            if actual < ARCHIVE_START_DATE.isoformat() or actual > completed_key:
                continue  # 旧口径切换前或当天未结束的帖子都不提前写入日报。
            key = str(item["id"])
            if actual not in history:
                raise ValueError(f"抓取结果 {item['id']} 无可写入的目标日 {actual}")
            buckets[actual][handle][key] = _merge_item(buckets[actual][handle].get(key), item)

    updates = {}
    for key in sorted(history):
        previous = history[key]
        old_accounts = {a["handle"]: a for a in previous.get("accounts", [])}
        accounts = []
        for handle, info in account_info.items():
            items = list(buckets[key][handle].values())
            items.sort(key=lambda it: (parse_created_at(it["created_at"]), str(it["id"])), reverse=True)
            counts = {kind: sum(it["kind"] == kind for it in items) for kind in KINDS}
            old = old_accounts.get(handle, {})
            account = {
                "handle": handle,
                "name": info.get("name") or old.get("name") or handle,
                "counts": counts,
                "items": items,
                "topic": old.get("topic", ""),
            }
            if items != old.get("items", []) or not previous:
                # 旧话题是运行日内容的概括；帖子换日后必须重算而非照搬。
                (topic_builder or interpret_daily)({"accounts": [account]})
            accounts.append(account)
        daily = {
            **previous,
            "date": key,
            "generated_at": generated_at,
            "archive_basis": ARCHIVE_BASIS,
            "accounts": accounts,
        }
        if key == completed_key or daily["accounts"] != previous.get("accounts") or previous.get("archive_basis") != ARCHIVE_BASIS:
            updates[key] = daily
    return updates


def _collect_window_texts(accounts_today, today_key, days=30, max_per_acc=12, max_chars=160):
    """采集本期与历史快照的文本供关键词提炼，不重复读取本期快照。"""
    texts = {a["handle"]: [] for a in accounts_today}
    for acc in accounts_today:
        for item in acc["items"]:
            text = (item.get("text_zh") or item.get("text") or "")[:max_chars]
            if text:
                texts[acc["handle"]].append(text)
    files = sorted(DAILY_DIR.glob("*.json"), reverse=True)[:days]
    for path in files:
        if path.stem == today_key:
            continue
        snap = read_json(path)
        for acc in (snap or {}).get("accounts", []):
            handle = acc.get("handle")
            if handle in texts:
                for item in acc.get("items", []):
                    text = (item.get("text_zh") or item.get("text") or "")[:max_chars]
                    if text:
                        texts[handle].append(text)
    return {handle: values[:max_per_acc] for handle, values in texts.items()}


def main(now: datetime | None = None):
    current = (now or now_beijing()).astimezone(BEIJING)
    completed = current.date() - timedelta(days=1)
    if completed < ARCHIVE_START_DATE:
        raise ValueError("尚未到达新口径起始日，拒绝修改早于 2026-11-01 的历史")
    first_date = max(ARCHIVE_START_DATE, completed - timedelta(days=ARCHIVE_LOOKBACK_DAYS - 1))
    since = datetime.combine(first_date, time.min, tzinfo=BEIJING)
    log.info("=== 北京时间 %s 日归档开始（回看 %s 起） ===", completed, first_date)

    # 抓取失败、分页未完或无法确定日期时不写快照；绝不把失败当无更新。
    result = run_fetch(since=since)
    history = _load_archive_history(first_date, completed, result["accounts"])
    updates = build_archive_updates(result["accounts"], history, completed, current.isoformat())

    # 先保存所有归档，随后修复页面导航。周报读取这些 JSON 的格式保持不变。
    for key, daily in updates.items():
        write_json(DAILY_DIR / f"{key}.json", daily)
        log.info("已保存北京时间 %s 快照", key)
    target = updates[completed.isoformat()]
    keywords = interpret_keywords(_collect_window_texts(target["accounts"], target["date"]))
    if keywords:
        target["keywords"] = keywords
        write_json(DAILY_DIR / f"{target['date']}.json", target)
    refresh_recent_daily_pages(days=31)
    render_daily(target, update_index=True)
    # 最后提交游标：若保存或渲染失败，下一次仍可重抓并按 ID 合并。
    save_state(result["next_state"])
    log.info("=== 北京时间 %s 日归档完成（%d 个日期更新），未执行群推送 ===", completed, len(updates))


if __name__ == "__main__":
    main()
