"""抓取：按北京时间日期回看，并用游标补偿延迟运行。"""
from datetime import datetime

from common import (
    TwitterApiClient, load_accounts, load_state, log,
)

# X 的 createdAt 形如 "Tue Jul 22 05:12:33 +0000 2026"
TW_FMT = "%a %b %d %H:%M:%S %z %Y"


def parse_created_at(s: str) -> datetime | None:
    try:
        return datetime.strptime(s, TW_FMT)
    except Exception:
        try:
            return datetime.fromisoformat(s.replace("Z", "+00:00"))
        except Exception:
            return None


def classify(t: dict) -> str:
    """原创 / 转发 / 引用。"""
    if t.get("retweeted_tweet"):
        return "retweet"
    if t.get("quoted_tweet") or t.get("isQuote"):
        return "quote"
    if t.get("isReply"):
        return "reply"
    return "post"


def tweet_id_num(value: str | int | None) -> int:
    """将 X Snowflake ID 转为整数，避免 18/19 位字符串比较出错。"""
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def simplify(t: dict, kind: str) -> dict:
    """精简保留报告/看板所需字段。"""
    author = t.get("author") or {}
    item = {
        "id": t.get("id"),
        "kind": kind,
        "url": t.get("url"),
        "text": (t.get("text") or "").strip(),
        "created_at": t.get("createdAt"),
        "lang": t.get("lang"),
        "metrics": {
            "like": t.get("likeCount", 0),
            "retweet": t.get("retweetCount", 0),
            "reply": t.get("replyCount", 0),
            "quote": t.get("quoteCount", 0),
            "view": t.get("viewCount", 0),
        },
        "author_handle": author.get("userName"),
    }
    # 转发/引用带上被转发/引用原文的关键信息
    for key, dst in (("retweeted_tweet", "source_tweet"), ("quoted_tweet", "source_tweet")):
        src = t.get(key)
        if isinstance(src, dict):
            src_author = src.get("author") or {}
            item[dst] = {
                "handle": src_author.get("userName"),
                "text": (src.get("text") or "").strip(),
                "url": src.get("url"),
            }
            break  # 转发优先保留被转来源，不能被引用对象覆盖。
    return item


def _fetch_timeline(client: TwitterApiClient, handle: str, last_seen_id: str | None,
                    since: datetime, include_replies: bool,
                    max_pages: int) -> tuple[list[dict], str | None]:
    """每条时间线使用自己的分页游标，不能混用 tweets 与 replies 的游标。"""
    collected: list[dict] = []
    seen_ids: set[str] = set()
    seen_cursors: set[str] = {""}
    cursor = ""
    newest_id = last_seen_id
    label = "tweets-and-replies" if include_replies else "tweets"
    for _ in range(max_pages):
        resp = client.last_tweets(handle, cursor=cursor, include_replies=include_replies)
        status = resp.get("status")
        if (status is False or
                (isinstance(status, str) and status.lower() in ("error", "failed", "fail")) or
                resp.get("code") not in (None, 0, 200, "0", "200")):
            raise RuntimeError(f"@{handle} {label} 接口返回失败状态")
        tweets = resp.get("tweets")
        if not isinstance(tweets, list):
            raise ValueError(f"@{handle} {label} 缺少 tweets 数组")
        if not tweets:
            if resp.get("has_next_page"):
                raise RuntimeError(f"@{handle} {label} 当前页为空但仍提示有下一页")
            break
        page_dates = []
        boundary_flags = []
        # 整页检查，避免旧置顶帖排在第一条时提前停止漏掉后面的新动态。
        for t in tweets:
            tid = str(t.get("id") or "")
            created = parse_created_at(t.get("createdAt", ""))
            if not tid.isdigit() or not created or created.tzinfo is None:
                raise ValueError(f"@{handle} 返回缺少有效 ID/createdAt 的动态，停止归档")
            old = created < since and (not last_seen_id or
                                       tweet_id_num(tid) <= tweet_id_num(last_seen_id))
            if not t.get("isPinned"):
                page_dates.append(created)
                boundary_flags.append(old)
            if old:
                continue
            if tid not in seen_ids:
                collected.append(simplify(t, classify(t)))
                seen_ids.add(tid)
            if not newest_id or tweet_id_num(tid) > tweet_id_num(newest_id):
                newest_id = tid
        # 仅在非置顶帖顺序可验证且页尾越过边界时，确认此时间线回看完成。
        ordered = all(a >= b for a, b in zip(page_dates, page_dates[1:]))
        reached_boundary = bool(boundary_flags and boundary_flags[-1] and ordered)
        if reached_boundary or not resp.get("has_next_page"):
            break
        next_cursor = resp.get("next_cursor") or ""
        if not isinstance(next_cursor, str) or not next_cursor or next_cursor in seen_cursors:
            raise RuntimeError(f"@{handle} {label} 分页未结束但游标缺失或循环")
        seen_cursors.add(next_cursor)
        cursor = next_cursor
    else:
        raise RuntimeError(f"@{handle} {label} 达到 {max_pages} 页上限；不更新游标")
    return collected, newest_id


