"""AI assistant APIs: Polaroid captioning, NL campus search, memory albums, and text check."""
import base64
import hashlib
import json
import re
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from flask import Blueprint, request
from sqlalchemy import func, select

from . import media
from .auth import require_user
from .common import (
    activity_date,
    atomic,
    clean_tag,
    fail,
    fields,
    json_fields,
    ok,
    tag_names,
    text,
    today,
    transaction,
)
from .intelligence import CAMPUS_SEMANTIC_CLUSTERS, ensure_agent_ready, load_tag_groups
from .llm import chat_json, llm_configured
from .models import Media, Rating, Tag, User, Work, WorkTag, db
from .sensitive import check_text_hits, mask_text
from .work import average, projections

bp = Blueprint("ai_assistant", __name__, url_prefix="/api/ai")

ISO_DATE_RE = re.compile(r"([0-9]{4})-([0-9]{1,2})-([0-9]{1,2})")
CN_YMD_RE = re.compile(r"([0-9]{4})年([0-9]{1,2})月([0-9]{1,2})[日号]?")
CN_MD_RE = re.compile(r"(?<![0-9])([0-9]{1,2})月([0-9]{1,2})[日号]?")
RECENT_DAYS_RE = re.compile(r"最?近\s*([0-9]{1,3}|[一二两三四五六七八九十]+)\s*天")
QUERY_SPLIT_RE = re.compile(r"[\s,，。、；;：:！!？?/|\\()（）【】《》\"'“”]+")

CN_NUM_MAP: dict[str, int] = {
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
    "十": 10,
}

SEARCH_STOP_PHRASES: tuple[str, ...] = (
    "帮我找一下",
    "帮我查一下",
    "帮我搜一下",
    "帮我找",
    "帮我查",
    "帮我搜",
    "看一下",
    "查一下",
    "找一下",
    "搜一下",
    "纯文字",
    "前天",
    "昨天",
    "昨日",
    "今天",
    "今日",
    "本周",
    "这周",
    "上周",
    "近期",
    "最近",
    "半个月",
    "短视频",
    "视频",
    "短片",
    "录像",
    "照片",
    "图片",
    "相片",
    "影集",
    "美图",
    "文字",
    "校园影集",
    "校园",
    "关于",
    "有关",
    "相关",
    "所有",
    "全部",
    "作品",
    "动态",
    "记录",
    "看看",
    "的和",
    "或者",
    "以及",
    "并且",
    "一下",
)

CAPTION_TEMPLATES: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "校园体育": (
        "奔跑在阳光下的校园赛场",
        (
            "阳光洒在红色跑道上，耳边是此起彼伏的呐喊与脚步声。"
            "每一滴汗水都在定格青春最炽热的节拍，把今天并肩冲刺的瞬间悄悄夹进校园影集。"
        ),
        ("校运会", "校园跑", "体育"),
    ),
    "校园风光": (
        "暮色温柔掠过校园屋檐",
        (
            "微风穿过林荫与教学楼檐角，把傍晚的光线染成温柔的焦糖色。"
            "停下脚步抬头看一眼此刻的天空，原来最动人的风景一直藏在日常走过的校园角落。"
        ),
        ("校园风光", "晚霞", "摄影"),
    ),
    "社团与志愿": (
        "热忱相聚的校园活动时光",
        (
            "帐篷、海报与笑着招手的身影让广场格外热闹。"
            "从忙碌筹备到并肩完成每一次服务，正是这些彼此照亮的相遇，让大学回忆有了温度。"
        ),
        ("社团招新", "志愿服务", "活动"),
    ),
    "学习与科创": (
        "灵感闪烁的安静探索时刻",
        (
            "桌面摊开的笔记与屏幕微光见证着一次次推演与打磨。"
            "把专注投入的午后留存下来，未来翻开这一页，仍会记得当时眼里对新知的热爱。"
        ),
        ("学习", "科创", "记录"),
    ),
    "校园日常": (
        "定格今日份校园温柔日常",
        (
            "没有刻意安排的镜头，却装下了最真实自在的校园气息。"
            "按下快门留住这一刻的微风、笑声与光影，让平凡的一天也变成值得回味的拍立得记忆。"
        ),
        ("校园日常", "生活", "打卡"),
    ),
}


