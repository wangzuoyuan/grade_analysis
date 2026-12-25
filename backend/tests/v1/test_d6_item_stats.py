"""D6 (#22) automated tests: local item-score rate calculation, caching,
class comparison, lecture checklist, student × item matrix, filtering, CSV
export alignment, personal detail API (handoff to E1 / #24), permissions,
0029→0030 migration upgrade/downgrade, and SQLite WAL backup/restore.

Uses only synthetic data in isolated temp directories (never calls AI models).
"""

from __future__ import annotations

import csv
import io
import os
import sqlite3
from datetime import date, datetime
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text

from app.db.models import SessionLocal, engine as _db_engine
from app.db.schema import ALEMBIC_HEAD, ensure_app_schema
from app.db.workspace_models import (
    AcademicYear,
    AdministrativeClass,
    Enrollment,
    ScoreFact,
    TeachingClass,
    TeachingClassMember,
    WorkspaceExamEvent,
    WsPaperClassImport,
    WsPaperItemGroup,
    WsPaperItemScore,
    WsPaperScoringItem,
    WsPaperStatsCache,
    WsPaperStudentResponse,
    WsPaperVersion,
    WsStudentAlias,
    WsStudentIdentity,
)

API = "/api/v1/teaching/item-analysis"
FORBIDDEN_CAUSAL_WORDS = ("粗心", "概念不清", "计算错误", "审题失误", "马虎", "基础薄弱")


def _seed_workspace(db, tag: str, *, class_sizes=(34,), subject="物理", exam_date=date(2026, 11, 20)):
    """Create isolated synthetic teaching workspace with roster & exam event."""
    ay = AcademicYear(
        name=f"2026-2027-d6-{tag}",
        start_date=date(2026, 9, 1),
        end_date=date(2027, 7, 1),
    )
    db.add(ay)
    db.flush()
    ev = WorkspaceExamEvent(
        academic_year_id=ay.id,
        grade=2,
        exam_name=f"高二期中D6-{tag}",
    )
    db.add(ev)
    db.flush()

    classes = []
    students_by_class = {}
    seq = 1
    for idx, n in enumerate(class_sizes, start=1):
        cls = TeachingClass(
            academic_year_id=ay.id,
            subject=subject,
            grade=2,
            label=f"高二{subject}{idx}班-{tag}",
        )
        db.add(cls)
        db.flush()
        classes.append(cls)
        roster = []
        for j in range(1, n + 1):
            ident = WsStudentIdentity(
                data_domain="teaching",
                display_name=f"合成生{seq:03d}",
            )
            db.add(ident)
            db.flush()
            sid = f"{idx:02d}{j:03d}"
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
                    valid_from=date(2026, 9, 1),
                )
            )
            db.add(
                ScoreFact(
                    data_domain="teaching",
                    academic_year_id=ay.id,
                    subject=subject,
                    exam_event_id=ev.id,
                    exam_name=ev.exam_name,
                    exam_date=exam_date,
                    class_ref_id=cls.id,
                    identity_id=ident.id,
                    score=70.0,
                )
            )
            roster.append((ident.id, sid, ident.display_name))
            seq += 1
        students_by_class[cls.id] = roster

    db.commit()
    return ay.id, ev.id, [c.id for c in classes], students_by_class


def _create_paper_with_items(
    db,
    ay_id: int,
    ev_id: int,
    *,
    subject: str = "物理",
    variant: str = "main",
    exam_name: str = "高二期中D6",
    exam_date: date | None = date(2026, 11, 20),
    items_spec: list[dict],
    groups_spec: list[dict] | None = None,
    version_no: int = 1,
):
    pv = WsPaperVersion(
        academic_year_id=ay_id,
        exam_event_id=ev_id,
        exam_name=exam_name,
        exam_date=exam_date,
        subject=subject,
        paper_variant=variant,
        version_no=version_no,
        status="draft",
        revision_counter=1,
        stats_stale=0,
    )
    db.add(pv)
    db.flush()

    item_map = {}
    for idx, spec in enumerate(items_spec, start=1):
        iid = spec.get("item_id", f"item_{idx:03d}")
        it = WsPaperScoringItem(
            paper_version_id=pv.id,
            item_id=iid,
            col_key=spec.get("col_key", f"c{idx}"),
            source_col_index=spec.get("source_col_index", idx),
            source_label=spec["source_label"],
            question_no=spec.get("question_no", str(idx)),
            sub_no=spec.get("sub_no"),
            group_key=spec.get("group_key"),
            group_label=spec.get("group_label"),
            has_answer_col=1 if spec.get("has_answer_col") else 0,
            is_optional=1 if spec.get("is_optional") else 0,
            scoring_mode=spec.get("scoring_mode", "regular"),
            max_points=spec.get("max_points"),
            max_points_source=spec.get("max_points_source", "unknown"),
            max_points_evidence=spec.get("max_points_evidence"),
            question_type=spec.get("question_type"),
            reference_answer=spec.get("reference_answer"),
            paper_path=spec.get("paper_path"),
            primary_kp=spec.get("primary_kp"),
            secondary_kps=spec.get("secondary_kps"),
            review_status=spec.get("review_status", "draft"),
            confirm_seq=spec.get("confirm_seq", 0),
            sort_order=spec.get("sort_order", idx),
        )
        db.add(it)
        db.flush()
        item_map[iid] = it

    for gspec in groups_spec or []:
        db.add(
            WsPaperItemGroup(
                paper_version_id=pv.id,
                group_key=gspec["group_key"],
                group_label=gspec["group_label"],
                max_points=gspec.get("max_points"),
                max_points_source=gspec.get("max_points_source"),
                max_points_evidence=gspec.get("max_points_evidence"),
                member_item_ids=gspec["member_item_ids"],
                is_mixed=1 if gspec.get("is_mixed") else 0,
                confirm_seq=gspec.get("confirm_seq", 0),
            )
        )
    db.commit()
    return pv, item_map


