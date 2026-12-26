"""F1 (#27) 跨模块端到端验收测试（100% 合成数据，隔离临时库）。

覆盖总计划 #2 与 Issue #27 全部跨模块验收项：
1. 双工作台合成数据集：
   - 双学年（2024-2025 / 2025-2026）、行政班 H6 ↔ 教学班 T6（物理）显式关联、
     未关联教学班 T8（含同名同裸号碰撞学生）、空教学班 T-empty、越界行政班 H9；
   - 同名异日考试（「月考」2025-09-20 与 2025-10-20）与根考试事件（event:<id>）；
   - 正常分、真实 0.0 分、缺考（score=None 且故意残留 grade_percentile=0.01）与改分重算；
   - 旧版 homework_type-only 批次与 C1 content 批次共存兼容。
2. 五面口径一致性与权限隔离：
   - v1 REST API、CSV 导出、学生/诊断报告、应用内只读对话工具、只读 MCP（双域与单域）；
   - 空数据、跨班/跨科/越界访问返回确定性 4xx 或诚实空态，零写入，不回退全年级。
3. 教师路径 1：选考试 → 核对变化（多场比较 + 可选目标线）→ 关注队列/跟进 → 固定起点复查
   → 预警反馈与漏报抽查；含错误恢复、重复提交防护与改分后重算。
4. 教师路径 2（无任何 AI 模型配置也可完整完成）：
   - 动态小题分导入（.xlsx，含混合列）→ 手工确认（D3）→ 本地讲评表与学生×题目矩阵（D6）
     → 个人失分题清单（E1）→ 冻结题单订正批次（E2）→ 下次考点回看（D7，区分未考查与 0 分）
     → 考后按需人工关联作业与知识点（E3）。
   - 双 AI 通道同输入一致性核对（外部 AI D4 与系统内解析 D5 注入完全相同的 v1 候选 JSON，
     均不自动确认，经 D3 确认到两份同分平行卷后，D3/D6/E1/D7 正式输出逐值一致）。
   - 错误恢复、重复提交（request_id / stale base_revision）与重新核分同步差异核对。
5. 跨模块观察回归确认（不改他模块代码，锁定已知问题现状供报告与 PR 单独说明）：
   - D3 写入端点（如 items/confirm）未接收 academic_year_id 参数的多学年限制（#19）；
   - MCP 在 MCP_EXCLUDE_NOTES=true 下对 ws_alert_feedback 的可见性说明（#13 / MCP）。
"""

from __future__ import annotations

import copy
import csv
import io
import json
import sqlite3
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

import openpyxl
import pytest
from PIL import Image

from app.api.ai_models import _config_fingerprint
from app.api.chat_tools import execute_session_tool, resolve_scope_snapshot
from app.db import workspace_models as wm
from app.db.models import Base, HomeworkSetting, SessionLocal, Teacher
from app.mcp.config import DataAccessPolicy
from app.mcp.datasets import (
    get_homework_dataset,
    get_notes_and_interventions_dataset,
    get_scores_dataset,
)
from app.mcp.sql_engine import execute_readonly_sql
from app.paper_parsing import vision_service as vs

# ─────────────────────────────────────────────────────────────
# 通用合成数据与辅助函数
# ─────────────────────────────────────────────────────────────


def _clear_db(db) -> None:
    for table in reversed(Base.metadata.sorted_tables):
        db.execute(table.delete())
    db.commit()


def _make_xlsx_bytes(headers: list[str], rows: list[list[object]]) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "小题分"
    ws.append(headers)
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _make_png_bytes(width: int = 120, height: int = 160) -> bytes:
    img = Image.new("RGB", (width, height), (242, 245, 250))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _build_v1_candidate(task: dict, *, catalog_codes: dict[str, str] | None = None) -> dict:
    """按 D1 契约生成确定性 v1 候选 JSON（两道常规题：第1题 2 分、第2题 5 分，共 7 分）。"""
    codes = catalog_codes or {}
    items = []
    for idx, src in enumerate(task["items"]):
        if idx == 0:
            items.append(
                {
                    "item_id": src["item_id"],
                    "source_label": src["source_label"],
                    "question_path": "第1题",
                    "question_ref": "p1:L1",
                    "match": "matched",
                    "kind": "单选",
                    "max_points": 2,
                    "points_source": "paper",
                    "points_ref": "p1:L1",
                    "points_evidence": "每题2分",
                    "scoring_mode": "regular",
                    "reference_answer": "B",
                    "answer_ref": "p2:L1",
                    "primary_topic": "牛顿运动定律",
                    "secondary_topics": [],
                    "topic_id": codes.get("newton"),
                    "skill": "判断受力平衡",
                    "evidence": "考查牛顿第二定律",
                    "compare_when": "同考点且设问和难度相近",
                    "status": "candidate",
                    "issues": [],
                }
            )
        else:
            items.append(
                {
                    "item_id": src["item_id"],
                    "source_label": src["source_label"],
                    "question_path": "第2题",
                    "question_ref": "p1:L5",
                    "match": "matched",
                    "kind": "计算",
                    "max_points": 5,
                    "points_source": "rubric",
                    "points_ref": "p2:L5",
                    "points_evidence": "满分5分",
                    "scoring_mode": "regular",
                    "reference_answer": "F=ma",
                    "answer_ref": "p2:L6",
                    "primary_topic": "动能定理",
                    "secondary_topics": [],
                    "topic_id": codes.get("kinetic"),
                    "skill": "列动能定理方程",
                    "evidence": "合外力做功等于动能变化",
                    "compare_when": "同考点且设问和难度相近",
                    "status": "candidate",
                    "issues": [],
                }
            )
    return {
        "schema_version": "1.0",
        "task_id": task["task_id"],
        "answer_layout": "embedded",
        "answer_regions": ["p2:L1-L6 卷末参考答案区"],
        "paper_max": 7,
        "paper_max_ref": "p1:header",
        "items": items,
        "groups": [],
        "unmatched_questions": [],
        "warnings": [],
    }