def _parse_cn_int(token: str) -> int | None:
    if token.isdigit():
        return int(token)
    if token in CN_NUM_MAP:
        return CN_NUM_MAP[token]
    if len(token) == 2 and token[0] == "十" and token[1] in CN_NUM_MAP:
        return 10 + CN_NUM_MAP[token[1]]
    if len(token) == 2 and token[1] == "十" and token[0] in CN_NUM_MAP:
        return CN_NUM_MAP[token[0]] * 10
    if len(token) == 3 and token[1] == "十" and token[0] in CN_NUM_MAP and token[2] in CN_NUM_MAP:
        return CN_NUM_MAP[token[0]] * 10 + CN_NUM_MAP[token[2]]
    return None


def _encode_staged_image(user_id: int, raw_keys: list[Any]) -> tuple[str | None, int]:
    """Validate staged media keys strictly against traversal and base64-encode first image."""
    image_uri: str | None = None
    image_count = 0
    root = media.media_root()
    tmp_dir = (root / "tmp").resolve()

    for raw_key in raw_keys:
        key = text(raw_key)
        if not key or "/" in key or "\\" in key or ".." in key or "\x00" in key:
            fail(1001, "媒体引用不合法")

        staged_match = media.STAGED_KEY.fullmatch(key)
        tmp_match = media.TMP_KEY.fullmatch(key)
        if staged_match is not None:
            if int(staged_match[1]) != user_id:
                fail(1001, "媒体引用不合法")
            target = (root / key).resolve()
            if target.parent != root or target.is_symlink():
                fail(1001, "媒体引用不合法")
            if not target.is_file():
                fail(1004, "媒体引用不存在或已过期")
            ext = staged_match[3]
            if ext not in ("png", "jpg"):
                continue
            try:
                data = target.read_bytes()
            except OSError:
                fail(1016)
            if not 0 < len(data) <= media.IMAGE_LIMIT:
                fail(1015, "媒体文件超出大小上限")
            if ext == "png" and not media.valid_png(data):
                fail(1015, "图片格式不合法")
            if ext == "jpg" and not media.valid_jpeg(data):
                fail(1015, "图片格式不合法")
            image_count += 1
            if image_uri is None:
                mime = media.MIMES[ext]
                encoded = base64.b64encode(data).decode("ascii")
                image_uri = f"data:{mime};base64,{encoded}"
            continue

        if tmp_match is not None:
            target = (tmp_dir / key).resolve()
            if target.parent != tmp_dir or target.is_symlink():
                fail(1001, "媒体引用不合法")
            if not target.is_file():
                fail(1004, "媒体引用不存在或已过期")
            try:
                data = target.read_bytes()
            except OSError:
                fail(1016)
            if not 0 < len(data) <= media.IMAGE_LIMIT:
                fail(1015, "媒体文件超出大小上限")
            mime = (
                "image/png"
                if media.valid_png(data)
                else "image/jpeg"
                if media.valid_jpeg(data)
                else ""
            )
            if not mime:
                fail(1015, "临时文件不是受支持的图片格式")
            image_count += 1
            if image_uri is None:
                encoded = base64.b64encode(data).decode("ascii")
                image_uri = f"data:{mime};base64,{encoded}"
            continue

        fail(1001, "媒体引用不合法")

    return image_uri, image_count


