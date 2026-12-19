"""公共工具：配置加载、KST 时区、X 时间线客户端、路径、日志。"""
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


# ---------- X 时间线客户端 ----------
TWITTERAPI_BASE = "https://api.twitterapi.io"


class TwitterApiClient:
    def __init__(self, api_key: str | None = None):
        self.api_key = api_key or os.getenv("TWITTERAPI_IO_KEY", "")
        # 显式传入的旧版密钥始终只用于原接口。
        self.sorsa_key = "" if api_key else os.getenv("SORSA_API_KEY", "").strip()
        self.session = None  # lazy import requests

    def _get(self, path: str, params: dict) -> dict:
        import requests
        if self.session is None:
            self.session = requests.Session()
        url = f"{TWITTERAPI_BASE}{path}"
        headers = {"X-API-Key": self.api_key}
        backoff = 2
        for attempt in range(5):
            try:
                r = self.session.get(url, headers=headers, params=params, timeout=20)
                if r.status_code == 429:
                    log.warning("429 限流，%ss 后重试 (第 %d 次)", backoff, attempt + 1)
                    time.sleep(backoff)
                    backoff *= 2
                    continue
                r.raise_for_status()
                return r.json()
            except Exception as e:  # noqa
                if attempt == 4:
                    raise
                log.warning("请求失败 %s，%ss 后重试: %s", path, backoff, e)
                time.sleep(backoff)
                backoff *= 2
        return {}

    @staticmethod
    def _sorsa_tweet(t: dict) -> dict:
        """保留 fetch.simplify 所需的字段和原文，ID 全程按字符串传递。"""
        if not isinstance(t, dict) or not str(t.get("id") or "").isdigit():
            raise ValueError("Sorsa 返回的推文缺少有效 ID")
        tid = str(t["id"])
        user = t.get("user") or {}
        handle = user.get("username") if isinstance(user, dict) else None
        tweet = {
            "id": tid, "createdAt": t.get("created_at"), "lang": t.get("lang"),
            "url": f"https://x.com/{handle or 'i'}/status/{tid}",
            "author": {"userName": handle}, "text": t.get("full_text") or "",
            "isReply": bool(t.get("is_reply")),
            "likeCount": t.get("likes_count") or 0,
            "retweetCount": t.get("retweet_count") or 0,
            "replyCount": t.get("reply_count") or 0,
            "quoteCount": t.get("quote_count") or 0,
            "viewCount": t.get("view_count") or 0,
        }
        for src, dst in (("retweeted_status", "retweeted_tweet"), ("quoted_status", "quoted_tweet")):
            nested = t.get(src)
            if isinstance(nested, dict) and nested.get("id"):
                tweet[dst] = TwitterApiClient._sorsa_tweet(nested)
        return tweet

    def _sorsa_page(self, handle: str, cursor: str, replies: bool) -> dict:
        import requests
        if self.session is None:
            self.session = requests.Session()
        body = {"username": handle.lstrip("@"), "type": "posts", "with_replies": replies}
        if cursor:
            body["next_cursor"] = cursor
        # 每页消耗一次额度。超时可能已计费，不自动重试或切换数据源。
        r = self.session.post(
            "https://api.sorsa.io/v3/user-tweets",
            headers={"ApiKey": self.sorsa_key}, json=body,
            timeout=20, allow_redirects=False,
        )
        if r.status_code != 200:
            raise RuntimeError(f"Sorsa HTTP {r.status_code}")
        data = r.json()
        if not isinstance(data, dict) or not isinstance(data.get("tweets"), list):
            raise ValueError("Sorsa 时间线返回格式异常")
        nxt = data.get("next_cursor") or ""
        if not isinstance(nxt, str) or (nxt and nxt == cursor):
            raise ValueError("Sorsa 下一页游标无效")
        return {
            "tweets": [self._sorsa_tweet(t) for t in data["tweets"]],
            "has_next_page": bool(nxt), "next_cursor": nxt,
            "status": "success", "code": 200, "message": None,
        }

    def last_tweets(self, user_name: str, cursor: str = "", include_replies: bool = False) -> dict:
        if self.sorsa_key:
            return self._sorsa_page(user_name, cursor, include_replies)
        raw = self._get(
            "/twitter/user/last_tweets",
            {"userName": user_name, "cursor": cursor,
             "includeReplies": "true" if include_replies else "false"},
        )
        # API 实际结构: { status, code, msg, data:{ pin_tweet, tweets:[...] },
        #                has_next_page, next_cursor }
        # 统一拍平为 { tweets, has_next_page, next_cursor, status, message }
        data = raw.get("data")
        if isinstance(data, dict):
            tweets = data.get("tweets") or []
        elif isinstance(data, list):
            tweets = data
        else:
            tweets = raw.get("tweets") or []
        return {
            "tweets": tweets,
            "has_next_page": raw.get("has_next_page", False),
            "next_cursor": raw.get("next_cursor", ""),
            "status": raw.get("status") if "status" in raw else raw.get("msg"),
            "code": raw.get("code"),
            "message": raw.get("message") or raw.get("msg"),
        }
