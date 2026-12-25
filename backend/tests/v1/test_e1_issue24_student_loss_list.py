"""E1 (#24) automated tests: personal loss-item list, matrix & student profile
consistency, E2 versioned preview interface, group-whole non-speculation,
full-score / missing-data / cross-year same-name / unauthorized access, and
post-rescore revision synchronization.

Uses only synthetic data in isolated temp directories (never calls AI models).
"""

from __future__ import annotations

import json
from datetime import date

from app.db.models import SessionLocal
from app.db.workspace_models import (
    AcademicYear,
    ScoreFact,
    TeachingClass,
    TeachingClassMember,
    WorkspaceExamEvent,
    WsPaperClassImport,
    WsPaperItemGroup,
    WsPaperItemScore,
    WsPaperScoringItem,
    WsPaperStudentResponse,
    WsPaperVersion,
    WsStudentAlias,
    WsStudentIdentity,
)

API = "/api/v1/teaching/item-analysis"
FORBIDDEN_CAUSAL_WORDS = ("粗心", "概念不清", "计算错误", "审题失误", "马虎", "基础薄弱")


def _seed_year_class(
    db,
    *,
    tag: str,
    year_name: str,
    start_date: date,
    end_date: date,
    exam_name: str,
    exam_date: date,
    subject: str = "物理",
    student_names: list[str],
):
    ay = AcademicYear(name=year_name, start_date=start_date, end_date=end_date)
    db.add(ay)
    db.flush()
    ev = WorkspaceExamEvent(academic_year_id=ay.id, grade=2, exam_name=exam_name)
    db.add(ev)
    db.flush()
    cls = TeachingClass(
        academic_year_id=ay.id,
        subject=subject,
        grade=2,
        label=f"高二{subject}1班-{tag}",
    )
    db.add(cls)
    db.flush()
    roster = []
    for idx, name in enumerate(student_names, start=1):
        ident = WsStudentIdentity(data_domain="teaching", display_name=name)
        db.add(ident)
        db.flush()
        sid = f"{tag}-{idx:03d}"
        db.add(
            WsStudentAlias(
                identity_id=ident.id,
                alias_value=sid,
                data_domain="teaching",
                academic_year_id=ay.id,
                alias_scope=str(ay.id),
            )
        )
        db.add(
            TeachingClassMember(
                teaching_class_id=cls.id,
                identity_id=ident.id,
                valid_from=start_date,
            )
        )
        db.add(
            ScoreFact(
                data_domain="teaching",
                academic_year_id=ay.id,
                subject=subject,
                exam_event_id=ev.id,
                exam_name=exam_name,
                exam_date=exam_date,
                class_ref_id=cls.id,
                identity_id=ident.id,
                score=72.0,
            )
        )
        roster.append((ident.id, sid, name))
    db.commit()
    return ay.id, ev.id, cls.id, roster


