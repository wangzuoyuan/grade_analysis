"""D7 (#23) automated tests: cross-exam knowledge point catalog, aliases, homonyms,
traceable merges/revisions, manual confirmation, 7-state matrix distinction,
no-double-count secondary tags, requirement comparability, max-points revision,
class/student drill-down, E3 handoff, permission isolation, and 0029->0030 migration.

All test data is 100% synthetic in isolated temporary directories.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

from app.db.models import SessionLocal
from app.db.workspace_models import (
    AcademicYear,
    ScoreFact,
    TeachingClass,
    TeachingClassMember,
    WorkspaceExamEvent,
    WsAttentionQueueAction,
    WsInterventionTarget,
    WsPaperClassImport,
    WsPaperItemScore,
    WsPaperScoringItem,
    WsPaperStudentResponse,
    WsPaperVersion,
    WsStudentIdentity,
)

API = "/api/v1/teaching/kp-tracking"


def _seed_workspace_three_exams(db, tag: str):
    """Seed synthetic teaching workspace: 1 class (3 students), 3 exams on distinct dates."""
    ay = AcademicYear(
        name=f"2026-2027-D7-{tag}",
        start_date=date(2026, 9, 1),
        end_date=date(2027, 7, 1),
    )
    db.add(ay)
    db.flush()

    tc = TeachingClass(
        academic_year_id=ay.id,
        subject="物理",
        grade=2,
        label=f"高二物理D7班-{tag}",
    )
    db.add(tc)
    db.flush()

    students = []
    for name in (f"合成甲-{tag}", f"合成乙-{tag}", f"合成丙-{tag}"):
        ident = WsStudentIdentity(data_domain="teaching", display_name=name)
        db.add(ident)
        db.flush()
        db.add(
            TeachingClassMember(
                teaching_class_id=tc.id,
                identity_id=ident.id,
                valid_from=date(2026, 9, 1),
            )
        )
        students.append(ident.id)

    # Extra student outside this class (different class in another year) for isolation test
    other_ident = WsStudentIdentity(data_domain="teaching", display_name=f"外部学生-{tag}")
    db.add(other_ident)
    db.flush()

    exams_spec = [
        ("第一次月考", date(2026, 10, 10)),
        ("第二次月考", date(2026, 11, 10)),
        ("第三次月考", date(2026, 12, 15)),
    ]
    events = []
    for ex_name, ex_date in exams_spec:
        ev = WorkspaceExamEvent(
            academic_year_id=ay.id,
            grade=2,
            exam_name=f"{ex_name}-{tag}",
        )
        db.add(ev)
        db.flush()
        for sid in students:
            db.add(
                ScoreFact(
                    data_domain="teaching",
                    academic_year_id=ay.id,
                    subject="物理",
                    exam_event_id=ev.id,
                    exam_name=ev.exam_name,
                    exam_date=ex_date,
                    class_ref_id=tc.id,
                    identity_id=sid,
                    score=80.0,
                )
            )
        events.append((ev.id, ev.exam_name, ex_date))

    db.commit()
    return {
        "ay_id": ay.id,
        "tc_id": tc.id,
        "students": students,
        "other_student_id": other_ident.id,
        "events": events,
    }


def _seed_paper_with_scores(
    db,
    *,
    ay_id: int,
    tc_id: int,
    ev_id: int,
    exam_name: str,
    exam_date: date,
    items_spec: list[dict],
    student_scores: dict[int, dict[str, tuple[str, float | None, str | None]]],
    absent_students: set[int] | None = None,
):
    """Create a WsPaperVersion + WsPaperScoringItems + confirmed class import & item scores."""
    pv = WsPaperVersion(
        academic_year_id=ay_id,
        exam_event_id=ev_id,
        exam_name=exam_name,
        exam_date=exam_date,
        subject="物理",
        paper_variant="main",
        status="confirmed",
    )
    db.add(pv)
    db.flush()

    item_map: dict[str, WsPaperScoringItem] = {}
    for idx, spec in enumerate(items_spec):
        it = WsPaperScoringItem(
            paper_version_id=pv.id,
            item_id=spec["item_id"],
            col_key=f"col_{idx + 1}",
            source_col_index=idx + 1,
            source_label=spec.get("source_label", f"第{spec['question_no']}题"),
            question_no=spec.get("question_no"),
            sub_no=spec.get("sub_no"),
            paper_path=spec.get("paper_path", f"p1/Q{spec.get('question_no')}"),
            question_type=spec.get("question_type", "计算题"),
            scoring_mode=spec.get("scoring_mode", "regular"),
            max_points=spec.get("max_points"),
            max_points_source=spec.get("max_points_source", "paper"),
            max_points_evidence=spec.get("max_points_evidence", "卷面标注"),
            review_status=spec.get("review_status", "confirmed"),
            confirm_seq=1 if spec.get("review_status", "confirmed") == "confirmed" else 0,
            sort_order=idx + 1,
        )
        db.add(it)
        db.flush()
        item_map[it.item_id] = it

    if student_scores:
        ci = WsPaperClassImport(
            paper_version_id=pv.id,
            academic_year_id=ay_id,
            exam_event_id=ev_id,
            teaching_class_id=tc_id,
            filename=f"{exam_name}.xlsx",
            file_format="xlsx",
            content_digest=f"digest-{pv.id}",
            status="confirmed",
        )
        db.add(ci)
        db.flush()

        absent_set = absent_students or set()
        for ridx, (sid, per_item) in enumerate(student_scores.items(), start=1):
            is_abs = sid in absent_set
            resp = WsPaperStudentResponse(
                class_import_id=ci.id,
                paper_version_id=pv.id,
                teaching_class_id=tc_id,
                identity_id=sid,
                row_index=ridx,
                match_status="absent" if is_abs else "matched",
                row_status="committed",
            )
            db.add(resp)
            db.flush()
            for item_key, (st, val, ans) in per_item.items():
                sc_item = item_map[item_key]
                db.add(
                    WsPaperItemScore(
                        response_id=resp.id,
                        paper_version_id=pv.id,
                        scoring_item_id=sc_item.id,
                        identity_id=sid,
                        score=val,
                        score_status=st,
                        raw_answer=ans,
                    )
                )

    db.commit()
    return pv.id, {k: v.id for k, v in item_map.items()}


def test_cross_exam_momentum_gap_and_same_qno_not_linked(client):
    """验收 1：第一次第 12 题考动量守恒，第二次未考，第三次第 5 题再考；
    能跨场查到第一次且第二次是 not_tested 而非 0；仅题号相同（第三次第 12 题）绝不关联。"""
    db = SessionLocal()
    try:
        ws = _seed_workspace_three_exams(db, "ac1")
        s1, s2, s3 = ws["students"]
        (ev1, n1, d1), (ev2, n2, d2), (ev3, n3, d3) = ws["events"]

        pv1, items1 = _seed_paper_with_scores(
            db,
            ay_id=ws["ay_id"],
            tc_id=ws["tc_id"],
            ev_id=ev1,
            exam_name=n1,
            exam_date=d1,
            items_spec=[
                {"item_id": "q12", "question_no": "12", "question_type": "计算题", "max_points": 10.0},
            ],
            student_scores={
                s1: {"q12": ("scored", 6.0, None)},
                s2: {"q12": ("scored", 8.0, None)},
                s3: {"q12": ("zero", 0.0, None)},
            },
        )
        pv2, items2 = _seed_paper_with_scores(
            db,
            ay_id=ws["ay_id"],
            tc_id=ws["tc_id"],
            ev_id=ev2,
            exam_name=n2,
            exam_date=d2,
            items_spec=[
                {"item_id": "q8", "question_no": "8", "question_type": "计算题", "max_points": 10.0},
            ],
            student_scores={
                s1: {"q8": ("scored", 9.0, None)},
                s2: {"q8": ("scored", 7.0, None)},
                s3: {"q8": ("scored", 5.0, None)},
            },
        )
        pv3, items3 = _seed_paper_with_scores(
            db,
            ay_id=ws["ay_id"],
            tc_id=ws["tc_id"],
            ev_id=ev3,
            exam_name=n3,
            exam_date=d3,
            items_spec=[
                {"item_id": "q5", "question_no": "5", "question_type": "计算题", "max_points": 10.0},
                {"item_id": "q12", "question_no": "12", "question_type": "计算题", "max_points": 10.0},
            ],
            student_scores={
                s1: {"q5": ("scored", 9.0, None), "q12": ("scored", 2.0, None)},
                s2: {"q5": ("scored", 9.0, None), "q12": ("scored", 3.0, None)},
                s3: {"q5": ("scored", 6.0, None), "q12": ("scored", 1.0, None)},
            },
        )
    finally:
        db.close()

    ay_q = f"?academic_year_id={ws['ay_id']}"
    kp_mom = client.post(
        f"{API}/catalog{ay_q}",
        json={"canonical_name": "动量守恒", "domain": "力学", "aliases": ["动量守恒定律"]},
    ).json()
    kp_n2 = client.post(
        f"{API}/catalog{ay_q}",
        json={"canonical_name": "牛顿第二定律", "domain": "力学"},
    ).json()

    # 人工确认三场试卷主考点（全部标完，故第二场标注完整且未考动量守恒）
    assert client.post(
        f"{API}/papers/{pv1}/links/confirm{ay_q}",
        json={
            "entries": [
                {
                    "scoring_item_id": items1["q12"],
                    "primary_kp_id": kp_mom["id"],
                    "cognitive_action": "综合计算",
                    "difficulty_evidence": "中档",
                }
            ]
        },
    ).status_code == 200
    assert client.post(
        f"{API}/papers/{pv2}/links/confirm{ay_q}",
        json={
            "entries": [
                {
                    "scoring_item_id": items2["q8"],
                    "primary_kp_id": kp_n2["id"],
                    "cognitive_action": "综合计算",
                }
            ]
        },
    ).status_code == 200
    assert client.post(
        f"{API}/papers/{pv3}/links/confirm{ay_q}",
        json={
            "entries": [
                {
                    "scoring_item_id": items3["q5"],
                    "primary_kp_id": kp_mom["id"],
                    "cognitive_action": "综合计算",
                    "difficulty_evidence": "中档",
                },
                {
                    "scoring_item_id": items3["q12"],
                    "primary_kp_id": kp_n2["id"],
                    "cognitive_action": "综合计算",
                },
            ]
        },
    ).status_code == 200

    res = client.get(f"{API}/matrix/class{ay_q}&kp_id={kp_mom['id']}")
    assert res.status_code == 200
    data = res.json()
    assert len(data["exams"]) == 3
    row = data["rows"][0]
    c1, c2, c3 = row["cells"]

    # 第一次：Q12，(6+8+0)/30 = 14/30
    assert c1["status"] == "scored"
    assert c1["tested"] is True
    assert c1["items"][0]["question_no"] == "12"
    assert c1["comparison"]["status"] == "single_occurrence"

    # 第二次：未考查（绝不是 0！）
    assert c2["status"] == "not_tested"
    assert c2["tested"] is False
    assert c2["actual_score"] is None
    assert c2["score_rate"] is None

    # 第三次：Q5（绝不包含第三次第 12 题！）
    assert c3["status"] == "scored"
    assert c3["item_count"] == 1
    assert c3["items"][0]["question_no"] == "5"
    assert abs(c3["score_rate"] - 0.8) < 1e-4  # (9+9+6)/30 = 0.8
    assert c3["comparison"]["status"] == "comparable"
    assert c3["comparison"]["prev_actual_date"] == "2026-10-10"
    assert c3["comparison"]["interval_days"] == 66
    assert c3["comparison"]["interval_exams"] == 1
    assert abs(c3["comparison"]["rate_delta"] - (0.8 - 14 / 30)) < 1e-3

    # 切换「只看考到的场次」
    res_only = client.get(f"{API}/matrix/class{ay_q}&kp_id={kp_mom['id']}&only_tested=true")
    assert res_only.status_code == 200
    assert len(res_only.json()["exams"]) == 2
    assert [c["paper_version_id"] for c in res_only.json()["rows"][0]["cells"]] == [pv1, pv3]

    # 个人矩阵：学生 s3 在第一次得 0 分 → 必须是 real_zero 而非 not_tested
    st_res = client.get(f"{API}/matrix/student/{s3}{ay_q}&kp_id={kp_mom['id']}")
    assert st_res.status_code == 200
    sc1, sc2, sc3 = st_res.json()["rows"][0]["cells"]
    assert sc1["status"] == "real_zero"
    assert sc1["actual_score"] == 0.0
    assert sc1["score_rate"] == 0.0
    assert sc2["status"] == "not_tested"
    assert sc3["status"] == "scored"
    assert sc3["actual_score"] == 6.0


def test_secondary_kps_no_double_count_and_catalog_governance(client):
    """验收 2：题目含两个辅助知识点时分数只算一次；覆盖同义词、重名异义、未确认、合并可追溯。"""
    db = SessionLocal()
    try:
        ws = _seed_workspace_three_exams(db, "ac2")
        s1, s2, s3 = ws["students"]
        (ev1, n1, d1), (ev2, n2, d2), _ = ws["events"]
        pv1, items1 = _seed_paper_with_scores(
            db,
            ay_id=ws["ay_id"],
            tc_id=ws["tc_id"],
            ev_id=ev1,
            exam_name=n1,
            exam_date=d1,
            items_spec=[
                {"item_id": "q1", "question_no": "1", "question_type": "计算题", "max_points": 8.0},
            ],
            student_scores={
                s1: {"q1": ("scored", 6.0, None)},
                s2: {"q1": ("scored", 4.0, None)},
                s3: {"q1": ("scored", 2.0, None)},
            },
        )
        pv2, items2 = _seed_paper_with_scores(
            db,
            ay_id=ws["ay_id"],
            tc_id=ws["tc_id"],
            ev_id=ev2,
            exam_name=n2,
            exam_date=d2,
            items_spec=[
                {"item_id": "q2", "question_no": "2", "question_type": "选择题", "max_points": 4.0},
            ],
            student_scores={
                s1: {"q2": ("scored", 4.0, "A")},
                s2: {"q2": ("scored", 4.0, "A")},
                s3: {"q2": ("zero", 0.0, "B")},
            },
        )
    finally:
        db.close()

    ay_q = f"?academic_year_id={ws['ay_id']}"

    # 1. 重名异义：两个同名「功」（力学 vs 电学）
    k_work_mech = client.post(
        f"{API}/catalog{ay_q}",
        json={
            "canonical_name": "功",
            "domain": "力学",
            "disambiguation_note": "机械功 W=Fs cosθ",
            "aliases": ["机械功"],
        },
    ).json()
    k_work_elec = client.post(
        f"{API}/catalog{ay_q}",
        json={
            "canonical_name": "功",
            "domain": "电学",
            "disambiguation_note": "电功 W=UIt",
            "allow_homonym": True,
        },
    ).json()
    assert k_work_mech["kp_code"] != k_work_elec["kp_code"]

    # 解析「功」必须返回 ambiguous（绝不静默绑定）
    amb = client.post(f"{API}/catalog/resolve{ay_q}", json={"raw_text": "功"}).json()
    assert amb["match_status"] == "ambiguous"
    assert len(amb["candidates"]) == 2

    # 同义词解析 + 模型建议别名未确认时不命中
    syn_hit = client.post(f"{API}/catalog/resolve{ay_q}", json={"raw_text": "机械功"}).json()
    assert syn_hit["match_status"] == "alias"
    assert syn_hit["candidates"][0]["kp_id"] == k_work_mech["id"]

    sug_alias = client.post(
        f"{API}/catalog/{k_work_mech['id']}/aliases{ay_q}",
        json={"alias_text": "恒力做功", "source": "model_suggested"},
    ).json()
    assert sug_alias["confirm_state"] == "suggested"
    assert (
        client.post(f"{API}/catalog/resolve{ay_q}", json={"raw_text": "恒力做功"}).json()[
            "match_status"
        ]
        == "unmatched"
    )
    client.post(f"{API}/catalog/{k_work_mech['id']}/aliases/{sug_alias['id']}/confirm{ay_q}")
    assert (
        client.post(f"{API}/catalog/resolve{ay_q}", json={"raw_text": "恒力做功"}).json()[
            "match_status"
        ]
        == "alias"
    )

    # 2. 模型只提建议（未人工确认）绝不进入汇总，且该卷判为 unannotated 而非 not_tested
    k_energy = client.post(
        f"{API}/catalog{ay_q}", json={"canonical_name": "机械能守恒", "domain": "力学"}
    ).json()
    client.post(
        f"{API}/papers/{pv2}/links/suggest{ay_q}",
        json={
            "suggestions": [
                {
                    "scoring_item_id": items2["q2"],
                    "kp_id": k_energy["id"],
                    "role": "primary",
                    "source": "model",
                }
            ]
        },
    )
    m_unconf = client.get(f"{API}/matrix/class{ay_q}&kp_id={k_energy['id']}").json()
    pv2_cell = next(c for c in m_unconf["rows"][0]["cells"] if c["paper_version_id"] == pv2)
    assert pv2_cell["tested"] is False
    assert pv2_cell["status"] == "unannotated"  # 标注不完整绝不判未考查！

    # 3. 题目含 1 个主考点 + 2 个辅助知识点 → 分数只算一次
    client.post(
        f"{API}/papers/{pv1}/links/confirm{ay_q}",
        json={
            "entries": [
                {
                    "scoring_item_id": items1["q1"],
                    "primary_kp_id": k_work_mech["id"],
                    "secondary_kp_ids": [k_work_elec["id"], k_energy["id"]],
                }
            ]
        },
    )
    m_all = client.get(f"{API}/matrix/class{ay_q}").json()
    rows_by_id = {r["kp_id"]: r for r in m_all["rows"]}
    pv1_mech = next(c for c in rows_by_id[k_work_mech["id"]]["cells"] if c["paper_version_id"] == pv1)
    pv1_elec = next(c for c in rows_by_id[k_work_elec["id"]]["cells"] if c["paper_version_id"] == pv1)
    pv1_ener = next(c for c in rows_by_id[k_energy["id"]]["cells"] if c["paper_version_id"] == pv1)

    assert pv1_mech["status"] == "scored"
    assert pv1_mech["paper_max_points"] == 8.0
    assert pv1_mech["effective_max_points"] == 24.0  # 3 人 × 8 分
    assert pv1_mech["max_points"] == 24.0
    assert pv1_mech["actual_score"] == 12.0  # 6+4+2 = 12.0 (加权总得分)
    assert pv1_mech["item_avg_score_sum"] == 4.0  # (6+4+2)/3 = 4.0 (各题均分之和)
    # 两个辅助知识点绝不计分！
    assert pv1_elec["tested"] is False
    assert pv1_elec["status"] == "not_tested"
    assert pv1_elec["secondary_hit_count"] == 1
    assert pv1_ener["tested"] is False
    assert pv1_ener["status"] == "not_tested"
    assert pv1_ener["secondary_hit_count"] == 1

    # 按辅助标签检索可命中主考点行且不重复计分
    m_search = client.get(f"{API}/matrix/class{ay_q}&search_tag=机械能守恒").json()
    mech_row = next(r for r in m_search["rows"] if r["kp_id"] == k_work_mech["id"])
    assert mech_row["matched_via_secondary"] is True

    # 4. 重命名保持稳定编号 + 合并可追溯
    renamed = client.patch(
        f"{API}/catalog/{k_work_mech['id']}{ay_q}",
        json={"canonical_name": "机械功与功率", "reason": "统一教研术语"},
    ).json()
    assert renamed["kp_code"] == k_work_mech["kp_code"]
    assert renamed["revision_no"] == 2

    k_dup = client.post(
        f"{API}/catalog{ay_q}", json={"canonical_name": "外力做功", "domain": "力学"}
    ).json()
    merged = client.post(
        f"{API}/catalog/merge{ay_q}",
        json={
            "source_kp_id": k_dup["id"],
            "target_kp_id": k_work_mech["id"],
            "reason": "同义重复归并",
        },
    ).json()
    assert merged["merged"] is True
    revs = client.get(f"{API}/catalog/{k_work_mech['id']}/revisions{ay_q}").json()
    actions = [r["action"] for r in revs["revisions"]]
    assert "merge" in actions and "rename" in actions


def test_states_different_requirements_max_revision_drilldown_and_e3_handoff(client):
    """覆盖：不同要求仅并排、满分未知与满分修订、缺考/未录、下钻原卷、权限隔离、无自动任务、E3 交接。"""
    db = SessionLocal()
    try:
        ws = _seed_workspace_three_exams(db, "ac3")
        s1, s2, s3 = ws["students"]
        (ev1, n1, d1), (ev2, n2, d2), (ev3, n3, d3) = ws["events"]

        # Exam 1: 选择题（概念辨析），s2 缺考，s3 未录
        pv1, items1 = _seed_paper_with_scores(
            db,
            ay_id=ws["ay_id"],
            tc_id=ws["tc_id"],
            ev_id=ev1,
            exam_name=n1,
            exam_date=d1,
            items_spec=[
                {"item_id": "q1", "question_no": "1", "question_type": "选择题", "max_points": 4.0},
            ],
            student_scores={
                s1: {"q1": ("scored", 4.0, "A")},
                s2: {"q1": ("absent", None, None)},
                s3: {"q1": ("blank", None, None)},
            },
            absent_students={s2},
        )
        # Exam 2: 满分未知（review_status='draft', max_points=None）
        pv2, items2 = _seed_paper_with_scores(
            db,
            ay_id=ws["ay_id"],
            tc_id=ws["tc_id"],
            ev_id=ev2,
            exam_name=n2,
            exam_date=d2,
            items_spec=[
                {
                    "item_id": "q9",
                    "question_no": "9",
                    "question_type": "计算题",
                    "max_points": None,
                    "max_points_source": "unknown",
                    "review_status": "draft",
                },
            ],
            student_scores={
                s1: {"q9": ("scored", 5.0, None)},
                s2: {"q9": ("scored", 7.0, None)},
            },
        )
        # Exam 3: 计算题（综合推导），与 Exam 1 要求不同！
        pv3, items3 = _seed_paper_with_scores(
            db,
            ay_id=ws["ay_id"],
            tc_id=ws["tc_id"],
            ev_id=ev3,
            exam_name=n3,
            exam_date=d3,
            items_spec=[
                {"item_id": "q15", "question_no": "15", "question_type": "计算题", "max_points": 8.0},
            ],
            student_scores={
                s1: {"q15": ("scored", 6.0, None)},
                s2: {"q15": ("scored", 4.0, None)},
            },
        )
    finally:
        db.close()

    ay_q = f"?academic_year_id={ws['ay_id']}"
    kp = client.post(
        f"{API}/catalog{ay_q}", json={"canonical_name": "电场强度", "domain": "电磁学"}
    ).json()

    client.post(
        f"{API}/papers/{pv1}/links/confirm{ay_q}",
        json={
            "entries": [
                {
                    "scoring_item_id": items1["q1"],
                    "primary_kp_id": kp["id"],
                    "cognitive_action": "概念辨析",
                    "difficulty_evidence": "基础题",
                }
            ]
        },
    )
    client.post(
        f"{API}/papers/{pv2}/links/confirm{ay_q}",
        json={
            "entries": [
                {
                    "scoring_item_id": items2["q9"],
                    "primary_kp_id": kp["id"],
                    "cognitive_action": "综合推导",
                }
            ]
        },
    )
    client.post(
        f"{API}/papers/{pv3}/links/confirm{ay_q}",
        json={
            "entries": [
                {
                    "scoring_item_id": items3["q15"],
                    "primary_kp_id": kp["id"],
                    "cognitive_action": "综合推导",
                    "difficulty_evidence": "压轴题",
                }
            ]
        },
    )

    # 个人矩阵区分缺考（s2）与未录（s3）
    c_s2 = client.get(f"{API}/matrix/student/{s2}{ay_q}&kp_id={kp['id']}").json()["rows"][0]["cells"]
    c_s3 = client.get(f"{API}/matrix/student/{s3}{ay_q}&kp_id={kp['id']}").json()["rows"][0]["cells"]
    assert c_s2[0]["status"] == "absent"
    assert c_s3[0]["status"] == "unrecorded"

    # 班级矩阵：Exam 2 满分未知（不算得分率），Exam 3 修订前满分为 8
    cls_cells = client.get(f"{API}/matrix/class{ay_q}&kp_id={kp['id']}").json()["rows"][0]["cells"]
    assert cls_cells[1]["status"] == "unknown_max"
    assert cls_cells[1]["actual_score"] == 12.0  # 5+7 = 12.0 (有效总得分)
    assert cls_cells[1]["item_avg_score_sum"] == 6.0  # (5+7)/2 = 6.0 (各题均分之和)
    assert cls_cells[1]["score_rate"] is None
    # Exam 2 与 Exam 1 题型/动作不同 → different_requirement（不强算涨跌）
    assert cls_cells[1]["comparison"]["status"] == "different_requirement"
    assert cls_cells[1]["comparison"]["requirement_comparable"] is False
    assert cls_cells[1]["comparison"]["rate_delta"] is None

    # 满分修订（8 -> 10）：重查后得分率立即更新（(6+4)/20 = 0.5）
    db = SessionLocal()
    try:
        it3 = db.get(WsPaperScoringItem, items3["q15"])
        it3.max_points = 10.0
        it3.confirm_seq = 2
        db.commit()
    finally:
        db.close()

    ev_res = client.get(
        f"{API}/evidence{ay_q}&kp_id={kp['id']}&paper_version_id={pv3}"
    )
    assert ev_res.status_code == 200
    ev_data = ev_res.json()
    assert ev_data["current"]["paper_max_points"] == 10.0
    assert ev_data["current"]["effective_max_points"] == 20.0  # 2 人 × 10 分
    assert ev_data["current"]["max_points"] == 20.0
    assert ev_data["current"]["actual_score"] == 10.0  # 6+4 = 10.0
    assert ev_data["current"]["item_avg_score_sum"] == 5.0
    assert abs(ev_data["current"]["score_rate"] - 0.5) < 1e-4
    assert ev_data["current"]["items"][0]["question_no"] == "15"
    assert ev_data["previous_comparable"]["paper_version_id"] == pv2

    # 越权学生必须 404
    bad_st = client.get(f"{API}/matrix/student/{ws['other_student_id']}{ay_q}")
    assert bad_st.status_code == 404

    # E3 (#26) 交接接口
    handoff = client.get(f"{API}/papers/{pv3}/confirmed-kps{ay_q}")
    assert handoff.status_code == 200
    hdata = handoff.json()
    assert any(c["kp_code"] == kp["kp_code"] for c in hdata["catalog"])
    assert hdata["confirmed_kps"][0]["primary_questions"] == ["15"]

    # 绝不自动创建任何待办/干预任务
    db = SessionLocal()
    try:
        assert db.query(WsInterventionTarget).count() == 0
        assert db.query(WsAttentionQueueAction).count() == 0
    finally:
        db.close()


def test_merged_events_subject_param_and_bonus_mode(client):
    """覆盖：合并考试事件去重、多学科 subject 查询参数、bonus 加分题不计入常规满分分母。"""
    db = SessionLocal()
    try:
        ws = _seed_workspace_three_exams(db, "harden")
        s1, s2, s3 = ws["students"]
        (ev1, n1, d1), (ev2, n2, d2), (ev3, n3, d3) = ws["events"]

        # 1. 创建被合并至 ev1 的重复事件，并写入一条 ScoreFact（绝不能产生重复 unannotated 列）
        dup_ev = WorkspaceExamEvent(
            academic_year_id=ws["ay_id"],
            grade=2,
            exam_name=f"第一次月考-别名-{ev1}",
            merged_into_id=ev1,
        )
        db.add(dup_ev)
        db.flush()
        db.add(
            ScoreFact(
                data_domain="teaching",
                academic_year_id=ws["ay_id"],
                subject="物理",
                exam_event_id=dup_ev.id,
                exam_name=dup_ev.exam_name,
                exam_date=d1,
                class_ref_id=ws["tc_id"],
                identity_id=s1,
                score=85.0,
            )
        )
        # 在第二个合并事件（无试卷）下测试缺考/重复去重
        dup_ev2 = WorkspaceExamEvent(
            academic_year_id=ws["ay_id"],
            grade=2,
            exam_name=f"第二次月考-合并别名-{ev2}",
            merged_into_id=ev2,
        )
        db.add(dup_ev2)
        db.flush()
        db.add(
            ScoreFact(
                data_domain="teaching",
                academic_year_id=ws["ay_id"],
                subject="物理",
                exam_event_id=dup_ev2.id,
                exam_name=dup_ev2.exam_name,
                exam_date=d2,
                class_ref_id=ws["tc_id"],
                identity_id=s2,
                score=None,
            )
        )

        # 2. 第二个学科（数学）班级用于验证 subject 参数隔离
        tc_math = TeachingClass(
            academic_year_id=ws["ay_id"],
            subject="数学",
            grade=2,
            label="高二数学D7班-harden",
        )
        db.add(tc_math)
        db.flush()
        db.add(
            TeachingClassMember(
                teaching_class_id=tc_math.id,
                identity_id=s1,
                valid_from=date(2026, 9, 1),
            )
        )

        # 3. 试卷 1 包含 1 道 regular(10分) + 1 道 bonus(5分) 同一主考点，以及 1 道纯 bonus(4分) 另一主考点
        pv1, items1 = _seed_paper_with_scores(
            db,
            ay_id=ws["ay_id"],
            tc_id=ws["tc_id"],
            ev_id=ev1,
            exam_name=n1,
            exam_date=d1,
            items_spec=[
                {"item_id": "q1", "question_no": "1", "question_type": "计算题", "max_points": 10.0, "scoring_mode": "regular"},
                {"item_id": "b1", "question_no": "B1", "question_type": "附加题", "max_points": 5.0, "scoring_mode": "bonus"},
                {"item_id": "b2", "question_no": "B2", "question_type": "附加题", "max_points": 4.0, "scoring_mode": "bonus"},
            ],
            student_scores={
                s1: {"q1": ("scored", 8.0, None), "b1": ("scored", 4.0, None), "b2": ("scored", 3.0, None)},
                s2: {"q1": ("scored", 6.0, None), "b1": ("scored", 5.0, None), "b2": ("scored", 2.0, None)},
            },
        )
    finally:
        db.close()

    ay_q = f"?academic_year_id={ws['ay_id']}&subject=物理"
    math_q = f"?academic_year_id={ws['ay_id']}&subject=数学"

    # 学科隔离：数学目录新建考点不应出现在物理目录中
    kp_mix = client.post(f"{API}/catalog{ay_q}", json={"canonical_name": "圆周运动", "domain": "力学"}).json()
    kp_bonus = client.post(f"{API}/catalog{ay_q}", json={"canonical_name": "相对论拓展", "domain": "近代物理"}).json()
    kp_math = client.post(f"{API}/catalog{math_q}", json={"canonical_name": "导数应用", "domain": "函数"}).json()
    assert kp_math["subject"] == "数学"
    phy_names = [i["canonical_name"] for i in client.get(f"{API}/catalog{ay_q}").json()["items"]]
    assert "圆周运动" in phy_names and "导数应用" not in phy_names

    client.post(
        f"{API}/papers/{pv1}/links/confirm{ay_q}",
        json={
            "entries": [
                {"scoring_item_id": items1["q1"], "primary_kp_id": kp_mix["id"]},
                {"scoring_item_id": items1["b1"], "primary_kp_id": kp_mix["id"]},
                {"scoring_item_id": items1["b2"], "primary_kp_id": kp_bonus["id"]},
            ]
        },
    )

    matrix = client.get(f"{API}/matrix/class{ay_q}").json()
    # 合并事件 dup_ev / dup_ev2 不应产生额外列：时间线严格为 3 场（pv1, ev2, ev3）
    assert len(matrix["exams"]) == 3
    rows_by_id = {r["kp_id"]: r for r in matrix["rows"]}

    # 混合 regular(10) + bonus(5)：仅按常规分 10 核算加权得分率 (8+6)/20 = 0.7，绝不把 bonus 计入分母
    mix_cell = next(c for c in rows_by_id[kp_mix["id"]]["cells"] if c["paper_version_id"] == pv1)
    assert mix_cell["status"] == "scored"
    assert mix_cell["paper_max_points"] == 10.0
    assert mix_cell["effective_max_points"] == 20.0  # 2 人 × 10 分
    assert mix_cell["max_points"] == 20.0
    assert abs(mix_cell["actual_score"] - 14.0) < 1e-4  # 8+6 = 14.0
    assert abs(mix_cell["item_avg_score_sum"] - 7.0) < 1e-4  # (8+6)/2 = 7.0
    assert abs(mix_cell["score_rate"] - 0.7) < 1e-4

    # 仅含 bonus 题：不算常规满分分母与得分率
    bonus_cell = next(c for c in rows_by_id[kp_bonus["id"]]["cells"] if c["paper_version_id"] == pv1)
    assert bonus_cell["status"] == "unknown_max"
    assert bonus_cell["max_points"] is None
    assert bonus_cell["score_rate"] is None
    assert abs(bonus_cell["actual_score"] - 5.0) < 1e-4  # 3+2 = 5.0
    assert abs(bonus_cell["item_avg_score_sum"] - 2.5) < 1e-4  # (3+2)/2 = 2.5
    assert "加分题" in (bonus_cell["status_detail"] or "")

    # 个人矩阵同样遵守 bonus 排除规则
    st_mix = client.get(f"{API}/matrix/student/{s1}{ay_q}&kp_id={kp_mix['id']}").json()["rows"][0]["cells"][0]
    assert st_mix["max_points"] == 10.0
    assert abs(st_mix["actual_score"] - 8.0) < 1e-4
    assert abs(st_mix["score_rate"] - 0.8) < 1e-4


def test_migration_0029_to_0031_upgrade_downgrade_recovery(tmp_path):
    """持久化迁移验证：从 0029 旧库升级至 0030 再升至 0031、保留旧数据、幂等初始化及降级恢复。"""
    import os
    import subprocess
    import sys

    backend_root = Path(__file__).resolve().parents[2]
    data_dir = tmp_path / "data"
    bak_dir = tmp_path / "bak"
    data_dir.mkdir()
    bak_dir.mkdir()

    script = """
