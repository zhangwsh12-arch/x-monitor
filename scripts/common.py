"""公共工具：配置加载、KST 时区、SocialData 客户端、路径、日志。"""
import json
import os
import sys
import time
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

# ---------- 路径 ----------
ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"
DATA_DIR = ROOT / "data"
DAILY_DIR = DATA_DIR / "daily"
WEEKLY_DIR = DATA_DIR / "weekly"
DOCS_DIR = ROOT / "docs"
TEMPLATES_DIR = ROOT / "templates"
STATE_FILE = DATA_DIR / "state.json"

for d in (DAILY_DIR, WEEKLY_DIR, DOCS_DIR):
    d.mkdir(parents=True, exist_ok=True)

# ---------- 时区 ----------
KST = timezone(timedelta(hours=9))
BEIJING = timezone(timedelta(hours=8))


def now_beijing() -> datetime:
    return datetime.now(BEIJING)


def beijing_date_key(dt: datetime) -> str:
    return dt.astimezone(BEIJING).strftime("%Y-%m-%d")


def now_kst() -> datetime:
    return datetime.now(KST)


def kst_date_key(dt: datetime | None = None) -> str:
    dt = dt or now_kst()
    return dt.astimezone(KST).strftime("%Y-%m-%d")


def kst_week_key(dt: datetime | None = None) -> str:
    dt = dt or now_kst()
    iso = dt.astimezone(KST).isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


# ---------- 日志 ----------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    stream=sys.stdout,
)
log = logging.getLogger("xmonitor")


# ---------- 配置 ----------
def load_accounts() -> list[dict]:
    with open(CONFIG_DIR / "accounts.json", "r", encoding="utf-8") as f:
        return json.load(f)["accounts"]


def load_state() -> dict:
    if STATE_FILE.exists():
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_state(state: dict) -> None:
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def read_json(path: Path) -> dict | None:
    if not path.exists():
        return None
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)


# ---------- SocialData 客户端 ----------
SOCIALDATA_BASE = "https://api.socialdata.tools"


def _socialdata_id(value) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ValueError("SocialData 返回缺少可验证的字符串/整数 ID")
    result = str(value).strip()
    if not result.isdigit() or int(result) <= 0:
        raise ValueError("SocialData 返回无效 ID")
    return result