def _import_class_scores(
    db,
    pv: WsPaperVersion,
    ay_id: int,
    ev_id: int,
    class_id: int,
    item_map: dict[str, WsPaperScoringItem],
    rows: list[dict],
    filename: str = "synthetic.xlsx",
    digest: str = "dig1",
):
    ci = WsPaperClassImport(
        paper_version_id=pv.id,
        academic_year_id=ay_id,
        exam_event_id=ev_id,
        teaching_class_id=class_id,
        filename=filename,
        file_format="xlsx",
        content_digest=digest,
        status="confirmed",
    )
    db.add(ci)
    db.flush()

    for ridx, r in enumerate(rows, start=2):
        resp = WsPaperStudentResponse(
            class_import_id=ci.id,
            paper_version_id=pv.id,
            teaching_class_id=class_id,
            identity_id=r.get("identity_id"),
            row_index=ridx,
            student_id_text=r.get("sid"),
            student_name=r.get("name"),
            match_status=r.get("match_status", "matched"),
            row_status=r.get("row_status", "committed"),
            check_notes=r.get("check_notes"),
        )
        db.add(resp)
        db.flush()
        for iid, val in (r.get("scores") or {}).items():
            it = item_map[iid]
            if isinstance(val, tuple):
                score_val, status, raw_ans, raw_txt = val
            else:
                score_val = val
                status = "absent" if val is None else ("zero" if val == 0 else "scored")
                raw_ans = None
                raw_txt = None if val is None else str(val)
            db.add(
                WsPaperItemScore(
                    response_id=resp.id,
                    paper_version_id=pv.id,
                    scoring_item_id=it.id,
                    identity_id=r.get("identity_id"),
                    score=score_val,
                    score_status=status,
                    raw_answer=raw_ans,
                    raw_score_text=raw_txt,
                )
            )
    db.commit()
    return ci


def _parse_csv_rows(text_body: str) -> list[list[str]]:
    cleaned = text_body.lstrip("\ufeff")
    return list(csv.reader(io.StringIO(cleaned)))


# ─────────────────────────────────────────────────────────────
# 1. 验收核心：满分 8，34 人有效，合计 204 得 75%；加缺考不变；加实考零分分母变大；全缺失暂无
# ─────────────────────────────────────────────────────────────


def test_core_rate_75_percent_absent_and_real_zero(client):
    db = SessionLocal()
    try:
        ay_id, ev_id, [c1_id], roster = _seed_workspace(db, "core75", class_sizes=(36,))
        pv, imap = _create_paper_with_items(
            db,
            ay_id,
            ev_id,
            exam_name=f"高二期中D6-core75",
            items_spec=[
                {
                    "item_id": "item_001",
                    "source_label": "第16题",
                    "question_no": "16",
                    "max_points": 8.0,
                    "max_points_source": "rubric",
                    "max_points_evidence": "第3页评分细则",
                    "paper_path": "第3页/Q16",
                    "review_status": "confirmed",
                    "confirm_seq": 1,
                }
            ],
        )
        # 34 人实考合计 204（每人 6.0），1 人缺考，1 人未录（先只导入 35 人）
        rows = []
        for pid, sid, name in roster[c1_id][:34]:
            rows.append({"identity_id": pid, "sid": sid, "name": name, "scores": {"item_001": 6.0}})
        # 第 35 人缺考
        p35, s35, n35 = roster[c1_id][34]
        rows.append({
            "identity_id": p35,
            "sid": s35,
            "name": n35,
            "match_status": "absent",
            "scores": {"item_001": (None, "absent", None, "缺考")},
        })
        ci = _import_class_scores(db, pv, ay_id, ev_id, c1_id, imap, rows)
        pv_id = pv.id
        ci_id = ci.id
        item_db_id = imap["item_001"].id
    finally:
        db.close()

    res = client.get(f"{API}/papers/{pv_id}/stats?academic_year_id={ay_id}")
    assert res.status_code == 200, res.text
    data = res.json()
    u = data["units"][0]
    assert u["valid_count"] == 34
    assert u["real_score_sum"] == 204.0
    assert u["max_denominator"] == 272.0
    assert u["score_rate"] == 0.75
    assert u["absent_count"] == 1
    assert u["unrecorded_count"] == 1  # 第 36 人在名册中但未录入

    # 新增第 36 人实考零分 → 分母变大为 8*35=280，实得仍 204
    db = SessionLocal()
    try:
        p36, s36, n36 = roster[c1_id][35]
        resp36 = WsPaperStudentResponse(
            class_import_id=ci_id,
            paper_version_id=pv_id,
            teaching_class_id=c1_id,
            identity_id=p36,
            row_index=37,
            student_id_text=s36,
            student_name=n36,
            match_status="matched",
            row_status="committed",
        )
        db.add(resp36)
        db.flush()
        db.add(
            WsPaperItemScore(
                response_id=resp36.id,
                paper_version_id=pv_id,
                scoring_item_id=item_db_id,
                identity_id=p36,
                score=0.0,
                score_status="zero",
                raw_score_text="0",
            )
        )
        db.commit()
    finally:
        db.close()

    # 无需手动 refresh：内容指纹变化后自动失效重算
    res2 = client.get(f"{API}/papers/{pv_id}/stats?academic_year_id={ay_id}")
    assert res2.status_code == 200
    d2 = res2.json()
    assert d2["cache"]["hit"] is False
    u2 = d2["units"][0]
    assert u2["valid_count"] == 35
    assert u2["zero_count"] == 1
    assert u2["real_score_sum"] == 204.0
    assert u2["max_denominator"] == 280.0
    assert abs(u2["score_rate"] - round(204.0 / 280.0, 4)) < 1e-6


