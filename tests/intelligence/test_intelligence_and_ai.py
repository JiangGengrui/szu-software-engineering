"""校园影集智能推荐、AI 助手、DFA 敏感词过滤与后台数据大屏综合测试。"""
from __future__ import annotations

import json
import re
from datetime import date, timedelta
from typing import Any
from urllib.error import HTTPError, URLError

import pytest
from album import intelligence, llm, sensitive
from album.models import (
    AgentRun,
    Comment,
    Rating,
    SensitiveWord,
    TagGroup,
    TagGroupMember,
    User,
    UserProfile,
    Work,
    db,
)
from flask import Flask
from flask.testing import FlaskClient
from sqlalchemy import func, select

from intelligence.conftest import (
    Clock,
    FakeHTTPResponse,
    login_admin,
    login_user,
    openai_chat_payload,
    upload_png,
)


def _seed_campus_corpus(
    make_user: Any,
    make_work: Any,
    make_interaction: Any,
    clock: Clock,
) -> dict[str, int]:
    """构造覆盖体育语义簇（校运会/运动会/校园跑）与风光簇（图书馆/晚霞）的测试语料。"""
    today_bj = (clock() + timedelta(hours=8)).date()
    u_runner = make_user("student_runner")
    u_peer = make_user("student_peer")
    u_photo = make_user("student_photo")

    w_meet = make_work(
        u_runner,
        "校运会百米冲刺",
        "南区操场田径接力太燃了",
        tags=["校运会", "晚霞"],
        activity_date=today_bj - timedelta(days=1),
        media_kind="image",
    )
    w_run = make_work(
        u_peer,
        "清晨校园跑打卡",
        "沿着环校跑道完成五公里校园跑",
        tags=["校园跑"],
        activity_date=today_bj - timedelta(days=2),
        media_kind="image",
    )
    w_sport_day = make_work(
        u_photo,
        "秋季运动会开幕式",
        "方阵进场和短跑瞬间定格",
        tags=["运动会", "校运会"],
        activity_date=today_bj - timedelta(days=3),
        media_kind="image",
    )
    w_lib = make_work(
        u_photo,
        "图书馆与南区晚霞",
        "自习结束走出图书馆正好遇见橘色晚霞",
        tags=["图书馆", "晚霞"],
        activity_date=today_bj - timedelta(days=1),
        media_kind="image",
    )
    w_old_video = make_work(
        u_peer,
        "旧日运动会录像",
        "两个月前的运动会片段",
        tags=["运动会"],
        activity_date=today_bj - timedelta(days=60),
        media_kind="video",
    )
    w_removed = make_work(
        u_peer,
        "已下架校园跑作品",
        "这条校园跑记录已被管理员移除",
        tags=["校园跑"],
        activity_date=today_bj,
        status="removed",
        media_kind="image",
    )

    make_interaction(w_sport_day, u_runner, score=5, comment="运动会抓拍太棒了")
    make_interaction(w_lib, u_peer, score=4, comment="晚霞配色很温暖")
    make_interaction(w_meet, u_photo, score=5, comment="冲刺氛围感拉满")
    make_interaction(w_removed, u_runner, score=5, comment="不应计入特征")

    return {
        "u_runner": u_runner,
        "u_peer": u_peer,
        "u_photo": u_photo,
        "w_meet": w_meet,
        "w_run": w_run,
        "w_sport_day": w_sport_day,
        "w_lib": w_lib,
        "w_old_video": w_old_video,
        "w_removed": w_removed,
    }


def _find_group_containing(groups: list[dict[str, Any]], tag: str) -> dict[str, Any] | None:
    for group in groups:
        tags = group.get("tags") or []
        if tag in tags:
            return group
    return None


# --- 1. Pattern Mining & User Feature Selection ------------------------------


def test_pattern_mining_extracts_frequent_tagsets_rules_and_user_vectors(
    app: Flask,
    make_user: Any,
    make_work: Any,
    make_interaction: Any,
    clock: Clock,
) -> None:
    ids = _seed_campus_corpus(make_user, make_work, make_interaction, clock)

    with app.app_context():
        mined = intelligence.mine_tag_patterns()

    assert isinstance(mined, dict)
    patterns = mined.get("patterns", [])
    rules = mined.get("association_rules", [])
    user_vectors = mined.get("user_vectors", {})

    assert patterns, "模式挖掘应至少提取出频繁标签模式"
    first_pattern = patterns[0]
    assert "support" in first_pattern
    assert "tags" in first_pattern

    # 图书馆+晚霞、运动会+校运会均存在共现，应生成带 support/confidence/lift 的关联规则
    assert rules, "共现标签应挖掘出关联规则"
    for rule in rules:
        assert 0.0 < float(rule["support"]) <= 1.0
        assert 0.0 < float(rule["confidence"]) <= 1.0
        assert float(rule["lift"]) > 0.0

    # 用户特征向量按发布(3.0)、高评分>=4(2.0+0.5*(s-4))、评论(1.5)加权，且忽略已移除作品
    runner_vec = user_vectors.get(ids["u_runner"]) or user_vectors.get(str(ids["u_runner"]))
    assert runner_vec, "应计算出活跃用户的特征向量"
    if isinstance(runner_vec, list):
        vec_map = {item["tag"]: float(item["weight"]) for item in runner_vec}
        raw_map = {item["tag"]: float(item.get("raw_weight", 0.0)) for item in runner_vec}
        assert raw_map["校运会"] == pytest.approx(7.0)
        assert raw_map["运动会"] == pytest.approx(4.0)
        assert raw_map["晚霞"] == pytest.approx(3.0)
    else:
        vec_map = {str(k): float(v) for k, v in runner_vec.items()}
    assert "校运会" in vec_map
    assert "校园跑" not in vec_map, "已下架作品的互动不应污染用户特征向量"
    assert vec_map["校运会"] > 0.0


