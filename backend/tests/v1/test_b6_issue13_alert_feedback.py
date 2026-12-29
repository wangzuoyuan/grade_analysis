"""Issue #13 (B6) 预警有效性反馈综合验收测试。

全部使用独立临时目录与合成数据，覆盖：
1. 验收 1：10 条提醒只核查 4 条（3 条有帮助）→ 统计显示 3/4 与覆盖 4/10；分母为零显示「暂无」；
2. 验收 2：同一考试重算 alert_key 稳定不重复计数；规则版本变更保留旧版本反馈；同人多规则可分别反馈；
3. 验收 3：补选（already_warned）、未提醒抽查与处置分别核对；复查完成率与导入至形成名单耗时只陈述事实；
4. 反馈修改/撤回的版本行追溯；班主任/教学双域隔离与越界 404；
5. 旧库 0024 升级 0025、幂等重跑、降级回滚与备份恢复。
"""

import os
import shutil
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest


@pytest.fixture()
def b6_env(tmp_path, monkeypatch):
    """隔离 EXAM_TRACKER_DIR / BACKUP_DIR，创建班主任 + 教学双域合成数据。

    班主任域：10 名下滑学生（各恰好 1 条 short_term_decline 系统提醒）+
    2 名平稳学生（未提醒，作为抽查候选）。教学域：下滑/进步/平稳各一名。
    """
    data_dir = tmp_path / "data"
    backup_dir = tmp_path / "backups"
    data_dir.mkdir()
    backup_dir.mkdir()
    monkeypatch.setenv("EXAM_TRACKER_DIR", str(data_dir))
    monkeypatch.setenv("EXAM_TRACKER_BACKUP_DIR", str(backup_dir))

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    import app.db.models as db_models
    from app.db.schema import ensure_app_schema

    db_path = data_dir / "exam_tracker.db"
    engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False},
    )
    monkeypatch.setattr(db_models, "engine", engine)
    monkeypatch.setattr(db_models, "SessionLocal", sessionmaker(autocommit=False, autoflush=False, bind=engine))
    ensure_app_schema()

    from fastapi.testclient import TestClient
    from app.main import app
    from app.db.models import HomeworkSetting, Teacher
    from app.db.workspace_models import (
        AcademicYear,
        AdministrativeClass,
        Enrollment,
        ScoreFact,
        TeachingClass,
        TeachingClassMember,
        TeachingExamScope,
        WsStudentAlias,
        WsStudentIdentity,
    )

    today = date.today()
    ay_start = today - timedelta(days=120)
    ay_end = today + timedelta(days=120)

    db = db_models.SessionLocal()
    try:
        db.merge(Teacher(id=1, name="合成教师", target_class_high1=1))
        db.merge(HomeworkSetting(key="active_grade", value="1"))
        db.flush()

        ay = AcademicYear(name="2026-2027合成学年", start_date=ay_start, end_date=ay_end)
        db.add(ay)
        db.flush()

        h_cls = AdministrativeClass(academic_year_id=ay.id, grade=1, class_num=1, label="高一(1)班")
        t_cls = TeachingClass(academic_year_id=ay.id, grade=1, subject="物理", label="高一物理1班")
        db.add_all([h_cls, t_cls])
        db.flush()

        # 班主任域：drop1..drop10 各 1 条下滑提醒；steady1/steady2 平稳（未提醒）
        h_names = {f"drop{i}": f"反馈甲{i}" for i in range(1, 11)}
        h_names.update({"steady1": "平稳甲", "steady2": "平稳乙"})
        h_ids = {}
        for idx, (k, name) in enumerate(h_names.items(), start=1):
            ident = WsStudentIdentity(data_domain="homeroom", display_name=name)
            db.add(ident)
            db.flush()
            h_ids[k] = ident.id
            db.add(
                WsStudentAlias(
                    identity_id=ident.id,
                    data_domain="homeroom",
                    academic_year_id=ay.id,
                    alias_value=f"27010{idx:02d}",
                    valid_from=ay_start,
                )
            )
            db.add(Enrollment(admin_class_id=h_cls.id, identity_id=ident.id, valid_from=ay_start, status="active"))

        t_names = {"drop": "教学甲", "improve": "教学乙", "steady": "教学丙"}
        t_ids = {}
        for idx, (k, name) in enumerate(t_names.items(), start=1):
            ident = WsStudentIdentity(data_domain="teaching", display_name=name)
            db.add(ident)
            db.flush()
            t_ids[k] = ident.id
            db.add(
                WsStudentAlias(
                    identity_id=ident.id,
                    data_domain="teaching",
                    academic_year_id=ay.id,
                    alias_value=f"T6{idx}",
                    valid_from=ay_start,
                )
            )
            db.add(TeachingClassMember(teaching_class_id=t_cls.id, identity_id=ident.id, valid_from=ay_start))

        d1 = today - timedelta(days=40)
        d2 = today - timedelta(days=10)

        def add_h_score(pid, exam_name, exam_date, rank, raw_score=260.0):
            db.add(
                ScoreFact(
                    data_domain="homeroom",
                    academic_year_id=ay.id,
                    exam_name=exam_name,
                    exam_date=exam_date,
                    class_ref_id=h_cls.id,
                    identity_id=pid,
                    total_type="主三门",
                    score=raw_score,
                    xueji_rank=rank,
                    grade_rank=rank,
                    grade_percentile=round(rank / 500.0, 4) if rank is not None else None,
                    source="synthetic",
                )
            )

        # 10 名下滑学生：两场考试、一次相邻比较后退 100 名（≥ 阈值）→ 各恰好 1 条短期下降事实
        for i in range(1, 11):
            add_h_score(h_ids[f"drop{i}"], "月考", d1, 100 + i)
            add_h_score(h_ids[f"drop{i}"], "期末", d2, 200 + i)
        # 2 名平稳学生：名次不变（无提醒）
        add_h_score(h_ids["steady1"], "月考", d1, 150)
        add_h_score(h_ids["steady1"], "期末", d2, 150)
        add_h_score(h_ids["steady2"], "月考", d1, 180)
        add_h_score(h_ids["steady2"], "期末", d2, 180)

        # 教学域考试与成绩（高一物理 → 年级前百分位）
        t_exams = {}
        for ex_name, ex_date in (("月考", d1), ("期末", d2)):
            tes = TeachingExamScope(academic_year_id=ay.id, grade=1, subject="物理", exam_name=ex_name, exam_date=ex_date)
            db.add(tes)
            db.flush()
            t_exams[ex_name] = tes.id

        def add_t_score(pid, exam_name, exam_date, pct, raw=80.0):
            db.add(
                ScoreFact(
                    data_domain="teaching",
                    academic_year_id=ay.id,
                    exam_name=exam_name,
                    exam_date=exam_date,
                    class_ref_id=t_cls.id,
                    teaching_exam_id=t_exams[exam_name],
                    identity_id=pid,
                    subject="物理",
                    score=raw,
                    grade_percentile=pct,
                    source="synthetic",
                )
            )

        add_t_score(t_ids["drop"], "月考", d1, 0.20, 88.0)
        add_t_score(t_ids["drop"], "期末", d2, 0.40, 72.0)  # 明显下滑
        add_t_score(t_ids["improve"], "月考", d1, 0.50, 68.0)
        add_t_score(t_ids["improve"], "期末", d2, 0.30, 85.0)  # 显著进步（表扬，不是预警）
        add_t_score(t_ids["steady"], "月考", d1, 0.30, 80.0)
        add_t_score(t_ids["steady"], "期末", d2, 0.30, 80.0)  # 平稳

        ay_id = ay.id
        h_cls_id = h_cls.id
        t_cls_id = t_cls.id
        db.commit()
    finally:
        db.close()

    client = TestClient(app)
    return {
        "client": client,
        "ay_id": ay_id,
        "h_cls_id": h_cls_id,
        "t_cls_id": t_cls_id,
        "h_ids": h_ids,
        "t_ids": t_ids,
        "today": today,
        "d1": d1,
        "d2": d2,
        "db_path": db_path,
        "tmp_path": tmp_path,
    }