def _sanitize_tags(raw_tags: Any, fallback_tags: list[str]) -> list[str]:
    candidates: list[str] = []
    if isinstance(raw_tags, list):
        for item in raw_tags:
            if not isinstance(item, str):
                continue
            cleaned = clean_tag(item)
            if 1 <= len(cleaned) <= 10 and cleaned not in candidates and not check_text_hits(cleaned):
                candidates.append(cleaned)
            if len(candidates) >= 5:
                break
    for fb in fallback_tags:
        cleaned = clean_tag(fb)
        if 1 <= len(cleaned) <= 10 and cleaned not in candidates:
            candidates.append(cleaned)
        if len(candidates) >= 3:
            break
    return tag_names(candidates[:5], publishing=True)


def _fallback_caption(
    hint: str,
    act_date: date | None,
    existing_tags: list[str],
    image_count: int,
) -> dict[str, Any]:
    matched_group = "校园日常"
    matched_keywords: list[str] = []
    if hint:
        for group_name, _, keywords in CAMPUS_SEMANTIC_CLUSTERS:
            hits = [kw for kw in keywords if kw in hint]
            if hits:
                matched_group = group_name
                matched_keywords.extend(hits)
                break
        for tag in existing_tags:
            if tag in hint and tag not in matched_keywords:
                matched_keywords.append(tag)

    base_title, base_content, default_tags = CAPTION_TEMPLATES[matched_group]
    date_prefix = f"{act_date.month}月{act_date.day}日 · " if act_date is not None else ""
    photo_prefix = f"用{image_count}张镜头定格此刻：" if image_count > 0 else ""

    if hint and not check_text_hits(hint):
        short_hint = hint.splitlines()[0].strip()[:18]
        title = f"{date_prefix}{short_hint}"[:50]
        content = f"{photo_prefix}记录「{short_hint}」。{base_content}"[:2000]
    else:
        title = f"{date_prefix}{base_title}"[:50]
        content = f"{photo_prefix}{base_content}"[:2000]

    raw_tag_list = matched_keywords[:3] + list(default_tags)
    normalized_tags = _sanitize_tags(raw_tag_list, list(default_tags))
    return {
        "title": title,
        "content": content,
        "tags": normalized_tags,
        "engine": "fallback",
    }


@bp.post("/caption")
@atomic()
def generate_caption() -> Any:
    user = require_user()
    data = json_fields({"media_keys", "hint", "activity_date"})

    hint = ""
    if "hint" in data and data["hint"] is not None:
        hint = text(data["hint"]).strip()
        if len(hint) > 500:
            fail(1001, "提示说明不能超过500字")

    parsed_date: date | None = None
    if "activity_date" in data and data["activity_date"] not in (None, ""):
        parsed_date = activity_date(data["activity_date"])

    image_uri: str | None = None
    image_count = 0
    if "media_keys" in data and data["media_keys"] is not None:
        raw_keys = data["media_keys"]
        if not isinstance(raw_keys, list) or len(raw_keys) > 9:
            fail(1001, "媒体引用不合法")
        image_uri, image_count = _encode_staged_image(user.id, raw_keys)

    existing_tags = list(
        db.session.scalars(select(Tag.name).order_by(Tag.name.asc()).limit(30))
    )
    fallback = _fallback_caption(hint, parsed_date, existing_tags, image_count)

    if llm_configured():
        system_prompt = (
            "你是深圳大学「校园影集」拍立得风图文配文助手。"
            "请结合用户提供的图片（如有）、提示词、活动日期与站内常见标签，生成温暖自然的校园影集标题、正文和 2—4 个标签。"
            "严格只返回 JSON 对象："
            '{"title":"不超过24字标题","content":"60—160字温暖校园配文","tags":["标签1","标签2"]}。'
            "每个标签 1—10 字，禁止输出任何敏感词或额外说明。"
        )
        context_payload = {
            "hint": hint,
            "activity_date": parsed_date.isoformat() if parsed_date else today().isoformat(),
            "has_image": image_uri is not None,
            "existing_tags": existing_tags[:20],
        }
        user_prompt = f"请生成校园影集配文：{json.dumps(context_payload, ensure_ascii=False)}"
        parsed, _ = chat_json(
            system_prompt,
            user_prompt,
            image_data_uri=image_uri,
        )
        if parsed is None and image_uri is not None:
            # Text-only LLMs (e.g. deepseek-chat) reject multimodal payloads; retry text-only.
            text_context = {**context_payload, "has_image": False, "image_count": image_count}
            parsed, _ = chat_json(
                system_prompt,
                f"请根据提示与校园活动上下文生成影集配文：{json.dumps(text_context, ensure_ascii=False)}",
            )
        if parsed is not None:
            raw_title = parsed.get("title")
            raw_content = parsed.get("content")
            if isinstance(raw_title, str) and isinstance(raw_content, str):
                title = raw_title.strip()[:50]
                content = raw_content.strip()[:2000]
                if title and content and not check_text_hits(title) and not check_text_hits(content):
                    clean_tags = _sanitize_tags(parsed.get("tags"), fallback["tags"])
                    return ok(
                        {
                            "title": title,
                            "content": content,
                            "tags": clean_tags,
                            "engine": "llm",
                        }
                    )

    return ok(fallback)