# --- 2. Agent Semantic Tag Grouping (Offline Fallback + Mocked LLM) ----------


def test_agent_offline_fallback_merges_sports_tags_and_persists_trace(
    app: Flask,
    make_user: Any,
    make_work: Any,
    make_interaction: Any,
    clock: Clock,
) -> None:
    _seed_campus_corpus(make_user, make_work, make_interaction, clock)

    with app.app_context():
        result = intelligence.run_tag_semantic_agent()

        groups = list(db.session.scalars(select(TagGroup)))
        members = list(db.session.scalars(select(TagGroupMember)))
        profiles = list(db.session.scalars(select(UserProfile)))
        runs = list(db.session.scalars(select(AgentRun).where(AgentRun.kind == "pattern_and_tag_agent")))

        assert groups, "离线降级应持久化 TagGroup"
        assert members, "离线降级应持久化 TagGroupMember"
        assert len(profiles) == 3, "应为 3 位活跃普通用户生成 UserProfile"
        assert len(runs) == 1

        latest_run = runs[-1]
        assert latest_run.engine == "fallback"
        trace = json.loads(latest_run.trace_json)
        assert isinstance(trace, list) and len(trace) == 4, f"应记录 4 步 Agent 轨迹，实际: {trace}"

        tag_groups_payload = result.get("tag_groups") or intelligence.get_latest_agent_overview()["tag_groups"]
        sports_group = _find_group_containing(tag_groups_payload, "校运会")
        assert sports_group is not None
        assert {"校运会", "运动会", "校园跑"} <= set(sports_group["tags"]), (
            f"离线语义聚类应将校运会/运动会/校园跑合并至同一标签组，实际: {tag_groups_payload}"
        )


def test_agent_mocked_llm_engine_and_error_fallback(
    app: Flask,
    monkeypatch: pytest.MonkeyPatch,
    make_user: Any,
    make_work: Any,
    make_interaction: Any,
    clock: Clock,
) -> None:
    _seed_campus_corpus(make_user, make_work, make_interaction, clock)
    app.config["LLM_API_KEY"] = "test-key"

    llm_groups_json = json.dumps(
        {
            "groups": [
                {
                    "name": "活力体育季",
                    "description": "汇聚校运会、运动会与校园跑的运动标签簇",
                    "tags": ["校运会", "运动会", "校园跑"],
                },
                {
                    "name": "光影校园",
                    "description": "图书馆与晚霞摄影记录",
                    "tags": ["图书馆", "晚霞"],
                },
            ]
        },
        ensure_ascii=False,
    )
    called_urls: list[str] = []

    def fake_urlopen(req: Any, timeout: float | None = None) -> FakeHTTPResponse:
        called_urls.append(getattr(req, "full_url", str(req)))
        return FakeHTTPResponse(openai_chat_payload(f"```json\n{llm_groups_json}\n```"))

    monkeypatch.setattr(llm.urllib.request, "urlopen", fake_urlopen)

    with app.app_context():
        llm_res = intelligence.run_tag_semantic_agent()
        latest_run = db.session.scalar(
            select(AgentRun)
            .where(AgentRun.kind == "pattern_and_tag_agent")
            .order_by(AgentRun.id.desc())
        )
        assert latest_run is not None
        assert latest_run.engine == "llm"
        assert called_urls, "配置 LLM_API_KEY 后应发起 OpenAI 兼容接口调用"
        group_names = {g.name for g in db.session.scalars(select(TagGroup))}
        assert "活力体育季" in group_names
        assert llm_res is not None

    # 超时降级：不抛出异常，自动回退 fallback
    def timeout_urlopen(req: Any, timeout: float | None = None) -> FakeHTTPResponse:
        raise URLError("timed out")

    monkeypatch.setattr(llm.urllib.request, "urlopen", timeout_urlopen)
    with app.app_context():
        intelligence.run_tag_semantic_agent()
        run_after_timeout = db.session.scalar(
            select(AgentRun)
            .where(AgentRun.kind == "pattern_and_tag_agent")
            .order_by(AgentRun.id.desc())
        )
        assert run_after_timeout is not None
        assert run_after_timeout.engine == "fallback"

    # 非法 JSON 响应降级：不崩溃，自动回退 fallback
    def bad_json_urlopen(req: Any, timeout: float | None = None) -> FakeHTTPResponse:
        return FakeHTTPResponse(openai_chat_payload("not a valid json at all"))

    monkeypatch.setattr(llm.urllib.request, "urlopen", bad_json_urlopen)
    with app.app_context():
        intelligence.run_tag_semantic_agent()
        run_after_bad = db.session.scalar(
            select(AgentRun)
            .where(AgentRun.kind == "pattern_and_tag_agent")
            .order_by(AgentRun.id.desc())
        )
        assert run_after_bad is not None
        assert run_after_bad.engine == "fallback"


# --- 3. Personalized Smart Push & Intelligence APIs --------------------------