HQ_PARAMS = "/api/v1/homeroom/diagnosis/attention-queue"
TQ_PARAMS = "/api/v1/teaching/diagnosis/attention-queue"
HQ_FEEDBACK = "/api/v1/homeroom/diagnosis/alert-feedback"
TQ_FEEDBACK = "/api/v1/teaching/diagnosis/alert-feedback"
HQ_STATS = "/api/v1/homeroom/diagnosis/research/alert-effectiveness"
TQ_STATS = "/api/v1/teaching/diagnosis/research/alert-effectiveness"
HQ_SAMPLES = "/api/v1/homeroom/diagnosis/research/missed-alert-samples"


def _alert_sources(queue_body):
    """队列 → [(item, source)]，仅含带 alert_key 的提醒实例（系统预警 + 到期复查）。"""
    rows = []
    for item in queue_body.get("items") or []:
        for source in item.get("sources") or []:
            if source.get("alert_key"):
                rows.append((item, source))
    return rows


def _feedback_payload(person_id, source, feedback, comment=None):
    return {
        "person_id": person_id,
        "alert_key": source["alert_key"],
        "feedback": feedback,
        "comment": comment,
        "alert_meta": {
            "alert_kind": source["kind"],
            "fact_code": source.get("fact_code"),
            "record_id": source.get("record_id"),
            "exam_key": source.get("exam_key"),
            "exam_name": source.get("exam_name"),
            "rules_version": source.get("rules_version"),
            "evidence_snapshot": {"label": source.get("label"), "detail": source.get("detail")},
        },
    }


def test_acceptance_10_alerts_review_4_shows_3_of_4_and_4_of_10(b6_env):
    """验收 1：10 条提醒只核查 4 条（3 helpful + 1 duplicate）→ 显示 3/4 与覆盖 4/10；队列回显 current_feedback。"""
    client = b6_env["client"]
    ay_id = b6_env["ay_id"]
    h_cls_id = b6_env["h_cls_id"]

    q1 = client.get(HQ_PARAMS, params={"academic_year_id": ay_id, "class_id": h_cls_id})
    assert q1.status_code == 200, q1.text
    body1 = q1.json()
    alerts1 = _alert_sources(body1)
    assert len(alerts1) == 10, f"合成数据应恰好产生 10 条系统提醒实例，实际 {len(alerts1)}"
    assert all(item["feedback_slot"]["rules_version"] for item, _ in alerts1)
    assert all(source["current_feedback"] is None for _, source in alerts1)

    # 只核查前 4 条：3 条有帮助、1 条重复（其余 6 条跳过——反馈可跳过）
    judgments = ["helpful", "helpful", "helpful", "duplicate"]
    alert_keys = []
    for (item, source), verdict in zip(alerts1[:4], judgments):
        res = client.post(
            HQ_FEEDBACK,
            params={"academic_year_id": ay_id, "class_id": h_cls_id},
            json=_feedback_payload(item["person_id"], source, verdict),
        )
        assert res.status_code == 200, res.text
        payload = res.json()
        assert payload["is_new"] is True and payload["version_no"] == 1
        alert_keys.append(source["alert_key"])

    # 同一考试重算：alert_key 全部稳定不变（验收 2 前置）
    body2 = client.get(HQ_PARAMS, params={"academic_year_id": ay_id, "class_id": h_cls_id}).json()
    alerts2 = _alert_sources(body2)
    assert [s["alert_key"] for _, s in alerts2] == [s["alert_key"] for _, s in alerts1]
    # 队列回显当前反馈：前 4 条带值，其余 None
    fb_map = {s["alert_key"]: s["current_feedback"] for _, s in alerts2}
    for key, verdict in zip(alert_keys, judgments):
        assert fb_map[key] is not None and fb_map[key]["feedback"] == verdict

    stats = client.get(HQ_STATS, params={"academic_year_id": ay_id, "class_id": h_cls_id}).json()
    assert stats["totals"]["total_alerts"] == 10
    assert stats["totals"]["reviewed_n"] == 4
    assert stats["totals"]["coverage_text"] == "4/10"
    assert stats["totals"]["helpful_text"] == "3/4"
    assert stats["rules_version"]
    # 同一规则（short_term_decline）聚合为一组：total 10 / reviewed 4 / helpful 3
    rule = next(r for r in stats["rules"] if r["fact_code"] == "short_term_decline")
    assert rule["total_alerts"] == 10
    assert rule["reviewed_n"] == 4
    assert rule["helpful_n"] == 3
    assert rule["coverage_text"] == "4/10" and rule["helpful_text"] == "3/4"
    # 未核查的 6 条不计入任何占比：duplicate 1/4、误报 0/4
    assert rule["duplicate_text"] == "1/4" and rule["false_positive_text"] == "0/4"
    # 因果红线：limitations 明确不宣称干预因果效果
    assert any("因果" in item for item in stats["limitations"])


def test_zero_denominator_shows_none(b6_env):
    """验收 1（分母为零）：无提醒的教学域平稳班统计显示「暂无」。"""
    client = b6_env["client"]
    ay_id = b6_env["ay_id"]
    h_cls_id = b6_env["h_cls_id"]
    t_cls_id = b6_env["t_cls_id"]

    tq = client.get(
        TQ_PARAMS, params={"academic_year_id": ay_id, "teaching_class_id": t_cls_id, "subject": "物理"}
    )
    assert tq.status_code == 200, tq.text
    # 教学甲下滑（1 条提醒）、教学乙是表扬（praise 不是预警）、教学丙平稳
    assert len(_alert_sources(tq.json())) == 1

    # 零分母窗口：班主任域锚定「月考」（月考时无人下降）→ 该窗口分母为零
    hq = client.get(HQ_PARAMS, params={"academic_year_id": ay_id, "class_id": h_cls_id}).json()
    month_exam = next(e for e in hq["exams"] if e["exam_name"] == "月考")
    stats = client.get(
        HQ_STATS,
        params={"academic_year_id": ay_id, "class_id": h_cls_id, "exam_key": month_exam["exam_key"]},
    ).json()
    assert stats["totals"]["total_alerts"] == 0
    assert stats["totals"]["coverage_text"] == "暂无"
    assert stats["totals"]["helpful_text"] == "暂无"
    assert stats["rules"] == []


