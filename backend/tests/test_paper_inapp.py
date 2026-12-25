"""系统内试卷解析（D5 / #21）自动化测试。

全部使用独立临时 EXAM_TRACKER_DIR 与纯合成物理试卷/PDF/图片/假密钥，
不触碰任何真实学生信息、真实成绩表、真实试卷或付费模型服务。

明确区分：
- 本测试集通过替身/模拟视觉调用（monkeypatch _invoke_vision_provider 或
  模拟 Anthropic/OpenAI SDK 客户端）验证协议载荷、校验链路、并发取消、
  失败重试与隐私边界；
- 真实线上视觉模型的读图准确率属于「需人工/真机验证项」，不在本单自动化测试中假报。
"""

from __future__ import annotations

import io
import json
import sys
import threading
import time
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from app.api import create_api_router
from app.api.ai_models import _config_fingerprint
from app.db import workspace_models as wm
from app.db.models import SessionLocal, Teacher
from app.paper_parsing import materials as mat
from app.paper_parsing import vision_service as vs

API = "/api/v1/teaching/paper-parse"
FAKE_KEY_CHAT = "sk-fake-chat-only-secret-0001"
FAKE_KEY_PARSE = "sk-fake-d5-parse-secret-9999"


def _make_png_bytes(width: int = 120, height: int = 160, color=(240, 244, 248)) -> bytes:
    img = Image.new("RGB", (width, height), color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_jpeg_bytes(width: int = 100, height: int = 120) -> bytes:
    img = Image.new("RGB", (width, height), (250, 250, 250))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()


def _make_webp_bytes(width: int = 100, height: int = 120) -> bytes:
    img = Image.new("RGB", (width, height), (245, 245, 250))
    buf = io.BytesIO()
    img.save(buf, format="WEBP")
    return buf.getvalue()


def _make_synthetic_pdf_bytes(num_pages: int = 2) -> bytes:
    """用 Pillow 生成纯合成多页 PDF（无需外部字体或私有试卷）。"""
    pages = [
        Image.new("RGB", (320, 420), (255 - i * 5, 255, 255))
        for i in range(num_pages)
    ]
    buf = io.BytesIO()
    pages[0].save(
        buf,
        format="PDF",
        save_all=True,
        append_images=pages[1:],
    )
    return buf.getvalue()


def _bind_parse_model(
    db,
    *,
    name: str,
    provider: str = "openai",
    model: str = "vision-synth-v1",
    base_url: str = "https://vision.example.invalid/v1",
    api_key: str = FAKE_KEY_PARSE,
    image_status: str = "ok",
    bind_purpose: str = "paper_parse",
) -> wm.WsAiModelConnection:
    conn = wm.WsAiModelConnection(
        name=name,
        provider=provider,
        base_url=base_url,
        api_key=api_key,
        model=model,
        max_tokens=4096,
        enabled=1,
    )
    db.add(conn)
    db.flush()
    abilities = {
        "_fp": _config_fingerprint(conn),
        "text": {"status": "ok", "tested_at": "2026-12-25T00:00:00", "detail": "ok"},
        "image": {
            "status": image_status,
            "tested_at": "2026-12-25T00:00:00" if image_status != "untested" else "",
            "detail": f"synthetic-{image_status}",
        },
        "structured": {"status": "ok", "tested_at": "2026-12-25T00:00:00", "detail": "ok"},
    }
    conn.abilities_json = json.dumps(abilities, ensure_ascii=False)
    binding = db.get(wm.WsAiPurposeBinding, bind_purpose)
    if binding is None:
        db.add(wm.WsAiPurposeBinding(purpose=bind_purpose, connection_id=conn.id))
    else:
        binding.connection_id = conn.id
    db.commit()
    db.refresh(conn)
    return conn


def _clear_ai_bindings(db):
    db.query(wm.WsAiPurposeBinding).delete()
    db.query(wm.WsAiModelConnection).delete()
    db.commit()


def _wait_terminal(client: TestClient, session_id: str, ay_id: int, timeout: float = 5.0) -> dict:
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        r = client.get(f"{API}/sessions/{session_id}", params={"academic_year_id": ay_id})
        assert r.status_code == 200, r.text
        last = r.json()
        if last["run"]["status"] != "running":
            return last
        time.sleep(0.05)
    raise AssertionError(f"解析任务在 {timeout}s 内未结束，最后状态：{last.get('run')}")


def _create_and_upload_paper(client: TestClient, ay_id: int, **session_overrides) -> dict:
    body = {
        "exam_name": "合成物理期中卷",
        "paper_label": "A卷",
        "academic_year_id": ay_id,
        "columns": [
            {"source_label": "第1题", "hint": "第1题", "has_answer_column": True},
            {"source_label": "第21题", "hint": "第21题", "has_answer_column": False},
        ],
    }
    body.update(session_overrides)
    r = client.post(f"{API}/sessions", json=body)
    assert r.status_code == 200, r.text
    sid = r.json()["session_id"]
    up = client.post(
        f"{API}/sessions/{sid}/materials",
        data={"material_role": "paper", "academic_year_id": str(ay_id)},
        files=[("files", ("blank_paper.pdf", _make_synthetic_pdf_bytes(2), "application/pdf"))],
    )
    assert up.status_code == 200, up.text
    return up.json()


def _make_d1_item(
    item_id: str,
    source_label: str,
    *,
    question_path: str | None = "第1题",
    question_ref: str | None = "文件1 第1页 题1",
    match: str = "matched",
    kind: str | None = "单选",
    max_points: float | None = 3,
    points_source: str | None = "paper",
    points_ref: str | None = "文件1 第1页 第1题（3分）",
    points_evidence: str | None = "第1题（3分）",
    reference_answer: str | None = "B",
    answer_ref: str | None = "文件1 第2页 下半部答案表第1题",
    primary_topic: str | None = "平抛运动",
    skill: str | None = "分解初速度",
    evidence: str | None = "小球水平抛出",
    scoring_mode: str = "regular",
    status: str = "candidate",
    issues: list[str] | None = None,
) -> dict:
    return {
        "item_id": item_id,
        "source_label": source_label,
        "question_path": question_path,
        "question_ref": question_ref,
        "match": match,
        "kind": kind,
        "max_points": max_points,
        "points_source": points_source,
        "points_ref": points_ref,
        "points_evidence": points_evidence,
        "reference_answer": reference_answer,
        "answer_ref": answer_ref,
        "primary_topic": primary_topic,
        "topic_id": None,
        "secondary_topics": [],
        "skill": skill,
        "evidence": evidence,
        "compare_when": "同考点且设问条件相近",
        "scoring_mode": scoring_mode,
        "status": status,
        "issues": issues if issues is not None else [],
    }


@pytest.fixture(scope="module")
def env(isolated_module_schema):
    app = FastAPI()
    app.include_router(create_api_router())
    client = TestClient(app)

    db = SessionLocal()
    try:
        teacher = db.query(Teacher).first()
        if teacher is None:
            teacher = Teacher(name="合成物理教师")
            db.add(teacher)
            db.flush()
        ay = wm.AcademicYear(
            name="2049-2050-d5",
            start_date=date(2049, 9, 1),
            end_date=date(2050, 7, 15),
        )
        other_ay = wm.AcademicYear(
            name="2048-2049-d5",
            start_date=date(2048, 9, 1),
            end_date=date(2049, 7, 15),
        )
        db.add_all([ay, other_ay])
        db.flush()

        tc = wm.TeachingClass(
            academic_year_id=ay.id, subject="物理", grade=2, label="高二物理D5合成班"
        )
        other_tc = wm.TeachingClass(
            academic_year_id=other_ay.id, subject="物理", grade=2, label="高二物理他学年班"
        )
        db.add_all([tc, other_tc])
        db.flush()

        ev = wm.WorkspaceExamEvent(
            academic_year_id=ay.id, grade=2, exam_name="合成物理期中D5"
        )
        db.add(ev)
        db.flush()

        # 合成学生、成绩、逐题作答、私密档案（用于证明绝不会泄露给模型）
        students = []
        for sid, name, raw_score in [
            ("2049D5-01", "钱甲", 88.5),
            ("2049D5-02", "钱乙", 61.0),
        ]:
            ident = wm.WsStudentIdentity(data_domain="teaching", display_name=name)
            db.add(ident)
            db.flush()
            db.add(
                wm.WsStudentAlias(
                    identity_id=ident.id,
                    alias_value=sid,
                    data_domain="teaching",
                    academic_year_id=ay.id,
                    alias_scope=str(ay.id),
                    source="d5-test",
                )
            )
            db.add(
                wm.TeachingClassMember(
                    teaching_class_id=tc.id,
                    identity_id=ident.id,
                    valid_from=date(2049, 9, 1),
                )
            )
            db.add(
                wm.ScoreFact(
                    data_domain="teaching",
                    academic_year_id=ay.id,
                    subject="物理",
                    exam_event_id=ev.id,
                    exam_name=ev.exam_name,
                    exam_date=date(2049, 11, 20),
                    class_ref_id=tc.id,
                    identity_id=ident.id,
                    score=raw_score,
                )
            )
            db.add(
                wm.WsStudentNote(
                    data_domain="teaching",
                    person_id=ident.id,
                    date=date(2049, 11, 21),
                    category="谈话",
                    content="保密谈话内容-绝不外发-XYZ777",
                )
            )
            students.append((ident.id, sid, name))

        # 已确认试卷版本（验证解析失败/取消/成功均不污染已确认结果）
        pv = wm.WsPaperVersion(
            academic_year_id=ay.id,
            exam_event_id=ev.id,
            exam_name=ev.exam_name,
            subject="物理",
            paper_variant="A卷",
            version_no=1,
            status="confirmed",
            paper_max=15.0,
            paper_max_source="paper",
            paper_max_evidence="卷首共15分",
            confirmed_at=datetime.utcnow(),
            revision_counter=3,
        )
        db.add(pv)
        db.flush()
        item1 = wm.WsPaperScoringItem(
            paper_version_id=pv.id,
            item_id="I001",
            col_key="c1",
            source_col_index=1,
            source_label="第1题",
            question_no="1",
            has_answer_col=1,
            max_points=3.0,
            max_points_source="paper",
            max_points_evidence="教师已确认3分",
            reference_answer="B",
            primary_kp="平抛运动",
            review_status="confirmed",
            confirm_seq=1,
            sort_order=1,
        )
        item2 = wm.WsPaperScoringItem(
            paper_version_id=pv.id,
            item_id="I002",
            col_key="c2",
            source_col_index=2,
            source_label="第21题",
            question_no="21",
            has_answer_col=0,
            max_points=12.0,
            max_points_source="rubric",
            max_points_evidence="教师已确认12分",
            primary_kp="动量守恒定律",
            review_status="confirmed",
            confirm_seq=1,
            sort_order=2,
        )
        db.add_all([item1, item2])
        db.flush()

        ci = wm.WsPaperClassImport(
            paper_version_id=pv.id,
            academic_year_id=ay.id,
            teaching_class_id=tc.id,
            exam_event_id=ev.id,
            filename="synthetic_scores.xlsx",
            file_format="xlsx",
            content_digest="deadbeef" * 8,
            status="confirmed",
        )
        db.add(ci)
        db.flush()
        resp_row = wm.WsPaperStudentResponse(
            paper_version_id=pv.id,
            class_import_id=ci.id,
            teaching_class_id=tc.id,
            row_index=2,
            student_name="钱甲",
            student_id_text="2049D5-01",
            identity_id=students[0][0],
            match_status="matched",
            row_status="committed",
        )
        db.add(resp_row)
        db.flush()
        db.add(
            wm.WsPaperItemScore(
                paper_version_id=pv.id,
                response_id=resp_row.id,
                scoring_item_id=item1.id,
                identity_id=students[0][0],
                score=3.0,
                raw_score_text="3",
                raw_answer="B_STUDENT_ANSWER_SECRET",
                score_status="scored",
            )
        )

        # 另一学科试卷（用于越界 404 校验；放在同一学年的化学班需独立测试以免多学科上下文要求显式传 subject）
        other_pv = wm.WsPaperVersion(
            academic_year_id=ay.id,
            exam_name="化学越界卷",
            subject="化学",
            paper_variant="main",
            version_no=1,
            status="draft",
        )
        db.add(other_pv)
        db.commit()

        yield SimpleNamespace(
            client=client,
            ay_id=ay.id,
            other_ay_id=other_ay.id,
            tc_id=tc.id,
            pv_id=pv.id,
            other_pv_id=other_pv.id,
            students=students,
        )
    finally:
        db.close()


# ────────────────────── 1. 隔离性与上传/转图/范围标注/清理 ──────────────────────


def test_vision_service_isolated_from_chat_and_tools():
    import ast

    src = Path(vs.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    imported_modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported_modules.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported_modules.add(node.module)
    for forbidden in ("app.api.chat", "app.chat.tools", "app.api.chat_tools"):
        assert not any(m == forbidden or m.startswith(forbidden + ".") for m in imported_modules), (
            f"vision_service 不得导入 {forbidden}"
        )
    # 校验所有调用表达式里均未传 tools 或 tool_choice 参数
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            kw_names = {kw.arg for kw in node.keywords if kw.arg}
            assert "tools" not in kw_names, "vision_service 不得向模型传递 tools"
            assert "tool_choice" not in kw_names, "vision_service 不得向模型传递 tool_choice"


def test_upload_pdf_and_images_preview_reorder_blocks_and_cleanup(env):
    session = _create_and_upload_paper(env.client, env.ay_id)
    sid = session["session_id"]
    assert len(session["pages"]) == 2
    assert session["has_paper_page"] is True

    # 预览 PNG 与 Cache-Control: no-store
    p1 = session["pages"][0]
    img_resp = env.client.get(p1["image_url"], params={"academic_year_id": env.ay_id})
    assert img_resp.status_code == 200
    assert img_resp.headers["content-type"] == "image/png"
    assert img_resp.headers["cache-control"] == "no-store"
    assert img_resp.content.startswith(b"\x89PNG\r\n\x1a\n")

    # 上传独立 PNG / JPEG / WebP 答案与评分细则
    up_ans = env.client.post(
        f"{API}/sessions/{sid}/materials",
        data={"material_role": "answer", "academic_year_id": str(env.ay_id)},
        files=[
            ("files", ("ans1.png", _make_png_bytes(), "image/png")),
            ("files", ("ans2.jpg", _make_jpeg_bytes(), "image/jpeg")),
        ],
    )
    assert up_ans.status_code == 200, up_ans.text
    up_rub = env.client.post(
        f"{API}/sessions/{sid}/materials",
        data={"material_role": "rubric", "academic_year_id": str(env.ay_id)},
        files=[("files", ("rubric.webp", _make_webp_bytes(), "image/webp"))],
    )
    assert up_rub.status_code == 200, up_rub.text
    all_pages = up_rub.json()["pages"]
    assert len(all_pages) == 5

    # 手改末页上半部第21题题干 + 下半部答案表，并重排页序
    p2_id = all_pages[1]["page_id"]
    reordered = [all_pages[0], all_pages[1], all_pages[3], all_pages[2], all_pages[4]]
    patch_body = {
        "academic_year_id": env.ay_id,
        "pages": [
            {
                "page_id": p["page_id"],
                "material_role": p["material_role"],
                "included": p["page_id"] != all_pages[4]["page_id"],
                "blocks": (
                    [
                        {"block_type": "stem", "region": "top", "region_label": "第21题", "note": "力学大题"},
                        {"block_type": "embedded_answer", "region": "bottom", "region_label": "答案表", "note": "勿重复计题"},
                    ]
                    if p["page_id"] == p2_id
                    else p["blocks"]
                ),
            }
            for p in reordered
        ],
    }
    patched = env.client.patch(f"{API}/sessions/{sid}/pages", json=patch_body)
    assert patched.status_code == 200, patched.text
    p_data = patched.json()
    assert p_data["included_page_count"] == 4
    assert p_data["confirm_token"] != up_rub.json()["confirm_token"]
    p2_after = next(p for p in p_data["pages"] if p["page_id"] == p2_id)
    assert [b["region"] for b in p2_after["blocks"]] == ["top", "bottom"]

    # 移除单个文件后页数减少
    rm_res = env.client.delete(
        f"{API}/sessions/{sid}/materials/3", params={"academic_year_id": env.ay_id}
    )
    assert rm_res.status_code == 200, rm_res.text
    assert len(rm_res.json()["pages"]) == 4

    # 清理临时材料后物理目录彻底删除
    sdir = mat._tmp_root() / sid
    assert sdir.exists()
    del_res = env.client.delete(
        f"{API}/sessions/{sid}", params={"academic_year_id": env.ay_id}
    )
    assert del_res.status_code == 200 and del_res.json()["deleted"] is True
    assert not sdir.exists()


def test_upload_validation_and_security_limits(env, monkeypatch):
    r = env.client.post(
        f"{API}/sessions",
        json={
            "exam_name": "限制测试",
            "paper_label": "正卷",
            "academic_year_id": env.ay_id,
            "columns": [{"source_label": "1"}],
        },
    )
    sid = r.json()["session_id"]

    # 假魔数（伪装 .pdf / .png）
    bad_pdf = env.client.post(
        f"{API}/sessions/{sid}/materials",
        data={"material_role": "paper", "academic_year_id": str(env.ay_id)},
        files=[("files", ("fake.pdf", b"not a real pdf", "application/pdf"))],
    )
    assert bad_pdf.status_code == 422

    # 损坏 PDF
    corrupt_pdf = env.client.post(
        f"{API}/sessions/{sid}/materials",
        data={"material_role": "paper", "academic_year_id": str(env.ay_id)},
        files=[("files", ("broken.pdf", b"%PDF-1.4\n%%corrupt", "application/pdf"))],
    )
    assert corrupt_pdf.status_code == 422

    # 单文件页数上限
    monkeypatch.setattr(mat, "MAX_PAGES_PER_FILE", 2)
    too_many = env.client.post(
        f"{API}/sessions/{sid}/materials",
        data={"material_role": "paper", "academic_year_id": str(env.ay_id)},
        files=[("files", ("three.pdf", _make_synthetic_pdf_bytes(3), "application/pdf"))],
    )
    assert too_many.status_code == 422
    assert "页" in too_many.json()["detail"]

    # 像素上限（防炸弹图）
    monkeypatch.setattr(mat, "MAX_IMAGE_PIXELS", 100)
    big_px = env.client.post(
        f"{API}/sessions/{sid}/materials",
        data={"material_role": "paper", "academic_year_id": str(env.ay_id)},
        files=[("files", ("huge.png", _make_png_bytes(50, 50), "image/png"))],
    )
    assert big_px.status_code == 422

    # 路径穿越防护
    assert env.client.get(f"{API}/sessions/..%2Fetc%2Fpasswd", params={"academic_year_id": env.ay_id}).status_code == 404
    assert env.client.get(
        f"{API}/sessions/{sid}/pages/..%2Fsession.json/image",
        params={"academic_year_id": env.ay_id},
    ).status_code == 404

    # 越界学年 / 越界试卷版本 → 404
    assert env.client.get(
        f"{API}/sessions/{sid}", params={"academic_year_id": env.other_ay_id}
    ).status_code == 404
    assert env.client.post(
        f"{API}/sessions",
        json={"paper_version_id": env.other_pv_id, "academic_year_id": env.ay_id},
    ).status_code == 404

    env.client.delete(f"{API}/sessions/{sid}", params={"academic_year_id": env.ay_id})



# ────────────────────── 2. C3 模型门与发送前确认门 ──────────────────────


def test_c3_gate_never_falls_back_to_chat_and_requires_image_verified(env):
    db = SessionLocal()
    try:
        _clear_ai_bindings(db)
        # 只绑定 chat（且已通过 image），paper_parse 未绑定
        _bind_parse_model(
            db, name="仅对话模型", provider="openai", api_key=FAKE_KEY_CHAT,
            image_status="ok", bind_purpose="chat",
        )
    finally:
        db.close()

    session = _create_and_upload_paper(env.client, env.ay_id)
    sid = session["session_id"]

    # 未绑定 paper_parse：绝不回退 chat
    prep = env.client.post(f"{API}/sessions/{sid}/prepare", json={"academic_year_id": env.ay_id})
    assert prep.status_code == 200
    assert prep.json()["ready_to_send"] is False
    run_unconf = env.client.post(
        f"{API}/sessions/{sid}/run",
        json={"academic_year_id": env.ay_id, "confirmed": True, "confirm_token": prep.json()["confirm_token"]},
    )
    assert run_unconf.status_code == 409
    assert run_unconf.json()["error"] == "workspace_not_configured"

    # 绑定 paper_parse 但未验证图像能力 → 409 model_not_image_verified
    db = SessionLocal()
    try:
        _bind_parse_model(
            db, name="未验证读图模型", provider="openai", api_key=FAKE_KEY_PARSE,
            image_status="untested", bind_purpose="paper_parse",
        )
    finally:
        db.close()

    prep2 = env.client.post(f"{API}/sessions/{sid}/prepare", json={"academic_year_id": env.ay_id})
    assert prep2.json()["ready_to_send"] is False
    assert prep2.json()["target_service"]["image_verified"] is False
    run_unver = env.client.post(
        f"{API}/sessions/{sid}/run",
        json={"academic_year_id": env.ay_id, "confirmed": True, "confirm_token": prep2.json()["confirm_token"]},
    )
    assert run_unver.status_code == 409
    assert run_unver.json()["error"] == "model_not_image_verified"

    # 通过图像验证后：未勾选确认仍被拒；令牌过期（改标注/换模型后）报 409
    db = SessionLocal()
    try:
        _bind_parse_model(
            db, name="已验证读图模型", provider="openai", api_key=FAKE_KEY_PARSE,
            image_status="ok", bind_purpose="paper_parse",
        )
    finally:
        db.close()

    prep3 = env.client.post(f"{API}/sessions/{sid}/prepare", json={"academic_year_id": env.ay_id})
    assert prep3.json()["ready_to_send"] is True
    assert FAKE_KEY_PARSE not in json.dumps(prep3.json())

    # 未勾选 confirmed
    r_no_confirm = env.client.post(
        f"{API}/sessions/{sid}/run",
        json={"academic_year_id": env.ay_id, "confirmed": False, "confirm_token": prep3.json()["confirm_token"]},
    )
    assert r_no_confirm.status_code == 422

    # 过期 token（来自 prep2）
    r_stale = env.client.post(
        f"{API}/sessions/{sid}/run",
        json={"academic_year_id": env.ay_id, "confirmed": True, "confirm_token": prep2.json()["confirm_token"]},
    )
    assert r_stale.status_code == 409
    assert r_stale.json()["error"] == "link_version_conflict"

    env.client.delete(f"{API}/sessions/{sid}", params={"academic_year_id": env.ay_id})



# ────────────────────── 3. 全 8 类物理卷场景端到端校验 ──────────────────────


def _run_scenario(env, monkeypatch, payload_dict: dict, *, session_kwargs=None) -> dict:
    db = SessionLocal()
    try:
        _clear_ai_bindings(db)
        _bind_parse_model(db, name="场景视觉模型", provider="openai", image_status="ok")
    finally:
        db.close()

    session = _create_and_upload_paper(env.client, env.ay_id, **(session_kwargs or {}))
    sid = session["session_id"]
    task_id = session["task"]["task_id"]
    body = json.loads(json.dumps(payload_dict, ensure_ascii=False))
    body["task_id"] = task_id

    monkeypatch.setattr(
        vs,
        "_invoke_vision_provider",
        lambda config, system_prompt, user_parts, **kw: (
            json.dumps(body, ensure_ascii=False),
            "simulated",
        ),
    )

    prep = env.client.post(f"{API}/sessions/{sid}/prepare", json={"academic_year_id": env.ay_id}).json()
    assert prep["ready_to_send"] is True
    start = env.client.post(
        f"{API}/sessions/{sid}/run",
        json={"academic_year_id": env.ay_id, "confirmed": True, "confirm_token": prep["confirm_token"]},
    )
    assert start.status_code == 200, start.text
    final = _wait_terminal(env.client, sid, env.ay_id)
    env.client.delete(f"{API}/sessions/{sid}", params={"academic_year_id": env.ay_id})
    return final



def test_scenario_last_page_mixed_q21_and_answer_table(env, monkeypatch):
    """末页上半部第21题、下半部答案表：保留第21题且答案不重复计题。"""
    payload = {
        "schema_version": "1.0",
        "task_id": "PLACEHOLDER",
        "answer_layout": "embedded",
        "answer_regions": ["文件1 第2页 下半部答案表"],
        "paper_max": 15,
        "paper_max_ref": "文件1 第1页 卷首共15分",
        "items": [
            _make_d1_item("I001", "第1题"),
            _make_d1_item(
                "I002", "第21题",
                question_path="第21题",
                question_ref="文件1 第2页 上半部第21题",
                kind="计算",
                max_points=12,
                points_ref="文件1 第2页 上半部第21题（12分）",
                points_evidence="第21题（12分）",
                reference_answer="v = sqrt(2gh) = 4.0 m/s",
                answer_ref="文件1 第2页 下半部答案表第21题",
                primary_topic="机械能守恒定律",
                skill="选取初末态列守恒方程",
                evidence="滑块沿光滑弧面下滑，示意图标注高度 h",
            ),
        ],
        "groups": [],
        "unmatched_questions": [],
        "warnings": [],
    }
    res = _run_scenario(env, monkeypatch, payload)
    assert res["run"]["status"] == "succeeded"
    assert res["run"]["execution_mode"] == "simulated"
    items = res["last_valid_result"]["payload"]["items"]
    assert len(items) == 2
    assert items[1]["question_path"] == "第21题"
    assert "上半部" in items[1]["question_ref"]
    assert "下半部答案表" in items[1]["answer_ref"]


def test_scenario_cross_page_and_separate_and_both_and_solution(env, monkeypatch):
    """覆盖跨页题、独立答案（both）与题后解析不重复计题。"""
    payload = {
        "schema_version": "1.0",
        "task_id": "PLACEHOLDER",
        "answer_layout": "both",
        "answer_regions": ["文件1 第2页 题21后解析", "文件2 第1页 独立参考答案"],
        "paper_max": 15,
        "paper_max_ref": "文件1 第1页 卷首共15分",
        "items": [
            _make_d1_item("I001", "第1题", answer_ref="文件2 第1页 独立参考答案第1题"),
            _make_d1_item(
                "I002", "第21题",
                question_path="第21题",
                question_ref="文件1 第1页至第2页 跨页题21",
                kind="计算",
                max_points=12,
                points_ref="文件1 第1页 第21题（12分）",
                reference_answer="2.0 m/s^2",
                answer_ref="文件1 第2页 题21后解析；文件2 第1页 独立参考答案第21题",
                primary_topic="牛顿第二定律",
            ),
        ],
        "groups": [],
        "unmatched_questions": [],
        "warnings": [],
    }
    res = _run_scenario(env, monkeypatch, payload)
    assert res["run"]["status"] == "succeeded"
    assert res["last_valid_result"]["evidence_summary"]["answer_layout"] == "both"
    assert len(res["last_valid_result"]["payload"]["items"]) == 2


def test_scenario_rubric_only_and_missing_answer_preserve_topic(env, monkeypatch):
    """仅评分细则 / 缺答案：reference_answer 置 null，但仍保留有依据的满分与考点。"""
    payload = {
        "schema_version": "1.0",
        "task_id": "PLACEHOLDER",
        "answer_layout": "none",
        "answer_regions": [],
        "paper_max": 15,
        "paper_max_ref": "文件2 第1页 评分细则总分15分",
        "items": [
            _make_d1_item(
                "I001", "第1题",
                max_points=3,
                points_source="rubric",
                points_ref="文件2 第1页 评分细则第1题",
                reference_answer=None,
                answer_ref=None,
                primary_topic="平抛运动",
            ),
            _make_d1_item(
                "I002", "第21题",
                question_path="第21题",
                question_ref="文件1 第2页 题21",
                kind="计算",
                max_points=12,
                points_source="rubric",
                points_ref="文件2 第1页 评分细则第21题",
                reference_answer=None,
                answer_ref=None,
                primary_topic="动量守恒定律",
            ),
        ],
        "groups": [],
        "unmatched_questions": [],
        "warnings": ["未提供标准答案，已仅按评分细则标注满分和考点"],
    }
    res = _run_scenario(env, monkeypatch, payload)
    assert res["run"]["status"] == "succeeded"
    items = res["last_valid_result"]["payload"]["items"]
    assert all(it["reference_answer"] is None for it in items)
    assert [it["primary_topic"] for it in items] == ["平抛运动", "动量守恒定律"]


def test_scenario_ab_variant_conflict_and_blurry_image(env, monkeypatch):
    """A/B 卷冲突与模糊图：冲突置空并列依据，标 review；不可信答题卡答案被本地拦截。"""
    payload = {
        "schema_version": "1.0",
        "task_id": "PLACEHOLDER",
        "answer_layout": "uncertain",
        "answer_regions": ["文件1 第2页 疑似B卷答案表"],
        "paper_max": None,
        "paper_max_ref": None,
        "items": [
            _make_d1_item(
                "I001", "第1题",
                reference_answer=None,
                answer_ref=None,
                status="review",
                issues=["卷面为A卷，文件2答案标注B卷，候选值分别为B与D，已置空待确认"],
            ),
            _make_d1_item(
                "I002", "第21题",
                question_path="第21题",
                question_ref="文件1 第2页 模糊区域",
                max_points=None,
                points_source=None,
                points_ref=None,
                points_evidence=None,
                reference_answer=None,
                answer_ref=None,
                primary_topic="电磁感应",
                status="review",
                issues=["图片分辨率不足，分值数字模糊无法辨认"],
            ),
        ],
        "groups": [],
        "unmatched_questions": [],
        "warnings": ["检测到A/B卷冲突与模糊页，请人工核对"],
    }
    res = _run_scenario(env, monkeypatch, payload)
    assert res["run"]["status"] == "succeeded"
    items = res["last_valid_result"]["payload"]["items"]
    assert all(it["status"] == "review" for it in items)
    assert items[0]["reference_answer"] is None
    assert items[1]["max_points"] is None

    # 本地安全复核拦截「把答题卡或自行解题当标准答案」
    bad_ans_payload = json.loads(json.dumps(payload, ensure_ascii=False))
    bad_ans_payload["answer_layout"] = "embedded"
    bad_ans_payload["items"][0]["reference_answer"] = "B"
    bad_ans_payload["items"][0]["answer_ref"] = "模型自行解题推算"
    bad_res = _run_scenario(env, monkeypatch, bad_ans_payload)
    assert bad_res["run"]["status"] == "failed"
    assert bad_res["run"]["error_code"] == "validation_failed"
    assert any(i["code"] == "untrusted_answer_source" for i in bad_res["run"]["issues"])


def test_scenario_duplicate_labels_and_partial_group_points(env, monkeypatch):
    """重名列/重号与局部分值：保留独立 item_id 与组总分，不平均拆分。"""
    payload = {
        "schema_version": "1.0",
        "task_id": "PLACEHOLDER",
        "answer_layout": "none",
        "answer_regions": [],
        "paper_max": 10,
        "paper_max_ref": "文件1 第1页 卷首共10分",
        "items": [
            _make_d1_item(
                "I001", "填空",
                question_path="第2题(1)",
                max_points=None, points_source=None, points_ref=None, points_evidence=None,
                reference_answer=None, answer_ref=None,
                status="review", issues=["仅注明第2题共10分，小问分值未知"],
            ),
            _make_d1_item(
                "I002", "填空",
                question_path="第2题(2)",
                max_points=None, points_source=None, points_ref=None, points_evidence=None,
                reference_answer=None, answer_ref=None,
                status="review", issues=["仅注明第2题共10分，小问分值未知"],
            ),
        ],
        "groups": [
            {"label": "第2题", "item_ids": ["I001", "I002"], "max_points": 10, "points_ref": "文件1 第1页 第2题（共10分）"}
        ],
        "unmatched_questions": [],
        "warnings": [],
    }
    res = _run_scenario(
        env, monkeypatch, payload,
        session_kwargs={"columns": [{"source_label": "填空"}, {"source_label": "填空"}]},
    )
    assert res["run"]["status"] == "succeeded"
    assert res["last_valid_result"]["verifiable_total"] is True
    assert res["last_valid_result"]["verified_total"] == 10.0


# ────────────────────── 4. 失败、超时、截断、限流、取消、重试与不污染已确认结果 ──────────────────────


def test_failures_cancel_retry_and_preserve_last_valid_and_confirmed_db(env, monkeypatch):
    db = SessionLocal()
    try:
        _clear_ai_bindings(db)
        _bind_parse_model(db, name="容错视觉模型", provider="openai", api_key=FAKE_KEY_PARSE, image_status="ok")
    finally:
        db.close()

    session = _create_and_upload_paper(env.client, env.ay_id, paper_version_id=env.pv_id)
    sid = session["session_id"]
    task_id = session["task"]["task_id"]

    # 先成功一次，产生 last_valid_result
    valid_body = {
        "schema_version": "1.0",
        "task_id": task_id,
        "answer_layout": "embedded",
        "answer_regions": ["文件1 第2页 下半部答案表"],
        "paper_max": 15,
        "paper_max_ref": "文件1 第1页 卷首共15分",
        "items": [
            _make_d1_item("I001", "第1题"),
            _make_d1_item("I002", "第21题", question_path="第21题", max_points=12, points_ref="文件1 第2页 题21（12分）"),
        ],
        "groups": [],
        "unmatched_questions": [],
        "warnings": [],
    }
    monkeypatch.setattr(
        vs, "_invoke_vision_provider",
        lambda config, sp, up, **kw: (json.dumps(valid_body, ensure_ascii=False), "simulated"),
    )
    prep = env.client.post(f"{API}/sessions/{sid}/prepare", json={"academic_year_id": env.ay_id}).json()
    env.client.post(
        f"{API}/sessions/{sid}/run",
        json={"academic_year_id": env.ay_id, "confirmed": True, "confirm_token": prep["confirm_token"]},
    )
    ok_state = _wait_terminal(env.client, sid, env.ay_id)
    assert ok_state["run"]["status"] == "succeeded"
    saved_ts = ok_state["last_valid_result"]["saved_at"]

    # 1) 超时（且消息含假密钥 → 验证被脱敏）
    monkeypatch.setattr(
        vs, "_invoke_vision_provider",
        lambda *a, **kw: (_ for _ in ()).throw(
            vs.VisionParseError("timeout", f"gateway timeout with {FAKE_KEY_PARSE}")
        ),
    )
    env.client.post(
        f"{API}/sessions/{sid}/run",
        json={"academic_year_id": env.ay_id, "confirmed": True, "confirm_token": prep["confirm_token"]},
    )
    s_to = _wait_terminal(env.client, sid, env.ay_id)
    assert s_to["run"]["status"] == "failed" and s_to["run"]["error_code"] == "timeout"
    assert FAKE_KEY_PARSE not in json.dumps(s_to)
    assert s_to["last_valid_result"]["saved_at"] == saved_ts

    # 2) 截断 JSON
    monkeypatch.setattr(
        vs, "_invoke_vision_provider",
        lambda *a, **kw: ('{"schema_version": "1.0", "items": [', "simulated"),
    )
    env.client.post(
        f"{API}/sessions/{sid}/run",
        json={"academic_year_id": env.ay_id, "confirmed": True, "confirm_token": prep["confirm_token"]},
    )
    s_tr = _wait_terminal(env.client, sid, env.ay_id)
    assert s_tr["run"]["status"] == "failed" and s_tr["run"]["error_code"] == "truncated"
    assert s_tr["last_valid_result"]["saved_at"] == saved_ts

    # 3) 限流 429
    monkeypatch.setattr(
        vs, "_invoke_vision_provider",
        lambda *a, **kw: (_ for _ in ()).throw(vs.VisionParseError("rate_limited", "429 too many requests")),
    )
    env.client.post(
        f"{API}/sessions/{sid}/run",
        json={"academic_year_id": env.ay_id, "confirmed": True, "confirm_token": prep["confirm_token"]},
    )
    s_rl = _wait_terminal(env.client, sid, env.ay_id)
    assert s_rl["run"]["status"] == "failed" and s_rl["run"]["error_code"] == "rate_limited"
    assert s_rl["last_valid_result"]["saved_at"] == saved_ts

    # 4) 注入 confirmed 或携带学生字段的恶意输出被 D1 拒绝
    injected = json.loads(json.dumps(valid_body, ensure_ascii=False))
    injected["items"][0]["status"] = "confirmed"
    injected["student_scores"] = [{"name": "钱甲", "score": 90}]
    monkeypatch.setattr(
        vs, "_invoke_vision_provider",
        lambda *a, **kw: (json.dumps(injected, ensure_ascii=False), "simulated"),
    )
    env.client.post(
        f"{API}/sessions/{sid}/run",
        json={"academic_year_id": env.ay_id, "confirmed": True, "confirm_token": prep["confirm_token"]},
    )
    s_inj = _wait_terminal(env.client, sid, env.ay_id)
    assert s_inj["run"]["status"] == "failed" and s_inj["run"]["error_code"] == "validation_failed"
    assert s_inj["last_valid_result"]["saved_at"] == saved_ts

    # 5) 并发取消（模拟慢响应并验证迟到响应被丢弃）
    started_evt = threading.Event()
    release_evt = threading.Event()

    def _slow_call(*a, **kw):
        started_evt.set()
        release_evt.wait(timeout=3.0)
        new_body = json.loads(json.dumps(valid_body, ensure_ascii=False))
        new_body["warnings"] = ["SHOULD_BE_DISCARDED"]
        return json.dumps(new_body, ensure_ascii=False), "simulated"

    monkeypatch.setattr(vs, "_invoke_vision_provider", _slow_call)
    env.client.post(
        f"{API}/sessions/{sid}/run",
        json={"academic_year_id": env.ay_id, "confirmed": True, "confirm_token": prep["confirm_token"]},
    )
    assert started_evt.wait(timeout=2.0)
    c_res = env.client.post(f"{API}/sessions/{sid}/cancel", json={"academic_year_id": env.ay_id})
    assert c_res.status_code == 200 and c_res.json()["run"]["status"] == "cancelled"
    release_evt.set()
    time.sleep(0.2)
    after_cancel = env.client.get(f"{API}/sessions/{sid}", params={"academic_year_id": env.ay_id}).json()
    assert after_cancel["run"]["status"] == "cancelled"
    assert after_cancel["last_valid_result"]["saved_at"] == saved_ts
    assert "SHOULD_BE_DISCARDED" not in json.dumps(after_cancel, ensure_ascii=False)

    # 5.5) 失败/取消后直接重试成功（无需重新上传文件，更新 last_valid_result）
    retry_body = json.loads(json.dumps(valid_body, ensure_ascii=False))
    retry_body["warnings"] = ["重试成功标记"]
    monkeypatch.setattr(
        vs, "_invoke_vision_provider",
        lambda config, sp, up, **kw: (json.dumps(retry_body, ensure_ascii=False), "simulated"),
    )
    r_retry = env.client.post(
        f"{API}/sessions/{sid}/run",
        json={"academic_year_id": env.ay_id, "confirmed": True, "confirm_token": prep["confirm_token"]},
    )
    assert r_retry.status_code == 200, r_retry.text
    after_retry = _wait_terminal(env.client, sid, env.ay_id)
    assert after_retry["run"]["status"] == "succeeded"
    assert after_retry["last_valid_result"]["payload"]["warnings"] == ["重试成功标记"]

    # 6) 校验数据库中已确认的 WsPaperVersion / WsPaperScoringItem 毫无变化
    db = SessionLocal()
    try:
        pv = db.get(wm.WsPaperVersion, env.pv_id)
        assert pv.status == "confirmed"
        assert pv.revision_counter == 3
        items = (
            db.query(wm.WsPaperScoringItem)
            .filter(wm.WsPaperScoringItem.paper_version_id == env.pv_id)
            .order_by(wm.WsPaperScoringItem.sort_order.asc())
            .all()
        )
        assert [it.review_status for it in items] == ["confirmed", "confirmed"]
        assert [it.confirm_seq for it in items] == [1, 1]
    finally:
        db.close()

    env.client.delete(f"{API}/sessions/{sid}", params={"academic_year_id": env.ay_id})



# ────────────────────── 5. 双协议请求捕获与隐私脱敏证明 ──────────────────────


@pytest.mark.parametrize("provider", ["anthropic", "openai"])
def test_provider_payload_capture_zero_student_data_zero_tools(env, monkeypatch, provider):
    captured: dict = {}

    if provider == "anthropic":
        class _FakeAnthropic:
            def __init__(self, **kwargs):
                captured["init"] = kwargs
                self.messages = self

            def create(self, **kwargs):
                captured["create"] = kwargs
                return SimpleNamespace(
                    stop_reason="end_turn",
                    content=[SimpleNamespace(type="text", text='{"ok": true}')],
                )

            def close(self):
                pass

        monkeypatch.setitem(sys.modules, "anthropic", SimpleNamespace(Anthropic=_FakeAnthropic))
    else:
        class _FakeOpenAI:
            def __init__(self, **kwargs):
                captured["init"] = kwargs
                self.chat = SimpleNamespace(completions=self)

            def create(self, **kwargs):
                captured["create"] = kwargs
                return SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            finish_reason="stop",
                            message=SimpleNamespace(content='{"ok": true}'),
                        )
                    ]
                )

            def close(self):
                pass

        monkeypatch.setitem(sys.modules, "openai", SimpleNamespace(OpenAI=_FakeOpenAI))

    db = SessionLocal()
    try:
        _clear_ai_bindings(db)
        _bind_parse_model(db, name=f"捕获-{provider}", provider=provider, api_key=FAKE_KEY_PARSE, image_status="ok")
    finally:
        db.close()

    session = _create_and_upload_paper(env.client, env.ay_id, paper_version_id=env.pv_id)
    sid = session["session_id"]

    # 直接调用真实 _invoke_vision_provider（仅替身 SDK）验证出站请求形状
    readiness_db = SessionLocal()
    try:
        readiness = vs.get_paper_parse_readiness(readiness_db)
    finally:
        readiness_db.close()

    _, user_parts = vs.build_vision_user_parts(session)
    raw_text, mode = vs._invoke_vision_provider(
        readiness.config, vs.build_vision_system_prompt(), user_parts
    )
    assert mode == "live_provider"
    assert raw_text == '{"ok": true}'

    req_kwargs = captured["create"]
    # 严禁 tools / tool_choice
    assert "tools" not in req_kwargs
    assert "tool_choice" not in req_kwargs

    serialized = json.dumps(req_kwargs, ensure_ascii=False)
    # 严禁包含任何学生信息、学号、成绩、作答、档案谈话或 API 密钥
    forbidden = [
        "钱甲",
        "钱乙",
        "2049D5-01",
        "2049D5-02",
        "88.5",
        "B_STUDENT_ANSWER_SECRET",
        "保密谈话内容-绝不外发-XYZ777",
        FAKE_KEY_PARSE,
    ]
    for token in forbidden:
        assert token not in serialized, f"出站请求泄露敏感数据：{token}"

    # 必须包含防提示词注入约束
    assert "不可信" in serialized
    assert "confirmed" in serialized

    env.client.delete(f"{API}/sessions/{sid}", params={"academic_year_id": env.ay_id})