def test_personalized_feed_semantic_cross_tag_push_and_guards(
    app: Flask,
    client: FlaskClient,
    make_user: Any,
    make_work: Any,
    make_interaction: Any,
    clock: Clock,
) -> None:
    today_bj = (clock() + timedelta(hours=8)).date()
    u_runner = make_user("runner_only")
    u_peer = make_user("peer_author")

    # runner_only 仅发布过「校运会」作品
    w_own = make_work(
        u_runner,
        "我的校运会短跑",
        "参加百米接力预赛",
        tags=["校运会"],
        activity_date=today_bj,
        media_kind="image",
    )
    # peer_author 发布了仅含「校园跑」标签的作品（与校运会无字面重叠，靠语义标签组召回！）
    w_cross = make_work(
        u_peer,
        "清晨操场校园跑",
        "五公里慢跑打卡",
        tags=["校园跑"],
        activity_date=today_bj,
        media_kind="image",
    )
    # 同时存在「运动会」与「图书馆」与「已移除」作品
    make_work(u_peer, "秋季运动会剪影", "运动会看台加油", tags=["运动会"], activity_date=today_bj)
    make_work(u_peer, "图书馆阅读笔记", "安静的下午", tags=["图书馆"], activity_date=today_bj)
    w_removed = make_work(
        u_peer,
        "已移除校园跑",
        "不应推送已下架作品",
        tags=["校园跑"],
        activity_date=today_bj,
        status="removed",
    )
    make_interaction(w_own, u_peer, score=5, comment="跑得真快")

    headers = login_user(client, "runner_only")

    # 1) 刷新画像与获取标签组
    refresh_resp = client.post("/api/intelligence/profile/refresh", headers=headers)
    assert refresh_resp.status_code == 200, refresh_resp.get_data(as_text=True)
    refresh_data = refresh_resp.get_json()["data"]
    assert "profile" in refresh_data
    assert refresh_data["profile"]["persona_label"]

    profile_resp = client.get("/api/intelligence/profile", headers=headers)
    assert profile_resp.status_code == 200
    assert profile_resp.get_json()["data"]["persona_label"]

    groups_resp = client.get("/api/intelligence/tag-groups")
    assert groups_resp.status_code == 200
    groups_data = groups_resp.get_json()["data"]
    assert groups_data["tag_groups"]

    # 2) 个性化推送：跨标签语义扩展召回「校园跑」，且排除自己作品与已下架作品
    feed_resp = client.get("/api/intelligence/feed", headers=headers)
    assert feed_resp.status_code == 200, feed_resp.get_data(as_text=True)
    feed = feed_resp.get_json()["data"]
    assert feed["mode"] == "personalized"
    pushed_ids = [item["id"] for item in feed["list"]]
    assert w_own not in pushed_ids, "个性化推荐不应推送用户自己的作品"
    assert w_removed not in pushed_ids, "个性化推荐绝不能推送已移除作品"
    assert w_cross in pushed_ids, f"应通过语义标签组推送「校园跑」作品，实际列表: {pushed_ids}"

    cross_item = next(item for item in feed["list"] if item["id"] == w_cross)
    assert cross_item["semantic_expanded"] is True
    assert cross_item["matched_group"]
    assert cross_item["matched_group"] in cross_item["push_reason"]
    assert "校园跑" in cross_item["push_reason"] or "校运会" in cross_item["push_reason"]

    # 3) 游客访问（无 Authorization 头）
    guest_resp = client.get("/api/intelligence/feed")
    assert guest_resp.status_code == 200
    guest_data = guest_resp.get_json()["data"]
    assert guest_data["mode"] == "guest"
    assert w_removed not in [item["id"] for item in guest_data["list"]]

    # 4) 显式携带非法 Bearer 令牌必须返回 401/1002
    bad_resp = client.get("/api/intelligence/feed", headers={"Authorization": "Bearer invalid.token.value"})
    assert bad_resp.status_code == 401
    assert bad_resp.get_json()["code"] == 1002


# --- 4. AI Caption (POST /api/ai/caption) ------------------------------------


