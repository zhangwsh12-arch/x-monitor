"""推文 Snowflake ID 数值比较回归测试。"""
import json
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import TestCase, main
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import push
import run_backfill
import run_daily
from fetch import fetch_account, tweet_id_num


class FakeClient:
    def __init__(self, tweets):
        self.tweets = tweets

    def last_tweets(self, handle, cursor="", include_replies=False):
        return {"tweets": self.tweets, "has_next_page": False, "next_cursor": ""}


class TweetIdComparisonTests(TestCase):
    OLD_18_DIGIT = "999925396849115136"
    NEW_19_DIGIT = "2107865881766481933"

    def test_tweet_id_num_compares_cross_length_ids_numerically(self):
        self.assertGreater(tweet_id_num(self.NEW_19_DIGIT), tweet_id_num(self.OLD_18_DIGIT))

    def test_fetch_does_not_drop_19_digit_id_after_18_digit_cursor(self):
        tweets = [{
            "id": self.NEW_19_DIGIT,
            "createdAt": "Wed Oct 07 16:09:23 +0000 2026",
            "text": "What an amazing time, Abel",
            "author": {"userName": "jamm3rd"},
            "url": f"https://x.com/jamm3rd/status/{self.NEW_19_DIGIT}",
        }]
        items, newest = fetch_account(
            FakeClient(tweets),
            "jamm3rd",
            self.OLD_18_DIGIT,
            datetime(2026, 10, 7, tzinfo=timezone.utc),
        )
        self.assertEqual([item["id"] for item in items], [self.NEW_19_DIGIT])
        self.assertEqual(newest, self.NEW_19_DIGIT)

    def test_fetch_selects_numeric_max_id(self):
        tweets = [
            {
                "id": self.OLD_18_DIGIT,
                "createdAt": "Wed Oct 07 15:00:00 +0000 2026",
                "text": "older",
                "author": {"userName": "test"},
            },
            {
                "id": self.NEW_19_DIGIT,
                "createdAt": "Wed Oct 07 16:00:00 +0000 2026",
                "text": "newer",
                "author": {"userName": "test"},
            },
        ]
        _, newest = fetch_account(
            FakeClient(tweets),
            "test",
            None,
            datetime(2026, 10, 7, tzinfo=timezone.utc),
        )
        self.assertEqual(newest, self.NEW_19_DIGIT)

    def test_backfill_state_advances_across_digit_boundary(self):
        accounts = [{"handle": "jamm3rd", "name": "金亨泰"}]
        row = (
            datetime(2026, 10, 7, 16, 9, 23, tzinfo=timezone.utc),
            {
                "id": self.NEW_19_DIGIT,
                "kind": "post",
                "created_at": "Wed Oct 07 16:09:23 +0000 2026",
                "text": "What an amazing time, Abel",
            },
        )
        state = {"jamm3rd": {"last_seen_id": self.OLD_18_DIGIT}}
        written_state = {}

        with (
            patch.object(run_backfill, "load_accounts", return_value=accounts),
            patch.object(run_backfill, "TwitterApiClient", return_value=object()),
            patch.object(run_backfill, "fetch_all", return_value=[row]),
            patch.object(run_backfill, "interpret_daily", side_effect=lambda daily: daily),
            patch.object(run_backfill, "write_json"),
            patch.object(run_backfill, "read_json", return_value=None),
            patch.object(run_backfill, "render_daily"),
            patch.object(run_backfill, "load_state", return_value=state),
            patch.object(run_backfill, "save_state", side_effect=lambda value: written_state.update(value)),
        ):
            run_backfill.main(max_pages=1)

        self.assertEqual(written_state["jamm3rd"]["last_seen_id"], self.NEW_19_DIGIT)


