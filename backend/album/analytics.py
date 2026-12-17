"""Campus activity analytics dashboard metrics and AI/rule-based weekly summary."""
import json
from collections import Counter
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select

from .common import iso, now, today, transaction
from .llm import chat_text, llm_configured
from .models import (
    AgentRun,
    Comment,
    Media,
    Rating,
    Tag,
    TagGroup,
    User,
    UserFollow,
    Work,
    WorkTag,
    db,
)
from .work import average


def _beijing_date(value: datetime) -> date:
    return (value + timedelta(hours=8)).date()


def collect_dashboard_stats(days: int = 14) -> dict[str, Any]:
    """Collect KPIs, multi-series daily trends, top tags, ratings, media mix, and creators."""
    span = max(1, min(int(days), 90))
    end_day = today()
    start_day = end_day - timedelta(days=span - 1)
    day_list = [start_day + timedelta(days=offset) for offset in range(span)]
    day_set = set(day_list)

    total_users = int(db.session.scalar(select(func.count(User.id))) or 0)
    active_users = int(
        db.session.scalar(select(func.count(User.id)).where(User.status == "active")) or 0
    )
    disabled_users = int(
        db.session.scalar(select(func.count(User.id)).where(User.status == "disabled")) or 0
    )

    total_works = int(db.session.scalar(select(func.count(Work.id))) or 0)
    visible_works = int(
        db.session.scalar(
            select(func.count(Work.id))
            .join(User, Work.user_id == User.id)
            .where(Work.status == "visible", User.status == "active")
        )
        or 0
    )
    removed_works = max(0, total_works - visible_works)

    total_comments = int(db.session.scalar(select(func.count(Comment.id))) or 0)
    rating_sum_raw, rating_count_raw = db.session.execute(
        select(func.sum(Rating.score), func.count(Rating.id))
    ).one()
    total_ratings = int(rating_count_raw or 0)
    avg_rating = average(int(rating_sum_raw or 0), total_ratings)

    tag_count = int(db.session.scalar(select(func.count(Tag.id))) or 0)
    tag_group_count = int(db.session.scalar(select(func.count(TagGroup.id))) or 0)

    active_student_ids = set(
        db.session.scalars(select(User.id).where(User.role == "user", User.status == "active"))
    )
    follow_edges = {
        (int(follower_id), int(followee_id))
        for follower_id, followee_id in db.session.execute(
            select(UserFollow.follower_id, UserFollow.followee_id)
        )
        if int(follower_id) in active_student_ids and int(followee_id) in active_student_ids
    }
    mutual_friend_pairs = len(
        {(min(a, b), max(a, b)) for a, b in follow_edges if (b, a) in follow_edges}
    )
    video_stream_count = int(
        db.session.scalar(
            select(func.count(Media.id))
            .join(Work, Media.work_id == Work.id)
            .join(User, Work.user_id == User.id)
            .where(
                Media.kind == "video",
                Media.active.is_(True),
                Work.status == "visible",
                User.status == "active",
            )
        )
        or 0
    )

    kpis: dict[str, Any] = {
        "total_users": total_users,
        "active_users": active_users,
        "disabled_users": disabled_users,
        "total_works": total_works,
        "visible_works": visible_works,
        "removed_works": removed_works,
        "total_comments": total_comments,
        "total_ratings": total_ratings,
        "avg_rating": avg_rating,
        "tag_count": tag_count,
        "tag_group_count": tag_group_count,
        "total_follows": len(follow_edges),
        "mutual_friend_pairs": mutual_friend_pairs,
        "video_stream_count": video_stream_count,
    }

    # Daily trend in Beijing time over the requested window.
    window_utc_start = datetime.combine(start_day, datetime.min.time()) - timedelta(hours=8)
    work_daily: Counter[date] = Counter()
    for created_at in db.session.scalars(
        select(Work.created_at).where(Work.created_at >= window_utc_start)
    ):
        bucket = _beijing_date(created_at)
        if bucket in day_set:
            work_daily[bucket] += 1

    comment_daily: Counter[date] = Counter()
    for created_at in db.session.scalars(
        select(Comment.created_at).where(Comment.created_at >= window_utc_start)
    ):
        bucket = _beijing_date(created_at)
        if bucket in day_set:
            comment_daily[bucket] += 1

    rating_daily: Counter[date] = Counter()
    for created_at in db.session.scalars(
        select(Rating.created_at).where(Rating.created_at >= window_utc_start)
    ):
        bucket = _beijing_date(created_at)
        if bucket in day_set:
            rating_daily[bucket] += 1

    daily_trend = [
        {
            "date": day.strftime("%m-%d"),
            "iso_date": day.isoformat(),
            "works": work_daily[day],
            "comments": comment_daily[day],
            "ratings": rating_daily[day],
        }
        for day in day_list
    ]

    # Top 10 tags on visible works.
    top_tag_rows = db.session.execute(
        select(Tag.name, func.count(WorkTag.work_id).label("cnt"))
        .join(WorkTag, Tag.id == WorkTag.tag_id)
        .join(Work, WorkTag.work_id == Work.id)
        .join(User, Work.user_id == User.id)
        .where(Work.status == "visible", User.status == "active")
        .group_by(Tag.id, Tag.name)
        .order_by(func.count(WorkTag.work_id).desc(), Tag.name.asc())
        .limit(10)
    ).all()
    top_tags = [{"name": str(name), "count": int(cnt)} for name, cnt in top_tag_rows]

    # Rating distribution across 1..5 stars.
    rating_rows = db.session.execute(
        select(Rating.score, func.count(Rating.id)).group_by(Rating.score)
    ).all()
    rating_map = {int(score): int(cnt) for score, cnt in rating_rows}
    rating_distribution = [{"score": score, "count": rating_map.get(score, 0)} for score in range(1, 6)]

    # Media breakdown across visible works.
    visible_work_ids = list(
        db.session.scalars(
            select(Work.id)
            .join(User, Work.user_id == User.id)
            .where(Work.status == "visible", User.status == "active")
        )
    )
    media_kind_by_work: dict[int, str] = {}
    if visible_work_ids:
        for wid, kind in db.session.execute(
            select(Media.work_id, Media.kind)
            .where(Media.work_id.in_(visible_work_ids), Media.active.is_(True))
            .order_by(Media.position.asc())
        ):
            if wid not in media_kind_by_work:
                media_kind_by_work[wid] = str(kind)
    image_works = sum(1 for wid in visible_work_ids if media_kind_by_work.get(wid) == "image")
    video_works = sum(1 for wid in visible_work_ids if media_kind_by_work.get(wid) == "video")
    text_works = max(0, len(visible_work_ids) - image_works - video_works)
    media_breakdown = {"image": image_works, "video": video_works, "text": text_works}

    # Top 8 active ordinary creators by visible work count and average rating.
    creator_works = db.session.execute(
        select(User.id, User.username, func.count(Work.id))
        .join(Work, Work.user_id == User.id)
        .where(User.status == "active", User.role == "user", Work.status == "visible")
        .group_by(User.id, User.username)
        .order_by(func.count(Work.id).desc(), User.username.asc())
        .limit(8)
    ).all()
    creator_ids = [int(uid) for uid, _, _ in creator_works]
    creator_ratings: dict[int, tuple[int, int]] = {}
    if creator_ids:
        for uid, score_sum, score_cnt in db.session.execute(
            select(Work.user_id, func.sum(Rating.score), func.count(Rating.id))
            .join(Rating, Rating.work_id == Work.id)
            .where(Work.user_id.in_(creator_ids), Work.status == "visible")
            .group_by(Work.user_id)
        ):
            creator_ratings[int(uid)] = (int(score_sum or 0), int(score_cnt or 0))
    top_creators = []
    for uid, username, w_count in creator_works:
        r_sum, r_cnt = creator_ratings.get(int(uid), (0, 0))
        top_creators.append(
            {
                "user_id": int(uid),
                "username": str(username),
                "work_count": int(w_count),
                "avg_rating": average(r_sum, r_cnt),
                "rating_count": r_cnt,
            }
        )

    latest_run = db.session.scalar(
        select(AgentRun)
        .where(AgentRun.kind == "weekly_summary")
        .order_by(AgentRun.created_at.desc(), AgentRun.id.desc())
        .limit(1)
    )
    latest_weekly_summary: dict[str, Any] | None = None
    if latest_run is not None:
        latest_weekly_summary = {
            "id": latest_run.id,
            "summary": latest_run.summary,
            "engine": latest_run.engine,
            "created_at": iso(latest_run.created_at),
        }

    return {
        **kpis,
        "days": span,
        "kpis": kpis,
        "daily_trend": daily_trend,
        "top_tags": top_tags,
        "rating_distribution": rating_distribution,
        "media_breakdown": media_breakdown,
        "top_creators": top_creators,
        "latest_weekly_summary": latest_weekly_summary,
        "llm_configured": llm_configured(),
    }