def test_deid_warnings_gate_blocks_until_acknowledged(env, monkeypatch):
    """纯数字列名/疑似学生姓名触发 deid_warnings：未确认排查时 422 拦截，显式确认后可继续。"""
    db = SessionLocal()
    try:
        _clear_ai_bindings(db)
        _bind_parse_model(db, name="脱敏门控模型", provider="openai", api_key=FAKE_KEY_PARSE, image_status="ok")
    finally:
        db.close()

    session = _create_and_upload_paper(
        env.client, env.ay_id, columns=[{"source_label": "钱甲"}, {"source_label": "1"}]
    )
    sid = session["session_id"]
    assert len(session["deid_warnings"]) >= 2

    prep = env.client.post(f"{API}/sessions/{sid}/prepare", json={"academic_year_id": env.ay_id}).json()
    assert len(prep["deid_warnings"]) >= 2

    blocked = env.client.post(
        f"{API}/sessions/{sid}/run",
        json={
            "academic_year_id": env.ay_id,
            "confirmed": True,
            "confirm_token": prep["confirm_token"],
            "acknowledge_deid_warnings": False,
        },
    )
    assert blocked.status_code == 422
    assert "deid_warnings" in blocked.json()

    valid_body = {
        "schema_version": "1.0",
        "task_id": session["task"]["task_id"],
        "answer_layout": "none",
        "answer_regions": [],
        "paper_max": None,
        "paper_max_ref": None,
        "items": [
            _make_d1_item(
                "I001", "钱甲", max_points=None, points_source=None, points_ref=None,
                points_evidence=None, reference_answer=None, answer_ref=None,
                status="review", issues=["待核查表头"],
            ),
            _make_d1_item(
                "I002", "1", max_points=None, points_source=None, points_ref=None,
                points_evidence=None, reference_answer=None, answer_ref=None,
                status="review", issues=["待核查表头"],
            ),
        ],
        "groups": [],
        "unmatched_questions": [],
        "warnings": [],
    }
    monkeypatch.setattr(
        vs, "_invoke_vision_provider",
        lambda config, sp, up, **kw: (json.dumps(valid_body, ensure_ascii=False), "simulated"),
    )
    allowed = env.client.post(
        f"{API}/sessions/{sid}/run",
        json={
            "academic_year_id": env.ay_id,
            "confirmed": True,
            "confirm_token": prep["confirm_token"],
            "acknowledge_deid_warnings": True,
        },
    )
    assert allowed.status_code == 200, allowed.text
    final = _wait_terminal(env.client, sid, env.ay_id)
    assert final["run"]["status"] == "succeeded"
    env.client.delete(f"{API}/sessions/{sid}", params={"academic_year_id": env.ay_id})