def test_ai_caption_auth_fallback_staged_image_and_path_traversal(
    app: Flask,
    client: FlaskClient,
    monkeypatch: pytest.MonkeyPatch,
    make_user: Any,
) -> None:
    make_user("caption_user")

    # 未登录拦截
    unauth = client.post("/api/ai/caption", json={"hint": "校园晚霞"})
    assert unauth.status_code == 401
    assert unauth.get_json()["code"] == 1002

    headers = login_user(client, "caption_user")

    # 离线降级配文（文本提示 + 活动日期）
    fb_resp = client.post(
        "/api/ai/caption",
        headers=headers,
        json={"hint": "南区操场夕阳晚霞与校运会", "activity_date": "2026-12-10"},
    )
    assert fb_resp.status_code == 200, fb_resp.get_data(as_text=True)
    fb_data = fb_resp.get_json()["data"]
    assert fb_data["engine"] == "fallback"
    assert 1 <= len(fb_data["title"]) <= 50
    assert len(fb_data["content"]) > 0
    assert isinstance(fb_data["tags"], list) and 1 <= len(fb_data["tags"]) <= 5

    # 路径穿越防护：伪造 media_keys 不得读取敏感文件，必须拒绝或安全返回 400
    for evil_key in ("../secret.key", "../../etc/passwd", "/etc/passwd", "u1-../../album.sqlite3"):
        traversal_resp = client.post(
            "/api/ai/caption",
            headers=headers,
            json={"media_keys": [evil_key], "hint": "测试"},
        )
        assert traversal_resp.status_code == 400, (
            f"恶意 media_key={evil_key!r} 应被拒绝(400)，实际: {traversal_resp.status_code} {traversal_resp.get_data(as_text=True)}"
        )

    # 上传合法 PNG -> 离线降级 & Mock 多模态 LLM 均应支持
    staged_key = upload_png(client, headers, "sunset.png")
    img_fb = client.post(
        "/api/ai/caption",
        headers=headers,
        json={"media_keys": [staged_key], "hint": "操场晚霞"},
    )
    assert img_fb.status_code == 200, img_fb.get_data(as_text=True)
    assert img_fb.get_json()["data"]["engine"] == "fallback"

    # Mock 多模态视觉 LLM 调用，确认向模型传入了 base64 image_url
    captured_bodies: list[dict[str, Any]] = []

    def fake_vision_urlopen(req: Any, timeout: float | None = None) -> FakeHTTPResponse:
        captured_bodies.append(json.loads(req.data.decode("utf-8")))
        caption_json = json.dumps(
            {
                "title": "橘色操场与奔跑身影",
                "content": "傍晚六点的跑道被晚霞染成琥珀色，快门定格下最鲜活的校园青春。",
                "tags": ["晚霞", "校园跑", "校园风光"],
            },
            ensure_ascii=False,
        )
        return FakeHTTPResponse(openai_chat_payload(caption_json))

    app.config["LLM_API_KEY"] = "test-vision-key"
    monkeypatch.setattr(llm.urllib.request, "urlopen", fake_vision_urlopen)

    vision_resp = client.post(
        "/api/ai/caption",
        headers=headers,
        json={"media_keys": [staged_key], "hint": "操场晚霞", "activity_date": "2026-12-12"},
    )
    assert vision_resp.status_code == 200, vision_resp.get_data(as_text=True)
    vision_data = vision_resp.get_json()["data"]
    assert vision_data["engine"] == "llm"
    assert vision_data["title"] == "橘色操场与奔跑身影"
    assert "晚霞" in vision_data["tags"]
    assert captured_bodies, "启用 LLM_API_KEY 时应调用视觉模型接口"
    serialized_req = json.dumps(captured_bodies[0], ensure_ascii=False)
    assert "data:image/png;base64," in serialized_req, (
        "传入已暂存 PNG media_key 时应将其编码为 data:image/png;base64,... 发送给视觉大模型"
    )

    # 模拟纯文本模型（如 deepseek-chat）：首次含 image_url 返回 400，随后自动降级纯文本 LLM 仍返回 engine=="llm"
    retry_calls: list[dict[str, Any]] = []

    def fake_text_only_model(req: Any, timeout: float | None = None) -> FakeHTTPResponse:
        body = json.loads(req.data.decode("utf-8"))
        retry_calls.append(body)
        if "image_url" in json.dumps(body, ensure_ascii=False):
            raise HTTPError(req.full_url, 400, "vision not supported", hdrs=None, fp=None)  # type: ignore[arg-type]
        caption_json = json.dumps(
            {
                "title": "南区跑道的橘色黄昏",
                "content": "微风拂过塑胶跑道，夕阳把每一次奔跑都镀上了温柔金边。",
                "tags": ["校园跑", "晚霞"],
            },
            ensure_ascii=False,
        )
        return FakeHTTPResponse(openai_chat_payload(caption_json))

    monkeypatch.setattr(llm.urllib.request, "urlopen", fake_text_only_model)
    fallback_llm_resp = client.post(
        "/api/ai/caption",
        headers=headers,
        json={"media_keys": [staged_key], "hint": "操场晚霞", "activity_date": "2026-12-12"},
    )
    assert fallback_llm_resp.status_code == 200, fallback_llm_resp.get_data(as_text=True)
    fallback_llm_data = fallback_llm_resp.get_json()["data"]
    assert fallback_llm_data["engine"] == "llm"
    assert fallback_llm_data["title"] == "南区跑道的橘色黄昏"
    assert len(retry_calls) == 2, "视觉请求 400 后应自动回退至纯文本 LLM 调用"


# --- 5. Natural-Language Search (POST /api/ai/search) ------------------------


def test_natural_language_search_parses_date_media_and_expands_tag_groups(
    app: Flask,
    client: FlaskClient,
    make_user: Any,
    make_work: Any,
    make_interaction: Any,
    clock: Clock,
) -> None:
    ids = _seed_campus_corpus(make_user, make_work, make_interaction, clock)

    with app.app_context():
        intelligence.run_tag_semantic_agent()

    resp = client.post("/api/ai/search", json={"query": "最近校运会和校园跑的照片"})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    data = resp.get_json()["data"]
    parsed = data["parsed"]

    assert data["query"] == "最近校运会和校园跑的照片"
    assert parsed["date_from"] is not None, "应解析「最近」为起始日期"
    assert parsed["media_kind"] == "image", "应解析「照片」为 media_kind='image'"
    expanded = set(parsed.get("expanded_tags") or []) | set(parsed.get("tags") or [])
    assert {"校运会", "运动会", "校园跑"} <= expanded, f"应经语义标签组扩展出运动会，实际: {parsed}"

    result_ids = [item["id"] for item in data["list"]]
    assert ids["w_run"] in result_ids
    assert ids["w_sport_day"] in result_ids
    assert ids["w_meet"] in result_ids
    assert ids["w_removed"] not in result_ids, "自然语言搜索绝不能返回已移除作品"
    assert ids["w_old_video"] not in result_ids, "旧日期且为视频的作品不应匹配最近的照片查询"
    assert ids["w_lib"] not in result_ids, "无关标签作品不应混入体育活动检索"

    # 空查询校验
    empty_resp = client.post("/api/ai/search", json={"query": "   "})
    assert empty_resp.status_code == 400
    assert empty_resp.get_json()["code"] == 1001


