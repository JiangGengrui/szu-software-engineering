"""Admin analytics dashboard, DFA sensitive-word console, and Agent intelligence views."""
import json
from datetime import datetime, timedelta
from typing import Any

from flask import Blueprint, flash, g, redirect, render_template, request, url_for

from .admin import admin_identity, require_page_admin
from .analytics import collect_dashboard_stats, generate_weekly_summary
from .auth import check_csrf
from .common import atomic, fail, fields
from .intelligence import get_latest_agent_overview, run_tag_semantic_agent
from .sensitive import DEFAULT_SENSITIVE_WORDS, add_word, delete_word, list_words, mask_text

bp = Blueprint("admin_insights", __name__, url_prefix="/admin")

CATEGORY_LABELS: dict[str, str] = {
    "custom": "自定义违规",
    "spam": "广告引流",
    "safety": "校园安全",
    "abuse": "不友善言论",
    "default": "内置词库",
}


def _safe_json_for_script(payload: Any) -> str:
    """Serialize JSON safely for embedding inside <script type='application/json'>."""
    raw = json.dumps(payload, ensure_ascii=False)
    return (
        raw.replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _format_utc(value: Any) -> str:
    if not isinstance(value, str) or not value:
        return "—"
    return value.replace("T", " ").replace("Z", "")


def _format_beijing(value: Any) -> str:
    """接口时间是带 Z 的 UTC；页面上没有注明时区的时间一律换算成北京时间。"""
    if not isinstance(value, str) or not value:
        return "—"
    return str(datetime.fromisoformat(value.removesuffix("Z")) + timedelta(hours=8))


def _normalize_stats(raw: dict[str, Any]) -> dict[str, Any]:
    raw_kpis = raw.get("kpis")
    kpi_src: dict[str, Any] = raw_kpis if isinstance(raw_kpis, dict) else raw
    kpis: dict[str, Any] = {
        "total_users": int(kpi_src.get("total_users", 0) or 0),
        "active_users": int(kpi_src.get("active_users", 0) or 0),
        "disabled_users": int(kpi_src.get("disabled_users", 0) or 0),
        "total_works": int(kpi_src.get("total_works", 0) or 0),
        "visible_works": int(kpi_src.get("visible_works", 0) or 0),
        "removed_works": int(kpi_src.get("removed_works", 0) or 0),
        "total_comments": int(kpi_src.get("total_comments", 0) or 0),
        "total_ratings": int(kpi_src.get("total_ratings", 0) or 0),
        "avg_rating": kpi_src.get("avg_rating"),
        "tag_count": int(kpi_src.get("tag_count", 0) or 0),
        "tag_group_count": int(kpi_src.get("tag_group_count", 0) or 0),
        "total_follows": int(kpi_src.get("total_follows", 0) or 0),
        "mutual_friend_pairs": int(kpi_src.get("mutual_friend_pairs", 0) or 0),
        "video_stream_count": int(kpi_src.get("video_stream_count", 0) or 0),
    }

    daily_trend: list[dict[str, Any]] = []
    for item in raw.get("daily_trend") or []:
        if isinstance(item, dict):
            daily_trend.append(
                {
                    "date": str(item.get("date") or ""),
                    "iso_date": str(item.get("iso_date") or ""),
                    "works": int(item.get("works", 0) or 0),
                    "comments": int(item.get("comments", 0) or 0),
                    "ratings": int(item.get("ratings", 0) or 0),
                }
            )

    top_tags: list[dict[str, Any]] = []
    for item in raw.get("top_tags") or []:
        if isinstance(item, dict):
            name = str(item.get("name") or item.get("tag") or "")
            if name:
                top_tags.append({"name": name, "count": int(item.get("count", 0) or 0)})

    raw_dist = raw.get("rating_distribution")
    rating_distribution: list[dict[str, int]] = []
    if isinstance(raw_dist, dict):
        for score in range(1, 6):
            count = raw_dist.get(score, raw_dist.get(str(score), 0))
            rating_distribution.append({"score": score, "count": int(count or 0)})
    elif isinstance(raw_dist, list):
        by_score: dict[int, int] = {}
        for item in raw_dist:
            if isinstance(item, dict) and item.get("score") is not None:
                by_score[int(item["score"])] = int(item.get("count", 0) or 0)
        for score in range(1, 6):
            rating_distribution.append({"score": score, "count": by_score.get(score, 0)})
    else:
        rating_distribution = [{"score": score, "count": 0} for score in range(1, 6)]

    raw_media = raw.get("media_breakdown")
    media_src = raw_media if isinstance(raw_media, dict) else {}
    media_breakdown = {
        "image": int(media_src.get("image", 0) or 0),
        "video": int(media_src.get("video", 0) or 0),
        "text": int(media_src.get("text", media_src.get("none", 0)) or 0),
    }

    top_creators: list[dict[str, Any]] = []
    for item in raw.get("top_creators") or []:
        if isinstance(item, dict):
            avg = item.get("avg_rating")
            if avg is None:
                avg = item.get("rating_avg")
            top_creators.append(
                {
                    "username": str(item.get("username") or ""),
                    "work_count": int(item.get("work_count", 0) or 0),
                    "avg_rating": float(avg) if avg is not None else None,
                }
            )

    raw_summary = raw.get("latest_weekly_summary")
    weekly_summary: dict[str, Any] | None = None
    if isinstance(raw_summary, dict) and raw_summary.get("summary"):
        weekly_summary = {
            "summary": str(raw_summary.get("summary") or ""),
            "engine": str(raw_summary.get("engine") or "fallback"),
            "created_at": _format_beijing(raw_summary.get("created_at")),
        }

    return {
        "kpis": kpis,
        "daily_trend": daily_trend,
        "top_tags": top_tags,
        "rating_distribution": rating_distribution,
        "media_breakdown": media_breakdown,
        "top_creators": top_creators,
        "latest_weekly_summary": weekly_summary,
    }


def _string_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value if item is not None and str(item)]
    if isinstance(value, str) and value:
        return [value]
    return []