@pytest.mark.parametrize("provider", ["anthropic", "openai"])
def test_provider_truncation_stop_reason_classified(monkeypatch, provider):
    """直接校验双协议截断终止原因（max_tokens / length）分类为 truncated。"""
    from app.chat.config import ChatConfig

    if provider == "anthropic":
        class _FakeAnthropic:
            def __init__(self, **kwargs):
                self.messages = self

            def create(self, **kwargs):
                return SimpleNamespace(
                    stop_reason="max_tokens",
                    content=[SimpleNamespace(type="text", text='{"partial":')],
                )

            def close(self):
                pass

        monkeypatch.setitem(sys.modules, "anthropic", SimpleNamespace(Anthropic=_FakeAnthropic))
    else:
        class _FakeOpenAI:
            def __init__(self, **kwargs):
                self.chat = SimpleNamespace(completions=self)

            def create(self, **kwargs):
                return SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            finish_reason="length",
                            message=SimpleNamespace(content='{"partial":'),
                        )
                    ]
                )

            def close(self):
                pass

        monkeypatch.setitem(sys.modules, "openai", SimpleNamespace(OpenAI=_FakeOpenAI))

    cfg = ChatConfig(
        provider=provider,
        api_key=FAKE_KEY_PARSE,
        base_url="https://vision.example.invalid/v1",
        model="vision-trunc-v1",
        max_tokens=1024,
    )
    with pytest.raises(vs.VisionParseError) as exc_info:
        vs._invoke_vision_provider(cfg, "sys", [{"type": "text", "text": "hi"}])
    assert exc_info.value.code == "truncated"