def _add_paper_and_import(
    db,
    *,
    ay_id: int,
    ev_id: int,
    exam_name: str,
    exam_date: date,
    cls_id: int,
    subject: str = "物理",
    paper_variant: str = "main",
    version_no: int = 1,
    revision_counter: int = 1,
    items_spec: list[dict],
    groups_spec: list[dict] | None = None,
    responses_spec: list[dict],
):
    pv = WsPaperVersion(
        academic_year_id=ay_id,
        exam_event_id=ev_id,
        exam_name=exam_name,
        exam_date=exam_date,
        subject=subject,
        paper_variant=paper_variant,
        version_no=version_no,
        status="confirmed",
        revision_counter=revision_counter,
        stats_stale=0,
    )
    db.add(pv)
    db.flush()

    item_map: dict[str, WsPaperScoringItem] = {}
    for idx, spec in enumerate(items_spec, start=1):
        it = WsPaperScoringItem(
            paper_version_id=pv.id,
            item_id=spec["item_id"],
            col_key=spec.get("col_key", f"col:{spec['item_id']}"),
            source_col_index=spec.get("source_col_index", idx),
            source_label=spec.get("label", spec["item_id"]),
            question_no=spec.get("question_no"),
            sub_no=spec.get("sub_no"),
            paper_path=spec.get("paper_path"),
            question_type=spec.get("question_type"),
            scoring_mode=spec.get("scoring_mode", "regular"),
            group_key=spec.get("group_key"),
            group_label=spec.get("group_label"),
            max_points=spec.get("max_points"),
            max_points_source=spec.get("max_points_source", "paper" if spec.get("max_points") is not None else "unknown"),
            max_points_evidence=spec.get("max_points_evidence"),
            reference_answer=spec.get("reference_answer"),
            primary_kp=spec.get("primary_kp"),
            secondary_kps=spec.get("secondary_kps", []),
            review_status=spec.get("review_status", "confirmed"),
            confirm_seq=1 if spec.get("review_status", "confirmed") == "confirmed" else 0,
            sort_order=idx,
            has_answer_col=bool(spec.get("has_answer_col", False)),
        )
        db.add(it)
        db.flush()
        item_map[it.item_id] = it

    for gspec in groups_spec or []:
        g = WsPaperItemGroup(
            paper_version_id=pv.id,
            group_key=gspec["group_key"],
            group_label=gspec["group_label"],
            member_item_ids=gspec["member_item_ids"],
            max_points=gspec.get("max_points"),
            max_points_source=gspec.get("max_points_source", "rubric"),
            max_points_evidence=gspec.get("max_points_evidence"),
            confirm_seq=1,
            is_mixed=bool(gspec.get("is_mixed", False)),
        )
        db.add(g)

    ci = WsPaperClassImport(
        paper_version_id=pv.id,
        academic_year_id=ay_id,
        exam_event_id=ev_id,
        teaching_class_id=cls_id,
        filename="synthetic_e1.xlsx",
        file_format="xlsx",
        content_digest=f"e1-digest-{pv.id}-{cls_id}",
        status="confirmed",
    )
    db.add(ci)
    db.flush()

    for ridx, rspec in enumerate(responses_spec, start=1):
        resp = WsPaperStudentResponse(
            paper_version_id=pv.id,
            class_import_id=ci.id,
            teaching_class_id=cls_id,
            identity_id=rspec["identity_id"],
            student_name=rspec["student_name"],
            student_id_text=rspec.get("student_id_text"),
            row_index=ridx,
            match_status=rspec.get("match_status", "matched"),
            row_status=rspec.get("row_status", "committed"),
            check_notes=rspec.get("check_notes", []),
        )
        db.add(resp)
        db.flush()
        for item_id, sc_spec in (rspec.get("scores") or {}).items():
            it = item_map[item_id]
            db.add(
                WsPaperItemScore(
                    paper_version_id=pv.id,
                    response_id=resp.id,
                    scoring_item_id=it.id,
                    score=sc_spec.get("score"),
                    score_status=sc_spec.get("status", "scored"),
                    raw_score_text=sc_spec.get("raw_score_text"),
                    raw_answer=sc_spec.get("raw_answer"),
                )
            )

    db.commit()
    return pv.id, item_map


