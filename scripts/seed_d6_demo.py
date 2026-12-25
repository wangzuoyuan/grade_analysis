"""Synthetic demo seeder for D6 (#22) local item-score stats UI screenshots.

仅写入 EXAM_TRACKER_DIR 指定的独立临时数据库，绝不使用真实学生信息。
"""

from __future__ import annotations

import os
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

if not os.environ.get("EXAM_TRACKER_DIR"):
    raise SystemExit("请先设置独立的 EXAM_TRACKER_DIR 临时目录后再运行本脚本")

from app.db.models import SessionLocal  # noqa: E402
from app.db.schema import ensure_app_schema  # noqa: E402
from app.db.workspace_models import (  # noqa: E402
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


def main() -> None:
    ensure_app_schema()
    db = SessionLocal()
    try:
        ay = AcademicYear(
            name="2026-2027",
            start_date=date(2026, 9, 1),
            end_date=date(2027, 7, 1),
        )
        db.add(ay)
        db.flush()

        ev = WorkspaceExamEvent(
            academic_year_id=ay.id,
            grade=2,
            exam_name="高二上期中物理（合成演示）",
        )
        db.add(ev)
        db.flush()

        c1 = TeachingClass(academic_year_id=ay.id, subject="物理", grade=2, label="高二物理1班")
        c2 = TeachingClass(academic_year_id=ay.id, subject="物理", grade=2, label="高二物理2班")
        db.add_all([c1, c2])
        db.flush()

        exam_dt = date(2026, 11, 20)

        def make_roster(cls: TeachingClass, prefix: str, count: int):
            out = []
            for i in range(1, count + 1):
                ident = WsStudentIdentity(data_domain="teaching", display_name=f"合成{prefix}{i:02d}")
                db.add(ident)
                db.flush()
                sid = f"{cls.id:02d}{i:03d}"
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
                        subject="物理",
                        exam_event_id=ev.id,
                        exam_name=ev.exam_name,
                        exam_date=exam_dt,
                        class_ref_id=cls.id,
                        identity_id=ident.id,
                        score=float(52 + (i * 4) % 38),
                    )
                )
                out.append((ident.id, sid, ident.display_name))
            return out

        r1 = make_roster(c1, "甲", 10)
        r2 = make_roster(c2, "乙", 8)

        pv = WsPaperVersion(
            academic_year_id=ay.id,
            exam_event_id=ev.id,
            exam_name=ev.exam_name,
            exam_date=exam_dt,
            subject="物理",
            paper_variant="A卷",
            version_no=1,
            status="confirmed",
            paper_max=22.0,
            paper_max_source="rubric",
            paper_max_evidence="评分细则第1页",
            revision_counter=2,
            stats_stale=0,
            source_label="合成物理期中小题分.xlsx",
        )
        db.add(pv)
        db.flush()

        specs = [
            dict(item_id="item_001", source_label="第1题", question_no="1", paper_path="p1/Q1", question_type="选择", max_points=4.0, max_points_source="paper", max_points_evidence="第1页卷面", reference_answer="A", primary_kp="牛顿第二定律", review_status="confirmed", confirm_seq=1, has_answer_col=1),
            dict(item_id="item_002", source_label="第6题", question_no="6", paper_path="p2/Q6", question_type="选择", max_points=4.0, max_points_source="paper", max_points_evidence="第2页卷面", reference_answer="C", primary_kp="动能定理", review_status="confirmed", confirm_seq=1, has_answer_col=1),
            dict(item_id="item_003", source_label="16(1)", question_no="16", sub_no="1", group_key="g16", group_label="第16题", paper_path="p3/Q16", question_type="计算", max_points=None, max_points_source="unknown", primary_kp="动量守恒", review_status="confirmed", confirm_seq=1),
            dict(item_id="item_004", source_label="16(2)", question_no="16", sub_no="2", group_key="g16", group_label="第16题", paper_path="p3/Q16", question_type="计算", max_points=None, max_points_source="unknown", primary_kp="动量守恒", review_status="confirmed", confirm_seq=1),
            dict(item_id="item_005", source_label="第18题(选做)", question_no="18", paper_path="p4/Q18", question_type="实验", scoring_mode="optional", is_optional=1, max_points=6.0, max_points_source="rubric", max_points_evidence="评分细则第4页", primary_kp="机械能守恒", review_status="confirmed", confirm_seq=1),
            dict(item_id="item_006", source_label="附加题(加分)", question_no="19", paper_path="p4/Q19", question_type="计算", scoring_mode="bonus", max_points=5.0, max_points_source="teacher", max_points_evidence="教研统一说明", primary_kp="圆周运动", review_status="confirmed", confirm_seq=1),
            dict(item_id="item_007", source_label="实验步骤(待定)", question_no="15", paper_path="p3/Q15", question_type="实验", max_points=None, max_points_source="unknown", primary_kp="牛顿第二定律", review_status="draft", confirm_seq=0),
        ]
        imap = {}
        for seq, sp in enumerate(specs, start=1):
            it = WsPaperScoringItem(
                paper_version_id=pv.id,
                col_key=f"c{seq}",
                source_col_index=seq,
                sort_order=seq,
                **sp,
            )
            db.add(it)
            db.flush()
            imap[sp["item_id"]] = it

        db.add(
            WsPaperItemGroup(
                paper_version_id=pv.id,
                group_key="g16",
                group_label="第16题（整题）",
                max_points=8.0,
                max_points_source="rubric",
                max_points_evidence="第3页评分细则仅给整题满分8分",
                member_item_ids=["item_003", "item_004"],
                confirm_seq=1,
            )
        )

        def seed_import(cls: TeachingClass, roster, fname: str, digest: str, offset: int):
            ci = WsPaperClassImport(
                paper_version_id=pv.id,
                academic_year_id=ay.id,
                exam_event_id=ev.id,
                teaching_class_id=cls.id,
                filename=fname,
                file_format="xlsx",
                content_digest=digest,
                status="confirmed",
            )
            db.add(ci)
            db.flush()
            for idx, (pid, sid, name) in enumerate(roster):
                if idx == len(roster) - 1 and offset == 0:
                    # 模拟未录入
                    continue
                is_absent = idx == len(roster) - 2 and offset == 0
                is_held = idx == len(roster) - 1 and offset == 1
                resp = WsPaperStudentResponse(
                    class_import_id=ci.id,
                    paper_version_id=pv.id,
                    teaching_class_id=cls.id,
                    identity_id=pid,
                    row_index=idx + 2,
                    student_id_text=sid,
                    student_name=name,
                    match_status="absent" if is_absent else "matched",
                    row_status="held" if is_held else "committed",
                    check_notes=["总分与计分列之和不一致"] if is_held else None,
                )
                db.add(resp)
                db.flush()

                def add_sc(iid: str, score, status: str, ans=None, raw=None):
                    db.add(
                        WsPaperItemScore(
                            response_id=resp.id,
                            paper_version_id=pv.id,
                            scoring_item_id=imap[iid].id,
                            identity_id=pid,
                            score=score,
                            score_status=status,
                            raw_answer=ans,
                            raw_score_text=raw,
                        )
                    )

                if is_absent:
                    for iid in imap:
                        add_sc(iid, None, "absent", None, "缺考")
                    continue

                q1_sc = 0.0 if (idx + offset) % 5 == 0 else 4.0
                q1_ans = "A" if q1_sc == 4.0 else ("B" if idx % 2 == 0 else "D")
                add_sc("item_001", q1_sc, "zero" if q1_sc == 0 else "scored", q1_ans, str(int(q1_sc)))

                q6_sc = 0.0 if (idx + offset) % 3 == 0 else (2.0 if idx % 2 == 0 else 4.0)
                q6_ans = "C" if q6_sc == 4.0 else ("B" if q6_sc == 0 else "AC")
                add_sc("item_002", q6_sc, "zero" if q6_sc == 0 else "scored", q6_ans, str(int(q6_sc)))

                if idx == 3 and offset == 0:
                    # 缺第 16(2) 子项实得分：整组必须排除且绝不当 0 补齐
                    add_sc("item_003", 3.0, "scored", None, "3")
                    add_sc("item_004", None, "blank", None, None)
                else:
                    s1 = float((idx + offset) % 4)
                    s2 = float(min(5, (idx + offset + 2) % 6))
                    add_sc("item_003", s1, "zero" if s1 == 0 else "scored", None, str(int(s1)))
                    add_sc("item_004", s2, "zero" if s2 == 0 else "scored", None, str(int(s2)))

                if (idx + offset) % 2 == 0:
                    opt_s = float(min(6, 2 + (idx % 5)))
                    add_sc("item_005", opt_s, "scored", None, str(int(opt_s)))
                else:
                    add_sc("item_005", None, "optional_unselected", None, None)

                b_s = float((idx + offset) % 6)
                add_sc("item_006", b_s, "zero" if b_s == 0 else "scored", None, str(int(b_s)))
                add_sc("item_007", float(1 + (idx % 3)), "scored", None, str(1 + (idx % 3)))

        seed_import(c1, r1, "高二物理1班小题分.xlsx", "demo-c1", 0)
        seed_import(c2, r2, "高二物理2班小题分.xlsx", "demo-c2", 1)
        db.commit()
        print(f"Seeded D6 demo: ay={ay.id}, ev={ev.id}, pv={pv.id}, classes=[{c1.id}, {c2.id}]")
    finally:
        db.close()


if __name__ == "__main__":
    main()