def test_resubmission_and_recalc_no_duplicate_count(b6_env):
    """验收 2：重算同一考试不重复计数——重复拉队列、重复提交同值反馈都不改变统计。"""
    client = b6_env["client"]
    ay_id = b6_env["ay_id"]
    h_cls_id = b6_env["h_cls_id"]

    body = client.get(HQ_PARAMS, params={"academic_year_id": ay_id, "class_id": h_cls_id}).json()
    first_item, first_source = _alert_sources(body)[0]
    res = client.post(
        HQ_FEEDBACK,
        params={"academic_year_id": ay_id, "class_id": h_cls_id},
        json=_feedback_payload(first_item["person_id"], first_source, "helpful"),
    )
    assert res.status_code == 200
    assert res.json()["version_no"] == 1

    # 同值重复提交：幂等（不追加版本行）
    res_again = client.post(
        HQ_FEEDBACK,
        params={"academic_year_id": ay_id, "class_id": h_cls_id},
        json=_feedback_payload(first_item["person_id"], first_source, "helpful"),
    )
    assert res_again.status_code == 200
    assert res_again.json()["is_new"] is False
    assert res_again.json()["version_no"] == 1

    # 重算队列后再拉统计：分母与已核查都不变（不重复计数）
    for _ in range(2):
        client.get(HQ_PARAMS, params={"academic_year_id": ay_id, "class_id": h_cls_id})
    stats = client.get(HQ_STATS, params={"academic_year_id": ay_id, "class_id": h_cls_id}).json()
    assert stats["totals"]["total_alerts"] == 10
    assert stats["totals"]["reviewed_n"] == 1
    assert stats["totals"]["coverage_text"] == "1/10"


def test_rules_version_change_preserves_old_feedback(b6_env):
    """验收 2：规则版本变更产生新键——旧版本反馈按版本单列保留，旧事实不丢。"""
    from app.diagnosis import thresholds as th

    client = b6_env["client"]
    ay_id = b6_env["ay_id"]
    h_cls_id = b6_env["h_cls_id"]

    body = client.get(HQ_PARAMS, params={"academic_year_id": ay_id, "class_id": h_cls_id}).json()
    alerts = _alert_sources(body)
    assert all(s["rules_version"] == th.RULES_VERSION for _, s in alerts)
    item, source = alerts[0]
    res = client.post(
        HQ_FEEDBACK,
        params={"academic_year_id": ay_id, "class_id": h_cls_id},
        json=_feedback_payload(item["person_id"], source, "helpful"),
    )
    assert res.status_code == 200

    # 规则版本提升（facts-v1 → facts-v2）：队列产生全新 alert_key 集合。
    # 直接改模块常量并 try/finally 复原（monkeypatch.undo 会连 fixture 的
    # engine/env 一起撤销，不能用）。
    original_version = th.RULES_VERSION
    try:
        th.RULES_VERSION = "facts-v2"
        body_v2 = client.get(HQ_PARAMS, params={"academic_year_id": ay_id, "class_id": h_cls_id}).json()
        alerts_v2 = _alert_sources(body_v2)
        assert len(alerts_v2) == 10
        assert all(s["rules_version"] == "facts-v2" for _, s in alerts_v2)
        assert {s["alert_key"] for _, s in alerts_v2}.isdisjoint({s["alert_key"] for _, s in alerts})

        stats = client.get(HQ_STATS, params={"academic_year_id": ay_id, "class_id": h_cls_id}).json()
        # 新版本分母重置为 10/未核查 0；旧版本反馈单列保留（每版本一行事实）
        assert stats["totals"]["total_alerts"] == 10
        assert stats["totals"]["reviewed_n"] == 0
        assert stats["totals"]["coverage_text"] == "0/10"
        assert any(row["feedback_n"] >= 1 for row in stats["historical_versions"])
    finally:
        th.RULES_VERSION = original_version

    # 恢复版本后旧反馈重新回到当前集合
    stats_restored = client.get(HQ_STATS, params={"academic_year_id": ay_id, "class_id": h_cls_id}).json()
    assert stats_restored["totals"]["reviewed_n"] == 1


def test_multi_rule_feedback_per_alert(b6_env):
    """验收 2：同人同时命中成绩下滑与作业异常两条规则 → 两个提醒实例可分别反馈。"""
    from app.db.models import SessionLocal
    from app.db.workspace_models import HomeworkAssignment, HomeworkSubmission

    client = b6_env["client"]
    ay_id = b6_env["ay_id"]
    h_cls_id = b6_env["h_cls_id"]
    h_ids = b6_env["h_ids"]
    today = b6_env["today"]

    # 给 drop1 追加连续缺交作业（连缺 2 天 ≥ 阈值 → homework_streak 事实）
    import json as _json

    db = SessionLocal()
    try:
        expected = _json.dumps([h_ids["drop1"], h_ids["steady1"]])
        for offset in (2, 1):
            asg = HomeworkAssignment(
                data_domain="homeroom",
                class_ref_id=h_cls_id,
                academic_year_id=ay_id,
                subject="数学",
                homework_type="每日作业",
                assigned_date=today - timedelta(days=offset),
                batch_token=f"b6-hw-{offset}",
                expected_members_json=expected,
                status="active",
            )
            db.add(asg)
            db.flush()
            db.add(HomeworkSubmission(assignment_id=asg.id, person_id=h_ids["drop1"], submission_status="missing"))
        db.commit()
    finally:
        db.close()

    body = client.get(HQ_PARAMS, params={"academic_year_id": ay_id, "class_id": h_cls_id}).json()
    drop1_rows = [
        (item, s)
        for item, s in _alert_sources(body)
        if item["person_id"] == h_ids["drop1"]
    ]
    kinds = sorted(s["kind"] for _, s in drop1_rows)
    assert kinds == ["homework_risk", "score_decline"], f"同人两条规则应各自成实例，实际 {kinds}"
    assert len({s["alert_key"] for _, s in drop1_rows}) == 2

    # 分别反馈：成绩下滑=有帮助、作业异常=数据有误
    verdicts = {"score_decline": "helpful", "homework_risk": "bad_data"}
    for _, source in drop1_rows:
        res = client.post(
            HQ_FEEDBACK,
            params={"academic_year_id": ay_id, "class_id": h_cls_id},
            json=_feedback_payload(h_ids["drop1"], source, verdicts[source["kind"]]),
        )
        assert res.status_code == 200, res.text

    stats = client.get(HQ_STATS, params={"academic_year_id": ay_id, "class_id": h_cls_id}).json()
    by_code = {r["rule_key"]: r for r in stats["rules"]}
    score_rule = next(r for key, r in by_code.items() if r["kind"] == "score_decline")
    hw_rule = next(r for key, r in by_code.items() if r["kind"] == "homework_risk")
    assert score_rule["helpful_n"] == 1 and score_rule["reviewed_n"] == 1
    assert hw_rule["bad_data_n"] == 1 and hw_rule["helpful_n"] == 0
    # 同人两条规则只占提醒分母的两条实例（不合并、不丢）
    assert stats["totals"]["total_alerts"] == 11