def test_e1_exact_loss_filtering_3_3_0_2_2_5_and_exclusions(client):
    """验收 1：3/3、0/2、2/5、缺考、空值、未选做、满分未知同时存在时，仅 0/2 和 2/5 两道题进入清单，共失 5 分；
    未标考点也能生成；展示卷面题号、得分/满分、失分、考点、作答、参考答案、页码；不含错因臆断。
    """
    db = SessionLocal()
    try:
        ay_id, ev_id, cls_id, roster = _seed_year_class(
            db,
            tag="acc1",
            year_name="2026-2027-e1-acc1",
            start_date=date(2026, 9, 1),
            end_date=date(2027, 7, 1),
            exam_name="合成月考E1-1",
            exam_date=date(2026, 10, 15),
            student_names=["合成甲", "合成全对", "合成缺数据"],
        )
        p_mixed, p_full, p_nodata = roster[0][0], roster[1][0], roster[2][0]

        items_spec = [
            {"item_id": "q1", "label": "第1题", "question_no": "1", "paper_path": "p1/Q1", "max_points": 3.0, "reference_answer": "A", "primary_kp": "牛顿定律", "has_answer_col": True},
            # Q2 故意不标考点（primary_kp=None）验证未标考点也能生成
            {"item_id": "q2", "label": "第2题", "question_no": "2", "paper_path": "p1/Q2", "max_points": 2.0, "reference_answer": "C", "primary_kp": None, "has_answer_col": True},
            {"item_id": "q3", "label": "第3题", "question_no": "3", "paper_path": "p2/Q3", "max_points": 5.0, "reference_answer": "12m/s", "primary_kp": "动能定理"},
            {"item_id": "q4", "label": "第4题", "question_no": "4", "paper_path": "p2/Q4", "max_points": 4.0, "primary_kp": "动量守恒"},
            {"item_id": "q5", "label": "第5题", "question_no": "5", "paper_path": "p3/Q5", "max_points": 4.0, "primary_kp": "圆周运动"},
            {"item_id": "q6", "label": "第6题(选做)", "question_no": "6", "paper_path": "p3/Q6", "max_points": 4.0, "scoring_mode": "optional", "primary_kp": "热力学"},
            {"item_id": "q7", "label": "第7题(满分未知)", "question_no": "7", "paper_path": "p4/Q7", "max_points": None, "max_points_source": "unknown", "primary_kp": "电磁感应"},
        ]

        responses_spec = [
            {
                "identity_id": p_mixed,
                "student_name": "合成甲",
                "student_id_text": "acc1-001",
                "scores": {
                    "q1": {"score": 3.0, "status": "scored", "raw_answer": "A"},
                    "q2": {"score": 0.0, "status": "zero", "raw_answer": "B"},
                    "q3": {"score": 2.0, "status": "scored", "raw_answer": "8m/s"},
                    "q4": {"score": None, "status": "absent"},
                    "q5": {"score": None, "status": "blank"},
                    "q6": {"score": None, "status": "optional_unselected"},
                    "q7": {"score": 1.0, "status": "scored"},
                },
            },
            {
                "identity_id": p_full,
                "student_name": "合成全对",
                "student_id_text": "acc1-002",
                "scores": {
                    "q1": {"score": 3.0, "status": "scored", "raw_answer": "A"},
                    "q2": {"score": 2.0, "status": "scored", "raw_answer": "C"},
                    "q3": {"score": 5.0, "status": "scored", "raw_answer": "12m/s"},
                    "q4": {"score": 4.0, "status": "scored"},
                    "q5": {"score": 4.0, "status": "scored"},
                    "q6": {"score": None, "status": "optional_unselected"},
                    "q7": {"score": 2.0, "status": "scored"},
                },
            },
            {
                "identity_id": p_nodata,
                "student_name": "合成缺数据",
                "student_id_text": "acc1-003",
                "scores": {
                    "q1": {"score": None, "status": "absent"},
                    "q2": {"score": None, "status": "absent"},
                    "q3": {"score": None, "status": "blank"},
                    "q4": {"score": None, "status": "absent"},
                    "q5": {"score": None, "status": "blank"},
                    "q6": {"score": None, "status": "optional_unselected"},
                    "q7": {"score": None, "status": "blank"},
                },
            },
        ]

        pv_id, _ = _add_paper_and_import(
            db,
            ay_id=ay_id,
            ev_id=ev_id,
            exam_name="合成月考E1-1",
            exam_date=date(2026, 10, 15),
            cls_id=cls_id,
            items_spec=items_spec,
            responses_spec=responses_spec,
        )
    finally:
        db.close()

    # 1) 验证混合场景学生：仅 q2 (0/2) 与 q3 (2/5) 进入失分清单，共失 5 分
    r = client.get(f"{API}/papers/{pv_id}/students/{p_mixed}", params={"academic_year_id": ay_id})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["summary"]["lost_unit_count"] == 2
    assert data["summary"]["loss_sum"] == 5.0
    assert data["summary"]["zero_unit_count"] == 1
    assert data["summary"]["partial_unit_count"] == 1
    assert data["summary"]["full_unit_count"] == 1

    loss_ids = [x["unit_id"] for x in data["loss_items"]]
    assert loss_ids == ["q2", "q3"]
    q2_item, q3_item = data["loss_items"]
    assert q2_item["score"] == 0.0 and q2_item["max_points"] == 2.0 and q2_item["loss"] == 2.0
    assert q2_item["category"] == "zero"
    assert q2_item["primary_kp"] is None  # 未标考点也能正常生成
    assert q2_item["raw_answer"] == "B" and q2_item["reference_answer"] == "C"
    assert q2_item["page_label"] == "p1" and q2_item["question_no"] == "2"

    assert q3_item["score"] == 2.0 and q3_item["max_points"] == 5.0 and q3_item["loss"] == 3.0
    assert q3_item["category"] == "partial"
    assert q3_item["primary_kp"] == "动能定理"
    assert q3_item["raw_answer"] == "8m/s" and q3_item["reference_answer"] == "12m/s"
    assert q3_item["page_label"] == "p2"

    # 非失分项分类校验：q1=full，q4/q5/q6/q7=indeterminable 且均不进入 loss_items
    by_id = {x["unit_id"]: x for x in data["items"]}
    assert by_id["q1"]["category"] == "full" and not by_id["q1"]["is_lost"]
    for uid in ("q4", "q5", "q6", "q7"):
        assert by_id[uid]["category"] == "indeterminable"
        assert by_id[uid]["is_lost"] is False

    # 绝不含错因臆断词
    blob = json.dumps(data, ensure_ascii=False)
    for bad in FORBIDDEN_CAUSAL_WORDS:
        assert bad not in blob, f"个人清单不得臆断错因：{bad}"

    # 2) 验证全对学生
    r_full = client.get(f"{API}/papers/{pv_id}/students/{p_full}", params={"academic_year_id": ay_id})
    assert r_full.status_code == 200
    d_full = r_full.json()
    assert d_full["loss_items"] == []
    assert d_full["summary"]["lost_unit_count"] == 0
    assert d_full["summary"]["loss_sum"] == 0.0
    assert d_full["summary"]["full_unit_count"] == 5

    # 3) 验证缺数据学生
    r_nd = client.get(f"{API}/papers/{pv_id}/students/{p_nodata}", params={"academic_year_id": ay_id})
    assert r_nd.status_code == 200
    d_nd = r_nd.json()
    assert d_nd["loss_items"] == []
    assert d_nd["summary"]["valid_unit_count"] == 0
    assert d_nd["summary"]["lost_unit_count"] == 0
    assert d_nd["summary"]["loss_sum"] is None

    # 4) 验证 E2 按版本预览接口：默认排除全对与缺数据学生，仅含合成甲及其 2 道失分题
    r_prev = client.get(
        f"{API}/papers/{pv_id}/loss-list-preview",
        params={"academic_year_id": ay_id, "mode": "personal_loss", "expected_revision_counter": 1},
    )
    assert r_prev.status_code == 200, r_prev.text
    prev = r_prev.json()
    assert prev["revision_check"] == {
        "expected_revision_counter": 1,
        "current_revision_counter": 1,
        "matched": True,
    }
    assert prev["assigned_student_count"] == 1
    assert prev["excluded_student_count"] == 2
    assert prev["students"][0]["identity_id"] == p_mixed
    assert [x["unit_id"] for x in prev["students"][0]["items"]] == ["q2", "q3"]
    assert prev["students"][0]["loss_sum"] == 5.0
    excl_by_id = {e["identity_id"]: e["exclude_reason"] for e in prev["excluded_students"]}
    assert "全对" in excl_by_id[p_full]
    assert "缺考" in excl_by_id[p_nodata]


