"""Lightweight follow and mutual-friend social graph for Campus Album."""
from typing import Any

from flask import Blueprint, request
from sqlalchemy import delete, func, select

from .auth import require_user
from .common import MAX_ID, atomic, empty_body, fail, fields, now, ok, paging
from .intelligence import optional_user
from .models import User, UserFollow, Work, db
from .work import projections

bp = Blueprint("social", __name__, url_prefix="/api")


def _active_student(user_id: int) -> User:
    target = db.session.get(User, user_id) if 1 <= user_id <= MAX_ID else None
    if target is None:
        fail(1004, "用户不存在")
    if target.role != "user":
        fail(1003, "不支持关注管理员账号")
    if target.status != "active":
        fail(1008, "该用户已不可访问")
    return target


def _active_follow_sets(user_id: int) -> tuple[set[int], set[int]]:
    """Return (following_ids, follower_ids) restricted to active student accounts."""
    following_ids = set(
        db.session.scalars(
            select(UserFollow.followee_id)
            .join(User, User.id == UserFollow.followee_id)
            .where(UserFollow.follower_id == user_id, User.role == "user", User.status == "active")
        )
    )
    follower_ids = set(
        db.session.scalars(
            select(UserFollow.follower_id)
            .join(User, User.id == UserFollow.follower_id)
            .where(UserFollow.followee_id == user_id, User.role == "user", User.status == "active")
        )
    )
    return following_ids, follower_ids


def relation_payload(viewer: User | None, target: User) -> dict[str, Any]:
    target_following, target_followers = _active_follow_sets(target.id)
    following = bool(viewer is not None and viewer.id in target_followers)
    followed_by = bool(viewer is not None and viewer.id in target_following)
    is_friend = following and followed_by
    label = "互关好友" if is_friend else "已关注" if following else "回关成为好友" if followed_by else "未关注"
    return {
        "target_user_id": target.id,
        "target_username": target.username,
        "following": following,
        "followed_by": followed_by,
        "is_friend": is_friend,
        "relation_label": label,
        "follower_count": len(target_followers),
        "following_count": len(target_following),
    }


def social_summary_payload(user: User) -> dict[str, Any]:
    following_ids, follower_ids = _active_follow_sets(user.id)
    friend_ids = following_ids & follower_ids
    related_ids = following_ids | follower_ids
    users_by_id: dict[int, User] = {}
    work_counts: dict[int, int] = {}
    if related_ids:
        users_by_id = {
            u.id: u
            for u in db.session.scalars(
                select(User).where(User.id.in_(related_ids), User.status == "active", User.role == "user")
            )
        }
        work_counts = {
            uid: int(cnt)
            for uid, cnt in db.session.execute(
                select(Work.user_id, func.count(Work.id))
                .where(Work.user_id.in_(related_ids), Work.status == "visible")
                .group_by(Work.user_id)
            )
        }

    def serialize_peer(peer_id: int) -> dict[str, Any]:
        peer = users_by_id[peer_id]
        is_friend = peer_id in friend_ids
        return {
            "id": peer.id,
            "username": peer.username,
            "is_friend": is_friend,
            "relation_label": "互关好友" if is_friend else "已关注",
            "work_count": work_counts.get(peer.id, 0),
        }

    friends = [
        serialize_peer(uid)
        for uid in sorted(friend_ids, key=lambda i: users_by_id[i].username)
        if uid in users_by_id
    ]
    following = [
        serialize_peer(uid)
        for uid in sorted(following_ids, key=lambda i: (i not in friend_ids, users_by_id[i].username))
        if uid in users_by_id
    ]
    return {
        "user_id": user.id,
        "username": user.username,
        "following_count": len(following_ids),
        "follower_count": len(follower_ids),
        "friend_count": len(friend_ids),
        "friends": friends,
        "following": following,
    }


@bp.get("/users/<int:user_id>/relation")
@atomic()
def get_relation(user_id: int) -> Any:
    if request.args:
        fail()
    viewer = optional_user()
    target = _active_student(user_id)
    return ok(relation_payload(viewer, target))


@bp.post("/users/<int:user_id>/follow")
@atomic(write=True)
def follow_user(user_id: int) -> Any:
    if request.args:
        fail()
    empty_body()
    viewer = require_user()
    target = _active_student(user_id)
    if viewer.id == target.id:
        fail(1001, "不能关注自己")
    existing = db.session.scalar(
        select(UserFollow.id).where(
            UserFollow.follower_id == viewer.id,
            UserFollow.followee_id == target.id,
        )
    )
    if existing is None:
        db.session.add(UserFollow(follower_id=viewer.id, followee_id=target.id, created_at=now()))
        db.session.flush()
    return ok(relation_payload(viewer, target))


@bp.delete("/users/<int:user_id>/follow")
@atomic(write=True)
def unfollow_user(user_id: int) -> Any:
    if request.args:
        fail()
    empty_body()
    viewer = require_user()
    target = _active_student(user_id)
    db.session.execute(
        delete(UserFollow).where(
            UserFollow.follower_id == viewer.id,
            UserFollow.followee_id == target.id,
        )
    )
    db.session.flush()
    return ok(relation_payload(viewer, target))


@bp.get("/social/summary")
@atomic()
def get_social_summary() -> Any:
    if request.args:
        fail()
    viewer = require_user()
    return ok(social_summary_payload(viewer))


@bp.get("/social/feed")
@atomic()
def get_social_feed() -> Any:
    values = fields(request.args, {"scope", "page", "page_size"})
    scope = values.get("scope", "all") or "all"
    if scope not in ("all", "friends"):
        fail(1001, "scope 仅支持 all 或 friends")
    page, page_size = paging(values)
    viewer = optional_user()
    if viewer is None:
        return ok(
            {
                "mode": "guest",
                "scope": scope,
                "summary": None,
                "list": [],
                "total": 0,
                "page": page,
                "page_size": page_size,
            }
        )
    summary = social_summary_payload(viewer)
    following_ids, follower_ids = _active_follow_sets(viewer.id)
    friend_ids = following_ids & follower_ids
    target_ids = friend_ids if scope == "friends" else following_ids
    if not target_ids:
        return ok(
            {
                "mode": "following",
                "scope": scope,
                "summary": summary,
                "list": [],
                "total": 0,
                "page": page,
                "page_size": page_size,
            }
        )
    base = (
        select(Work)
        .join(User, Work.user_id == User.id)
        .where(Work.status == "visible", User.status == "active", Work.user_id.in_(target_ids))
    )
    total = int(db.session.scalar(select(func.count()).select_from(base.subquery())) or 0)
    works = list(
        db.session.scalars(
            base.order_by(Work.created_at.desc(), Work.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    )
    cards = projections(works)
    for card in cards:
        author_id = int(card["user"]["id"])
        is_friend = author_id in friend_ids
        card["author_relation"] = "friend" if is_friend else "following"
        card["relation_label"] = "互关好友" if is_friend else "已关注"
    return ok(
        {
            "mode": "following",
            "scope": scope,
            "summary": summary,
            "list": cards,
            "total": total,
            "page": page,
            "page_size": page_size,
        }
    )