def _extract_date_range(query: str, ref_today: date) -> tuple[date | None, date | None, str]:
    cleaned = query
    iso_match = ISO_DATE_RE.search(cleaned)
    if iso_match:
        try:
            exact = date(int(iso_match[1]), int(iso_match[2]), int(iso_match[3]))
            cleaned = cleaned.replace(iso_match[0], " ")
            return exact, exact, cleaned
        except ValueError:
            pass

    ymd_match = CN_YMD_RE.search(cleaned)
    if ymd_match:
        try:
            exact = date(int(ymd_match[1]), int(ymd_match[2]), int(ymd_match[3]))
            cleaned = cleaned.replace(ymd_match[0], " ")
            return exact, exact, cleaned
        except ValueError:
            pass

    md_match = CN_MD_RE.search(cleaned)
    if md_match:
        try:
            exact = date(ref_today.year, int(md_match[1]), int(md_match[2]))
            cleaned = cleaned.replace(md_match[0], " ")
            return exact, exact, cleaned
        except ValueError:
            pass

    recent_match = RECENT_DAYS_RE.search(cleaned)
    if recent_match:
        num = _parse_cn_int(recent_match[1])
        if num is not None and 1 <= num <= 365:
            cleaned = cleaned.replace(recent_match[0], " ")
            return ref_today - timedelta(days=num - 1), ref_today, cleaned

    if "今天" in cleaned or "今日" in cleaned:
        return ref_today, ref_today, cleaned
    if "昨天" in cleaned or "昨日" in cleaned:
        day = ref_today - timedelta(days=1)
        return day, day, cleaned
    if "前天" in cleaned:
        day = ref_today - timedelta(days=2)
        return day, day, cleaned
    if "半个月" in cleaned:
        return ref_today - timedelta(days=14), ref_today, cleaned
    if "本周" in cleaned or "这周" in cleaned:
        monday = ref_today - timedelta(days=ref_today.weekday())
        return monday, ref_today, cleaned
    if "上周" in cleaned:
        last_monday = ref_today - timedelta(days=ref_today.weekday() + 7)
        last_sunday = last_monday + timedelta(days=6)
        return last_monday, last_sunday, cleaned
    if "最近" in cleaned or "近期" in cleaned:
        return ref_today - timedelta(days=14), ref_today, cleaned
    return None, None, cleaned


def _extract_media_kind(query: str) -> str | None:
    lowered = query.lower()
    if any(token in lowered for token in ("视频", "短片", "录像", "vlog")):
        return "video"
    if any(token in lowered for token in ("照片", "图片", "相片", "影集", "美图")):
        return "image"
    if "纯文字" in lowered or "文字" in lowered:
        return "text"
    return None