from alembic import command
from sqlalchemy import inspect, text
from app.db.models import engine
from app.db.schema import ALEMBIC_HEAD, _alembic_config, ensure_app_schema

cfg = _alembic_config()
# 1. 建出 0029 旧库并写入存量试卷数据
command.upgrade(cfg, "0029")
with engine.begin() as conn:
    conn.execute(
        text(
            "INSERT INTO academic_year (id, name, start_date, end_date) "
            "VALUES (1, '2026-2027-mig', '2026-09-01', '2027-07-01')"
        )
    )
    conn.execute(
        text(
            "INSERT INTO ws_paper_version "
            "(id, academic_year_id, exam_name, subject, paper_variant, version_no, status, revision_counter, stats_stale) "
            "VALUES (10, 1, '旧库期中物理', '物理', 'main', 1, 'confirmed', 1, 0)"
        )
    )

# 2. 连续升级 0029 -> 0030 -> 0031（并通过 ensure_app_schema 验证幂等）
command.upgrade(cfg, "0030")
command.upgrade(cfg, "0031")
ensure_app_schema()
tables = set(inspect(engine).get_table_names())
for expected in (
    "ws_paper_stats_cache",
    "ws_knowledge_point",
    "ws_knowledge_point_alias",
    "ws_paper_item_kp_link",
    "ws_kp_revision_log",
):
    assert expected in tables, f"missing table: {expected}"