def test_e1_group_whole_listed_once_without_fabricated_sub_reasons(client):
    """验收 2：只知道整题满分时最多列一次整题，子项不重复进入失分清单，不虚构分问错因。"""
    db = SessionLocal()
    try:
        ay_id, ev_id, cls_id, roster = _seed_year_class(
            db,
            tag="grp",
            year_name="2026-2027-e1-grp",
            start_date=date(2026, 9, 1),
            end_date=date(2027, 7, 1),
            exam_name="合成整组测试E1",
            exam_date=date(2026, 11, 1),
            student_names=["合成组生"],
        )
        pid = roster[0][0]
        pv_id, _ = _add_paper_and_import(
            db,
            ay_id=ay_id,
            ev_id=ev_id,
            exam_name="合成整组测试E1",
            exam_date=date(2026, 11, 1),
            cls_id=cls_id,
            items_spec=[
                {"item_id": "q17_1", "label": "17(1)", "question_no": "17", "sub_no": "1", "paper_path": "p3/Q17", "group_key": "g17", "group_label": "第17题", "max_points": None, "max_points_source": "unknown", "primary_kp": "动量守恒"},
                {"item_id": "q17_2", "label": "17(2)", "question_no": "17", "sub_no": "2", "paper_path": "p3/Q17", "group_key": "g17", "group_label": "第17题", "max_points": None, "max_points_source": "unknown", "primary_kp": "动量守恒"},
            ],
            groups_spec=[
                {"group_key": "g17", "group_label": "第17题", "member_item_ids": ["q17_1", "q17_2"], "max_points": 8.0, "max_points_source": "rubric", "max_points_evidence": "p3 整题 8 分"},
            ],
            responses_spec=[
                {
                    "identity_id": pid,
                    "student_name": "合成组生",
                    "scores": {
                        "q17_1": {"score": 2.0, "status": "scored"},
                        "q17_2": {"score": 3.0, "status": "scored"},
                    },
                }
            ],
        )
    finally:
        db.close()

    r = client.get(f"{API}/papers/{pv_id}/students/{pid}", params={"academic_year_id": ay_id})
    assert r.status_code == 200, r.text
    data = r.json()
    assert len(data["loss_items"]) == 1
    g_item = data["loss_items"][0]
    assert g_item["unit_id"] == "group:g17"
    assert g_item["unit_kind"] == "group_whole"
    assert g_item["category"] == "group_loss"
    assert g_item["score"] == 5.0 and g_item["max_points"] == 8.0 and g_item["loss"] == 3.0
    assert g_item["member_labels"] == ["17(1)", "17(2)"]
    assert data["summary"]["lost_unit_count"] == 1
    assert data["summary"]["group_loss_unit_count"] == 1
    assert data["summary"]["loss_sum"] == 3.0

    # 子项绝不进入失分清单
    sub_items = [x for x in data["items"] if x["unit_id"] in ("q17_1", "q17_2")]
    assert len(sub_items) == 2
    for sub in sub_items:
        assert sub["is_lost"] is False
        assert sub["category"] == "indeterminable"

    blob = json.dumps(data, ensure_ascii=False)
    for bad in FORBIDDEN_CAUSAL_WORDS:
        assert bad not in blob