def _expand_tags_via_groups(
    matched_tags: list[str],
    matched_groups: list[str],
    tag_groups: list[dict[str, Any]],
    tag_to_group: dict[str, str],
) -> tuple[list[str], list[str]]:
    group_by_name = {item["name"]: item["tags"] for item in tag_groups}
    groups_out: list[str] = []
    for g_name in matched_groups:
        if g_name in group_by_name and g_name not in groups_out:
            groups_out.append(g_name)
    for t_name in matched_tags:
        mapped_group = tag_to_group.get(t_name)
        if mapped_group and mapped_group not in groups_out:
            groups_out.append(mapped_group)

    expanded: list[str] = []
    for t_name in matched_tags:
        if t_name not in expanded:
            expanded.append(t_name)
    for g_name in groups_out:
        for t_name in group_by_name.get(g_name, []):
            if t_name not in expanded:
                expanded.append(t_name)
    return expanded, groups_out


def _parse_nl_query_fallback(
    query: str,
    all_tags: list[str],
    tag_groups: list[dict[str, Any]],
    tag_to_group: dict[str, str],
    ref_today: date,
) -> dict[str, Any]:
    date_from, date_to, residual = _extract_date_range(query, ref_today)
    media_kind = _extract_media_kind(query)

    matched_tags: list[str] = []
    for t_name in sorted(all_tags, key=len, reverse=True):
        if t_name in query and t_name not in matched_tags:
            matched_tags.append(t_name)

    matched_groups: list[str] = []
    for g_item in tag_groups:
        g_name = str(g_item["name"])
        if g_name in query and g_name not in matched_groups:
            matched_groups.append(g_name)

    expanded_tags, final_groups = _expand_tags_via_groups(
        matched_tags, matched_groups, tag_groups, tag_to_group
    )

    # Extract leftover meaningful keywords after stripping recognized tokens.
    for token in matched_tags + final_groups:
        residual = residual.replace(token, " ")
    for phrase in SEARCH_STOP_PHRASES:
        residual = residual.replace(phrase, " ")
    keywords: list[str] = []
    for part in QUERY_SPLIT_RE.split(residual):
        cleaned = part.strip("的和与或了呢吧啊呀")
        if len(cleaned) >= 2 and cleaned not in keywords and cleaned not in matched_tags:
            keywords.append(cleaned)

    return {
        "date_from": date_from,
        "date_to": date_to,
        "tags": matched_tags,
        "expanded_tags": expanded_tags,
        "tag_groups": final_groups,
        "media_kind": media_kind,
        "keywords": keywords[:6],
    }


def _parse_optional_iso(raw: Any) -> date | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        return date.fromisoformat(raw.strip())
    except ValueError:
        return None


def _parse_nl_query_llm(
    query: str,
    all_tags: list[str],
    tag_groups: list[dict[str, Any]],
    tag_to_group: dict[str, str],
    ref_today: date,
) -> dict[str, Any] | None:
    if not llm_configured():
        return None
    system_prompt = (
        "你是深圳大学「校园影集」自然语言检索解析器。请把用户的中文查询解析为结构化过滤条件，"
        "严格只返回 JSON 对象："
        '{"date_from":"YYYY-MM-DD或null","date_to":"YYYY-MM-DD或null",'
        '"tags":["站内匹配标签"],"tag_groups":["站内标签组"],'
        '"media_kind":"image|video|text|null","keywords":["额外关键词"]}。'
    )
    payload = {
        "today": ref_today.isoformat(),
        "query": query,
        "available_tags": all_tags[:40],
        "tag_groups": [{"name": g["name"], "tags": g["tags"]} for g in tag_groups],
    }
    parsed, _ = chat_json(
        system_prompt,
        f"请解析以下自然语言检索：{json.dumps(payload, ensure_ascii=False)}",
    )
    if parsed is None:
        return None

    date_from = _parse_optional_iso(parsed.get("date_from"))
    date_to = _parse_optional_iso(parsed.get("date_to"))
    if date_from and date_to and date_from > date_to:
        date_from, date_to = date_to, date_from

    valid_tags = set(all_tags)
    raw_tags = parsed.get("tags")
    matched_tags = (
        [t for t in raw_tags if isinstance(t, str) and t in valid_tags]
        if isinstance(raw_tags, list)
        else []
    )
    valid_groups = {str(g["name"]) for g in tag_groups}
    raw_groups = parsed.get("tag_groups")
    matched_groups = (
        [g for g in raw_groups if isinstance(g, str) and g in valid_groups]
        if isinstance(raw_groups, list)
        else []
    )
    expanded_tags, final_groups = _expand_tags_via_groups(
        matched_tags, matched_groups, tag_groups, tag_to_group
    )
    raw_kind = parsed.get("media_kind")
    media_kind = raw_kind if raw_kind in ("image", "video", "text") else None
    raw_kw = parsed.get("keywords")
    keywords = (
        [k.strip()[:20] for k in raw_kw if isinstance(k, str) and len(k.strip()) >= 2][:6]
        if isinstance(raw_kw, list)
        else []
    )
    return {
        "date_from": date_from,
        "date_to": date_to,
        "tags": matched_tags,
        "expanded_tags": expanded_tags,
        "tag_groups": final_groups,
        "media_kind": media_kind,
        "keywords": keywords,
    }


