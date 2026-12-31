"""Offline regression tests for per-account reply timeline scope."""
import copy
import sys
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import common
import fetch
import run_daily

SINCE = datetime.fromisoformat("2026-12-17T00:00:00+08:00")


def event(handle, tid, kind="post"):
    raw = {
        "id_str": str(tid),
        "tweet_created_at": "2026-12-30T01:00:00Z",
        "full_text": "offline fixture",
        "user": {"screen_name": handle},
    }
    if kind == "retweet":
        raw["retweeted_status"] = {
            **raw, "id_str": "50", "user": {"screen_name": "source_author"},
            "tweet_created_at": "2026-12-01T01:00:00Z",
        }
    elif kind == "quote":
        raw["is_quote_status"] = True
        raw["quoted_status"] = {
            **raw, "id_str": "60", "user": {"screen_name": "source_author"},
        }
    elif kind == "reply":
        raw["in_reply_to_status_id_str"] = "70"
    return common.normalize_socialdata_tweet(raw, expected_handle=handle)


def page(items, cursor=""):
    return {"tweets": items, "next_cursor": cursor,
            "has_next_page": bool(cursor), "status": "success", "code": 200}


class ScopeClient:
    def __init__(self, reject_yoo_replies=True):
        self.calls = []
        self.reject_yoo_replies = reject_yoo_replies

    def last_tweets(self, handle, cursor="", include_replies=False):
        self.calls.append((handle, include_replies, cursor))
        if handle == "hsyoo___" and include_replies and self.reject_yoo_replies:
            raise AssertionError("Yoo replies endpoint must not be requested")
        if include_replies:
            return page([event(handle, 400, "reply")])
        return page([event(handle, 300), event(handle, 299, "retweet"),
                     event(handle, 298, "quote")])


class ReplyScopeTests(unittest.TestCase):
    def test_actual_configuration_disables_only_yoo(self):
        accounts = common.load_accounts()
        settings = {a["handle"]: a.get("fetch_replies", True) for a in accounts}
        self.assertEqual(settings, {"jamm3rd": True, "_yoojoonseok": True,
                                    "hsyoo___": False})

    def test_run_fetch_keeps_other_accounts_and_yoo_main_kinds(self):
        client = ScopeClient()
        state = {"hsyoo___": {"last_seen_id": "100", "extra": "keep"}}
        before = copy.deepcopy(state)
        with patch("fetch.TwitterApiClient", return_value=client),              patch("fetch.load_state", return_value=state),              patch("common.save_state") as save:
            result = fetch.run_fetch(SINCE)
        by_handle = {a["handle"]: a for a in result["accounts"]}
        self.assertEqual(by_handle["hsyoo___"]["counts"],
                         {"post": 1, "retweet": 1, "quote": 1, "reply": 0})
        for handle in ("jamm3rd", "_yoojoonseok"):
            self.assertEqual(by_handle[handle]["counts"]["reply"], 1)
            self.assertIn((handle, True, ""), client.calls)
        self.assertNotIn(("hsyoo___", True, ""), client.calls)
        self.assertEqual(result["next_state"]["hsyoo___"]["last_seen_id"], "300")
        self.assertEqual(result["next_state"]["hsyoo___"]["extra"], "keep")
        self.assertEqual(state, before)
        save.assert_not_called()

    def test_explicit_disable_never_calls_replies_endpoint(self):
        client = ScopeClient()
        items, newest = fetch.fetch_account(client, "hsyoo___", "100", SINCE,
                                             fetch_replies=False)
        self.assertEqual(client.calls, [("hsyoo___", False, "")])
        self.assertEqual({it["kind"] for it in items}, {"post", "retweet", "quote"})
        self.assertEqual(newest, "300")

    def test_default_still_fetches_both_timelines(self):
        client = ScopeClient()
        items, _ = fetch.fetch_account(client, "_yoojoonseok", "100", SINCE)
        self.assertEqual(client.calls, [("_yoojoonseok", False, ""),
                                        ("_yoojoonseok", True, "")])
        self.assertIn("reply", {it["kind"] for it in items})

    def test_disabling_replies_keeps_main_timeline_pagination(self):
        class PaginatedClient:
            def __init__(self):
                self.calls = []

            def last_tweets(self, handle, cursor="", include_replies=False):
                self.calls.append((include_replies, cursor))
                if include_replies:
                    raise AssertionError("Unexpected replies request")
                return (page([event(handle, 300)], "main-next") if not cursor
                        else page([event(handle, 299, "retweet")]))
        client = PaginatedClient()
        items, newest = fetch.fetch_account(client, "hsyoo___", "100", SINCE,
                                             fetch_replies=False)
        self.assertEqual(client.calls, [(False, ""), (False, "main-next")])
        self.assertEqual({it["id"] for it in items}, {"300", "299"})
        self.assertEqual(newest, "300")

    def test_yoo_reply_capture_can_be_reenabled_in_configuration(self):
        accounts = copy.deepcopy(common.load_accounts())
        next(a for a in accounts if a["handle"] == "hsyoo___")["fetch_replies"] = True
        client = ScopeClient(reject_yoo_replies=False)
        with patch("fetch.load_accounts", return_value=accounts),              patch("fetch.load_state", return_value={}),              patch("fetch.TwitterApiClient", return_value=client):
            result = fetch.run_fetch(SINCE)
        yoo = next(a for a in result["accounts"] if a["handle"] == "hsyoo___")
        self.assertIn(("hsyoo___", True, ""), client.calls)
        self.assertEqual(yoo["counts"]["reply"], 1)

    def test_non_boolean_switch_is_rejected_before_requests(self):
        for invalid in ("false", 0, None):
            client = ScopeClient()
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                fetch.fetch_account(client, "hsyoo___", "100", SINCE,
                                    fetch_replies=invalid)
            self.assertEqual(client.calls, [])

    def test_old_yoo_reply_and_translation_are_not_deleted(self):
        old = {"id": "200", "kind": "reply", "created_at": "2026-12-30T01:00:00Z",
               "text": "original reply", "text_zh": "preserved translation"}
        history = {"2026-12-30": {"date": "2026-12-30", "accounts": [
            {"handle": "hsyoo___", "name": "Yoo", "items": [old], "topic": "old"}]}}
        before = copy.deepcopy(history)
        incoming = fetch.simplify(event("hsyoo___", 300), "post")
        updates = run_daily.build_archive_updates(
            [{"handle": "hsyoo___", "name": "Yoo", "items": [incoming]}], history,
            date(2026, 12, 30), "2026-12-31T14:03:00+08:00",
            topic_builder=lambda value: value)
        items = updates["2026-12-30"]["accounts"][0]["items"]
        self.assertEqual(next(it for it in items if it["id"] == "200"), old)
        self.assertEqual(history, before)


if __name__ == "__main__":
    unittest.main()
