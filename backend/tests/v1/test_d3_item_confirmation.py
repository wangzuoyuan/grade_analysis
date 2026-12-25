"""D3 (#19) automated tests: item confirmation & revision, scope batch confirm,
group-max confirmation, paper-max & whole-paper server-side recheck, unconfirm,
manual item add, stale-version/concurrency/duplicate-submit protection, and the
"unconfirmed items stay out of official statistics" rule.

Uses only synthetic data (manual paper creation + direct ORM score seeding);
no real student records, isolated temporary directories per CI convention.
"""

from __future__ import annotations

from datetime import date

import pytest
from alembic import command
from alembic.config import Config

from app.db.models import SessionLocal
from app.db.workspace_models import (
    AcademicYear,
    ScoreFact,
    TeachingClass,
    TeachingClassMember,
    WorkspaceExamEvent,
    WsPaperItemGroup,
    WsPaperItemScore,
    WsPaperClassImport,
    WsPaperRevisionLog,
    WsPaperScoringItem,
    WsPaperStudentResponse,
    WsPaperVersion,
    WsStudentAlias,
    WsStudentIdentity,
)

API = "/api/v1/teaching/item-analysis"


def _seed_teaching_exam(db, tag: str = ""):
    """Synthetic teaching workspace: 1 class (3 students), 1 exam event.

    tag 用于共享测试库内多次 seed 的唯一化（学年名唯一约束）。"""
    suffix = f"-{tag}" if tag else ""
    ay = AcademicYear(
        name=f"2026-2027{suffix}", start_date=date(2026, 9, 1), end_date=date(2027, 7, 1)
    )
    db.add(ay)
    db.flush()
    c1 = TeachingClass(academic_year_id=ay.id, subject="物理", grade=2, label=f"高二物理D3班{suffix}")
    db.add(c1)
    db.flush()
    ev = WorkspaceExamEvent(academic_year_id=ay.id, grade=2, exam_name=f"高二期中物理D3{suffix}")
    db.add(ev)
    db.flush()
    for sid, name in [("0111", "测试甲"), ("0112", "测试乙"), ("0113", "测试丙")]:
        ident = WsStudentIdentity(data_domain="teaching", display_name=name)
        db.add(ident)
        db.flush()
        db.add(
            WsStudentAlias(
                identity_id=ident.id,
                alias_value=sid,
                data_domain="teaching",
                academic_year_id=ay.id,
                alias_scope=str(ay.id),
            )
        )
        db.add(TeachingClassMember(teaching_class_id=c1.id, identity_id=ident.id, valid_from=date(2026, 9, 1)))
        db.add(
            ScoreFact(
                data_domain="teaching",
                academic_year_id=ay.id,
                subject="物理",
                exam_event_id=ev.id,
                exam_name=ev.exam_name,
                exam_date=date(2026, 11, 20),
                class_ref_id=c1.id,
                identity_id=ident.id,
                score=75.0,
            )
        )
    db.commit()
    return ay.id, ev.id, c1.id