def _build_search_explanation(
    parsed: dict[str, Any],
    result_count: int,
    relaxed_text: bool,
) -> str:
    parts: list[str] = []
    d_from: date | None = parsed["date_from"]
    d_to: date | None = parsed["date_to"]
    if d_from and d_to:
        if d_from == d_to:
            parts.append(f"日期={d_from.isoformat()}")
        else:
            parts.append(f"日期={d_from.isoformat()}~{d_to.isoformat()}")
    elif d_from:
        parts.append(f"日期≥{d_from.isoformat()}")
    elif d_to:
        parts.append(f"日期≤{d_to.isoformat()}")

    kind_labels = {"image": "图片作品", "video": "视频作品", "text": "纯文字作品"}
    if parsed["media_kind"] in kind_labels:
        parts.append(f"类型={kind_labels[parsed['media_kind']]}")

    if parsed["tag_groups"]:
        parts.append(
            f"智能体标签组「{'、'.join(parsed['tag_groups'])}」"
            f"扩展至「{'、'.join(parsed['expanded_tags'][:6])}」"
        )
    elif parsed["tags"]:
        parts.append(f"标签=「{'、'.join(parsed['tags'])}」")

    if parsed["keywords"]:
        parts.append(f"关键词=「{'、'.join(parsed['keywords'])}」")

    prefix = "已解析条件：" + "；".join(parts) if parts else "按全文语义检索可见作品"
    suffix = "（当前同主题暂无配图，已包含文字记录）" if relaxed_text else ""
    return f"{prefix}，共命中 {result_count} 条可见作品{suffix}。"