# ────────────────────── 6. PR #46 审核整改回归用例 ──────────────────────


def test_decimal_scores_serialized_without_provider_error(env, monkeypatch):
    """[P1 回归] 模型返回浮点格式分值（15.0 / 3.5 / 11.5，解析为 Decimal）可正常落盘并成功。"""
    payload = {
        "schema_version": "1.0",
        "task_id": "PLACEHOLDER",
        "answer_layout": "embedded",
        "answer_regions": ["文件1 第2页 下半部答案表"],
        "paper_max": 15.0,
        "paper_max_ref": "文件1 第1页 卷首共15.0分",
        "items": [
            _make_d1_item("I001", "第1题", max_points=3.5, points_ref="文件1 第1页 第1题（3.5分）"),
            _make_d1_item(
                "I002", "第21题",
                question_path="第21题",
                question_ref="文件1 第2页 上半部第21题",
                kind="计算",
                max_points=11.5,
                points_ref="文件1 第2页 上半部第21题（11.5分）",
                reference_answer="4.0 m/s",
                answer_ref="文件1 第2页 下半部答案表第21题",
                primary_topic="机械能守恒定律",
            ),
        ],
        "groups": [],
        "unmatched_questions": [],
        "warnings": [],
    }
    res = _run_scenario(env, monkeypatch, payload)
    assert res["run"]["status"] == "succeeded", res["run"]
    assert res["last_valid_result"]["payload"]["paper_max"] == 15.0
    assert [it["max_points"] for it in res["last_valid_result"]["payload"]["items"]] == [3.5, 11.5]
    assert res["last_valid_result"]["verifiable_total"] is True
    assert res["last_valid_result"]["verified_total"] == 15.0