def _build_fallback_summary(stats: dict[str, Any], days: int) -> str:
    trend = stats["daily_trend"]
    recent_works = sum(int(item["works"]) for item in trend)
    recent_comments = sum(int(item["comments"]) for item in trend)
    recent_ratings = sum(int(item["ratings"]) for item in trend)
    top_tag_names = [item["name"] for item in stats["top_tags"][:3]]
    tag_clause = f"热门活动聚焦「{'、'.join(top_tag_names)}」" if top_tag_names else "暂未形成明显热门标签"
    rating_clause = (
        f"全站累计 {stats['total_ratings']} 次评分，均分 {stats['avg_rating']:.1f} 分"
        if stats["avg_rating"] is not None
        else "暂无评分数据"
    )
    media = stats["media_breakdown"]
    media_clause = (
        f"图文/图片 {media['image']} 条、视频 {media['video']} 条、纯文字 {media['text']} 条"
    )
    creator_clause = ""
    if stats["top_creators"]:
        lead = stats["top_creators"][0]
        creator_clause = f"；最活跃创作者为 {lead['username']}（{lead['work_count']} 条可见作品）"
    return (
        f"近 {days} 天校园影集新增作品 {recent_works} 条、评论 {recent_comments} 条、"
        f"评分 {recent_ratings} 次。当前全站共有 {stats['active_users']} 位活跃用户与 "
        f"{stats['visible_works']} 条可见作品（{media_clause}），{rating_clause}。"
        f"{tag_clause}，智能体已归类 {stats['tag_group_count']} 个语义标签组{creator_clause}。"
    )