def _normalize_overview(raw: dict[str, Any]) -> dict[str, Any]:
    tag_groups: list[dict[str, Any]] = []
    for item in raw.get("tag_groups") or []:
        if not isinstance(item, dict):
            continue
        tags: list[str] = []
        for entry in item.get("tags") or []:
            if isinstance(entry, dict):
                label = str(entry.get("tag") or entry.get("name") or "")
                if label:
                    tags.append(label)
            elif entry:
                tags.append(str(entry))
        tag_groups.append(
            {
                "id": item.get("id"),
                "name": str(item.get("name") or "未命名语义组"),
                "description": str(item.get("description") or item.get("rationale") or ""),
                "source": str(item.get("source") or "fallback"),
                "tags": tags,
                "work_count": item.get("work_count"),
                "updated_at": _format_utc(item.get("updated_at")),
            }
        )

    patterns: list[dict[str, Any]] = []
    for item in raw.get("patterns") or []:
        if not isinstance(item, dict):
            continue
        pattern_tags = _string_list(
            item.get("tags") or item.get("items") or item.get("itemset") or []
        )
        if not pattern_tags:
            continue
        support = float(item.get("support", 0.0) or 0.0)
        count_val = item.get("count", item.get("support_count", 0))
        patterns.append(
            {
                "tags": pattern_tags,
                "count": int(count_val or 0),
                "support": support,
                "size": len(pattern_tags),
            }
        )

    association_rules: list[dict[str, Any]] = []
    for item in raw.get("association_rules") or []:
        if not isinstance(item, dict):
            continue
        antecedent = _string_list(item.get("antecedent") or item.get("lhs") or item.get("from"))
        consequent = _string_list(item.get("consequent") or item.get("rhs") or item.get("to"))
        if not antecedent or not consequent:
            continue
        association_rules.append(
            {
                "antecedent": antecedent,
                "consequent": consequent,
                "support": float(item.get("support", 0.0) or 0.0),
                "confidence": float(item.get("confidence", 0.0) or 0.0),
                "lift": float(item.get("lift", 0.0) or 0.0),
            }
        )

    profiles: list[dict[str, Any]] = []
    for item in raw.get("profiles") or []:
        if not isinstance(item, dict):
            continue
        raw_user = item.get("user")
        user_obj: dict[str, Any] = raw_user if isinstance(raw_user, dict) else {}
        username = str(
            item.get("username") or user_obj.get("username") or f"用户 #{item.get('user_id', '')}"
        )
        top_tags: list[dict[str, Any]] = []
        for entry in item.get("top_tags") or []:
            if isinstance(entry, dict):
                tag_name = str(entry.get("tag") or entry.get("name") or "")
                if tag_name:
                    top_tags.append(
                        {"tag": tag_name, "weight": float(entry.get("weight", 0.0) or 0.0)}
                    )
            elif entry:
                top_tags.append({"tag": str(entry), "weight": 0.0})

        expanded_groups: list[dict[str, Any]] = []
        for entry in item.get("tag_groups") or []:
            if isinstance(entry, dict):
                group_name = str(entry.get("group") or entry.get("name") or "")
                if group_name:
                    expanded_groups.append(
                        {
                            "group": group_name,
                            "tags": _string_list(entry.get("tags") or []),
                            "weight": float(entry.get("weight", 0.0) or 0.0),
                        }
                    )

        raw_recs = (
            item.get("recommendations")
            or item.get("recommended_works")
            or item.get("top_works")
            or item.get("pushes")
            or []
        )
        recommendations: list[dict[str, Any]] = []
        for rec in raw_recs[:3]:
            if not isinstance(rec, dict):
                continue
            recommendations.append(
                {
                    "id": rec.get("id"),
                    "title": str(rec.get("title") or "无标题作品"),
                    "activity_date": str(rec.get("activity_date") or ""),
                    "tags": _string_list(rec.get("tags") or []),
                    "push_reason": str(rec.get("push_reason") or "匹配你的校园兴趣画像"),
                    "match_score": float(rec.get("match_score", 0.0) or 0.0),
                    "matched_group": rec.get("matched_group"),
                    "semantic_expanded": bool(rec.get("semantic_expanded", False)),
                }
            )

        profiles.append(
            {
                "user_id": item.get("user_id"),
                "username": username,
                "initial": username[:1].upper() if username else "U",
                "persona_label": str(item.get("persona_label") or "校园探索者"),
                "summary": str(item.get("summary") or ""),
                "top_tags": top_tags,
                "tag_groups": expanded_groups,
                "patterns": _string_list(item.get("patterns") or []),
                "recommendations": recommendations,
                "source": str(item.get("source") or "fallback"),
                "updated_at": _format_utc(item.get("updated_at")),
            }
        )

    raw_run = raw.get("latest_run")
    latest_run: dict[str, Any] | None = None
    if isinstance(raw_run, dict):
        trace_steps: list[dict[str, Any]] = []
        for index, step in enumerate(raw_run.get("trace") or [], start=1):
            if not isinstance(step, dict):
                continue
            title = str(
                step.get("title")
                or step.get("label")
                or step.get("name")
                or step.get("step")
                or f"步骤 {index}"
            )
            detail = str(step.get("detail") or step.get("summary") or step.get("message") or "")
            metric_labels = {
                "users": "活跃用户",
                "works": "可见作品",
                "patterns": "频繁模式",
                "rules": "关联规则",
                "profiles_updated": "更新画像",
                "engine": "推理引擎",
            }
            metrics: list[str] = []
            raw_metrics = step.get("metrics")
            if isinstance(raw_metrics, dict):
                for key, val in raw_metrics.items():
                    label = metric_labels.get(str(key), str(key))
                    metrics.append(f"{label}：{val}")
            else:
                skip = {
                    "step",
                    "stage",
                    "title",
                    "label",
                    "name",
                    "status",
                    "detail",
                    "summary",
                    "message",
                }
                for key, val in step.items():
                    if key not in skip and isinstance(val, (str, int, float, bool)):
                        label = metric_labels.get(str(key), str(key))
                        metrics.append(f"{label}：{val}")
                raw_groups = step.get("groups")
                if isinstance(raw_groups, list):
                    metrics.append(f"语义标签组：{len(raw_groups)}")
            trace_steps.append(
                {
                    "index": f"{index:02d}",
                    "step": str(step.get("step") or f"step_{index}"),
                    "title": title,
                    "status": str(step.get("status") or "completed"),
                    "detail": detail,
                    "metrics": metrics,
                }
            )
        latest_run = {
            "id": raw_run.get("id"),
            "kind": str(raw_run.get("kind") or "pattern_and_tag_agent"),
            "engine": str(raw_run.get("engine") or "fallback"),
            "summary": str(raw_run.get("summary") or ""),
            "created_at": _format_beijing(raw_run.get("created_at")),
            "trace": trace_steps,
        }

    return {
        "tag_groups": tag_groups,
        "patterns": patterns,
        "association_rules": association_rules,
        "profiles": profiles,
        "latest_run": latest_run,
        "llm_configured": bool(raw.get("llm_configured", False)),
    }