with engine.connect() as conn:
    assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == ALEMBIC_HEAD
    assert ALEMBIC_HEAD == "0031"
    assert (
        conn.execute(text("SELECT exam_name FROM ws_paper_version WHERE id = 10")).scalar()
        == "旧库期中物理"
    )

# 3. 降级回 0030 再重新升级 0031（恢复闭环，保留 0030 缓存表及旧试卷）
command.downgrade(cfg, "0030")
tables_after_down = set(inspect(engine).get_table_names())
assert "ws_knowledge_point" not in tables_after_down
assert "ws_paper_stats_cache" in tables_after_down
with engine.connect() as conn:
    assert (
        conn.execute(text("SELECT exam_name FROM ws_paper_version WHERE id = 10")).scalar()
        == "旧库期中物理"
    )

command.upgrade(cfg, "0031")
with engine.connect() as conn:
    assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == ALEMBIC_HEAD
print("MIGRATION_0031_OK")
"""
    env = {
        **os.environ,
        "EXAM_TRACKER_DIR": str(data_dir),
        "EXAM_TRACKER_BACKUP_DIR": str(bak_dir),
    }
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(backend_root),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "MIGRATION_0031_OK" in proc.stdout


def test_pr49_review_partial_unrecorded_overmax_absence_bonus_merge_and_legacy(client):
    """PR #49 审核意见全部 6 项后端 P2 回归：
    1. 两题一空（部分未录）：单列卷面满分与有效满分，不出现 10/20 = 100%，不掩盖 unrecorded_count。
    2. 超满分（10 分题录 16 分）：排除为待核分，不出 160%。
    3. ScoreFact(score=None) 缺考仅在无小题响应时回退；有已确认小题分时不得丢弃。
    4. 常规题 blank + 加分题 scored：保持 unrecorded，valid_count=0，绝不制造 real_zero。
    5. 合并冲突（源 confirmed + 目标 suggested）：保留源已确认的 cognitive_action 与 difficulty_evidence。
    6. 旧数据（无 exam_event_id）同名不同日期考试：按名称+日期区分时间线列，不吞没后续场次。
    """
    db = SessionLocal()
    try:
        ay = AcademicYear(
            name="2026-2027-D7-pr49",
            start_date=date(2026, 9, 1),
            end_date=date(2027, 7, 1),
        )
        db.add(ay)
        db.flush()
        tc = TeachingClass(academic_year_id=ay.id, subject="物理", grade=2, label="高二物理PR49班")
        db.add(tc)
        db.flush()

        s_partial = WsStudentIdentity(data_domain="teaching", display_name="合成一空")
        s_overmax = WsStudentIdentity(data_domain="teaching", display_name="合成超分")
        s_sf_null = WsStudentIdentity(data_domain="teaching", display_name="合成总空有小题")
        s_absent = WsStudentIdentity(data_domain="teaching", display_name="合成真缺考")
        s_nov_only = WsStudentIdentity(data_domain="teaching", display_name="合成十一月插班")
        db.add_all([s_partial, s_overmax, s_sf_null, s_absent, s_nov_only])
        db.flush()
        for st in (s_partial, s_overmax, s_sf_null, s_absent, s_nov_only):
            db.add(
                TeachingClassMember(
                    teaching_class_id=tc.id,
                    identity_id=st.id,
                    valid_from=date(2026, 11, 1) if st.id == s_nov_only.id else date(2026, 9, 1),
                )
            )

        # 旧数据同名不同日期（无 exam_event_id）
        # 十月月考有试卷（前 4 名学生）；十一月月考仅存 ScoreFact（插班生，规避 uq_score_fact_natural_key 同人同名约束）
        for st in (s_partial, s_overmax, s_sf_null, s_absent):
            db.add(
                ScoreFact(
                    data_domain="teaching",
                    academic_year_id=ay.id,
                    subject="物理",
                    exam_event_id=None,
                    exam_name="月考",
                    exam_date=date(2026, 10, 12),
                    class_ref_id=tc.id,
                    identity_id=st.id,
                    score=None if st.id in (s_sf_null.id, s_absent.id) else 80.0,
                )
            )
        db.add(
            ScoreFact(
                data_domain="teaching",
                academic_year_id=ay.id,
                subject="物理",
                exam_event_id=None,
                exam_name="月考",
                exam_date=date(2026, 11, 12),
                class_ref_id=tc.id,
                identity_id=s_nov_only.id,
                score=85.0,
            )
        )

        # 1. 十月「月考」试卷（无 exam_event_id，对齐同名旧记录）：
        #    - kp_part: q1(10) + q2(10) 两题一空（s_partial 得 10 + blank；s_overmax 得 8 + blank）
        #    - kp_over: q3(10) （s_overmax 录 16.0 超满分）
        #    - kp_mix_bonus: q4(10, regular) + b1(5, bonus) （s_partial q4=blank, b1=3）
        #    - kp_merge_src / kp_merge_tgt: q5(10) 测合并保留证据
        pv1 = WsPaperVersion(
            academic_year_id=ay.id,
            exam_event_id=None,
            exam_name="月考",
            exam_date=date(2026, 10, 12),
            subject="物理",
            paper_variant="main",
            status="confirmed",
        )
        db.add(pv1)
        db.flush()

        item_specs = [
            ("q1", "1", "regular", 10.0),
            ("q2", "2", "regular", 10.0),
            ("q3", "3", "regular", 10.0),
            ("q4", "4", "regular", 10.0),
            ("b1", "B1", "bonus", 5.0),
            ("q5", "5", "regular", 10.0),
        ]
        imap = {}
        for idx, (iid, qno, mode, mx) in enumerate(item_specs, start=1):
            it = WsPaperScoringItem(
                paper_version_id=pv1.id,
                item_id=iid,
                col_key=f"c{idx}",
                source_col_index=idx,
                source_label=f"第{qno}题",
                question_no=qno,
                question_type="计算题",
                scoring_mode=mode,
                max_points=mx,
                max_points_source="paper",
                max_points_evidence="卷面标注",
                review_status="confirmed",
                confirm_seq=1,
                sort_order=idx,
            )
            db.add(it)
            db.flush()
            imap[iid] = it.id

        ci = WsPaperClassImport(
            paper_version_id=pv1.id,
            academic_year_id=ay.id,
            exam_event_id=None,
            teaching_class_id=tc.id,
            filename="月考-10月.xlsx",
            file_format="xlsx",
            content_digest="pr49-digest",
            status="confirmed",
        )
        db.add(ci)
        db.flush()

        def _add_resp(sid, per_item):
            resp = WsPaperStudentResponse(
                class_import_id=ci.id,
                paper_version_id=pv1.id,
                teaching_class_id=tc.id,
                identity_id=sid,
                row_index=sid,
                match_status="matched",
                row_status="committed",
            )
            db.add(resp)
            db.flush()
            for ik, (st, val) in per_item.items():
                db.add(
                    WsPaperItemScore(
                        response_id=resp.id,
                        paper_version_id=pv1.id,
                        scoring_item_id=imap[ik],
                        identity_id=sid,
                        score=val,
                        score_status=st,
                    )
                )

        _add_resp(
            s_partial.id,
            {
                "q1": ("scored", 10.0),
                "q2": ("blank", None),
                "q3": ("scored", 5.0),
                "q4": ("blank", None),
                "b1": ("scored", 3.0),
                "q5": ("scored", 7.0),
            },
        )
        _add_resp(
            s_overmax.id,
            {
                "q1": ("scored", 8.0),
                "q2": ("blank", None),
                "q3": ("scored", 16.0),  # 超满分！
                "q4": ("scored", 6.0),
                "b1": ("scored", 2.0),
                "q5": ("scored", 6.0),
            },
        )
        # s_sf_null 总分 ScoreFact=NULL，但小题表中有明确作答记录（8 分）
        _add_resp(
            s_sf_null.id,
            {
                "q1": ("scored", 8.0),
                "q2": ("scored", 9.0),
                "q3": ("scored", 8.0),
                "q4": ("scored", 7.0),
                "b1": ("blank", None),
                "q5": ("scored", 8.0),
            },
        )
        # s_absent 无小题响应，总分 ScoreFact=NULL -> 回退判为缺考
        db.commit()
        ay_id = ay.id
        pv1_id = pv1.id
        s_partial_id = s_partial.id
        s_overmax_id = s_overmax.id
        s_sf_null_id = s_sf_null.id
        s_absent_id = s_absent.id
    finally:
        db.close()

    ay_q = f"?academic_year_id={ay_id}&subject=物理"
    kp_part = client.post(f"{API}/catalog{ay_q}", json={"canonical_name": "部分未录测试"}).json()
    kp_over = client.post(f"{API}/catalog{ay_q}", json={"canonical_name": "超满分测试"}).json()
    kp_mix = client.post(f"{API}/catalog{ay_q}", json={"canonical_name": "常规加分混合测试"}).json()
    kp_src = client.post(f"{API}/catalog{ay_q}", json={"canonical_name": "合并源考点"}).json()
    kp_tgt = client.post(f"{API}/catalog{ay_q}", json={"canonical_name": "合并目标考点"}).json()

    assert client.post(
        f"{API}/papers/{pv1_id}/links/confirm{ay_q}",
        json={
            "entries": [
                {"scoring_item_id": imap["q1"], "primary_kp_id": kp_part["id"]},
                {"scoring_item_id": imap["q2"], "primary_kp_id": kp_part["id"]},
                {"scoring_item_id": imap["q3"], "primary_kp_id": kp_over["id"]},
                {"scoring_item_id": imap["q4"], "primary_kp_id": kp_mix["id"]},
                {"scoring_item_id": imap["b1"], "primary_kp_id": kp_mix["id"]},
                {
                    "scoring_item_id": imap["q5"],
                    "primary_kp_id": kp_src["id"],
                    "cognitive_action": "综合计算",
                    "difficulty_evidence": "压轴",
                },
            ]
        },
    ).status_code == 200

    # 在 q5 上追加一个 target 的 suggested 链接（无证据字段）
    assert client.post(
        f"{API}/papers/{pv1_id}/links/suggest{ay_q}",
        json={
            "suggestions": [
                {
                    "scoring_item_id": imap["q5"],
                    "kp_id": kp_tgt["id"],
                    "role": "primary",
                    "source": "model",
                }
            ]
        },
    ).status_code == 200

    # (1) 两题一空：个人矩阵与班级矩阵
    st_part = client.get(f"{API}/matrix/student/{s_partial_id}{ay_q}&kp_id={kp_part['id']}").json()["rows"][0]["cells"][0]
    assert st_part["status"] == "scored"
    assert st_part["actual_score"] == 10.0
    assert st_part["effective_max_points"] == 10.0
    assert st_part["max_points"] == 10.0
    assert st_part["paper_max_points"] == 20.0
    assert st_part["score_rate"] == 1.0
    assert st_part["partial_unrecorded"] is True
    assert st_part["unrecorded_item_count"] == 1
    assert st_part["unrecorded_count"] == 1
    assert "未录" in (st_part["status_detail"] or "") and "20" in (st_part["status_detail"] or "")

    cls_part = client.get(f"{API}/matrix/class{ay_q}&kp_id={kp_part['id']}").json()["rows"][0]["cells"][0]
    assert cls_part["status"] == "scored"
    assert cls_part["paper_max_points"] == 20.0
    assert cls_part["effective_max_points"] == 40.0  # q1 有 3 人有效(30)，q2 有 s_sf_null 1 人有效(10)
    assert cls_part["max_points"] == 40.0
    assert cls_part["actual_score"] == 35.0  # q1: 10+8+8=26, q2: 9 -> 35
    assert abs(cls_part["actual_score"] / cls_part["effective_max_points"] - cls_part["score_rate"]) < 1e-4
    assert cls_part["partial_unrecorded"] is True
    assert cls_part["unrecorded_item_count"] == 1
    assert cls_part["unrecorded_count"] == 2  # s_partial & s_overmax 在 q2 未录（绝不被 valid 掩盖）

    # (2) 超满分（16 / 10）：个人矩阵排除为待核分/未录（绝非 160%）
    st_over = client.get(f"{API}/matrix/student/{s_overmax_id}{ay_q}&kp_id={kp_over['id']}").json()["rows"][0]["cells"][0]
    assert st_over["status"] == "unrecorded"
    assert st_over["score_rate"] is None
    assert st_over["actual_score"] is None
    assert "超满分" in (st_over["status_detail"] or "")

    # 班级矩阵中 q3 也必须排除 s_overmax 的 16 分（仅计 s_partial=5, s_sf_null=8 -> 13/20 = 0.65）
    cls_over = client.get(f"{API}/matrix/class{ay_q}&kp_id={kp_over['id']}").json()["rows"][0]["cells"][0]
    assert cls_over["valid_count"] == 2
    assert abs(cls_over["score_rate"] - 0.65) < 1e-4
    assert cls_over["items"][0]["pending_verification_count"] == 1

    # (3) 总分 ScoreFact=NULL 仅在无小题响应时回退缺考
    st_sf_null = client.get(f"{API}/matrix/student/{s_sf_null_id}{ay_q}&kp_id={kp_over['id']}").json()["rows"][0]["cells"][0]
    assert st_sf_null["status"] == "scored"
    assert st_sf_null["actual_score"] == 8.0
    st_abs = client.get(f"{API}/matrix/student/{s_absent_id}{ay_q}&kp_id={kp_over['id']}").json()["rows"][0]["cells"][0]
    assert st_abs["status"] == "absent"

    # (4) 常规题 blank + 加分题 scored：保持 unrecorded，绝非 real_zero
    st_mix = client.get(f"{API}/matrix/student/{s_partial_id}{ay_q}&kp_id={kp_mix['id']}").json()["rows"][0]["cells"][0]
    assert st_mix["status"] == "unrecorded"
    assert st_mix["valid_count"] == 0
    assert st_mix["unrecorded_count"] == 1
    assert st_mix["actual_score"] is None
    assert st_mix["score_rate"] is None

    # (5) 合并冲突保留已确认的 cognitive_action 与 difficulty_evidence
    merge_res = client.post(
        f"{API}/catalog/merge{ay_q}",
        json={"source_kp_id": kp_src["id"], "target_kp_id": kp_tgt["id"], "reason": "PR49 合并测试"},
    )
    assert merge_res.status_code == 200
    links_after = client.get(f"{API}/papers/{pv1_id}/links{ay_q}").json()["items"]
    q5_link = next(it for it in links_after if it["scoring_item_id"] == imap["q5"])
    assert q5_link["confirmed_primary"]["kp_id"] == kp_tgt["id"]
    assert q5_link["confirmed_primary"]["cognitive_action"] == "综合计算"
    assert q5_link["confirmed_primary"]["difficulty_evidence"] == "压轴"

    # (6) 旧数据同名不同日期考试保留为两列，十一月不会被十月试卷覆盖
    timeline_res = client.get(f"{API}/matrix/class{ay_q}").json()
    exam_cols = timeline_res["exams"]
    assert len(exam_cols) == 2
    assert exam_cols[0]["col_key"] == f"pv:{pv1_id}"
    assert exam_cols[0]["exam_date"] == "2026-10-12"
    assert exam_cols[1]["col_key"] == "legacy:月考|2026-11-12"
    assert exam_cols[1]["exam_date"] == "2026-11-12"


def test_pr49_rereview_class_matrix_weighted_score_consistency(client):
    """PR #49 复审 P2 回归：两道 10 分题，三人分别 (10, 空)、(9, 3)、(6, 1)。
    - 加权有效总得分 = 29，有效总满分 = 50，得分率 = 0.58（29/50 严格相等）；
    - 卷面满分单列 = 20；各题均分之和单列 = 10.3333（25/3 + 4/2）；
    - 后续场次的 comparison.prev_* 同样同步全部字段。
    """
    db = SessionLocal()
    try:
        ws = _seed_workspace_three_exams(db, "rereview_w")
        s1, s2, s3 = ws["students"]
        (ev1, n1, d1), (ev2, n2, d2), _ = ws["events"]

        pv1, items1 = _seed_paper_with_scores(
            db,
            ay_id=ws["ay_id"],
            tc_id=ws["tc_id"],
            ev_id=ev1,
            exam_name=n1,
            exam_date=d1,
            items_spec=[
                {"item_id": "q1", "question_no": "1", "question_type": "计算题", "max_points": 10.0},
                {"item_id": "q2", "question_no": "2", "question_type": "计算题", "max_points": 10.0},
            ],
            student_scores={
                s1: {"q1": ("scored", 10.0, None), "q2": ("blank", None, None)},
                s2: {"q1": ("scored", 9.0, None), "q2": ("scored", 3.0, None)},
                s3: {"q1": ("scored", 6.0, None), "q2": ("scored", 1.0, None)},
            },
        )
        pv2, items2 = _seed_paper_with_scores(
            db,
            ay_id=ws["ay_id"],
            tc_id=ws["tc_id"],
            ev_id=ev2,
            exam_name=n2,
            exam_date=d2,
            items_spec=[
                {"item_id": "q3", "question_no": "3", "question_type": "计算题", "max_points": 10.0},
            ],
            student_scores={
                s1: {"q3": ("scored", 8.0, None)},
                s2: {"q3": ("scored", 7.0, None)},
                s3: {"q3": ("scored", 6.0, None)},
            },
        )
    finally:
        db.close()

    ay_q = f"?academic_year_id={ws['ay_id']}&subject=物理"
    kp = client.post(f"{API}/catalog{ay_q}", json={"canonical_name": "加权口径回归"}).json()
    assert client.post(
        f"{API}/papers/{pv1}/links/confirm{ay_q}",
        json={
            "entries": [
                {"scoring_item_id": items1["q1"], "primary_kp_id": kp["id"]},
                {"scoring_item_id": items1["q2"], "primary_kp_id": kp["id"]},
            ]
        },
    ).status_code == 200
    assert client.post(
        f"{API}/papers/{pv2}/links/confirm{ay_q}",
        json={"entries": [{"scoring_item_id": items2["q3"], "primary_kp_id": kp["id"]}]},
    ).status_code == 200

    res = client.get(f"{API}/matrix/class{ay_q}&kp_id={kp['id']}").json()
    c1, c2 = res["rows"][0]["cells"][:2]

    # 当前场次（各题有效人数不等：q1=3人，q2=2人）
    assert c1["status"] == "scored"
    assert c1["valid_count"] == 3
    assert c1["actual_score"] == 29.0
    assert c1["effective_max_points"] == 50.0
    assert c1["max_points"] == 50.0
    assert c1["paper_max_points"] == 20.0
    assert c1["score_rate"] == 0.58
    assert abs(c1["actual_score"] / c1["effective_max_points"] - c1["score_rate"]) < 1e-4
    assert c1["item_avg_score_sum"] == round(25 / 3 + 4 / 2, 4)  # 10.3333
    assert c1["partial_unrecorded"] is True
    assert c1["unrecorded_item_count"] == 1
    assert c1["unrecorded_count"] == 1

    # 后续场次的 comparison.prev_* 同样同步并满足严格数值一致性
    comp = c2["comparison"]
    assert comp["prev_actual_score"] == 29.0
    assert comp["prev_effective_max_points"] == 50.0
    assert comp["prev_max_points"] == 50.0
    assert comp["prev_paper_max_points"] == 20.0
    assert comp["prev_item_avg_score_sum"] == round(25 / 3 + 4 / 2, 4)
    assert comp["prev_score_rate"] == 0.58
    assert abs(comp["prev_actual_score"] / comp["prev_effective_max_points"] - comp["prev_score_rate"]) < 1e-4
    assert comp["prev_partial_unrecorded"] is True
    assert comp["prev_unrecorded_item_count"] == 1

    # 证据面板接口同样返回完全一致的 current 与 previous_comparable
    ev = client.get(f"{API}/evidence{ay_q}&kp_id={kp['id']}&paper_version_id={pv2}").json()
    assert ev["current"]["actual_score"] == 21.0
    assert ev["current"]["effective_max_points"] == 30.0
    assert ev["current"]["paper_max_points"] == 10.0
    assert ev["current"]["score_rate"] == 0.7
    assert ev["previous_comparable"]["actual_score"] == 29.0
    assert ev["previous_comparable"]["effective_max_points"] == 50.0
    assert ev["previous_comparable"]["item_avg_score_sum"] == round(25 / 3 + 4 / 2, 4)