def test_all_missing_different_max_coverage_and_special_scoring(client):
    db = SessionLocal()
    try:
        ay_id, ev_id, [c1_id], roster = _seed_workspace(db, "special", class_sizes=(3,))
        pv, imap = _create_paper_with_items(
            db,
            ay_id,
            ev_id,
            exam_name="高二期中D6-special",
            items_spec=[
                {
                    "item_id": "item_all_miss",
                    "source_label": "全缺题",
                    "max_points": 5.0,
                    "max_points_source": "paper",
                    "review_status": "confirmed",
                    "confirm_seq": 1,
                },
                {
                    "item_id": "item_reg_a",
                    "source_label": "必做A",
                    "max_points": 4.0,
                    "max_points_source": "paper",
                    "review_status": "confirmed",
                    "confirm_seq": 1,
                },
                {
                    "item_id": "item_reg_b",
                    "source_label": "必做B",
                    "max_points": 10.0,
                    "max_points_source": "paper",
                    "review_status": "confirmed",
                    "confirm_seq": 1,
                },
                {
                    "item_id": "item_opt",
                    "source_label": "选做题",
                    "scoring_mode": "optional",
                    "is_optional": True,
                    "max_points": 6.0,
                    "max_points_source": "paper",
                    "review_status": "confirmed",
                    "confirm_seq": 1,
                },
                {
                    "item_id": "item_bonus",
                    "source_label": "加分题",
                    "scoring_mode": "bonus",
                    "max_points": 5.0,
                    "max_points_source": "paper",
                    "review_status": "confirmed",
                    "confirm_seq": 1,
                },
                {
                    "item_id": "item_excl",
                    "source_label": "不计分题",
                    "scoring_mode": "excluded",
                    "max_points": 3.0,
                    "max_points_source": "paper",
                    "review_status": "confirmed",
                    "confirm_seq": 1,
                },
                {
                    "item_id": "item_unknown",
                    "source_label": "未知满分题",
                    "max_points": None,
                    "max_points_source": "unknown",
                    "review_status": "confirmed",
                    "confirm_seq": 1,
                },
            ],
        )
        p1, p2, p3 = roster[c1_id]
        _import_class_scores(
            db,
            pv,
            ay_id,
            ev_id,
            c1_id,
            imap,
            [
                {
                    "identity_id": p1[0], "sid": p1[1], "name": p1[2],
                    "scores": {
                        "item_all_miss": (None, "blank", None, None),
                        "item_reg_a": (4.0, "scored", "A", "4"),
                        "item_reg_b": (5.0, "scored", None, "5"),
                        "item_opt": (3.0, "scored", None, "3"),
                        "item_bonus": (5.0, "scored", None, "5"),
                        "item_excl": (1.0, "scored", None, "1"),
                        "item_unknown": (2.0, "scored", "B", "2"),
                    },
                },
                {
                    "identity_id": p2[0], "sid": p2[1], "name": p2[2],
                    "scores": {
                        "item_all_miss": (None, "blank", None, None),
                        "item_reg_a": (0.0, "zero", "C", "0"),
                        "item_reg_b": (10.0, "scored", None, "10"),
                        "item_opt": (None, "optional_unselected", None, None),
                        "item_bonus": (0.0, "zero", None, "0"),
                        "item_excl": (0.0, "zero", None, "0"),
                        "item_unknown": (1.0, "scored", "B", "1"),
                    },
                },
                {
                    "identity_id": p3[0], "sid": p3[1], "name": p3[2],
                    "scores": {
                        "item_all_miss": (None, "blank", None, None),
                        "item_reg_a": (2.0, "scored", "A", "2"),
                        "item_reg_b": (None, "blank", None, None),  # 未录
                        "item_opt": (None, "optional_unselected", None, None),
                        "item_bonus": (None, "blank", None, None),
                        "item_excl": (3.0, "scored", None, "3"),
                        "item_unknown": (3.0, "scored", "A", "3"),
                    },
                },
            ],
        )
        pv_id = pv.id
    finally:
        db.close()

    res = client.get(f"{API}/papers/{pv_id}/stats?academic_year_id={ay_id}")
    assert res.status_code == 200, res.text
    data = res.json()
    by_id = {u["unit_id"]: u for u in data["units"]}

    # 全缺失 → 暂无
    assert by_id["item_all_miss"]["score_rate"] is None
    assert by_id["item_all_miss"]["rate_status"] == "no_valid_denominator"

    # 未知满分 → 可查实得均分与作答分布，不算得分率与失分
    unk = by_id["item_unknown"]
    assert unk["score_rate"] is None
    assert unk["total_loss"] is None
    assert unk["avg_score"] == 2.0
    assert {d["answer"]: d["count"] for d in unk["answer_distribution"]} == {"B": 2, "A": 1}

    # 加分题单独汇总不入常规分母
    assert by_id["item_bonus"]["counted_in_total"] is False
    assert data["summary"]["bonus_summary"]["total_numerator"] == 5.0
    assert data["summary"]["bonus_summary"]["total_denominator"] == 10.0

    # 不计分题排除
    assert by_id["item_excl"]["counted_in_total"] is False
    assert by_id["item_excl"]["rate_status"] == "excluded_mode"

    # 选做题：仅 1 人作答有效 → 分母仅加 6，而不是 18
    assert by_id["item_opt"]["valid_count"] == 1
    assert by_id["item_opt"]["optional_unselected_count"] == 2
    assert by_id["item_opt"]["max_denominator"] == 6.0

    # 多题按有效满分之和加权：
    # reg_a: (4+0+2) / (4*3) = 6 / 12
    # reg_b: (5+10) / (10*2) = 15 / 20
    # opt:   3 / 6
    # 合计：24 / 38 = 0.6316（绝非简单平均 (0.5+0.75+0.5)/3）
    assert data["summary"]["total_numerator"] == 24.0
    assert data["summary"]["total_denominator"] == 38.0
    assert abs(data["summary"]["weighted_score_rate"] - round(24.0 / 38.0, 4)) < 1e-6

    # 逐人 effective_max_sum 之和必须等于总分母 38
    assert sum((s["effective_max_sum"] or 0.0) for s in data["matrix"]["students"]) == 38.0
    assert sum((s["valid_score_sum"] or 0.0) for s in data["matrix"]["students"]) == 24.0

    # 个人明细：p2 加分题得 0 分不计入常规失分汇总，category 归入 indeterminable，失分题数与分类标签 1:1 对齐
    det_p2 = client.get(f"{API}/papers/{pv_id}/students/{p2[0]}?academic_year_id={ay_id}")
    assert det_p2.status_code == 200, det_p2.text
    det_p2_json = det_p2.json()
    p2_items = {it["unit_id"]: it for it in det_p2_json["items"]}
    assert p2_items["item_bonus"]["category"] == "indeterminable"
    assert p2_items["item_bonus"]["is_lost"] is False
    assert p2_items["item_bonus"]["loss"] is None
    assert "加分题" in (p2_items["item_bonus"]["status_reason"] or "")
    sm2 = det_p2_json["summary"]
    assert sm2["lost_unit_count"] == sm2["zero_unit_count"] + sm2["partial_unit_count"] + sm2["group_loss_unit_count"]
    assert sum(1 for it in det_p2_json["items"] if it["category"] in ("zero", "partial", "group_loss")) == sm2["lost_unit_count"]


# ─────────────────────────────────────────────────────────────
# 2. 题组防重计（8 与 3+5 不得算 16；整组 8 子项未知缺子项不当 0）
# ─────────────────────────────────────────────────────────────