def test_oversized_pdf_dimensions_bounded_before_render(monkeypatch):
    """[P1 回归] 超大页面尺寸 PDF 渲染前严格限幅，不被 0.25 下限突破；极端长宽比直接拒绝。"""
    recorded_scales: list[float] = []

    class _FakeBitmap:
        def __init__(self, w: int, h: int):
            self._img = Image.new("RGB", (max(1, w), max(1, h)), (255, 255, 255))

        def to_pil(self):
            return self._img.copy()

        def close(self):
            self._img.close()

    class _FakePage:
        def __init__(self, pw: float, ph: float):
            self._pw = pw
            self._ph = ph

        def get_size(self):
            return (self._pw, self._ph)

        def render(self, *, scale: float):
            recorded_scales.append(scale)
            return _FakeBitmap(int(round(self._pw * scale)), int(round(self._ph * scale)))

        def close(self):
            pass

    class _FakePdfDoc:
        def __init__(self, pages):
            self._pages = pages

        def __len__(self):
            return len(self._pages)

        def __getitem__(self, idx):
            return self._pages[idx]

        def close(self):
            pass

    # 1) 40,000 × 40,000 pt 页面：scale 必须 <= MAX_RENDER_EDGE / 40000（约 0.0512），绝非 0.25
    monkeypatch.setitem(
        sys.modules,
        "pypdfium2",
        SimpleNamespace(PdfDocument=lambda raw: _FakePdfDoc([_FakePage(40000.0, 40000.0)])),
    )
    rendered = mat._render_pdf_bytes(b"%PDF-1.4\nfake", existing_page_count=0)
    assert len(rendered) == 1
    assert recorded_scales[0] <= mat.MAX_RENDER_EDGE / 40000.0 + 1e-9
    assert recorded_scales[0] < 0.1
    _, w, h = rendered[0]
    assert w <= mat.MAX_RENDER_EDGE and h <= mat.MAX_RENDER_EDGE

    # 2) 极端长宽比（1,000,000 × 10 pt）：缩放后高度 < 1px，必须在调用 render 前 422 拒绝
    recorded_scales.clear()
    monkeypatch.setitem(
        sys.modules,
        "pypdfium2",
        SimpleNamespace(PdfDocument=lambda raw: _FakePdfDoc([_FakePage(1_000_000.0, 10.0)])),
    )
    with pytest.raises(mat.InvalidScopeParam):
        mat._render_pdf_bytes(b"%PDF-1.4\nfake", existing_page_count=0)
    assert recorded_scales == []