def fetch_account(client: TwitterApiClient, handle: str, last_seen_id: str | None,
                  since: datetime, max_pages: int = 40,
                  fetch_replies: bool = True) -> tuple[list[dict], str | None]:
    """完整回看已启用的时间线并按外层事件 ID 合并；默认保留回复补抓。"""
    if since.tzinfo is None:
        raise ValueError("since 必须带时区")
    if max_pages < 1:
        raise ValueError("max_pages 必须大于 0")
    if not isinstance(fetch_replies, bool):
        raise ValueError("fetch_replies 必须为布尔值")
    merged: dict[str, dict] = {}
    newest_id = last_seen_id
    timelines = (False, True) if fetch_replies else (False,)
    if not fetch_replies:
        log.info("@%s: 已停用回复补抓，仅请求 tweets 主列表", handle)
    for include_replies in timelines:
        items, newest = _fetch_timeline(client, handle, last_seen_id, since,
                                       include_replies, max_pages)
        for item in items:
            key = str(item["id"])
            merged[key] = {**merged.get(key, {}), **item}
        if newest and (not newest_id or tweet_id_num(newest) > tweet_id_num(newest_id)):
            newest_id = newest
    items = sorted(merged.values(),
                   key=lambda it: (parse_created_at(it["created_at"]), tweet_id_num(it["id"])),
                   reverse=True)
    return items, newest_id


def run_fetch(since: datetime) -> dict:
    """只读取外部数据，不提交游标；由日归档完整写入后统一提交。"""
    accounts = load_accounts()
    state = load_state()
    next_state = {key: value.copy() for key, value in state.items()}
    client = TwitterApiClient()

    result = {"accounts": [], "next_state": next_state}
    for acc in accounts:
        handle = acc["handle"].lstrip("@")
        last_seen = (state.get(handle) or {}).get("last_seen_id")
        # 任一账号失败必须整体中止，不能将网络错误写成三个账号均无更新。
        items, newest = fetch_account(
            client, handle, last_seen, since,
            fetch_replies=acc.get("fetch_replies", True))
        if newest:
            next_state[handle] = {**(state.get(handle) or {}), "last_seen_id": newest}
        counts = {"post": 0, "retweet": 0, "quote": 0, "reply": 0}
        for it in items:
            counts[it["kind"]] = counts.get(it["kind"], 0) + 1
        log.info("@%s: 回看 %d 条 %s", handle, len(items), counts)
        result["accounts"].append({
            "handle": handle,
            "name": acc.get("name", handle),
            "counts": counts,
            "items": items,
        })
    return result


if __name__ == "__main__":
    raise SystemExit("请使用 run_daily.py；直接抓取不会保存日报或游标")