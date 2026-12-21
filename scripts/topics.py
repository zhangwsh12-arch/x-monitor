"""作品/主题分组的统一命名口径（日报分类行 + 周报分组标题共用）。

统一规则：
1. 作品/游戏名一律加书名号《》，如《剑星》《NIKKE》《LUFONA》《Pragmata》；
2. 非作品类分组（其他、互动回复、G-STAR 2026 等）不加书名号；
3. 同一作品只用规范短名，副标题/全名（如《LUFONA：里奥尔与夜之城》）统一收敛到短名。
本模块只做命名与归类，不改动推文原文、计数、概述内容与发送逻辑。
"""
import re

# 顺序即优先级：文本同时命中多个作品时，取出现位置最靠前的一个；位置相同取靠前的作品。
WORKS = [
    {
        "label": "《剑星》",
        "pattern": r"(?i)(?<![a-z])stellar\s*blade(?![a-z])|剑星|劍星|星刃|스텔라\s*블레이드|ステラーブレイド",
        "handles": ("stellarblade",),
        "aliases": r"(?:剑星|劍星|星刃|stellar\s*blade|stellarbalde|ステラーブレイド|스텔라\s*블레이ド|스텔라\s*블레이드)",
    },
    {
        "label": "《NIKKE》",
        "pattern": r"(?i)(?<![a-z])nikke(?![a-z])|勝利の女神|승리의\s*여신|니케|妮姬",
        "handles": ("nikke_",),  # 结尾下划线表示前缀匹配，如 NIKKE_japan / NIKKE_kr / NIKKE_en
        "aliases": r"(?:NIKKE|胜利女神[:：]?妮姬|妮姬|勝利の女神[:：]?NIKKE|승리의\s*여신)",
    },
    {
        "label": "《LUFONA》",
        "pattern": r"(?i)(?<![a-z])lufona(?![a-z])|リオルと夜の城|里奥尔与夜之|ルフォナ",
        "handles": ("playlufona", "lufonajp"),
        "aliases": r"(?:LUFONA(?:\s*[:：].*)?|リオルと夜の城|里奥尔与夜之.*|ルフォナ)",
    },
    {
        "label": "《Project Sanguis》",
        "pattern": r"(?i)(?<![a-z])project\s*sanguis(?![a-z])|(?<![a-z])projectsanguis(?![a-z])|(?<![a-z])sanguis(?![a-z])",
        "handles": (),
        "aliases": r"(?:PROJECT\s*SANGUIS|Project\s*Sanguis|三上真司新作)",
    },
    {
        "label": "《Codename: Rain》",
        "pattern": r"(?i)(?<![a-z])codename\s*:?\s*rain(?![a-z])|(?<![a-z])codenamerain(?![a-z])",
        "handles": (),
        "aliases": r"(?:Codename\s*:?\s*Rain|CodenameRain)",
    },
    {
        "label": "《Pragmata》",
        "pattern": r"(?i)(?<![a-z])pragmata(?![a-z])",
        "handles": (),
        "aliases": r"(?:Pragmata)",
    },
    {
        "label": "《Project Spirits》",
        "pattern": r"(?i)(?<![a-z])project\s*spirits(?![a-z])",
        "handles": (),
        "aliases": r"(?:Project\s*Spirits)",
    },
]

# 非作品类分组：保持纯文本，不加书名号。
PLAIN_LABELS = {"其他", "其他动态", "互动回复", "行业动态", "综合动态", "本周无更新"}
_EVENT = re.compile(r"(?i)\bG-STAR\s*(20\d{2})\b")


def _clean(text: str) -> str:
    """去掉分组标题两端的加粗标记和成对书名号/引号，仅用于匹配，不改输出样式。"""
    t = (text or "").strip()
    t = re.sub(r"^\*+|\*+$", "", t).strip()
    t = re.sub(r"^[《〈『「\"“']+|[》〉』」\"”']+$", "", t).strip()
    return t


def _is_plain(t: str) -> bool:
    if t in PLAIN_LABELS or _EVENT.fullmatch(t):
        return True
    return any(word in t for word in ("其他", "互动", "动态", "资讯", "无更新"))


def normalize_topic_label(text: str) -> str:
    """把任意写法的分组标题收敛成统一口径：作品名《X》，非作品类纯文本。"""
    t = _clean(text)
    if not t:
        return (text or "").strip()
    if _is_plain(t):
        return t
    for work in WORKS:
        if re.fullmatch(work["aliases"], t, re.I) or re.search(work["pattern"], t):
            return work["label"]
    # 新作品/LLM 临时主题：统一补书名号，避免又出现「有的带有的不带」。
    return f"《{t}》"


def normalize_analysis(analysis: str) -> str:
    """只规范化周报里独占一行的加粗分组标题，其余正文逐字保留。"""
    out = []
    for line in (analysis or "").split("\n"):
        stripped = line.strip()
        m = re.fullmatch(r"\*\*(.+?)\*\*", stripped)
        if m:
            label = normalize_topic_label(m.group(1))
            out.append(f"**{label}**" if label != m.group(1) else line)
        else:
            out.append(line)
    return "\n".join(out)


def classify_item(item: dict) -> str:
    """日报归类：按作品名分组；无法判定作品时才退回展会/互动/其他。

    与旧口径的区别：不再只认《剑星》和《NIKKE》，LUFONA、Pragmata、
    Project Sanguis、Codename: Rain 等各自归入对应的作品名下。
    """
    kind = item.get("kind")
    source = item.get("source_tweet") or {}
    parent = item.get("reply_parent") or {}
    own = item.get("text") or ""
    src = source.get("text") or ""
    if kind == "reply":
        evidence = (parent.get("text") or "") + " " + own
        tags = parent.get("hashtags") or []
        if isinstance(tags, list):
            evidence += " " + " ".join(tag for tag in tags if isinstance(tag, str))
    elif kind == "retweet":
        evidence = src
    else:
        evidence = own + " " + src
    evidence = re.sub(r"https?://\S+|@[A-Za-z0-9_]+", " ", evidence)

    hits = []
    for order, work in enumerate(WORKS):
        m = re.search(work["pattern"], evidence)
        if m:
            hits.append((m.start(), order, work["label"]))
    if hits:
        return min(hits)[2]

    # 源账号兜底：官方账号发的动态即使正文没写作品名，也归到对应作品。
    handle = (source.get("handle") or "").lower()
    if kind == "retweet" and handle:
        for work in WORKS:
            for hint in work["handles"]:
                if (handle.startswith(hint) if hint.endswith("_") else handle == hint):
                    return work["label"]

    event = _EVENT.search(evidence)
    if event:
        return f"G-STAR {event.group(1)}"
    return "互动回复" if kind == "reply" else "其他动态"