def test_feedback_revision_and_retract_history(b6_env):
    """反馈修改/撤回 = 追加版本行：旧行原样保留（可追溯），统计按当前 active 版本计。"""
    from app.db.models import SessionLocal
    from app.db.workspace_models import WsAlertFeedback

    client = b6_env["client"]
    ay_id = b6_env["ay_id"]
    h_cls_id = b6_env["h_cls_id"]

    body = client.get(HQ_PARAMS, params={"academic_year_id": ay_id, "class_id": h_cls_id}).json()
    item, source = _alert_sources(body)[0]
    params = {"academic_year_id": ay_id, "class_id": h_cls_id}
    key = source["alert_key"]

    r1 = client.post(HQ_FEEDBACK, params=params, json=_feedback_payload(item["person_id"], source, "helpful"))
    assert r1.status_code == 200
    r2 = client.post(
        HQ_FEEDBACK,
        params=params,
        json={**_feedback_payload(item["person_id"], source, "false_positive"), "comment": "名次没降，判断有误"},
    )
    assert r2.status_code == 200 and r2.json()["version_no"] == 2

    db = SessionLocal()
    try:
        rows = (
            db.query(WsAlertFeedback)
            .filter(
                WsAlertFeedback.person_id == item["person_id"],
                WsAlertFeedback.alert_key == key,
            )
            .order_by(WsAlertFeedback.version_no)
            .all()
        )
        assert [(r.version_no, r.active, r.feedback) for r in rows] == [
            (1, 0, "helpful"),
            (2, 1, "false_positive"),
        ]
        assert rows[1].comment == "名次没降，判断有误"
        # 元数据锁定首版：fact_code/rules_version 两个版本一致
        assert rows[0].fact_code == rows[1].fact_code == "short_term_decline"
        assert rows[0].rules_version == rows[1].rules_version
    finally:
        db.close()

    # 撤回 = retracted 独立版本行：历史仍在，统计不再计入已核查
    r3 = client.post(HQ_FEEDBACK, params=params, json=_feedback_payload(item["person_id"], source, "retracted"))
    assert r3.status_code == 200 and r3.json()["version_no"] == 3
    stats = client.get(HQ_STATS, params=params).json()
    assert stats["totals"]["reviewed_n"] == 0

    db = SessionLocal()
    try:
        n_rows = (
            db.query(WsAlertFeedback)
            .filter(WsAlertFeedback.person_id == item["person_id"], WsAlertFeedback.alert_key == key)
            .count()
        )
        assert n_rows == 3
    finally:
        db.close()

    # 无反馈时撤回 → 422（不造行）
    item_b, source_b = _alert_sources(body)[1]
    r4 = client.post(HQ_FEEDBACK, params=params, json=_feedback_payload(item_b["person_id"], source_b, "retracted"))
    assert r4.status_code == 422
    # 首次反馈缺 alert_meta → 422（要求附元数据）
    r5 = client.post(
        HQ_FEEDBACK,
        params=params,
        json={"person_id": item_b["person_id"], "alert_key": source_b["alert_key"], "feedback": "helpful"},
    )
    assert r5.status_code == 422


def test_manual_add_already_warned_flagged(b6_env):
    """验收 3：补选时刻记录「系统是否原已提醒」（already_warned），补选统计分别可核对。"""
    client = b6_env["client"]
    ay_id = b6_env["ay_id"]
    h_cls_id = b6_env["h_cls_id"]
    h_ids = b6_env["h_ids"]
    params = {"academic_year_id": ay_id, "class_id": h_cls_id}

    # 已被系统提醒的学生补选 → already_warned=1；平稳学生补选 → 0
    body = client.get(HQ_PARAMS, params=params).json()
    drop_item = next(it for it in body["items"] if any(s.get("alert_key") for s in it["sources"]))
    r1 = client.post(
        "/api/v1/homeroom/diagnosis/attention-queue/actions",
        params=params,
        json={"person_id": drop_item["person_id"], "action_type": "manual_add", "reason": "系统已提醒仍补选"},
    )
    assert r1.status_code == 200, r1.text
    assert r1.json()["already_warned"] == 1

    r2 = client.post(
        "/api/v1/homeroom/diagnosis/attention-queue/actions",
        params=params,
        json={"person_id": h_ids["steady1"], "action_type": "manual_add", "reason": "课堂观察补选"},
    )
    assert r2.status_code == 200, r2.text
    assert r2.json()["already_warned"] == 0

    stats = client.get(HQ_STATS, params=params).json()
    sup = stats["supplements"]
    assert sup["manual_add_total"] == 2
    assert sup["already_warned_n"] == 1
    assert sup["not_already_warned_n"] == 1
    assert sup["unknown_n"] == 0
    assert "绝不把补选总数当漏报率" in sup["note"]


def test_missed_alert_sampling_batch_stable_and_ratio(b6_env):
    """验收 3：未提醒抽查——批次稳定可复现、只含未提醒学生、漏报率只按已核查计。"""
    client = b6_env["client"]
    ay_id = b6_env["ay_id"]
    h_cls_id = b6_env["h_cls_id"]
    h_ids = b6_env["h_ids"]
    params = {"academic_year_id": ay_id, "class_id": h_cls_id}

    gen1 = client.post(HQ_SAMPLES, params=params)
    assert gen1.status_code == 200, gen1.text
    batch1 = gen1.json()
    assert batch1["reused"] is False
    picked1 = sorted(s["person_id"] for s in batch1["samples"])
    # 未提醒成员只有 steady1/steady2 → 全量纳入且不含任何被提醒学生
    assert picked1 == sorted([h_ids["steady1"], h_ids["steady2"]])
    assert all(s["check_status"] == "pending" for s in batch1["samples"])

    # 同日重复生成：复用同一批次，不重复抽样
    gen2 = client.post(HQ_SAMPLES, params=params).json()
    assert gen2["reused"] is True
    assert gen2["batch_id"] == batch1["batch_id"]
    assert sorted(s["person_id"] for s in gen2["samples"]) == picked1

    # 核查：steady1 属漏报、steady2 合理缺失
    chk1 = client.post(
        f"{HQ_SAMPLES}/check",
        params=params,
        json={"person_id": h_ids["steady1"], "batch_id": batch1["batch_id"], "check": "missed"},
    )
    assert chk1.status_code == 200, chk1.text
    chk2 = client.post(
        f"{HQ_SAMPLES}/check",
        params=params,
        json={"person_id": h_ids["steady2"], "batch_id": batch1["batch_id"], "check": "not_missing"},
    )
    assert chk2.status_code == 200, chk2.text

    stats = client.get(HQ_STATS, params=params).json()
    sampling = stats["missed_alert_sampling"]
    assert sampling["sampled_n"] == 2
    assert sampling["checked_n"] == 2
    assert sampling["missed_n"] == 1
    assert sampling["pending_n"] == 0
    assert sampling["missed_ratio_text"] == "1/2"
    assert sampling["latest_batch_id"] == batch1["batch_id"]
    assert "漏报率=漏报数/已核查抽查数" in sampling["note"]
    assert "绝不把补选总数当漏报率" in stats["supplements"]["note"]

    # 未核查不进占比：再生成第二天批次（构造 as_of 变化不可行，直接用教学域验证域隔离）
    tq_stats = client.get(
        TQ_STATS, params={"academic_year_id": ay_id, "teaching_class_id": b6_env["t_cls_id"], "subject": "物理"}
    ).json()
    assert tq_stats["missed_alert_sampling"]["sampled_n"] == 0
    assert tq_stats["missed_alert_sampling"]["missed_ratio_text"] == "暂无"

    # 跨域核查同 batch_id → 404（作用域隔离）
    cross = client.post(
        "/api/v1/teaching/diagnosis/research/missed-alert-samples/check",
        params={"academic_year_id": ay_id, "teaching_class_id": b6_env["t_cls_id"], "subject": "物理"},
        json={"person_id": h_ids["steady1"], "batch_id": batch1["batch_id"], "check": "missed"},
    )
    assert cross.status_code == 404