@bp.get("/analytics")
@atomic()
def analytics_page() -> Any:
    if require_page_admin() is None:
        return redirect(url_for("admin.login_page"))
    values = fields(request.args, {"sample"})
    sample = values.get("sample", "").strip()
    test_result: dict[str, Any] | None = None
    if sample:
        masked, hits = mask_text(sample)
        test_result = {
            "text": sample,
            "masked": masked,
            "hits": hits,
            "clean": len(hits) == 0,
        }

    stats = _normalize_stats(collect_dashboard_stats(14))
    raw_words = list_words()
    sensitive_words = [
        {
            "id": item.get("id"),
            "word": str(item.get("word") or ""),
            "category": str(item.get("category") or "custom"),
            "category_label": CATEGORY_LABELS.get(
                str(item.get("category") or "custom"), str(item.get("category") or "custom")
            ),
            "enabled": bool(item.get("enabled", True)),
            "created_at": _format_utc(item.get("created_at")),
        }
        for item in raw_words
        if isinstance(item, dict) and item.get("id") is not None
    ]
    chart_payload = {
        "daily_trend": stats["daily_trend"],
        "top_tags": stats["top_tags"],
        "rating_distribution": stats["rating_distribution"],
        "media_breakdown": stats["media_breakdown"],
    }
    return render_template(
        "analytics.html",
        active="analytics",
        stats=stats,
        sensitive_words=sensitive_words,
        default_words=list(DEFAULT_SENSITIVE_WORDS),
        default_words_count=len(DEFAULT_SENSITIVE_WORDS),
        test_result=test_result,
        stats_json=_safe_json_for_script(chart_payload),
    )