def test_group_no_double_counting_and_missing_child_not_zero(client):
    db = SessionLocal()
    try:
        ay_id, ev_id, [c1_id], roster = _seed_workspace(db, "groups", class_sizes=(3,))
        # Case A：组 8 且子项 3+5 均已确认 → 合计满分严格为 8（绝非 16）
        pv_a, imap_a = _create_paper_with_items(
            db,
            ay_id,
            ev_id,
            exam_name="高二期中D6-groups",
            variant="A",
            items_spec=[
                {
                    "item_id": "g1_1", "source_label": "17(1)", "group_key": "g1", "group_label": "第17题",
                    "max_points": 3.0, "max_points_source": "rubric", "review_status": "confirmed", "confirm_seq": 1,
                },
                {
                    "item_id": "g1_2", "source_label": "17(2)", "group_key": "g1", "group_label": "第17题",
                    "max_points": 5.0, "max_points_source": "rubric", "review_status": "confirmed", "confirm_seq": 1,
                },
            ],
            groups_spec=[
                {
                    "group_key": "g1", "group_label": "第17题", "max_points": 8.0,
                    "max_points_source": "rubric", "member_item_ids": ["g1_1", "g1_2"], "confirm_seq": 1,
                }
            ],
        )
        p1, p2, p3 = roster[c1_id]
        _import_class_scores(
            db, pv_a, ay_id, ev_id, c1_id, imap_a,
            [
                {"identity_id": p1[0], "sid": p1[1], "name": p1[2], "scores": {"g1_1": 3.0, "g1_2": 5.0}},
                {"identity_id": p2[0], "sid": p2[1], "name": p2[2], "scores": {"g1_1": 2.0, "g1_2": 2.0}},
            ],
        )

        # Case B：整组 8 已确认，两个子项满分未知 → 整组计入、子项留空，缺任一子项实得分时排除（绝不当 0）
        pv_b, imap_b = _create_paper_with_items(
            db,
            ay_id,
            ev_id,
            exam_name="高二期中D6-groups",
            variant="B",
            items_spec=[
                {
                    "item_id": "g2_1", "source_label": "18(1)", "group_key": "g2", "group_label": "第18题",
                    "max_points": None, "max_points_source": "unknown", "review_status": "confirmed", "confirm_seq": 1,
                },
                {
                    "item_id": "g2_2", "source_label": "18(2)", "group_key": "g2", "group_label": "第18题",
                    "max_points": None, "max_points_source": "unknown", "review_status": "confirmed", "confirm_seq": 1,
                },
            ],
            groups_spec=[
                {
                    "group_key": "g2", "group_label": "第18题", "max_points": 8.0,
                    "max_points_source": "paper", "member_item_ids": ["g2_1", "g2_2"], "confirm_seq": 1,
                }
            ],
        )
        _import_class_scores(
            db, pv_b, ay_id, ev_id, c1_id, imap_b,
            [
                # p1 两问齐全 → 计入 (6/8)
                {"identity_id": p1[0], "sid": p1[1], "name": p1[2], "scores": {"g2_1": 2.0, "g2_2": 4.0}},
                # p2 缺第二问实得分 → 必须排除，绝不当 2+0=2 计入！
                {"identity_id": p2[0], "sid": p2[1], "name": p2[2], "scores": {"g2_1": 2.0, "g2_2": (None, "blank", None, None)}},
                # p3 缺考 → 排除
                {"identity_id": p3[0], "sid": p3[1], "name": p3[2], "match_status": "absent", "scores": {"g2_1": (None, "absent", None, "缺"), "g2_2": (None, "absent", None, "缺")}},
            ],
        )
        pv_a_id = pv_a.id
        pv_b_id = pv_b.id
    finally:
        db.close()

    ra = client.get(f"{API}/papers/{pv_a_id}/stats?academic_year_id={ay_id}").json()
    assert ra["summary"]["effective_paper_max"] == 8.0  # 绝非 16
    assert ra["summary"]["total_numerator"] == 12.0  # (3+5)+(2+2)
    assert ra["summary"]["total_denominator"] == 16.0  # 2 人 × 8 分，绝非 32
    assert ra["groups"][0]["aggregation_mode"] == "children_confirmed"
    assert ra["groups"][0]["counted_in_total"] is False

    rb = client.get(f"{API}/papers/{pv_b_id}/stats?academic_year_id={ay_id}").json()
    ub = {u["unit_id"]: u for u in rb["units"]}
    gw = ub["group:g2"]
    assert gw["unit_kind"] == "group_whole"
    assert gw["valid_count"] == 1  # 仅 p1 有效，p2 缺子项已排除
    assert gw["real_score_sum"] == 6.0
    assert gw["max_denominator"] == 8.0
    assert gw["score_rate"] == 0.75
    assert gw["unrecorded_count"] == 1
    assert gw["absent_count"] == 1
    # 未知子项留空，不算得分率与失分
    assert ub["g2_1"]["rate_status"] == "group_only"
    assert ub["g2_1"]["score_rate"] is None
    assert ub["g2_1"]["total_loss"] is None
    assert ub["g2_1"]["counted_in_total"] is False
    assert rb["summary"]["effective_paper_max"] == 8.0


# ─────────────────────────────────────────────────────────────
# 3. 同卷对照、禁止跨卷、越权拦截、缓存更新与 CSV 导出对齐
# ─────────────────────────────────────────────────────────────