def _create_paper(client, ay_id, c1_id, ev_id, items):
    """papers/create with synthetic entries; returns (paper_version_id, revision)."""
    resp = client.post(
        f"{API}/papers/create",
        json={
            "exam_key": f"event:{ev_id}",
            "teaching_class_id": c1_id,
            "academic_year_id": ay_id,
            "paper_variant": "main",
            "items": items,
        },
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    return data["paper_version_id"], data["revision_counter"]


def _review(client, pv_id, ay_id, c1_id):
    resp = client.get(
        f"{API}/papers/{pv_id}/review?academic_year_id={ay_id}&teaching_class_id={c1_id}"
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _seed_committed_scores(db, pv_id, per_item_scores):
    """Insert committed responses & item scores directly (synthetic; score>max conflict cases).

    per_item_scores: {item_id: [score or None, ...]} one list per synthetic student.
    """
    items = (
        db.query(WsPaperScoringItem)
        .filter(WsPaperScoringItem.paper_version_id == pv_id)
        .all()
    )
    by_item = {it.item_id: it for it in items}
    imp = WsPaperClassImport(
        paper_version_id=pv_id,
        academic_year_id=1,
        exam_event_id=None,
        teaching_class_id=1,
        filename="合成数据.xlsx",
        file_format="xlsx",
        content_digest="synthetic",
        status="confirmed",
    )
    db.add(imp)
    db.flush()
    resp = WsPaperStudentResponse(
        class_import_id=imp.id,
        paper_version_id=pv_id,
        teaching_class_id=1,
        identity_id=None,
        row_index=1,
        student_id_text="0111",
        student_name="测试甲",
        match_status="matched",
        row_status="committed",
    )
    db.add(resp)
    db.flush()
    for item_id, scores in per_item_scores.items():
        for idx, val in enumerate(scores, start=1):
            r = (
                resp
                if idx == 1
                else WsPaperStudentResponse(
                    class_import_id=imp.id,
                    paper_version_id=pv_id,
                    teaching_class_id=1,
                    identity_id=None,
                    row_index=idx,
                    student_id_text=f"011{idx}",
                    student_name=f"测试{idx}",
                    match_status="matched",
                    row_status="committed",
                )
            )
            if idx > 1:
                db.add(r)
                db.flush()
            db.add(
                WsPaperItemScore(
                    response_id=r.id,
                    paper_version_id=pv_id,
                    scoring_item_id=by_item[item_id].id,
                    identity_id=None,
                    score=val,
                    score_status="scored" if (val is not None and val > 0) else ("zero" if val == 0 else "absent"),
                )
            )
    db.commit()


def test_group_eight_two_unknowns_fill_3_5_and_conflicts(client):
    """验收 1：整题 8 分、两问无明细 → 组 8 + 两个未知；补录 3、5 后可逐问统计；
    拒绝 4+5、负分、零满分、超满分冲突；无法确认只保留原值。"""
    db = SessionLocal()
    try:
        ay_id, ev_id, c1_id = _seed_teaching_exam(db, __import__('inspect').currentframe().f_code.co_name)
    finally:
        db.close()

    pv_id, rev = _create_paper(
        client,
        ay_id,
        c1_id,
        ev_id,
        [
            {"source_label": "第8题(1)", "question_no": "8", "sub_no": "1", "group_key": "g8", "group_label": "第8题"},
            {"source_label": "第8题(2)", "question_no": "8", "sub_no": "2", "group_key": "g8"},
        ],
    )
    assert rev == 1

    # 确认组满分 8（评分细则来源）
    r = client.post(
        f"{API}/papers/{pv_id}/groups/confirm",
        json={
            "base_revision": rev,
            "request_id": "req-group-8",
            "groups": [{"group_key": "g8", "max_points": 8, "max_points_source": "rubric", "max_points_evidence": "评分细则第3页"}],
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["results"][0]["status"] == "confirmed"
    rev = r.json()["revision"]

    # 核对页：组 8 + 两个未知（两问满分 null），成员齐全前的核对不做合计要求
    rv = _review(client, pv_id, ay_id, c1_id)
    g8 = next(g for g in rv["groups"] if g["group_key"] == "g8")
    assert g8["max_points"] == 8
    assert g8["member_known_count"] == 0
    assert g8["conflicts"] == []
    members = {it["sub_no"]: it for it in rv["items"]}
    assert members["1"]["max_points"] is None and members["2"]["max_points"] is None

    # 拒绝 4、5（4+5=9 ≠ 8）——保留原值
    r = client.post(
        f"{API}/papers/{pv_id}/items/confirm",
        json={
            "base_revision": rev,
            "items": [
                {"item_id": "I001", "max_points": 4, "max_points_source": "teacher"},
                {"item_id": "I002", "max_points": 5, "max_points_source": "teacher"},
            ],
        },
    )
    assert r.status_code == 200, r.text
    data = r.json()
    assert all(x["status"] == "rejected" for x in data["results"])
    assert {x["code"] for x in data["results"]} == {"group_points_conflict"}
    assert data["confirmed_count"] == 0
    assert data["revision"] > rev  # 未裁定冲突已持久化（核对页展示两处值），版本推进

    # 冲突两处值持久可见：核对页展示「候选满分 vs 已知合计」（保留原值 None）
    rv = _review(client, pv_id, ay_id, c1_id)
    it1 = next(it for it in rv["items"] if it["item_id"] == "I001")
    assert it1["max_points"] is None  # 原值保留
    assert it1["conflicts"], "被拒候选的冲突两处值应展示在核对页"
    assert it1["conflicts"][0]["kind"] == "group_points_conflict"
    assert it1["conflicts"][0]["known_sum"] == 9
    assert it1["conflicts"][0]["group_max"] == 8
    rev = data["revision"]

    # 拒绝负分与零满分
    r = client.post(
        f"{API}/papers/{pv_id}/items/confirm",
        json={"base_revision": rev, "items": [{"item_id": "I001", "max_points": -3, "max_points_source": "teacher"}]},
    )
    assert r.status_code == 200
    assert r.json()["results"][0]["code"] == "invalid_value"
    r = client.post(
        f"{API}/papers/{pv_id}/items/confirm",
        json={"base_revision": rev, "items": [{"item_id": "I001", "max_points": 0, "max_points_source": "teacher"}]},
    )
    assert r.status_code == 200
    assert r.json()["results"][0]["code"] == "invalid_value"

    # 确认缺满分来源被拒（必须记录依据）
    r = client.post(
        f"{API}/papers/{pv_id}/items/confirm",
        json={"base_revision": rev, "items": [{"item_id": "I001", "max_points": 3}]},
    )
    assert r.status_code == 200
    assert r.json()["results"][0]["code"] == "invalid_value"

    # 补录 3、5（一次批量提交，组核对用「本轮新值」）：通过
    r = client.post(
        f"{API}/papers/{pv_id}/items/confirm",
        json={
            "base_revision": rev,
            "items": [
                {"item_id": "I001", "max_points": 3, "max_points_source": "teacher", "max_points_evidence": "教师核实评分细则"},
                {"item_id": "I002", "max_points": 5, "max_points_source": "teacher"},
            ],
        },
    )
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["confirmed_count"] == 2
    rev = data["revision"]

    # 核对页：两问已确认满分、组核对通过（3+5=8）、无冲突
    rv = _review(client, pv_id, ay_id, c1_id)
    g8 = next(g for g in rv["groups"] if g["group_key"] == "g8")
    assert g8["member_known_count"] == 2
    assert g8["member_known_max_sum"] == 8
    assert g8["conflicts"] == []
    assert rv["summary"]["confirmed_items"] == 2

    # 超满分冲突：导入的实得分 9 > 满分 8 → 拒绝该项确认（两处值保留）
    db = SessionLocal()
    try:
        _seed_committed_scores(db, pv_id, {"I002": [9.0]})
    finally:
        db.close()
    rv = _review(client, pv_id, ay_id, c1_id)
    item2 = next(it for it in rv["items"] if it["item_id"] == "I002")
    assert item2["conflicts"], "核对页应展示实得分超满分冲突"
    assert any(c["kind"] == "score_vs_max" for c in item2["conflicts"])


def test_range_batch_confirm_1_to_7_with_exception_and_official_stats(client):
    """验收 2：第 1–7 题每题 3 分按范围批量确认、例外单改；第 8 题未确认不进正式统计。"""
    db = SessionLocal()
    try:
        ay_id, ev_id, c1_id = _seed_teaching_exam(db, __import__('inspect').currentframe().f_code.co_name)
    finally:
        db.close()

    items = [
        {"source_label": f"第{q}题", "question_no": str(q), "sub_no": None}
        for q in range(1, 9)
    ]
    pv_id, rev = _create_paper(client, ay_id, c1_id, ev_id, items)

    # 范围批量：1..7 每题 3 分（统一说明作为依据）
    r = client.post(
        f"{API}/papers/{pv_id}/items/confirm",
        json={
            "base_revision": rev,
            "scope": {"question_no_from": "1", "question_no_to": "7"},
            "defaults": {
                "max_points": 3,
                "max_points_source": "teacher",
                "max_points_evidence": "教研组统一说明：第1-7题每题3分",
            },
        },
    )
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["confirmed_count"] == 7
    rev = data["revision"]

    # 例外单改：第 7 题 5 分
    r = client.post(
        f"{API}/papers/{pv_id}/items/confirm",
        json={"base_revision": rev, "items": [{"item_id": "I007", "max_points": 5, "max_points_source": "paper", "max_points_evidence": "卷面印制"}]},
    )
    assert r.status_code == 200
    assert r.json()["results"][0]["status"] == "confirmed"
    assert r.json()["results"][0]["was_revision"] is True
    rev = r.json()["revision"]

    rv = _review(client, pv_id, ay_id, c1_id)
    by_q = {it["question_no"]: it for it in rv["items"]}
    for q in range(1, 7):
        assert by_q[str(q)]["max_points"] == 3
        assert by_q[str(q)]["review_status"] == "confirmed"
    assert by_q["7"]["max_points"] == 5
    assert by_q["8"]["max_points"] is None
    assert by_q["8"]["review_status"] == "draft"

    # 正式统计口径：confirmed_only 只含已确认项（未确认项不进入正式统计）
    ov = client.get(
        f"{API}/overview?exam_key=event:{ev_id}&academic_year_id={ay_id}&teaching_class_id={c1_id}&confirmed_only=true"
    )
    assert ov.status_code == 200
    ov_items = ov.json()["items"]
    assert len(ov_items) == 7
    assert all(it["review_status"] == "confirmed" for it in ov_items)
    assert all(it["max_points"] is not None for it in ov_items)
    # 默认视图保持全部（向后兼容 D2 行为）
    ov_all = client.get(
        f"{API}/overview?exam_key=event:{ev_id}&academic_year_id={ay_id}&teaching_class_id={c1_id}"
    )
    assert len(ov_all.json()["items"]) == 8

    # 全卷总分：第 8 题满分未知 → 不可核对 → 不硬凑、跳过原因说明后允许确认
    r = client.post(
        f"{API}/papers/{pv_id}/paper-max/confirm",
        json={"base_revision": rev, "paper_max": 25, "source": "official", "evidence": "卷面首行印制"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["success"] is True
    assert body["verifiable"] is False
    assert "未知" in body["skip_reason"]
    rev = body["revision"]

    # 补录第 8 题 2 分后全部齐全：合计 3*6+5+2=25；提交 24 → 拒绝（两处值保留）、25 → 可核对通过
    r = client.post(
        f"{API}/papers/{pv_id}/items/confirm",
        json={"base_revision": rev, "items": [{"item_id": "I008", "max_points": 2, "max_points_source": "teacher"}]},
    )
    assert r.status_code == 200
    rev = r.json()["revision"]
    r = client.post(
        f"{API}/papers/{pv_id}/paper-max/confirm",
        json={"base_revision": rev, "paper_max": 24, "source": "official"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["success"] is False and body["code"] == "total_mismatch"
    assert body["computed_total"] == 25 and body["paper_max"] == 24
    r = client.post(
        f"{API}/papers/{pv_id}/paper-max/confirm",
        json={"base_revision": rev, "paper_max": 25, "source": "official", "evidence": "卷面首行印制"},
    )
    assert r.status_code == 200
    assert r.json()["success"] is True
    assert r.json()["verifiable"] is True
    rev = r.json()["revision"]

    # 整卷确认：服务端复核通过（全部 8 项已确认）
    r = client.post(
        f"{API}/papers/{pv_id}/confirm-paper",
        json={"base_revision": rev},
    )
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["success"] is True and data["status"] == "confirmed"
    assert data["confirmed_items"] == 8 and data["pending_items"] == 0
    assert data["warning"] is None
    assert data["verifiable_total"] is True and data["computed_total"] == 25


def test_stale_version_concurrent_and_duplicate_submit_protection(client):
    """验收 3：错版本、并发修改和重复提交均有保护。"""
    db = SessionLocal()
    try:
        ay_id, ev_id, c1_id = _seed_teaching_exam(db, __import__('inspect').currentframe().f_code.co_name)
    finally:
        db.close()
    pv_id, rev = _create_paper(
        client, ay_id, c1_id, ev_id, [{"source_label": "第1题", "question_no": "1"}]
    )

    # 错版本（过期 base_revision）→ 409
    r = client.post(
        f"{API}/papers/{pv_id}/items/confirm",
        json={"base_revision": rev + 99, "items": [{"item_id": "I001", "max_points": 3, "max_points_source": "teacher"}]},
    )
    assert r.status_code == 409, r.text
    assert r.json()["error"] == "link_version_conflict"

    # 并发模拟：同 base_revision 的两个请求——第二个条件更新不命中 → 409
    payload = {
        "base_revision": rev,
        "items": [{"item_id": "I001", "max_points": 3, "max_points_source": "teacher"}],
    }
    r1 = client.post(f"{API}/papers/{pv_id}/items/confirm", json=payload)
    assert r1.status_code == 200 and r1.json()["confirmed_count"] == 1
    r2 = client.post(f"{API}/papers/{pv_id}/items/confirm", json=dict(payload))
    assert r2.status_code == 409, r2.text

    # 重复提交：同 request_id 再次提交 → 409（不产生第二条修订）
    r = client.post(
        f"{API}/papers/{pv_id}/items/confirm",
        json={
            "base_revision": rev + 1,
            "request_id": "dup-req-1",
            "items": [{"item_id": "I001", "max_points": 4, "max_points_source": "teacher"}],
        },
    )
    assert r.status_code == 200
    dup = client.post(
        f"{API}/papers/{pv_id}/items/confirm",
        json={
            "base_revision": rev + 1,
            "request_id": "dup-req-1",
            "items": [{"item_id": "I001", "max_points": 4, "max_points_source": "teacher"}],
        },
    )
    assert dup.status_code == 409, dup.text
    db = SessionLocal()
    try:
        n = (
            db.query(WsPaperRevisionLog)
            .filter(WsPaperRevisionLog.paper_version_id == pv_id)
            .count()
        )
    finally:
        db.close()
    assert n == 3  # paper_created + item_confirmed + item_revised；重复提交未追加


def test_revision_keeps_source_and_old_kp_not_silently_overwritten(client):
    """修订保留来源与版本；知识点旧数据不静默覆盖（缺省保留、显式 null 才清空）。"""
    db = SessionLocal()
    try:
        ay_id, ev_id, c1_id = _seed_teaching_exam(db, __import__('inspect').currentframe().f_code.co_name)
    finally:
        db.close()
    pv_id, rev = _create_paper(
        client, ay_id, c1_id, ev_id, [{"source_label": "第2题", "question_no": "2"}]
    )

    r = client.post(
        f"{API}/papers/{pv_id}/items/confirm",
        json={
            "base_revision": rev,
            "items": [
                {
                    "item_id": "I001",
                    "max_points": 3,
                    "max_points_source": "rubric",
                    "max_points_evidence": "评分细则p2",
                    "primary_kp": "牛顿第二定律",
                    "secondary_kps": ["受力分析"],
                }
            ],
        },
    )
    assert r.status_code == 200
    rev = r.json()["revision"]

    # 修订：只改满分与证据，不带考点字段 → 考点保留（不静默覆盖）
    r = client.post(
        f"{API}/papers/{pv_id}/items/confirm",
        json={
            "base_revision": rev,
            "items": [{"item_id": "I001", "max_points": 4, "max_points_evidence": "评分细则p2（修订）"}],
        },
    )
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["results"][0]["was_revision"] is True
    assert data["results"][0]["confirm_seq"] == 2
    assert data["stats_refresh_needed"] is True  # 修订通知统计刷新
    rev = data["revision"]

    rv = _review(client, pv_id, ay_id, c1_id)
    it = rv["items"][0]
    assert it["max_points"] == 4
    assert it["primary_kp"] == "牛顿第二定律"
    assert it["secondary_kps"] == ["受力分析"]
    assert it["max_points_source"] == "rubric"  # 来源保留
    assert it["confirm_seq"] == 2
    assert rv["paper_version"]["stats_stale"] is True

    # 修订日志保留 old/new（来源与版本可追溯）
    db = SessionLocal()
    try:
        logs = (
            db.query(WsPaperRevisionLog)
            .filter(WsPaperRevisionLog.paper_version_id == pv_id)
            .order_by(WsPaperRevisionLog.id)
            .all()
        )
    finally:
        db.close()
    assert [lg.action for lg in logs] == ["paper_created", "item_confirmed", "item_revised"]
    revised = logs[-1].detail_json
    assert revised["old"]["max_points"] == 3
    assert revised["new"]["max_points"] == 4

    # 显式 null 才清空考点（答案/考点可空）
    r = client.post(
        f"{API}/papers/{pv_id}/items/confirm",
        json={"base_revision": rev, "items": [{"item_id": "I001", "primary_kp": None}]},
    )
    assert r.status_code == 200
    rv = _review(client, pv_id, ay_id, c1_id)
    assert rv["items"][0]["primary_kp"] is None


def test_no_answer_can_confirm_points_and_knowledge(client):
    """验收 3：无答案仍可确认分值与考点（reference_answer 全程为空）。"""
    db = SessionLocal()
    try:
        ay_id, ev_id, c1_id = _seed_teaching_exam(db, __import__('inspect').currentframe().f_code.co_name)
    finally:
        db.close()
    pv_id, rev = _create_paper(
        client, ay_id, c1_id, ev_id, [{"source_label": "第3题", "question_no": "3"}]
    )
    r = client.post(
        f"{API}/papers/{pv_id}/items/confirm",
        json={
            "base_revision": rev,
            "items": [
                {"item_id": "I001", "max_points": 6, "max_points_source": "rubric", "primary_kp": "带电粒子在磁场中的运动"}
            ],
        },
    )
    assert r.status_code == 200, r.text
    rv = _review(client, pv_id, ay_id, c1_id)
    it = rv["items"][0]
    assert it["review_status"] == "confirmed"
    assert it["max_points"] == 6
    assert it["reference_answer"] is None  # 无答案不阻塞分值/考点确认
    assert it["primary_kp"] == "带电粒子在磁场中的运动"


def test_confirm_paper_requires_confirmed_item_and_rechecks(client):
    """整卷确认：无已确认项拒绝；每个原分只计一次（组重叠拒绝）；特殊计分不硬凑。"""
    db = SessionLocal()
    try:
        ay_id, ev_id, c1_id = _seed_teaching_exam(db, __import__('inspect').currentframe().f_code.co_name)
    finally:
        db.close()
    pv_id, rev = _create_paper(
        client,
        ay_id,
        c1_id,
        ev_id,
        [
            {"source_label": "第1题", "question_no": "1"},
            {"source_label": "第2题", "question_no": "2"},
            {"source_label": "附加题(加分)", "question_no": "21", "scoring_mode": "bonus"},
        ],
    )

    # 无已确认项 → 422
    r = client.post(f"{API}/papers/{pv_id}/confirm-paper", json={"base_revision": rev})
    assert r.status_code == 422

    # 确认两道必做题 + 加分题
    r = client.post(
        f"{API}/papers/{pv_id}/items/confirm",
        json={
            "base_revision": rev,
            "items": [
                {"item_id": "I001", "max_points": 3, "max_points_source": "teacher"},
                {"item_id": "I002", "max_points": 5, "max_points_source": "teacher"},
                {"item_id": "I003", "max_points": 2, "max_points_source": "teacher"},
            ],
        },
    )
    assert r.status_code == 200
    rev = r.json()["revision"]

    # 全卷总分：存在 bonus → 跳过核对（不硬凑）但允许确认
    r = client.post(
        f"{API}/papers/{pv_id}/paper-max/confirm",
        json={"base_revision": rev, "paper_max": 10, "source": "official"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["success"] is True
    assert body["verifiable"] is False
    assert "bonus" in body["skip_reason"] or "加分" in body["skip_reason"]
    rev = body["revision"]

    # 整卷确认通过
    r = client.post(f"{API}/papers/{pv_id}/confirm-paper", json={"base_revision": rev})
    assert r.status_code == 200, r.text
    assert r.json()["success"] is True

    # 组重叠保护：把第 1 题同时放进两个组会被整卷复核拒绝
    db = SessionLocal()
    try:
        pv = db.get(WsPaperVersion, pv_id)
        pv.status = "draft"
        rev = pv.revision_counter
        db.add(
            WsPaperItemGroup(
                paper_version_id=pv_id,
                group_key="gdup",
                group_label="重复组",
                member_item_ids=["I001", "I002"],
            )
        )
        db.add(
            WsPaperItemGroup(
                paper_version_id=pv_id,
                group_key="gdup2",
                group_label="重叠组",
                member_item_ids=["I002"],
            )
        )
        db.commit()
    finally:
        db.close()
    r = client.post(f"{API}/papers/{pv_id}/confirm-paper", json={"base_revision": rev})
    assert r.status_code == 200
    body = r.json()
    assert body["success"] is False
    assert any(p["code"] == "group_overlap" for p in body["problems"])


def test_unconfirm_restores_draft_and_cascades_paper(client):
    """撤销已确认项回 draft（值保留）；整卷确认随之失效并通知统计刷新。"""
    db = SessionLocal()
    try:
        ay_id, ev_id, c1_id = _seed_teaching_exam(db, __import__('inspect').currentframe().f_code.co_name)
    finally:
        db.close()
    pv_id, rev = _create_paper(
        client, ay_id, c1_id, ev_id, [{"source_label": "第4题", "question_no": "4"}]
    )
    r = client.post(
        f"{API}/papers/{pv_id}/items/confirm",
        json={"base_revision": rev, "items": [{"item_id": "I001", "max_points": 3, "max_points_source": "teacher", "primary_kp": "机械能守恒"}]},
    )
    rev = r.json()["revision"]
    r = client.post(f"{API}/papers/{pv_id}/confirm-paper", json={"base_revision": rev})
    assert r.status_code == 200
    rev = r.json()["revision"]

    # 撤销该项：整卷确认级联失效，分值保留（回 draft 可再次确认）
    r = client.post(
        f"{API}/papers/{pv_id}/unconfirm",
        json={"base_revision": rev, "item_ids": ["I001"], "reason": "录错满分"},
    )
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["unconfirmed_item_ids"] == ["I001"]
    assert data["paper_status"] == "draft"
    assert data["stats_refresh_needed"] is True
    rev = data["revision"]

    rv = _review(client, pv_id, ay_id, c1_id)
    it = rv["items"][0]
    assert it["review_status"] == "draft"
    assert it["max_points"] == 3  # 值保留
    assert it["primary_kp"] == "机械能守恒"
    assert rv["paper_version"]["status"] == "draft"
    assert rv["paper_version"]["stats_stale"] is True

    # 再次确认走修订序号
    r = client.post(
        f"{API}/papers/{pv_id}/items/confirm",
        json={"base_revision": rev, "items": [{"item_id": "I001", "max_points": 4, "max_points_source": "teacher"}]},
    )
    assert r.status_code == 200
    assert r.json()["results"][0]["confirm_seq"] == 2


def test_create_paper_then_bind_scores_and_manual_add(client):
    """开发步骤 1/2：先建卷标注再绑定成绩（复用同卷标注导入）；手工补录计分项。"""
    db = SessionLocal()
    try:
        ay_id, ev_id, c1_id = _seed_teaching_exam(db, __import__('inspect').currentframe().f_code.co_name)
    finally:
        db.close()

    # 1. 先建卷：第 1 题（含作答对提示由导入列匹配）+ 手工组
    pv_id, rev = _create_paper(
        client,
        ay_id,
        c1_id,
        ev_id,
        [
            {"source_label": "第1题", "question_no": "1", "question_type": "choice", "reference_answer": "A", "answer_source": "paper"},
            {"source_label": "第9题(1)", "question_no": "9", "sub_no": "1", "group_key": "g9", "group_label": "第9题"},
        ],
    )
    r = client.post(
        f"{API}/papers/{pv_id}/items/confirm",
        json={"base_revision": rev, "items": [{"item_id": "I001", "max_points": 3, "max_points_source": "official"}]},
    )
    assert r.status_code == 200

    # 2. 手工补录第 9 题(2) 归入组 g9
    r = client.post(
        f"{API}/papers/{pv_id}/items/manual",
        json={
            "base_revision": r.json()["revision"],
            "item": {"source_label": "第9题(2)", "question_no": "9", "sub_no": "2", "group_key": "g9"},
        },
    )
    assert r.status_code == 200, r.text
    manual_id = r.json()["item_id"]
    assert manual_id.startswith("manual_")

    # 补录到不存在的组 → 404
    r = client.post(
        f"{API}/papers/{pv_id}/items/manual",
        json={
            "base_revision": r.json()["revision"],
            "item": {"source_label": "第10题", "question_no": "10", "group_key": "nope"},
        },
    )
    assert r.status_code == 404

    # 3. 绑定成绩：D2 导入复用该卷（列名「第1题」「第9题(1)」按标签映射）
    import io

    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["学号", "姓名", "总分", "第1题", "第9题(1)"])
    ws.append(["0111", "测试甲", 6, 3, 3])
    ws.append(["0112", "测试乙", 5, 2, 3])
    buf = io.BytesIO()
    wb.save(buf)
    resp = client.post(
        f"{API}/preview",
        data={
            "exam_key": f"event:{ev_id}",
            "teaching_class_id": str(c1_id),
            "academic_year_id": str(ay_id),
            "reuse_paper_version_id": str(pv_id),
        },
        files={"file": ("绑定成绩.xlsx", buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert resp.status_code == 200, resp.text
    reuse = resp.json()["reuse_info"]
    assert reuse["mapped_count"] >= 2
    conf = client.post(f"{API}/confirm", json={"token": resp.json()["token"]})
    assert conf.status_code == 200
    assert conf.json()["paper_version_id"] == pv_id

    # 4. 核对页确认补录项满分（组 9(1)=3 已知、9(2)=2 → 合计 5 与组核对通过）
    rv = _review(client, pv_id, ay_id, c1_id)
    rev = rv["paper_version"]["revision_counter"]
    assert any(it["item_id"] == manual_id for it in rv["items"])
    g9 = next(g for g in rv["groups"] if g["group_key"] == "g9")
    assert manual_id in g9["member_item_ids"]
    r = client.post(
        f"{API}/papers/{pv_id}/items/confirm",
        json={
            "base_revision": rev,
            "items": [{"item_id": manual_id, "max_points": 2, "max_points_source": "rubric", "max_points_evidence": "评分细则p4"}],
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["results"][0]["status"] == "confirmed"

    # 已绑定成绩的确认项有逐问统计（先建卷标注 → 绑定成绩 → 逐问统计闭环）
    rv = _review(client, pv_id, ay_id, c1_id)
    it1 = next(it for it in rv["items"] if it["item_id"] == "I001")
    assert it1["stats"]["valid_count"] == 2
    assert it1["stats"]["max_observed"] == 3
    manual_row = next(it for it in rv["items"] if it["item_id"] == manual_id)
    assert manual_row["stats"]["valid_count"] == 0  # 手工项无逐人分数（留空）


def test_paper_max_zero_or_negative_rejected(client):
    """零满分/负分/NaN 全卷总分与单项一致拒绝。"""
    db = SessionLocal()
    try:
        ay_id, ev_id, c1_id = _seed_teaching_exam(db, __import__('inspect').currentframe().f_code.co_name)
    finally:
        db.close()
    pv_id, rev = _create_paper(client, ay_id, c1_id, ev_id, [{"source_label": "第5题", "question_no": "5"}])
    for bad in (0, -10):
        r = client.post(
            f"{API}/papers/{pv_id}/paper-max/confirm",
            json={"base_revision": rev, "paper_max": bad, "source": "official"},
        )
        assert r.status_code == 422, f"paper_max={bad}"
    # 非法来源枚举
    r = client.post(
        f"{API}/papers/{pv_id}/paper-max/confirm",
        json={"base_revision": rev, "paper_max": 100, "source": "guessed_from_max"},
    )
    assert r.status_code == 422
    # 越权：不传班级上下文也能通过 _teaching_ctx，但伪造他人学年试卷必须 404
    r = client.get(f"{API}/papers/999999/review?academic_year_id={ay_id}")
    assert r.status_code == 404


def test_revision_breaking_paper_total_unconfirms_paper_and_reconfirm_flow(client):
    """P1 回归：已确认整卷后修订分值造成总分冲突，必须自动撤销整卷确认、清空确认时间并支持修正后重新确认。"""
    db = SessionLocal()
    try:
        ay_id, cls_id, ev_id = _seed_teaching_exam(db, tag="p1-reconfirm")
    finally:
        db.close()

    # 1. 创建单题卷
    r = client.post(
        f"{API}/papers/create",
        json={
            "academic_year_id": ay_id,
            "teaching_class_id": cls_id,
            "exam_key": f"ev:{ev_id}",
            "items": [{"source_label": "第1题", "question_no": "1"}],
        },
    )
    assert r.status_code == 200, r.text
    pv_id = r.json()["paper_version_id"]
    init_review = _review(client, pv_id, ay_id, cls_id)
    rev = init_review["paper_version"]["revision_counter"]
    item_id = init_review["items"][0]["item_id"]

    # 2. 确认题目 3 分、全卷总分 3 分、整卷确认
    r = client.post(
        f"{API}/papers/{pv_id}/items/confirm",
        json={
            "base_revision": rev,
            "items": [{"item_id": item_id, "max_points": 3, "max_points_source": "paper"}],
        },
    )
    assert r.status_code == 200, r.text
    rev = r.json()["revision"]

    r = client.post(
        f"{API}/papers/{pv_id}/paper-max/confirm",
        json={"base_revision": rev, "paper_max": 3, "source": "paper"},
    )
    assert r.status_code == 200 and r.json()["success"] is True, r.text
    rev = r.json()["revision"]

    r = client.post(f"{API}/papers/{pv_id}/confirm-paper", json={"base_revision": rev})
    assert r.status_code == 200 and r.json()["success"] is True, r.text
    assert r.json()["status"] == "confirmed"
    rev = r.json()["revision"]

    # 3. 以最新 revision 将该题改为 4 分（破坏与卷面 3 分的一致性）
    r = client.post(
        f"{API}/papers/{pv_id}/items/confirm",
        json={
            "base_revision": rev,
            "items": [{"item_id": item_id, "max_points": 4, "max_points_source": "teacher"}],
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["paper_status"] == "draft"
    assert body["paper_unconfirmed"] is True
    assert body["paper_recheck_warning"]
    assert any(p["code"] == "total_mismatch" for p in body["paper_problems"])
    rev = body["revision"]

    # 4. 核对页反映整卷已回 draft、confirmed_at 清空、computed_total=4 且 paper_max_match=False
    review = _review(client, pv_id, ay_id, cls_id)
    assert review["paper_version"]["status"] == "draft"
    assert review["paper_version"]["confirmed_at"] is None
    assert review["summary"]["computed_total"] == 4
    assert review["summary"]["paper_max_match"] is False
    db = SessionLocal()
    try:
        logs = (
            db.query(WsPaperRevisionLog)
            .filter(WsPaperRevisionLog.paper_version_id == pv_id)
            .all()
        )
        assert any(
            log.action == "paper_unconfirmed" and (log.detail_json or {}).get("cascade") is True
            for log in logs
        )
    finally:
        db.close()

    # 5. 未修正前再次整卷确认应被拒绝（total_mismatch）
    r = client.post(f"{API}/papers/{pv_id}/confirm-paper", json={"base_revision": rev})
    assert r.status_code == 200 and r.json()["success"] is False
    assert any(p["code"] == "total_mismatch" for p in r.json()["problems"])

    # 6. 修订全卷总分为 4 分后重新整卷确认成功
    r = client.post(
        f"{API}/papers/{pv_id}/paper-max/confirm",
        json={"base_revision": rev, "paper_max": 4, "source": "teacher"},
    )
    assert r.status_code == 200 and r.json()["success"] is True, r.text
    rev = r.json()["revision"]

    r = client.post(f"{API}/papers/{pv_id}/confirm-paper", json={"base_revision": rev})
    assert r.status_code == 200 and r.json()["success"] is True, r.text
    assert r.json()["status"] == "confirmed"

    review_after = _review(client, pv_id, ay_id, cls_id)
    assert review_after["paper_version"]["status"] == "confirmed"
    assert review_after["paper_version"]["confirmed_at"] is not None
    assert review_after["summary"]["computed_total"] == 4
    assert review_after["summary"]["paper_max_match"] is True


def test_alembic_0026_to_0027_upgrade_and_downgrade():
    """旧库（0026，含 D2 试卷表但无确认字段）升级到 0027 补列；降级回 0026 幂等。

    旧行新列取 NULL / server_default（revision_counter=1、confirm_seq=0、
    stats_stale=0、scoring_mode='regular'），既有数据语义不变。
    """
    import os

    from sqlalchemy import inspect, text

    from app.db.schema import ALEMBIC_HEAD, ensure_app_schema

    ensure_app_schema()
    backend_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    cfg = Config(os.path.join(backend_dir, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(backend_dir, "alembic"))

    # 共享测试库的 isolated_module_schema 只按 head 形态 create_all 业务表、
    # 保留 alembic_version 账本；若前置迁移测试模块把账本留在非 head（如 D2
    # 迁移测试旧版停在 0026），先把账本对齐到 head（表形态已是 head），避免
    # head 迁移被重放到已含新列的表上报 duplicate column。
    from app.db.models import engine as _engine0

    with _engine0.connect() as conn:
        current = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
    if current != ALEMBIC_HEAD:
        command.stamp(cfg, ALEMBIC_HEAD)

    # 造一行 0026 形态的旧行（先降到 0026 再用 raw SQL 插数模拟旧库——
    # 当前 ORM 模型已含 0027 新列，降级库必须绕过 ORM）
    command.downgrade(cfg, "0026")
    from app.db.models import engine as _engine

    with _engine.begin() as conn:
        ay_id = conn.execute(
            text(
                "INSERT INTO academic_year (name, start_date, end_date) VALUES ('2025-2026-mig-d3', '2025-09-01', '2026-07-01')"
            )
        ).lastrowid
        old_pv_id = conn.execute(
            text(
                "INSERT INTO ws_paper_version (academic_year_id, exam_event_id, exam_name, subject, paper_variant, version_no, status) "
                "VALUES (:ay, NULL, '旧库试卷D3', '物理', 'main', 1, 'draft')"
            ),
            {"ay": ay_id},
        ).lastrowid
        conn.execute(
            text(
                "INSERT INTO ws_paper_scoring_item (paper_version_id, item_id, col_key, source_col_index, source_label, sort_order) "
                "VALUES (:pv, 'item_001', 'c4_D', 4, '第1题', 1)"
            ),
            {"pv": old_pv_id},
        )

    command.upgrade(cfg, "0027")
    db = SessionLocal()
    try:
        pv = db.get(WsPaperVersion, old_pv_id)
        assert pv.revision_counter == 1  # server_default
        assert pv.stats_stale == 0
        assert pv.paper_max_source is None
        it = db.query(WsPaperScoringItem).filter(WsPaperScoringItem.paper_version_id == old_pv_id).first()
        assert it.confirm_seq == 0
        assert it.scoring_mode == "regular"
        assert it.reference_answer is None and it.question_type is None
        assert it.review_status == "draft"  # 既有值未被改写
        assert it.max_points is None
    finally:
        db.close()

    cols = {c["name"] for c in inspect(__import__("app.db.models", fromlist=["engine"]).engine).get_columns("ws_paper_scoring_item")}
    assert {"scoring_mode", "question_type", "reference_answer", "confirm_seq", "conflict_json"} <= cols

    # 降级回 0026 再升回来（幂等）；结束时账本必须停在 head，
    # 防止后续测试模块 create_all（head 形态）与账本脱节
    command.downgrade(cfg, "0026")
    command.upgrade(cfg, ALEMBIC_HEAD)
    with __import__("app.db.models", fromlist=["engine"]).engine.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == ALEMBIC_HEAD
