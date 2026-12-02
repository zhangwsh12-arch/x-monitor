"""正式日报只读验收：预览「真实归档」将生成的日报全文。

设计边界（与 11/30 那批 safety 提交一致）：
- 不写任何文件，不创建 data/formal_daily_delivery.json 状态锚点；
- 不调用 _post_markdown / push，绝不向企业微信发消息；
- 只读取 data/daily/<date>.json，复用 push.preview_formal_daily 的校验与文案生成。

环境变量：
  PREVIEW_DATE  必填，已结束的北京时间日期 YYYY-MM-DD
  PREVIEW_LLM   true 时用正式 AI 配置重新生成中文概述（需 LLM_API_KEY）；默认 false
  PAGES_BASE_URL 日报末尾「看板首页」链接，建议设为 GitHub Pages 地址
"""
import os

from common import DAILY_DIR
from push import preview_formal_daily


def main() -> None:
    date_key = os.getenv("PREVIEW_DATE", "").strip()
    if not date_key:
        raise SystemExit("请在 preview_date 填入已结束的北京时间日期（YYYY-MM-DD）")

    path = DAILY_DIR / f"{date_key}.json"
    if not path.is_file():
        raise SystemExit(
            f"找不到 data/daily/{date_key}.json；请先确认 daily 任务已生成该日归档"
        )

    use_llm = os.getenv("PREVIEW_LLM", "false").strip().lower() == "true"
    content = preview_formal_daily(date_key, sample_dir=DAILY_DIR, use_llm=use_llm)

    print(f"### 正式日报只读验收 · {date_key}\n")
    if content:
        print(content)
        size = len(content.encode("utf-8"))
        note = "会按正式规则拆成多条消息" if size > 1800 else "单条消息即可发出"
        print(f"\n- 正文 {size} 字节；{note}")
    else:
        print("三位管理层当日均无更新；正式日报不会发送（status=empty）。")
    print("\n> 只读验收：未写状态文件、未调用企业微信 webhook、未推送任何消息。")


if __name__ == "__main__":
    main()