def test_review_completion_and_lead_time(b6_env):
    """验收 3：复查完成率（done/全部目标，dismissed 单列）与导入至形成名单耗时只陈述事实。"""
    from app.db.models import SessionLocal
    from app.db.workspace_models import ScoreFact, WsAlertFeedback, WsInterventionTarget, WsStudentNote

    client = b6_env["client"]
    ay_id = b6_env["ay_id"]
    h_cls_id = b6_env["h_cls_id"]
    h_ids = b6_env["h_ids"]
    params = {"academic_year_id": ay_id, "class_id": h_cls_id}
    now = datetime.utcnow()

    db = SessionLocal()
    try:
        # 1 条已结案目标（done）+ 1 条不再跟进（dismissed）：完成率 1/2，dismissed 单列
        note = WsStudentNote(
            data_domain="homeroom",
            person_id=h_ids["drop1"],
            date=(now - timedelta(days=5)).date(),
            category="观察",
            content="下滑跟进",
            subject_scope=None,
            measures="课后辅导",
            target_metric="total:主三门",
            baseline_value={"source": "attention-v1", "value": 100, "unit": "rank",
                            "signals": [{"code": "recent_decline", "evidence": [{"exam_name": "期末", "exam_key": "期末"}]}]},
            start_date=(now - timedelta(days=5)).date(),
            review_date=now.date(),
            status="done",
            follow_up_done=1,
        )
        db.add(note)
        db.flush()
        db.add(WsInterventionTarget(note_id=note.id, metric="total:主三门", status="done",
                                    closed_at=now, baseline_value={"value": 100, "unit": "rank"}))
        note2 = WsStudentNote(
            data_domain="homeroom",
            person_id=h_ids["drop2"],
            date=(now - timedelta(days=5)).date(),
            category="观察",
            content="下滑跟进（不再跟进）",
            subject_scope=None,
            measures="家长沟通",
            target_metric="total:主三门",
            baseline_value={"source": "attention-v1", "value": 100, "unit": "rank",
                            "signals": [{"code": "recent_decline", "evidence": [{"exam_name": "期末", "exam_key": "期末"}]}]},
            start_date=(now - timedelta(days=5)).date(),
            review_date=now.date(),
            status="dismissed",
            follow_up_done=1,
        )
        db.add(note2)
        db.flush()
        db.add(WsInterventionTarget(note_id=note2.id, metric="total:主三门", status="dismissed",
                                    closed_at=now, baseline_value={"value": 100, "unit": "rank"}))
        # lead_time：把 drop1「期末」成绩导入时刻回拨 24 小时 → 教师反馈耗时约 24h
        db.query(ScoreFact).filter(
            ScoreFact.data_domain == "homeroom",
            ScoreFact.identity_id == h_ids["drop1"],
            ScoreFact.exam_name == "期末",
        ).update({ScoreFact.created_at: now - timedelta(hours=24)}, synchronize_session=False)
        # 一条补录旧考试的负样本反馈（响应早于导入 → 排除并计数）
        db.add(WsAlertFeedback(
            data_domain="homeroom", academic_year_id=ay_id, subject_scope=None, subject_key="",
            person_id=h_ids["drop2"], alert_key="manual-history-0001", alert_kind="score_decline",
            fact_code="short_term_decline", exam_key="期末", exam_name="期末",
            rules_version="facts-v1", feedback="helpful", created_at=now - timedelta(hours=48),
            updated_at=now - timedelta(hours=48), version_no=1, active=1,
        ))
        db.commit()
    finally:
        db.close()

    # drop1 对「期末」下滑提醒提交反馈（created_at=now，导入时刻=now-24h）
    body = client.get(HQ_PARAMS, params=params).json()
    drop1_rows = [(it, s) for it, s in _alert_sources(body) if it["person_id"] == h_ids["drop1"]]
    assert drop1_rows, "drop1 应仍在提醒名单"
    _, source = drop1_rows[0]
    assert source.get("exam_name") == "期末"
    res = client.post(HQ_FEEDBACK, params=params, json=_feedback_payload(h_ids["drop1"], source, "helpful"))
    assert res.status_code == 200

    stats = client.get(HQ_STATS, params=params).json()
    completion = stats["review_completion"]
    assert completion["targets_total_n"] == 2
    assert completion["done_n"] == 1
    assert completion["dismissed_n"] == 1
    assert completion["completion_text"] == "1/2"
    assert "不代表措施已见效" in completion["note"] or "因果" in completion["note"]

    lead = stats["lead_time"]
    assert lead["samples_n"] >= 1
    assert lead["median_hours"] is not None and 1 <= lead["median_hours"] <= 48
    assert lead["excluded_negative_n"] >= 1  # 补录旧考试的负样本被排除且如实计数
    assert "不外推" in lead["note"] or "因果" in lead["note"]