def test_concurrent_run_invokes_model_once_and_conflicts_second(env, monkeypatch):
    """[P1 回归] 两个并发 /run 请求：仅调用一次视觉模型，另一请求返回 409 冲突。"""
    from concurrent.futures import ThreadPoolExecutor

    db = SessionLocal()
    try:
        _clear_ai_bindings(db)
        _bind_parse_model(db, name="并发测试视觉模型", provider="openai", api_key=FAKE_KEY_PARSE, image_status="ok")
    finally:
        db.close()

    session = _create_and_upload_paper(env.client, env.ay_id)
    sid = session["session_id"]
    task_id = session["task"]["task_id"]
    prep = env.client.post(f"{API}/sessions/{sid}/prepare", json={"academic_year_id": env.ay_id}).json()

    valid_body = {
        "schema_version": "1.0",
        "task_id": task_id,
        "answer_layout": "none",
        "answer_regions": [],
        "paper_max": 15.0,
        "paper_max_ref": "文件1 第1页 卷首共15分",
        "items": [
            _make_d1_item("I001", "第1题", reference_answer=None, answer_ref=None),
            _make_d1_item(
                "I002", "第21题", question_path="第21题", max_points=12.0,
                points_ref="文件1 第2页 题21（12分）", reference_answer=None, answer_ref=None,
            ),
        ],
        "groups": [],
        "unmatched_questions": [],
        "warnings": [],
    }
    call_count = 0
    call_lock = threading.Lock()
    release_evt = threading.Event()
    started_evt = threading.Event()

    def _blocking_provider(*a, **kw):
        nonlocal call_count
        with call_lock:
            call_count += 1
        started_evt.set()
        release_evt.wait(timeout=3.0)
        return json.dumps(valid_body, ensure_ascii=False), "simulated"

    monkeypatch.setattr(vs, "_invoke_vision_provider", _blocking_provider)

    barrier = threading.Barrier(2)

    def _fire_run():
        barrier.wait(timeout=3.0)
        return env.client.post(
            f"{API}/sessions/{sid}/run",
            json={"academic_year_id": env.ay_id, "confirmed": True, "confirm_token": prep["confirm_token"]},
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_fire_run)
        f2 = pool.submit(_fire_run)
        r1 = f1.result(timeout=5.0)
        r2 = f2.result(timeout=5.0)

    statuses = sorted([r1.status_code, r2.status_code])
    assert statuses == [200, 409], [(r1.status_code, r1.text), (r2.status_code, r2.text)]
    conflict_resp = r1 if r1.status_code == 409 else r2
    assert conflict_resp.json()["error"] == "link_version_conflict"

    assert started_evt.wait(timeout=2.0)
    release_evt.set()
    final = _wait_terminal(env.client, sid, env.ay_id)
    assert final["run"]["status"] == "succeeded"
    assert call_count == 1

    # [P2 回归] /prepare 不会覆盖已完成的 run 状态与 last_valid_result
    prep_after = env.client.post(f"{API}/sessions/{sid}/prepare", json={"academic_year_id": env.ay_id})
    assert prep_after.status_code == 200
    after_state = env.client.get(f"{API}/sessions/{sid}", params={"academic_year_id": env.ay_id}).json()
    assert after_state["run"]["status"] == "succeeded"
    assert after_state["last_valid_result"] is not None

    env.client.delete(f"{API}/sessions/{sid}", params={"academic_year_id": env.ay_id})