def test_e1_cross_year_same_name_and_unauthorized_isolation(client):
    """验收 2：跨学年同名学生严格隔离，越权班级/学科访问一律 404。"""
    db = SessionLocal()
    try:
        ay1, ev1, cls1, roster1 = _seed_year_class(
            db,
            tag="y1",
            year_name="2025-2026-e1-iso",
            start_date=date(2025, 9, 1),
            end_date=date(2026, 7, 1),
            exam_name="旧学年期中",
            exam_date=date(2025, 11, 10),
            student_names=["合成同名"],
        )
        ay2, ev2, cls2, roster2 = _seed_year_class(
            db,
            tag="y2",
            year_name="2026-2027-e1-iso",
            start_date=date(2026, 9, 1),
            end_date=date(2027, 7, 1),
            exam_name="新学年期中",
            exam_date=date(2026, 11, 10),
            student_names=["合成同名"],
        )
        p_y1 = roster1[0][0]
        p_y2 = roster2[0][0]
        assert p_y1 != p_y2

        pv1, _ = _add_paper_and_import(
            db,
            ay_id=ay1,
            ev_id=ev1,
            exam_name="旧学年期中",
            exam_date=date(2025, 11, 10),
            cls_id=cls1,
            items_spec=[{"item_id": "q1", "label": "第1题", "max_points": 4.0}],
            responses_spec=[{"identity_id": p_y1, "student_name": "合成同名", "scores": {"q1": {"score": 1.0, "status": "scored"}}}],
        )
        pv2, _ = _add_paper_and_import(
            db,
            ay_id=ay2,
            ev_id=ev2,
            exam_name="新学年期中",
            exam_date=date(2026, 11, 10),
            cls_id=cls2,
            items_spec=[{"item_id": "q1", "label": "第1题", "max_points": 6.0}],
            responses_spec=[{"identity_id": p_y2, "student_name": "合成同名", "scores": {"q1": {"score": 2.0, "status": "scored"}}}],
        )
    finally:
        db.close()

    # 新学年查旧学年同名学生 -> 404
    r_cross1 = client.get(f"{API}/students/{p_y1}/papers", params={"academic_year_id": ay2})
    assert r_cross1.status_code == 404

    # 用新学年试卷查旧学年同名学生 -> 404
    r_cross2 = client.get(f"{API}/papers/{pv2}/students/{p_y1}", params={"academic_year_id": ay2})
    assert r_cross2.status_code == 404

    # 跨学科（未配置 409 或越权 404）/ 跨学年教学班越权访问（404）一律拒绝
    r_wrong_subj = client.get(f"{API}/papers/{pv2}/students/{p_y2}", params={"academic_year_id": ay2, "subject": "化学"})
    assert r_wrong_subj.status_code in (404, 409)
    r_wrong_cls = client.get(f"{API}/papers/{pv2}/loss-list-preview", params={"academic_year_id": ay2, "teaching_class_ids": str(cls1)})
    assert r_wrong_cls.status_code == 404

    # 各自学年正常查询仅看到各自试卷
    r_ok1 = client.get(f"{API}/students/{p_y1}/papers", params={"academic_year_id": ay1})
    assert r_ok1.status_code == 200
    assert [p["paper_version"]["id"] for p in r_ok1.json()["papers"]] == [pv1]
    assert r_ok1.json()["papers"][0]["loss_sum"] == 3.0

    r_ok2 = client.get(f"{API}/students/{p_y2}/papers", params={"academic_year_id": ay2})
    assert r_ok2.status_code == 200
    assert [p["paper_version"]["id"] for p in r_ok2.json()["papers"]] == [pv2]
    assert r_ok2.json()["papers"][0]["loss_sum"] == 4.0