def test_feedback_domain_and_scope_isolation(b6_env):
    """反馈严格按域/学年/学科隔离：跨域提交 422，教学统计看不到班主任反馈，反之亦然。"""
    client = b6_env["client"]
    ay_id = b6_env["ay_id"]
    h_cls_id = b6_env["h_cls_id"]
    t_cls_id = b6_env["t_cls_id"]
    h_ids = b6_env["h_ids"]
    t_ids = b6_env["t_ids"]

    h_params = {"academic_year_id": ay_id, "class_id": h_cls_id}
    t_params = {"academic_year_id": ay_id, "teaching_class_id": t_cls_id, "subject": "物理"}

    # 班主任学生走教学域反馈 → 404（不在教学名册，与队列越界同一错误口径）
    res = client.post(
        TQ_FEEDBACK,
        params=t_params,
        json={"person_id": h_ids["drop1"], "alert_key": "a" * 32, "feedback": "helpful",
              "alert_meta": {"alert_kind": "score_decline", "rules_version": "facts-v1"}},
    )
    assert res.status_code == 404

    # 教学学生走班主任域反馈 → 404
    res2 = client.post(
        HQ_FEEDBACK,
        params=h_params,
        json={"person_id": t_ids["drop"], "alert_key": "b" * 32, "feedback": "helpful",
              "alert_meta": {"alert_kind": "teaching_learning", "rules_version": "facts-v1"}},
    )
    assert res2.status_code == 404

    # 各域各自反馈后互相不可见
    tq = client.get(TQ_PARAMS, params=t_params).json()
    t_alerts = _alert_sources(tq)
    assert len(t_alerts) == 1
    t_item, t_source = t_alerts[0]
    assert t_item["person_id"] == t_ids["drop"]
    rt = client.post(TQ_FEEDBACK, params=t_params, json=_feedback_payload(t_ids["drop"], t_source, "duplicate"))
    assert rt.status_code == 200

    h_stats = client.get(HQ_STATS, params=h_params).json()
    t_stats = client.get(TQ_STATS, params=t_params).json()
    assert t_stats["totals"]["reviewed_n"] == 1
    assert t_stats["totals"]["coverage_text"] == "1/1"
    assert h_stats["totals"]["reviewed_n"] == 0  # 班主任域无反馈
    assert h_stats["missed_alert_sampling"]["sampled_n"] == 0  # 抽查同样域隔离


def test_migration_0024_to_0025_idempotent_downgrade_and_recovery(tmp_path):
    """验收（持久化）：旧库 0024 备份 → 升级 0025 → 旧数据完整（already_warned NULL）→ 幂等 → 降级 0024 → 备份恢复。"""
    backend_root = Path(__file__).resolve().parents[2]
    data_dir = tmp_path / "mig_data"
    backup_dir = tmp_path / "mig_backup"
    data_dir.mkdir()
    backup_dir.mkdir()
    env = {
        **os.environ,
        "EXAM_TRACKER_DIR": str(data_dir),
        "EXAM_TRACKER_BACKUP_DIR": str(backup_dir),
    }

    script = f"""
import shutil
from pathlib import Path
from alembic import command
from sqlalchemy import inspect, text
from app.db.models import engine
from app.db.schema import ALEMBIC_HEAD, _alembic_config

cfg = _alembic_config()
command.upgrade(cfg, '0024')
with engine.begin() as c:
    c.execute(text("INSERT INTO academic_year(id, name, start_date, end_date) VALUES (1, '2026学年', '2026-09-01', '2027-07-01')"))
    c.execute(text("INSERT INTO ws_student_identity(id, data_domain, display_name) VALUES (1, 'homeroom', '旧库学生')"))
    # 0024 已有的队列动作表：旧补选行没有 already_warned
    c.execute(text("INSERT INTO ws_attention_queue_action(id, data_domain, academic_year_id, person_id, action_type, reason, active) VALUES (1, 'homeroom', 1, 1, 'manual_add', '旧补选', 1)"))

db_file = Path(engine.url.database)
backup_file = Path({str(backup_dir / "pre_0025.db")!r})
shutil.copy2(db_file, backup_file)

# 1. Upgrade 0024 -> head（当前链头，随后续迁移顺延）
command.upgrade(cfg, 'head')
# 2. Idempotent re-run
command.upgrade(cfg, 'head')

with engine.connect() as c:
    head = c.execute(text('SELECT version_num FROM alembic_version')).scalar()
    assert head == ALEMBIC_HEAD
    assert int(head) >= 25
    assert c.execute(text('PRAGMA foreign_key_check')).fetchall() == []
    insp = inspect(c)
    assert 'ws_alert_feedback' in insp.get_table_names()
    assert 'ws_missed_alert_sample' in insp.get_table_names()
    fb_cols = {{col['name'] for col in insp.get_columns('ws_alert_feedback')}}
    assert {{'alert_key', 'alert_kind', 'rules_version', 'feedback', 'version_no', 'active', 'exam_name', 'subject_key'}}.issubset(fb_cols)
    action_cols = {{col['name'] for col in insp.get_columns('ws_attention_queue_action')}}
    assert 'already_warned' in action_cols
    # 旧补选行保留，already_warned 为 NULL（不估算）
    row = c.execute(text('SELECT reason, already_warned, active FROM ws_attention_queue_action WHERE id=1')).one()
    assert row == ('旧补选', None, 1)

# 3. Downgrade head -> 0024（新表移除、already_warned 列移除、旧数据保留）
command.downgrade(cfg, '0024')
with engine.connect() as c:
    assert c.execute(text('SELECT version_num FROM alembic_version')).scalar() == '0024'
    insp = inspect(c)
    assert 'ws_alert_feedback' not in insp.get_table_names()
    assert 'ws_missed_alert_sample' not in insp.get_table_names()
    assert 'already_warned' not in {{col['name'] for col in insp.get_columns('ws_attention_queue_action')}}
    assert c.execute(text('SELECT reason FROM ws_attention_queue_action WHERE id=1')).one() == ('旧补选',)

# 4. Restore from backup and re-upgrade
engine.dispose()
shutil.copy2(backup_file, db_file)
command.upgrade(cfg, 'head')
with engine.connect() as c:
    head = c.execute(text('SELECT version_num FROM alembic_version')).scalar()
    assert head == ALEMBIC_HEAD and int(head) >= 25
    assert c.execute(text('SELECT reason FROM ws_attention_queue_action WHERE id=1')).one() == ('旧补选',)
"""
    res = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(backend_root),
        env=env,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stdout + res.stderr