# --- 6. Memory Albums (GET /api/ai/albums) -----------------------------------


def test_memory_albums_clusters_visible_works_and_excludes_removed(
    app: Flask,
    client: FlaskClient,
    make_user: Any,
    make_work: Any,
    make_interaction: Any,
    clock: Clock,
) -> None:
    ids = _seed_campus_corpus(make_user, make_work, make_interaction, clock)

    with app.app_context():
        intelligence.run_tag_semantic_agent()

    resp = client.get("/api/ai/albums")
    assert resp.status_code == 200, resp.get_data(as_text=True)
    albums = resp.get_json()["data"]["albums"]
    assert albums, "应至少生成一个校园活动回忆册"

    all_work_ids: set[int] = set()
    for album in albums:
        assert album["slug"]
        assert album["name"]
        assert album["work_count"] == len(album["works"])
        assert album["work_count"] >= 1
        assert album["date_range"]
        assert album["summary"]
        assert "cover_url" in album
        for item in album["works"]:
            all_work_ids.add(item["id"])

    assert ids["w_removed"] not in all_work_ids, "回忆册绝不能包含已移除作品"
    assert {ids["w_meet"], ids["w_run"], ids["w_sport_day"], ids["w_lib"]} <= all_work_ids


# --- 7. DFA Sensitive Word Filter & API/Admin Integration --------------------


def test_dfa_sensitive_filter_direct_obfuscated_api_and_admin_crud(
    app: Flask,
    client: FlaskClient,
    make_user: Any,
    make_work: Any,
    clock: Clock,
) -> None:
    make_user("admin", password="Admin1234", role="admin")
    u_id = make_user("dfa_student")
    work_id = make_work(u_id, "正常校园活动", "今天在操场跑步", tags=["校园跑"])

    # 单元测试：直接命中与空格/标点/零宽字符混淆绕过
    with app.app_context():
        assert sensitive.check_text_hits("校园摄影分享，晚霞很美") == []
        direct_hits = sensitive.check_text_hits("严禁赌博与违禁品进入校园")
        assert "赌博" in direct_hits and "违禁品" in direct_hits

        obf_hits = sensitive.check_text_hits("这里有 赌 博 和 违.禁.品 以及 刷\u200b单\u200b诈\u200b骗")
        assert "赌博" in obf_hits
        assert "违禁品" in obf_hits
        assert "刷单诈骗" in obf_hits

        masked, mask_hits = sensitive.mask_text("不要参与赌 博或购买违.禁.品")
        assert "赌博" in mask_hits and "违禁品" in mask_hits
        assert "*" in masked
        assert "赌 博" not in masked and "违.禁.品" not in masked

    # API: POST /api/ai/check-text
    check_dirty = client.post("/api/ai/check-text", json={"text": "测试赌 博和违.禁.品"})
    assert check_dirty.status_code == 200
    dirty_data = check_dirty.get_json()["data"]
    assert dirty_data["clean"] is False
    assert "赌博" in dirty_data["hits"] and "违禁品" in dirty_data["hits"]
    assert "*" in dirty_data["masked"]

    check_clean = client.post("/api/ai/check-text", json={"text": "校运会接力赛加油"})
    assert check_clean.status_code == 200
    assert check_clean.get_json()["data"]["clean"] is True
    assert check_clean.get_json()["data"]["hits"] == []

    # API: POST /api/works 与 POST /api/works/<id>/comments 拦截敏感词 (400/1001)
    headers = login_user(client, "dfa_student")
    bad_work = client.post(
        "/api/works",
        headers=headers,
        data={
            "title": "校内赌 博信息",
            "content": "正常内容",
            "activity_date": date(2026, 12, 12).isoformat(),
            "tags": json.dumps(["演示"]),
        },
        content_type="multipart/form-data",
    )
    assert bad_work.status_code == 400
    assert bad_work.get_json()["code"] == 1001

    bad_work_body = client.post(
        "/api/works",
        headers=headers,
        data={
            "title": "正常标题",
            "content": "出售违.禁.品测试",
            "activity_date": date(2026, 12, 12).isoformat(),
            "tags": json.dumps(["演示"]),
        },
        content_type="multipart/form-data",
    )
    assert bad_work_body.status_code == 400
    assert bad_work_body.get_json()["code"] == 1001

    bad_comment = client.post(
        f"/api/works/{work_id}/comments",
        headers=headers,
        json={"content": "私聊刷.单.诈.骗"},
    )
    assert bad_comment.status_code == 400
    assert bad_comment.get_json()["code"] == 1001

    # Admin CRUD: /admin/sensitive/add 与 /admin/sensitive/<id>/delete
    csrf = login_admin(client)
    no_csrf_add = client.post("/admin/sensitive/add", data={"word": "校园灰产", "category": "custom"})
    assert no_csrf_add.status_code == 403

    add_resp = client.post(
        "/admin/sensitive/add",
        data={"word": "校园灰产", "category": "spam", "csrf_token": csrf},
    )
    assert add_resp.status_code == 303

    # 新增自定义词立即在 check-text 与发布拦截生效
    custom_check = client.post("/api/ai/check-text", json={"text": "远离校 园 灰 产"})
    assert custom_check.status_code == 200
    assert custom_check.get_json()["data"]["clean"] is False
    assert "校园灰产" in custom_check.get_json()["data"]["hits"]

    with app.app_context():
        sw = db.session.scalar(select(SensitiveWord).where(SensitiveWord.word == "校园灰产"))
        assert sw is not None
        sw_id = sw.id

    no_csrf_del = client.post(f"/admin/sensitive/{sw_id}/delete")
    assert no_csrf_del.status_code == 403

    del_resp = client.post(
        f"/admin/sensitive/{sw_id}/delete",
        data={"csrf_token": csrf},
    )
    assert del_resp.status_code == 303

    after_del = client.post("/api/ai/check-text", json={"text": "校园灰产"})
    assert after_del.status_code == 200
    assert after_del.get_json()["data"]["clean"] is True


