"""离线测试，不访问真实 API、不使用真实密钥、不发送消息。"""
import copy
import os
import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import common
import fetch
import interpret
import run_daily


def raw_tweet(tid="300", handle="jamm3rd", when="2026-12-20T01:00:00.000000Z", **extra):
    return {"id_str": tid, "tweet_created_at": when, "full_text": "Example content",
            "user": {"screen_name": handle}, "lang": "en", **extra}


def item(tid="300", when="2026-12-20T01:00:00Z", **extra):
    return common.normalize_socialdata_tweet(raw_tweet(tid=tid, when=when, **extra), "jamm3rd")


def page(tweets, cursor=""):
    return {"tweets": tweets, "next_cursor": cursor, "has_next_page": bool(cursor),
            "status": "success", "code": 200}


class Response:
    def __init__(self, status=200, data=None):
        self.status_code = status
        self.data = {} if data is None else data

    def json(self):
        if isinstance(self.data, Exception):
            raise self.data
        return self.data


class Session:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class Timelines:
    def __init__(self, streams):
        self.streams = streams
        self.calls = []

    def last_tweets(self, handle, cursor="", include_replies=False):
        key = (include_replies, cursor)
        self.calls.append(key)
        value = self.streams[key]
        if isinstance(value, Exception):
            raise value
        return value


