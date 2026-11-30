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
    if t.get("quoted_tweet"):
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
    return item


def fetch_account(client: TwitterApiClient, handle: str, last_seen_id: str | None,
                  since: datetime, max_pages: int = 40) -> tuple[list[dict], str | None]:
    """回看 since 后的所有内容；若漏跑多日，还要读到旧游标才可前移游标。"""
    if since.tzinfo is None:
        raise ValueError("since 必须带时区")
    collected: list[dict] = []
    seen_ids: set[str] = set()
    cursor = ""
    newest_id = last_seen_id
    for _ in range(max_pages):
        resp = client.last_tweets(handle, cursor=cursor, include_replies=True)
        status = resp.get("status")
        if (status is False or
                (isinstance(status, str) and status.lower() in ("error", "failed", "fail")) or
                resp.get("code") not in (None, 0, 200, "0", "200")):
            raise RuntimeError(f"@{handle} 接口返回失败状态: {status}, code={resp.get('code')}")
        tweets = resp.get("tweets") or []
        if not tweets:
            if resp.get("has_next_page"):
                raise RuntimeError(f"@{handle} 当前页为空但接口仍提示有下一页")
            break
        reached_boundary = False
        for t in tweets:
            tid = str(t.get("id") or "")
            created = parse_created_at(t.get("createdAt", ""))
            if not tid or not created or created.tzinfo is None:
                raise ValueError(f"@{handle} 返回缺少 ID 或有效 createdAt 的动态，停止归档")
            # 最近的帖即使已越过游标也需重读，以补收 API 延迟出现的动态；
            # 旧游标在回看窗口之外时继续翻页，避免调度延迟造成整日遗漏。
            if created < since and (not last_seen_id or tweet_id_num(tid) <= tweet_id_num(last_seen_id)):
                reached_boundary = True
                break
            if tid not in seen_ids:
                collected.append(simplify(t, classify(t)))
                seen_ids.add(tid)
            if not newest_id or tweet_id_num(tid) > tweet_id_num(newest_id):
                newest_id = tid
        if reached_boundary or not resp.get("has_next_page"):
            break
        next_cursor = resp.get("next_cursor") or ""
        if not next_cursor or next_cursor == cursor:
            raise RuntimeError(f"@{handle} 分页未结束但缺少有效下一页游标")
        cursor = next_cursor
    else:
        raise RuntimeError(f"@{handle} 达到 {max_pages} 页上限，尚未确认抓取边界；不更新游标")
    return collected, newest_id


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
        items, newest = fetch_account(client, handle, last_seen, since)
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