# --- 8. Admin Analytics & Intelligence Web Pages + Strict CSP ----------------


def _assert_strict_csp_and_no_inline(html: str, csp: str) -> None:
    assert "default-src 'self'" in csp
    assert "script-src 'self'" in csp
    assert "style-src 'self'" in csp
    assert "style=" not in html.lower(), "管理页面不得包含内联 style=... 属性（违反 CSP style-src 'self'）"
    # 允许 <script src="..."> 和 <script type="application/json">，禁止其他内联脚本
    for tag in re.findall(r"<script\b[^>]*>", html, flags=re.IGNORECASE):
        lowered = tag.lower()
        assert ("src=" in lowered) or ('type="application/json"' in lowered) or ("type='application/json'" in lowered), (
            f"检测到违反 CSP 的内联 <script> 标签: {tag}"
        )


def test_admin_analytics_and_intelligence_pages_auth_csrf_and_csp(
    app: Flask,
    client: FlaskClient,
    make_user: Any,
    make_work: Any,
    make_interaction: Any,
    clock: Clock,
) -> None:
    make_user("admin", password="Admin1234", role="admin")
    _seed_campus_corpus(make_user, make_work, make_interaction, clock)

    # 未登录重定向到 /admin/login
    for path in ("/admin/analytics", "/admin/intelligence"):
        unauth = client.get(path)
        assert unauth.status_code == 302
        assert "/admin/login" in unauth.headers["Location"]

    csrf = login_admin(client)

    # 1) GET /admin/analytics
    analytics_resp = client.get("/admin/analytics")
    assert analytics_resp.status_code == 200
    analytics_html = analytics_resp.get_data(as_text=True)
    _assert_strict_csp_and_no_inline(analytics_html, analytics_resp.headers.get("Content-Security-Policy", ""))
    assert 'id="analytics-data"' in analytics_html
    json_match = re.search(
        r'<script[^>]*id="analytics-data"[^>]*>(.*?)</script>',
        analytics_html,
        flags=re.DOTALL | re.IGNORECASE,
    )
    assert json_match is not None, "analytics.html 应内嵌 application/json 图表数据"
    chart_payload = json.loads(json_match.group(1))
    assert "daily_trend" in chart_payload
    assert "top_tags" in chart_payload
    assert "rating_distribution" in chart_payload
    assert "media_breakdown" in chart_payload

    # POST /admin/analytics/summary CSRF 校验
    no_csrf_sum = client.post("/admin/analytics/summary")
    assert no_csrf_sum.status_code == 403

    sum_resp = client.post("/admin/analytics/summary", data={"csrf_token": csrf})
    assert sum_resp.status_code == 303
    assert "/admin/analytics" in sum_resp.headers["Location"]

    with app.app_context():
        summary_run = db.session.scalar(
            select(AgentRun).where(AgentRun.kind == "weekly_summary").order_by(AgentRun.id.desc())
        )
        assert summary_run is not None
        assert summary_run.summary

    # 2) GET /admin/intelligence & POST /admin/intelligence/run
    no_csrf_run = client.post("/admin/intelligence/run")
    assert no_csrf_run.status_code == 403

    run_resp = client.post("/admin/intelligence/run", data={"csrf_token": csrf})
    assert run_resp.status_code == 303
    assert "/admin/intelligence" in run_resp.headers["Location"]

    intel_resp = client.get("/admin/intelligence")
    assert intel_resp.status_code == 200
    intel_html = intel_resp.get_data(as_text=True)
    _assert_strict_csp_and_no_inline(intel_html, intel_resp.headers.get("Content-Security-Policy", ""))
    assert "校运会" in intel_html
    assert "校园跑" in intel_html
    assert "student_runner" in intel_html
    # 应展示 4 步 Agent 轨迹
    assert "pattern_mining" in intel_html or "模式挖掘" in intel_html


# --- 9. Init Intelligence Demo CLI Idempotency -------------------------------