def test_same_paper_comparison_export_alignment_cache_refresh_and_auth(client):
    db = SessionLocal()
    try:
        # 先建 other 学年，确保当前默认教学工作台上下文落在主测物理学年（D3 confirm 不接收 academic_year_id 参数）
        other_ay_id, other_ev_id, [other_c_id], _ = _seed_workspace(db, "other", class_sizes=(1,), subject="化学")
        ay_id, ev_id, [c1_id, c2_id], roster = _seed_workspace(db, "cmp", class_sizes=(2, 2))

        pv1, imap1 = _create_paper_with_items(
            db, ay_id, ev_id, exam_name="高二期中D6-cmp", variant="A",
            items_spec=[
                {
                    "item_id": "q1", "source_label": "第1题", "max_points": 4.0,
                    "max_points_source": "official", "primary_kp": "牛顿定律",
                    "question_type": "选择", "reference_answer": "A", "paper_path": "p1/Q1",
                    "review_status": "confirmed", "confirm_seq": 1,
                },
                {
                    "item_id": "q2", "source_label": "第2题", "max_points": 6.0,
                    "max_points_source": "rubric", "primary_kp": "动量守恒",
                    "question_type": "计算", "paper_path": "p2/Q2",
                    "review_status": "confirmed", "confirm_seq": 1,
                },
            ],
        )
        # 另一卷（B 卷）用于验证禁止跨卷合并
        pv2, imap2 = _create_paper_with_items(
            db, ay_id, ev_id, exam_name="高二期中D6-cmp", variant="B",
            items_spec=[{"item_id": "q1", "source_label": "第1题B", "max_points": 4.0, "max_points_source": "official", "review_status": "confirmed", "confirm_seq": 1}],
        )

        # c1 两个学生导入 pv1；c2 一个导入 pv1，一个暂缓行；other 卷不混入
        c1p1, c1p2 = roster[c1_id]
        c2p1, c2p2 = roster[c2_id]
        _import_class_scores(
            db, pv1, ay_id, ev_id, c1_id, imap1,
            [
                {"identity_id": c1p1[0], "sid": c1p1[1], "name": c1p1[2], "scores": {"q1": (4.0, "scored", "A", "4"), "q2": (3.0, "scored", None, "3")}},
                {"identity_id": c1p2[0], "sid": c1p2[1], "name": c1p2[2], "scores": {"q1": (0.0, "zero", "B", "0"), "q2": (6.0, "scored", None, "6")}},
            ],
            filename="c1.xlsx", digest="d1",
        )
        _import_class_scores(
            db, pv1, ay_id, ev_id, c2_id, imap1,
            [
                {"identity_id": c2p1[0], "sid": c2p1[1], "name": c2p1[2], "scores": {"q1": (4.0, "scored", "A", "4"), "q2": (1.0, "scored", None, "1")}},
                {"identity_id": c2p2[0], "sid": c2p2[1], "name": c2p2[2], "row_status": "held", "check_notes": ["总分核对冲突"], "scores": {"q1": 4.0, "q2": 6.0}},
            ],
            filename="c2.xlsx", digest="d2",
        )
        # pv2 也导入 c2 数据（不得窜入 pv1）
        _import_class_scores(
            db, pv2, ay_id, ev_id, c2_id, imap2,
            [{"identity_id": c2p1[0], "sid": c2p1[1], "name": c2p1[2], "scores": {"q1": 0.0}}],
            filename="c2b.xlsx", digest="d2b",
        )
        other_pv, _ = _create_paper_with_items(
            db, other_ay_id, other_ev_id, subject="化学", exam_name="高二期中D6-other",
            items_spec=[{"item_id": "q1", "source_label": "化学1"}],
        )
        pv1_id = pv1.id
        other_pv_id = other_pv.id
    finally:
        db.close()

    # 首次请求：miss 并落缓存
    r1 = client.get(f"{API}/papers/{pv1_id}/stats?academic_year_id={ay_id}")
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["cache"]["hit"] is False
    # c1: (4+3)+(0+6) = 13 / 20; c2: c2p1=(4+1)=5/10, c2p2 held excluded → total 18 / 30 = 60%
    assert d1["summary"]["total_numerator"] == 18.0
    assert d1["summary"]["total_denominator"] == 30.0
    assert d1["summary"]["weighted_score_rate"] == 0.6
    assert d1["summary"]["pending_verification_cell_count"] == 2  # c2p2 两题均为待核分
    assert len(d1["class_comparison"]) == 2

    # 第二次请求：hit
    r2 = client.get(f"{API}/papers/{pv1_id}/stats?academic_year_id={ay_id}")
    assert r2.json()["cache"]["hit"] is True

    # 筛选单班 + 单考点导出：讲评表 CSV 与矩阵 CSV 分子分母严格一致
    exp_l = client.get(
        f"{API}/papers/{pv1_id}/export?kind=lecture&academic_year_id={ay_id}&teaching_class_ids={c1_id}&primary_kp=动量守恒"
    )
    assert exp_l.status_code == 200
    lrows = _parse_csv_rows(exp_l.text)
    assert "总实得=9" in lrows[1]
    assert "总满分分母=12" in lrows[1]
    assert "加权得分率=75%" in lrows[1]

    exp_m = client.get(
        f"{API}/papers/{pv1_id}/export?kind=matrix&academic_year_id={ay_id}&teaching_class_ids={c1_id}&primary_kp=动量守恒"
    )
    assert exp_m.status_code == 200
    mrows = _parse_csv_rows(exp_m.text)
    assert "总实得=9" in mrows[1]
    assert "总满分分母=12" in mrows[1]
    assert "加权得分率=75%" in mrows[1]

    # 真实零分导出为 '0'，待核分导出明确中文标签
    exp_full_m = client.get(f"{API}/papers/{pv1_id}/export?kind=matrix&academic_year_id={ay_id}")
    full_text = exp_full_m.text.lstrip("\ufeff")
    assert ",0," in full_text or '"0"' in full_text
    assert "待核分" in full_text

    # 个人逐题明细接口（交付给 E1 / #24）：版本与分数对齐，不含错因臆断词，
    # 且省略 teaching_class_id 与显式传所在教学班 ID 时班级基准（class_score_rate/class_avg_score）完全一致
    det = client.get(f"{API}/papers/{pv1_id}/students/{c1p2[0]}?academic_year_id={ay_id}")
    assert det.status_code == 200, det.text
    det_json = det.json()
    det_with_cls = client.get(
        f"{API}/papers/{pv1_id}/students/{c1p2[0]}?academic_year_id={ay_id}&teaching_class_id={c1_id}"
    )
    assert det_with_cls.status_code == 200, det_with_cls.text
    det_cls_json = det_with_cls.json()
    assert det_json["student"] == det_cls_json["student"]
    assert det_json["summary"] == det_cls_json["summary"]
    assert det_json["items"] == det_cls_json["items"]
    q1_det = next(it for it in det_json["items"] if it["unit_id"] == "q1")
    # 一班 q1=(4+0)/(4*2)=50%、均分 2.0（绝非跨两班合计的 66.67% / 2.67）
    assert q1_det["class_score_rate"] == 0.5
    assert q1_det["class_avg_score"] == 2.0
    assert det_json["paper_version"]["revision_counter"] == d1["paper_version"]["revision_counter"]
    assert det_json["summary"]["valid_score_sum"] == 6.0
    assert det_json["summary"]["effective_max_sum"] == 10.0
    assert det_json["summary"]["loss_sum"] == 4.0
    det_text = det.text
    for bad in FORBIDDEN_CAUSAL_WORDS:
        assert bad not in det_text

    # D3 修订分值后 stats_stale=1 → D6 自动重算更新缓存并清 stats_stale=0
    rev_res = client.post(
        f"{API}/papers/{pv1_id}/items/confirm",
        json={
            "base_revision": d1["paper_version"]["revision_counter"],
            "request_id": "d6-revise-q1",
            "items": [
                {
                    "item_id": "q1",
                    "max_points": 5.0,
                    "max_points_source": "teacher",
                    "max_points_evidence": "更正为5分",
                }
            ],
        },
    )
    assert rev_res.status_code == 200, rev_res.text
    assert rev_res.json()["stats_refresh_needed"] is True

    r3 = client.get(f"{API}/papers/{pv1_id}/stats?academic_year_id={ay_id}")
    d3 = r3.json()
    assert d3["cache"]["hit"] is False
    assert d3["cache"]["stats_stale_cleared"] is True
    # q1 改为 5 分后分母 = 5*3 + 6*3 = 33
    assert d3["summary"]["total_denominator"] == 33.0
    assert d3["paper_version"]["stats_stale"] is False

    # 越权访问（跨学年/跨学科/不存在学生）一律 404
    assert client.get(f"{API}/papers/{other_pv_id}/stats?academic_year_id={ay_id}").status_code == 404
    assert client.get(f"{API}/papers/{pv1_id}/students/{c1p1[0]}?academic_year_id={other_ay_id}").status_code == 404
    assert client.get(f"{API}/papers/{pv1_id}/students/999999?academic_year_id={ay_id}").status_code == 404


