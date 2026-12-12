"""Pattern mining user feature selection and Agent semantic tag grouping & smart push."""
import json
from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import datetime
from itertools import combinations
from typing import Any

from flask import Blueprint, current_app, request
from sqlalchemy import delete, func, select

from .auth import require_user
from .common import atomic, empty_body, fields, iso, now, ok, positive, today, transaction
from .llm import chat_json, llm_configured
from .models import (
    AgentRun,
    Comment,
    Rating,
    Tag,
    TagGroup,
    TagGroupMember,
    User,
    UserProfile,
    Work,
    WorkTag,
    db,
)
from .work import average, projections

bp = Blueprint("intelligence", __name__, url_prefix="/api/intelligence")

CAMPUS_SEMANTIC_CLUSTERS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "校园体育",
        "涵盖校运会、运动会、校园跑、田径与各类球类运动瞬间",
        (
            "校运会",
            "运动会",
            "校园跑",
            "跑步",
            "田径",
            "篮球",
            "足球",
            "接力",
            "体育",
            "羽毛球",
            "乒乓球",
            "游泳",
            "健身",
            "马拉松",
        ),
    ),
    (
        "校园风光",
        "记录校园风光、晚霞日落、图书馆、操场与四季光影风景",
        (
            "校园风光",
            "晚霞",
            "图书馆",
            "风景",
            "摄影",
            "日落",
            "操场",
            "南区",
            "北区",
            "夜景",
            "建筑",
            "校园风景",
            "晨光",
            "湖畔",
            "樱花",
            "荔园",
        ),
    ),
    (
        "社团与志愿",
        "聚合社团招新、志愿服务、公益实践与校园文体活动",
        (
            "社团",
            "社团招新",
            "招新",
            "志愿",
            "志愿服务",
            "公益",
            "活动",
            "晚会",
            "迎新",
            "音乐节",
            "演出",
            "义工",
            "辩论",
        ),
    ),
    (
        "学习与科创",
        "聚焦学术讲座、实验科研、编程竞赛与创新实践",
        (
            "学习",
            "讲座",
            "实验",
            "竞赛",
            "科创",
            "编程",
            "自习",
            "课堂",
            "科研",
            "算法",
            "黑客松",
            "项目",
            "毕业设计",
        ),
    ),
    (
        "校园日常",
        "沉淀校园生活打卡、美食日常与演示记录内容",
        (
            "演示",
            "日常",
            "美食",
            "生活",
            "打卡",
            "食堂",
            "宿舍",
            "咖啡",
            "聚餐",
            "毕业",
            "校园日常",
            "记录",
        ),
    ),
)

PERSONA_BY_GROUP: dict[str, str] = {
    "校园体育": "校园体育记录者",
    "校园风光": "校园光影摄影师",
    "社团与志愿": "校园活动热心人",
    "学习与科创": "校园科创探索者",
    "校园日常": "校园生活观察家",
}


def optional_user() -> User | None:
    """Return authenticated ordinary user if Authorization header is supplied, else None."""
    header = request.headers.get("Authorization")
    if not header:
        return None
    return require_user()


def _safe_json_list(raw: str) -> list[Any]:
    try:
        parsed = json.loads(raw)
    except ValueError:
        return []
    return parsed if isinstance(parsed, list) else []


def _format_run(run: AgentRun | None) -> dict[str, Any] | None:
    if run is None:
        return None
    return {
        "id": run.id,
        "kind": run.kind,
        "engine": run.engine,
        "summary": run.summary,
        "trace": _safe_json_list(run.trace_json),
        "created_at": iso(run.created_at),
    }


def _format_profile(profile: UserProfile, username: str | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "user_id": profile.user_id,
        "persona_label": profile.persona_label,
        "summary": profile.summary,
        "top_tags": _safe_json_list(profile.top_tags_json),
        "tag_groups": _safe_json_list(profile.tag_groups_json),
        "patterns": _safe_json_list(profile.patterns_json),
        "source": profile.source,
        "updated_at": iso(profile.updated_at),
    }
    if username is not None:
        payload["username"] = username
    return payload