def test_init_intelligence_demo_cli_is_idempotent(app: Flask) -> None:
    runner = app.test_cli_runner()

    first = runner.invoke(args=["init-intelligence-demo"])
    assert first.exit_code == 0, first.output

    with app.app_context():
        counts_first = {
            "users": db.session.scalar(select(func.count(User.id))) or 0,
            "works": db.session.scalar(select(func.count(Work.id))) or 0,
            "comments": db.session.scalar(select(func.count(Comment.id))) or 0,
            "ratings": db.session.scalar(select(func.count(Rating.id))) or 0,
            "tag_groups": db.session.scalar(select(func.count(TagGroup.id))) or 0,
            "profiles": db.session.scalar(select(func.count(UserProfile.user_id))) or 0,
        }

    assert counts_first["users"] >= 6  # admin + student_a..student_e
    assert counts_first["works"] >= 10
    assert counts_first["comments"] >= 3
    assert counts_first["ratings"] >= 3
    assert counts_first["tag_groups"] >= 2
    assert counts_first["profiles"] >= 4

    # 二次执行幂等：用户、作品、评论、评分不重复写入
    second = runner.invoke(args=["init-intelligence-demo"])
    assert second.exit_code == 0, second.output

    with app.app_context():
        counts_second = {
            "users": db.session.scalar(select(func.count(User.id))) or 0,
            "works": db.session.scalar(select(func.count(Work.id))) or 0,
            "comments": db.session.scalar(select(func.count(Comment.id))) or 0,
            "ratings": db.session.scalar(select(func.count(Rating.id))) or 0,
            "tag_groups": db.session.scalar(select(func.count(TagGroup.id))) or 0,
            "profiles": db.session.scalar(select(func.count(UserProfile.user_id))) or 0,
        }

    assert counts_second["users"] == counts_first["users"]
    assert counts_second["works"] == counts_first["works"]
    assert counts_second["comments"] == counts_first["comments"]
    assert counts_second["ratings"] == counts_first["ratings"]
    assert counts_second["tag_groups"] == counts_first["tag_groups"]
    assert counts_second["profiles"] == counts_first["profiles"]


# --- 10. HTTP 206 Video Range Streaming & Demo Media Assets ------------------


def test_video_range_206_streaming_and_demo_media(app: Flask, client: FlaskClient) -> None:
    from album.models import Media

    runner = app.test_cli_runner()
    res = runner.invoke(args=["init-intelligence-demo"])
    assert res.exit_code == 0, res.output

    with app.app_context():
        video = db.session.scalar(select(Media).where(Media.kind == "video", Media.active.is_(True)))
        images_count = int(
            db.session.scalar(select(func.count(Media.id)).where(Media.kind == "image", Media.active.is_(True))) or 0
        )
        assert video is not None
        assert images_count >= 10
        video_id = video.id
        video_size = video.size_bytes
        video_work = db.session.get(Work, video.work_id)
        assert video_work is not None and video_work.cover_key is not None
        video_work_id = video_work.id

    # 1) 完整请求返回 200 并宣告 Accept-Ranges: bytes
    full_resp = client.get(f"/media/{video_id}")
    assert full_resp.status_code == 200
    assert full_resp.headers.get("Accept-Ranges") == "bytes"
    assert int(full_resp.headers["Content-Length"]) == video_size
    full_bytes = full_resp.get_data()
    assert len(full_bytes) == video_size

    # 2) 分片 Range 请求返回 206 Partial Content 且字节与原文件严格一致
    ranged = client.get(f"/media/{video_id}", headers={"Range": "bytes=0-1023"})
    assert ranged.status_code == 206
    assert ranged.headers.get("Accept-Ranges") == "bytes"
    assert ranged.headers.get("Content-Range") == f"bytes 0-1023/{video_size}"
    assert ranged.headers.get("X-Stream-Mode") == "chunked-206"
    assert ranged.get_data() == full_bytes[:1024]

    # 3) 中间区间与尾部分片（suffix range）及 HEAD 请求
    mid = client.get(f"/media/{video_id}", headers={"Range": "bytes=1024-2047"})
    assert mid.status_code == 206
    assert mid.get_data() == full_bytes[1024:2048]

    suffix = client.get(f"/media/{video_id}", headers={"Range": "bytes=-512"})
    assert suffix.status_code == 206
    assert suffix.get_data() == full_bytes[-512:]

    head_resp = client.head(f"/media/{video_id}", headers={"Range": "bytes=0-1023"})
    assert head_resp.status_code == 206
    assert int(head_resp.headers["Content-Length"]) == 1024
    assert head_resp.get_data() == b""

    # 4) 越界 Range 返回 416 Range Not Satisfiable
    invalid = client.get(f"/media/{video_id}", headers={"Range": f"bytes={video_size + 100}-"})
    assert invalid.status_code == 416
    assert invalid.headers.get("Content-Range") == f"bytes */{video_size}"

    # 5) 视频封面可正常访问
    cover_resp = client.get(f"/media/cover/{video_work_id}")
    assert cover_resp.status_code == 200
    assert cover_resp.mimetype == "image/jpeg"


# --- 11. Lightweight Social Follow & Mutual Friends Flow ---------------------