# ─────────────────────────────────────────────────────────────
# 4. 持久化：0029 → 0030 迁移升级、降级回滚幂等 + SQLite WAL 备份恢复
# ─────────────────────────────────────────────────────────────


def test_alembic_0029_to_0030_and_wal_backup_restore(tmp_path: Path):
    ensure_app_schema()
    backend_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    cfg = Config(os.path.join(backend_dir, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(backend_dir, "alembic"))

    with _db_engine.connect() as conn:
        current = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
    if current != ALEMBIC_HEAD:
        command.stamp(cfg, ALEMBIC_HEAD)

    # 降回 0029 模拟旧库并写入一条旧试卷版本
    command.downgrade(cfg, "0029")
    assert "ws_paper_stats_cache" not in inspect(_db_engine).get_table_names()

    with _db_engine.begin() as conn:
        ay_id = conn.execute(
            text(
                "INSERT INTO academic_year (name, start_date, end_date) VALUES ('2025-2026-mig-d6', '2025-09-01', '2026-07-01')"
            )
        ).lastrowid
        old_pv_id = conn.execute(
            text(
                "INSERT INTO ws_paper_version (academic_year_id, exam_event_id, exam_name, subject, paper_variant, version_no, status) "
                "VALUES (:ay, NULL, '旧库试卷D6', '物理', 'main', 1, 'draft')"
            ),
            {"ay": ay_id},
        ).lastrowid

    # 升级至 0030：旧数据完整保留且缓存表就绪
    command.upgrade(cfg, "0030")
    assert "ws_paper_stats_cache" in inspect(_db_engine).get_table_names()
    db = SessionLocal()
    try:
        pv = db.get(WsPaperVersion, old_pv_id)
        assert pv is not None and pv.exam_name == "旧库试卷D6"
        cache_entry = WsPaperStatsCache(
            paper_version_id=old_pv_id,
            scope_key="classes:1",
            revision_counter=1,
            data_fingerprint="abc123",
            payload_json={"summary": {"weighted_score_rate": 0.75}},
            computed_at=datetime.utcnow(),
        )
        db.add(cache_entry)
        db.commit()
    finally:
        db.close()

    # SQLite WAL 一致性备份与恢复验证
    db_file = Path(str(_db_engine.url.database))
    backup_file = tmp_path / "d6_wal_backup.db"
    src_conn = sqlite3.connect(str(db_file))
    dst_conn = sqlite3.connect(str(backup_file))
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()

    verify_conn = sqlite3.connect(str(backup_file))
    try:
        cnt = verify_conn.execute(
            "SELECT COUNT(*) FROM ws_paper_stats_cache WHERE paper_version_id = ?",
            (old_pv_id,),
        ).fetchone()[0]
        assert cnt == 1
    finally:
        verify_conn.close()

    # 降级 → 再升级幂等，结束停在 ALEMBIC_HEAD
    command.downgrade(cfg, "0029")
    assert "ws_paper_stats_cache" not in inspect(_db_engine).get_table_names()
    command.upgrade(cfg, ALEMBIC_HEAD)
    assert "ws_paper_stats_cache" in inspect(_db_engine).get_table_names()
    with _db_engine.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == ALEMBIC_HEAD


# ─────────────────────────────────────────────────────────────
# 5. PR #47 审核整改专项回归（覆盖全部 5 项后端 P2 意见）
# ─────────────────────────────────────────────────────────────


def test_pr47_equal_sum_inplace_swap_invalidates_cache_and_unimported_labels_sync(client):
    """覆盖审核 P2：
    1) 原地等总分改分（4,3 → 3,4）必须使缓存失效并重算出新得分率（7/12=58.33%）；
    2) 命中缓存时未导入班级 ID 与标签均按当前请求重建（正反顺序均验证）。
    """
    db = SessionLocal()
    try:
        ay_id, ev_id, [c1_id, c2_id], roster = _seed_workspace(db, "pr47cache", class_sizes=(2, 1))
        c1_label = db.get(TeachingClass, c1_id).label
        pv, imap = _create_paper_with_items(
            db, ay_id, ev_id, exam_name="高二期中D6-pr47cache", variant="A",
            items_spec=[
                {
                    "item_id": "q1", "source_label": "第1题", "max_points": 4.0,
                    "max_points_source": "official", "review_status": "confirmed", "confirm_seq": 1,
                },
                {
                    "item_id": "q2", "source_label": "第2题", "max_points": 6.0,
                    "max_points_source": "official", "review_status": "confirmed", "confirm_seq": 1,
                },
            ],
        )
        pv_b, imap_b = _create_paper_with_items(
            db, ay_id, ev_id, exam_name="高二期中D6-pr47cache", variant="B",
            items_spec=[
                {
                    "item_id": "q1", "source_label": "第1题B", "max_points": 4.0,
                    "max_points_source": "official", "review_status": "confirmed", "confirm_seq": 1,
                }
            ],
        )
        c1p1, c1p2 = roster[c1_id]
        c2p1 = roster[c2_id][0]
        _import_class_scores(
            db, pv, ay_id, ev_id, c1_id, imap,
            [
                {"identity_id": c1p1[0], "sid": c1p1[1], "name": c1p1[2], "scores": {"q1": 4.0, "q2": 3.0}},
                {"identity_id": c1p2[0], "sid": c1p2[1], "name": c1p2[2], "scores": {"q1": 0.0, "q2": 6.0}},
            ],
            filename="c1.xlsx", digest="pr47-c1",
        )
        _import_class_scores(
            db, pv, ay_id, ev_id, c2_id, imap,
            [{"identity_id": c2p1[0], "sid": c2p1[1], "name": c2p1[2], "scores": {"q1": 4.0, "q2": 1.0}}],
            filename="c2.xlsx", digest="pr47-c2",
        )
        # pv_b 仅导入 c2（c1 未导入）
        _import_class_scores(
            db, pv_b, ay_id, ev_id, c2_id, imap_b,
            [{"identity_id": c2p1[0], "sid": c2p1[1], "name": c2p1[2], "scores": {"q1": 4.0}}],
            filename="c2b.xlsx", digest="pr47-c2b",
        )
        pv_id = pv.id
        pv_b_id = pv_b.id
        q1_db_id = imap["q1"].id
        q2_db_id = imap["q2"].id
    finally:
        db.close()

    # 1) 等总分原地改分：初始 q1=(4+0+4)/12=66.67%
    r0 = client.get(f"{API}/papers/{pv_id}/stats?academic_year_id={ay_id}").json()
    assert r0["cache"]["hit"] is False
    assert r0["units"][0]["score_rate"] == round(8.0 / 12.0, 4)

    # 再次请求命中缓存
    r1 = client.get(f"{API}/papers/{pv_id}/stats?academic_year_id={ay_id}").json()
    assert r1["cache"]["hit"] is True

    # 原地把 c1p1 两题从 4、3 改为 3、4（总分不变，版本/状态/导入记录不变）
    db = SessionLocal()
    try:
        s_q1 = (
            db.query(WsPaperItemScore)
            .filter(
                WsPaperItemScore.paper_version_id == pv_id,
                WsPaperItemScore.identity_id == c1p1[0],
                WsPaperItemScore.scoring_item_id == q1_db_id,
            )
            .first()
        )
        s_q2 = (
            db.query(WsPaperItemScore)
            .filter(
                WsPaperItemScore.paper_version_id == pv_id,
                WsPaperItemScore.identity_id == c1p1[0],
                WsPaperItemScore.scoring_item_id == q2_db_id,
            )
            .first()
        )
        s_q1.score = 3.0
        s_q2.score = 4.0
        db.commit()
    finally:
        db.close()

    r2 = client.get(f"{API}/papers/{pv_id}/stats?academic_year_id={ay_id}").json()
    assert r2["cache"]["hit"] is False
    assert r2["units"][0]["real_score_sum"] == 7.0
    assert r2["units"][0]["score_rate"] == round(7.0 / 12.0, 4)

    # 2) 未导入班级 ID 与标签正反顺序命中缓存均准确同步
    # 正向：先带 [c1, c2]（仅 c2 导入）→ 再不带班级参数（命中 classes:c2）
    fwd1 = client.get(
        f"{API}/papers/{pv_b_id}/stats?academic_year_id={ay_id}&teaching_class_ids={c1_id},{c2_id}"
    ).json()
    assert fwd1["cache"]["hit"] is False
    assert fwd1["unimported_requested_class_ids"] == [c1_id]
    assert fwd1["unimported_requested_class_labels"] == [c1_label]

    fwd2 = client.get(f"{API}/papers/{pv_b_id}/stats?academic_year_id={ay_id}").json()
    assert fwd2["cache"]["hit"] is True
    assert fwd2["unimported_requested_class_ids"] == []
    assert fwd2["unimported_requested_class_labels"] == []

    # 反向：清缓存后先不带班级参数 → 再带 [c1, c2]（命中 classes:c2）
    db = SessionLocal()
    try:
        db.query(WsPaperStatsCache).filter(WsPaperStatsCache.paper_version_id == pv_b_id).delete()
        db.commit()
    finally:
        db.close()

    rev1 = client.get(f"{API}/papers/{pv_b_id}/stats?academic_year_id={ay_id}").json()
    assert rev1["cache"]["hit"] is False
    assert rev1["unimported_requested_class_ids"] == []
    assert rev1["unimported_requested_class_labels"] == []

    rev2 = client.get(
        f"{API}/papers/{pv_b_id}/stats?academic_year_id={ay_id}&teaching_class_ids={c1_id},{c2_id}"
    ).json()
    assert rev2["cache"]["hit"] is True
    assert rev2["unimported_requested_class_ids"] == [c1_id]
    assert rev2["unimported_requested_class_labels"] == [c1_label]


def test_pr47_mixed_mode_whole_group_not_counted_as_regular(client):
    """覆盖审核 P2：整组子项存在混合计分方式（如 bonus+excluded 或 regular+bonus）且子项满分不全时，
    绝不回退为 regular 计入常规分子/分母与个人失分。"""
    db = SessionLocal()
    try:
        ay_id, ev_id, [c1_id], roster = _seed_workspace(db, "pr47mixed", class_sizes=(2,))
        pv, imap = _create_paper_with_items(
            db, ay_id, ev_id, exam_name="高二期中D6-pr47mixed",
            items_spec=[
                {
                    "item_id": "reg1", "source_label": "必做1", "max_points": 4.0,
                    "max_points_source": "paper", "review_status": "confirmed", "confirm_seq": 1,
                },
                {
                    "item_id": "m1", "source_label": "混组(加分)", "group_key": "gm1", "group_label": "混合组1",
                    "scoring_mode": "bonus", "max_points": None, "max_points_source": "unknown",
                    "review_status": "confirmed", "confirm_seq": 1,
                },
                {
                    "item_id": "m2", "source_label": "混组(不计)", "group_key": "gm1", "group_label": "混合组1",
                    "scoring_mode": "excluded", "max_points": None, "max_points_source": "unknown",
                    "review_status": "confirmed", "confirm_seq": 1,
                },
                {
                    "item_id": "m3", "source_label": "混组2(必做)", "group_key": "gm2", "group_label": "混合组2",
                    "scoring_mode": "regular", "max_points": None, "max_points_source": "unknown",
                    "review_status": "confirmed", "confirm_seq": 1,
                },
                {
                    "item_id": "m4", "source_label": "混组2(加分)", "group_key": "gm2", "group_label": "混合组2",
                    "scoring_mode": "bonus", "max_points": None, "max_points_source": "unknown",
                    "review_status": "confirmed", "confirm_seq": 1,
                },
            ],
            groups_spec=[
                {
                    "group_key": "gm1", "group_label": "混合组1", "max_points": 8.0,
                    "max_points_source": "rubric", "member_item_ids": ["m1", "m2"], "confirm_seq": 1,
                },
                {
                    "group_key": "gm2", "group_label": "混合组2", "max_points": 10.0,
                    "max_points_source": "rubric", "member_item_ids": ["m3", "m4"], "confirm_seq": 1,
                },
            ],
        )
        p1, p2 = roster[c1_id]
        _import_class_scores(
            db, pv, ay_id, ev_id, c1_id, imap,
            [
                {"identity_id": p1[0], "sid": p1[1], "name": p1[2], "scores": {"reg1": 4.0, "m1": 3.0, "m2": 2.0, "m3": 4.0, "m4": 1.0}},
                {"identity_id": p2[0], "sid": p2[1], "name": p2[2], "scores": {"reg1": 2.0, "m1": 1.0, "m2": 0.0, "m3": 2.0, "m4": 0.0}},
            ],
        )
        pv_id = pv.id
    finally:
        db.close()

    res = client.get(f"{API}/papers/{pv_id}/stats?academic_year_id={ay_id}").json()
    by_id = {u["unit_id"]: u for u in res["units"]}
    assert by_id["group:gm1"]["counted_in_total"] is False
    assert by_id["group:gm1"]["score_rate"] is None
    assert by_id["group:gm2"]["counted_in_total"] is False
    assert by_id["group:gm2"]["score_rate"] is None
    # 常规合计仅含 reg1：有效满分 4，两生 (4+2)/8 = 75%
    assert res["summary"]["effective_paper_max"] == 4.0
    assert res["summary"]["total_numerator"] == 6.0
    assert res["summary"]["total_denominator"] == 8.0
    assert res["summary"]["weighted_score_rate"] == 0.75

    # 个人失分亦不受混合组污染：p1 失 0 分，p2 仅在 reg1 失 2 分
    det1 = client.get(f"{API}/papers/{pv_id}/students/{p1[0]}?academic_year_id={ay_id}").json()
    assert det1["summary"]["lost_unit_count"] == 0
    assert det1["summary"]["loss_sum"] == 0.0


def test_pr47_multi_subject_year_endpoints_and_merged_event_fact_dedup(client):
    """覆盖审核 P2：
    1) 同一学年存在多学科活跃教学班时，四个新端点均不因未传 subject 报 422，且显式错学科仍 404；
    2) 合并考试事件中旧事件 ScoreFact 为 NULL、新事件为有效实考分时，缺小题响应行判为未录而非缺考。
    """
    db = SessionLocal()
    try:
        ay_id, ev_old_id, [c_phys_id], roster = _seed_workspace(db, "pr47multi", class_sizes=(2,), subject="物理")
        # 同一学年增加第二个活跃学科（化学），形成多学科工作台
        c_chem = TeachingClass(academic_year_id=ay_id, subject="化学", grade=2, label="高二化学1班-pr47multi")
        db.add(c_chem)
        db.flush()

        # 合并考试事件：ev_old（旧事件）并入 ev_root（根事件）
        ev_root = WorkspaceExamEvent(academic_year_id=ay_id, grade=2, exam_name="高二期中D6-pr47multi-合并根")
        db.add(ev_root)
        db.flush()
        ev_old = db.get(WorkspaceExamEvent, ev_old_id)
        ev_old.merged_into_id = ev_root.id

        p1, p2 = roster[c_phys_id]
        # p2 在旧事件中有一条 NULL（缺考）记录，但在新根事件中有更高 id 的有效分 85.0
        old_sf = (
            db.query(ScoreFact)
            .filter(ScoreFact.exam_event_id == ev_old_id, ScoreFact.identity_id == p2[0])
            .first()
        )
        old_sf.score = None
        db.add(
            ScoreFact(
                data_domain="teaching",
                academic_year_id=ay_id,
                subject="物理",
                exam_event_id=ev_root.id,
                exam_name=ev_root.exam_name,
                exam_date=date(2026, 11, 20),
                class_ref_id=c_phys_id,
                identity_id=p2[0],
                score=85.0,
            )
        )
        db.flush()

        pv, imap = _create_paper_with_items(
            db, ay_id, ev_root.id, subject="物理", exam_name=ev_root.exam_name,
            items_spec=[
                {
                    "item_id": "q1", "source_label": "第1题", "max_points": 4.0,
                    "max_points_source": "official", "review_status": "confirmed", "confirm_seq": 1,
                }
            ],
        )
        # 仅导入 p1 的小题响应，p2 无小题响应行（应判 unrecorded 未录，而非 absent 缺考）
        _import_class_scores(
            db, pv, ay_id, ev_root.id, c_phys_id, imap,
            [{"identity_id": p1[0], "sid": p1[1], "name": p1[2], "scores": {"q1": 4.0}}],
        )
        pv_id = pv.id
    finally:
        db.close()

    # 四个端点在不传 subject 时均可在多学科同学年正常工作（绝不 422）
    r_stats = client.get(f"{API}/papers/{pv_id}/stats?academic_year_id={ay_id}")
    assert r_stats.status_code == 200, r_stats.text
    d = r_stats.json()
    assert d["units"][0]["absent_count"] == 0
    assert d["units"][0]["unrecorded_count"] == 1
    p2_row = next(s for s in d["matrix"]["students"] if s["identity_id"] == p2[0])
    assert p2_row["cells"]["q1"]["status"] == "unrecorded"

    r_ref = client.post(f"{API}/papers/{pv_id}/stats/refresh?academic_year_id={ay_id}")
    assert r_ref.status_code == 200, r_ref.text

    r_stu = client.get(f"{API}/papers/{pv_id}/students/{p1[0]}?academic_year_id={ay_id}")
    assert r_stu.status_code == 200, r_stu.text

    r_exp = client.get(f"{API}/papers/{pv_id}/export?kind=lecture&academic_year_id={ay_id}")
    assert r_exp.status_code == 200, r_exp.text

    # 显式传入错误学科仍被 404 拦截
    assert client.get(f"{API}/papers/{pv_id}/stats?academic_year_id={ay_id}&subject=化学").status_code == 404