def test_e1_matrix_profile_consistency_and_rescore_revision_sync(client):
    """验收 3：档案、矩阵、个人明细和 E2 预览结果及修订版本完全一致；
    重新核分（修改分值并确认）后四处同步显示当前修订版本与最新失分清单。
    """
    db = SessionLocal()
    try:
        ay_id, ev_id, cls_id, roster = _seed_year_class(
            db,
            tag="sync",
            year_name="2026-2027-e1-sync",
            start_date=date(2026, 9, 1),
            end_date=date(2027, 7, 1),
            exam_name="合成核分同步考",
            exam_date=date(2026, 12, 1),
            student_names=["合成同步生"],
        )
        pid = roster[0][0]
        pv_id, _ = _add_paper_and_import(
            db,
            ay_id=ay_id,
            ev_id=ev_id,
            exam_name="合成核分同步考",
            exam_date=date(2026, 12, 1),
            cls_id=cls_id,
            revision_counter=1,
            items_spec=[
                {"item_id": "q1", "label": "第1题", "max_points": 2.0, "primary_kp": "匀变速"},
                {"item_id": "q2", "label": "第2题", "max_points": 5.0, "primary_kp": "受力分析"},
            ],
            responses_spec=[
                {
                    "identity_id": pid,
                    "student_name": "合成同步生",
                    "scores": {
                        "q1": {"score": 0.0, "status": "zero"},
                        "q2": {"score": 2.0, "status": "scored"},
                    },
                }
            ],
        )
    finally:
        db.close()

    # 初始版本 r1：共失 2 + 3 = 5 分
    m1 = client.get(f"{API}/papers/{pv_id}/stats", params={"academic_year_id": ay_id}).json()
    d1 = client.get(f"{API}/papers/{pv_id}/students/{pid}", params={"academic_year_id": ay_id}).json()
    p1 = client.get(f"{API}/students/{pid}/papers", params={"academic_year_id": ay_id}).json()
    e1 = client.get(f"{API}/papers/{pv_id}/loss-list-preview", params={"academic_year_id": ay_id}).json()

    m1_row = m1["matrix"]["students"][0]
    assert m1["paper_version"]["revision_counter"] == 1
    assert d1["paper_version"]["revision_counter"] == 1
    assert p1["papers"][0]["paper_version"]["revision_counter"] == 1
    assert e1["paper_version"]["revision_counter"] == 1
    assert m1_row["lost_unit_count"] == d1["summary"]["lost_unit_count"] == p1["papers"][0]["loss_count"] == 2
    assert m1_row["loss_sum"] == d1["summary"]["loss_sum"] == p1["papers"][0]["loss_sum"] == e1["students"][0]["loss_sum"] == 5.0

    # 重新核分：通过 D3 确认接口把 q1 满分从 2 改为 4（触发 revision_counter 递增与 stats_stale）
    r_confirm = client.post(
        f"{API}/papers/{pv_id}/items/confirm",
        params={"academic_year_id": ay_id},
        json={
            "base_revision": 1,
            "items": [
                {
                    "item_id": "q1",
                    "max_points": 4.0,
                    "max_points_source": "rubric",
                    "max_points_evidence": "复核评分细则改为 4 分",
                }
            ],
        },
    )
    assert r_confirm.status_code == 200, r_confirm.text

    # 核分后：矩阵、个人明细、档案接口、E2 预览全部自动刷新为新版本且失分变为 4 + 3 = 7 分
    m2 = client.get(f"{API}/papers/{pv_id}/stats", params={"academic_year_id": ay_id}).json()
    d2 = client.get(f"{API}/papers/{pv_id}/students/{pid}", params={"academic_year_id": ay_id}).json()
    p2 = client.get(f"{API}/students/{pid}/papers", params={"academic_year_id": ay_id}).json()
    e2 = client.get(
        f"{API}/papers/{pv_id}/loss-list-preview",
        params={"academic_year_id": ay_id, "expected_revision_counter": 1},
    ).json()

    new_rev = m2["paper_version"]["revision_counter"]
    assert new_rev > 1
    assert d2["paper_version"]["revision_counter"] == new_rev
    assert p2["papers"][0]["paper_version"]["revision_counter"] == new_rev
    assert e2["paper_version"]["revision_counter"] == new_rev
    assert e2["revision_check"]["matched"] is False
    assert e2["revision_check"]["current_revision_counter"] == new_rev

    m2_row = m2["matrix"]["students"][0]
    assert m2_row["loss_sum"] == d2["summary"]["loss_sum"] == p2["papers"][0]["loss_sum"] == e2["students"][0]["loss_sum"] == 7.0