def test_social_follow_mutual_friends_and_feed(
    client: FlaskClient,
    make_user: Any,
    make_work: Any,
) -> None:
    alice_id = make_user("social_alice")
    bob_id = make_user("social_bob")
    carol_id = make_user("social_carol")

    alice_headers = login_user(client, "social_alice")
    bob_headers = login_user(client, "social_bob")

    bob_work_id = make_work(bob_id, "Bob操场记录", "操场奔跑", tags=["校园跑"])
    carol_work_id = make_work(carol_id, "Carol晚霞", "湖畔晚霞", tags=["晚霞"])

    # 1) 游客查看好友圈返回 guest 模式
    guest_feed = client.get("/api/social/feed")
    assert guest_feed.status_code == 200
    assert guest_feed.get_json()["data"]["mode"] == "guest"

    # 2) 不能关注自己
    self_follow = client.post(f"/api/users/{alice_id}/follow", headers=alice_headers)
    assert self_follow.status_code == 400
    assert self_follow.get_json()["code"] == 1001

    # 3) Alice 关注 Bob（单向关注）与 Carol
    f1 = client.post(f"/api/users/{bob_id}/follow", headers=alice_headers)
    assert f1.status_code == 200
    d1 = f1.get_json()["data"]
    assert d1["following"] is True
    assert d1["is_friend"] is False
    assert d1["relation_label"] == "已关注"

    f2 = client.post(f"/api/users/{carol_id}/follow", headers=alice_headers)
    assert f2.status_code == 200

    # 4) Bob 回关 Alice -> 双方成为互关好友
    f3 = client.post(f"/api/users/{alice_id}/follow", headers=bob_headers)
    assert f3.status_code == 200
    assert f3.get_json()["data"]["is_friend"] is True
    assert f3.get_json()["data"]["relation_label"] == "互关好友"

    # 5) 核查社交汇总与全部关注 / 仅互关好友 Feed
    summary_resp = client.get("/api/social/summary", headers=alice_headers)
    assert summary_resp.status_code == 200
    summary = summary_resp.get_json()["data"]
    assert summary["friend_count"] == 1
    assert summary["following_count"] == 2
    assert summary["follower_count"] == 1

    all_feed = client.get("/api/social/feed?scope=all", headers=alice_headers).get_json()["data"]
    by_id = {item["id"]: item for item in all_feed["list"]}
    assert bob_work_id in by_id and by_id[bob_work_id]["author_relation"] == "friend"
    assert carol_work_id in by_id and by_id[carol_work_id]["author_relation"] == "following"

    friends_only = client.get("/api/social/feed?scope=friends", headers=alice_headers).get_json()["data"]
    friend_work_ids = [item["id"] for item in friends_only["list"]]
    assert bob_work_id in friend_work_ids
    assert carol_work_id not in friend_work_ids

    # 6) 取消关注后解除好友关系
    unfollow = client.delete(f"/api/users/{bob_id}/follow", headers=alice_headers)
    assert unfollow.status_code == 200
    assert unfollow.get_json()["data"]["following"] is False
    assert unfollow.get_json()["data"]["is_friend"] is False


def test_admin_analytics_friend_card_shows_real_counts(
    client: FlaskClient,
    make_user: Any,
    make_work: Any,
) -> None:
    """数据大屏“互关好友 / 关注关系”卡片应显示实际数字，而不是只剩单位。"""
    make_user("admin", password="Admin1234", role="admin")
    ids = {name: make_user(name) for name in ("card_alice", "card_bob", "card_carol")}
    make_work(ids["card_alice"], "校园跑视频一", media_kind="video")
    make_work(ids["card_bob"], "校园跑视频二", media_kind="video")

    # alice 与 bob 互相关注，alice 单向关注 carol：1 对好友，3 次关注
    for follower, followee in (
        ("card_alice", "card_bob"),
        ("card_bob", "card_alice"),
        ("card_alice", "card_carol"),
    ):
        followed = client.post(f"/api/users/{ids[followee]}/follow", headers=login_user(client, follower))
        assert followed.status_code == 200

    login_admin(client)
    html = client.get("/admin/analytics").get_data(as_text=True)
    cards = re.findall(r'<article class="kpi-card[^"]*">(.*?)</article>', html, flags=re.DOTALL)
    card = next(c for c in cards if "互关好友" in c)
    shown = " ".join(re.sub(r"<[^>]+>", " ", card).split())

    assert shown == "互关好友 / 关注关系 1 对 / 3 次 支持 HTTP 206 视频流 2 段"


def test_admin_pages_declare_a_site_icon_that_loads(client: FlaskClient, make_user: Any) -> None:
    """后台每个页面都声明站点图标且能取到，浏览器不会再去请求不存在的 /favicon.ico。"""
    make_user("admin", password="Admin1234", role="admin")

    def icon_of(path: str) -> str:
        found = re.search(r'<link rel="icon"[^>]*href="([^"]+)"', client.get(path).get_data(as_text=True))
        assert found is not None, f"{path} 没有声明站点图标"
        return found.group(1)

    icons = {icon_of("/admin/login")}
    login_admin(client)
    icons |= {icon_of(f"/admin/{page}") for page in ("users", "works", "analytics", "intelligence", "no-such-page")}
    assert len(icons) == 1

    icon = client.get(icons.pop())
    assert icon.status_code == 200
    assert icon.mimetype == "image/png"
    assert icon.get_data().startswith(b"\x89PNG\r\n\x1a\n")


def test_admin_run_times_are_shown_in_beijing_time(client: FlaskClient, make_user: Any, clock: Clock) -> None:
    """智能体执行时间与周报生成时间按北京时间显示，现场重新运行后不会看到 8 小时前的时间。"""
    make_user("admin", password="Admin1234", role="admin")
    clock.advance(9.5 * 3600)  # 2026-12-12 17:30 UTC，即北京时间 12 月 13 日 01:30
    csrf = login_admin(client)
    assert client.post("/admin/intelligence/run", data={"csrf_token": csrf}).status_code == 303
    assert client.post("/admin/analytics/summary", data={"csrf_token": csrf}).status_code == 303

    intelligence_html = client.get("/admin/intelligence").get_data(as_text=True)
    analytics_html = client.get("/admin/analytics").get_data(as_text=True)

    assert "最近执行：2026-12-13 01:30:00" in intelligence_html
    assert re.search(r"Run #\d+ · 2026-12-13 01:30:00", intelligence_html)
    assert "规则引擎生成 · 2026-12-13 01:30:00" in analytics_html
