"""B5 report audiences and scoped student evidence, using only synthetic rows."""

import json

import pytest

from .test_p2_c3_report import p1b1_seed, p2c3_seed  # noqa: F401


@pytest.fixture
def report_sample(p2c3_seed):
    from app.db.models import SessionLocal
    from app.db.workspace_models import ScoreFact, WsStudentNote

    s = p2c3_seed.seed
    with SessionLocal() as db:
        report_noise = ScoreFact(
            data_domain="teaching", academic_year_id=s.ay_id, class_ref_id=s.t6_id,
            identity_id=s.jia_t_id, exam_name="试卷涉及另一位演示同学", subject="物理",
            score=None, grade_score=55, grade_percentile=0.1, xueji_rank=1,
            source="内部来源",
        )
        private = WsStudentNote(
            data_domain="teaching", person_id=s.jia_t_id,
            date=p2c3_seed.today, category="谈话",
            content="同学信息：演示同学代号", follow_up="私密跟进信息",
            subject_scope="物理",
        )
        other_subject = WsStudentNote(
            data_domain="teaching", person_id=s.jia_t_id,
            date=p2c3_seed.today, category="谈话", subject_scope="化学",
            content="其他学科私密记录",
        )
        db.add_all([report_noise, private, other_subject])
        db.commit()
        yield s
        db.delete(report_noise)
        db.delete(private)
        db.delete(other_subject)
        db.commit()


def get_report(client, mode, endpoint, pid, ay, **scope):
    return client.get(
        f"/api/v1/{mode}/diagnosis/{endpoint}",
        params={"person_id": pid, "academic_year_id": ay, **scope},
    )


@pytest.mark.parametrize("mode", ["homeroom", "teaching"])
def test_parent_report_allowlist_and_no_private_sources(client, report_sample, monkeypatch, mode):
    from app.diagnosis import report

    def private_read(*args, **kwargs):
        pytest.fail("parent report must not read teacher diagnostics or observations")

    monkeypatch.setattr(report, "student_features", private_read)
    monkeypatch.setattr(report, "_teacher_observations", private_read)
    s = report_sample
    pid = s.jia_t_id if mode == "teaching" else s.jia_h_id
    response = get_report(client, mode, "parent-report", pid, s.ay_id, audience="teacher")
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "private, no-store"
    body = response.json()
    assert set(body) == {"audience", "name", "as_of", "exams", "homework", "suggestions"}
    assert body["audience"] == "parent"
    assert 1 <= len(body["exams"]) <= 3
    assert set(body["homework"]) == {"days", "recorded_batches", "missing_batches"}
    assert body["homework"]["recorded_batches"] >= body["homework"]["missing_batches"]
    for exam in body["exams"]:
        assert set(exam) == {"date", "subjects"}
        for row in exam["subjects"]:
            assert set(row) == {"subject", "score", "grade_score", "recorded"}
            if mode == "teaching":
                assert row["subject"] == "物理"
    if mode == "teaching":
        assert any(
            row == {"subject": "物理", "score": None, "grade_score": None, "recorded": False}
            for exam in body["exams"] for row in exam["subjects"]
        )
    output = json.dumps(body, ensure_ascii=False)
    for private in ("另一位演示同学", "演示同学代号", "私密跟进信息", "内部来源", "秦乙", "main_type"):
        assert private not in output


@pytest.mark.parametrize("endpoint", ["parent-report", "profile-attention", "report"])
def test_direct_report_requests_respect_scope(client, p2c3_seed, endpoint):
    s = p2c3_seed.seed
    for mode, pid, scope in (
        ("homeroom", s.jia_t_id, {}),
        ("homeroom", s.jia_h_id, {"class_id": s.h9_id}),
        ("teaching", s.jia_h_id, {}),
        ("teaching", s.wu_t_id, {"teaching_class_id": s.t6_id}),
    ):
        res = get_report(client, mode, endpoint, pid, s.ay_id, **scope)
        assert res.status_code == 404, res.text
        assert res.json()["error"] == "resource_out_of_scope"

    wrong_subject = get_report(
        client, "teaching", endpoint, s.jia_t_id, s.ay_id,
        teaching_class_id=s.t6_id, subject="化学",
    )
    assert wrong_subject.status_code == 422, wrong_subject.text


def test_direct_parent_report_requires_login_when_enabled(client, p2c3_seed, monkeypatch):
    monkeypatch.setenv("APP_PASSWORD", "synthetic-b5-test-password")
    s = p2c3_seed.seed
    res = get_report(client, "homeroom", "parent-report", s.jia_h_id, s.ay_id)
    assert res.status_code == 401


def test_teacher_report_cites_valid_records_and_keeps_subject_scope(client, report_sample):
    s = report_sample
    teacher = get_report(client, "teaching", "report", s.jia_t_id, s.ay_id)
    assert teacher.status_code == 200, teacher.text
    body = teacher.json()
    evidence = body["evidence"]
    assert evidence["scope"]["subject"] == "物理"
    assert evidence["check_questions"]
    assert {row["label"] for exam in evidence["exams"] for row in exam["rows"]} == {"物理"}
    for exam in evidence["exams"]:
        assert exam["valid_rows"] <= exam["total_rows"]
        assert exam["exam_key"]
    assert any(row["source"] == "内部来源" and row["grade_score"] is None
               for exam in evidence["exams"] for row in exam["rows"])
    assert "同学信息：演示同学代号" in [item["content"] for item in body["teacher_observations"]["items"]]
    assert "其他学科私密记录" not in json.dumps(body, ensure_ascii=False)


def test_profile_attention_reuses_queue_and_last_measure(client, report_sample):
    s = report_sample
    res = get_report(client, "teaching", "profile-attention", s.jia_t_id, s.ay_id)
    assert res.status_code == 200, res.text
    result = res.json()
    assert result["last_measure"]["text"] == "私密跟进信息"
    assert result["follow_up_summary"]["open_record_count"] > 0
    queue = client.get(
        "/api/v1/teaching/diagnosis/attention-queue", params={"academic_year_id": s.ay_id}
    ).json()
    item = next(row for row in queue["items"] if row["person_id"] == s.jia_t_id)
    assert result["sources"] == item["sources"]
    assert result["next_step"] == item["next_step"]
    assert result["anchor_exam"] == queue["anchor_exam"]


def test_parent_report_has_empty_state(client, p1b1_seed):
    s = p1b1_seed.seed
    response = get_report(client, "homeroom", "parent-report", p1b1_seed.ren_h_id, s.ay_id)
    assert response.status_code == 200, response.text
    assert response.json()["exams"] == []
    assert response.json()["suggestions"] == []
