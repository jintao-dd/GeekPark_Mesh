"""source_record_cite：补链 + 去虚标。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.source_record_cite import (
    harden_draft_source_cites,
    harden_item_source_cite,
    extract_complete_urls,
)


def test_append_url_from_source_record_block():
    src = """##### 记录 10
- **沟通对象**: Edward
- **原始记录（妙记/文档）**: [https://geek.feishu.cn/wiki/HeygoDoc](https://geek.feishu.cn/wiki/HeygoDoc)
"""
    it = {
        "pointer": "记录10",
        "source_label": "编辑部沟通记录 · 与 Heygo Edward 的对话（有原始记录）",
        "text": "Heygo · Edward（创始人）：一次沟通",
        "raw_snippet": "Heygo · Edward（创始人）：一次沟通",
        "signals": ["一手", "有原始记录"],
    }
    harden_item_source_cite(it, source_text=src)
    assert "https://geek.feishu.cn/wiki/HeygoDoc" in it["source_label"]
    assert "有原始记录" in it["source_label"]
    assert "有原始记录" in it["signals"]


def test_strip_false_claim_when_title_only():
    src = """##### 记录 2
- **沟通对象**: Mike
- **原始记录（妙记/文档）**: 极客公园&VibeSay AI
"""
    it = {
        "pointer": "记录2",
        "source_label": "编辑部沟通记录 · 与 VibeSay Mike 的对话（有原始记录）",
        "text": "沟通交流，已挂原始记录",
        "raw_snippet": "沟通交流，已挂原始记录",
        "signals": ["一手", "有原始记录"],
    }
    harden_item_source_cite(it, source_text=src)
    assert "有原始记录" not in it["source_label"]
    assert "https://" not in it["source_label"]
    assert "已挂原始记录" not in it["text"]
    assert "无原始记录" in it["signals"]
    assert "有原始记录" not in it["signals"]


def test_keep_existing_url_on_label():
    it = {
        "source_label": "编辑部沟通记录 · 与氧刻韩乾源的对话（有原始记录） https://geek.feishu.cn/wiki/ABC",
        "text": "要点",
        "signals": ["有原始记录"],
    }
    harden_item_source_cite(it, source_text="")
    assert it["source_label"].count("https://") == 1
    assert it["source_label"].endswith("https://geek.feishu.cn/wiki/ABC")


def test_does_not_stamp_first_url_from_whole_source():
    """周报/例会正文里的问卷、外链不能挂到每一条。"""
    src = (
        "Global Partnership 工作周报\n"
        "报名问卷：https://wj.qq.com/s2/28655421/bc93/\n"
        "二、商业营收\n"
        "蚂蚁战投：有意向赞助 CES 边会\n"
    )
    it = {
        "pointer": "二、商业营收进展",
        "source_label": "Global Partnership 工作周报提及 https://wj.qq.com/s2/28655421/bc93/",
        "text": "蚂蚁战投：有意向赞助 CES 边会",
        "raw_snippet": "蚂蚁战投：有意向赞助 CES 边会",
        "signals": ["有原始记录"],
    }
    harden_item_source_cite(it, source_text=src)
    assert "wj.qq.com" not in it["source_label"]
    assert "https://" not in it["source_label"]
    assert "有原始记录" not in it["source_label"]
    assert "无原始记录" in it["signals"]


def test_record_block_url_still_attached():
    src = (
        "杂链 https://example.com/noise\n"
        "##### 记录 3\n"
        "- **原始记录（妙记/文档）**: https://geek.feishu.cn/wiki/OnlyThis\n"
    )
    it = {
        "pointer": "记录3",
        "source_label": "编辑部沟通记录 · 与某人的对话（有原始记录）",
        "text": "一次沟通",
        "raw_snippet": "一次沟通",
        "signals": ["有原始记录"],
    }
    harden_item_source_cite(it, source_text=src)
    assert "wiki/OnlyThis" in it["source_label"]
    assert "example.com/noise" not in it["source_label"]


def test_draft_tip_source_gets_url_or_strips_claim():
    items = [
        {
            "source_label": "编辑部沟通记录 · 与 Heygo Edward 的对话（有原始记录） https://geek.feishu.cn/wiki/HeygoDoc",
            "text": "x",
        }
    ]
    draft = {
        "contacts": [
            {
                "groups": [
                    {
                        "items": [
                            {
                                "name": "Heygo",
                                "rows": [
                                    {
                                        "k": "来源",
                                        "v": "编辑部沟通记录 · 与 Heygo Edward 的对话（有原始记录）",
                                    }
                                ],
                            }
                        ]
                    }
                ],
                "sources": ["编辑部沟通记录 · 与 Heygo Edward 的对话（有原始记录）"],
            }
        ],
        "relations": [
            {
                "sources": [
                    "编辑部沟通记录 · 与无人公司的对话（有原始记录）",
                ]
            }
        ],
    }
    harden_draft_source_cites(draft, items)
    tip = draft["contacts"][0]["groups"][0]["items"][0]["rows"][0]["v"]
    assert "wiki/HeygoDoc" in tip
    # 无匹配 item 的虚标来源应去掉「有原始记录」
    assert "有原始记录" not in draft["relations"][0]["sources"][0]


def test_extract_urls_from_markdown():
    urls = extract_complete_urls(
        "见 [纪要](https://geek.feishu.cn/wiki/XYZ) 与 https://about.geekpark.net/a/b"
    )
    assert urls[0] == "https://geek.feishu.cn/wiki/XYZ"
    assert "about.geekpark.net" in urls[1]
