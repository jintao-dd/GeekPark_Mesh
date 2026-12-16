"""⑧ 飞书 Bot 事件接线（只接线，不扩大脑）。

飞书事件 →（可选）解密 → 立即回思考卡片 → 后台 Agent → Patch 最终卡片。
HTTP 回调必须在数秒内返回；重活进后台线程。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import base64
import hashlib
import hmac
import json
import logging
import os
import re
import threading
import time
from typing import Any

from . import feishu_api, feishu_cards
from .harness import envelope_from_payload
from .runtime import handle_message

# 飞书消息 job 线程池：避免突发流量下无限制创建 OS 线程
_FEISHU_JOB_POOL: ThreadPoolExecutor | None = None
_FEISHU_JOB_POOL_LOCK = threading.Lock()


def _get_feishu_job_pool() -> ThreadPoolExecutor:
    global _FEISHU_JOB_POOL
    if _FEISHU_JOB_POOL is None:
        with _FEISHU_JOB_POOL_LOCK:
            if _FEISHU_JOB_POOL is None:
                max_workers = int(os.environ.get("MESH_FEISHU_JOB_WORKERS") or 32)
                _FEISHU_JOB_POOL = ThreadPoolExecutor(
                    max_workers=max_workers,
                    thread_name_prefix="feishu-bot-msg",
                )
    return _FEISHU_JOB_POOL

log = logging.getLogger("mesh.feishu_bot")


def _true_stream_enabled() -> bool:
    """生成期真流式（边生成边改思考卡）。默认关。

    产品路径：思考卡空转 → 终稿就绪后另发答案卡并流式上屏。
    FEISHU_TRUE_STREAM=1 可回到旧的「同卡边生成边推」。
    """
    flag = (os.environ.get("FEISHU_TRUE_STREAM") or "0").strip().lower()
    return flag in ("1", "true", "yes", "on")


def _stream_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name) or default))
    except Exception:
        return default


# 仅 FEISHU_TRUE_STREAM=1 时使用（同卡边生成边推）
_STREAM_OPEN_CHARS = _stream_int("FEISHU_STREAM_OPEN_CHARS", 1)
_STREAM_STEP_CHARS = _stream_int("FEISHU_STREAM_STEP_CHARS", 12)
_STREAM_MIN_INTERVAL_S = max(
    0.05, _stream_int("FEISHU_STREAM_MIN_INTERVAL_MS", 100) / 1000.0
)

# 与 runtime 「新对话」指令一致：不发思考卡，直接流式短回
_RESET_CMD_RE = re.compile(
    r"^\s*(新对话|清空对话|清空会话|清除上下文|忘掉刚才|重新开始|reset(?:\s*chat)?)\s*[。.!！]?\s*$",
    re.I,
)


def _is_reset_conversation_cmd(text: str) -> bool:
    return bool(_RESET_CMD_RE.match(str(text or "").strip()))

# 保证 docker logs 能看到（uvicorn 下未单独配 handler 时也可能丢）
_uv = logging.getLogger("uvicorn.error")


def _elog(msg: str, *args: Any) -> None:
    try:
        log.info(msg, *args)
    except Exception:
        pass
    try:
        _uv.info("[feishu_bot] " + msg, *args)
    except Exception:
        print("[feishu_bot]", msg % args if args else msg, flush=True)

_DEDUP_LOCK = threading.Lock()
_DEDUP: dict[str, float] = {}
_DEDUP_TTL_S = 15 * 60
# 共享 KV 去重：多 uvicorn worker / 多实例一致；进程 dict 仅作加速


def _verification_token() -> str:
    return (os.environ.get("FEISHU_VERIFICATION_TOKEN") or "").strip()


def _encrypt_key() -> str:
    return (os.environ.get("FEISHU_ENCRYPT_KEY") or "").strip()


def decrypt_feishu_encrypt(encrypt_b64: str, encrypt_key: str | None = None) -> str:
    """解密飞书 Encrypt Key 密文（AES-256-CBC · SHA256(key) · PKCS7）。"""
    key_s = (encrypt_key if encrypt_key is not None else _encrypt_key()).strip()
    if not key_s:
        raise ValueError("FEISHU_ENCRYPT_KEY missing")
    try:
        from Crypto.Cipher import AES  # pycryptodome
    except ImportError as e:
        raise RuntimeError("pycryptodome required for Feishu encrypt decrypt") from e

    blob = base64.b64decode(encrypt_b64)
    if len(blob) < 16:
        raise ValueError("ciphertext too short")
    iv, ct = blob[:16], blob[16:]
    key = hashlib.sha256(key_s.encode("utf-8")).digest()
    plain = AES.new(key, AES.MODE_CBC, iv).decrypt(ct)
    pad = plain[-1]
    if pad < 1 or pad > 16:
        raise ValueError("bad pkcs7 padding")
    plain = plain[:-pad]
    return plain.decode("utf-8")


def unwrap_feishu_body(body: dict[str, Any]) -> dict[str, Any]:
    """若推送为 Encrypt Key 密文包，则解密为业务 JSON。

    安全：只要带 `encrypt` 就**必须**解密。历史实现会在包里同时出现
    `event`/`header`/`challenge` 时直接当明文放行，攻击者只要在密文包里
    额外塞一个 `event` 键即可绕过解密与后续校验，故这里一律解密。
    """
    body = body or {}
    enc = body.get("encrypt")
    if not enc:
        return body
    raw = decrypt_feishu_encrypt(str(enc))
    obj = json.loads(raw)
    if not isinstance(obj, dict):
        raise ValueError("decrypted feishu body is not object")
    return obj


def _parse_feishu_request_ts(ts_raw: str) -> tuple[float | None, str]:
    """解析 X-Lark-Request-Timestamp → epoch 秒。

    兼容：纯秒 / 毫秒 / 带引号 / 逗号拼接取首段。
    """
    s = str(ts_raw or "").strip().strip('"').strip("'")
    if not s:
        return None, "empty"
    if "," in s:
        s = s.split(",", 1)[0].strip()
    try:
        val = float(s)
    except Exception:
        return None, f"unparsed:{s[:32]}"
    # 毫秒时间戳（约 1e12+）
    if val > 1e12:
        val = val / 1000.0
    return val, "ok"


def verify_feishu_signature(
    headers: Any,
    raw_body: bytes,
) -> tuple[bool, str]:
    """校验飞书回调签名（X-Lark-Signature）。

    - 事件 / 新版卡片（card.action.trigger）：sha256(ts+nonce+encrypt_key+body)
    - 旧版卡片（card.action.trigger_v1）：sha1(ts+nonce+verification_token+body)
      （飞书文档明确旧卡片不支持 Encrypt Key 验签）
    - 未配置 Encrypt Key 且无 Verification Token：无从校验，返回 (True, "no_key")
    - 无签名头：FEISHU_SIGNATURE_REQUIRED=1 时拒绝，否则放行（记警告）
    """
    key_s = _encrypt_key()
    token_s = _verification_token()
    if not key_s and not token_s:
        return True, "no_key"
    get = getattr(headers, "get", None)
    if not callable(get):
        return True, "no_headers"
    sig = str(get("X-Lark-Signature") or get("x-lark-signature") or "").strip()
    ts = str(
        get("X-Lark-Request-Timestamp")
        or get("x-lark-request-timestamp")
        or ""
    ).strip()
    nonce = str(
        get("X-Lark-Request-Nonce") or get("x-lark-request-nonce") or ""
    ).strip()
    if not sig:
        required = (os.environ.get("FEISHU_SIGNATURE_REQUIRED") or "0").strip().lower()
        if required in ("1", "true", "yes", "on"):
            return False, "missing_signature"
        log.warning("feishu signature header absent; set FEISHU_SIGNATURE_REQUIRED=1 to enforce")
        return True, "no_signature"
    if not ts or not nonce:
        return False, "missing_timestamp_or_nonce"
    ts_val, ts_reason = _parse_feishu_request_ts(ts)
    ttl = float(os.environ.get("FEISHU_SIGNATURE_TTL_S") or 300)
    if ts_val is None:
        # 时间戳解析失败仍尝试验签（签名用原始 ts 字符串）；验签通过则放行
        _elog("feishu timestamp parse failed raw=%r reason=%s; try sig only", ts[:64], ts_reason)
    else:
        age = abs(time.time() - ts_val)
        if age > ttl:
            return False, "stale_timestamp"
    body = raw_body or b""
    # 签名用请求头原始 ts 字符串（与飞书算法一致），不要改写成 float
    # 1) 新版事件/卡片：Encrypt Key + SHA256
    matched = ""
    if key_s:
        expect256 = hashlib.sha256((ts + nonce + key_s).encode("utf-8") + body).hexdigest()
        if hmac.compare_digest(expect256, sig):
            matched = "ok_sha256"
    # 2) 旧版卡片 card.action.trigger_v1：Verification Token + SHA1
    if not matched and token_s:
        expect1 = hashlib.sha1((ts + nonce + token_s).encode("utf-8") + body).hexdigest()
        if hmac.compare_digest(expect1, sig):
            matched = "ok_sha1"
    if not matched:
        return False, "bad_signature"
    dedup_ts = int(ts_val) if ts_val is not None else int(time.time())
    if _dedup_seen(f"sig:{nonce}:{dedup_ts}"):
        return False, "replayed_nonce"
    return True, matched


def _extract_text(content: str) -> str:
    raw = (content or "").strip()
    if not raw:
        return ""
    try:
        obj = json.loads(raw)
        if isinstance(obj, dict):
            t = str(obj.get("text") or "").strip()
            if t:
                return t
            if obj.get("content") is not None:
                return _extract_post_text(obj)
            # 已是 JSON 对象但 text 为空 → 空串，不要把整段 JSON 当正文
            return ""
    except Exception:
        pass
    return raw


def _extract_post_text(obj: Any) -> str:
    """飞书 post 富文本 → 纯文本。"""
    if obj is None:
        return ""
    if isinstance(obj, str):
        try:
            obj = json.loads(obj)
        except Exception:
            return obj.strip()
    if not isinstance(obj, dict):
        return str(obj).strip()
    title = str(obj.get("title") or "").strip()
    parts: list[str] = []
    if title:
        parts.append(title)
    blocks = obj.get("content")
    if isinstance(blocks, list):
        for row in blocks:
            if not isinstance(row, list):
                continue
            for cell in row:
                if not isinstance(cell, dict):
                    continue
                tag = str(cell.get("tag") or "")
                if tag in ("text", "a", "emotion"):
                    t = str(cell.get("text") or cell.get("content") or "").strip()
                    if t:
                        parts.append(t)
                elif tag == "at":
                    name = str(cell.get("user_name") or cell.get("text") or "").strip()
                    if name:
                        parts.append("@" + name)
    elif isinstance(blocks, str):
        parts.append(blocks.strip())
    return " ".join(parts).strip()


def parse_im_message(event: dict[str, Any]) -> dict[str, Any] | None:
    """从飞书 im.message 事件抽出 harness payload。失败返回 None。"""
    event = event or {}
    # 兼容少数把 message 摊平在 event 根上的形态
    msg = event.get("message") or {}
    if isinstance(msg, str):
        try:
            msg = json.loads(msg)
        except Exception:
            msg = {}
    if not isinstance(msg, dict):
        msg = {}
    if not msg and event.get("message_type") and (event.get("chat_id") or event.get("content") is not None):
        msg = event
    sender = event.get("sender") or {}
    if isinstance(sender, str):
        try:
            sender = json.loads(sender)
        except Exception:
            sender = {}
    if not isinstance(sender, dict):
        sender = {}
    sender_id = sender.get("sender_id") or {}
    if isinstance(sender_id, str):
        try:
            sender_id = json.loads(sender_id)
        except Exception:
            sender_id = {}
    if not isinstance(sender_id, dict):
        sender_id = {}
    if not sender_id and event.get("open_id"):
        sender_id = {"open_id": event.get("open_id")}
    sender_type = str(sender.get("sender_type") or event.get("sender_type") or "user").strip().lower()
    if sender_type and sender_type not in ("user",):
        log.info(
            "feishu parse skip sender_type=%s keys=%s",
            sender_type,
            list(event.keys())[:8],
        )
        return None
    # 优先 open_id；少数租户回调只给 user_id
    open_id = str(
        sender_id.get("open_id")
        or sender_id.get("user_id")
        or event.get("open_id")
        or ""
    ).strip()
    chat_id = str(msg.get("chat_id") or event.get("chat_id") or "").strip()
    chat_type = str(msg.get("chat_type") or event.get("chat_type") or "").strip().lower()
    msg_type = str(msg.get("message_type") or event.get("message_type") or "").strip().lower()
    message_id = str(msg.get("message_id") or event.get("message_id") or "").strip()
    # text + post（飞书富文本输入）都收；图片/文件等暂不处理
    if msg_type and msg_type not in ("text", "post"):
        log.info(
            "feishu parse skip msg_type=%s message_id=%s",
            msg_type,
            message_id[:24],
        )
        return None
    content = msg.get("content") if "content" in msg else event.get("content")
    if isinstance(content, dict):
        if msg_type == "post":
            text = _extract_post_text(content)
        else:
            text = str(content.get("text") or "").strip() or _extract_post_text(content)
    else:
        raw_c = str(content or "")
        text = _extract_post_text(raw_c) if msg_type == "post" else _extract_text(raw_c)
    mentions = _parse_mentions(msg.get("mentions") or event.get("mentions") or [])
    # 群聊 @机器人 会留下 @_user_1；不剥掉则确认写整句匹配失败
    if text:
        try:
            from .conversation import normalize_query

            text = normalize_query(text)
        except Exception:
            pass
    # normalize 会去掉 @；把有 open_id 的真人姓名写回正文，供同事层读懂（结构化仍在 mentions）
    if mentions:
        labels = []
        for m in mentions:
            oid = str(m.get("open_id") or "").strip()
            name = str(m.get("name") or "").strip()
            if not oid:
                continue
            labels.append(f"@{name}" if name else f"@{oid}")
        if labels:
            text = (" ".join(labels) + (" " + text if text else "")).strip()
    if not text:
        # 空正文不入队：否则会落库「问：」空白，还去跑 Ask（见 qa#511）。
        # 图片/文件/表情等非 text|post 上面已 skip；此处覆盖 text/post 抽不出字、
        # 以及旧版 event_callback 误带 open_id 的空壳回调。
        log.info(
            "feishu parse skip empty text msg_type=%s chat=%s open_id=%s message_id=%s",
            msg_type or "-",
            chat_id[:16],
            (open_id or "")[:16],
            message_id[:24],
        )
        return None
    channel = "feishu_group" if chat_type == "group" else "feishu_dm"
    return {
        "text": text,
        "channel": channel,
        "feishu_open_id": open_id,
        "chat_id": chat_id,
        # 只用话题 thread_id；切勿把 root_id（回复某条消息）当成会话隔离键，
        # 否则「准备写入」与「确认」会落到不同 session，pending_write 必丢。
        "thread_id": str(msg.get("thread_id") or "").strip(),
        "session_id": str(chat_id or "").strip(),
        "inbound_message_id": message_id,
        "mentions": mentions,
    }


def _parse_mentions(raw: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not isinstance(raw, list):
        return out
    for m in raw:
        if not isinstance(m, dict):
            continue
        mid = m.get("id") if isinstance(m.get("id"), dict) else {}
        oid = str(
            (mid or {}).get("open_id")
            or m.get("open_id")
            or m.get("member_id")
            or ""
        ).strip()
        key = str(m.get("key") or "").strip()
        name = str(m.get("name") or "").strip()
        if not oid and not name:
            continue
        out.append({"key": key, "open_id": oid, "name": name})
    return out


def group_require_at_enabled() -> bool:
    """群聊是否必须 @ 本机器人才答。默认开；MESH_FEISHU_GROUP_REQUIRE_AT=0 可关。"""
    flag = (os.environ.get("MESH_FEISHU_GROUP_REQUIRE_AT") or "1").strip().lower()
    return flag not in ("0", "false", "no", "off")


def mentions_include_bot(
    mentions: list[dict[str, Any]] | None, *, bot_open_id: str
) -> bool:
    """mentions 里是否包含本机器人 open_id。"""
    want = (bot_open_id or "").strip()
    if not want:
        return False
    for m in mentions or []:
        if not isinstance(m, dict):
            continue
        if str(m.get("open_id") or "").strip() == want:
            return True
    return False


def group_message_addressed_to_bot(payload: dict[str, Any]) -> bool:
    """群聊消息是否 @ 了本 bot。私聊恒为 True。"""
    if str(payload.get("channel") or "") != "feishu_group":
        return True
    if not group_require_at_enabled():
        return True
    bot_oid = ""
    try:
        bot_oid = feishu_api.get_bot_open_id()
    except Exception as e:
        log.warning("feishu group @-gate: bot open_id unavailable: %s", e)
    if not bot_oid:
        # 拿不到 bot id 时宁可不答，避免群聊刷屏
        log.warning("feishu group @-gate: empty bot open_id; skip group message")
        return False
    ok = mentions_include_bot(payload.get("mentions"), bot_open_id=bot_oid)
    if not ok:
        log.info(
            "feishu group skip (no @bot) chat=%s mentions=%s",
            str(payload.get("chat_id") or "")[:16],
            len(payload.get("mentions") or []),
        )
    return ok


def _dedup_seen(message_id: str) -> bool:
    """True = 已处理过，应跳过。

    优先共享 KV（mesh_agent_kv kind=feishu_dedup），多 worker 一致；
    KV 不可用时回退进程内 dict。
    """
    mid = (message_id or "").strip()
    if not mid:
        return False
    now = time.time()
    # 1) 进程内快路径
    with _DEDUP_LOCK:
        stale = [k for k, t in _DEDUP.items() if now - t > _DEDUP_TTL_S]
        for k in stale:
            _DEDUP.pop(k, None)
        if mid in _DEDUP:
            return True

    # 2) 共享 KV：已存在 → 重复；否则写入
    try:
        from . import session_kv

        existing = session_kv.read("feishu_dedup", mid)
        if isinstance(existing, dict) and existing.get("seen"):
            with _DEDUP_LOCK:
                _DEDUP[mid] = now
            return True
        session_kv.write(
            "feishu_dedup",
            mid,
            {"seen": 1, "at": now},
        )
        # 偶尔回收过期（尽力；失败忽略）
        if hash(mid) % 32 == 0:
            try:
                session_kv.purge_expired("feishu_dedup", int(_DEDUP_TTL_S))
            except Exception:
                pass
    except Exception:
        pass

    with _DEDUP_LOCK:
        _DEDUP[mid] = now
        return False


def _receive_target(payload: dict[str, Any]) -> tuple[str, str]:
    """返回 (receive_id, receive_id_type)。优先 chat_id。"""
    chat_id = str(payload.get("chat_id") or "").strip()
    open_id = str(payload.get("feishu_open_id") or "").strip()
    if chat_id:
        return chat_id, "chat_id"
    if open_id:
        return open_id, "open_id"
    raise ValueError("no chat_id/open_id to reply")


def _schedule_stage_ticker(
    *,
    mode: str,
    query: str,
    done: threading.Event,
    card_lock: threading.Lock,
    message_id: str = "",
    card_id: str = "",
    seq: feishu_api.CardSeq | None = None,
    progress_holder: list[str] | None = None,
    answer_started: threading.Event | None = None,
) -> None:
    """等待中动态轮播阶段文案；优先展示 Supervisor progress，无则按步骤递增。

    UX：
    - spinner ~200ms/帧（够活，又不至于打爆飞书 API / 抢答案推送锁）；
    - 阶段文案约 1.6s 换一句；
    - 约 8s 后降到 ~400ms/帧；
    - body 未变则跳过飞书调用。
    """

    def _run() -> None:
        stage_index = 0
        tick = 0
        last_body: str | None = None
        fast_interval = 0.20
        slow_interval = 0.40
        fast_cutoff_ticks = 40  # ~8s
        stage_step_ticks_fast = 8   # ~1.6s 换一句
        stage_step_ticks_slow = 5   # ~2.0s 换一句
        while not done.wait(fast_interval if tick < fast_cutoff_ticks else slow_interval):
            if done.is_set():
                return
            # 答案已开始真流式：让出 mesh_body，别再写进度覆盖答案
            if answer_started is not None and answer_started.is_set():
                return
            prog = list(progress_holder or [])
            body = feishu_cards.stage_copy(
                query=query,
                progress=prog or None,
                stage_index=stage_index,
                tick=tick,
            )
            if body == last_body:
                # body 未变，跳过本次 API 调用，但 stage_index 仍要推进
                tick += 1
                step_ticks = stage_step_ticks_fast if tick < fast_cutoff_ticks else stage_step_ticks_slow
                if tick % step_ticks == 0:
                    stage_index += 1
                continue
            last_body = body
            try:
                with card_lock:
                    if done.is_set():
                        return
                    if mode == "cardkit" and card_id and seq is not None:
                        feishu_api.stream_card_text(
                            card_id=card_id,
                            element_id=feishu_cards.BODY_ELEMENT_ID,
                            content=body,
                            sequence=seq.next(),
                        )
                    elif message_id:
                        feishu_api.patch_message(
                            message_id=message_id,
                            content=feishu_cards.thinking_card(
                                query=query,
                                stage=stage_index,
                                progress=prog or None,
                            ),
                        )
                _elog(
                    "stage tick stage=%s tick=%s mode=%s progress=%s",
                    stage_index,
                    tick,
                    mode,
                    prog,
                )
            except Exception as e:
                log.debug("feishu stage tick skip: %s", e)
            tick += 1
            step_ticks = stage_step_ticks_fast if tick < fast_cutoff_ticks else stage_step_ticks_slow
            if tick % step_ticks == 0:
                stage_index += 1

    threading.Thread(target=_run, name="feishu-stage-tick", daemon=True).start()


def _paint_card_body(
    *,
    card_id: str,
    seq: feishu_api.CardSeq,
    body: str,
    card_lock: threading.Lock,
    chunked: bool = False,
) -> None:
    """把终稿流式刷到已发送的 CardKit 卡片上，再关 streaming。"""
    text = (body or "").strip() or " "
    try:
        with card_lock:
            feishu_api.update_card_settings(
                card_id=card_id,
                settings={
                    "config": {
                        "streaming_mode": True,
                        "streaming_config": feishu_cards.streaming_config(),
                        "summary": {"content": text[:36] or "Mesh"},
                    }
                },
                sequence=seq.next(),
            )
    except Exception as e:
        log.debug("feishu paint streaming_config skip: %s", e)
    try:
        prefixes = (
            feishu_cards.fake_stream_prefixes(text, min_chunk=12)
            if chunked
            else [text]
        )
        for prefix in prefixes:
            with card_lock:
                feishu_api.stream_card_text(
                    card_id=card_id,
                    element_id=feishu_cards.BODY_ELEMENT_ID,
                    content=prefix,
                    sequence=seq.next(),
                )
            if chunked and prefix != prefixes[-1]:
                time.sleep(0.04)
        time.sleep(min(2.0, max(0.2, feishu_cards.estimate_typewriter_seconds(text))))
    except feishu_api.StreamingModeClosedError:
        pass
    except Exception as e:
        log.warning("feishu paint stream skip: %s", e)
    try:
        with card_lock:
            feishu_api.update_card_settings(
                card_id=card_id,
                settings={
                    "config": {
                        "streaming_mode": False,
                        "summary": {"content": text[:36] or "Mesh"},
                    }
                },
                sequence=seq.next(),
            )
    except Exception as e:
        log.warning("feishu paint close streaming skip: %s", e)


def _send_interactive_answer_card(
    *,
    payload: dict[str, Any],
    display_text: str,
    query: str,
    turn_id: int | None = None,
) -> dict[str, Any]:
    """直接发终稿卡；交互足仅灰度名单可见。与小纸条同路径。"""
    from .card_chrome import viewer_from_payload

    body = (display_text or "").strip() or "这期没捞到可引用的证据。"
    receive_id, rid_type = _receive_target(payload or {})
    viewer = viewer_from_payload(payload)
    entity = feishu_cards.answer_card_v2(
        display_text=body,
        query=query,
        streaming=False,
        turn_id=turn_id,
        open_id=viewer["open_id"],
        display=viewer["display"],
        inherit_chrome=bool(viewer.get("inherit_chrome")),
    )
    answer_card_id = feishu_api.create_card_entity(entity)
    sent = feishu_api.send_card_entity(
        receive_id=receive_id,
        receive_id_type=rid_type,
        card_id=answer_card_id,
    )
    _elog(
        "answer card interactive message_id=%s answer_card_id=%s chars=%s turn_id=%s",
        sent.get("message_id"),
        answer_card_id,
        len(body),
        turn_id,
    )
    return {
        "message_id": str(sent.get("message_id") or ""),
        "card_id": answer_card_id,
    }


def _send_streaming_answer_card(
    *,
    payload: dict[str, Any],
    display_text: str,
    query: str,
    card_lock: threading.Lock,
    chunked: bool = False,
    turn_id: int | None = None,
) -> dict[str, Any]:
    """新发答案终稿卡（可点追问 + 反馈表单）。

    不再先开 streaming 再整卡替换：飞书对「流式卡 → 加 form」的 update 常失败且被吞掉，
    用户只看到正文、没有追问/👍👎。与硅谷小纸条一致，创建即带交互。
    chunked 保留参数兼容调用方，已不再分段假流式。
    """
    _ = card_lock, chunked  # 兼容旧签名
    return _send_interactive_answer_card(
        payload=payload,
        display_text=display_text,
        query=query,
        turn_id=turn_id,
    )


def _finalize_cardkit(
    *,
    card_id: str,
    seq: feishu_api.CardSeq,
    display_text: str,
    query: str,
    card_lock: threading.Lock,
    message_id: str = "",
    payload: dict[str, Any] | None = None,
    streamed: bool = False,
    streamed_text: str = "",
    pushed_text: str = "",
    turn_id: int | None = None,
) -> None:
    """完成回答。

    默认（streamed=False）：关掉思考卡 streaming → 新发答案卡并流式刷终稿。
    streamed=True（FEISHU_TRUE_STREAM 同卡边生成）：补齐正文后换成可交互终稿。
    """
    body = (display_text or "").strip() or "这期没捞到可引用的证据。"

    if streamed:
        on_card = (pushed_text or "").strip()
        need_push = on_card != body
        try:
            if need_push:
                with card_lock:
                    feishu_api.stream_card_text(
                        card_id=card_id,
                        element_id=feishu_cards.BODY_ELEMENT_ID,
                        content=body,
                        sequence=seq.next(),
                    )
                time.sleep(min(0.55, max(0.2, feishu_cards.estimate_typewriter_seconds(body))))
        except feishu_api.StreamingModeClosedError:
            pass
        except Exception as e:
            log.warning("feishu hybrid-stream final push skip: %s", e)
        interactive_ok = False
        try:
            with card_lock:
                feishu_api.update_card_settings(
                    card_id=card_id,
                    settings={
                        "config": {
                            "streaming_mode": False,
                            "summary": {"content": body.strip()[:36] or "Mesh"},
                        }
                    },
                    sequence=seq.next(),
                )
                from .card_chrome import viewer_from_payload

                viewer = viewer_from_payload(payload)
                final = feishu_cards.answer_card_v2(
                    display_text=body,
                    query=query,
                    streaming=False,
                    turn_id=turn_id,
                    open_id=viewer["open_id"],
                    display=viewer["display"],
                    inherit_chrome=bool(viewer.get("inherit_chrome")),
                )
                feishu_api.update_card_entity(
                    card_id=card_id, card=final, sequence=seq.next()
                )
            interactive_ok = True
        except Exception as e:
            log.warning("feishu stream close/interactive finalize skip: %s", e)
        if not interactive_ok and payload:
            # 同卡换交互失败时另发一张可点终稿，避免直接提问只有正文
            try:
                _send_interactive_answer_card(
                    payload=payload,
                    display_text=body,
                    query=query,
                    turn_id=turn_id,
                )
            except Exception as e2:
                log.warning("feishu interactive fallback send failed: %s", e2)
        return

    # 思考卡收尾：关 streaming，保留思考卡不改成答案
    with card_lock:
        try:
            feishu_api.update_card_settings(
                card_id=card_id,
                settings={
                    "config": {
                        "streaming_mode": False,
                        "summary": {"content": "Mesh"},
                    }
                },
                sequence=seq.next(),
            )
        except Exception as e:
            log.warning("feishu close thinking streaming skip: %s", e)

    try:
        _send_streaming_answer_card(
            payload=payload or {},
            display_text=body,
            query=query,
            card_lock=card_lock,
            chunked=False,
            turn_id=turn_id,
        )
    except Exception as e:
        log.warning("feishu send streaming answer card failed: %s", e)
        from .card_chrome import viewer_from_payload

        viewer = viewer_from_payload(payload)
        final = feishu_cards.answer_card_v2(
            display_text=body,
            query=query,
            streaming=False,
            turn_id=turn_id,
            open_id=viewer["open_id"],
            display=viewer["display"],
            inherit_chrome=bool(viewer.get("inherit_chrome")),
        )
        with card_lock:
            feishu_api.update_card_entity(
                card_id=card_id, card=final, sequence=seq.next()
            )


def _finalize_legacy(
    *,
    message_id: str,
    display_text: str,
    query: str,
    card_lock: threading.Lock,
    receive_id: str = "",
    rid_type: str = "chat_id",
    turn_id: int | None = None,
    open_id: str = "",
    display: str = "",
    inherit_chrome: bool = False,
) -> str:
    """无 CardKit：一次到位，不做分段假流式（分段会显得卡）。"""
    mid = message_id
    final = feishu_cards.answer_card(
        display_text=display_text,
        query=query,
        turn_id=turn_id,
        open_id=open_id,
        display=display,
        inherit_chrome=inherit_chrome,
    )
    with card_lock:
        if mid:
            feishu_api.patch_message(message_id=mid, content=final)
        elif receive_id:
            sent = feishu_api.send_message(
                receive_id=receive_id,
                receive_id_type=rid_type,
                msg_type="interactive",
                content=final,
            )
            mid = str(sent.get("message_id") or "")
    return mid


def process_feishu_message_job(payload: dict[str, Any]) -> dict[str, Any]:
    """后台任务：思考卡空转 → Agent 出终稿 → 新答案卡流式上屏。

    新对话 / 灰度友好拒绝：不发思考卡，直接流式推短文。
    """
    from .. import db

    query = str(payload.get("text") or "")
    card_message_id = ""
    card_id = ""
    mode = "legacy"
    seq = feishu_api.CardSeq(1)
    done = threading.Event()
    card_lock = threading.Lock()
    progress_holder: list[str] = []
    d: dict[str, Any] = {}
    reply = ""
    skip_thinking = False
    # 阶段耗时埋点：毫秒级，统一在 finalize 时输出
    timings: dict[str, int] = {}
    t0 = time.time()
    try:
        # ---- 早闸：灰度拒 / 新对话 → 不发思考卡 ----
        early_con = db.connect()
        try:
            from . import dm_canary as dm_canary_mod

            blocked, refuse_early = dm_canary_mod.maybe_refuse(early_con, payload)
            if blocked:
                skip_thinking = True
                reply = refuse_early
                d = {
                    "text": reply,
                    "display_text": reply,
                    "intent": "refuse",
                    "refused": True,
                    "deny_reason": "dm_canary",
                    "trace": {"dm_canary": True},
                    "context": {},
                }
                if feishu_api.bot_reply_enabled():
                    try:
                        out = _send_streaming_answer_card(
                            payload=payload,
                            display_text=reply,
                            query=query,
                            card_lock=card_lock,
                            chunked=True,
                        )
                        card_message_id = out.get("message_id") or ""
                        card_id = out.get("card_id") or ""
                        mode = "cardkit"
                    except Exception as e:
                        log.warning("feishu canary direct stream failed: %s", e)
                        receive_id, rid_type = _receive_target(payload)
                        sent = feishu_api.send_message(
                            receive_id=receive_id,
                            receive_id_type=rid_type,
                            msg_type="interactive",
                            content=feishu_cards.answer_card(
                                display_text=reply, query=query
                            ),
                        )
                        card_message_id = str(sent.get("message_id") or "")
                        mode = "legacy"
                try:
                    from .. import qa_log

                    qa_log.record_answer(
                        early_con,
                        envelope={
                            "channel": payload.get("channel") or "",
                            "feishu_open_id": payload.get("feishu_open_id") or "",
                            "chat_id": payload.get("chat_id") or "",
                            "session_id": "",
                        },
                        answer=d,
                        question=query,
                        latency_ms=int((time.time() - t0) * 1000),
                        request_id=str(payload.get("inbound_message_id") or ""),
                    )
                    early_con.commit()
                except Exception as _e:
                    log.debug("qa_log canary record skip: %s", _e)
                timings["job_ms"] = int((time.time() - t0) * 1000)
                _elog(
                    "feishu canary direct stream finished total_ms=%s",
                    timings["job_ms"],
                )
                return {
                    "ok": True,
                    "reply_text": reply,
                    "card_message_id": card_message_id,
                    "card_id": card_id,
                    "mode": mode,
                    "answer": d,
                    "timings": timings,
                    "skip_thinking": True,
                }
        finally:
            early_con.close()

        if _is_reset_conversation_cmd(query):
            skip_thinking = True

        answer_started = threading.Event()
        if feishu_api.bot_reply_enabled() and not skip_thinking:
            receive_id, rid_type = _receive_target(payload)
            if feishu_api.cardkit_enabled():
                try:
                    entity = feishu_cards.thinking_card_v2(query=query, stage=0)
                    card_id = feishu_api.create_card_entity(entity)
                    sent = feishu_api.send_card_entity(
                        receive_id=receive_id,
                        receive_id_type=rid_type,
                        card_id=card_id,
                    )
                    card_message_id = str(sent.get("message_id") or "")
                    mode = "cardkit"
                except Exception as e:
                    log.warning("feishu cardkit unavailable, fallback legacy: %s", e)
                    _elog("cardkit fallback: %s", e)
                    card_id = ""
            if mode != "cardkit":
                sent = feishu_api.send_message(
                    receive_id=receive_id,
                    receive_id_type=rid_type,
                    msg_type="interactive",
                    content=feishu_cards.thinking_card(query=query, stage=0),
                )
                card_message_id = str(sent.get("message_id") or "")
                mode = "legacy"

            timings["thinking_ms"] = int((time.time() - t0) * 1000)
            log.info(
                "feishu thinking sent mode=%s message_id=%s card_id=%s thinking_ms=%s",
                mode,
                card_message_id,
                card_id,
                timings["thinking_ms"],
            )
            _elog(
                "thinking sent mode=%s message_id=%s card_id=%s thinking_ms=%s",
                mode,
                card_message_id,
                card_id,
                timings["thinking_ms"],
            )
            _schedule_stage_ticker(
                mode=mode,
                query=query,
                done=done,
                card_lock=card_lock,
                message_id=card_message_id,
                card_id=card_id,
                seq=seq if mode == "cardkit" else None,
                progress_holder=progress_holder,
                answer_started=answer_started,
            )
        elif not feishu_api.bot_reply_enabled():
            log.warning("feishu bot reply disabled; skip outbound")
            _elog("bot reply disabled; skip outbound")
        else:
            _elog("skip thinking card reason=reset_cmd")

        # progress 节流：合并高频 label，最多 1 秒刷新一次卡片
        _progress_state = {
            "lock": threading.Lock(),
            "pending_labels": [],
            "last_body": None,
            "last_at": 0.0,
        }

        def _flush_progress_card() -> None:
            st = _progress_state
            with st["lock"]:
                labels = list(st["pending_labels"])
                st["pending_labels"].clear()
            if not labels or done.is_set() or not feishu_api.bot_reply_enabled():
                return
            # 答案已开始真流式：不再写进度，避免覆盖答案
            if answer_started.is_set():
                return
            # 避免重复 label 追加
            for s in labels:
                if s and s not in progress_holder:
                    progress_holder.append(s)
            body = feishu_cards.stage_copy(
                query=query,
                progress=progress_holder,
                stage_index=len(progress_holder),
                tick=len(progress_holder),
            )
            if body == st["last_body"]:
                return
            st["last_body"] = body
            try:
                with card_lock:
                    if done.is_set():
                        return
                    if mode == "cardkit" and card_id:
                        feishu_api.stream_card_text(
                            card_id=card_id,
                            element_id=feishu_cards.BODY_ELEMENT_ID,
                            content=body,
                            sequence=seq.next(),
                        )
                    elif card_message_id:
                        feishu_api.patch_message(
                            message_id=card_message_id,
                            content=feishu_cards.thinking_card(
                                query=query,
                                stage=len(progress_holder),
                                progress=progress_holder,
                            ),
                        )
                    st["last_at"] = time.time()
            except Exception as e:
                log.debug("feishu progress patch skip: %s", e)

        def _on_progress(label: str) -> None:
            s = str(label or "").strip()
            if not s or s in progress_holder:
                return
            st = _progress_state
            with st["lock"]:
                st["pending_labels"].append(s)
            # 如果距离上次刷新已超过 1 秒，立即刷新；否则由后台 ticker 兜底
            if time.time() - st["last_at"] >= 1.0:
                _flush_progress_card()

        from .supervisor import progress as progressmod

        prog_token = progressmod.set_progress_callback(_on_progress)

        # 混合流上屏：先攒少量字再开播，之后大段续推。
        # pushed_text = 飞书卡片上实际推过的正文（收尾必须以它为准，防卡住/截断）。
        stream_state = {
            "lock": threading.Lock(),
            "last_push_at": 0.0,
            "last_len": 0,
            "streamed_any": False,
            "final_acc": "",
            "pushed_text": "",
            "opened": False,
            "_answer_cfg": False,
        }
        true_stream_on = _true_stream_enabled() and mode == "cardkit" and bool(card_id)

        def _on_answer_delta(delta: str, accumulated: str) -> None:
            if not true_stream_on or done.is_set():
                return
            if not answer_started.is_set():
                answer_started.set()
            st = stream_state
            now = time.time()
            to_push: str | None = None
            with st["lock"]:
                st["final_acc"] = accumulated
                st["streamed_any"] = True
                n = len(accumulated)
                if not st["opened"]:
                    if n >= _STREAM_OPEN_CHARS:
                        st["opened"] = True
                        st["last_push_at"] = now
                        st["last_len"] = n
                        to_push = accumulated
                else:
                    grew = n - st["last_len"]
                    waited = now - st["last_push_at"]
                    if grew >= _STREAM_STEP_CHARS or (waited >= _STREAM_MIN_INTERVAL_S and grew >= 20):
                        st["last_push_at"] = now
                        st["last_len"] = n
                        to_push = accumulated
            if not to_push:
                return
            try:
                with card_lock:
                    if done.is_set():
                        return
                    # 答案首次上屏：切到答案打字机配置（思考卡是瞬上配置）
                    if not st.get("_answer_cfg"):
                        st["_answer_cfg"] = True
                        try:
                            feishu_api.update_card_settings(
                                card_id=card_id,
                                settings={"config": {
                                    "streaming_mode": True,
                                    "streaming_config": feishu_cards.streaming_config(),
                                }},
                                sequence=seq.next(),
                            )
                        except Exception as e:
                            log.debug("feishu answer streaming_config skip: %s", e)
                    feishu_api.stream_card_text(
                        card_id=card_id,
                        element_id=feishu_cards.BODY_ELEMENT_ID,
                        content=to_push,
                        sequence=seq.next(),
                    )
                with st["lock"]:
                    st["pushed_text"] = to_push
            except feishu_api.StreamingModeClosedError:
                pass
            except Exception as e:
                log.debug("feishu hybrid-stream delta push skip: %s", e)

        astream_mod = None
        astream_token = ""
        if true_stream_on:
            try:
                from . import answer_stream as astream_mod
                # 每个 job 一个 key：并发下回调不互相覆盖/误清（防答案写进别人的卡片）
                job_stream_key = f"{payload.get('inbound_message_id') or ''}|{id(stream_state)}"
                astream_mod.set_current_key(job_stream_key)
                astream_token = astream_mod.set_delta_callback(
                    _on_answer_delta, key=job_stream_key
                )
            except Exception as e:
                log.warning("feishu true-stream setup failed: %s", e)
                astream_mod = None

        t_agent = time.time()
        qa_turn_id: int | None = None
        con = db.connect()
        try:
            from . import dm_canary as dm_canary_mod

            blocked, refuse_text = dm_canary_mod.maybe_refuse(con, payload)
            if blocked:
                reply = refuse_text
                d = {
                    "text": reply,
                    "display_text": reply,
                    "intent": "refuse",
                    "refused": True,
                    "deny_reason": "dm_canary",
                    "trace": {"dm_canary": True},
                    "context": {},
                }
                if (
                    feishu_api.bot_reply_enabled()
                    and mode == "cardkit"
                    and card_id
                ):
                    _stream_canary_reply(
                        card_id=card_id,
                        seq=seq,
                        text=reply,
                        card_lock=card_lock,
                        stream_state=stream_state,
                        answer_started=answer_started,
                    )
                # 质量采集：灰度拒也记一笔，便于统计谁在敲门
                try:
                    from .. import qa_log

                    qa_turn_id = qa_log.record_answer(
                        con,
                        envelope={
                            "channel": payload.get("channel") or "",
                            "feishu_open_id": payload.get("feishu_open_id") or "",
                            "chat_id": payload.get("chat_id") or "",
                            "session_id": "",
                        },
                        answer=d,
                        question=query,
                        latency_ms=int((time.time() - t_agent) * 1000),
                        request_id=str(payload.get("inbound_message_id") or ""),
                    )
                    con.commit()
                except Exception as _e:
                    log.debug("qa_log canary record skip: %s", _e)
            else:
                env = envelope_from_payload(payload)
                answer = handle_message(con, env)
                d = answer.to_dict()
                reply = str(d.get("display_text") or d.get("text") or "").strip()
                # 质量采集：落库每轮问答（含答案/证据/answer_status），失败不影响回复
                try:
                    from .. import qa_log

                    qa_turn_id = qa_log.record_answer(
                        con,
                        envelope={
                            "channel": payload.get("channel") or "",
                            "feishu_open_id": payload.get("feishu_open_id") or "",
                            "chat_id": payload.get("chat_id") or "",
                            "session_id": d.get("context", {}).get("session_id") if isinstance(d.get("context"), dict) else "",
                        },
                        answer=d,
                        question=query,
                        latency_ms=int((time.time() - t_agent) * 1000),
                        request_id=str(payload.get("inbound_message_id") or ""),
                    )
                    con.commit()
                except Exception as _e:
                    log.debug("qa_log feishu record skip: %s", _e)
        finally:
            con.close()
            progressmod.reset_progress_callback(prog_token)
            if astream_mod is not None:
                astream_mod.reset_delta_callback(astream_token)
        timings["agent_ms"] = int((time.time() - t_agent) * 1000)

        tr = d.get("trace") if isinstance(d.get("trace"), dict) else {}
        dec = tr.get("decision") if isinstance(tr.get("decision"), dict) else {}
        # 提取已有内部耗时（controller / supervisor 等）
        inner_timing: dict[str, Any] = {}
        if isinstance(tr.get("controller"), dict):
            inner_timing["controller_ms"] = tr["controller"].get("controller_latency_ms")
        if isinstance(tr.get("timings"), dict):
            inner_timing.update(tr["timings"])
        _elog(
            "agent done open_id=%s intent=%s action=%s pending=%s q=%r chars=%s timings=%s",
            payload.get("feishu_open_id"),
            d.get("intent"),
            dec.get("action") or "",
            tr.get("pending_write") or "",
            str(payload.get("text") or "")[:60],
            len(reply),
            inner_timing,
        )
        log.info(
            "feishu_bot reply open_id=%s intent=%s chars=%s mode=%s",
            payload.get("feishu_open_id"),
            d.get("intent"),
            len(reply),
            mode,
        )

        started_at: float = payload.get("_mesh_started_at") or 0.0
        elapsed_ms = int((time.time() - started_at) * 1000) if started_at else 0
        timings["total_ms"] = elapsed_ms
        _elog(
            "finalize timing started_at=%s elapsed_ms=%s timings=%s",
            started_at,
            elapsed_ms,
            timings,
        )

        t_finalize = time.time()
        if feishu_api.bot_reply_enabled():
            done.set()
            answer_started.set()
            if skip_thinking:
                # 新对话等短回：无思考卡，直接流式答案卡
                try:
                    out = _send_streaming_answer_card(
                        payload=payload,
                        display_text=reply,
                        query=query,
                        card_lock=card_lock,
                        chunked=True,
                        turn_id=qa_turn_id,
                    )
                    card_message_id = out.get("message_id") or card_message_id
                    card_id = out.get("card_id") or card_id
                    mode = "cardkit"
                except Exception as e:
                    log.warning("feishu direct stream answer failed: %s", e)
                    from .card_chrome import viewer_from_payload

                    receive_id, rid_type = _receive_target(payload)
                    viewer = viewer_from_payload(payload)
                    card_message_id = _finalize_legacy(
                        message_id="",
                        display_text=reply,
                        query=query,
                        card_lock=card_lock,
                        receive_id=receive_id,
                        rid_type=rid_type,
                        turn_id=qa_turn_id,
                        open_id=viewer["open_id"],
                        display=viewer["display"],
                        inherit_chrome=bool(viewer.get("inherit_chrome")),
                    )
            elif mode == "cardkit" and card_id:
                _finalize_cardkit(
                    card_id=card_id,
                    seq=seq,
                    display_text=reply,
                    query=query,
                    card_lock=card_lock,
                    message_id=card_message_id,
                    payload=payload,
                    streamed=bool(stream_state.get("streamed_any")),
                    streamed_text=str(stream_state.get("final_acc") or ""),
                    pushed_text=str(stream_state.get("pushed_text") or ""),
                    turn_id=qa_turn_id,
                )
            else:
                from .card_chrome import viewer_from_payload

                receive_id, rid_type = _receive_target(payload)
                viewer = viewer_from_payload(payload)
                card_message_id = _finalize_legacy(
                    message_id=card_message_id,
                    display_text=reply,
                    query=query,
                    card_lock=card_lock,
                    receive_id=receive_id,
                    rid_type=rid_type,
                    turn_id=qa_turn_id,
                    open_id=viewer["open_id"],
                    display=viewer["display"],
                    inherit_chrome=bool(viewer.get("inherit_chrome")),
                )
        timings["finalize_ms"] = int((time.time() - t_finalize) * 1000)
        timings["job_ms"] = int((time.time() - t0) * 1000)
        _elog(
            "feishu message job finished total_ms=%s timings=%s",
            timings["job_ms"],
            timings,
        )

        return {
            "ok": True,
            "reply_text": reply,
            "card_message_id": card_message_id,
            "card_id": card_id,
            "mode": mode,
            "answer": d,
            "timings": timings,
        }
    except Exception as e:
        log.exception("feishu message job failed: %s", e)
        _elog("message job failed: %s", e)
        done.set()
        if feishu_api.bot_reply_enabled():
            try:
                with card_lock:
                    if mode == "cardkit" and card_id:
                        err = feishu_cards.error_card_v2(message=str(e)[:300], query=query)
                        feishu_api.update_card_entity(
                            card_id=card_id, card=err, sequence=seq.next()
                        )
                        try:
                            feishu_api.update_card_settings(
                                card_id=card_id,
                                settings={"config": {"streaming_mode": False}},
                                sequence=seq.next(),
                            )
                        except Exception:
                            pass
                    else:
                        err_card = feishu_cards.error_card(message=str(e)[:300], query=query)
                        if card_message_id:
                            feishu_api.patch_message(message_id=card_message_id, content=err_card)
                        else:
                            receive_id, rid_type = _receive_target(payload)
                            feishu_api.send_message(
                                receive_id=receive_id,
                                receive_id_type=rid_type,
                                msg_type="interactive",
                                content=err_card,
                            )
            except Exception as e2:
                log.warning("feishu error card failed: %s", e2)
        return {
            "ok": False,
            "error": str(e)[:300],
            "card_message_id": card_message_id,
            "card_id": card_id,
            "mode": mode,
        }
    finally:
        done.set()


def _stream_canary_reply(
    *,
    card_id: str,
    seq: feishu_api.CardSeq,
    text: str,
    card_lock: threading.Lock,
    stream_state: dict[str, Any],
    answer_started: threading.Event | None = None,
) -> None:
    """灰度拒文：假流式上屏（带昵称的友好短句）。"""
    body = (text or "").strip()
    if not body or not card_id:
        return
    if answer_started is not None:
        answer_started.set()
    try:
        with card_lock:
            feishu_api.update_card_settings(
                card_id=card_id,
                settings={
                    "config": {
                        "streaming_mode": True,
                        "streaming_config": feishu_cards.streaming_config(),
                    }
                },
                sequence=seq.next(),
            )
    except Exception as e:
        log.debug("feishu canary streaming_config skip: %s", e)
    try:
        for prefix in feishu_cards.fake_stream_prefixes(body, min_chunk=10):
            with card_lock:
                feishu_api.stream_card_text(
                    card_id=card_id,
                    element_id=feishu_cards.BODY_ELEMENT_ID,
                    content=prefix,
                    sequence=seq.next(),
                )
            stream_state["streamed_any"] = True
            stream_state["final_acc"] = prefix
            stream_state["pushed_text"] = prefix
            time.sleep(0.035)
    except feishu_api.StreamingModeClosedError:
        pass
    except Exception as e:
        log.debug("feishu canary stream skip: %s", e)


def _spawn_message_job(payload: dict[str, Any]) -> None:
    _get_feishu_job_pool().submit(process_feishu_message_job, payload)


def _parse_card_action(event: dict[str, Any]) -> dict[str, Any] | None:
    """卡片按钮 / 表单回传 → ask 追问或 feedback 反馈 payload。"""
    action = event.get("action") or {}
    value = action.get("value") if isinstance(action, dict) else None
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except Exception:
            value = {"q": value}
    if not isinstance(value, dict):
        value = {}
    btn_name = str(action.get("name") or "").strip() if isinstance(action, dict) else ""
    kind = str(value.get("kind") or "").strip().lower()
    sentiment = str(value.get("sentiment") or "").strip().lower()
    if btn_name in ("mesh_fb_good", "mesh_feedback_good") or sentiment in (
        "good",
        "ok",
        "up",
    ):
        kind = "feedback"
        sentiment = "good"
    elif btn_name in ("mesh_fb_bad", "mesh_feedback_bad", "mesh_feedback", "sv_feedback") or (
        kind == "feedback" or sentiment in ("bad", "down")
    ):
        kind = "feedback"
        if sentiment not in ("good", "bad"):
            sentiment = "bad" if btn_name != "mesh_fb_good" else "good"
    else:
        kind = "ask"
        sentiment = ""

    q = str(value.get("q") or value.get("text") or "").strip()
    # schema 2.0 表单：input name=q → action.form_value.q
    form_value = action.get("form_value") if isinstance(action, dict) else None
    if not q and isinstance(form_value, dict):
        q = str(
            form_value.get("q")
            or form_value.get("text")
            or form_value.get("query")
            or ""
        ).strip()
    # 独立 input 组件：action.input_value
    if not q and isinstance(action, dict):
        q = str(action.get("input_value") or "").strip()

    turn_id = 0
    try:
        turn_id = int(value.get("turn_id") or 0)
    except Exception:
        turn_id = 0

    # 追问必须有文案；反馈允许空备注
    if kind == "ask" and not q:
        return None

    open_id = ""
    operator = event.get("operator") or {}
    if isinstance(operator, dict):
        open_id = str(operator.get("open_id") or "").strip()
    sender = event.get("sender") or {}
    if not open_id and isinstance(sender, dict):
        sid = sender.get("sender_id") or sender.get("id") or {}
        if isinstance(sid, dict):
            open_id = str(sid.get("open_id") or "").strip()
    ctx = event.get("context") or {}
    chat_id = ""
    if isinstance(ctx, dict):
        chat_id = str(ctx.get("open_chat_id") or ctx.get("chat_id") or "").strip()
    if not chat_id:
        chat_id = str(event.get("open_chat_id") or event.get("chat_id") or "").strip()
    # 卡片事件自带的 message_id：用它去重，避免连点重复执行
    mid = ""
    if isinstance(ctx, dict):
        mid = str(ctx.get("open_message_id") or ctx.get("message_id") or "").strip()
    if not mid:
        mid = str(event.get("open_message_id") or event.get("message_id") or "").strip()
    # 会话键须与正常飞书消息一致：群 chat_id 前缀 oc_，私聊为 ou_/open_id。
    # 历史实现固定 channel="feishu"，导致 session_key_of 落到 anon:* 另一个会话，
    # 按钮追问会丢失上一轮上下文。
    is_group = chat_id.startswith("oc_")
    card_kind = str(value.get("card") or value.get("card_kind") or "mesh").strip() or "mesh"
    # tip 按钮只挂在已开 chrome 的卡上：下一答继承交互足；open_id 经花名册回填 display
    from .card_chrome import resolve_display

    display = resolve_display(open_id=open_id)
    inherit_chrome = False
    if kind == "ask":
        # 新 tip 带 chrome=1；旧 tip 无标记也继承（能点到 = 原卡有 tip）
        chrome_raw = value.get("chrome")
        if chrome_raw is None:
            inherit_chrome = True
        else:
            inherit_chrome = str(chrome_raw).strip().lower() in (
                "1",
                "true",
                "yes",
                "on",
            )
    return {
        "kind": kind,
        "sentiment": sentiment or None,
        "text": q,
        "turn_id": turn_id or None,
        "card_kind": card_kind,
        "slug": str(value.get("slug") or "").strip(),
        "team": str(value.get("team") or "").strip(),
        "feishu_open_id": open_id,
        "display": display,
        "inherit_chrome": inherit_chrome,
        "chat_id": chat_id,
        "chat_type": "group" if is_group else "p2p",
        "inbound_message_id": mid
        or f"card_action:{kind}:{q[:40]}:{int(time.time() * 1000)}",
        "channel": "feishu_group" if is_group else "feishu_dm",
    }


def _feedback_card_response(
    *,
    turn_id: int | None,
    sentiment: str,
    card_kind: str = "mesh",
) -> dict[str, Any] | None:
    """按 turn 重建「已反馈」卡，供 card.action 回写，避免拇指可连点。"""
    from .. import db as dbmod
    from .. import qa_log

    tid = int(turn_id) if turn_id else 0
    if not tid:
        return None
    con = dbmod.connect()
    try:
        row = qa_log.get_turn(con, tid)
    finally:
        con.close()
    if not row:
        return None
    body = str(row.get("answer_text") or "").strip()
    if not body:
        return None
    query = str(row.get("question") or "").strip()
    try:
        return feishu_cards.card_after_feedback(
            display_text=body,
            query=query,
            turn_id=tid,
            sentiment=sentiment,
            card_kind=card_kind,
        )
    except Exception as e:
        log.warning("feedback card rebuild skip: %s", e)
        return None


def _crm_dept_sync_feedback_card(
    *,
    slug: str,
    team: str,
    sentiment: str,
) -> dict[str, Any] | None:
    """海外对照外发卡：反馈后锁住 👍/👎。"""
    if not (slug and team):
        return None
    from .. import db as dbmod
    from ..crm_dept_notify import load_review, render_owner_card

    done = "good" if str(sentiment or "").lower() in ("good", "ok", "up") else "bad"
    con = dbmod.connect()
    try:
        body = str(load_review(con, slug, team).get("body") or "")
    finally:
        con.close()
    if not body.strip():
        return None
    return render_owner_card(team=team, slug=slug, body=body, feedback_done=done)


def _handle_card_feedback(payload: dict[str, Any]) -> dict[str, Any]:
    """卡片 👍/👎 反馈：落库，不跑 Ask；成功后回写锁态卡。"""
    from .. import db as dbmod
    from .. import qa_log

    open_id = str(payload.get("feishu_open_id") or "").strip()
    note = str(payload.get("text") or "").strip()
    sentiment = str(payload.get("sentiment") or "bad").strip().lower()
    card_kind = str(payload.get("card_kind") or "mesh").strip() or "mesh"
    turn_id = payload.get("turn_id")
    try:
        turn_id = int(turn_id) if turn_id else None
    except Exception:
        turn_id = None
    mid = str(payload.get("inbound_message_id") or "").strip()
    dedup_key = f"card_fb:{mid}:{turn_id or ''}:{sentiment}:{note[:40]}"
    thanks = "感谢认可 👍" if sentiment == "good" else "已收到反馈，我们会留意"
    # 小纸条 / 海外对照推送常无 qa_log 正文；勿拿最近 Ask turn 盖掉原文。仅 Mesh 答卡回写锁态。
    locked = None
    if card_kind == "crm_dept_sync":
        locked = _crm_dept_sync_feedback_card(
            slug=str(payload.get("slug") or ""),
            team=str(payload.get("team") or ""),
            sentiment=sentiment,
        )
    elif card_kind != "sv_note":
        locked = _feedback_card_response(
            turn_id=turn_id, sentiment=sentiment, card_kind=card_kind
        )
    if _dedup_seen(dedup_key):
        out_dup: dict[str, Any] = {
            "toast": {"type": "info", "content": thanks},
            "ok": True,
            "skipped": True,
            "reason": "duplicate_card_feedback",
            "source": "card_action",
        }
        if locked:
            out_dup["card"] = {"type": "raw", "data": locked}
        return out_dup
    out: dict[str, Any] = {"ok": True, "turn_id": turn_id}
    if card_kind not in ("sv_note", "crm_dept_sync"):
        con = dbmod.connect()
        try:
            out = qa_log.apply_card_feedback(
                con,
                open_id=open_id,
                turn_id=turn_id,
                note=note,
                by=open_id,
                sentiment=sentiment,
            )
            con.commit()
        except Exception as e:
            log.warning("card feedback persist failed: %s", e)
            try:
                con.rollback()
            except Exception:
                pass
            return {
                "toast": {"type": "error", "content": "反馈没记下，请稍后重试"},
                "ok": False,
                "reason": "feedback_persist_failed",
                "source": "card_action",
            }
        finally:
            con.close()
        # 落库后若第一次没拿到正文，再用落库 turn_id 重建一次（仅 Mesh 答卡）
        if not locked:
            locked = _feedback_card_response(
                turn_id=int(out.get("turn_id") or 0) or turn_id,
                sentiment=sentiment,
                card_kind=card_kind,
            )
    elif note:
        _elog(
            "crm/sv feedback note card=%s slug=%s note=%s",
            card_kind,
            payload.get("slug") or "",
            note[:80],
        )
    _elog(
        "card feedback ok=%s turn_id=%s sentiment=%s note=%s locked=%s",
        out.get("ok"),
        out.get("turn_id"),
        sentiment,
        (note or "")[:40],
        bool(locked),
    )
    resp: dict[str, Any] = {
        "toast": {"type": "success", "content": thanks},
        "ok": True,
        "accepted": True,
        "source": "card_action",
        "feedback": out,
    }
    if locked:
        resp["card"] = {"type": "raw", "data": locked}
    return resp


def handle_feishu_event(
    con,
    body: dict[str, Any],
    *,
    sync: bool = False,
    headers: Any = None,
    raw_body: bytes | None = None,
) -> dict[str, Any]:
    """处理飞书事件回调。

    - url_verification → 回 challenge
    - im.message → 默认异步（立刻 accepted）；sync=True 时同步跑完（单测/联调）
    - card.action.trigger → 追问按钮
    - contact.user.created_v3 → 入职监听落库（不自动推送）
    - con 在异步路径可忽略（后台自开连接）
    """
    body = body or {}
    try:
        body = unwrap_feishu_body(body)
    except Exception as e:
        log.warning("feishu decrypt failed: %s", e)
        return {"ok": False, "error": "decrypt_failed", "detail": str(e)[:200]}

    # 签名校验（防伪造 / 重放）；Encrypt Key 未配置时无从校验
    if headers is not None or raw_body is not None:
        ok_sig, sig_reason = verify_feishu_signature(headers, raw_body or b"")
        if not ok_sig:
            _elog("feishu signature rejected reason=%s", sig_reason)
            # 双订 trigger+v1 / 飞书重试会撞 nonce；卡片侧仍需 HTTP 200 toast
            if sig_reason == "replayed_nonce":
                return {
                    "toast": {"type": "info", "content": "已收到"},
                    "ok": True,
                    "skipped": True,
                    "reason": "replayed_nonce",
                    "source": "card_action",
                }
            return {"ok": False, "error": "bad_signature", "reason": sig_reason}

    if body.get("type") == "url_verification" or (
        "challenge" in body and not body.get("event") and not body.get("header")
    ):
        token = _verification_token()
        if token and body.get("token") and body.get("token") != token:
            return {"ok": False, "error": "bad_verification_token"}
        return {"challenge": body.get("challenge")}

    header = body.get("header") if isinstance(body.get("header"), dict) else {}
    # 旧版卡片顶层 token 是「更新卡片凭证」，不是 Verification Token，不能拿来比对
    is_v1_card_shape = isinstance(body.get("action"), dict) and (
        body.get("open_message_id") or body.get("open_chat_id") or body.get("open_id")
    )
    verify_token = _verification_token()
    header_token = str(header.get("token") or "").strip()
    if verify_token:
        if header_token and header_token != verify_token:
            return {"ok": False, "error": "bad_verification_token"}
        if not header_token and not is_v1_card_shape:
            body_token = str(body.get("token") or "").strip()
            if body_token and body_token != verify_token:
                return {"ok": False, "error": "bad_verification_token"}

    event_type = str(header.get("event_type") or body.get("type") or "").strip()
    event = body.get("event") or {}
    # 旧版：event.type == message / im.message*
    if not event_type and isinstance(event, dict):
        event_type = str(event.get("type") or event.get("event_type") or "").strip()
    # 旧版卡片回传（card.action.trigger_v1）：扁平结构，无 header/event
    # keys≈ app_id, open_id, open_message_id, open_chat_id, token, action
    if not event_type and is_v1_card_shape:
        event_type = "card.action.trigger_v1"
        event = {
            "operator": {
                "open_id": str(body.get("open_id") or "").strip(),
                "user_id": str(body.get("user_id") or "").strip(),
            },
            "action": body.get("action") or {},
            "context": {
                "open_chat_id": str(body.get("open_chat_id") or "").strip(),
                "open_message_id": str(body.get("open_message_id") or "").strip(),
            },
            "token": body.get("token"),
        }

    _elog(
        "parsed keys=%s event_type=%s has_event=%s",
        list(body.keys())[:10],
        event_type or "unknown",
        bool(event),
    )

    if event_type in ("card.action.trigger", "card.action.trigger_v1"):
        # 点了「发送追问」但输入为空：_parse_card_action 返回 None
        raw_action = event.get("action") if isinstance(event, dict) else {}
        review_value = raw_action.get("value") if isinstance(raw_action, dict) else {}
        if isinstance(review_value, str):
            try:
                review_value = json.loads(review_value)
            except Exception:
                review_value = {}
        if isinstance(review_value, dict) and str(review_value.get("kind") or "") == "crm_dept_review":
            from ..crm_dept_notify import handle_review_action

            return handle_review_action(event if isinstance(event, dict) else {})
        btn_name = ""
        if isinstance(raw_action, dict):
            btn_name = str(raw_action.get("name") or "").strip()
            val0 = raw_action.get("value") if isinstance(raw_action.get("value"), dict) else {}
            if btn_name in ("mesh_ask", "sv_submit", "sv_ask") or str(val0.get("kind") or "") == "ask":
                # 空追问：直接提示，勿当未识别
                form_v = raw_action.get("form_value") if isinstance(raw_action.get("form_value"), dict) else {}
                q0 = str(
                    (val0 or {}).get("q")
                    or form_v.get("q")
                    or raw_action.get("input_value")
                    or ""
                ).strip()
                if not q0 and btn_name in ("mesh_ask", "sv_submit", "sv_ask"):
                    return {
                        "toast": {"type": "info", "content": "请先填写追问内容"},
                        "skipped": True,
                        "reason": "empty_ask",
                        "source": "card_action",
                    }
        payload = _parse_card_action(event if isinstance(event, dict) else {})
        if not payload:
            return {
                "toast": {"type": "info", "content": "未识别的按钮"},
                "skipped": True,
                "reason": "empty_card_action",
                "source": "card_action",
            }
        if payload.get("kind") == "feedback":
            return _handle_card_feedback(payload)

        _elog("card action ask q=%s type=%s", payload.get("text"), event_type)
        q_toast = str(payload.get("text") or "").strip()[:40] or "追问"
        # 飞书若同时订了 card.action.trigger + trigger_v1，同一次点击会推 2 个回调。
        # 在 spawn 前按 message_id+问句去重，避免两张「收到，我看一下」。
        mid = str(payload.get("inbound_message_id") or "").strip()
        q_full = str(payload.get("text") or "").strip()
        dedup_key = f"card_act:{mid}:{q_full}" if mid else f"card_act:{payload.get('feishu_open_id')}:{q_full}"
        if _dedup_seen(dedup_key):
            _elog("card action dedup skip key=%s", dedup_key[:120])
            return {
                "toast": {"type": "info", "content": f"收到：{q_toast}"},
                "ok": True,
                "skipped": True,
                "reason": "duplicate_card_action",
                "source": "card_action",
            }
        if sync:
            out = process_feishu_message_job(payload)
            return {
                "toast": {"type": "info", "content": f"收到：{q_toast}"},
                "ok": True,
                "accepted": True,
                "mode": "sync",
                "source": "card_action",
                "job": out,
            }
        _spawn_message_job(payload)
        return {
            "toast": {"type": "info", "content": f"收到：{q_toast}"},
            "ok": True,
            "accepted": True,
            "mode": "async",
            "source": "card_action",
        }

    # 员工入职：只落库监听，不自动推送（文案未定时保持 pending）
    from . import hire_events as hire_mod

    hire_type = event_type
    if event_type == "event_callback" and isinstance(event, dict):
        inner_hire = str(event.get("type") or event.get("event_type") or "").strip()
        if hire_mod.is_hire_event_type(inner_hire):
            hire_type = inner_hire
    if hire_mod.is_hire_event_type(hire_type):
        _elog(
            "hire listen type=%s openish=%s",
            hire_type,
            bool((event or {}).get("object") if isinstance(event, dict) else False),
        )
        return hire_mod.handle_hire_event(
            event_type=hire_type,
            event=event if isinstance(event, dict) else {},
            header=header if isinstance(header, dict) else {},
        )

    # 机器人进群：异步回填该群历史（可选一条知情短提示）
    from . import group_listen as group_listen_mod

    bot_added_type = event_type
    if event_type == "event_callback" and isinstance(event, dict):
        inner_bot = str(event.get("type") or event.get("event_type") or "").strip()
        if group_listen_mod.is_bot_added_event_type(inner_bot):
            bot_added_type = inner_bot
    if group_listen_mod.is_bot_added_event_type(bot_added_type):
        _elog(
            "bot added chat=%s",
            (event or {}).get("chat_id") if isinstance(event, dict) else "",
        )
        return group_listen_mod.handle_bot_added_event(
            event=event if isinstance(event, dict) else {},
            header=header if isinstance(header, dict) else {},
        )

    # 用户进退群 → 更新花名册
    member_type = event_type
    if event_type == "event_callback" and isinstance(event, dict):
        inner_mem = str(event.get("type") or event.get("event_type") or "").strip()
        if group_listen_mod.is_user_added_event_type(
            inner_mem
        ) or group_listen_mod.is_user_removed_event_type(inner_mem):
            member_type = inner_mem
    if group_listen_mod.is_user_added_event_type(member_type):
        return group_listen_mod.handle_user_added_event(
            event=event if isinstance(event, dict) else {},
            header=header if isinstance(header, dict) else {},
        )
    if group_listen_mod.is_user_removed_event_type(member_type):
        return group_listen_mod.handle_user_removed_event(
            event=event if isinstance(event, dict) else {},
            header=header if isinstance(header, dict) else {},
        )

    # 旧版壳 type=event_callback：只有内层 event.type 是消息才当提问，
    # 避免通讯录更新等回调带着 open_id、空正文仍被当成私聊问句。
    if event_type == "event_callback" and isinstance(event, dict):
        inner = str(event.get("type") or event.get("event_type") or "").strip().lower()
        has_msg = bool(event.get("message") or event.get("message_type"))
        if inner and inner not in (
            "message",
            "im.message.receive_v1",
            "im.message.receive_v2",
            "im.message.receive",
        ) and not has_msg:
            log.info(
                "feishu skip non-message event_callback inner_type=%s keys=%s",
                inner,
                list(event.keys())[:8],
            )
            return {
                "ok": True,
                "skipped": True,
                "reason": f"non_message_event_callback:{inner}",
            }

    if event_type in (
        "im.message.receive_v1",
        "im.message.receive_v2",
        "event_callback",
        "message",
        "im.message.receive",
    ) or (isinstance(event, dict) and (event.get("message") or event.get("message_type"))):
        # 群聊 listen-only：先于 @ 门 / 空正文 skip，落库「哪个群、谁、成员」
        try:
            from . import group_listen as group_listen_mod

            listen_out = group_listen_mod.handle_group_listen(
                event=event if isinstance(event, dict) else {},
                header=header if isinstance(header, dict) else {},
            )
            if listen_out.get("accepted"):
                _elog(
                    "group_listen chat=%s speaker=%s members=%s",
                    listen_out.get("chat_id"),
                    listen_out.get("speaker_name") or listen_out.get("speaker_open_id"),
                    listen_out.get("member_count"),
                )
        except Exception as e:
            log.warning("group_listen failed: %s", e)

        payload = parse_im_message(event)
        if not payload:
            # 可诊断：msg_type / sender_type / 是否有 content，便于定位「有回调无回复」
            try:
                msg0 = event.get("message") if isinstance(event, dict) else {}
                if not isinstance(msg0, dict):
                    msg0 = {}
                sender0 = event.get("sender") if isinstance(event, dict) else {}
                if not isinstance(sender0, dict):
                    sender0 = {}
                log.info(
                    "feishu unsupported_or_empty msg_type=%s sender_type=%s "
                    "has_content=%s message_keys=%s",
                    str(msg0.get("message_type") or event.get("message_type") or "-"),
                    str(sender0.get("sender_type") or "-"),
                    "content" in msg0 or "content" in (event or {}),
                    list(msg0.keys())[:10],
                )
            except Exception:
                pass
            return {"ok": True, "skipped": True, "reason": "unsupported_or_empty"}
        # 群聊默认必须 @ 本机器人；私聊不受影响
        if not group_message_addressed_to_bot(payload):
            _elog(
                "group_no_at_bot chat=%s open_id=%s",
                payload.get("chat_id"),
                payload.get("feishu_open_id"),
            )
            return {
                "ok": True,
                "skipped": True,
                "reason": "group_no_at_bot",
                "inbound_message_id": str(payload.get("inbound_message_id") or ""),
            }
        inbound_id = str(payload.get("inbound_message_id") or "")
        if _dedup_seen(inbound_id):
            _elog("dedup skip message_id=%s", inbound_id)
            log.info("feishu dedup skip message_id=%s", inbound_id)
            return {"ok": True, "skipped": True, "reason": "duplicate_event", "inbound_message_id": inbound_id}

        payload["_mesh_started_at"] = time.time()

        if sync:
            # 单测 / 调试：同步执行（仍尽量出站）
            out = process_feishu_message_job(payload)
            out["envelope"] = {
                "channel": payload.get("channel"),
                "feishu_open_id": payload.get("feishu_open_id"),
                "chat_id": payload.get("chat_id"),
            }
            out["accepted"] = True
            out["mode"] = "sync"
            return out

        _elog(
            "accept async open_id=%s chat=%s text_len=%s",
            payload.get("feishu_open_id"),
            payload.get("chat_id"),
            len(str(payload.get("text") or "")),
        )
        _spawn_message_job(payload)
        return {
            "ok": True,
            "accepted": True,
            "mode": "async",
            "inbound_message_id": inbound_id,
            "envelope": {
                "channel": payload.get("channel"),
                "feishu_open_id": payload.get("feishu_open_id"),
                "chat_id": payload.get("chat_id"),
            },
        }

    log.info("feishu_bot skipped event_type=%s keys=%s", event_type or "unknown", list(body.keys())[:8])
    _elog("skipped event_type=%s keys=%s", event_type or "unknown", list(body.keys())[:8])
    return {"ok": True, "skipped": True, "reason": f"unhandled_event:{event_type or 'unknown'}"}