class NormalizeTests(unittest.TestCase):
    def test_post_and_year_filter(self):
        result = item()
        self.assertEqual(fetch.classify(result), "post")
        self.assertTrue(interpret._is_2026({"created_at": result["createdAt"]}))
        self.assertEqual(fetch.parse_created_at(result["createdAt"]).isoformat(), "2026-12-20T01:00:00+00:00")

    def test_reply(self):
        self.assertEqual(fetch.classify(item(in_reply_to_status_id_str="100")), "reply")

    def test_quote(self):
        quoted = raw_tweet("100", "source", "2025-01-01T00:00:00Z")
        result = item(quoted_status=quoted, is_quote_status=True)
        self.assertEqual(fetch.classify(result), "quote")
        self.assertEqual(fetch.simplify(result, "quote")["source_tweet"]["handle"], "source")

    def test_unavailable_quote_keeps_kind(self):
        self.assertEqual(fetch.classify(item(is_quote_status=True, quoted_status=None)), "quote")

    def test_retweet_preserves_event_identity_and_date(self):
        source = raw_tweet("100", "source", "2025-01-01T00:00:00Z")
        result = item(retweeted_status=source)
        simplified = fetch.simplify(result, fetch.classify(result))
        self.assertEqual(simplified["id"], "300")
        self.assertEqual(simplified["kind"], "retweet")
        self.assertTrue(simplified["created_at"].endswith("2026"))
        self.assertEqual(simplified["author_handle"], "jamm3rd")
        self.assertEqual(simplified["source_tweet"]["handle"], "source")
        self.assertEqual(simplified["url"], "https://x.com/jamm3rd/status/300")

    def test_wrong_outer_author_rejected(self):
        with self.assertRaisesRegex(ValueError, "外层动态"):
            common.normalize_socialdata_tweet(raw_tweet(handle="source"), "jamm3rd")

    def test_original_id_is_not_retweet_event(self):
        with self.assertRaisesRegex(ValueError, "外层 ID"):
            item(retweeted_status=raw_tweet("300", "source"))

    def test_missing_retweet_source_rejected(self):
        with self.assertRaisesRegex(ValueError, "疑似转发"):
            item(full_text="RT @source: text")

    def test_bad_ids_rejected(self):
        for value in (None, "", "invalid", 1.5, True):
            with self.subTest(value=value), self.assertRaises(ValueError):
                common.normalize_socialdata_tweet(raw_tweet(tid=value), "jamm3rd")

    def test_bad_event_time_rejected(self):
        for value in (None, "invalid", "2026-12-20T01:00:00"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                item(when=value)

    def test_text_fallback_and_empty_text(self):
        self.assertEqual(item(full_text=None, text="fallback")["text"], "fallback")
        self.assertEqual(item(full_text="")["text"], "")
        with self.assertRaises(ValueError):
            item(full_text=None, text=None)

    def test_null_metrics_become_zero(self):
        result = item(favorite_count=None, views_count=None)
        self.assertEqual(result["likeCount"], 0)
        self.assertEqual(result["viewCount"], 0)

    def test_retweet_source_not_overwritten_by_quote(self):
        result = item(retweeted_status=raw_tweet("100", "retweeted"),
                      quoted_status=raw_tweet("200", "quoted"))
        self.assertEqual(fetch.simplify(result, "retweet")["source_tweet"]["handle"], "retweeted")


class ClientTests(unittest.TestCase):
    def client(self, responses):
        client = common.TwitterApiClient("offline-test-token")
        client.session = Session(responses)
        return client

    def test_auth_and_cached_profile(self):
        client = self.client([Response(data={"id_str": "123", "screen_name": "jamm3rd"}),
                              Response(data={"tweets": [raw_tweet()], "next_cursor": "next"}),
                              Response(data={"tweets": [], "next_cursor": None})])
        first = client.last_tweets("jamm3rd")
        self.assertTrue(first["has_next_page"])
        second = client.last_tweets("jamm3rd", include_replies=True)
        self.assertFalse(second["has_next_page"])
        self.assertEqual(len(client.session.calls), 3)
        self.assertTrue(client.session.calls[1][0].endswith("/123/tweets"))
        self.assertTrue(client.session.calls[2][0].endswith("/123/tweets-and-replies"))
        self.assertEqual(client.session.calls[0][1]["headers"]["Authorization"], "Bearer offline-test-token")
        self.assertNotIn("X-API-Key", client.session.calls[0][1]["headers"])

    def test_cursor_is_passed_as_param(self):
        client = self.client([Response(data={"id_str": "123", "screen_name": "jamm3rd"}),
                              Response(data={"tweets": [], "next_cursor": ""})])
        client.last_tweets("jamm3rd", cursor="a+/=?")
        self.assertEqual(client.session.calls[-1][1]["params"], {"cursor": "a+/=?"})

    def test_missing_key_fails_before_request(self):
        with patch.dict(os.environ, {"SOCIALDATA_API_KEY": ""}), self.assertRaisesRegex(RuntimeError, "缺少"):
            common.TwitterApiClient().last_tweets("jamm3rd")

    def test_permanent_errors_are_not_retried(self):
        for status in (401, 402, 403, 404, 410, 422):
            client = self.client([Response(status=status)])
            with self.subTest(status=status), patch("common.time.sleep") as sleep:
                with self.assertRaises(RuntimeError):
                    client._get("/test", {})
                self.assertEqual(len(client.session.calls), 1)
                sleep.assert_not_called()

    def test_retry_exhaustion_never_returns_empty(self):
        for status in (429, 500):
            client = self.client([Response(status=status) for _ in range(5)])
            with self.subTest(status=status), patch("common.time.sleep") as sleep:
                with self.assertRaisesRegex(RuntimeError, "耗尽"):
                    client._get("/test", {})
                self.assertEqual(len(client.session.calls), 5)
                self.assertEqual(sleep.call_count, 4)

    def test_transient_error_recovers(self):
        client = self.client([Response(status=500), Response(data={"ok": True})])
        with patch("common.time.sleep"):
            self.assertTrue(client._get("/test", {})["ok"])

    def test_json_and_business_errors_fail_closed(self):
        for data in (ValueError("bad JSON"), [], {"status": "error"}):
            with self.subTest(data=data), self.assertRaises(RuntimeError):
                self.client([Response(data=data)])._get("/test", {})

    def test_missing_page_fields_are_not_empty_results(self):
        for data in ({}, {"tweets": []}, {"tweets": None, "next_cursor": ""},
                     {"tweets": [], "next_cursor": 123}):
            client = self.client([Response(data={"id_str": "123", "screen_name": "jamm3rd"}),
                                  Response(data=data)])
            with self.subTest(data=data), self.assertRaises(ValueError):
                client.last_tweets("jamm3rd")

    def test_profile_identity_checked(self):
        client = self.client([Response(data={"id_str": "123", "screen_name": "other"})])
        with self.assertRaisesRegex(ValueError, "身份"):
            client.last_tweets("jamm3rd")


class PaginationTests(unittest.TestCase):
    since = datetime.fromisoformat("2026-12-07T00:00:00+08:00")

    def test_both_streams_independent_and_deduplicated(self):
        client = Timelines({(False, ""): page([item("300")], "posts-next"),
                            (False, "posts-next"): page([item("200")]),
                            (True, ""): page([item("300"), item("400", in_reply_to_status_id_str="100")])})
        items, newest = fetch.fetch_account(client, "jamm3rd", "100", self.since)
        self.assertEqual({it["id"] for it in items}, {"200", "300", "400"})
        self.assertEqual(newest, "400")
        self.assertEqual(client.calls, [(False, ""), (False, "posts-next"), (True, "")])

    def test_old_pinned_item_does_not_stop_page(self):
        old = item("50", "2026-01-01T00:00:00Z", is_pinned=True)
        client = Timelines({(False, ""): page([old, item("300")], "next"),
                            (False, "next"): page([item("200")]), (True, ""): page([])})
        items, _ = fetch.fetch_account(client, "jamm3rd", "100", self.since)
        self.assertEqual({it["id"] for it in items}, {"200", "300"})

    def test_unsorted_old_first_does_not_stop_page(self):
        old = item("50", "2026-01-01T00:00:00Z")
        client = Timelines({(False, ""): page([old, item("300")], "next"),
                            (False, "next"): page([item("200")]), (True, ""): page([])})
        items, _ = fetch.fetch_account(client, "jamm3rd", "100", self.since)
        self.assertEqual({it["id"] for it in items}, {"200", "300"})

    def test_second_stream_failure_stops_whole_account(self):
        client = Timelines({(False, ""): page([item()]), (True, ""): RuntimeError("HTTP 500")})
        with self.assertRaisesRegex(RuntimeError, "HTTP 500"):
            fetch.fetch_account(client, "jamm3rd", "100", self.since)

    def test_cyclic_cursor_fails(self):
        client = Timelines({(False, ""): page([item()], "next"),
                            (False, "next"): page([item()], "next")})
        with self.assertRaisesRegex(RuntimeError, "循环"):
            fetch.fetch_account(client, "jamm3rd", "100", self.since)

    def test_empty_incomplete_page_fails(self):
        client = Timelines({(False, ""): page([], "next")})
        with self.assertRaisesRegex(RuntimeError, "当前页为空"):
            fetch.fetch_account(client, "jamm3rd", "100", self.since)

    def test_page_cap_fails(self):
        client = Timelines({(False, ""): page([item()], "next")})
        with self.assertRaisesRegex(RuntimeError, "上限"):
            fetch.fetch_account(client, "jamm3rd", "100", self.since, max_pages=1)

    def test_invalid_dates_and_naive_since_rejected(self):
        with self.assertRaises(ValueError):
            fetch.fetch_account(Timelines({}), "jamm3rd", "100", datetime(2026, 12, 7))
        invalid = item()
        invalid["createdAt"] = "bad"
        with self.assertRaises(ValueError):
            fetch.fetch_account(Timelines({(False, ""): page([invalid])}), "jamm3rd", "100", self.since)

    def test_no_state_write_on_success_or_failure(self):
        for fail in (False, True):
            original = {"jamm3rd": {"last_seen_id": "100", "extra": "keep"}}
            before = copy.deepcopy(original)
            client = Timelines({(False, ""): page([item()]),
                                (True, ""): RuntimeError("failed") if fail else page([])})
            with patch("fetch.TwitterApiClient", return_value=client), \
                 patch("fetch.load_accounts", return_value=[{"handle": "jamm3rd"}]), \
                 patch("fetch.load_state", return_value=original), patch("common.save_state") as save:
                if fail:
                    with self.assertRaises(RuntimeError):
                        fetch.run_fetch(self.since)
                else:
                    result = fetch.run_fetch(self.since)
                    self.assertEqual(result["next_state"]["jamm3rd"]["last_seen_id"], "300")
                    self.assertEqual(result["next_state"]["jamm3rd"]["extra"], "keep")
                save.assert_not_called()
                self.assertEqual(original, before)


class ArchiveTests(unittest.TestCase):
    def test_beijing_bucket_and_existing_translation_preserved(self):
        old_item = {"id": "300", "created_at": "Sun Dec 20 16:30:00 +0000 2026",
                    "kind": "post", "text": "old", "text_zh": "existing translation"}
        incoming = {**old_item, "text": "updated"}
        incoming.pop("text_zh")
        history = {"2026-12-20": {}, "2026-12-21": {"accounts": [
            {"handle": "jamm3rd", "items": [old_item], "topic": "old"}]}}
        fetched = [{"handle": "jamm3rd", "name": "name", "items": [incoming]}]
        updates = run_daily.build_archive_updates(
            fetched, history, datetime(2026, 12, 21).date(), "2026-12-22T01:23:00+08:00",
            topic_builder=lambda value: value)
        result = updates["2026-12-21"]["accounts"][0]["items"][0]
        self.assertEqual(result["text_zh"], "existing translation")
        self.assertEqual(updates["2026-12-20"]["accounts"][0]["items"], [])

    def test_fetch_failure_writes_nothing(self):
        with patch("run_daily.run_fetch", side_effect=RuntimeError("HTTP 402")), \
             patch("run_daily.write_json") as write, patch("run_daily.save_state") as save, \
             patch("run_daily.render_daily") as render:
            with self.assertRaises(RuntimeError):
                run_daily.main(datetime.fromisoformat("2026-12-21T10:43:00+08:00"))
            write.assert_not_called()
            save.assert_not_called()
            render.assert_not_called()


if __name__ == "__main__":
    unittest.main()
