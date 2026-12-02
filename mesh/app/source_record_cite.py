"""沟通原始记录：确定性补链 + 去掉无 URL 的虚标「有原始记录」。

契约见 prompts/extract_T1.md：有 http(s) 才可标「有原始记录」，并把完整 URL
接到 source_label；仅标题 / 无链接不得冒充已挂。
"""
from __future__ import annotations

import json
import re
from typing import Any

_URL_RE = re.compile(r"https?://[^\s)\]>\"'，,；;]+", re.I)
_MD_LINK_RE = re.compile(r"\[([^\]]*)\]\((https?://[^)\s]+)\)", re.I)
# 展示层虚标（含全角括号）
_CLAIM_RE = re.compile(
    r"（有原始记录）|\(有原始记录\)|已挂原始记录|有原始记录"
)
_EMPTY_TALK_RE = re.compile(
    r"沟通交流\s*[，,.]?\s*已挂原始记录"
)
_RECORD_N_RE = re.compile(r"记录\s*(\d+)")


def _url_looks_complete(url: str) -> bool:
    u = (url or "").strip().rstrip(".,;:。、）)")
    if len(u) < 12 or "://" not in u:
        return False
    host = u.split("://", 1)[-1].split("/", 1)[0]
    if "." not in host:
        return False
    # 至少 host.tld；拒绝对半截 https://ab
    parts = host.rsplit(".", 1)
    if len(parts) != 2 or len(parts[1]) < 2:
        return False
    return True


def extract_complete_urls(*blobs: str) -> list[str]:
    """从正文 / markdown 链抽出完整 URL（去重保序）。"""
    out: list[str] = []
    for blob in blobs:
        s = blob or ""
        for m in _MD_LINK_RE.finditer(s):
            u = (m.group(2) or "").strip().rstrip(".,;:。、）)")
            if _url_looks_complete(u) and u not in out:
                out.append(u)
        for m in _URL_RE.findall(s):
            u = m.rstrip(".,;:。、）)")
            if _url_looks_complete(u) and u not in out:
                out.append(u)
    return out


def _pointer_as_url(pointer: str) -> str:
    p = (pointer or "").strip().strip("<>")
    if not p or any(ch.isspace() for ch in p):
        return ""
    if p.startswith(("http://", "https://")):
        return p if _url_looks_complete(p) else ""
    if re.match(r"^(?:www\.)?[A-Za-z0-9.-]+\.[A-Za-z]{2,}/[A-Za-z0-9_./%-]+$", p):
        cand = "https://" + p.lstrip("/")
        return cand if _url_looks_complete(cand) else ""
    return ""


def _bare_pointer(pointer: str) -> str:
    p = pointer or ""
    m = re.match(r"^§sd:[a-f0-9]+\|(.*)$", p, re.I)
    return (m.group(1) if m else p).strip()


def extract_source_record_block(source_text: str, pointer: str) -> str:
    """从聚合 sources.text 按 pointer（如「记录2」）切出单条沟通块。"""
    bare = _bare_pointer(pointer)
    mnum = _RECORD_N_RE.search(bare)
    if not mnum:
        return ""
    n = mnum.group(1)
    m = re.search(
        rf"#####\s*记录\s*{n}\b.*?(?=\n#####\s*记录\s*\d+|\Z)",
        source_text or "",
        re.S,
    )
    return (m.group(0) or "").strip() if m else ""