def _seed_dual_workbench(db) -> SimpleNamespace:
    """构造完整双工作台合成数据：双学年、关联/未关联/空班、同名异日、0/缺考/残留值、旧作业兼容。"""
    _clear_db(db)
    db.add(Teacher(id=1, name="F1合成教师", school="合成实验中学", target_class_high2=6))
    db.add(HomeworkSetting(key="active_grade", value="2"))

    # 双学年：历史学年 + 当前学年
    ay_prev = wm.AcademicYear(name="2024-2025", start_date=date(2024, 9, 1), end_date=date(2025, 7, 15))
    ay_curr = wm.AcademicYear(name="2025-2026", start_date=date(2025, 9, 1), end_date=date(2026, 7, 15))
    db.add_all([ay_prev, ay_curr])
    db.flush()

    term_curr = wm.Term(
        academic_year_id=ay_curr.id,
        name="第一学期",
        start_date=date(2025, 9, 1),
        end_date=date(2026, 1, 31),
    )
    hw_sem = wm.WsHomeworkSemester(
        academic_year_id=ay_curr.id,
        name="第一学期",
        start_date=date(2025, 9, 1),
        end_date=date(2026, 1, 31),
        is_current=1,
        mode="manual",
    )
    db.add_all([term_curr, hw_sem])

    # 行政班：H6（教师绑定）、H9（非绑定/越界）
    h6 = wm.AdministrativeClass(academic_year_id=ay_curr.id, grade=2, class_num=6, label="高二6班")
    h9 = wm.AdministrativeClass(academic_year_id=ay_curr.id, grade=2, class_num=9, label="高二9班")
    h6_prev = wm.AdministrativeClass(academic_year_id=ay_prev.id, grade=1, class_num=6, label="高一6班")
    # 教学班：T6（与 H6 关联）、T8（未关联，含同名同裸号碰撞生）、T-empty（空班）、T6_prev（旧学年）
    t6 = wm.TeachingClass(academic_year_id=ay_curr.id, subject="物理", grade=2, label="高二物理6班", status="active")
    t8 = wm.TeachingClass(academic_year_id=ay_curr.id, subject="物理", grade=2, label="高二物理8班", status="active")
    t_empty = wm.TeachingClass(academic_year_id=ay_curr.id, subject="物理", grade=2, label="高二物理空班", status="active")
    t6_prev = wm.TeachingClass(academic_year_id=ay_prev.id, subject="物理", grade=1, label="高一物理6班", status="active")
    db.add_all([h6, h9, h6_prev, t6, t8, t_empty, t6_prev])
    db.flush()

    def _id(domain: str, name: str, xueji: int | None = 1) -> wm.WsStudentIdentity:
        obj = wm.WsStudentIdentity(data_domain=domain, display_name=name, xueji=xueji)
        db.add(obj)
        db.flush()
        return obj

    def _alias(ident: wm.WsStudentIdentity, domain: str, ay_id: int, val: str) -> None:
        db.add(
            wm.WsStudentAlias(
                identity_id=ident.id,
                data_domain=domain,
                academic_year_id=ay_id,
                alias_value=val,
                alias_scope=str(ay_id),
                source="f1-synthetic",
            )
        )

    # H6 学生（林甲/林乙/林丙），T6 关联交集林甲/林乙/林丙
    jia_h = _id("homeroom", "林甲", 1)
    yi_h = _id("homeroom", "林乙", 1)
    bing_h = _id("homeroom", "林丙", 1)
    outsider_h = _id("homeroom", "林越", 1)

    jia_t = _id("teaching", "林甲", 1)
    yi_t = _id("teaching", "林乙", 1)
    bing_t = _id("teaching", "林丙", 1)
    # T8 碰撞学生：与 H6 林甲完全同名、同裸号 01，严禁自动合并或泄露
    collide_t8 = _id("teaching", "林甲", 1)
    # 旧学年学生
    prev_t = _id("teaching", "旧届甲", "20240601")

    for ident, dom, alias_val, cls_id in [
        (jia_h, "homeroom", "2025H6-01", h6.id),
        (yi_h, "homeroom", "2025H6-02", h6.id),
        (bing_h, "homeroom", "2025H6-03", h6.id),
        (outsider_h, "homeroom", "2025H9-01", h9.id),
    ]:
        _alias(ident, dom, ay_curr.id, alias_val)
        db.add(
            wm.Enrollment(
                admin_class_id=cls_id,
                identity_id=ident.id,
                valid_from=date(2025, 9, 1),
                status="active",
            )
        )

    for ident, alias_val, tc_id, ay_id in [
        (jia_t, "2025T6-01", t6.id, ay_curr.id),
        (yi_t, "2025T6-02", t6.id, ay_curr.id),
        (bing_t, "2025T6-03", t6.id, ay_curr.id),
        (collide_t8, "2025T8-01", t8.id, ay_curr.id),
        (prev_t, "2024T6-01", t6_prev.id, ay_prev.id),
    ]:
        _alias(ident, "teaching", ay_id, alias_val)
        db.add(
            wm.TeachingClassMember(
                teaching_class_id=tc_id,
                identity_id=ident.id,
                valid_from=date(2024, 9, 1) if ay_id == ay_prev.id else date(2025, 9, 1),
                source="f1-synthetic",
            )
        )

    # 显式关联 H6 ↔ T6
    link = wm.HomeroomTeachingLink(
        admin_class_id=h6.id,
        teaching_class_id=t6.id,
        academic_year_id=ay_curr.id,
        subject="物理",
        share_categories=json.dumps(
            ["current_subject_scores", "current_subject_homework", "roster_identity"]
        ),
        valid_from=date(2025, 9, 1),
        share_history_from=date(2025, 9, 1),
        status="active",
        version=1,
    )
    db.add(link)
    db.flush()
    for h_id, t_id in [(jia_h.id, jia_t.id), (yi_h.id, yi_t.id), (bing_h.id, bing_t.id)]:
        db.add(
            wm.LinkedStudent(
                link_id=link.id,
                homeroom_identity_id=h_id,
                teaching_identity_id=t_id,
                confirm_basis="f1-declared",
            )
        )

    # 考试事件：同名异日两场「月考」+ 一场「期中」+ 一场旧学年「期末」
    ev1 = wm.WorkspaceExamEvent(academic_year_id=ay_curr.id, grade=2, exam_name="月考")
    ev2 = wm.WorkspaceExamEvent(academic_year_id=ay_curr.id, grade=2, exam_name="月考")
    ev3 = wm.WorkspaceExamEvent(academic_year_id=ay_curr.id, grade=2, exam_name="期中")
    ev_prev = wm.WorkspaceExamEvent(academic_year_id=ay_prev.id, grade=1, exam_name="期末")
    db.add_all([ev1, ev2, ev3, ev_prev])
    db.flush()

    exams_curr = [
        ("月考", date(2025, 9, 20), ev1.id),
        ("月考", date(2025, 10, 20), ev2.id),
        ("期中", date(2025, 11, 20), ev3.id),
    ]

    # 班主任域成绩：
    # - 林甲：正常（三场物理 90/84/60，主三门名次 120/180/320 — 明显下滑，触发关注）
    # - 林乙：真实 0 分（月考2 物理 0.0 分，应保留为有效实考 0 分）
    # - 林丙：缺考（期中 物理 score=None，故意残留 grade_percentile=0.01，必须屏蔽）
    # - 林越（H9 越界）：高分 99 分，不得进入 H6 统计或查询
    h_specs = [
        (jia_h.id, h6.id, [90.0, 84.0, 60.0], [120, 180, 320], [260.0, 240.0, 210.0], [0.20, 0.30, 0.55]),
        (yi_h.id, h6.id, [78.0, 0.0, 82.0], [220, 480, 210], [235.0, 180.0, 240.0], [0.35, 0.80, 0.33]),
        (bing_h.id, h6.id, [70.0, 74.0, None], [310, 290, None], [220.0, 225.0, None], [0.50, 0.46, None]),
        (outsider_h.id, h9.id, [99.0, 99.0, 99.0], [10, 10, 10], [295.0, 295.0, 295.0], [0.02, 0.02, 0.02]),
    ]
    for ident_id, cls_id, phy_scores, ranks, totals, pcts in h_specs:
        for i, (ename, edate, ev_id) in enumerate(exams_curr):
            common = dict(
                data_domain="homeroom",
                academic_year_id=ay_curr.id,
                class_ref_id=cls_id,
                identity_id=ident_id,
                exam_name=ename,
                exam_date=edate,
                exam_event_id=ev_id,
                source="f1-synthetic",
            )
            # 总分（主三门）
            if totals[i] is not None:
                db.add(
                    wm.ScoreFact(
                        **common,
                        total_type="主三门",
                        score=totals[i],
                        xueji_rank=ranks[i],
                        grade_percentile=pcts[i],
                    )
                )
            else:
                # 缺考总分行故意残留百分位
                db.add(
                    wm.ScoreFact(
                        **common,
                        total_type="主三门",
                        score=None,
                        xueji_rank=None,
                        grade_percentile=0.01,
                    )
                )
            # 物理单科
            p_score = phy_scores[i]
            db.add(
                wm.ScoreFact(
                    **common,
                    subject="物理",
                    score=p_score,
                    grade_score=p_score if p_score is not None else 99.0,
                    grade_percentile=(pcts[i] if p_score is not None else 0.01),
                )
            )
            # 语文/数学/英语（仅 homeroom，不得泄露给 teaching）
            if totals[i] is not None:
                db.add(wm.ScoreFact(**common, subject="语文", score=82.0, grade_percentile=0.40))
                db.add(wm.ScoreFact(**common, subject="数学", score=88.0, grade_percentile=0.35))

    # 教学域物理成绩（T6 + T8 碰撞生）
    t_specs = [
        (jia_t.id, t6.id, [90.0, 84.0, 60.0]),
        (yi_t.id, t6.id, [78.0, 0.0, 82.0]),
        (bing_t.id, t6.id, [70.0, 74.0, None]),
        (collide_t8.id, t8.id, [55.0, 58.0, 59.0]),
    ]
    for ident_id, tc_id, phy_scores in t_specs:
        for i, (ename, edate, ev_id) in enumerate(exams_curr):
            p_score = phy_scores[i]
            db.add(
                wm.ScoreFact(
                    data_domain="teaching",
                    academic_year_id=ay_curr.id,
                    class_ref_id=tc_id,
                    identity_id=ident_id,
                    exam_name=ename,
                    exam_date=edate,
                    exam_event_id=ev_id,
                    subject="物理",
                    score=p_score,
                    grade_score=p_score if p_score is not None else 99.0,
                    grade_percentile=(0.25 if p_score is not None else 0.01),
                    source="f1-synthetic",
                )
            )

    # 旧学年教学成绩（用于验证 D3 多学年限制与隔离）
    db.add(
        wm.ScoreFact(
            data_domain="teaching",
            academic_year_id=ay_prev.id,
            class_ref_id=t6_prev.id,
            identity_id=prev_t.id,
            exam_name="期末",
            exam_date=date(2025, 6, 20),
            exam_event_id=ev_prev.id,
            subject="物理",
            score=76.0,
            source="f1-synthetic",
        )
    )

    # 班主任私密档案（绝不得泄露给教学域或教学 MCP）
    db.add(
        wm.WsStudentNote(
            data_domain="homeroom",
            person_id=jia_h.id,
            date=date(2025, 10, 22),
            category="谈话",
            content="班主任私密谈话内容-不可跨到教学域",
            problem="阶段下滑需面批",
            measures="每周错题复盘",
            subject_scope="物理",
            target_metric="total:主三门",
            baseline_value={
                "metric": "total:主三门",
                "unit": "rank",
                "value": 180,
                "exam_name": "月考",
                "exam_date": "2025-10-20",
                "source": "auto",
            },
            start_date=date(2025, 10, 22),
            review_date=date(2025, 11, 25),
            status="open",
            source="f1-synthetic",
        )
    )

    # 旧版 homework_type-only 作业批次 + C1 content 批次共存兼容
    expected_t6 = json.dumps([jia_t.id, yi_t.id, bing_t.id])
    legacy_hw = wm.HomeworkAssignment(
        data_domain="teaching",
        academic_year_id=ay_curr.id,
        class_ref_id=t6.id,
        subject="物理",
        homework_type="旧版校本作业",
        content=None,
        source="teacher",
        assigned_date=date(2025, 9, 15),
        batch_token="f1-legacy-hw-001",
        expected_members_json=expected_t6,
        status="active",
    )
    c1_hw = wm.HomeworkAssignment(
        data_domain="teaching",
        academic_year_id=ay_curr.id,
        class_ref_id=t6.id,
        subject="物理",
        homework_type=None,
        content="牛顿第二定律受力分析练习册第18页",
        source="teacher",
        assigned_date=date(2025, 11, 10),
        batch_token="f1-c1-hw-001",
        expected_members_json=expected_t6,
        status="active",
    )
    db.add_all([legacy_hw, c1_hw])
    db.flush()
    # 林甲缺交一次 C1 作业
    db.add(
        wm.HomeworkSubmission(
            assignment_id=c1_hw.id,
            person_id=jia_t.id,
            submission_status="missing",
        )
    )
    db.commit()

    return SimpleNamespace(
        ay_prev_id=ay_prev.id,
        ay_curr_id=ay_curr.id,
        term_curr_id=term_curr.id,
        h6_id=h6.id,
        h9_id=h9.id,
        t6_id=t6.id,
        t8_id=t8.id,
        t_empty_id=t_empty.id,
        t6_prev_id=t6_prev.id,
        jia_h_id=jia_h.id,
        yi_h_id=yi_h.id,
        bing_h_id=bing_h.id,
        outsider_h_id=outsider_h.id,
        jia_t_id=jia_t.id,
        yi_t_id=yi_t.id,
        bing_t_id=bing_t.id,
        collide_t8_id=collide_t8.id,
        prev_t_id=prev_t.id,
        ev1_id=ev1.id,
        ev2_id=ev2.id,
        ev3_id=ev3.id,
        ev_prev_id=ev_prev.id,
        legacy_hw_id=legacy_hw.id,
        c1_hw_id=c1_hw.id,
    )