def test_missed_alert_batches_isolated_per_class_and_roster_changes(b6_env):
    """审核 P1：抽查批次按班级作用域区分——B 班生成不复用/不泄露 A 班批次；
    读取、统计与核查全部限定当前名册，转班/离班学生的既有样本不再出现在
    当前班。抽查覆盖口径与提醒实例一致（表扬不算已覆盖）。"""
    from app.db.models import SessionLocal
    from app.db.workspace_models import TeachingClass, TeachingClassMember, WsStudentIdentity

    client = b6_env["client"]
    ay_id = b6_env["ay_id"]
    t_cls_id = b6_env["t_cls_id"]
    t_ids = b6_env["t_ids"]
    today = b6_env["today"]
    t_params = {"academic_year_id": ay_id, "teaching_class_id": t_cls_id, "subject": "物理"}

    db = SessionLocal()
    try:
        cls_b = TeachingClass(academic_year_id=ay_id, grade=1, subject="物理", label="高一物理2班")
        db.add(cls_b)
        db.flush()
        b_ids = {}
        for idx, name in enumerate(("二班演示甲", "二班演示乙"), start=1):
            ident = WsStudentIdentity(data_domain="teaching", display_name=name)
            db.add(ident)
            db.flush()
            b_ids[name] = ident.id
            db.add(TeachingClassMember(teaching_class_id=cls_b.id, identity_id=ident.id, valid_from=today - timedelta(days=90)))
        cls_b_id = cls_b.id
        db.commit()
    finally:
        db.close()

    # A 班（fixture 教学班）：drop 有提醒；improve 只有表扬（表扬不是预警，
    # 不构成「已提醒覆盖」→ 仍是抽查候选）；steady 平稳候选。
    batch_a = client.post("/api/v1/teaching/diagnosis/research/missed-alert-samples", params=t_params).json()
    assert batch_a["reused"] is False
    a_picked = {s["person_id"] for s in batch_a["samples"]}
    assert a_picked == {t_ids["improve"], t_ids["steady"]}

    # B 班生成：不得复用 A 班批次，样本只含 B 班学生（绝不泄露 A 班姓名）
    b_params = {"academic_year_id": ay_id, "teaching_class_id": cls_b_id, "subject": "物理"}
    batch_b = client.post("/api/v1/teaching/diagnosis/research/missed-alert-samples", params=b_params).json()
    assert batch_b["reused"] is False
    assert batch_b["batch_id"] != batch_a["batch_id"]
    b_picked = {s["person_id"] for s in batch_b["samples"]}
    assert b_picked == set(b_ids.values())

    # B 班统计只看本班样本；A 班学生 + A 班批次在 B 班核查 → 404
    b_stats = client.get(TQ_STATS, params=b_params).json()
    assert {s["person_id"] for s in b_stats["missed_alert_sampling"]["latest_samples"]} == b_picked
    assert b_stats["missed_alert_sampling"]["sampled_n"] == 2
    a_student_id = t_ids["steady"]
    cross = client.post(
        "/api/v1/teaching/diagnosis/research/missed-alert-samples/check",
        params=b_params,
        json={"person_id": a_student_id, "batch_id": batch_a["batch_id"], "check": "missed"},
    )
    assert cross.status_code == 404

    # A 班重复生成：复用同一批次且仍只含 A 班学生
    again = client.post("/api/v1/teaching/diagnosis/research/missed-alert-samples", params=t_params).json()
    assert again["reused"] is True
    assert again["batch_id"] == batch_a["batch_id"]
    assert {s["person_id"] for s in again["samples"]} == a_picked

    # 转班：b1 转入 A 班后，A 班复用批次仍不含 b1（不在既有批次内）
    db = SessionLocal()
    try:
        db.add(TeachingClassMember(teaching_class_id=t_cls_id, identity_id=b_ids["二班演示甲"], valid_from=today))
        db.commit()
    finally:
        db.close()
    after_in = client.post("/api/v1/teaching/diagnosis/research/missed-alert-samples", params=t_params).json()
    assert after_in["reused"] is True
    assert b_ids["二班演示甲"] not in {s["person_id"] for s in after_in["samples"]}

    # 离班：steady 转出 A 班后，既有批次中的该生不再出现在 A 班复用/统计里，
    # 也不可再被 A 班核查。
    db = SessionLocal()
    try:
        member = (
            db.query(TeachingClassMember)
            .filter(
                TeachingClassMember.teaching_class_id == t_cls_id,
                TeachingClassMember.identity_id == t_ids["steady"],
            )
            .one()
        )
        member.valid_to = today - timedelta(days=1)
        db.commit()
    finally:
        db.close()
    after_out = client.post("/api/v1/teaching/diagnosis/research/missed-alert-samples", params=t_params).json()
    assert t_ids["steady"] not in {s["person_id"] for s in after_out["samples"]}
    a_stats = client.get(TQ_STATS, params=t_params).json()
    sampling_ids = {s["person_id"] for s in a_stats["missed_alert_sampling"]["latest_samples"]}
    assert t_ids["steady"] not in sampling_ids
    left_check = client.post(
        "/api/v1/teaching/diagnosis/research/missed-alert-samples/check",
        params=t_params,
        json={"person_id": t_ids["steady"], "batch_id": batch_a["batch_id"], "check": "missed"},
    )
    assert left_check.status_code == 404


def test_feedback_rejected_on_person_or_meta_mismatch(b6_env):
    """审核 P2：反馈必须归属到提醒本人——拿 A 的 alert_key 记到 B 名下、
    伪造 alert_key、元数据与队列不符一律拒绝，统计/回显按学生+提醒联合匹配。"""
    from app.db.models import SessionLocal
    from app.db.workspace_models import WsAlertFeedback

    client = b6_env["client"]
    ay_id = b6_env["ay_id"]
    h_cls_id = b6_env["h_cls_id"]
    h_ids = b6_env["h_ids"]
    params = {"academic_year_id": ay_id, "class_id": h_cls_id}

    body = client.get(HQ_PARAMS, params=params).json()
    alerts = _alert_sources(body)
    alert_item, alert_source = alerts[0]

    # 1) 用有提醒学生的 alert_key 提交到平稳学生名下 → 404（提醒不属于该生）
    mismatched = client.post(
        HQ_FEEDBACK,
        params=params,
        json=_feedback_payload(h_ids["steady1"], alert_source, "helpful"),
    )
    assert mismatched.status_code == 404, mismatched.text

    # 2) 伪造 alert_key → 404
    forged = client.post(
        HQ_FEEDBACK,
        params=params,
        json=_feedback_payload(alert_item["person_id"], {**alert_source, "alert_key": "f" * 64}, "helpful"),
    )
    assert forged.status_code == 404

    # 3) 元数据与队列不符（alert_kind 错报）→ 422
    bad_meta = client.post(
        HQ_FEEDBACK,
        params=params,
        json=_feedback_payload(
            alert_item["person_id"],
            {**alert_source, "kind": "homework_risk", "fact_code": "homework_streak"},
            "helpful",
        ),
    )
    assert bad_meta.status_code == 422

    # 库里没有任何错配行；平稳学生（无提醒）名下也没有反馈
    db = SessionLocal()
    try:
        assert db.query(WsAlertFeedback).count() == 0
    finally:
        db.close()

    # 4) 归属正确的提交成功；此后再用他人身份修改该键 → 404（归属校验先行）
    ok = client.post(HQ_FEEDBACK, params=params, json=_feedback_payload(alert_item["person_id"], alert_source, "helpful"))
    assert ok.status_code == 200
    revise_as_other = client.post(
        HQ_FEEDBACK,
        params=params,
        json=_feedback_payload(h_ids["steady1"], alert_source, "duplicate"),
    )
    assert revise_as_other.status_code == 404

    # 5) 队列回显落在正确学生名下；统计按学生+键联合匹配（不错记）
    body2 = client.get(HQ_PARAMS, params=params).json()
    src2 = next(s for it, s in _alert_sources(body2) if s["alert_key"] == alert_source["alert_key"])
    assert src2["current_feedback"]["feedback"] == "helpful"
    steady_src = [s for it, s in _alert_sources(body2) if it["person_id"] == h_ids["steady1"]]
    assert steady_src == []  # 平稳学生无系统提醒，名下不可能有反馈回显
    stats = client.get(HQ_STATS, params=params).json()
    assert stats["totals"]["reviewed_n"] == 1