def load_tag_groups() -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Load persisted Agent TagGroups and tag->group mapping."""
    groups = list(db.session.scalars(select(TagGroup).order_by(TagGroup.id.asc())))
    if not groups:
        return [], {}
    members_rows = db.session.execute(
        select(TagGroupMember.group_id, Tag.name, TagGroupMember.weight)
        .join(Tag, TagGroupMember.tag_id == Tag.id)
        .order_by(TagGroupMember.weight.desc(), Tag.name.asc())
    ).all()
    tags_by_group: dict[int, list[str]] = defaultdict(list)
    tag_to_group: dict[str, str] = {}
    group_name_by_id = {group.id: group.name for group in groups}
    for group_id, tag_name, _ in members_rows:
        t_name = str(tag_name)
        tags_by_group[int(group_id)].append(t_name)
        if t_name not in tag_to_group and int(group_id) in group_name_by_id:
            tag_to_group[t_name] = group_name_by_id[int(group_id)]

    # Count visible works covered by each tag group.
    visible_work_tags = db.session.execute(
        select(WorkTag.work_id, Tag.name)
        .join(Tag, WorkTag.tag_id == Tag.id)
        .join(Work, WorkTag.work_id == Work.id)
        .join(User, Work.user_id == User.id)
        .where(Work.status == "visible", User.status == "active")
    ).all()
    works_by_group: dict[str, set[int]] = defaultdict(set)
    for work_id, tag_name in visible_work_tags:
        g_name = tag_to_group.get(str(tag_name))
        if g_name is not None:
            works_by_group[g_name].add(int(work_id))

    result: list[dict[str, Any]] = []
    for group in groups:
        g_tags = tags_by_group.get(group.id, [])
        result.append(
            {
                "id": group.id,
                "name": group.name,
                "tags": g_tags,
                "description": group.description,
                "source": group.source,
                "work_count": len(works_by_group.get(group.name, set())),
                "updated_at": iso(group.updated_at),
            }
        )
    return result, tag_to_group


def mine_tag_patterns() -> dict[str, Any]:
    """Build Users<->Works<->Tags bipartite matrix and mine frequent persona patterns."""
    active_users = list(
        db.session.scalars(
            select(User)
            .where(User.status == "active", User.role == "user")
            .order_by(User.id.asc())
        )
    )
    active_user_ids = {user.id for user in active_users}

    visible_works = list(
        db.session.scalars(
            select(Work)
            .join(User, Work.user_id == User.id)
            .where(Work.status == "visible", User.status == "active")
            .order_by(Work.created_at.desc(), Work.id.desc())
        )
    )
    visible_work_ids = [work.id for work in visible_works]
    work_by_id = {work.id: work for work in visible_works}

    work_tags: dict[int, list[str]] = defaultdict(list)
    tag_counts: Counter[str] = Counter()
    sample_titles: dict[str, list[str]] = defaultdict(list)
    if visible_work_ids:
        wt_rows = db.session.execute(
            select(WorkTag.work_id, Tag.name)
            .join(Tag, WorkTag.tag_id == Tag.id)
            .where(WorkTag.work_id.in_(visible_work_ids))
            .order_by(Tag.name.asc())
        ).all()
        for wid, tname in wt_rows:
            work_id = int(wid)
            tag_name = str(tname)
            work_tags[work_id].append(tag_name)
            tag_counts[tag_name] += 1
            title = work_by_id[work_id].title.strip()
            if title and len(sample_titles[tag_name]) < 3 and title not in sample_titles[tag_name]:
                sample_titles[tag_name].append(title)

    # Weighted Users <-> Works <-> Tags bipartite matrix.
    raw_weights: dict[int, dict[str, float]] = {uid: defaultdict(float) for uid in active_user_ids}
    for work in visible_works:
        if work.user_id not in raw_weights:
            continue
        for tag_name in work_tags.get(work.id, []):
            raw_weights[work.user_id][tag_name] += 3.0

    if visible_work_ids and active_user_ids:
        rating_rows = db.session.execute(
            select(Rating.user_id, Rating.work_id, Rating.score).where(
                Rating.work_id.in_(visible_work_ids),
                Rating.user_id.in_(active_user_ids),
                Rating.score >= 4,
            )
        ).all()
        for uid, wid, score in rating_rows:
            weight = 2.0 + 0.5 * (int(score) - 4)
            for tag_name in work_tags.get(int(wid), []):
                raw_weights[int(uid)][tag_name] += weight

        comment_rows = db.session.execute(
            select(Comment.user_id, Comment.work_id).where(
                Comment.work_id.in_(visible_work_ids),
                Comment.user_id.in_(active_user_ids),
            )
        ).all()
        for uid, wid in comment_rows:
            for tag_name in work_tags.get(int(wid), []):
                raw_weights[int(uid)][tag_name] += 1.5

    # Normalized feature weights per user.
    user_vectors: dict[int, list[dict[str, Any]]] = {}
    user_raw_plain: dict[int, dict[str, float]] = {}
    for uid, tag_map in raw_weights.items():
        total_w = sum(tag_map.values())
        user_raw_plain[uid] = {t: round(w, 4) for t, w in tag_map.items()}
        if total_w <= 0:
            user_vectors[uid] = []
            continue
        ranked = sorted(tag_map.items(), key=lambda item: (-item[1], item[0]))
        user_vectors[uid] = [
            {
                "tag": tag_name,
                "weight": round(weight / total_w, 4),
                "raw_weight": round(weight, 2),
            }
            for tag_name, weight in ranked
        ]

    # Build transaction baskets from both visible works and per-user interacted tag sets.
    baskets: list[list[str]] = []
    for wid in visible_work_ids:
        tags = sorted(set(work_tags.get(wid, [])))
        if tags:
            baskets.append(tags)
    for uid in sorted(active_user_ids):
        user_tags = sorted(raw_weights[uid].keys())
        if user_tags:
            baskets.append(user_tags)

    cooccurrence: Counter[tuple[str, str]] = Counter()
    itemset_counts: Counter[tuple[str, ...]] = Counter()
    for basket in baskets:
        capped = basket[:12]
        for size in (1, 2, 3):
            if len(capped) < size:
                continue
            for combo in combinations(capped, size):
                itemset_counts[combo] += 1
                if size == 2:
                    cooccurrence[(combo[0], combo[1])] += 1

    basket_total = len(baskets)
    patterns: list[dict[str, Any]] = []
    association_rules: list[dict[str, Any]] = []
    if basket_total > 0:
        min_single = 1 if basket_total <= 3 else 2
        has_multi_two = any(
            cnt >= 2 for itemset, cnt in itemset_counts.items() if len(itemset) >= 2
        )
        min_multi = 2 if has_multi_two else 1

        for itemset, cnt in itemset_counts.items():
            threshold = min_single if len(itemset) == 1 else min_multi
            if cnt < threshold:
                continue
            support = cnt / basket_total
            patterns.append(
                {
                    "tags": list(itemset),
                    "size": len(itemset),
                    "count": cnt,
                    "support": round(support, 4),
                    "label": " + ".join(itemset),
                }
            )
            if len(itemset) >= 2:
                for consequent_tag in itemset:
                    antecedent = tuple(t for t in itemset if t != consequent_tag)
                    ante_count = itemset_counts.get(antecedent, 0)
                    cons_count = itemset_counts.get((consequent_tag,), 0)
                    if ante_count <= 0 or cons_count <= 0:
                        continue
                    confidence = cnt / ante_count
                    if confidence < 0.35:
                        continue
                    lift = confidence / (cons_count / basket_total)
                    ante_list = list(antecedent)
                    association_rules.append(
                        {
                            "antecedent": ante_list,
                            "consequent": [consequent_tag],
                            "support": round(support, 4),
                            "confidence": round(confidence, 4),
                            "lift": round(lift, 4),
                            "description": (
                                f"关注「{'、'.join(ante_list)}」的用户"
                                f"更倾向关注「{consequent_tag}」"
                            ),
                        }
                    )

        patterns.sort(key=lambda item: (-(1 if item["size"] >= 2 else 0), -item["count"], item["label"]))
        patterns = patterns[:20]
        association_rules.sort(
            key=lambda item: (-item["lift"], -item["confidence"], -item["support"], item["description"])
        )
        association_rules = association_rules[:15]

    return {
        "baskets_count": basket_total,
        "work_count": len(visible_works),
        "user_count": len(active_users),
        "tag_counts": dict(tag_counts),
        "patterns": patterns,
        "association_rules": association_rules,
        "user_vectors": user_vectors,
        "user_raw_weights": user_raw_plain,
        "cooccurrence": dict(cooccurrence),
        "sample_titles": dict(sample_titles),
    }


def _shared_cjk_chars(left: str, right: str) -> int:
    a = {ch for ch in left if "\u4e00" <= ch <= "\u9fff"}
    b = {ch for ch in right if "\u4e00" <= ch <= "\u9fff"}
    return len(a & b)


def _fallback_semantic_groups(
    all_tags: list[str],
    cooccurrence: dict[tuple[str, str], int],
    *,
    existing_assigned: dict[str, tuple[str, float]] | None = None,
) -> list[dict[str, Any]]:
    """Hybrid offline semantic grouper: campus clusters + char overlap + co-occurrence."""
    cluster_desc: dict[str, str] = {name: desc for name, desc, _ in CAMPUS_SEMANTIC_CLUSTERS}
    exact_lookup: dict[str, str] = {}
    keyword_list_by_cluster: list[tuple[str, tuple[str, ...]]] = []
    for name, _, keywords in CAMPUS_SEMANTIC_CLUSTERS:
        keyword_list_by_cluster.append((name, keywords))
        for kw in keywords:
            exact_lookup[kw] = name

    assigned: dict[str, tuple[str, float]] = dict(existing_assigned or {})
    unmatched: list[str] = []

    for tag_name in all_tags:
        if tag_name in assigned:
            continue
        exact_group = exact_lookup.get(tag_name)
        if exact_group is not None:
            assigned[tag_name] = (exact_group, 1.0)
            continue
        # Substring / semantic keyword containment match.
        matched_group: str | None = None
        for g_name, keywords in keyword_list_by_cluster:
            if any((kw in tag_name or tag_name in kw) for kw in keywords if len(kw) >= 2):
                matched_group = g_name
                break
        if matched_group is not None:
            assigned[tag_name] = (matched_group, 0.9)
        else:
            unmatched.append(tag_name)

    # Resolve remaining custom tags via co-occurrence and Chinese character overlap.
    still_unmatched: list[str] = []
    for tag_name in unmatched:
        best_group: str | None = None
        best_score = 0.0
        for known_tag, (g_name, _) in assigned.items():
            pair = (tag_name, known_tag) if tag_name < known_tag else (known_tag, tag_name)
            co_score = float(cooccurrence.get(pair, 0)) * 2.0
            char_score = float(_shared_cjk_chars(tag_name, known_tag)) * 1.5
            total_score = co_score + char_score
            if total_score > best_score:
                best_score = total_score
                best_group = g_name
        if best_group is not None and best_score >= 1.5:
            assigned[tag_name] = (best_group, 0.8)
        else:
            still_unmatched.append(tag_name)

    # Cluster any leftover standalone custom tags together by overlap or into 校园特色专题.
    if still_unmatched:
        grouped_leftover: list[list[str]] = []
        for tag_name in still_unmatched:
            placed = False
            for bucket in grouped_leftover:
                if any(
                    _shared_cjk_chars(tag_name, other) >= 1
                    or cooccurrence.get((tag_name, other) if tag_name < other else (other, tag_name), 0)
                    > 0
                    for other in bucket
                ):
                    bucket.append(tag_name)
                    placed = True
                    break
            if not placed:
                grouped_leftover.append([tag_name])
        for bucket in grouped_leftover:
            if len(bucket) == 1:
                assigned[bucket[0]] = ("校园日常", 0.7)
            else:
                topic_name = f"特色专题·{bucket[0]}"[:30]
                cluster_desc[topic_name] = f"由共现与字面语义聚类的校园专题标签组（{'、'.join(bucket[:4])}）"
                for tag_name in bucket:
                    assigned[tag_name] = (topic_name, 0.85)

    # Assemble ordered non-empty groups.
    order = [name for name, _, _ in CAMPUS_SEMANTIC_CLUSTERS]
    members_by_group: dict[str, list[tuple[str, float]]] = defaultdict(list)
    for tag_name in all_tags:
        if tag_name in assigned:
            g_name, weight = assigned[tag_name]
            members_by_group[g_name].append((tag_name, weight))

    groups_out: list[dict[str, Any]] = []
    seen_groups: set[str] = set()
    for g_name in order + sorted(members_by_group.keys()):
        if g_name in seen_groups or not members_by_group.get(g_name):
            continue
        seen_groups.add(g_name)
        items = sorted(members_by_group[g_name], key=lambda item: (-item[1], item[0]))
        groups_out.append(
            {
                "name": g_name,
                "description": cluster_desc.get(g_name, f"智能体归类的「{g_name}」语义标签组"),
                "members": items,
                "source": "fallback",
            }
        )
    return groups_out


def _llm_semantic_groups(
    all_tags: list[str],
    cooccurrence: dict[tuple[str, str], int],
    sample_titles: dict[str, list[str]],
) -> tuple[list[dict[str, Any]] | None, str]:
    if not all_tags or not llm_configured():
        return None, "unconfigured"

    top_pairs = sorted(cooccurrence.items(), key=lambda item: (-item[1], item[0]))[:12]
    prompt_data = {
        "tags": all_tags,
        "sample_titles": {tag: sample_titles.get(tag, []) for tag in all_tags},
        "cooccurrences": [
            {"pair": [pair[0], pair[1]], "count": cnt} for pair, cnt in top_pairs
        ],
    }
    system_prompt = (
        "你是深圳大学「校园影集」语义标签聚类智能体。请将给定的全部标签按语义相近度归类为"
        "简洁中文标签组（例如把「校运会」「运动会」「校园跑」归入「校园体育」）。"
        "请只输出严格 JSON 对象，格式如下："
        '{"groups":[{"name":"校园体育","description":"不超过40字说明","tags":["校运会","运动会"]}]}。'
        "每个输入标签只能出现一次，group name 不超过 20 字。"
    )
    parsed, reason = chat_json(
        system_prompt,
        f"请对以下校园标签语料进行语义归类：{json.dumps(prompt_data, ensure_ascii=False)}",
    )
    if parsed is None:
        return None, reason

    raw_groups = parsed.get("groups")
    if not isinstance(raw_groups, list):
        return None, "invalid_schema"

    valid_tag_set = set(all_tags)
    assigned_tags: set[str] = set()
    llm_groups: list[dict[str, Any]] = []
    used_names: set[str] = set()
    for item in raw_groups:
        if not isinstance(item, dict):
            continue
        raw_name = item.get("name")
        raw_tags = item.get("tags")
        if not isinstance(raw_name, str) or not isinstance(raw_tags, list):
            continue
        g_name = raw_name.strip()[:30]
        if not g_name or g_name in used_names:
            continue
        desc_raw = item.get("description")
        desc = desc_raw.strip()[:200] if isinstance(desc_raw, str) and desc_raw.strip() else ""
        members: list[tuple[str, float]] = []
        for entry in raw_tags:
            if isinstance(entry, str) and entry in valid_tag_set and entry not in assigned_tags:
                assigned_tags.add(entry)
                members.append((entry, 1.0))
        if members:
            used_names.add(g_name)
            llm_groups.append(
                {
                    "name": g_name,
                    "description": desc or f"大模型智能体归类的「{g_name}」语义标签组",
                    "members": members,
                    "source": "llm",
                }
            )

    if not llm_groups:
        return None, "empty_groups"

    # Cover any tags omitted by the LLM using the offline semantic grouper.
    missing_tags = [tag for tag in all_tags if tag not in assigned_tags]
    if missing_tags:
        seed_assigned = {
            tag: (group["name"], weight)
            for group in llm_groups
            for tag, weight in group["members"]
        }
        fallback_all = _fallback_semantic_groups(
            all_tags, cooccurrence, existing_assigned=seed_assigned
        )
        llm_by_name = {group["name"]: group for group in llm_groups}
        for fb_group in fallback_all:
            fb_name = str(fb_group["name"])
            if fb_name in llm_by_name:
                existing_names = {t for t, _ in llm_by_name[fb_name]["members"]}
                for t_name, weight in fb_group["members"]:
                    if t_name not in existing_names:
                        llm_by_name[fb_name]["members"].append((t_name, weight))
            else:
                llm_groups.append(fb_group)
    return llm_groups, "llm"


def _persona_for_group(group_name: str | None) -> str:
    if not group_name:
        return "校园探索者"
    return PERSONA_BY_GROUP.get(group_name, f"{group_name[:10]}爱好者")


def _execute_agent_in_tx() -> dict[str, Any]:
    instant = now()
    trace: list[dict[str, Any]] = []

    # Step 1: Pattern Mining & User Feature Selection.
    mined = mine_tag_patterns()
    trace.append(
        {
            "step": 1,
            "stage": "pattern_mining",
            "title": "模式挖掘与用户特征选择",
            "status": "completed",
            "detail": (
                f"扫描 {mined['user_count']} 位活跃用户与 {mined['work_count']} 条可见作品，"
                f"构建用户-作品-标签加权二部矩阵，挖掘 {len(mined['patterns'])} 个频繁标签模式与 "
                f"{len(mined['association_rules'])} 条关联规则。"
            ),
            "metrics": {
                "users": mined["user_count"],
                "works": mined["work_count"],
                "patterns": len(mined["patterns"]),
                "rules": len(mined["association_rules"]),
            },
        }
    )

    # Step 2: Agent Semantic Tag Grouping.
    tag_rows = list(db.session.scalars(select(Tag).order_by(Tag.name.asc())))
    tag_id_by_name = {tag.name: tag.id for tag in tag_rows}
    all_tags = [tag.name for tag in tag_rows]

    llm_groups, llm_reason = _llm_semantic_groups(
        all_tags,
        mined["cooccurrence"],
        mined["sample_titles"],
    )
    if llm_groups is not None:
        final_groups = llm_groups
        engine = "llm"
    else:
        final_groups = _fallback_semantic_groups(all_tags, mined["cooccurrence"])
        engine = "fallback"

    db.session.execute(delete(TagGroupMember))
    db.session.execute(delete(TagGroup))
    db.session.flush()

    tag_to_group: dict[str, str] = {}
    group_tags_map: dict[str, list[str]] = {}
    persisted_groups: list[dict[str, Any]] = []
    for group_data in final_groups:
        g_name = str(group_data["name"])
        g_desc = str(group_data["description"])
        g_source = str(group_data.get("source", engine))
        members: list[tuple[str, float]] = group_data["members"]
        group_row = TagGroup(
            name=g_name,
            description=g_desc,
            source=g_source,
            updated_at=instant,
        )
        db.session.add(group_row)
        db.session.flush()
        member_names: list[str] = []
        for t_name, weight in members:
            tid = tag_id_by_name.get(t_name)
            if tid is None:
                continue
            db.session.add(TagGroupMember(group_id=group_row.id, tag_id=tid, weight=float(weight)))
            tag_to_group[t_name] = g_name
            member_names.append(t_name)
        group_tags_map[g_name] = member_names
        persisted_groups.append(
            {
                "id": group_row.id,
                "name": group_row.name,
                "tags": member_names,
                "description": group_row.description,
                "source": group_row.source,
                "updated_at": iso(group_row.updated_at),
            }
        )
    db.session.flush()

    mode_note = "大模型语义聚类" if engine == "llm" else f"离线语义同义词与共现聚类（{llm_reason}）"
    trace.append(
        {
            "step": 2,
            "stage": "semantic_tag_grouping",
            "title": "智能体语义标签归类",
            "status": "completed",
            "engine": engine,
            "detail": (
                f"通过{mode_note}处理 {len(all_tags)} 个校园标签，"
                f"持久化 {len(persisted_groups)} 个语义标签组。"
            ),
            "groups": [{"name": item["name"], "tags": item["tags"]} for item in persisted_groups],
        }
    )

    # Step 3: User Profile Synthesis.
    active_users = list(
        db.session.scalars(
            select(User)
            .where(User.status == "active", User.role == "user")
            .order_by(User.id.asc())
        )
    )
    profiles_updated = 0
    persisted_profiles: list[dict[str, Any]] = []
    for user in active_users:
        vector = mined["user_vectors"].get(user.id, [])
        top_tags: list[dict[str, Any]] = [
            {"tag": str(item["tag"]), "weight": float(item["weight"])}
            for item in vector[:8]
        ]
        group_weights_raw: dict[str, float] = defaultdict(float)
        for item in vector:
            mapped_group = tag_to_group.get(str(item["tag"]))
            if mapped_group is not None:
                group_weights_raw[mapped_group] += float(item["weight"])
        total_gw = sum(group_weights_raw.values())
        ranked_groups = sorted(group_weights_raw.items(), key=lambda pair: (-pair[1], pair[0]))
        weighted_groups: list[dict[str, Any]] = [
            {
                "group": grp_name,
                "tags": group_tags_map.get(grp_name, []),
                "weight": round(weight / total_gw, 4) if total_gw > 0 else 0.0,
            }
            for grp_name, weight in ranked_groups
        ]

        primary_group: str | None = str(weighted_groups[0]["group"]) if weighted_groups else None
        persona_label = _persona_for_group(primary_group)

        user_tag_set: set[str] = {str(item["tag"]) for item in top_tags}
        expanded_only: list[str] = []
        for g_item in weighted_groups:
            for g_tag in g_item["tags"]:
                tag_str = str(g_tag)
                if tag_str not in user_tag_set and tag_str not in expanded_only:
                    expanded_only.append(tag_str)

        user_patterns: list[str] = []
        for pat in mined["patterns"]:
            p_tags = pat["tags"]
            if len(p_tags) >= 2 and any(t in user_tag_set for t in p_tags):
                pct = round(float(pat["support"]) * 100)
                user_patterns.append(f"{pat['label']}（支持度 {pct}%）")
            if len(user_patterns) >= 4:
                break
        if not user_patterns and primary_group and top_tags:
            user_patterns.append(f"偏好「{top_tags[0]['tag']}」→ 扩展「{primary_group}」标签组")

        if top_tags and primary_group:
            top_names = "、".join(str(item["tag"]) for item in top_tags[:3])
            if expanded_only:
                exp_names = "、".join(expanded_only[:3])
                summary = (
                    f"偏好「{primary_group}」主题，高频互动标签为「{top_names}」；"
                    f"智能体已关联同组语义标签「{exp_names}」，为你扩展相似校园活动推荐。"
                )
            else:
                summary = (
                    f"偏好「{primary_group}」主题，高频互动标签为「{top_names}」，"
                    "持续记录与发现精彩校园瞬间。"
                )
        else:
            summary = "尚在探索校园影集阶段，发布、评论或高分评价作品后智能体将自动生成个性化兴趣画像。"

        profile = db.session.get(UserProfile, user.id)
        if profile is None:
            profile = UserProfile(user_id=user.id, updated_at=instant)
            db.session.add(profile)
        profile.persona_label = persona_label
        profile.summary = summary
        profile.top_tags_json = json.dumps(top_tags, ensure_ascii=False)
        profile.tag_groups_json = json.dumps(weighted_groups, ensure_ascii=False)
        profile.patterns_json = json.dumps(user_patterns, ensure_ascii=False)
        profile.source = engine
        profile.updated_at = instant
        persisted_profiles.append(_format_profile(profile, user.username))
        profiles_updated += 1
    db.session.flush()

    trace.append(
        {
            "step": 3,
            "stage": "profile_synthesis",
            "title": "用户画像融合与标签组投影",
            "status": "completed",
            "detail": (
                f"为 {profiles_updated} 位活跃学生合成用户画像，并将原始兴趣标签"
                "映射至语义标签组以提升跨标签召回能力。"
            ),
            "metrics": {"profiles_updated": profiles_updated},
        }
    )

    # Step 4: Audit Trace persistence.
    run_summary = (
        f"完成模式挖掘（{len(mined['patterns'])}项频繁模式/{len(mined['association_rules'])}条关联规则）、"
        f"{len(persisted_groups)}个语义标签组聚类与{profiles_updated}位用户画像更新（引擎：{engine}）。"
    )
    trace.append(
        {
            "step": 4,
            "stage": "audit_trace",
            "title": "记录智能体审计轨迹",
            "status": "completed",
            "detail": run_summary,
        }
    )
    run_row = AgentRun(
        kind="pattern_and_tag_agent",
        engine=engine,
        summary=run_summary,
        trace_json=json.dumps(trace, ensure_ascii=False),
        created_at=instant,
    )
    db.session.add(run_row)
    db.session.flush()

    return {
        "engine": engine,
        "run": _format_run(run_row),
        "tag_groups": persisted_groups,
        "profiles": persisted_profiles,
        "patterns": mined["patterns"],
        "association_rules": mined["association_rules"],
        "profiles_updated": profiles_updated,
    }


def run_tag_semantic_agent() -> dict[str, Any]:
    """Run the 4-step Pattern Mining + Agent Semantic Tag Grouping pipeline."""
    if db.session().in_transaction():
        return _execute_agent_in_tx()
    with transaction(write=True):
        return _execute_agent_in_tx()


def _needs_agent_refresh(user_id: int | None = None) -> bool:
    tag_count = int(db.session.scalar(select(func.count(Tag.id))) or 0)
    grouped_tag_count = int(db.session.scalar(select(func.count(TagGroupMember.tag_id))) or 0)
    if tag_count > grouped_tag_count:
        return True
    if user_id is not None:
        profile = db.session.get(UserProfile, user_id)
        if profile is None:
            return True
        if not _safe_json_list(profile.top_tags_json):
            has_work = db.session.scalar(
                select(Work.id).where(Work.user_id == user_id, Work.status == "visible").limit(1)
            )
            has_rating = db.session.scalar(
                select(Rating.id).where(Rating.user_id == user_id, Rating.score >= 4).limit(1)
            )
            has_comment = db.session.scalar(
                select(Comment.id).where(Comment.user_id == user_id).limit(1)
            )
            if has_work is not None or has_rating is not None or has_comment is not None:
                return True
    return False


def ensure_agent_ready(user_id: int | None = None) -> None:
    """Lazily run the semantic tag agent when new tags or missing profiles are detected."""
    if db.session().in_transaction():
        if _needs_agent_refresh(user_id):
            lock = current_app.extensions["write_lock"]
            with lock:
                _execute_agent_in_tx()
        return

    with transaction():
        needs = _needs_agent_refresh(user_id)
    if needs:
        with transaction(write=True):
            _execute_agent_in_tx()


def _freshness_bonus(created_at: datetime, reference_now: datetime) -> float:
    age_days = max(0.0, (reference_now - created_at).total_seconds() / 86400.0)
    return max(0.0, 0.25 - age_days * 0.01)


def recommend_works_for_user(
    user_id: int | None,
    *,
    limit: int = 20,
    tag_to_group: dict[str, str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """Score visible works using direct tag weights + Agent semantic tag-group expansion."""
    if tag_to_group is None:
        _, tag_to_group = load_tag_groups()

    profile_dict: dict[str, Any] | None = None
    user_tag_weights: dict[str, float] = {}
    user_group_weights: dict[str, float] = {}
    user_tags_by_group: dict[str, list[tuple[str, float]]] = defaultdict(list)

    if user_id is not None:
        user_obj = db.session.get(User, user_id)
        profile = db.session.get(UserProfile, user_id)
        if profile is not None:
            profile_dict = _format_profile(profile, user_obj.username if user_obj else None)
            for item in profile_dict["top_tags"]:
                if isinstance(item, dict) and isinstance(item.get("tag"), str):
                    t_name = item["tag"]
                    w_val = float(item.get("weight", 0.0))
                    user_tag_weights[t_name] = w_val
                    g_name = tag_to_group.get(t_name)
                    if g_name is not None:
                        user_tags_by_group[g_name].append((t_name, w_val))
            for g_item in profile_dict["tag_groups"]:
                if isinstance(g_item, dict) and isinstance(g_item.get("group"), str):
                    user_group_weights[g_item["group"]] = float(g_item.get("weight", 0.0))
            for tag_items in user_tags_by_group.values():
                tag_items.sort(key=lambda pair: (-pair[1], pair[0]))

    stmt = (
        select(Work)
        .join(User, Work.user_id == User.id)
        .where(Work.status == "visible", User.status == "active")
    )
    if user_id is not None:
        stmt = stmt.where(Work.user_id != user_id)
    works = list(db.session.scalars(stmt.order_by(Work.created_at.desc(), Work.id.desc())))
    if not works:
        return [], profile_dict

    work_ids = [w.id for w in works]
    tags_by_work: dict[int, list[str]] = defaultdict(list)
    for wid, tname in db.session.execute(
        select(WorkTag.work_id, Tag.name)
        .join(Tag, WorkTag.tag_id == Tag.id)
        .where(WorkTag.work_id.in_(work_ids))
        .order_by(Tag.name.asc())
    ):
        tags_by_work[int(wid)].append(str(tname))

    ratings_by_work: dict[int, tuple[float | None, int]] = {}
    for wid, score_sum, score_cnt in db.session.execute(
        select(Rating.work_id, func.sum(Rating.score), func.count(Rating.id))
        .where(Rating.work_id.in_(work_ids))
        .group_by(Rating.work_id)
    ):
        ratings_by_work[int(wid)] = (
            average(int(score_sum or 0), int(score_cnt or 0)),
            int(score_cnt or 0),
        )

    cards_by_id = {card["id"]: card for card in projections(works, mode="public")}
    current_time = now()
    scored_entries: list[tuple[float, float, int, dict[str, Any]]] = []

    for work in works:
        w_tags = tags_by_work.get(work.id, [])
        rating_avg, rating_count = ratings_by_work.get(work.id, (None, 0))
        freshness = _freshness_bonus(work.created_at, current_time)
        quality_bonus = 0.35 * (rating_avg or 0.0) + min(rating_count, 5) * 0.05

        if user_id is None:
            work_groups = [tag_to_group[t] for t in w_tags if t in tag_to_group]
            primary_group = work_groups[0] if work_groups else None
            score = (rating_avg or 3.0) * 0.6 + min(rating_count, 5) * 0.15 + freshness
            if primary_group is not None:
                score += 0.4
            if primary_group and rating_avg is not None:
                reason = f"「{primary_group}」校园高分精选（{rating_avg:.1f}分）"
            elif primary_group:
                reason = f"智能体归类「{primary_group}」精选作品"
            else:
                reason = "近期校园影集精选推荐"
            card = {
                **cards_by_id[work.id],
                "tags": w_tags,
                "push_reason": reason,
                "match_score": round(score, 4),
                "matched_group": primary_group,
                "matched_tags": w_tags[:3],
                "semantic_expanded": False,
            }
            scored_entries.append((score, work.created_at.timestamp(), work.id, card))
            continue

        direct_matches: list[tuple[str, float]] = [
            (tag_name, user_tag_weights[tag_name])
            for tag_name in w_tags
            if tag_name in user_tag_weights
        ]
        direct_matches.sort(key=lambda pair: (-pair[1], pair[0]))

        semantic_matches: list[tuple[str, str, str, float]] = []
        for work_tag in w_tags:
            if work_tag in user_tag_weights:
                continue
            g_name = tag_to_group.get(work_tag)
            if g_name is None or g_name not in user_tags_by_group:
                continue
            best_user_tag, best_user_weight = user_tags_by_group[g_name][0]
            group_weight = user_group_weights.get(g_name, best_user_weight)
            semantic_matches.append((best_user_tag, work_tag, g_name, group_weight))
        semantic_matches.sort(key=lambda item: (-item[3], item[1]))

        direct_score = sum(3.0 * weight for _, weight in direct_matches)
        semantic_score = sum(2.4 * g_weight for _, _, _, g_weight in semantic_matches)
        total_score = direct_score + semantic_score + quality_bonus + freshness

        if semantic_matches:
            user_tag, work_tag, group_name, _ = semantic_matches[0]
            semantic_expanded = True
            matched_group: str | None = group_name
            matched_tags = sorted(
                {t for t, _ in direct_matches} | {wt for _, wt, _, _ in semantic_matches}
            )
            push_reason = (
                f"智能体将「{user_tag}」与「{work_tag}」归入「{group_name}」标签组，为你推送"
            )
        elif direct_matches:
            top_tag = direct_matches[0][0]
            semantic_expanded = False
            matched_group = tag_to_group.get(top_tag)
            matched_tags = [t for t, _ in direct_matches]
            if matched_group:
                push_reason = f"匹配你的高频兴趣标签「{top_tag}」（{matched_group}）"
            else:
                push_reason = f"匹配你的高频兴趣标签「{top_tag}」"
        else:
            semantic_expanded = False
            matched_group = next((tag_to_group[t] for t in w_tags if t in tag_to_group), None)
            matched_tags = []
            if rating_avg is not None and rating_avg >= 4.0:
                push_reason = f"校园高分精选（{rating_avg:.1f}分），推荐探索"
            elif matched_group:
                push_reason = f"「{matched_group}」热门校园动态，推荐发现"
            else:
                push_reason = "近期校园精选动态，推荐发现"

        card = {
            **cards_by_id[work.id],
            "tags": w_tags,
            "push_reason": push_reason,
            "match_score": round(total_score, 4),
            "matched_group": matched_group,
            "matched_tags": matched_tags,
            "semantic_expanded": semantic_expanded,
        }
        scored_entries.append((total_score, work.created_at.timestamp(), work.id, card))

    scored_entries.sort(key=lambda item: (-item[0], -item[1], -item[2]))
    return [entry[3] for entry in scored_entries[:limit]], profile_dict


def _latest_agent_run() -> dict[str, Any] | None:
    run = db.session.scalar(
        select(AgentRun)
        .where(AgentRun.kind == "pattern_and_tag_agent")
        .order_by(AgentRun.created_at.desc(), AgentRun.id.desc())
        .limit(1)
    )
    return _format_run(run)


def _collect_agent_overview() -> dict[str, Any]:
    tag_groups, tag_to_group = load_tag_groups()
    mined = mine_tag_patterns()
    active_users = list(
        db.session.scalars(
            select(User)
            .where(User.status == "active", User.role == "user")
            .order_by(User.id.asc())
        )
    )
    profile_rows = {
        row.user_id: row
        for row in db.session.scalars(
            select(UserProfile).where(UserProfile.user_id.in_([u.id for u in active_users]))
        )
    } if active_users else {}

    profiles: list[dict[str, Any]] = []
    for user in active_users:
        p_row = profile_rows.get(user.id)
        if p_row is None:
            continue
        p_dict = _format_profile(p_row, user.username)
        recs, _ = recommend_works_for_user(user.id, limit=3, tag_to_group=tag_to_group)
        p_dict["recommendations"] = recs
        profiles.append(p_dict)

    return {
        "tag_groups": tag_groups,
        "patterns": mined["patterns"],
        "association_rules": mined["association_rules"],
        "profiles": profiles,
        "latest_run": _latest_agent_run(),
        "llm_configured": llm_configured(),
        "today": today().isoformat(),
    }


def get_latest_agent_overview() -> dict[str, Any]:
    """Return full Agent overview for admin_insights.py (lazily initializing if empty)."""
    ensure_agent_ready()
    if db.session().in_transaction():
        return _collect_agent_overview()
    with transaction():
        return _collect_agent_overview()


def _parse_limit(values: dict[str, str], default: int = 20) -> int:
    if "limit" in values:
        return min(positive(values["limit"]), 50)
    if "page_size" in values:
        return min(positive(values["page_size"]), 50)
    return default


def _tag_group_payload(tag_groups: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "id": item["id"],
            "name": item["name"],
            "tags": item["tags"],
            "description": item["description"],
            "source": item["source"],
            "work_count": item.get("work_count", 0),
            "updated_at": item["updated_at"],
        }
        for item in tag_groups
    ]


@bp.get("/tag-groups")
def get_tag_groups() -> Any:
    fields(request.args, set())
    ensure_agent_ready()
    with transaction():
        tag_groups, _ = load_tag_groups()
        mined = mine_tag_patterns()
        return ok(
            {
                "tag_groups": _tag_group_payload(tag_groups),
                "patterns": mined["patterns"],
                "association_rules": mined["association_rules"],
                "latest_run": _latest_agent_run(),
            }
        )


@bp.get("/profile")
def get_profile() -> Any:
    fields(request.args, set())
    with transaction():
        user = require_user()
        user_id = user.id
        username = user.username
    ensure_agent_ready(user_id=user_id)
    with transaction():
        profile = db.session.get(UserProfile, user_id)
        if profile is None:
            return ok(
                {
                    "user_id": user_id,
                    "username": username,
                    "persona_label": "校园探索者",
                    "summary": "尚在探索校园影集阶段，发布或互动后智能体将自动更新画像。",
                    "top_tags": [],
                    "tag_groups": [],
                    "patterns": [],
                    "source": "fallback",
                    "updated_at": iso(now()),
                }
            )
        return ok(_format_profile(profile, username))


@bp.post("/profile/refresh")
@atomic(write=True)
def refresh_profile() -> Any:
    user = require_user()
    empty_body()
    result = run_tag_semantic_agent()
    profile = db.session.get(UserProfile, user.id)
    profile_payload = (
        _format_profile(profile, user.username)
        if profile is not None
        else {
            "user_id": user.id,
            "username": user.username,
            "persona_label": "校园探索者",
            "summary": "尚在探索校园影集阶段。",
            "top_tags": [],
            "tag_groups": [],
            "patterns": [],
            "source": result["engine"],
            "updated_at": iso(now()),
        }
    )
    return ok({"profile": profile_payload, "run": result["run"]})


@bp.get("/feed")
def get_feed() -> Any:
    values = fields(request.args, {"limit", "page", "page_size"})
    limit = _parse_limit(values, default=20)
    with transaction():
        user = optional_user()
        user_id = user.id if user is not None else None
    ensure_agent_ready(user_id=user_id)
    with transaction():
        tag_groups, tag_to_group = load_tag_groups()
        cards, profile_dict = recommend_works_for_user(
            user_id, limit=limit, tag_to_group=tag_to_group
        )
        return ok(
            {
                "mode": "personalized" if user_id is not None else "guest",
                "profile": profile_dict,
                "tag_groups": _tag_group_payload(tag_groups),
                "list": cards,
                "total": len(cards),
            }
        )