@bp.post("/search")
def natural_language_search() -> Any:
    data = json_fields({"query"}, {"query"})
    query = text(data["query"]).strip()
    if not 1 <= len(query) <= 100:
        fail(1001, "检索语句须为1—100字")

    ensure_agent_ready()
    with transaction():
        ref_today = today()
        all_tags = list(db.session.scalars(select(Tag.name).order_by(Tag.name.asc())))
        tag_groups, tag_to_group = load_tag_groups()

        llm_parsed = _parse_nl_query_llm(query, all_tags, tag_groups, tag_to_group, ref_today)
        if llm_parsed is not None:
            parsed = llm_parsed
            engine = "llm"
        else:
            parsed = _parse_nl_query_fallback(query, all_tags, tag_groups, tag_to_group, ref_today)
            engine = "fallback"

        stmt = (
            select(Work)
            .join(User, Work.user_id == User.id)
            .where(Work.status == "visible", User.status == "active")
        )
        if parsed["date_from"] is not None:
            stmt = stmt.where(Work.activity_date >= parsed["date_from"])
        if parsed["date_to"] is not None:
            stmt = stmt.where(Work.activity_date <= parsed["date_to"])
        candidates = list(
            db.session.scalars(stmt.order_by(Work.created_at.desc(), Work.id.desc()))
        )

        candidate_ids = [work.id for work in candidates]
        tags_by_work: dict[int, list[str]] = defaultdict(list)
        media_kind_by_work: dict[int, str] = {}
        if candidate_ids:
            for wid, tname in db.session.execute(
                select(WorkTag.work_id, Tag.name)
                .join(Tag, WorkTag.tag_id == Tag.id)
                .where(WorkTag.work_id.in_(candidate_ids))
            ):
                tags_by_work[int(wid)].append(str(tname))
            for wid, kind in db.session.execute(
                select(Media.work_id, Media.kind)
                .where(Media.work_id.in_(candidate_ids), Media.active.is_(True))
                .order_by(Media.position.asc())
            ):
                if int(wid) not in media_kind_by_work:
                    media_kind_by_work[int(wid)] = str(kind)

        direct_tag_set = set(parsed["tags"])
        expanded_tag_set = set(parsed["expanded_tags"])
        keywords: list[str] = parsed["keywords"]
        target_kind: str | None = parsed["media_kind"]

        def score_work(work: Work) -> float:
            w_tags = set(tags_by_work.get(work.id, []))
            haystack = f"{work.title} {work.content}".lower()
            score = 0.0
            if expanded_tag_set:
                score += 3.0 * len(w_tags & direct_tag_set)
                score += 2.0 * len(w_tags & (expanded_tag_set - direct_tag_set))
                for t_name in expanded_tag_set:
                    if t_name.lower() in haystack:
                        score += 1.0
            for kw in keywords:
                if kw.lower() in haystack or any(kw in t for t in w_tags):
                    score += 1.5
            return score

        topic_filtered: list[tuple[float, Work]] = []
        has_topic_filter = bool(expanded_tag_set or keywords)
        for work in candidates:
            if not has_topic_filter:
                topic_filtered.append((1.0, work))
                continue
            sc = score_work(work)
            if sc > 0:
                topic_filtered.append((sc, work))

        relaxed_text = False
        if target_kind is not None:
            strict_matches = [
                (sc, work)
                for sc, work in topic_filtered
                if media_kind_by_work.get(work.id, "text") == target_kind
            ]
            if strict_matches:
                final_scored = strict_matches
            elif target_kind == "image":
                # Keep video excluded; allow text-only records when no matching images exist yet.
                final_scored = [
                    (sc, work)
                    for sc, work in topic_filtered
                    if media_kind_by_work.get(work.id, "text") != "video"
                ]
                relaxed_text = bool(final_scored)
            else:
                final_scored = []
        else:
            final_scored = topic_filtered

        final_scored.sort(
            key=lambda item: (-item[0], -item[1].created_at.timestamp(), -item[1].id)
        )
        matched_works = [work for _, work in final_scored[:20]]
        cards = projections(matched_works, mode="public")

        explanation = _build_search_explanation(parsed, len(cards), relaxed_text)
        return ok(
            {
                "query": query,
                "engine": engine,
                "parsed": {
                    "date_from": parsed["date_from"].isoformat() if parsed["date_from"] else None,
                    "date_to": parsed["date_to"].isoformat() if parsed["date_to"] else None,
                    "tags": parsed["tags"],
                    "expanded_tags": parsed["expanded_tags"],
                    "tag_groups": parsed["tag_groups"],
                    "media_kind": parsed["media_kind"],
                    "keywords": parsed["keywords"],
                    "explanation": explanation,
                },
                "list": cards,
                "total": len(cards),
            }
        )


