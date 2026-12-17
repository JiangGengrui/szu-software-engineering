"""Idempotent fictional data. Existing accounts, passwords and edited works are untouched."""
import shutil
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import click
from flask import current_app
from flask.cli import with_appcontext
from sqlalchemy import select

from . import intelligence
from .auth import hash_password, validate_password
from .common import BusinessError, fail, now, today, transaction
from .media import controlled_path
from .models import Comment, Media, Rating, User, UserFollow, Work, db
from .work import replace_tags

DEMO_ASSETS_DIR = Path(__file__).resolve().parent / "demo_assets"


def init_demo() -> None:
    with transaction(write=True):
        admins = list(db.session.scalars(select(User).where(User.role == "admin")))
        if len(admins) > 1:
            fail(1005, "已有多个管理员，初始化不会修改现有账号")
        students: list[User] = []
        for name, role, status in (("admin", "admin", "active"), ("student_a", "user", "active"),
                                   ("student_b", "user", "active"), ("student_c", "user", "disabled")):
            if role == "admin" and admins:
                continue
            user = db.session.scalar(select(User).where(User.username == name))
            if user is None:
                key = "SEED_ADMIN_PASSWORD" if role == "admin" else "SEED_USER_PASSWORD"
                password = current_app.config.get(key)
                if not isinstance(password, str):
                    fail(1001, f"请通过{key}配置初始化密码")
                validate_password(password)
                user = User(username=name, password_hash=hash_password(password), role=role,
                            status=status, created_at=now())
                db.session.add(user)
                db.session.flush()
            elif user.role != role:
                fail(1005, "种子用户名已被不同角色占用，初始化不会覆盖")
            if role == "user":
                students.append(user)
        titles = ["秋日校运会", "图书馆的午后", "社团招新记录", "校园志愿活动", "演示：已移除的活动"]
        for index, title in enumerate(titles):
            key = f"demo-work-{index + 1}"
            if db.session.scalar(select(Work.id).where(Work.seed_key == key)) is not None:
                continue
            author = students[2] if index == 4 else students[index % 2]
            work = Work(user_id=author.id, seed_key=key, title=title,
                        content=f"{title}。这是校园影集的虚构演示作品，用于体验发布、检索与互动。",
                        activity_date=today(), status="visible" if author.status == "active" else "removed",
                        created_at=now(), updated_at=now())
            db.session.add(work)
            db.session.flush()
            replace_tags(work, ["演示", "校运会"] if index == 0 else ["演示"])


@click.command("init-demo")
@with_appcontext
def init_demo_command() -> None:
    try:
        init_demo()
    except BusinessError as error:
        raise click.ClickException(error.message) from None
    click.echo("演示数据初始化完成；已有账号、密码和作品保持不变。")


def _attach_demo_media(
    work: Work,
    asset_name: str,
    kind: str,
    cover_asset: str | None = None,
) -> bool:
    """Attach a bundled campus demo photo/video to a seeded work if it has no active media yet."""
    existing_media = db.session.scalar(
        select(Media.id).where(Media.work_id == work.id, Media.active.is_(True))
    )
    if existing_media is not None:
        return False
    source = DEMO_ASSETS_DIR / asset_name
    if not source.is_file():
        return False
    ext = ".mp4" if kind == "video" else ".jpg"
    mime = "video/mp4" if kind == "video" else "image/jpeg"
    file_key = uuid.uuid4().hex + ext
    dest = controlled_path(file_key)
    shutil.copyfile(source, dest)
    size_bytes = dest.stat().st_size
    db.session.add(
        Media(
            work_id=work.id,
            kind=kind,
            file_key=file_key,
            mime=mime,
            size_bytes=size_bytes,
            position=0,
            active=True,
            created_at=work.created_at,
        )
    )
    if cover_asset and not work.cover_key:
        cover_source = DEMO_ASSETS_DIR / cover_asset
        if cover_source.is_file():
            cover_key = uuid.uuid4().hex + ".jpg"
            cover_dest = controlled_path(cover_key)
            shutil.copyfile(cover_source, cover_dest)
            work.cover_key = cover_key
            work.cover_mime = "image/jpeg"
            work.cover_size = cover_dest.stat().st_size
    return True