def _socialdata_time(value: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("SocialData 动态缺少 tweet_created_at")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed = datetime.strptime(value, "%a %b %d %H:%M:%S %z %Y")
        except ValueError as exc:
            raise ValueError("SocialData 动态时间无法解析") from exc
    if parsed.tzinfo is None:
        raise ValueError("SocialData 动态时间缺少时区")
    # 保持旧内部格式；interpret.py 的年度过滤仍依赖字符串末尾的年份。
    return parsed.strftime("%a %b %d %H:%M:%S %z %Y")


class UnverifiedTimelineEventError(ValueError):
    """时间线只给出源作者对象，缺少可确认的本人事件。"""


def _socialdata_author_diagnostic(raw: dict, expected_handle: str) -> dict:
    """只记录结构与身份/时间字段，不记录正文、密钥或完整用户资料。"""
    def describe(value, depth=0):
        if isinstance(value, dict):
            result = {"keys": sorted(str(key) for key in value)}
            allowed = {"id", "id_str", "screen_name", "tweet_created_at", "created_at",
                       "type", "is_pinned", "is_quote_status", "quoted_status_id_str"}
            for key, item in value.items():
                name = str(key).lower()
                # 用户只保留身份字段，不展开位置、简介等资料。
                if key == "user":
                    if isinstance(item, dict):
                        result[key] = {field: item.get(field) for field in
                                       ("id", "id_str", "screen_name") if field in item}
                    else:
                        result[key] = {"type": type(item).__name__}
                elif key in allowed:
                    result[key] = item if isinstance(item, (str, int, float, bool, type(None))) else {"type": type(item).__name__}
                elif any(part in name for part in ("retweet", "repost", "context")) or key == "quoted_status":
                    if any(part in name for part in ("key", "token", "secret", "auth", "password", "cookie")):
                        continue
                    if depth < 4 and isinstance(item, (dict, list)):
                        result[key] = describe(item, depth + 1)
                    elif isinstance(item, (str, int, float, bool, type(None))):
                        result[key] = item
                    else:
                        result[key] = {"type": type(item).__name__}
            return result
        if isinstance(value, list):
            return {"count": len(value), "first_items": [describe(item, depth + 1) for item in value[:3]] if depth < 4 else []}
        return {"type": type(value).__name__}

    return {"expected_handle": expected_handle, "raw_structure": describe(raw)}


def normalize_socialdata_tweet(raw: dict, expected_handle: str | None = None,
                               require_event: bool = True, depth: int = 0) -> dict:
    """适配为旧抓取字段。只用外层事件 ID/时间，绝不借用被转原帖日期。"""
    if not isinstance(raw, dict) or depth > 4:
        raise ValueError("SocialData 推文结构无效或嵌套过深")
    tid = _socialdata_id(raw.get("id_str") or raw.get("id"))
    user = raw.get("user") or {}
    if not isinstance(user, dict):
        raise ValueError("SocialData 推文作者结构无效")
    handle = user.get("screen_name")
    if not isinstance(handle, str) or not handle:
        raise ValueError(f"动态 {tid} 缺少作者 screen_name")
    if expected_handle and handle.casefold() != expected_handle.casefold():
        # 仅补充诊断信息：仍然中止，不跳过异常，不伪造管理层事件。
        diagnostic = _socialdata_author_diagnostic(raw, expected_handle)
        log.error("SOCIALDATA_AUTHOR_MISMATCH_DIAGNOSTIC %s",
                  json.dumps(diagnostic, ensure_ascii=False, sort_keys=True))
        raise UnverifiedTimelineEventError(
            f"@{expected_handle} 时间线返回 @{handle} 的外层动态；"
            "无法确认管理层本人事件，停止归档")
    text = raw.get("full_text")
    if not isinstance(text, str):
        text = raw.get("text")
    if not isinstance(text, str):
        raise ValueError(f"动态 {tid} 缺少可验证的原文")
    value = raw.get("tweet_created_at")
    created_at = _socialdata_time(value) if require_event or value else None
    result = {
        "id": tid,
        "createdAt": created_at,
        "text": text,
        "url": f"https://x.com/{handle}/status/{tid}",
        "lang": raw.get("lang"),
        "author": {"userName": handle},
        "isReply": bool(raw.get("in_reply_to_status_id_str") or raw.get("in_reply_to_status_id")),
        "isQuote": bool(raw.get("is_quote_status") or raw.get("quoted_status_id_str")
                        or raw.get("quoted_status_id")),
        "isPinned": bool(raw.get("is_pinned", False)),
        "likeCount": raw.get("favorite_count") or 0,
        "retweetCount": raw.get("retweet_count") or 0,
        "replyCount": raw.get("reply_count") or 0,
        "quoteCount": raw.get("quote_count") or 0,
        "viewCount": raw.get("views_count") or 0,
    }
    for source, target in (("retweeted_status", "retweeted_tweet"),
                           ("quoted_status", "quoted_tweet")):
        nested = raw.get(source)
        if nested is not None:
            if not isinstance(nested, dict):
                raise ValueError(f"动态 {tid} 的 {source} 结构无效")
            nested_id = _socialdata_id(nested.get("id_str") or nested.get("id"))
            if source == "retweeted_status" and nested_id == tid:
                raise ValueError("转发外层 ID 等于被转原帖 ID，无法确认转发事件")
            result[target] = normalize_socialdata_tweet(
                nested, require_event=False, depth=depth + 1)
    if text.lstrip().startswith("RT @") and not result.get("retweeted_tweet"):
        raise ValueError(f"动态 {tid} 疑似转发但缺少来源对象，停止归档")
    return result


class TwitterApiClient:
    """保留旧类名和 last_tweets 接口，下游不需要改动。后端已换为 SocialData。"""
    def __init__(self, api_key: str | None = None):
        self.api_key = api_key or os.getenv("SOCIALDATA_API_KEY", "")
        self.session = None
        self._user_ids: dict[str, str] = {}
        self._retweet_recovery: dict[str, dict[str, dict[str, dict]]] = {}

    def _get(self, path: str, params: dict) -> dict:
        if not self.api_key:
            raise RuntimeError("缺少 SOCIALDATA_API_KEY，请在 GitHub Actions Secrets 中配置")
        import requests
        if self.session is None:
            self.session = requests.Session()
        url = f"{SOCIALDATA_BASE}{path}"
        headers = {"Authorization": f"Bearer {self.api_key}", "Accept": "application/json"}
        messages = {
            401: "SocialData 鉴权失败，请检查 SOCIALDATA_API_KEY",
            402: "SocialData 余额不足；请检查余额或申请演示额度，不会生成空日报",
            403: "SocialData 拒绝访问，账号可能受保护或没有访问权限",
            404: "SocialData 未找到目标账号或资源",
            410: "SocialData 返回永久不可用状态，停止重试",
            422: "SocialData 请求参数验证失败",
        }
        for attempt in range(5):
            try:
                response = self.session.get(url, headers=headers, params=params, timeout=20)
            except requests.RequestException as exc:
                if attempt == 4:
                    raise RuntimeError("SocialData 网络请求连续失败，停止归档") from exc
                delay = 2 ** (attempt + 1)
                log.warning("SocialData 网络请求失败 %s，%ss 后重试", path, delay)
                time.sleep(delay)
                continue
            status = response.status_code
            if status == 429 or 500 <= status <= 599:
                if attempt == 4:
                    raise RuntimeError(f"SocialData HTTP {status} 重试耗尽，停止归档")
                delay = 2 ** (attempt + 1)
                log.warning("SocialData HTTP %s，%ss 后重试（第 %d 次）", status, delay, attempt + 1)
                time.sleep(delay)
                continue
            if not 200 <= status < 300:
                raise RuntimeError(messages.get(status, f"SocialData HTTP {status}，停止归档"))
            try:
                data = response.json()
            except ValueError as exc:
                raise RuntimeError("SocialData 返回非 JSON 内容，停止归档") from exc
            if not isinstance(data, dict):
                raise RuntimeError("SocialData 返回非对象 JSON，停止归档")
            business_status = data.get("status")
            if business_status is False or (isinstance(business_status, str) and
                    business_status.lower() in ("error", "failed", "fail")):
                raise RuntimeError("SocialData 返回失败业务状态，停止归档")
            return data
        raise RuntimeError("SocialData 请求未成功，停止归档")

    def _user_id(self, user_name: str) -> str:
        name = user_name.lstrip("@")
        key = name.casefold()
        if key not in self._user_ids:
            if not name or not all(c.isascii() and (c.isalnum() or c == "_") for c in name):
                raise ValueError("账号用户名无效")
            profile = self._get(f"/twitter/user/{name}", {})
            returned = profile.get("screen_name")
            if not isinstance(returned, str) or returned.casefold() != key:
                raise ValueError("SocialData 返回的账号身份与请求不一致")
            self._user_ids[key] = _socialdata_id(profile.get("id_str") or profile.get("id"))
        return self._user_ids[key]

    def _load_verified_retweet_recovery(self, name: str) -> dict[str, dict[str, dict]]:
        """补查原生转推。搜索窗口有限，只恢复已找到的真实事件，不证明没有更新。"""
        cache_key = name.casefold()
        if cache_key in self._retweet_recovery:
            return self._retweet_recovery[cache_key]
        query = f"from:{name} filter:nativeretweets"
        cursor = ""
        seen_cursors = {""}
        matches: dict[str, dict[str, dict]] = {}
        max_pages = 5
        for page in range(max_pages):
            params = {"query": query, "type": "Latest"}
            if cursor:
                params["cursor"] = cursor
            response = self._get("/twitter/search", params)
            tweets = response.get("tweets")
            if not isinstance(tweets, list) or "next_cursor" not in response:
                raise ValueError(f"@{name} 转推补查响应缺少 tweets/next_cursor，停止归档")
            next_cursor = response["next_cursor"]
            if next_cursor is not None and not isinstance(next_cursor, str):
                raise ValueError(f"@{name} 转推补查游标类型无效，停止归档")
            next_cursor = next_cursor or ""
            if not tweets and next_cursor:
                raise ValueError(f"@{name} 转推补查当前页为空但分页未结束，停止归档")
            for raw in tweets:
                # 不信任查询表达式本身，必须重新核验每条结果的外层作者。
                event = normalize_socialdata_tweet(raw, expected_handle=name)
                source = event.get("retweeted_tweet")
                if not isinstance(source, dict):
                    continue
                source_id = _socialdata_id(source.get("id"))
                event_id = _socialdata_id(event.get("id"))
                event_time = datetime.strptime(event["createdAt"], "%a %b %d %H:%M:%S %z %Y")
                if source.get("createdAt"):
                    source_time = datetime.strptime(source["createdAt"], "%a %b %d %H:%M:%S %z %Y")
                    if event_time < source_time:
                        raise ValueError(f"@{name} 转推补查事件时间早于原帖，停止归档")
                by_event = matches.setdefault(source_id, {})
                if event_id in by_event and by_event[event_id] != event:
                    raise ValueError(f"@{name} 转推补查同一事件字段冲突，停止归档")
                by_event[event_id] = event
            log.info("@%s 转推补查：第 %d 页，返回 %d 条", name, page + 1, len(tweets))
            if not next_cursor:
                self._retweet_recovery[cache_key] = matches
                return matches
            if next_cursor in seen_cursors:
                raise ValueError(f"@{name} 转推补查游标循环，停止归档")
            seen_cursors.add(next_cursor)
            cursor = next_cursor
        raise ValueError(f"@{name} 转推补查达到 {max_pages} 页上限；不使用不完整结果，停止归档")

    def _normalize_timeline_item(self, raw: dict, name: str) -> dict:
        try:
            return normalize_socialdata_tweet(raw, expected_handle=name)
        except UnverifiedTimelineEventError as exc:
            source_id = _socialdata_id(raw.get("id_str") or raw.get("id"))
            source_handle = raw["user"]["screen_name"]
            log.warning("@%s 时间线缺少本人外层事件：源作者 @%s，源帖 %s；尝试原生转推补查",
                        name, source_handle, source_id)
            matches = self._load_verified_retweet_recovery(name).get(source_id, {})
            if len(matches) != 1:
                reason = "未找到" if not matches else "找到多个，无法唯一对应"
                raise UnverifiedTimelineEventError(
                    f"@{name} 源帖 {source_id} 的本人转推事件{reason}；"
                    "搜索原生转推约限最近 7-10 天，不能据此认定无更新，停止归档") from exc
            event = next(iter(matches.values()))
            verified_source = event["retweeted_tweet"]
            verified_handle = (verified_source.get("author") or {}).get("userName")
            if not isinstance(verified_handle, str) or verified_handle.casefold() != source_handle.casefold():
                raise UnverifiedTimelineEventError(
                    f"@{name} 转推补查原帖作者不一致，停止归档") from exc
            log.info("SOCIALDATA_RETWEET_EVENT_RECOVERED @%s event_id=%s event_time=%s source=@%s/%s",
                     name, event["id"], event["createdAt"], source_handle, source_id)
            return event

    def last_tweets(self, user_name: str, cursor: str = "", include_replies: bool = False) -> dict:
        name = user_name.lstrip("@")
        uid = self._user_id(name)
        timeline = "tweets-and-replies" if include_replies else "tweets"
        params = {"cursor": cursor} if cursor else {}
        raw = self._get(f"/twitter/user/{uid}/{timeline}", params)
        # 200 缺少 tweets 不能当作没有动态，必须拒绝写入。
        tweets = raw.get("tweets")
        if not isinstance(tweets, list):
            raise ValueError(f"@{name} SocialData 响应缺少 tweets 数组")
        if "next_cursor" not in raw:
            raise ValueError(f"@{name} SocialData 响应缺少分页完成标记 next_cursor")
        next_cursor = raw["next_cursor"]
        if next_cursor is not None and not isinstance(next_cursor, str):
            raise ValueError(f"@{name} SocialData 下一页游标类型无效")
        next_cursor = next_cursor or ""
        return {
            "tweets": [self._normalize_timeline_item(t, name) for t in tweets],
            "has_next_page": bool(next_cursor),
            "next_cursor": next_cursor,
            "status": "success",
            "code": 200,
        }