@bp.get("/albums")
def list_memory_albums() -> Any:
    fields(request.args, set())
    ensure_agent_ready()
    with transaction():
        tag_groups, tag_to_group = load_tag_groups()
        group_meta = {item["name"]: item for item in tag_groups}

        works = list(
            db.session.scalars(
                select(Work)
                .join(User, Work.user_id == User.id)
                .where(Work.status == "visible", User.status == "active")
                .order_by(Work.activity_date.desc(), Work.created_at.desc(), Work.id.desc())
            )
        )
        if not works:
            return ok({"albums": []})

        work_ids = [w.id for w in works]
        tags_by_work: dict[int, list[str]] = defaultdict(list)
        for wid, tname in db.session.execute(
            select(WorkTag.work_id, Tag.name)
            .join(Tag, WorkTag.tag_id == Tag.id)
            .where(WorkTag.work_id.in_(work_ids))
            .order_by(Tag.name.asc())
        ):
            tags_by_work[int(wid)].append(str(tname))

        rating_sums: dict[int, tuple[int, int]] = {}
        for wid, score_sum, score_cnt in db.session.execute(
            select(Rating.work_id, func.sum(Rating.score), func.count(Rating.id))
            .where(Rating.work_id.in_(work_ids))
            .group_by(Rating.work_id)
        ):
            rating_sums[int(wid)] = (int(score_sum or 0), int(score_cnt or 0))

        cards_by_id = {card["id"]: card for card in projections(works, mode="public")}
        buckets: dict[str, list[Work]] = defaultdict(list)

        for work in works:
            w_tags = tags_by_work.get(work.id, [])
            group_hits: dict[str, int] = defaultdict(int)
            for t_name in w_tags:
                g_name = tag_to_group.get(t_name)
                if g_name is not None:
                    group_hits[g_name] += 1
            if group_hits:
                primary_album = min(group_hits.items(), key=lambda pair: (-pair[1], pair[0]))[0]
            elif w_tags:
                primary_album = w_tags[0]
            else:
                primary_album = "校园日常"
            buckets[primary_album].append(work)

        albums: list[dict[str, Any]] = []
        for album_name, album_works in buckets.items():
            meta = group_meta.get(album_name)
            slug = (
                f"group-{meta['id']}"
                if meta is not None
                else f"topic-{hashlib.sha1(album_name.encode('utf-8')).hexdigest()[:8]}"
            )
            dates = [w.activity_date for w in album_works]
            min_date, max_date = min(dates), max(dates)
            date_range = (
                min_date.isoformat()
                if min_date == max_date
                else f"{min_date.isoformat()} ~ {max_date.isoformat()}"
            )
            total_score = sum(rating_sums.get(w.id, (0, 0))[0] for w in album_works)
            total_ratings = sum(rating_sums.get(w.id, (0, 0))[1] for w in album_works)
            album_rating = average(total_score, total_ratings)

            album_cards = [cards_by_id[w.id] for w in album_works]
            cover_url = next(
                (card["cover_url"] for card in album_cards if card.get("cover_url")),
                None,
            )
            album_tags = sorted({t for w in album_works for t in tags_by_work.get(w.id, [])})
            desc = meta["description"] if meta is not None else f"围绕「{album_name}」主题自动聚合的校园记忆"
            tag_snippet = f"（涵盖{'、'.join(album_tags[:4])}）" if album_tags else ""
            summary = (
                f"{desc}。本回忆册共收录 {len(album_works)} 条作品{tag_snippet}，"
                f"时间跨度 {date_range}。"
            )
            albums.append(
                {
                    "slug": slug,
                    "name": album_name,
                    "tags": album_tags,
                    "work_count": len(album_works),
                    "date_range": date_range,
                    "rating_avg": album_rating,
                    "cover_url": cover_url,
                    "summary": summary,
                    "works": album_cards,
                }
            )

        albums.sort(key=lambda item: (-item["work_count"], item["name"]))
        return ok({"albums": albums})


@bp.post("/check-text")
@atomic()
def check_text_endpoint() -> Any:
    data = json_fields({"text"}, {"text"})
    value = text(data["text"])
    if len(value) > 5000:
        fail(1001, "检测文本不能超过5000字")
    masked, hits = mask_text(value)
    return ok({"clean": len(hits) == 0, "hits": hits, "masked": masked})