def _signals_list(raw: Any) -> list:
    if isinstance(raw, list):
        return list(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            v = json.loads(raw)
            if isinstance(v, list):
                return list(v)
        except Exception:
            pass
        return [raw]
    return []


def _strip_claims(s: str) -> str:
    t = _EMPTY_TALK_RE.sub("源仅标题、无妙记链接", s or "")
    t = _CLAIM_RE.sub("", t)
    t = re.sub(r"[ \t]{2,}", " ", t)
    t = re.sub(r"·\s*·", "·", t)
    t = re.sub(r"（\s*）|\(\s*\)", "", t)
    return t.strip(" ·，,")


def _label_without_urls(label: str) -> str:
    t = _MD_LINK_RE.sub("", label or "")
    t = _URL_RE.sub("", t)
    return _strip_claims(t).strip(" ·")


def collect_grounded_urls(item: dict, *, source_text: str = "") -> list[str]:
    """只收条目自身或「记录 N」块里的 URL。

    禁止回退到整份 sources.text：否则会把材料里第一个问卷/外链
    误挂到该来源下每一条（读者点开对不上）。
    """
    blobs = [
        str(item.get("text") or ""),
        str(item.get("raw_snippet") or ""),
    ]
    ptr = str(item.get("pointer") or "")
    pu = _pointer_as_url(_bare_pointer(ptr))
    if pu:
        blobs.append(pu)
    if source_text:
        block = extract_source_record_block(source_text, ptr)
        if block:
            blobs.append(block)
    return extract_complete_urls(*blobs)


def collect_item_urls(item: dict, *, source_text: str = "") -> list[str]:
    """条目可引用 URL：优先落地依据；无 source_text 时才保留 label 上已有链。"""
    grounded = collect_grounded_urls(item, source_text=source_text)
    if grounded:
        return grounded
    if source_text:
        # 有整份材料上下文时：不信任 label 上可能误挂的链
        return []
    return extract_complete_urls(str(item.get("source_label") or ""))


def harden_item_source_cite(item: dict, *, source_text: str = "") -> dict:
    """就地修正单条 item：有落地链则接到 source_label；无链则去掉虚标与误挂链。"""
    if not isinstance(item, dict):
        return item
    urls = collect_item_urls(item, source_text=source_text)
    sl = str(item.get("source_label") or "").strip()
    text = str(item.get("text") or "")
    raw = str(item.get("raw_snippet") or "")
    signals = _signals_list(item.get("signals"))

    if urls:
        primary = urls[0]
        # source_label：保留文案，确保末尾带 primary（清掉其它误挂链）
        stem = _label_without_urls(sl) if sl else ""
        if stem:
            # 有链才保留/补上「（有原始记录）」
            if "有原始记录" not in stem and "沟通记录" in stem:
                if not stem.endswith("（有原始记录）"):
                    stem = stem.rstrip(" ·") + "（有原始记录）"
            new_sl = f"{stem} {primary}".strip()
        else:
            new_sl = primary
        item["source_label"] = new_sl
        # text / raw：若虚标空话且无链文，不在这里大改要点；仅当全文无链时把 primary 补进 text 末尾（问答可点）
        if primary not in text and _CLAIM_RE.search(text) and not extract_complete_urls(text):
            item["text"] = (text.rstrip() + " " + primary).strip()
        if primary not in raw and raw and not extract_complete_urls(raw):
            if _CLAIM_RE.search(raw) or _EMPTY_TALK_RE.search(raw):
                item["raw_snippet"] = (raw.rstrip() + " " + primary).strip()
        # signals：确保有「有原始记录」、去掉「无原始记录」
        sig2 = []
        seen_has = False
        for s in signals:
            ss = str(s)
            if ss in ("无原始记录", "无原文"):
                continue
            if ss == "有原始记录":
                seen_has = True
            sig2.append(s)
        if not seen_has:
            sig2.append("有原始记录")
        item["signals"] = sig2
        return item

    # 无落地 URL：去掉虚标，并剥掉 label 上无依据的链（修复整份材料误挂）
    stem = _label_without_urls(sl) if sl else ""
    claimed = bool(
        _CLAIM_RE.search(sl)
        or _CLAIM_RE.search(text)
        or _CLAIM_RE.search(raw)
        or any(str(s) == "有原始记录" for s in signals)
        or (source_text and extract_complete_urls(sl))
    )
    if stem and stem != sl:
        item["source_label"] = _strip_claims(stem) if claimed else stem
    elif sl and claimed:
        item["source_label"] = _strip_claims(sl)
    if not claimed and stem == sl:
        return item

    if text:
        item["text"] = _strip_claims(text)
    if raw:
        item["raw_snippet"] = _strip_claims(raw)
    sig2 = []
    had_has = False
    for s in signals:
        ss = str(s)
        if ss == "有原始记录":
            had_has = True
            continue
        if ss == "无原始记录":
            continue
        sig2.append(s)
    if had_has or claimed:
        sig2.append("无原始记录")
    item["signals"] = sig2
    return item


def harden_items_source_cite(
    items: list[dict], *, source_text: str = ""
) -> list[dict]:
    for it in items or []:
        if isinstance(it, dict):
            harden_item_source_cite(it, source_text=source_text)
    return items


def _fix_claim_string(s: str, *, url: str = "") -> str:
    t = (s or "").strip()
    if not t:
        return t
    if url and _url_looks_complete(url):
        stem = _label_without_urls(t)
        if "沟通记录" in stem and "有原始记录" not in stem:
            stem = stem.rstrip(" ·") + "（有原始记录）"
        # 只保留查到的落地链，清掉行里其它误挂 URL
        return f"{stem} {url}".strip() if stem else url
    # 无落地链：剥掉行内已有 URL，避免草稿保留整份材料误挂的首链
    if extract_complete_urls(t):
        stem = _label_without_urls(t)
        return _strip_claims(stem) if stem else ""
    if _CLAIM_RE.search(t) or _EMPTY_TALK_RE.search(t):
        return _strip_claims(t)
    return t


def harden_draft_source_cites(draft: dict, items: list[dict] | None = None) -> dict:
    """预览草稿展示层：来源行有虚标则去；若 items 能提供 URL 则补上。

    不把 HTML 写入草稿；读者页 urlize 负责 <a>。
    """
    if not isinstance(draft, dict):
        return draft

    # stem(无 URL 文案) -> primary url；只用条目落地链，避免互相串挂
    stem_url: dict[str, str] = {}
    for it in items or []:
        if not isinstance(it, dict):
            continue
        sl = str(it.get("source_label") or "")
        urls = collect_grounded_urls(it) or extract_complete_urls(sl)
        if not urls:
            continue
        stem = _label_without_urls(sl)
        if stem and len(stem) >= 6:
            stem_url[stem] = urls[0]

    def _lookup_url(s: str) -> str:
        stem = _label_without_urls(s)
        if not stem:
            return ""
        if stem in stem_url:
            return stem_url[stem]
        # 仅允许「草稿来源文案是 item stem 的前缀」且足够长，禁止互相包含串挂
        if len(stem) >= 12:
            for k, u in stem_url.items():
                if len(k) >= 12 and (stem.startswith(k) or k.startswith(stem)):
                    return u
        return ""

    def fix(s: str) -> str:
        return _fix_claim_string(s, url=_lookup_url(s))

    for r in draft.get("relations") or []:
        if not isinstance(r, dict):
            continue
        srcs = r.get("sources")
        if isinstance(srcs, list):
            r["sources"] = [fix(str(x)) if x is not None else x for x in srcs]

    for c in draft.get("contacts") or []:
        if not isinstance(c, dict):
            continue
        srcs = c.get("sources")
        if isinstance(srcs, list):
            c["sources"] = [fix(str(x)) if x is not None else x for x in srcs]
        for g in c.get("groups") or []:
            if not isinstance(g, dict):
                continue
            for it in g.get("items") or []:
                if not isinstance(it, dict):
                    continue
                rows = it.get("rows")
                if not isinstance(rows, list):
                    continue
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    k = str(row.get("k") or "")
                    if "来源" in k and row.get("v") is not None:
                        row["v"] = fix(str(row.get("v") or ""))

    for section in ("keywords", "plans"):
        block = draft.get(section)
        if not isinstance(block, dict):
            continue
        srcs = block.get("sources")
        if isinstance(srcs, list):
            block["sources"] = [fix(str(x)) if x is not None else x for x in srcs]
        for g in block.get("groups") or []:
            if not isinstance(g, dict):
                continue
            for it in g.get("items") or []:
                if not isinstance(it, dict):
                    continue
                rows = it.get("rows")
                if not isinstance(rows, list):
                    continue
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    k = str(row.get("k") or "")
                    if "来源" in k and row.get("v") is not None:
                        row["v"] = fix(str(row.get("v") or ""))

    for v in draft.get("views") or []:
        if isinstance(v, dict) and v.get("source") is not None:
            v["source"] = fix(str(v.get("source") or ""))

    return draft