def test_historical_academic_year_preview_url_loads_without_extra_params(env):
    """[P2 回归] 历史学年会话的 image_url 自带 academic_year_id，直接访问即可 200 预览。"""
    session = _create_and_upload_paper(env.client, env.other_ay_id)
    sid = session["session_id"]
    p1 = session["pages"][0]
    assert f"academic_year_id={env.other_ay_id}" in p1["image_url"]
    img_resp = env.client.get(p1["image_url"])
    assert img_resp.status_code == 200, img_resp.text
    assert img_resp.headers["content-type"] == "image/png"
    env.client.delete(f"{API}/sessions/{sid}", params={"academic_year_id": env.other_ay_id})


def test_cancel_interleaved_during_start_preserves_old_candidate(env, monkeypatch):
    """[P2 回归] 启动已写盘 running、尚未登记 _ACTIVE_RUNS 时交错发起 /cancel：
    取消成功后放行模拟模型响应，状态仍保持 cancelled 且旧有效候选不被替换。"""
    db = SessionLocal()
    try:
        _clear_ai_bindings(db)
        _bind_parse_model(db, name="交错取消测试模型", provider="openai", api_key=FAKE_KEY_PARSE, image_status="ok")
    finally:
        db.close()

    session = _create_and_upload_paper(env.client, env.ay_id)
    sid = session["session_id"]
    task_id = session["task"]["task_id"]
    prep = env.client.post(f"{API}/sessions/{sid}/prepare", json={"academic_year_id": env.ay_id}).json()

    base_payload = {
        "schema_version": "1.0",
        "task_id": task_id,
        "answer_layout": "none",
        "answer_regions": [],
        "paper_max": 15.0,
        "paper_max_ref": "文件1 第1页 卷首共15分",
        "items": [
            _make_d1_item("I001", "第1题", reference_answer=None, answer_ref=None),
            _make_d1_item(
                "I002", "第21题", question_path="第21题", max_points=12.0,
                points_ref="文件1 第2页 题21（12分）", reference_answer=None, answer_ref=None,
            ),
        ],
        "groups": [],
        "unmatched_questions": [],
        "warnings": ["OLD_VALID_CANDIDATE"],
    }

    # 1) 先成功一次，产生旧有效候选
    monkeypatch.setattr(
        vs,
        "_invoke_vision_provider",
        lambda *a, **kw: (json.dumps(base_payload, ensure_ascii=False), "simulated"),
    )
    r_first = env.client.post(
        f"{API}/sessions/{sid}/run",
        json={"academic_year_id": env.ay_id, "confirmed": True, "confirm_token": prep["confirm_token"]},
    )
    assert r_first.status_code == 200, r_first.text
    first_done = _wait_terminal(env.client, sid, env.ay_id)
    assert first_done["run"]["status"] == "succeeded"
    old_saved_at = first_done["last_valid_result"]["saved_at"]

    # 2) 第二次 /run：在 save_session(running) 后、_ACTIVE_RUNS 登记前用同步屏障触发 /cancel
    start_saved_running = threading.Barrier(2)
    cancel_entered = threading.Event()
    release_provider = threading.Event()
    worker_finished = threading.Event()

    orig_save = vs.save_session
    armed = {"once": True}

    def _hooked_save(s_id, data):
        out = orig_save(s_id, data)
        if armed["once"] and s_id == sid and data.get("run", {}).get("status") == "running":
            armed["once"] = False
            start_saved_running.wait(timeout=3.0)
            # 等取消线程进入 cancel_parse_run（阻塞在会话锁上）再继续登记 _ACTIVE_RUNS
            cancel_entered.wait(timeout=2.0)
            time.sleep(0.05)
        return out

    monkeypatch.setattr(vs, "save_session", _hooked_save)

    new_payload = json.loads(json.dumps(base_payload, ensure_ascii=False))
    new_payload["warnings"] = ["NEW_SHOULD_BE_DISCARDED"]

    def _delayed_provider(*a, **kw):
        try:
            release_provider.wait(timeout=3.0)
            return json.dumps(new_payload, ensure_ascii=False), "simulated"
        finally:
            worker_finished.set()

    monkeypatch.setattr(vs, "_invoke_vision_provider", _delayed_provider)

    cancel_result: dict = {}

    def _cancel_thread():
        start_saved_running.wait(timeout=3.0)
        cancel_entered.set()
        resp = env.client.post(f"{API}/sessions/{sid}/cancel", json={"academic_year_id": env.ay_id})
        cancel_result["status_code"] = resp.status_code
        cancel_result["body"] = resp.json()

    t_cancel = threading.Thread(target=_cancel_thread, daemon=True)
    t_cancel.start()

    r_second = env.client.post(
        f"{API}/sessions/{sid}/run",
        json={"academic_year_id": env.ay_id, "confirmed": True, "confirm_token": prep["confirm_token"]},
    )
    assert r_second.status_code == 200, r_second.text
    t_cancel.join(timeout=5.0)
    assert cancel_result.get("status_code") == 200
    assert cancel_result["body"]["run"]["status"] == "cancelled"

    # 放行模拟模型响应并等待后台线程收尾
    release_provider.set()
    worker_finished.wait(timeout=3.0)
    time.sleep(0.15)

    final_state = env.client.get(f"{API}/sessions/{sid}", params={"academic_year_id": env.ay_id}).json()
    assert final_state["run"]["status"] == "cancelled", final_state["run"]
    assert final_state["last_valid_result"]["saved_at"] == old_saved_at
    assert final_state["last_valid_result"]["payload"]["warnings"] == ["OLD_VALID_CANDIDATE"]
    assert "NEW_SHOULD_BE_DISCARDED" not in json.dumps(final_state, ensure_ascii=False)

    env.client.delete(f"{API}/sessions/{sid}", params={"academic_year_id": env.ay_id})