class DailyCopyTests(TestCase):
    SAMPLE_DIR = Path(__file__).resolve().parent.parent / "data" / "preview_samples"
    BEIJING = timezone(timedelta(hours=8))

    def report(self, day, translation):
        sample = json.loads((self.SAMPLE_DIR / f"{day}.json").read_text(encoding="utf-8"))
        with patch.object(push, "_post_markdown", side_effect=AssertionError("文案回归不得发群")):
            return push.build_daily_markdown(
                sample, now=datetime(2026, 11, 30, 20, tzinfo=self.BEIJING),
                translate=lambda item: translation.get(item["id"], ""), prefer_llm=True,
            )

    def test_original_exhibition_topic_and_historical_empty_label(self):
        text = self.report("2026-11-22", {
            "2124397868631068733": "作者称G-STAR 2026很有趣，与老友重聚、结识新朋友，期待明年再见",
        })
        self.assertIn("G-STAR 2026\n", text)
        self.assertIn("发布原创帖，提到：G-STAR 2026很有趣", text)
        self.assertIn("当日无更新", text)
        self.assertNotIn("昨日无更新", text)

    def test_reply_keeps_visible_addressee_but_not_redundant_preface(self):
        text = self.report("2026-11-10", {
            "2120107303919890432": "本人回复@yosp：一半一半，好选择👍",
        })
        self.assertIn("互动回复\n", text)
        self.assertIn("回复 @yosp 的帖子，回复称：一半一半，好选择", text)
        self.assertNotIn("本人回复@yosp", text)

    def test_nikke_repost_drops_repeated_action_and_keeps_other_reposts(self):
        text = self.report("2026-11-23", {
            "2124744693812752877": "转发NIKKE官方：公开管弦音乐会完整版宣传片及票务信息",
            "2124741863127281994": "Hobby Sakura公开《剑星》8名角色手办彩色样品",
            "2124705193686413637": "Hobby Sakura公开《剑星》8名角色手办彩色样品",
        })
        self.assertIn("转发 @NIKKE_japan 的帖子，原帖提到：公开管弦音乐会", text)
        self.assertNotIn("原帖提到：转发NIKKE官方", text)
        self.assertEqual(text.count("转发 @Hobbysakura 的帖子"), 2)

    def test_stellar_blade_eve_uses_yifu(self):
        text = self.report("2026-11-28", {
            "2126629732645327084": "Hobby Sakura开启《剑星》Q版Eve手办预订",
        })
        self.assertIn("《剑星》Q版伊芙手办预订", text)
        self.assertNotIn("Q版Eve", text)

    def test_preflight_requires_complete_archive_and_never_sends(self):
        day = "2026-12-01"
        now = datetime(2026, 12, 2, 5, tzinfo=self.BEIJING)
        accounts = [{"handle": handle, "name": handle, "counts": {
            "post": 0, "retweet": 0, "quote": 0, "reply": 0}, "items": []}
                    for handle in ("jamm3rd", "_yoojoonseok", "hsyoo___")]
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            state_path = directory / "formal_daily_delivery.json"
            snapshot_path = directory / f"{day}.json"
            with self.assertRaisesRegex(RuntimeError, "尚未设置"):
                push.preflight_formal_daily(state_path, directory, now)
            push.initialize_formal_daily_state(day, state_path,
                                               datetime(2026, 12, 1, 5, tzinfo=self.BEIJING))
            with self.assertRaisesRegex(RuntimeError, "归档缺失"):
                push.preflight_formal_daily(state_path, directory, now)
            snapshot = {"date": day, "archive_basis": "created_at_beijing_day",
                        "generated_at": "2026-12-01T16:00:00+08:00", "accounts": accounts}
            snapshot_path.write_text(json.dumps(snapshot), encoding="utf-8")
            with (patch.object(push, "load_accounts", return_value=accounts),
                  patch.object(push, "_post_markdown", side_effect=AssertionError("不得发群"))):
                with self.assertRaisesRegex(ValueError, "自然日结束前"):
                    push.preflight_formal_daily(state_path, directory, now)
                snapshot["generated_at"] = "2026-12-02T04:59:00+08:00"
                snapshot_path.write_text(json.dumps(snapshot), encoding="utf-8")
                self.assertEqual(push.preflight_formal_daily(state_path, directory, now)["status"], "empty")
                snapshot["accounts"][1]["items"] = [{
                    "id": "123", "kind": "post", "text": "G-STAR was fun",
                    "text_zh": "G-STAR 很有趣", "created_at": "2026-12-01T15:59:00+00:00",
                    "author_handle": "_yoojoonseok"}]
                snapshot["accounts"][1]["counts"]["post"] = 1
                snapshot_path.write_text(json.dumps(snapshot), encoding="utf-8")
                result = push.preflight_formal_daily(state_path, directory, now)
                self.assertEqual((result["status"], result["updates"]), ("ready", 1))
            self.assertEqual(push.load_formal_daily_state(state_path)["reports"], {})

    def test_formal_intent_requires_fresh_ai_and_skips_empty_day(self):
        now = datetime(2026, 11, 30, 20, tzinfo=self.BEIJING)
        sample = json.loads((self.SAMPLE_DIR / "2026-11-28.json").read_text(encoding="utf-8"))
        with patch.dict("os.environ", {"LLM_API_KEY": ""}):
            with self.assertRaisesRegex(RuntimeError, "缺少 AI 配置"):
                push.draft_daily_intent(sample, {}, "2026-11-28", "123:1", now)
            with self.assertRaisesRegex(RuntimeError, "缺少有效的 AI 中文概述"):
                push.draft_daily_intent(sample, {}, "2026-11-28", "123:1", now,
                                        translate=lambda item: "")
            intent = push.draft_daily_intent(
                sample, {}, "2026-11-28", "123:1", now,
                translate=lambda item: "Hobby Sakura宣布《剑星》Q版伊芙手办开始预订")
            text = "".join(part["text"] for part in intent["parts"])
            self.assertIn("Hobby Sakura宣布《剑星》Q版伊芙手办开始预订", text)
            self.assertNotIn("原帖提到：今日开始接受预约", text)
            empty = json.loads((self.SAMPLE_DIR / "2026-11-24.json").read_text(encoding="utf-8"))
            self.assertEqual(push.draft_daily_intent(empty, {}, "2026-11-24", "123:1", now)["status"],
                             "empty")

    def test_archive_gap_within_lookback_is_filled_but_older_gap_stops(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            for day in ("2026-12-07", "2026-12-09"):
                (directory / f"{day}.json").write_text(json.dumps({
                    "date": day, "accounts": []}), encoding="utf-8")
            with patch.object(run_daily, "DAILY_DIR", directory):
                history = run_daily._load_archive_history(
                    date(2026, 12, 7), date(2026, 12, 10), [])
                self.assertEqual(set(history), {
                    "2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10"})
                with self.assertRaisesRegex(RuntimeError, "超出完整回看窗口"):
                    run_daily._load_archive_history(
                        date(2026, 12, 12), date(2026, 12, 25), [])

    def test_archive_check_and_workflow_never_send(self):
        sample = json.loads((self.SAMPLE_DIR / "2026-11-22.json").read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            (directory / "2026-11-22.json").write_text(json.dumps(sample), encoding="utf-8")
            with (patch.object(push, "load_accounts", return_value=sample["accounts"]),
                  patch.object(push, "_post_markdown", side_effect=AssertionError("不得发群"))):
                checked = push.check_completed_archive(
                    "2026-11-22", directory, datetime(2026, 11, 30, 20, tzinfo=self.BEIJING))
                self.assertEqual((checked["status"], checked["updates"]), ("ready", 1))
        workflow = (Path(__file__).resolve().parent.parent / ".github" / "workflows" /
                    "monitor.yml").read_text(encoding="utf-8")
        self.assertIn('cron: "0 22 * * *"', workflow)
        self.assertIn('cron: "0 2 * * 1"', workflow)
        self.assertLess(workflow.index("      - name: Commit results"),
                        workflow.index("      - name: Check completed daily archive without sending"))
        self.assertIn("python push.py --check-completed-archive", workflow)
        self.assertIn("if: steps.mode.outputs.mode == 'daily'", workflow)


if __name__ == "__main__":
    main()