def test_lead_time_preserves_first_response_after_edit(b6_env):
    """审核 P2：耗时按反馈历史追溯首次响应——修改改选、撤回都不改写首次时间。"""
    from app.db.models import SessionLocal
    from app.db.workspace_models import ScoreFact, WsAlertFeedback

    client = b6_env["client"]
    ay_id = b6_env["ay_id"]
    h_cls_id = b6_env["h_cls_id"]
    h_ids = b6_env["h_ids"]
    params = {"academic_year_id": ay_id, "class_id": h_cls_id}
    now = datetime.utcnow()

    db = SessionLocal()
    try:
        db.query(ScoreFact).filter(
            ScoreFact.data_domain == "homeroom",
            ScoreFact.identity_id == h_ids["drop3"],
            ScoreFact.exam_name == "期末",
        ).update({ScoreFact.created_at: now - timedelta(hours=24)}, synchronize_session=False)
        db.commit()
    finally:
        db.close()

    body = client.get(HQ_PARAMS, params=params).json()
    item, source = next((it, s) for it, s in _alert_sources(body) if it["person_id"] == h_ids["drop3"])
    key = source["alert_key"]

    r1 = client.post(HQ_FEEDBACK, params=params, json=_feedback_payload(item["person_id"], source, "helpful"))
    assert r1.status_code == 200
    # 首版实际发生在导入后 1 小时（把首版 created_at 回拨到 now-23h）
    db = SessionLocal()
    try:
        db.query(WsAlertFeedback).filter(
            WsAlertFeedback.person_id == item["person_id"],
            WsAlertFeedback.alert_key == key,
            WsAlertFeedback.version_no == 1,
        ).update({WsAlertFeedback.created_at: now - timedelta(hours=23)}, synchronize_session=False)
        db.commit()
    finally:
        db.close()

    # 导入后 24 小时改选「重复」（新版 created≈now）：耗时仍按首次响应 1 小时
    r2 = client.post(HQ_FEEDBACK, params=params, json=_feedback_payload(item["person_id"], source, "duplicate"))
    assert r2.status_code == 200 and r2.json()["version_no"] == 2
    stats = client.get(HQ_STATS, params=params).json()
    lead = stats["lead_time"]
    assert lead["samples_n"] == 1
    assert lead["median_hours"] is not None and 0.5 <= lead["median_hours"] <= 2.0

    # 撤回：当前无生效反馈，但首次响应是已发生事实，耗时样本不消失
    r3 = client.post(HQ_FEEDBACK, params=params, json=_feedback_payload(item["person_id"], source, "retracted"))
    assert r3.status_code == 200
    stats2 = client.get(HQ_STATS, params=params).json()
    assert stats2["lead_time"]["samples_n"] == 1
    assert stats2["lead_time"]["median_hours"] == lead["median_hours"]
    assert stats2["totals"]["reviewed_n"] == 0


def test_homework_episode_key_stable_within_month_and_distinct_across_months(b6_env):
    """审核（作业 episode）：同学月内作业异常的计数变化（连缺加一天）不改键、
    反馈保留；不同月份锚产生不同键（跨月新周期不回显旧反馈）。"""
    from app.db.models import SessionLocal
    from app.db.workspace_models import HomeworkAssignment, HomeworkSubmission
    from app.diagnosis.action import _alert_key

    client = b6_env["client"]
    ay_id = b6_env["ay_id"]
    h_cls_id = b6_env["h_cls_id"]
    h_ids = b6_env["h_ids"]
    today = b6_env["today"]
    params = {"academic_year_id": ay_id, "class_id": h_cls_id}
    expected = __import__("json").dumps([h_ids["drop9"]])

    def add_missing(day):
        db = SessionLocal()
        try:
            asg = HomeworkAssignment(
                data_domain="homeroom", class_ref_id=h_cls_id, academic_year_id=ay_id,
                subject="数学", homework_type="每日作业", assigned_date=day,
                batch_token=f"b6-ep-{day.isoformat()}", expected_members_json=expected, status="active",
            )
            db.add(asg)
            db.flush()
            db.add(HomeworkSubmission(assignment_id=asg.id, person_id=h_ids["drop9"], submission_status="missing"))
            db.commit()
        finally:
            db.close()

    # 风波第 1 天：连缺 2 天 → 作业提醒，提交 helpful
    add_missing(today - timedelta(days=1))
    add_missing(today)
    body = client.get(HQ_PARAMS, params=params).json()
    hw_rows = [(it, s) for it, s in _alert_sources(body) if it["person_id"] == h_ids["drop9"] and s["kind"] == "homework_risk"]
    assert len(hw_rows) == 1
    hw_item, hw_source = hw_rows[0]
    key_hw = hw_source["alert_key"]
    # 作业类提醒不携带考试名（exam_name=None），lead_time 不误配考试
    assert hw_source["exam_name"] is None
    r = client.post(HQ_FEEDBACK, params=params, json=_feedback_payload(hw_item["person_id"], hw_source, "helpful"))
    assert r.status_code == 200

    # 风波持续（连缺加一天 = 缺 3 次）同月内重算：连缺规则键稳定、反馈保留；
    # 缺交次数达到 30 天阈值后新增的 missing 规则是独立实例（新键、未核查）。
    add_missing(today - timedelta(days=2))
    body2 = client.get(HQ_PARAMS, params=params).json()
    hw_rows2 = [(it, s) for it, s in _alert_sources(body2) if it["person_id"] == h_ids["drop9"] and s["kind"] == "homework_risk"]
    streak2 = [s for _it, s in hw_rows2 if s["fact_code"] == "homework_streak"]
    missing2 = [s for _it, s in hw_rows2 if s["fact_code"] == "homework_missing_30d"]
    assert len(streak2) == 1 and streak2[0]["alert_key"] == key_hw
    assert streak2[0]["current_feedback"]["feedback"] == "helpful"
    assert len(missing2) == 1 and missing2[0]["current_feedback"] is None
    stats = client.get(HQ_STATS, params=params).json()
    streak_rule = next(r for r in stats["rules"] if r["fact_code"] == "homework_streak")
    missing_rule = next(r for r in stats["rules"] if r["fact_code"] == "homework_missing_30d")
    assert streak_rule["total_alerts"] == 1 and streak_rule["reviewed_n"] == 1
    assert missing_rule["total_alerts"] == 1 and missing_rule["reviewed_n"] == 0

    # 月锚生效：同 inner 不同月份锚 → 不同键（跨月视为新的作业状态周期）
    anchor_a = _alert_key(mode="homeroom", academic_year_id=1, subject_scope=None, person_id=1, kind="fact", inner="x|hw:2026-11")
    anchor_b = _alert_key(mode="homeroom", academic_year_id=1, subject_scope=None, person_id=1, kind="fact", inner="x|hw:2026-12")
    assert anchor_a != anchor_b
    no_anchor_a = _alert_key(mode="homeroom", academic_year_id=1, subject_scope=None, person_id=1, kind="fact", inner="x")
    no_anchor_b = _alert_key(mode="homeroom", academic_year_id=1, subject_scope=None, person_id=1, kind="fact", inner="x|hw:2026-11")
    assert no_anchor_a != no_anchor_b
