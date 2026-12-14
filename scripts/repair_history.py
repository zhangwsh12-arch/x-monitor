"""一次性修复历史日报：
1) 用 config/accounts.json 中最新 name 更新所有历史快照的显示昵称；
2) 补译指定日期中缺少中文译文的 2026 年非中文内容；
3) 重渲染所有历史日报 HTML，修复昵称和前后日期导航。

用法：python repair_history.py [YYYY-MM-DD]
默认修复 2026-08-17。
"""
import sys

from common import DAILY_DIR, WEEKLY_DIR, load_accounts, read_json, write_json, log
from interpret import translate_items
from render import render_daily, render_weekly

TARGET_DATE = sys.argv[1] if len(sys.argv) > 1 else "2026-08-17"


def translate_missing_items(daily: dict) -> int:
    """只补译当前快照中缺失译文的非中文内容，返回成功补译条数。

    复用 interpret.translate_items 的分批逻辑：单批失败只丢该批，
    避免大批量日一次请求输出被截断导致整批译文丢失。
    """
    items = [
        item
        for acc in daily.get("accounts", [])
        for item in acc.get("items", [])
    ]
    count = translate_items(items)
    if not count:
        log.info("%s 没有成功补译的内容", daily.get("date"))
    return count


def main():
    display_names = {account["handle"]: account["name"] for account in load_accounts()}
    paths = sorted(DAILY_DIR.glob("*.json"))
    if not paths:
        log.warning("没有找到历史日报快照，跳过修复")
        return

    repaired_names = 0
    repaired_translations = 0
    repaired_weekly_names = 0
    latest_daily = None

    for path in paths:
        daily = read_json(path)
        if not daily:
            continue

        changed = False
        for account in daily.get("accounts", []):
            desired_name = display_names.get(account.get("handle"))
            if desired_name and account.get("name") != desired_name:
                account["name"] = desired_name
                repaired_names += 1
                changed = True

        if daily.get("date") == TARGET_DATE:
            translated = translate_missing_items(daily)
            if translated:
                repaired_translations += translated
                changed = True

        if changed:
            write_json(path, daily)

        # 所有历史页面均重新生成：昵称、前后日期导航一起更新。
        render_daily(daily, update_index=False)
        latest_daily = daily

    # 首页保持指向最新日期。
    if latest_daily:
        render_daily(latest_daily, update_index=True)

    # 同步替换历史周报中的 @ID，并重新生成历史周报页面。
    for path in sorted(WEEKLY_DIR.glob("*.json")):
        weekly = read_json(path)
        if not weekly:
            continue
        analysis = weekly.get("analysis") or ""
        updated_analysis = analysis
        for handle, name in display_names.items():
            updated_analysis = updated_analysis.replace(f"@{handle}", name)
        if updated_analysis != analysis:
            weekly["analysis"] = updated_analysis
            write_json(path, weekly)
            repaired_weekly_names += 1
        render_weekly(weekly.get("week", path.stem), weekly.get("analysis", ""))

    log.info(
        "历史修复完成：更新 %d 个日报昵称、%d 个周报昵称，补译 %d 条内容，重渲染 %d 个日报页面",
        repaired_names,
        repaired_weekly_names,
        repaired_translations,
        len(paths),
    )


if __name__ == "__main__":
    main()