@bp.post("/analytics/summary")
@atomic(write=True)
def analytics_summary() -> Any:
    admin_identity()
    check_csrf()
    fields(request.form, {"csrf_token"})
    result = generate_weekly_summary()
    engine_label = "大模型" if result.get("engine") == "llm" else "规则摘要引擎"
    g.after_commit.append(
        lambda: flash(f"已通过{engine_label}生成最新校园活动小结。", "success")
    )
    return redirect(url_for("admin_insights.analytics_page"), code=303)


@bp.post("/sensitive/add")
@atomic(write=True)
def sensitive_add() -> Any:
    admin_identity()
    check_csrf()
    values = fields(request.form, {"csrf_token", "word", "category"})
    word = values.get("word", "").strip()
    category = values.get("category", "custom").strip() or "custom"
    if not word:
        fail(1001, "请输入需要添加的敏感词")
    created = add_word(word, category)
    created_word = created.word
    g.after_commit.append(
        lambda: flash(f"敏感词「{created_word}」已加入 DFA 词库，发布与评论校验立即生效。", "success")
    )
    return redirect(url_for("admin_insights.analytics_page"), code=303)


@bp.post("/sensitive/<int:word_id>/delete")
@atomic(write=True)
def sensitive_delete(word_id: int) -> Any:
    admin_identity()
    check_csrf()
    fields(request.form, {"csrf_token"})
    delete_word(word_id)
    g.after_commit.append(lambda: flash("敏感词已从自定义词库移除。", "success"))
    return redirect(url_for("admin_insights.analytics_page"), code=303)


@bp.get("/intelligence")
@atomic()
def intelligence_page() -> Any:
    if require_page_admin() is None:
        return redirect(url_for("admin.login_page"))
    overview = _normalize_overview(get_latest_agent_overview())
    return render_template("intelligence.html", active="intelligence", overview=overview)


@bp.post("/intelligence/run")
@atomic(write=True)
def intelligence_run() -> Any:
    admin_identity()
    check_csrf()
    fields(request.form, {"csrf_token"})
    result = run_tag_semantic_agent()
    group_count = len(result.get("tag_groups") or [])
    profile_count = len(result.get("profiles") or [])
    engine_label = "大模型" if result.get("engine") == "llm" else "离线语义引擎"
    message = (
        f"智能体已完成模式挖掘与语义标签聚类（{engine_label}："
        f"生成 {group_count} 个语义标签组，更新 {profile_count} 位用户画像）。"
    )
    g.after_commit.append(lambda: flash(message, "success"))
    return redirect(url_for("admin_insights.intelligence_page"), code=303)