def _import_and_confirm_paper(
    client,
    *,
    exam_key: str,
    tc_id: int,
    ay_id: int,
    paper_variant: str,
    rows: list[list[object]],
    kp_payloads: list[dict] | None = None,
) -> dict:
    """无模型路径：导入 .xlsx 小题分 → D3 手工确认 → 整卷确认。"""
    xlsx = _make_xlsx_bytes(["学号", "姓名", "第1题", "第2题"], rows)
    prev = client.post(
        "/api/v1/teaching/item-analysis/preview",
        data={
            "exam_key": exam_key,
            "teaching_class_id": str(tc_id),
            "academic_year_id": str(ay_id),
            "paper_variant": paper_variant,
        },
        files={
            "file": (
                f"{paper_variant}.xlsx",
                xlsx,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert prev.status_code == 200, prev.text
    token = prev.json()["token"]
    conf = client.post("/api/v1/teaching/item-analysis/confirm", json={"token": token})
    assert conf.status_code == 200, conf.text
    pv_id = conf.json()["paper_version_id"]

    # 读取 review，取得 item_id 与 base_revision
    rev = client.get(
        f"/api/v1/teaching/item-analysis/papers/{pv_id}/review",
        params={"academic_year_id": ay_id, "teaching_class_id": tc_id},
    )
    assert rev.status_code == 200, rev.text
    rev_data = rev.json()
    base_rev = rev_data["paper_version"]["revision_counter"]
    items = rev_data["items"]
    assert len(items) == 2

    defaults = kp_payloads or [
        {
            "max_points": 2,
            "max_points_source": "paper",
            "max_points_evidence": "p1:L1 每题2分",
            "paper_path": "第1题",
            "scoring_mode": "regular",
            "primary_kp": "牛顿运动定律",
            "reference_answer": "B",
        },
        {
            "max_points": 5,
            "max_points_source": "rubric",
            "max_points_evidence": "p2:L5 满分5分",
            "paper_path": "第2题",
            "scoring_mode": "regular",
            "primary_kp": "动能定理",
            "reference_answer": "F=ma",
        },
    ]
    confirm_items = []
    for it, meta in zip(items, defaults):
        confirm_items.append({"item_id": it["item_id"], **meta})

    c_items = client.post(
        f"/api/v1/teaching/item-analysis/papers/{pv_id}/items/confirm",
        json={
            "base_revision": base_rev,
            "request_id": f"f1-req-items-{pv_id}",
            "items": confirm_items,
        },
    )
    assert c_items.status_code == 200, c_items.text
    c_items_data = c_items.json()
    assert c_items_data["confirmed_count"] == 2, c_items_data

    # 确认整卷满分并整卷确认
    pmax_resp = client.post(
        f"/api/v1/teaching/item-analysis/papers/{pv_id}/paper-max/confirm",
        json={
            "base_revision": c_items_data["revision"],
            "paper_max": sum(m["max_points"] for m in defaults),
            "source": "paper",
            "evidence": "p1:header 卷首满分",
        },
    )
    assert pmax_resp.status_code == 200, pmax_resp.text
    cp_resp = client.post(
        f"/api/v1/teaching/item-analysis/papers/{pv_id}/confirm-paper",
        json={
            "base_revision": pmax_resp.json()["revision"],
            "request_id": f"f1-req-paper-{pv_id}",
        },
    )
    assert cp_resp.status_code == 200, cp_resp.text
    assert cp_resp.json()["success"] is True, cp_resp.json()
    return {
        "paper_version_id": pv_id,
        "item_ids": [it["item_id"] for it in items],
        "revision": cp_resp.json()["revision"],
    }


def _bind_mock_vision_model(db) -> wm.WsAiModelConnection:
    conn = wm.WsAiModelConnection(
        name="F1模拟视觉模型",
        provider="openai",
        base_url="https://vision.example.invalid/v1",
        api_key="sk-f1-synthetic-fake-key-0000",
        model="vision-f1-mock",
        max_tokens=4096,
        enabled=1,
    )
    db.add(conn)
    db.flush()
    conn.abilities_json = json.dumps(
        {
            "_fp": _config_fingerprint(conn),
            "text": {"status": "ok", "tested_at": "2026-12-26T00:00:00", "detail": "mock"},
            "image": {"status": "ok", "tested_at": "2026-12-26T00:00:00", "detail": "mock"},
            "structured": {"status": "ok", "tested_at": "2026-12-26T00:00:00", "detail": "mock"},
        },
        ensure_ascii=False,
    )
    db.merge(wm.WsAiPurposeBinding(purpose="paper_parse", connection_id=conn.id))
    db.commit()
    return conn


# ─────────────────────────────────────────────────────────────
# 测试 1：五面口径一致、权限隔离、缺考/零分/残留值、旧作业兼容
# ─────────────────────────────────────────────────────────────


def test_five_surface_consistency_and_isolation(client, isolated_module_schema):
    with SessionLocal() as db:
        s = _seed_dual_workbench(db)

    # 1) v1 REST API：同名异日两场月考均独立可查；event:<id> 精确区分
    ev1_key = f"event:{s.ev1_id}"
    ev2_key = f"event:{s.ev2_id}"
    ev3_key = f"event:{s.ev3_id}"

    r_exams_h = client.get(
        "/api/v1/homeroom/exams",
        params={"academic_year_id": s.ay_curr_id, "class_id": s.h6_id},
    )
    assert r_exams_h.status_code == 200, r_exams_h.text
    exams_h = r_exams_h.json().get("exams", [])
    event_ids = {e.get("event_id") for e in exams_h}
    assert {s.ev1_id, s.ev2_id, s.ev3_id}.issubset(event_ids), exams_h
    key_by_event = {e["event_id"]: e["key"] for e in exams_h if e.get("event_id")}
    ev1_key = key_by_event[s.ev1_id]
    ev2_key = key_by_event[s.ev2_id]
    ev3_key = key_by_event[s.ev3_id]
    assert len({ev1_key, ev2_key, ev3_key}) == 3  # 同名异日两场月考键必须不同

    # 期中学生明细：林甲=60、林乙=82、林丙缺考（score=None 且残留百分位/等级分均已屏蔽）
    r_stu_h = client.get(
        "/api/v1/homeroom/analysis/exams/期中/students",
        params={"academic_year_id": s.ay_curr_id, "class_id": s.h6_id},
    )
    assert r_stu_h.status_code == 200, r_stu_h.text
    rows_h = {row["person_id"]: row for row in r_stu_h.json()["students"]}
    assert set(rows_h.keys()) == {s.jia_h_id, s.yi_h_id, s.bing_h_id}
    assert s.outsider_h_id not in rows_h  # H9 不泄露
    assert rows_h[s.jia_h_id]["scores"]["物理"] == 60.0
    assert rows_h[s.bing_h_id]["scores"]["物理"] is None
    assert rows_h[s.bing_h_id]["percentiles"]["物理"] is None
    assert rows_h[s.bing_h_id]["grade_scores"]["物理"] is None
    assert rows_h[s.bing_h_id]["statuses"]["物理"] == "absent"

    # 月考2（通过 event:<id> 精确区分同名异日，严禁回退到其他考试）：林乙真实 0.0 分保留，不得变成 null/缺考
    r_stu_t2 = client.get(
        f"/api/v1/teaching/analysis/exams/event:{s.ev2_id}/students",
        params={"academic_year_id": s.ay_curr_id, "teaching_class_id": s.t6_id},
    )
    assert r_stu_t2.status_code == 200, r_stu_t2.text
    rows_t2 = {row["person_id"]: row for row in r_stu_t2.json()["students"]}
    assert set(rows_t2.keys()) == {s.jia_t_id, s.yi_t_id, s.bing_t_id}
    assert s.collide_t8_id not in rows_t2  # T8 同名碰撞不泄露
    assert rows_t2[s.yi_t_id]["score"] == 0.0
    assert rows_t2[s.yi_t_id].get("is_absent") in (False, None)

    # 期中（event:<ev3_id>）：林丙缺考保持 None（不得被残留值污染为有效分数）
    r_stu_t3 = client.get(
        f"/api/v1/teaching/analysis/exams/event:{s.ev3_id}/students",
        params={"academic_year_id": s.ay_curr_id, "teaching_class_id": s.t6_id},
    )
    assert r_stu_t3.status_code == 200, r_stu_t3.text
    rows_t3 = {row["person_id"]: row for row in r_stu_t3.json()["students"]}
    assert set(rows_t3.keys()) == {s.jia_t_id, s.yi_t_id, s.bing_t_id}
    assert rows_t3[s.yi_t_id]["score"] == 82.0
    assert rows_t3[s.bing_t_id]["score"] is None

    # 2) 空班与越界访问：返回诚实空态或确定性 404，不回退全年级
    r_empty = client.get(
        "/api/v1/teaching/analysis/exams/期中/students",
        params={"academic_year_id": s.ay_curr_id, "teaching_class_id": s.t_empty_id},
    )
    assert r_empty.status_code == 200, r_empty.text
    assert r_empty.json().get("students") == []

    r_out_cls = client.get(
        "/api/v1/homeroom/analysis/exams/月考/students",
        params={"academic_year_id": s.ay_curr_id, "class_id": s.h9_id},
    )
    assert r_out_cls.status_code == 404, r_out_cls.text

    # 3) 学生报告 & 诊断报告：不包含他班数据；教学域报告不包含私密谈话或语文/总分
    r_rep_h = client.get(
        f"/api/v1/homeroom/students/{s.jia_h_id}/report",
        params={"academic_year_id": s.ay_curr_id, "class_id": s.h6_id},
    )
    assert r_rep_h.status_code == 200, r_rep_h.text
    rep_h_dump = json.dumps(r_rep_h.json(), ensure_ascii=False)
    assert "班主任私密谈话内容" in rep_h_dump
    assert "林越" not in rep_h_dump

    r_rep_t = client.get(
        "/api/v1/teaching/diagnosis/report",
        params={"person_id": s.jia_t_id, "academic_year_id": s.ay_curr_id, "teaching_class_id": s.t6_id},
    )
    assert r_rep_t.status_code == 200, r_rep_t.text
    rep_t_dump = json.dumps(r_rep_t.json(), ensure_ascii=False)
    assert "班主任私密谈话内容" not in rep_t_dump
    assert "林越" not in rep_t_dump

    # 4) 应用内对话工具：同作用域查询一致且屏蔽越界/私密笔记
    with SessionLocal() as db:
        snap_h = resolve_scope_snapshot(
            db, 1, mode="homeroom", academic_year_id=s.ay_curr_id, class_id=s.h6_id
        )
        res_h_stu = execute_session_tool(db, snap_h, "search_students", {"query": "林"}, teacher_id=1)
        h_names = {row.get("name") or row.get("display_name") for row in res_h_stu.get("students", [])}
        assert "林越" not in h_names
        assert {"林甲", "林乙", "林丙"}.issubset(h_names)

        snap_t = resolve_scope_snapshot(
            db,
            1,
            mode="teaching",
            academic_year_id=s.ay_curr_id,
            teaching_class_id=s.t6_id,
            subject="物理",
        )
        res_t_notes = execute_session_tool(
            db, snap_t, "get_student_notes", {"person_id": s.jia_t_id}, teacher_id=1
        )
        assert "班主任私密谈话内容" not in json.dumps(res_t_notes, ensure_ascii=False)
        # get_exam_students 是班主任专属工具，教学域必须显式拒绝
        res_t_stu = execute_session_tool(
            db, snap_t, "get_exam_students", {"exam_name": ev2_key}, teacher_id=1
        )
        assert res_t_stu.get("error") == "tool_not_in_scope", res_t_stu
        # 改用教学域可用的 get_scores_table 查询同一场考试（月考2），核对 T6 完整集合、真实 0 分与排除 T8
        res_t_scores = execute_session_tool(
            db, snap_t, "get_scores_table", {"exam_name": f"event:{s.ev2_id}"}, teacher_id=1
        )
        assert "error" not in res_t_scores, res_t_scores
        t_score_rows = res_t_scores.get("rows") or []
        t_score_by_id = {r["person_id"]: r for r in t_score_rows}
        assert set(t_score_by_id.keys()) == {s.jia_t_id, s.yi_t_id, s.bing_t_id}, res_t_scores
        assert s.collide_t8_id not in t_score_by_id
        assert t_score_by_id[s.yi_t_id]["score"] == 0.0

    # 5) 只读 MCP（区分「数据域授权」与「按教学班筛选」）：严守单域与零写入
    from app.db.models import engine

    policy_t = DataAccessPolicy(
        db_path=str(engine.url.database),
        allowed_domains=("teaching",),
        exclude_notes=True,
    )
    # 5a) 域级查询（不限 class_id）：仅含 teaching 域物理记录，但包含 T8 碰撞学生（MCP 默认按域授权，不继承网页班级范围）
    mcp_t_scores = get_scores_dataset(policy_t, subjects=["物理"], limit=100)
    assert "error" not in mcp_t_scores, mcp_t_scores
    score_rows = mcp_t_scores.get("rows") or mcp_t_scores.get("scores") or []
    assert score_rows
    assert all(r["data_domain"] == "teaching" for r in score_rows)
    assert all(r.get("subject") == "物理" for r in score_rows)
    assert s.collide_t8_id in {r["person_id"] for r in score_rows}
    assert s.outsider_h_id not in {r["person_id"] for r in score_rows}

    # 5b) 显式限定教学班 class_id=T6：只返回 T6 集合并排除 T8
    mcp_t6_scores = get_scores_dataset(
        policy_t, subjects=["物理"], class_id=s.t6_id, limit=100
    )
    assert "error" not in mcp_t6_scores, mcp_t6_scores
    t6_rows = mcp_t6_scores.get("rows") or mcp_t6_scores.get("scores") or []
    t6_pids = {r["person_id"] for r in t6_rows}
    assert t6_pids == {s.jia_t_id, s.yi_t_id, s.bing_t_id}, t6_rows
    assert s.collide_t8_id not in t6_pids

    sql_res = execute_readonly_sql(policy_t, "SELECT * FROM score_fact")
    assert "error" in sql_res, sql_res
    notes_res = get_notes_and_interventions_dataset(policy_t)
    assert "error" in notes_res, notes_res

    # MCP 读取作业：旧版 homework_type 与新版 content 共存可查
    mcp_t_hw = get_homework_dataset(policy_t, limit=50)
    assert "error" not in mcp_t_hw, mcp_t_hw
    hw_contents = {r.get("content") or r.get("homework_type") for r in mcp_t_hw["assignments"]}
    assert "旧版校本作业" in hw_contents
    assert "牛顿第二定律受力分析练习册第18页" in hw_contents

    # 6) 作业列表 API 兼容旧 homework_type 批次与 C1 content 批次
    r_hw = client.get(
        "/api/v1/homework/assignments",
        params={"mode": "teaching", "academic_year_id": s.ay_curr_id, "teaching_class_id": s.t6_id},
    )
    assert r_hw.status_code == 200, r_hw.text
    hw_items = {it["assignment_id"]: it for it in r_hw.json()["items"]}
    assert hw_items[s.legacy_hw_id]["homework_type"] == "旧版校本作业"
    assert hw_items[s.c1_hw_id]["content"] == "牛顿第二定律受力分析练习册第18页"

    # 7) 成绩修订后重算验证（林甲期中物理 60 → 92，API 即时反映新值）
    with SessionLocal() as db:
        fact = (
            db.query(wm.ScoreFact)
            .filter_by(
                data_domain="homeroom",
                identity_id=s.jia_h_id,
                exam_event_id=s.ev3_id,
                subject="物理",
            )
            .one()
        )
        fact.score = 92.0
        db.commit()
    r_after = client.get(
        "/api/v1/homeroom/analysis/exams/期中/students",
        params={"academic_year_id": s.ay_curr_id, "class_id": s.h6_id},
    )
    assert r_after.status_code == 200
    after_jia = {row["person_id"]: row for row in r_after.json()["students"]}[s.jia_h_id]
    assert after_jia["scores"]["物理"] == 92.0


# ─────────────────────────────────────────────────────────────
# 测试 2：教师路径 1（选考试 → 目标线 → 关注 → 复查 → 反馈）
# ─────────────────────────────────────────────────────────────


def test_teacher_journey_1_comparison_attention_review_feedback(client, isolated_module_schema):
    with SessionLocal() as db:
        s = _seed_dual_workbench(db)

    # 1) 无目标线时多场比较与汇总仍正常可用
    r_goals_empty = client.get(
        "/api/v1/homeroom/diagnosis/goals",
        params={"academic_year_id": s.ay_curr_id, "class_id": s.h6_id},
    )
    assert r_goals_empty.status_code == 200, r_goals_empty.text
    assert r_goals_empty.json().get("lines", []) == []

    # 创建可选目标线后启用跨线分析
    r_goal_new = client.post(
        "/api/v1/homeroom/diagnosis/goals",
        params={"academic_year_id": s.ay_curr_id, "class_id": s.h6_id},
        json={
            "metric": "percent_rank",
            "line_value": 40.0,
            "band_width": 3.0,
            "source": "teacher",
            "source_note": "主三门前40%目标线",
            "enabled": True,
        },
    )
    assert r_goal_new.status_code == 200, r_goal_new.text
    goal_body = r_goal_new.json()
    line_id = goal_body.get("id") or (goal_body.get("line") or {}).get("id")
    assert line_id is not None, goal_body
    r_goals_after = client.get(
        "/api/v1/homeroom/diagnosis/goals",
        params={"academic_year_id": s.ay_curr_id, "class_id": s.h6_id},
    )
    assert r_goals_after.status_code == 200
    goal_lines = r_goals_after.json().get("lines", [])
    created_goal = next((ln for ln in goal_lines if ln.get("id") == line_id), None)
    assert created_goal is not None, goal_lines
    assert created_goal.get("line_value") == 40.0

    # 2) 关注队列 → 行动首页摘要计数一致
    r_act = client.get(
        "/api/v1/homeroom/diagnosis/action-summary",
        params={"academic_year_id": s.ay_curr_id, "class_id": s.h6_id},
    )
    assert r_act.status_code == 200, r_act.text
    act_follow_ups = r_act.json()["sections"]["follow_ups"]
    assert act_follow_ups["open_n"] == 1, act_follow_ups
    assert act_follow_ups["due_ready_n"] == 1, act_follow_ups
    r_q = client.get(
        "/api/v1/homeroom/diagnosis/attention-queue",
        params={"academic_year_id": s.ay_curr_id, "class_id": s.h6_id},
    )
    assert r_q.status_code == 200, r_q.text
    q_items = r_q.json().get("items")
    assert isinstance(q_items, list) and len(q_items) >= 1, r_q.json()
    jia_q = next((it for it in q_items if it.get("person_id") == s.jia_h_id), None)
    assert jia_q is not None and "due_ready" in jia_q.get("buckets", []), q_items

    # 3) 固定起点复查：保留已建档跟进（林甲月考2学籍名次 180 → 期中 320，ready）
    r_fu = client.get(
        "/api/v1/homeroom/diagnosis/research/follow-ups",
        params={"academic_year_id": s.ay_curr_id, "class_id": s.h6_id},
    )
    assert r_fu.status_code == 200, r_fu.text
    fu_rows = r_fu.json().get("records") or []
    jia_fu = next((row for row in fu_rows if row.get("person_id") == s.jia_h_id), None)
    assert jia_fu is not None, r_fu.json()
    jia_target = jia_fu["targets"][0]
    assert jia_target["baseline_value"]["unit"] == "rank", jia_target
    assert jia_target["baseline_value"]["value"] == 180, jia_target
    contrast = jia_fu["contrast"]
    assert contrast["status"] == "ready", contrast
    assert contrast["baseline"]["value"] == 180.0, contrast
    assert contrast["latest"]["value"] == 320.0, contrast

    # 4) 预警有效性评价：教师反馈与处置状态分开；重复提交追加版本
    alert_pair = next(
        (
            (it["person_id"], src)
            for it in q_items
            for src in it.get("sources", [])
            if src.get("alert_key")
        ),
        None,
    )
    assert alert_pair is not None, r_q.json()
    fb_pid, src = alert_pair
    fb_meta = src.get("alert_meta") or {
        "alert_kind": src.get("kind") or "score_decline",
        "fact_code": src.get("fact_code"),
        "record_id": src.get("record_id"),
        "exam_key": src.get("exam_key"),
        "exam_name": src.get("exam_name"),
        "rules_version": src.get("rules_version") or "facts-v1",
    }
    fb_payload = {
        "person_id": fb_pid,
        "alert_key": src["alert_key"],
        "feedback": "helpful",
        "comment": "确实存在知识漏洞",
        "alert_meta": fb_meta,
    }
    r_fb1 = client.post(
        "/api/v1/homeroom/diagnosis/alert-feedback",
        params={"academic_year_id": s.ay_curr_id, "class_id": s.h6_id},
        json=fb_payload,
    )
    assert r_fb1.status_code == 200, r_fb1.text
    assert r_fb1.json()["version_no"] == 1, r_fb1.json()
    assert r_fb1.json()["feedback"] == "helpful", r_fb1.json()
    r_fb2 = client.post(
        "/api/v1/homeroom/diagnosis/alert-feedback",
        params={"academic_year_id": s.ay_curr_id, "class_id": s.h6_id},
        json={**fb_payload, "feedback": "duplicate"},
    )
    assert r_fb2.status_code == 200, r_fb2.text
    assert r_fb2.json()["version_no"] == 2, r_fb2.json()
    assert r_fb2.json()["feedback"] == "duplicate", r_fb2.json()

    r_eff = client.get(
        "/api/v1/homeroom/diagnosis/research/alert-effectiveness",
        params={"academic_year_id": s.ay_curr_id, "class_id": s.h6_id, "exam_key": f"event:{s.ev3_id}"},
    )
    assert r_eff.status_code == 200, r_eff.text
    eff_body = r_eff.json()
    assert eff_body["totals"]["reviewed_n"] == 1, eff_body
    dup_rule = next((r for r in eff_body["rules"] if r.get("duplicate_n") == 1), None)
    assert dup_rule is not None, eff_body

    # 反馈绝不改变处置状态，且关注队列可见最新版本反馈
    r_q_after_fb = client.get(
        "/api/v1/homeroom/diagnosis/attention-queue",
        params={"academic_year_id": s.ay_curr_id, "class_id": s.h6_id},
    )
    assert r_q_after_fb.status_code == 200, r_q_after_fb.text
    jia_q_after = next((it for it in r_q_after_fb.json()["items"] if it.get("person_id") == fb_pid), None)
    assert jia_q_after is not None and "due_ready" in jia_q_after.get("buckets", []), jia_q_after
    fb_src_after = next(sc for sc in jia_q_after["sources"] if sc.get("alert_key") == src["alert_key"])
    assert fb_src_after["current_feedback"]["feedback"] == "duplicate", fb_src_after
    assert fb_src_after["current_feedback"]["version_no"] == 2, fb_src_after

    # 漏报抽查批次生成幂等
    r_sample1 = client.post(
        "/api/v1/homeroom/diagnosis/research/missed-alert-samples",
        params={"academic_year_id": s.ay_curr_id, "class_id": s.h6_id},
    )
    assert r_sample1.status_code == 200, r_sample1.text
    r_sample2 = client.post(
        "/api/v1/homeroom/diagnosis/research/missed-alert-samples",
        params={"academic_year_id": s.ay_curr_id, "class_id": s.h6_id},
    )
    assert r_sample2.status_code == 200, r_sample2.text
    batch_id = r_sample1.json().get("batch_id")
    assert isinstance(batch_id, str) and len(batch_id) > 0, r_sample1.json()
    assert r_sample2.json().get("batch_id") == batch_id, r_sample2.json()
    assert r_sample2.json().get("reused") is True, r_sample2.json()

    # 5) 教学域同样可走关注队列与反馈（不泄露班主任字段）
    r_qt = client.get(
        "/api/v1/teaching/diagnosis/attention-queue",
        params={"academic_year_id": s.ay_curr_id, "teaching_class_id": s.t6_id, "subject": "物理"},
    )
    assert r_qt.status_code == 200, r_qt.text
    assert "班主任私密谈话内容" not in json.dumps(r_qt.json(), ensure_ascii=False)


# ─────────────────────────────────────────────────────────────
# 测试 3：教师路径 2（无模型全流程：导入→确认→讲评→失分→订正→考点→作业关联）
# ─────────────────────────────────────────────────────────────


def test_teacher_journey_2_zero_ai_full_pipeline(client, isolated_module_schema):
    with SessionLocal() as db:
        s = _seed_dual_workbench(db)
        # 确保没有任何 AI 模型连接或用途绑定
        assert db.query(wm.WsAiModelConnection).count() == 0
        assert db.query(wm.WsAiPurposeBinding).count() == 0

    # 建立标准知识点目录（牛顿运动定律、动能定理、电磁感应[后续未考查]）
    kp_map = {}
    for code_name, title in [("newton", "牛顿运动定律"), ("kinetic", "动能定理"), ("em", "电磁感应")]:
        r_kp = client.post(
            "/api/v1/teaching/kp-tracking/catalog",
            params={"academic_year_id": s.ay_curr_id, "subject": "物理"},
            json={"canonical_name": title},
        )
        assert r_kp.status_code == 200, r_kp.text
        kp_body = r_kp.json()
        kp_map[code_name] = kp_body.get("id") or (kp_body.get("item") or {}).get("id") or (kp_body.get("kp") or {}).get("id")
        assert kp_map[code_name] is not None, kp_body

    # 考试1（月考1）：林甲全对(2+5)、林乙部分失分(0+2)、林丙第1题缺考空值+第2题 5
    p1 = _import_and_confirm_paper(
        client,
        exam_key=f"event:{s.ev1_id}",
        tc_id=s.t6_id,
        ay_id=s.ay_curr_id,
        paper_variant="A卷",
        rows=[
            ["2025T6-01", "林甲", 2, 5],
            ["2025T6-02", "林乙", 0, 2],
            ["2025T6-03", "林丙", None, 5],
        ],
    )
    pv1_id = p1["paper_version_id"]

    # 确认试卷 1 知识点关联
    links1 = client.get(
        f"/api/v1/teaching/kp-tracking/papers/{pv1_id}/links",
        params={"academic_year_id": s.ay_curr_id, "subject": "物理"},
    ).json()["items"]
    kp_confirm_1 = []
    for lk in links1:
        qlabel = lk.get("paper_path") or lk.get("question_path") or lk.get("source_label") or ""
        kp_id = kp_map["newton"] if "第1题" in qlabel else kp_map["kinetic"]
        kp_confirm_1.append({"scoring_item_id": lk["scoring_item_id"], "primary_kp_id": kp_id})
    r_lk1 = client.post(
        f"/api/v1/teaching/kp-tracking/papers/{pv1_id}/links/confirm",
        params={"academic_year_id": s.ay_curr_id, "subject": "物理"},
        json={"entries": kp_confirm_1},
    )
    assert r_lk1.status_code == 200, r_lk1.text

    # D6 本地讲评表 + CSV 导出（不依赖任何 AI）
    r_stats = client.get(
        f"/api/v1/teaching/item-analysis/papers/{pv1_id}/stats",
        params={"academic_year_id": s.ay_curr_id, "teaching_class_id": s.t6_id},
    )
    assert r_stats.status_code == 200, r_stats.text
    stats_body = r_stats.json()
    assert len(stats_body["units"]) == 2
    assert stats_body["units"][0]["max_points"] == 2

    r_csv = client.get(
        f"/api/v1/teaching/item-analysis/papers/{pv1_id}/export",
        params={"kind": "lecture", "academic_year_id": s.ay_curr_id, "teaching_class_id": s.t6_id},
    )
    assert r_csv.status_code == 200
    assert r_csv.text.startswith("\ufeff")
    for expected_token in (
        "第1题",
        "第2题",
        "牛顿运动定律",
        "动能定理",
        "50%",
        "80%",
        "得分单元格为空（未录），不按零分计入",
    ):
        assert expected_token in r_csv.text, f"CSV 缺少 {expected_token!r}: {r_csv.text[:400]}"
    csv_rows = list(csv.reader(io.StringIO(r_csv.text.lstrip("\ufeff"))))
    assert len(csv_rows) >= 5

    # E1 个人失分题清单：林乙失 2 题（共失 5 分）；林甲全对无失分
    r_yi_detail = client.get(
        f"/api/v1/teaching/item-analysis/papers/{pv1_id}/students/{s.yi_t_id}",
        params={"academic_year_id": s.ay_curr_id, "teaching_class_id": s.t6_id},
    )
    assert r_yi_detail.status_code == 200, r_yi_detail.text
    yi_detail = r_yi_detail.json()
    assert len(yi_detail["loss_items"]) == 2
    assert yi_detail["summary"]["loss_sum"] == 5.0

    r_jia_detail = client.get(
        f"/api/v1/teaching/item-analysis/papers/{pv1_id}/students/{s.jia_t_id}",
        params={"academic_year_id": s.ay_curr_id, "teaching_class_id": s.t6_id},
    )
    assert r_jia_detail.status_code == 200
    assert r_jia_detail.json()["loss_items"] == []

    # E2 布置个人订正批次：只应交林乙（林甲全对排除、林丙第1题缺考但第2题满分）
    r_corr_prev = client.post(
        "/api/v1/homework/correction/preview",
        json={
            "teaching_class_id": s.t6_id,
            "academic_year_id": s.ay_curr_id,
            "subject": "物理",
            "paper_version_id": pv1_id,
            "assigned_date": "2025-09-22",
            "mode": "personal_loss",
            "content": "月考1个人错题订正",
        },
    )
    assert r_corr_prev.status_code == 200, r_corr_prev.text
    corr_prev = r_corr_prev.json()
    expected_m = corr_prev.get("students") or []
    assert len(expected_m) == 1
    assert (expected_m[0].get("identity_id") or expected_m[0].get("person_id")) == s.yi_t_id

    r_corr_conf = client.post(
        "/api/v1/homework/correction/confirm",
        json={"token": corr_prev["token"]},
    )
    assert r_corr_conf.status_code == 200, r_corr_conf.text
    corr_aid = r_corr_conf.json()["assignment_id"]
    # 重复确认同一 token 幂等返回同一批次
    r_corr_conf2 = client.post(
        "/api/v1/homework/correction/confirm",
        json={"token": corr_prev["token"]},
    )
    assert r_corr_conf2.status_code == 200
    assert r_corr_conf2.json()["assignment_id"] == corr_aid

    # 逐题改对状态与提交状态分离
    r_sheet = client.get(
        f"/api/v1/homework/assignments/{corr_aid}/students/{s.yi_t_id}/correction-items",
        params={"mode": "teaching", "academic_year_id": s.ay_curr_id, "teaching_class_id": s.t6_id},
    )
    assert r_sheet.status_code == 200, r_sheet.text
    sheet_data = r_sheet.json()
    assert len(sheet_data["items"]) == 2
    first_unit_id = sheet_data["items"][0]["unit_id"]
    r_patch_corr = client.patch(
        f"/api/v1/homework/assignments/{corr_aid}/students/{s.yi_t_id}/correction-items",
        params={"mode": "teaching", "academic_year_id": s.ay_curr_id, "teaching_class_id": s.t6_id},
        json={
            "revision": sheet_data["assignment_revision"],
            "items": [
                {
                    "unit_id": first_unit_id,
                    "correction_status": "corrected",
                    "correction_note": "已复述",
                }
            ],
        },
    )
    assert r_patch_corr.status_code == 200, r_patch_corr.text

    def _sheet_tuple(sheet: dict) -> tuple:
        return (
            sheet["snapshot_version"],
            sheet["submission_status"],
            [
                (
                    it["unit_id"],
                    it["correction_status"],
                    it["correction_note"],
                    it["score_snapshot"],
                    it["max_points_snapshot"],
                    it["loss_snapshot"],
                    it["is_active"],
                )
                for it in sheet["items"]
            ],
        )

    r_sheet_before_regrade = client.get(
        f"/api/v1/homework/assignments/{corr_aid}/students/{s.yi_t_id}/correction-items",
        params={"mode": "teaching", "academic_year_id": s.ay_curr_id, "teaching_class_id": s.t6_id},
    )
    assert r_sheet_before_regrade.status_code == 200, r_sheet_before_regrade.text
    sheet_before_regrade = r_sheet_before_regrade.json()
    assert sheet_before_regrade["submission_status"] == sheet_data["submission_status"]
    assert sheet_before_regrade["items"][0]["correction_status"] == "corrected"
    assert sheet_before_regrade["items"][0]["correction_note"] == "已复述"
    assert sheet_before_regrade["items"][1]["correction_status"] == "pending"
    frozen_before_regrade = _sheet_tuple(sheet_before_regrade)

    # 验证原成绩未被订正修改
    with SessionLocal() as db:
        si = (
            db.query(wm.WsPaperScoringItem)
            .filter_by(paper_version_id=pv1_id, item_id=p1["item_ids"][0])
            .one()
        )
        orig_score = (
            db.query(wm.WsPaperItemScore)
            .filter_by(paper_version_id=pv1_id, identity_id=s.yi_t_id, scoring_item_id=si.id)
            .one()
        )
        assert orig_score.score == 0.0

    # D7 跨考次知识点矩阵：仅 1 场考查了牛顿/动能，电磁感应为未考查（绝不记 0 分）
    r_kp_mat = client.get(
        "/api/v1/teaching/kp-tracking/matrix/class",
        params={"academic_year_id": s.ay_curr_id, "teaching_class_id": s.t6_id, "subject": "物理"},
    )
    assert r_kp_mat.status_code == 200, r_kp_mat.text
    kp_rows = {row["kp_id"]: row for row in r_kp_mat.json()["rows"]}
    em_row = kp_rows[kp_map["em"]]
    assert em_row["tested_exam_count"] == 0
    assert em_row["latest_tested"] is None
    em_pv1_cell = next(c for c in em_row["cells"] if c.get("col_key") == f"pv:{pv1_id}")
    assert em_pv1_cell["tested"] is False
    assert em_pv1_cell["status"] == "not_tested"
    assert em_pv1_cell["actual_score"] is None
    assert em_pv1_cell["score_rate"] is None
    newton_row = kp_rows[kp_map["newton"]]
    assert newton_row["tested_exam_count"] == 1
    assert newton_row["latest_tested"]["score_rate"] == 0.5

    # E3 考后按需人工关联考前作业与知识点（无 AI 可用；legacy_hw 布置于 2025-09-15，位于月考1 2025-09-20 考前窗口内）
    r_hw_link = client.post(
        f"/api/v1/teaching/homework-links/papers/{pv1_id}/manual",
        params={"academic_year_id": s.ay_curr_id, "teaching_class_id": s.t6_id, "subject": "物理"},
        json={"assignment_id": s.legacy_hw_id, "kp_ids": [kp_map["newton"]], "reason": "覆盖牛顿第二定律"},
    )
    assert r_hw_link.status_code == 200, r_hw_link.text
    r_hw_ws = client.get(
        f"/api/v1/teaching/homework-links/papers/{pv1_id}",
        params={
            "academic_year_id": s.ay_curr_id,
            "teaching_class_id": s.t6_id,
            "subject": "物理",
            "window_mode": "semester",
        },
    )
    assert r_hw_ws.status_code == 200, r_hw_ws.text
    ws_body = r_hw_ws.json()
    all_batches = list(ws_body.get("candidate_batches") or []) + list(
        ws_body.get("unknown_due_batches") or []
    )
    ws_links = [lk for b in all_batches for lk in b.get("links", [])]
    assert any(
        lk.get("kp_id") == kp_map["newton"] and lk.get("confirm_state") == "confirmed"
        for lk in ws_links
    ), ws_body

    # 重复提交幂等/陈旧 revision 保护（base_revision=1 已落后于当前修订号 → 409）
    r_stale = client.post(
        f"/api/v1/teaching/item-analysis/papers/{pv1_id}/items/confirm",
        json={
            "base_revision": 1,
            "request_id": "f1-stale-req",
            "items": [
                {
                    "item_id": p1["item_ids"][0],
                    "max_points": 2,
                    "max_points_source": "paper",
                    "max_points_evidence": "p1:L1 每题2分",
                }
            ],
        },
    )
    assert r_stale.status_code == 409, r_stale.text

    # 重新核分（林乙第1题 0 → 2）后，correction-sync/preview 报告差异且不静默覆盖提交状态
    with SessionLocal() as db:
        si1 = (
            db.query(wm.WsPaperScoringItem)
            .filter_by(paper_version_id=pv1_id, item_id=p1["item_ids"][0])
            .one()
        )
        sc = (
            db.query(wm.WsPaperItemScore)
            .filter_by(paper_version_id=pv1_id, identity_id=s.yi_t_id, scoring_item_id=si1.id)
            .one()
        )
        sc.score = 2.0
        sc.score_status = "scored"
        db.commit()
    r_sync_prev = client.post(
        f"/api/v1/homework/assignments/{corr_aid}/correction-sync/preview",
        params={"mode": "teaching", "academic_year_id": s.ay_curr_id, "teaching_class_id": s.t6_id},
        json={},
    )
    assert r_sync_prev.status_code == 200, r_sync_prev.text
    sync_body = r_sync_prev.json()
    assert sync_body["has_changes"] is True, sync_body
    assert sync_body["assignment_id"] == corr_aid, sync_body
    assert isinstance(sync_body.get("token"), str) and len(sync_body["token"]) > 0, sync_body
    yi_diff = next(
        (d for d in sync_body.get("student_diffs", []) if d.get("person_id") == s.yi_t_id),
        None,
    )
    assert yi_diff is not None, sync_body
    assert yi_diff["current_submission_status"] == sheet_before_regrade["submission_status"], yi_diff
    removed_units = {it["unit_id"]: it for it in yi_diff.get("removed_items", [])}
    assert first_unit_id in removed_units, yi_diff
    assert removed_units[first_unit_id]["score_snapshot"] == 0.0, removed_units
    assert removed_units[first_unit_id]["correction_status"] == "corrected", removed_units
    # 确认前，原冻结题单（每题明细、改对状态、备注、快照版本）与提交状态完全不变
    r_sheet_after = client.get(
        f"/api/v1/homework/assignments/{corr_aid}/students/{s.yi_t_id}/correction-items",
        params={"mode": "teaching", "academic_year_id": s.ay_curr_id, "teaching_class_id": s.t6_id},
    )
    assert r_sheet_after.status_code == 200
    assert _sheet_tuple(r_sheet_after.json()) == frozen_before_regrade


# ─────────────────────────────────────────────────────────────
# 测试 4：双 AI 通道（D4 外部 AI / D5 系统内解析）同候选输出完全一致
# ─────────────────────────────────────────────────────────────


def test_dual_ai_channels_produce_identical_official_outputs(
    client, isolated_module_schema, monkeypatch
):
    with SessionLocal() as db:
        s = _seed_dual_workbench(db)
        _bind_mock_vision_model(db)

    # 两份平行卷导入完全相同的合成小题分
    rows = [
        ["2025T6-01", "林甲", 2, 5],
        ["2025T6-02", "林乙", 0, 3],
    ]

    def _import_only(variant: str) -> tuple[int, int, list[dict]]:
        xlsx = _make_xlsx_bytes(["学号", "姓名", "第1题", "第2题"], rows)
        prev = client.post(
            "/api/v1/teaching/item-analysis/preview",
            data={
                "exam_key": f"event:{s.ev1_id}",
                "teaching_class_id": str(s.t6_id),
                "academic_year_id": str(s.ay_curr_id),
                "paper_variant": variant,
            },
            files={"file": (f"{variant}.xlsx", xlsx, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
        assert prev.status_code == 200, prev.text
        conf = client.post("/api/v1/teaching/item-analysis/confirm", json={"token": prev.json()["token"]})
        assert conf.status_code == 200, conf.text
        pv_id = conf.json()["paper_version_id"]
        rev = client.get(
            f"/api/v1/teaching/item-analysis/papers/{pv_id}/review",
            params={"academic_year_id": s.ay_curr_id, "teaching_class_id": s.t6_id},
        ).json()
        return pv_id, rev["paper_version"]["revision_counter"], rev["items"]

    pv_ext_id, rev_ext, items_ext = _import_only("EXT卷")
    pv_inapp_id, rev_inapp, items_inapp = _import_only("INAPP卷")

    cols_ext = [{"item_id": it["item_id"], "source_label": it["source_label"]} for it in items_ext]
    cols_inapp = [{"item_id": it["item_id"], "source_label": it["source_label"]} for it in items_inapp]

    # 通道 A：D4 外部 AI（prompt → 注入候选 JSON → preview）
    r_d4_prompt = client.post(
        "/api/v1/teaching/paper-channel/prompt",
        json={
            "exam_name": "月考",
            "subject": "物理",
            "paper_label": "EXT卷",
            "academic_year_id": s.ay_curr_id,
            "columns": cols_ext,
        },
    )
    assert r_d4_prompt.status_code == 200, r_d4_prompt.text
    task_ext = r_d4_prompt.json()["task"]
    cand_ext = _build_v1_candidate(task_ext)

    # 截断/损坏 JSON 错误恢复测试
    r_bad = client.post(
        "/api/v1/teaching/paper-channel/preview",
        json={"task": task_ext, "response_text": "{truncated json"},
    )
    assert r_bad.status_code == 200
    assert r_bad.json()["ok"] is False
    assert any(iss["code"] == "invalid_json" for iss in r_bad.json()["issues"])

    r_d4_prev = client.post(
        "/api/v1/teaching/paper-channel/preview",
        json={"task": task_ext, "response_text": json.dumps(cand_ext, ensure_ascii=False)},
    )
    assert r_d4_prev.status_code == 200, r_d4_prev.text
    d4_out = r_d4_prev.json()
    assert d4_out["ok"] is True
    # 严禁自动确认
    assert all(it["status"] in ("candidate", "review") for it in d4_out["payload"]["items"])

    # 通道 B：D5 系统内解析（替身视觉 provider 返回完全相同的 v1 候选 JSON）
    r_d5_sess = client.post(
        "/api/v1/teaching/paper-parse/sessions",
        json={
            "paper_version_id": pv_inapp_id,
            "academic_year_id": s.ay_curr_id,
            "paper_label": "INAPP卷",
            "columns": cols_inapp,
        },
    )
    assert r_d5_sess.status_code == 200, r_d5_sess.text
    sess_id = r_d5_sess.json()["session_id"]
    try:
        r_up = client.post(
            f"/api/v1/teaching/paper-parse/sessions/{sess_id}/materials",
            data={"role": "paper", "academic_year_id": str(s.ay_curr_id)},
            files={"files": ("page1.png", _make_png_bytes(), "image/png")},
        )
        assert r_up.status_code == 200, r_up.text
        r_prep = client.post(
            f"/api/v1/teaching/paper-parse/sessions/{sess_id}/prepare",
            json={"academic_year_id": s.ay_curr_id},
        )
        assert r_prep.status_code == 200, r_prep.text
        manifest = r_prep.json()

        def _fake_vision_invoke(config, system_prompt, user_parts, **kwargs):
            # 注入与 D4 完全相同的候选结构（仅替换当前会话 task_id）
            sess_snap = r_d5_sess.json()["task"]
            return json.dumps(_build_v1_candidate(sess_snap), ensure_ascii=False), "synthetic_mock"

        monkeypatch.setattr(vs, "_invoke_vision_provider", _fake_vision_invoke)
        r_run = client.post(
            f"/api/v1/teaching/paper-parse/sessions/{sess_id}/run",
            json={
                "academic_year_id": s.ay_curr_id,
                "confirm_token": manifest["confirm_token"],
                "confirmed": True,
                "acknowledge_deid_warnings": True,
            },
        )
        assert r_run.status_code == 200, r_run.text
        # 轮询等待后台线程完成
        import time

        d5_final = r_run.json()
        for _ in range(100):
            if (d5_final.get("run") or {}).get("status") not in ("running", "queued"):
                break
            time.sleep(0.05)
            d5_final = client.get(
                f"/api/v1/teaching/paper-parse/sessions/{sess_id}",
                params={"academic_year_id": s.ay_curr_id},
            ).json()
        assert (d5_final.get("run") or {}).get("status") == "succeeded", d5_final
        lvr = d5_final.get("last_valid_result") or {}
        d5_preview = lvr.get("payload") or lvr.get("preview") or lvr
        assert all(it["status"] in ("candidate", "review") for it in d5_preview["items"])

        # 确认两份平行卷并逐值比较正式输出（D3 / D6 / E1）
        def _confirm_from_preview(pv_id: int, base_rev: int, preview_payload: dict) -> None:
            c_items = [
                {
                    "item_id": it["item_id"],
                    "max_points": float(it["max_points"]),
                    "max_points_source": it["points_source"],
                    "max_points_evidence": f"{it['points_ref']} {it['points_evidence']}",
                    "paper_path": it["question_path"],
                    "scoring_mode": it["scoring_mode"],
                    "reference_answer": it["reference_answer"],
                    "primary_kp": it["primary_topic"],
                }
                for it in preview_payload["items"]
            ]
            r1 = client.post(
                f"/api/v1/teaching/item-analysis/papers/{pv_id}/items/confirm",
                json={"base_revision": base_rev, "request_id": f"parity-{pv_id}", "items": c_items},
            )
            assert r1.status_code == 200, r1.text
            r2 = client.post(
                f"/api/v1/teaching/item-analysis/papers/{pv_id}/paper-max/confirm",
                json={
                    "base_revision": r1.json()["revision"],
                    "paper_max": 7,
                    "source": "paper",
                    "evidence": "p1:header 卷首满分7分",
                },
            )
            assert r2.status_code == 200, r2.text
            r3 = client.post(
                f"/api/v1/teaching/item-analysis/papers/{pv_id}/confirm-paper",
                json={"base_revision": r2.json()["revision"], "request_id": f"parity-paper-{pv_id}"},
            )
            assert r3.status_code == 200, r3.text

        _confirm_from_preview(pv_ext_id, rev_ext, d4_out["payload"])
        _confirm_from_preview(pv_inapp_id, rev_inapp, d5_preview)

        stats_ext = client.get(
            f"/api/v1/teaching/item-analysis/papers/{pv_ext_id}/stats",
            params={"academic_year_id": s.ay_curr_id, "teaching_class_id": s.t6_id},
        ).json()
        stats_inapp = client.get(
            f"/api/v1/teaching/item-analysis/papers/{pv_inapp_id}/stats",
            params={"academic_year_id": s.ay_curr_id, "teaching_class_id": s.t6_id},
        ).json()

        def _strip_meta(rows_list: list[dict]) -> list[dict]:
            drop = {"unit_id", "item_id", "paper_version_id", "scoring_item_id"}
            return [{k: v for k, v in r.items() if k not in drop} for r in rows_list]

        assert _strip_meta(stats_ext["units"]) == _strip_meta(stats_inapp["units"])

        loss_ext = client.get(
            f"/api/v1/teaching/item-analysis/papers/{pv_ext_id}/students/{s.yi_t_id}",
            params={"academic_year_id": s.ay_curr_id, "teaching_class_id": s.t6_id},
        ).json()
        loss_inapp = client.get(
            f"/api/v1/teaching/item-analysis/papers/{pv_inapp_id}/students/{s.yi_t_id}",
            params={"academic_year_id": s.ay_curr_id, "teaching_class_id": s.t6_id},
        ).json()
        assert loss_ext["summary"] == loss_inapp["summary"]
        assert _strip_meta(loss_ext["loss_items"]) == _strip_meta(loss_inapp["loss_items"])
    finally:
        client.delete(
            f"/api/v1/teaching/paper-parse/sessions/{sess_id}",
            params={"academic_year_id": s.ay_curr_id},
        )


# ─────────────────────────────────────────────────────────────
# 测试 5：跨模块观察锁定（不修改他模块代码，精确记录现状供 PR 单独说明）
# ─────────────────────────────────────────────────────────────


def test_cross_module_observation_d3_non_latest_year_write(client, isolated_module_schema):
    """确认 PR #47 观察项：D3 写端点未接受 academic_year_id，在多学年库中修订历史学年试卷返回 404。"""
    with SessionLocal() as db:
        s = _seed_dual_workbench(db)

    xlsx = _make_xlsx_bytes(["学号", "姓名", "第1题"], [["2024T6-01", "旧届甲", 2]])
    prev = client.post(
        "/api/v1/teaching/item-analysis/preview",
        data={
            "exam_key": f"event:{s.ev_prev_id}",
            "teaching_class_id": str(s.t6_prev_id),
            "academic_year_id": str(s.ay_prev_id),
            "paper_variant": "旧学年卷",
        },
        files={"file": ("old.xlsx", xlsx, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert prev.status_code == 200, prev.text
    conf = client.post("/api/v1/teaching/item-analysis/confirm", json={"token": prev.json()["token"]})
    assert conf.status_code == 200, conf.text
    pv_old_id = conf.json()["paper_version_id"]

    rev = client.get(
        f"/api/v1/teaching/item-analysis/papers/{pv_old_id}/review",
        params={"academic_year_id": s.ay_prev_id, "teaching_class_id": s.t6_prev_id},
    )
    assert rev.status_code == 200, rev.text
    item_id = rev.json()["items"][0]["item_id"]
    base_rev = rev.json()["paper_version"]["revision_counter"]

    # 当前 D3 confirm 端点硬编码 _teaching_ctx(db, None, None)，命中最新学年 2025-2026 导致 404
    r_confirm_old = client.post(
        f"/api/v1/teaching/item-analysis/papers/{pv_old_id}/items/confirm",
        json={
            "base_revision": base_rev,
            "request_id": "f1-old-year-obs",
            "items": [
                {
                    "item_id": item_id,
                    "max_points": 2,
                    "max_points_source": "paper",
                    "max_points_evidence": "p1:L1 2分",
                }
            ],
        },
    )
    assert r_confirm_old.status_code == 404, f"若 #19 已修复请更新验收报告: {r_confirm_old.text}"