def _persist_weekly_summary(
    summary_text: str, engine: str, days: int, stats: dict[str, Any]
) -> dict[str, Any]:
    instant = now()
    trace = [
        {
            "step": 1,
            "stage": "collect_metrics",
            "title": "采集校园活跃度指标",
            "detail": f"统计近 {days} 天趋势与全站 {stats['visible_works']} 条可见作品。",
        },
        {
            "step": 2,
            "stage": "generate_summary",
            "title": "生成运营周报小结",
            "engine": engine,
            "detail": f"使用 {engine} 引擎生成校园活动洞察摘要。",
        },
    ]
    run = AgentRun(
        kind="weekly_summary",
        engine=engine,
        summary=summary_text,
        trace_json=json.dumps(trace, ensure_ascii=False),
        created_at=instant,
    )
    db.session.add(run)
    db.session.flush()
    return {
        "id": run.id,
        "summary": run.summary,
        "engine": run.engine,
        "created_at": iso(run.created_at),
    }


def generate_weekly_summary(days: int = 14) -> dict[str, Any]:
    """Generate and persist a Chinese campus activity weekly summary."""
    span = max(1, min(int(days), 90))
    if db.session().in_transaction():
        stats = collect_dashboard_stats(days=span)
    else:
        with transaction():
            stats = collect_dashboard_stats(days=span)

    system_prompt = (
        "你是深圳大学「校园影集」运营分析助手。请根据给定的校园平台数据，"
        "用自然、克制、有数据支撑的中文撰写一段 100—180 字的本周校园活动洞察小结。"
        "不要使用 Markdown 标题或列表符号，直接输出一段通顺文字。"
    )
    snapshot = {
        "days": span,
        "kpis": stats["kpis"],
        "top_tags": stats["top_tags"][:5],
        "media_breakdown": stats["media_breakdown"],
        "top_creators": stats["top_creators"][:3],
        "recent_works": sum(int(item["works"]) for item in stats["daily_trend"]),
        "recent_comments": sum(int(item["comments"]) for item in stats["daily_trend"]),
        "recent_ratings": sum(int(item["ratings"]) for item in stats["daily_trend"]),
    }
    content, _engine = chat_text(
        system_prompt,
        f"请总结以下校园影集统计数据：{json.dumps(snapshot, ensure_ascii=False)}",
    )
    if content is not None:
        summary_text = content.strip()[:800]
        final_engine = "llm"
    else:
        summary_text = _build_fallback_summary(stats, span)
        final_engine = "fallback"

    if db.session().in_transaction():
        return _persist_weekly_summary(summary_text, final_engine, span, stats)
    with transaction(write=True):
        return _persist_weekly_summary(summary_text, final_engine, span, stats)
