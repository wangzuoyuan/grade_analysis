"""外部 AI 通道（D4 / #20）合成数据预览。必须显式提供全新数据目录。

先设置 EXAM_TRACKER_DIR 与 EXAM_TRACKER_BACKUP_DIR；不读取或复制生产数据。
数据全部虚构（合成学校 / 合成学生 / 合成卷）。脚本依次演示：
1. 正常表头生成本场提示词（脱敏通过，含考点目录）；
2. 异常表头（姓名 / 学号 / 纯数字 / 备注关键字）触发脱敏告警；
3. 合成解析结果回填校验通过（总分核对一致，输出预览载荷）；
4. 错卷（任务号不符）与截断 JSON 被拒绝。
同时在 files 目录写出可直接在界面上传的「合成解析结果.json」。
"""

import argparse
import json
import os
import sys
from datetime import date
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--files-dir", required=True)
    args = parser.parse_args()
    data = Path(args.data_dir).resolve()
    files = Path(args.files_dir).resolve()
    if data.exists():
        raise SystemExit("数据目录必须是新目录，拒绝覆盖")
    data.mkdir(parents=True, mode=0o700)
    files.mkdir(parents=True, exist_ok=True)
    os.environ["EXAM_TRACKER_DIR"] = str(data)
    os.environ["EXAM_TRACKER_BACKUP_DIR"] = str(data.parent / "backups")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api import create_api_router
    from app.db.models import Base, SessionLocal, Teacher, engine
    from app.db.schema import ensure_app_schema
    from app.db.workspace_models import (
        AcademicYear,
        ScoreFact,
        TeachingClass,
        TeachingClassMember,
        WsStudentAlias,
        WsStudentIdentity,
    )

    ensure_app_schema()
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    year = AcademicYear(name="2026-2027", start_date=date(2026, 9, 1), end_date=date(2027, 8, 31))
    db.add(year)
    db.add(Teacher(id=1, name="合成演示教师"))
    db.flush()
    tc = TeachingClass(academic_year_id=year.id, subject="物理", label="合成高二(1)班")
    db.add(tc)
    db.flush()

    names = ["合成甲", "合成乙", "合成丙", "合成丁", "合成戊", "合成己"]
    ids = []
    for seat, name in enumerate(names, 1):
        person = WsStudentIdentity(data_domain="teaching", display_name=name)
        db.add(person)
        db.flush()
        ids.append(person.id)
        db.add(
            WsStudentAlias(
                identity_id=person.id,
                alias_value=f"SYN26{seat:02d}",
                data_domain="teaching",
                academic_year_id=year.id,
                source="paper-channel-demo",
            )
        )
        db.add(
            TeachingClassMember(
                teaching_class_id=tc.id, identity_id=person.id, valid_from=date(2026, 9, 1), source="demo"
            )
        )
        for exam, day, score in (
            ("合成九月月考", date(2026, 9, 15), 78 + seat),
            ("合成期中考试", date(2026, 11, 5), 80 + seat),
        ):
            db.add(
                ScoreFact(
                    data_domain="teaching",
                    academic_year_id=year.id,
                    exam_name=exam,
                    exam_date=day,
                    class_ref_id=tc.id,
                    identity_id=person.id,
                    subject="物理",
                    score=score,
                    source="paper-channel-demo",
                )
            )
    db.commit()
    year_id = year.id
    db.close()

    app = FastAPI()
    app.include_router(create_api_router())
    client = TestClient(app)
    API = "/api/v1/teaching/paper-channel"

    columns = [
        {"source_label": "第1题", "hint": "第1题", "has_answer_column": True},
        {"source_label": "第2题(1)"},
        {"source_label": "第2题(2)"},
        {"source_label": "第3题", "hint": "计算题"},
    ]

    # 1) 正常生成（含考点目录）
    res = client.post(
        API + "/prompt",
        json={
            "exam_name": "合成期中考试",
            "subject": "物理",
            "paper_label": "A卷",
            "notes": "第3题为计算题，按步骤给分",
            "columns": columns,
            "catalog": [
                {"topic_id": "M1-1", "name": "平抛运动"},
                {"topic_id": "M2-1", "name": "动量守恒定律"},
                {"topic_id": "M2-2", "name": "机械能守恒定律"},
            ],
            "academic_year_id": year_id,
        },
    )
    assert res.status_code == 200, res.text
    gen = res.json()
    assert gen["warnings"] == []
    (files / "合成提示词-A卷.txt").write_text(gen["prompt"], encoding="utf-8")
    print(f"[1] 提示词生成 OK：任务号 {gen['task']['task_id']}，{gen['item_count']} 项，无脱敏告警")

    # 2) 异常表头告警
    bad = client.post(
        API + "/prompt",
        json={
            "exam_name": "合成期中考试",
            "paper_label": "B卷",
            "columns": [
                {"source_label": "第1题"},
                {"source_label": "合成甲总分"},
                {"source_label": "SYN2601"},
                {"source_label": "88.5"},
                {"source_label": "复评备注"},
            ],
            "academic_year_id": year_id,
        },
    )
    assert bad.status_code == 200, bad.text
    warnings = bad.json()["warnings"]
    assert len(warnings) == 4, warnings
    print(f"[2] 异常表头告警 OK：{len(warnings)} 条（姓名/学号/分数/备注关键字）")

    # 3) 合成解析结果回填通过
    def item(item_id, label, path, points, answer, topic):
        return {
            "item_id": item_id,
            "source_label": label,
            "question_path": path,
            "question_ref": f"文件1 第1页 {path}",
            "match": "matched",
            "kind": "单选" if points == 3 else "计算",
            "max_points": points,
            "points_source": "paper",
            "points_ref": f"文件1 第1页 {path}",
            "points_evidence": f"{path}（{points}分）",
            "reference_answer": answer,
            "answer_ref": "文件1 第2页 下半部答案表",
            "primary_topic": topic,
            "topic_id": None,
            "secondary_topics": [],
            "skill": "合成考查动作",
            "evidence": "合成卷面证据",
            "compare_when": "同考点且设问相近",
            "scoring_mode": "regular",
            "status": "candidate",
            "issues": [],
        }

    task = gen["task"]
    result = {
        "schema_version": "1.0",
        "task_id": task["task_id"],
        "answer_layout": "embedded",
        "answer_regions": ["文件1 第2页 下半部答案表"],
        "paper_max": 17,
        "paper_max_ref": "文件1 第1页 卷首共17分",
        "items": [
            item("I001", "第1题", "第1题", 3, "B", "平抛运动"),
            item("I002", "第2题(1)", "第2题(1)", 6, "合成结论一", "动量守恒定律"),
            item("I003", "第2题(2)", "第2题(2)", 4, "合成结论二", "机械能守恒定律"),
            item("I004", "第3题", "第3题", 4, "合成结论三", "功能关系"),
        ],
        "groups": [],
        "unmatched_questions": [],
        "warnings": [],
    }
    (files / "合成解析结果.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    ok = client.post(API + "/preview", json={"task": task, "response_text": json.dumps(result, ensure_ascii=False)})
    assert ok.status_code == 200 and ok.json()["ok"], ok.text
    body = ok.json()
    assert body["verifiable_total"] and body["verified_total"] == 17.0
    print(f"[3] 回填校验 OK：总分核对一致 {body['verified_total']} 分，4 项候选待教师确认")

    # 4) 错卷与截断被拒绝
    other = client.post(
        API + "/prompt",
        json={
            "exam_name": "合成九月月考",
            "paper_label": "A卷",
            "columns": columns,
            "academic_year_id": year_id,
        },
    ).json()
    wrong = dict(result, task_id=other["task"]["task_id"])
    bad_paper = client.post(API + "/preview", json={"task": task, "response_text": json.dumps(wrong, ensure_ascii=False)})
    assert not bad_paper.json()["ok"]
    codes = {i["code"] for i in bad_paper.json()["issues"]}
    assert "task_id_mismatch" in codes
    truncated = client.post(API + "/preview", json={"task": task, "response_text": json.dumps(result)[:60]})
    assert truncated.json()["issues"][0]["code"] == "invalid_json"
    print("[4] 错卷 / 截断 JSON 被拒绝 OK")

    print("\n界面演示：")
    print(f"  后端  EXAM_TRACKER_DIR={data} uvicorn app.main:app --port 8807  （backend/ 目录）")
    print("  前端  BACKEND_INTERNAL_URL=http://localhost:8807 npm run dev -- -p 3307  （frontend/ 目录）")
    print(f"  打开  http://localhost:3307/teaching/paper-parse")
    print(f"  上传样例  {files / '合成解析结果.json'}")


if __name__ == "__main__":
    main()
