"""作品名统一口径的离线回归测试：不访问 API、不发群消息、不写归档。"""
import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import interpret  # noqa: E402
import push  # noqa: E402
import topics  # noqa: E402

BEIJING = timezone(timedelta(hours=8))


def item(kind="quote", text="", source_handle="", source_text="", **extra):
    row = {"id": "1", "kind": kind, "text": text,
           "created_at": "2026-12-18T03:00:00+00:00"}
    row["source_tweet"] = {"handle": source_handle, "text": source_text}
    row.update(extra)
    return row


class LabelTests(unittest.TestCase):
    def test_all_work_labels_get_book_marks(self):
        for raw, expected in [
            ("《剑星》", "《剑星》"), ("剑星", "《剑星》"), ("星刃", "《剑星》"),
            ("NIKKE", "《NIKKE》"), ("《NIKKE》", "《NIKKE》"), ("妮姬", "《NIKKE》"),
            ("Pragmata", "《Pragmata》"),
            ("《LUFONA》", "《LUFONA》"),
            ("《LUFONA：里奥尔与夜之城》", "《LUFONA》"),
            ("LUFONA: Lior's Nocturne", "《LUFONA》"),
            ("Project Sanguis", "《Project Sanguis》"),
            ("Codename: Rain", "《Codename: Rain》"),
        ]:
            self.assertEqual(topics.normalize_topic_label(raw), expected)

    def test_non_work_labels_stay_plain(self):
        for raw in ("其他", "其他动态", "互动回复", "G-STAR 2026"):
            self.assertEqual(topics.normalize_topic_label(raw), raw)

    def test_idempotent_and_only_bold_header_lines(self):
        analysis = "## 📌 主要内容\n**Pragmata**\n- ① 转发 Pragmata 销量消息\n**NIKKE**\n**其他**"
        once = topics.normalize_analysis(analysis)
        self.assertIn("**《Pragmata》**", once)
        self.assertIn("**《NIKKE》**", once)
        self.assertIn("**其他**", once)
        self.assertIn("- ① 转发 Pragmata 销量消息", once)  # 正文逐字保留
        self.assertEqual(topics.normalize_analysis(once), once)

    def test_weekly_push_normalizes_stored_analysis(self):
        weekly = json.loads((ROOT / "data" / "weekly" / "2026-W52.json").read_text(encoding="utf-8"))
        snaps = [json.loads((ROOT / "data" / "daily" / f"{d}.json").read_text(encoding="utf-8"))
                 for d in weekly["days_covered"]]
        accounts = json.loads((ROOT / "config" / "accounts.json").read_text(encoding="utf-8"))["accounts"]
        text = push.build_weekly_markdown(weekly["week"], weekly["analysis"], snaps, accounts)
        headers = [line for line in text.split("\n") if line.startswith("**")]
        self.assertEqual(headers, ["**《剑星》**", "**《Pragmata》**", "**《NIKKE》**", "**《LUFONA》**"])


class ClassifyTests(unittest.TestCase):
    def test_each_work_gets_its_own_group(self):
        cases = [
            (item("retweet", source_handle="StellarBlade", source_text="Switch 2 patch notes"), "《剑星》"),
            (item("retweet", source_handle="NIKKE_kr", source_text="AGF 2026 현장 사진"), "《NIKKE》"),
            (item(source_text="In LUFONA: Lior's Nocturne, light is both a weapon and a risk"), "《LUFONA》"),
            (item("retweet", source_handle="geoffkeighley",
                  source_text="Pragmata has sold more than 3 million copies globally."), "《Pragmata》"),
            (item("retweet", source_text="「Project Sanguis」の映像を初公開！"), "《Project Sanguis》"),
            (item("retweet", source_text="SHIFT UP and UNBOUND announce Codename: Rain"), "《Codename: Rain》"),
        ]
        for row, expected in cases:
            self.assertEqual(topics.classify_item(row), expected)
            self.assertEqual(push._topic(row), expected)

    def test_lufona_handle_fallback_and_hashtag(self):
        self.assertEqual(topics.classify_item(item(text="Glow by Nature #LUFONA #UNBOUND")), "《LUFONA》")
        self.assertEqual(topics.classify_item(item("retweet", source_handle="PlayLufona",
                                                   source_text="Curious secrets roam the halls")), "《LUFONA》")

    def test_fallbacks_unchanged(self):
        self.assertEqual(topics.classify_item(item("post", text="G-STAR 2026 was fun")), "G-STAR 2026")
        self.assertEqual(topics.classify_item(item("reply", text="Thanks!")), "互动回复")
        self.assertEqual(topics.classify_item(item("post", text="Congrats on the win")), "其他动态")

    def test_real_1218_daily_uses_lufona_group(self):
        daily = json.loads((ROOT / "data" / "daily" / "2026-12-18.json").read_text(encoding="utf-8"))
        text = push.build_daily_markdown(daily, now=datetime(2026, 12, 19, 6, tzinfo=BEIJING))
        self.assertIn("**《LUFONA》**", text)
        self.assertNotIn("其他动态", text)


class InterpretHookTests(unittest.TestCase):
    def test_interpret_weekly_normalizes_llm_output(self):
        from unittest.mock import patch
        fake = "## 📌 主要内容\n### 金亨泰\n**Pragmata**\n- ① 消息"
        with patch.object(interpret, "_chat", return_value=fake):
            out = interpret.interpret_weekly([], [{"handle": "jamm3rd", "name": "金亨泰"}])
        self.assertIn("**《Pragmata》**", out)


if __name__ == "__main__":
    unittest.main()