def init_intelligence_demo() -> dict[str, Any]:
    """Idempotently seed rich campus works, media, follows, interactions, and semantic tag clusters."""
    init_demo()
    users_created = 0
    works_created = 0
    media_attached = 0
    follows_created = 0
    comments_created = 0
    ratings_created = 0

    with transaction(write=True):
        base_now = now()
        base_today = today()
        users_by_name: dict[str, User] = {}
        for name in ("student_a", "student_b", "student_d", "student_e"):
            user = db.session.scalar(select(User).where(User.username == name))
            if user is None:
                password = current_app.config.get("SEED_USER_PASSWORD")
                if not isinstance(password, str):
                    fail(1001, "请通过SEED_USER_PASSWORD配置初始化密码")
                validate_password(password)
                user = User(
                    username=name,
                    password_hash=hash_password(password),
                    role="user",
                    status="active",
                    created_at=base_now - timedelta(days=6),
                )
                db.session.add(user)
                db.session.flush()
                users_created += 1
            elif user.role != "user":
                fail(1005, "种子用户名已被不同角色占用，初始化不会覆盖")
            users_by_name[name] = user

        work_specs: tuple[tuple[str, str, str, str, list[str], int], ...] = (
            (
                "intel-work-1",
                "student_a",
                "百米冲刺与秋日校运会",
                "南区田径场上的发令枪声响起，各院选手全力奔跑，看台上的加油呐喊响彻整个校园。",
                ["校运会", "田径"],
                5,
            ),
            (
                "intel-work-2",
                "student_d",
                "4×100米接力赛高燃瞬间",
                "院系运动会接力赛最后一棒反超冲线，队友们在终点紧紧相拥，记录下燃情瞬间。",
                ["运动会", "接力"],
                4,
            ),
            (
                "intel-work-3",
                "student_d",
                "傍晚校园跑打卡五公里",
                "晚风吹过塑胶操场，和室友一起完成五公里校园跑打卡，步频轻快心情舒畅。",
                ["校园跑", "操场"],
                2,
            ),
            (
                "intel-work-4",
                "student_b",
                "荔园湖畔的橘色晚霞",
                "雨后放晴的傍晚，橘粉色晚霞铺满教学楼上空，倒映在平静的湖面上格外温柔。",
                ["晚霞", "校园风光"],
                3,
            ),
            (
                "intel-work-5",
                "student_e",
                "南馆落地窗外的静谧光影",
                "午后阳光斜照在图书馆书架与自习桌之间，窗外绿荫摇曳，是最安心的校园角落。",
                ["图书馆", "校园风光"],
                2,
            ),
            (
                "intel-work-6",
                "student_e",
                "百团大战招新与校园志愿服务",
                "操场一侧热闹非凡，摄影社、公益志愿队齐聚招新，新生们踊跃报名体验校园文化。",
                ["社团招新", "志愿服务"],
                1,
            ),
            (
                "intel-work-7",
                "student_d",
                "校运会热身校园跑合集",
                "备战校运会长跑项目，连续一周在操场进行耐力校园跑训练，感受运动带来的活力。",
                ["校运会", "校园跑"],
                1,
            ),
            (
                "intel-work-8",
                "student_b",
                "图书馆顶楼邂逅绝美晚霞",
                "走出图书馆自习室抬头就是漫天霞光，快门定格下属于深大人的黄昏记忆。",
                ["晚霞", "图书馆"],
                0,
            ),
        )

        works_by_key: dict[str, Work] = {}
        for seed_key, author_name, title, content, tags, days_ago in work_specs:
            existing = db.session.scalar(select(Work).where(Work.seed_key == seed_key))
            if existing is None:
                stamp = base_now - timedelta(days=days_ago)
                item = Work(
                    user_id=users_by_name[author_name].id,
                    seed_key=seed_key,
                    title=title,
                    content=content,
                    activity_date=base_today - timedelta(days=days_ago),
                    status="visible",
                    created_at=stamp,
                    updated_at=stamp,
                )
                db.session.add(item)
                db.session.flush()
                replace_tags(item, tags)
                works_by_key[seed_key] = item
                works_created += 1
            else:
                works_by_key[seed_key] = existing

        media_specs: dict[str, tuple[str, str, str | None]] = {
            "demo-work-1": ("campus_sprint.jpg", "image", None),
            "demo-work-2": ("campus_library.jpg", "image", None),
            "demo-work-3": ("campus_club_fair.jpg", "image", None),
            "demo-work-4": ("campus_rooftop_dusk.jpg", "image", None),
            "intel-work-1": ("campus_sprint.jpg", "image", None),
            "intel-work-2": ("campus_relay.jpg", "image", None),
            "intel-work-3": ("campus_jog.jpg", "image", None),
            "intel-work-4": ("campus_lake_sunset.jpg", "image", None),
            "intel-work-5": ("campus_library.jpg", "image", None),
            "intel-work-6": ("campus_club_fair.jpg", "image", None),
            "intel-work-7": ("campus_run_video.mp4", "video", "campus_jog.jpg"),
            "intel-work-8": ("campus_rooftop_dusk.jpg", "image", None),
        }
        for seed_key, (asset_name, kind, cover_asset) in media_specs.items():
            target_work = works_by_key.get(seed_key) or db.session.scalar(
                select(Work).where(Work.seed_key == seed_key)
            )
            if (
                target_work is not None
                and target_work.status == "visible"
                and _attach_demo_media(target_work, asset_name, kind, cover_asset)
            ):
                media_attached += 1

        follow_specs: tuple[tuple[str, str], ...] = (
            ("student_d", "student_b"),
            ("student_b", "student_d"),
            ("student_d", "student_a"),
            ("student_a", "student_d"),
            ("student_d", "student_e"),
            ("student_a", "student_b"),
            ("student_b", "student_a"),
            ("student_e", "student_b"),
        )
        for follower_name, followee_name in follow_specs:
            follower = users_by_name[follower_name]
            followee = users_by_name[followee_name]
            exists_follow = db.session.scalar(
                select(UserFollow.id).where(
                    UserFollow.follower_id == follower.id,
                    UserFollow.followee_id == followee.id,
                )
            )
            if exists_follow is None:
                db.session.add(
                    UserFollow(
                        follower_id=follower.id,
                        followee_id=followee.id,
                        created_at=base_now - timedelta(days=2),
                    )
                )
                follows_created += 1

        comment_specs: tuple[tuple[str, str, str, int], ...] = (
            ("intel-work-1", "student_d", "百米冲刺太燃了，现场氛围拉满！", 4),
            ("intel-work-2", "student_e", "接力最后一棒逆转看得热血沸腾！", 3),
            ("intel-work-3", "student_b", "傍晚在操场慢跑吹风真的很解压。", 2),
            ("intel-work-4", "student_e", "湖面倒影和晚霞配色绝了，求原图！", 2),
            ("intel-work-5", "student_b", "图书馆下午的光影一直都很治愈。", 1),
            ("intel-work-6", "student_a", "去年也参加了志愿队，大家都很热情！", 1),
            ("intel-work-8", "student_e", "每次从图书馆出来看晚霞都觉得很幸福。", 0),
        )
        for work_key, author_name, body, days_ago in comment_specs:
            target = works_by_key[work_key]
            actor = users_by_name[author_name]
            exists = db.session.scalar(
                select(Comment.id).where(
                    Comment.work_id == target.id,
                    Comment.user_id == actor.id,
                    Comment.content == body,
                )
            )
            if exists is None:
                db.session.add(
                    Comment(
                        work_id=target.id,
                        user_id=actor.id,
                        content=body,
                        created_at=base_now - timedelta(days=days_ago),
                    )
                )
                comments_created += 1

        rating_specs: tuple[tuple[str, str, int, int], ...] = (
            ("intel-work-1", "student_d", 5, 4),
            ("intel-work-1", "student_e", 4, 3),
            ("intel-work-2", "student_b", 5, 3),
            ("intel-work-3", "student_e", 5, 2),
            ("intel-work-4", "student_e", 5, 2),
            ("intel-work-4", "student_d", 4, 1),
            ("intel-work-5", "student_b", 5, 1),
            ("intel-work-6", "student_a", 4, 1),
            ("intel-work-7", "student_b", 4, 0),
            ("intel-work-8", "student_d", 5, 0),
        )
        for work_key, rater_name, score, days_ago in rating_specs:
            target = works_by_key[work_key]
            actor = users_by_name[rater_name]
            if target.user_id == actor.id:
                continue
            existing_rating = db.session.scalar(
                select(Rating.id).where(
                    Rating.work_id == target.id,
                    Rating.user_id == actor.id,
                )
            )
            if existing_rating is None:
                stamp = base_now - timedelta(days=days_ago)
                db.session.add(
                    Rating(
                        work_id=target.id,
                        user_id=actor.id,
                        score=score,
                        created_at=stamp,
                        updated_at=stamp,
                    )
                )
                ratings_created += 1

    agent_result = intelligence.run_tag_semantic_agent()
    return {
        "users_created": users_created,
        "works_created": works_created,
        "media_attached": media_attached,
        "follows_created": follows_created,
        "comments_created": comments_created,
        "ratings_created": ratings_created,
        "tag_groups": len(agent_result["tag_groups"]),
        "profiles_updated": agent_result["profiles_updated"],
        "engine": agent_result["engine"],
    }


@click.command("init-intelligence-demo")
@with_appcontext
def init_intelligence_demo_command() -> None:
    try:
        result = init_intelligence_demo()
    except BusinessError as error:
        raise click.ClickException(error.message) from None
    click.echo(
        f"智能演示数据初始化完成：新增用户 {result['users_created']}、"
        f"作品 {result['works_created']}、配图/视频 {result['media_attached']}、"
        f"关注关系 {result['follows_created']}、评论 {result['comments_created']}、"
        f"评分 {result['ratings_created']}；语义标签组 {result['tag_groups']} 个，"
        f"更新画像 {result['profiles_updated']} 份（引擎：{result['engine']}）。"
    )