def test_e1_held_row_excluded_from_loss_list_preview(client):
    """暂缓行（即便已匹配 identity_id）在 personal_loss 与 full_paper 预览中均必须排除。"""
    db = SessionLocal()
    try:
        ay_id, ev_id, cls_id, roster = _seed_year_class(
            db,
            tag="held",
            year_name="2026-2027-e1-held",
            start_date=date(2026, 9, 1),
            end_date=date(2027, 7, 1),
            exam_name="合成暂缓行预览考",
            exam_date=date(2026, 12, 5),
            student_names=["合成正常生", "合成暂缓生"],
        )
        p_ok, p_held = roster[0][0], roster[1][0]
        pv_id, _ = _add_paper_and_import(
            db,
            ay_id=ay_id,
            ev_id=ev_id,
            exam_name="合成暂缓行预览考",
            exam_date=date(2026, 12, 5),
            cls_id=cls_id,
            items_spec=[
                {"item_id": "q1", "label": "第1题", "max_points": 5.0, "primary_kp": "受力分析"},
            ],
            responses_spec=[
                {
                    "identity_id": p_ok,
                    "student_name": "合成正常生",
                    "scores": {"q1": {"score": 2.0, "status": "scored"}},
                },
                {
                    "identity_id": p_held,
                    "student_name": "合成暂缓生",
                    "row_status": "held",
                    "check_notes": ["总分与小题分合计不一致"],
                    "scores": {"q1": {"score": 1.0, "status": "scored"}},
                },
            ],
        )
    finally:
        db.close()

    for mode in ("personal_loss", "full_paper"):
        r = client.get(
            f"{API}/papers/{pv_id}/loss-list-preview",
            params={"academic_year_id": ay_id, "mode": mode},
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["assigned_student_count"] == 1
        assert [s["identity_id"] for s in body["students"]] == [p_ok]
        excl = {e["identity_id"]: e["exclude_reason"] for e in body["excluded_students"]}
        assert p_held in excl
        assert "暂缓" in excl[p_held]


def test_e1_full_paper_preview_preserves_unknown_max_and_deduplicates_groups(client):
    """PR #48 P2-1：整卷预览收录与得分率计算资格解耦，保留满分未知与未选做选做题，
    按整组去重且跳过不计分项；同时 personal_loss 仍只返回真实失分题。
    """
    db = SessionLocal()
    try:
        ay_id, ev_id, cls_id, roster = _seed_year_class(
            db,
            tag="fullprev",
            year_name="2026-2027-e1-fullprev",
            start_date=date(2026, 9, 1),
            end_date=date(2027, 7, 1),
            exam_name="合成整卷预览E1",
            exam_date=date(2026, 12, 8),
            student_names=["合成甲"],
        )
        pid = roster[0][0]
        pv_id, _ = _add_paper_and_import(
            db,
            ay_id=ay_id,
            ev_id=ev_id,
            exam_name="合成整卷预览E1",
            exam_date=date(2026, 12, 8),
            cls_id=cls_id,
            items_spec=[
                {"item_id": "q1", "label": "第1题", "max_points": 3.0},
                {"item_id": "q2", "label": "第2题", "max_points": 2.0},
                {"item_id": "q3", "label": "第3题", "max_points": 5.0},
                {"item_id": "q4", "label": "第4题", "max_points": 4.0},
                {"item_id": "q5", "label": "第5题", "max_points": 4.0},
                {"item_id": "q6", "label": "第6题(选做)", "max_points": 4.0, "scoring_mode": "optional"},
                {"item_id": "q7", "label": "第7题(满分未知)", "max_points": None, "max_points_source": "unknown"},
                {"item_id": "q17_1", "label": "17(1)", "group_key": "g17", "group_label": "第17题", "max_points": 3.0},
                {"item_id": "q17_2", "label": "17(2)", "group_key": "g17", "group_label": "第17题", "max_points": None, "max_points_source": "unknown"},
                {"item_id": "q_excl", "label": "不计分说明题", "max_points": 2.0, "scoring_mode": "excluded"},
            ],
            groups_spec=[
                {"group_key": "g17", "group_label": "第17题", "member_item_ids": ["q17_1", "q17_2"], "max_points": 8.0, "max_points_source": "rubric", "max_points_evidence": "整题8分"},
            ],
            responses_spec=[
                {
                    "identity_id": pid,
                    "student_name": "合成甲",
                    "scores": {
                        "q1": {"score": 3.0, "status": "scored"},
                        "q2": {"score": 0.0, "status": "zero"},
                        "q3": {"score": 2.0, "status": "scored"},
                        "q4": {"score": None, "status": "absent"},
                        "q5": {"score": None, "status": "blank"},
                        "q6": {"score": None, "status": "optional_unselected"},
                        "q7": {"score": 1.0, "status": "scored"},
                        "q17_1": {"score": 2.0, "status": "scored"},
                        "q17_2": {"score": 3.0, "status": "scored"},
                        "q_excl": {"score": 0.0, "status": "zero"},
                    },
                }
            ],
        )
    finally:
        db.close()

    r_full = client.get(
        f"{API}/papers/{pv_id}/loss-list-preview",
        params={"academic_year_id": ay_id, "mode": "full_paper"},
    )
    assert r_full.status_code == 200, r_full.text
    full_body = r_full.json()
    stu = full_body["students"][0]
    ids = [x["unit_id"] for x in stu["items"]]
    assert ids == ["q1", "q2", "q3", "q4", "q5", "q6", "q7", "group:g17"]
    assert stu["item_count"] == len(ids) == 8

    by_id = {x["unit_id"]: x for x in stu["items"]}
    assert by_id["q7"]["category"] == "indeterminable"
    assert by_id["q7"]["is_lost"] is False
    assert by_id["q7"]["max_points"] is None
    assert by_id["q7"]["rate_status"] == "unknown_max"
    assert by_id["q7"]["rate_reason"]
    assert by_id["group:g17"]["unit_kind"] == "group_whole"
    assert by_id["group:g17"]["max_points"] == 8.0

    # personal_loss 仍只返回真实失分题（q2, q3, group:g17）
    r_loss = client.get(
        f"{API}/papers/{pv_id}/loss-list-preview",
        params={"academic_year_id": ay_id, "mode": "personal_loss"},
    )
    assert r_loss.status_code == 200, r_loss.text
    loss_ids = [x["unit_id"] for x in r_loss.json()["students"][0]["items"]]
    assert loss_ids == ["q2", "q3", "group:g17"]


def test_e1_selected_units_preview_deduplicates_unit_ids_in_order(client):
    """PR #48 P2-2：selected_units 重复传入 unit_ids 时按首次出现顺序去重，
    保证 item_count 与明细长度严格一致、不生成重复订正快照。
    """
    db = SessionLocal()
    try:
        ay_id, ev_id, cls_id, roster = _seed_year_class(
            db,
            tag="dedup",
            year_name="2026-2027-e1-dedup",
            start_date=date(2026, 9, 1),
            end_date=date(2027, 7, 1),
            exam_name="合成去重预览E1",
            exam_date=date(2026, 12, 9),
            student_names=["合成甲"],
        )
        pid = roster[0][0]
        pv_id, _ = _add_paper_and_import(
            db,
            ay_id=ay_id,
            ev_id=ev_id,
            exam_name="合成去重预览E1",
            exam_date=date(2026, 12, 9),
            cls_id=cls_id,
            items_spec=[
                {"item_id": "q2", "label": "第2题", "max_points": 2.0},
                {"item_id": "q3", "label": "第3题", "max_points": 5.0},
            ],
            responses_spec=[
                {
                    "identity_id": pid,
                    "student_name": "合成甲",
                    "scores": {
                        "q2": {"score": 0.0, "status": "zero"},
                        "q3": {"score": 2.0, "status": "scored"},
                    },
                }
            ],
        )
    finally:
        db.close()

    r1 = client.get(
        f"{API}/papers/{pv_id}/loss-list-preview",
        params={"academic_year_id": ay_id, "mode": "selected_units", "unit_ids": "q2,q2"},
    )
    assert r1.status_code == 200, r1.text
    s1 = r1.json()["students"][0]
    assert [x["unit_id"] for x in s1["items"]] == ["q2"]
    assert s1["item_count"] == len(s1["items"]) == 1

    r2 = client.get(
        f"{API}/papers/{pv_id}/loss-list-preview",
        params={"academic_year_id": ay_id, "mode": "selected_units", "unit_ids": "q3,q2,q3,q2"},
    )
    assert r2.status_code == 200, r2.text
    s2 = r2.json()["students"][0]
    assert [x["unit_id"] for x in s2["items"]] == ["q3", "q2"]
    assert s2["item_count"] == len(s2["items"]) == 2


