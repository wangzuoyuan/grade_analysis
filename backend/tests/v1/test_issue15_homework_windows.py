"""C2/#15 验收：统一作业应交分母与窗口、相关性移入教研详情。

- 验收 1（近 7/30 天窗口并列）：次数、机会数、比例、最近记录日期按批计算；
  空周不作全交（无登记 registered=false + rate=null 与零缺交 rate=0.0 分开）；
  请假豁免不计入分子分母。
- 验收 2（窗口重叠）：两次考前窗口有交集时 timeline 点标注截断与重叠批次，
  重叠批次不重复计入提交率分母。
- 验收 3（因果排名取消）：AI 工具 homework_grade_correlation 不再输出
  subject_correlation 因果排序，附观察性限制说明。
"""

import json
from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest


# ── 预警窗口统计（homeroom 域，沿用 v1_seed 名册） ──────────────────────────

def _batch(client, seed, day, rows, subject="物理"):
    """detailed 登记一批：rows = [(name, status)]。快照写全班名册，
    名单内无行学生按既有口径默认已交。"""
    p = client.post("/api/v1/homework/preview", json={
        "mode": "homeroom",
        "class_id": seed.h6_id,
        "academic_year_id": seed.ay_id,
        "subject": subject,
        "homework_type": "默写",
        "assigned_date": day,
        "input": {"kind": "detailed",
                  "rows": [{"name_or_alias": n, "status": s} for n, s in rows]},
    })
    assert p.status_code == 200, p.text
    c = client.post("/api/v1/homework/confirm", json={"token": p.json()["token"]})
    assert c.status_code == 200, c.text


def _warnings(client, seed, **extra):
    resp = client.get("/api/v1/homework/warnings", params={
        "mode": "homeroom", "class_id": seed.h6_id, "min_missing": 1, **extra,
    })
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest.fixture(scope="module")
def window_world(client, v1_seed):
    """批次轴（anchor = 2025-10-12；近 7 天 = 10-06～10-12，近 30 天 = 09-13～10-12）：

    - 09-05 仅缺交历史批次（expected 空快照），丁（已退班，不在名册）缺交
    - 09-08 甲缺、丙缺（30 天窗外 → 只进全期计数）
    - 09-20 甲交、乙缺
    - 10-06 甲交、乙缺；10-08 甲乙交；10-10 甲请假；10-12 甲乙交
    新批次快照 = 当前全班名册（不含退班的丁）→ 丁窗口内零登记。
    """
    from app.db import workspace_models as wm
    from app.db.models import SessionLocal
    db = SessionLocal()
    ding = wm.WsStudentIdentity(data_domain="homeroom", display_name="秦丁")
    db.add(ding)
    db.flush()
    legacy = wm.HomeworkAssignment(
        data_domain="homeroom", class_ref_id=v1_seed.h6_id,
        academic_year_id=v1_seed.ay_id, subject="物理", homework_type="legacy",
        assigned_date=date(2025, 9, 5), batch_token="issue15-legacy-ding",
        expected_members_json="[]")
    db.add(legacy)
    db.flush()
    db.add(wm.HomeworkSubmission(
        assignment_id=legacy.id, person_id=ding.id,
        submission_status="missing"))
    ding_id = ding.id
    db.commit()
    db.close()
    _batch(client, v1_seed, "2025-09-08", [("秦甲", "missing"), ("秦丙", "missing")])
    _batch(client, v1_seed, "2025-09-20", [("秦甲", "submitted"), ("秦乙", "missing")])
    _batch(client, v1_seed, "2025-10-06", [("秦甲", "submitted"), ("秦乙", "missing")])
    _batch(client, v1_seed, "2025-10-08", [("秦甲", "submitted"), ("秦乙", "submitted")])
    _batch(client, v1_seed, "2025-10-10", [("秦甲", "excused")])
    _batch(client, v1_seed, "2025-10-12", [("秦甲", "submitted"), ("秦乙", "submitted")])
    return SimpleNamespace(**vars(v1_seed), ding_id=ding_id)


def test_acceptance1_counts_and_rates_are_paired(client, window_world):
    """验收 1：7/30 天次数、机会数、比例、最近记录日期并列且按批计算。"""
    body = _warnings(client, window_world)
    assert body["window_note"]
    assert "按批" in body["window_note"] and "无登记" in body["window_note"]
    by_id = {s["person_id"]: s for s in body["students"]}

    # 乙：近 7 天 1 缺/4 机会（10-06/08/10/12，缺 10-06），近 30 天 2 缺/5 机会。
    yi = by_id[window_world.yi_h_id]
    assert yi["missing_count"] == 2
    assert yi["recent_7d"]["missing_count"] == 1
    assert yi["recent_7d"]["opportunities"] == 4
    assert yi["recent_7d"]["missing_rate"] == 0.25
    assert yi["recent_7d"]["last_record_date"] == "2025-10-12"
    assert yi["recent_30d"]["missing_count"] == 2
    assert yi["recent_30d"]["opportunities"] == 5
    assert yi["recent_30d"]["missing_rate"] == 0.4

    # 甲：缺交都在 30 天窗外（09-08）→ 全期 1 次进名单，窗口内零缺交。
    jia = by_id[window_world.jia_h_id]
    assert jia["missing_count"] == 1
    assert jia["recent_7d"]["missing_count"] == 0
    assert jia["recent_7d"]["opportunities"] == 3
    assert jia["recent_7d"]["missing_rate"] == 0.0
    assert jia["recent_7d"]["registered"] is True
    assert jia["recent_30d"]["missing_rate"] == 0.0


def test_acceptance1_unregistered_is_not_full_submission(client, window_world):
    """验收 1：无登记与零缺交分开——空周不作全交。

    丁已退班（仅 09-05 仅缺交历史批次缺交、进名单），窗口内批次快照不含
    退班学生 → 丁近 7/30 天零登记：registered=false、缺交率 null，
    绝不显示成「全交（率 0）」。"""
    body = _warnings(client, window_world)
    ding = next(s for s in body["students"] if s["person_id"] == window_world.ding_id)
    assert ding["missing_count"] == 1
    for win in ("recent_7d", "recent_30d"):
        assert ding[win]["registered"] is False
        assert ding[win]["opportunities"] == 0
        assert ding[win]["missing_rate"] is None
        assert ding[win]["last_record_date"] is None


def test_acceptance2_excused_and_left_roster_never_expand_denominator(client, window_world):
    """验收 2：豁免与退出名单不扩大分母。

    - 10-10 甲请假批次不计入甲的机会数（3 批不是 4 批）；
    - 乙丙在该批次按全班快照默认已交，各自机会数不受甲请假影响；
    - 退班学生丁不在任何新批次快照，分母不因历史名单扩大。"""
    body = _warnings(client, window_world)
    by_id = {s["person_id"]: s for s in body["students"]}
    assert by_id[window_world.jia_h_id]["recent_7d"]["opportunities"] == 3
    assert by_id[window_world.yi_h_id]["recent_7d"]["opportunities"] == 4
    assert by_id[window_world.bing_h_id]["recent_7d"]["opportunities"] == 4
    assert by_id[window_world.bing_h_id]["recent_7d"]["missing_rate"] == 0.0


# ── 个人纵向分析：考前窗口截断与重叠批次（teaching 域合成班） ────────────────

@pytest.fixture
def overlap_world(v1_seed, db_session):
    """两场考试间隔 14 天（< 30 天窗口），每场前 10 天各 10 个批次。"""
    from app.core.context import WorkspaceContext
    from app.db import workspace_models as wm

    ay = wm.AcademicYear(name='重叠合成-' + uuid4().hex[:10],
                         start_date=date(2025, 9, 1), end_date=date(2026, 8, 31))
    db_session.add(ay)
    db_session.flush()
    cls = wm.TeachingClass(academic_year_id=ay.id, subject='物理', grade=2, label='重叠合成班')
    db_session.add(cls)
    db_session.flush()
    people = []
    for i in range(2):
        person = wm.WsStudentIdentity(data_domain='teaching', display_name=f'重叠学生{chr(65+i)}')
        db_session.add(person)
        db_session.flush()
        people.append(person.id)
        db_session.add(wm.TeachingClassMember(
            teaching_class_id=cls.id, identity_id=person.id, valid_from=date(2025, 9, 1)))
    exams = []
    for i, day in enumerate((date(2025, 10, 7), date(2025, 10, 21))):
        db_session.add(wm.TeachingExamScope(
            academic_year_id=ay.id, grade=2, subject='物理',
            exam_name=f'重叠测评{i+1}', exam_date=day))
        db_session.flush()
        for pid in people:
            db_session.add(wm.ScoreFact(
                data_domain='teaching', academic_year_id=ay.id, class_ref_id=cls.id,
                identity_id=pid, exam_name=f'重叠测评{i+1}', exam_date=day,
                subject='物理', score=80.0, grade_score=60.0 + i * 5,
                grade_percentile=.5, teaching_exam_id=None))
        for k in range(10):
            batch = wm.HomeworkAssignment(
                data_domain='teaching', academic_year_id=ay.id, class_ref_id=cls.id,
                subject='物理', homework_type='重叠练习',
                assigned_date=day - __import__('datetime').timedelta(days=10 - k),
                batch_token=uuid4().hex, expected_members_json=json.dumps(people))
            db_session.add(batch)
            db_session.flush()
            for pid in people:
                db_session.add(wm.HomeworkSubmission(
                    assignment_id=batch.id, person_id=pid, submission_status='submitted'))
    db_session.commit()
    ctx = WorkspaceContext(teacher_id=1, mode='teaching', data_domain='teaching',
        academic_year_id=ay.id, class_ids=(cls.id,), subject='物理',
        member_person_ids=tuple(people), as_of=date(2026, 10, 17))
    return SimpleNamespace(db=db_session, ay=ay.id, cls=cls, pids=people, ctx=ctx)


def _hw_get(client, w, **extra):
    params = {'academic_year_id': w.ay, 'teaching_class_id': w.cls.id, **extra}
    resp = client.get('/api/v1/teaching/diagnosis/homework-students', params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_acceptance2_overlap_batches_disclosed_not_double_counted(client, overlap_world):
    """验收 2：两次 30 天窗口有交集时显示重叠批次，且不重复计入分母。

    第二场（10-21）理论窗口 [09-21, 10-21) 与首场窗口 [09-27, 10-07) 交集
    为 [09-21, 10-07)：实际窗口从上一场次日（10-08）截断，重叠应交批次
    按人按批统计（overlap_batches），日期范围单独返回，第二场分母仍是本场
    前 10 批（不翻倍）。"""
    data = _hw_get(client, overlap_world, window_days=30, window_mode='fixed')
    points = data['students'][0]['timeline']
    first, second = points[0], points[1]
    assert first['window_truncated'] is False and first['overlap_batches'] == 0
    assert second['window_truncated'] is True
    assert second['window_start'] == '2025-10-08'
    assert second['window_start_untruncated'] == '2025-09-21'
    # 首场全部 10 批（布置日 09-27～10-06）落在重叠区 [09-21, 10-07)，
    # 两名学生都在每批应交名单内 → 各自按批计 10。
    assert second['overlap_batches'] == 10
    assert second['overlap_first_date'] == '2025-09-27'
    assert second['overlap_last_date'] == '2025-10-06'
    # 截断生效：第二场分母只含本场前 10 批（每人 10 份），不是 20 份。
    assert second['homework']['eligible'] == 10
    assert any('重叠' in c or '截断' in c for c in data['students'][0]['caveats'])


def test_acceptance2_between_exams_never_marks_truncation(client, overlap_world):
    """区间口径（between_exams）窗口天然不重叠：恒不标注截断。"""
    data = _hw_get(client, overlap_world, window_mode='between_exams')
    for point in data['students'][0]['timeline']:
        assert point['window_truncated'] is False
        assert point['overlap_batches'] == 0


@pytest.fixture
def overlap_mixed_world(v1_seed, db_session):
    """同日多批 + 部分学生应交 + 分母未知批次 + 行状态差异的截断场景。

    考试 A=10-07、B=10-21（间隔 14 < 30）：第二场理论窗口 [09-21, 10-21)，
    重叠区 [09-21, 10-07)。重叠区批次（含同日多批与四种行状态）：
    - 09-25 a1 [甲,乙] 都已交 → 各 +1
    - 09-25 a2 [甲,乙] 甲请假（excused）、乙已交 → 按天映射甲同日两批
      （a1/a2）都按请假处理 → 甲 0、乙 +2
    - 09-28 b1 [甲,乙] 都已交 → 各 +1（「忘带」属 forgot 词，不进按天
      attendance 传播，b1 不受 b2 影响）；09-28 b2 [甲] 甲已交但注记
      「忘带」→ 甲 0（不计分子分母）
    - 10-01 c1 [甲] 甲无行 = 默认已交 → 甲 +1
    - 10-01 legacy 空快照 → 分母未知，谁都不算
    - 10-03 c2 [甲,乙] 甲纯缺交（有效应交）、乙已交 → 各 +1
    → 甲 overlap_batches=3（09-28～10-03），乙 =4（09-25～10-03）。
    截断窗口 [10-08, 10-21) 内 10-11 两批 [甲,乙] → 每人 eligible=2。"""
    import json
    from datetime import timedelta
    from app.core.context import WorkspaceContext
    from app.db import workspace_models as wm

    ay = wm.AcademicYear(name='混排截断-' + uuid4().hex[:10],
                         start_date=date(2025, 9, 1), end_date=date(2026, 8, 31))
    db_session.add(ay)
    db_session.flush()
    cls = wm.TeachingClass(academic_year_id=ay.id, subject='物理', grade=2, label='混排截断班')
    db_session.add(cls)
    db_session.flush()
    people = []
    for i in range(2):
        person = wm.WsStudentIdentity(data_domain='teaching', display_name=f'混排学生{chr(65+i)}')
        db_session.add(person)
        db_session.flush()
        people.append(person.id)
        db_session.add(wm.TeachingClassMember(
            teaching_class_id=cls.id, identity_id=person.id, valid_from=date(2025, 9, 1)))
    jia, yi = people

    def batch(day, expected, token, legacy=False, rows=None):
        obj = wm.HomeworkAssignment(
            data_domain='teaching', academic_year_id=ay.id, class_ref_id=cls.id,
            subject='物理', homework_type='混排练习',
            assigned_date=day, batch_token=token,
            expected_members_json='[]' if legacy else json.dumps(expected))
        db_session.add(obj)
        db_session.flush()
        if legacy:
            entries = []
        elif rows is not None:
            entries = rows
        else:
            entries = [(pid, 'submitted', None) for pid in expected]
        for pid, status, evaluation in entries:
            db_session.add(wm.HomeworkSubmission(
                assignment_id=obj.id, person_id=pid,
                submission_status=status, evaluation=evaluation))
        return obj

    for exam_day, name in ((date(2025, 10, 7), '混排测评一'), (date(2025, 10, 21), '混排测评二')):
        db_session.add(wm.TeachingExamScope(
            academic_year_id=ay.id, grade=2, subject='物理', exam_name=name, exam_date=exam_day))
        db_session.flush()
        for pid in people:
            db_session.add(wm.ScoreFact(
                data_domain='teaching', academic_year_id=ay.id, class_ref_id=cls.id,
                identity_id=pid, exam_name=name, exam_date=exam_day,
                subject='物理', score=80.0, grade_score=60.0, grade_percentile=.5,
                teaching_exam_id=None))

    batch(date(2025, 9, 25), [jia, yi], 'mix-a1')
    batch(date(2025, 9, 25), [jia, yi], 'mix-a2',
          rows=[(jia, 'excused', None), (yi, 'submitted', None)])
    batch(date(2025, 9, 28), [jia, yi], 'mix-b1')
    batch(date(2025, 9, 28), [jia], 'mix-b2', rows=[(jia, 'submitted', '忘带')])
    batch(date(2025, 10, 1), [jia], 'mix-c1', rows=[])
    batch(date(2025, 10, 1), None, 'mix-legacy', legacy=True)
    batch(date(2025, 10, 3), [jia, yi], 'mix-c2',
          rows=[(jia, 'missing', None), (yi, 'submitted', None)])
    batch(date(2025, 10, 11), [jia, yi], 'mix-d1')
    batch(date(2025, 10, 11), [jia, yi], 'mix-d2')
    db_session.commit()
    ctx = WorkspaceContext(teacher_id=1, mode='teaching', data_domain='teaching',
        academic_year_id=ay.id, class_ids=(cls.id,), subject='物理',
        member_person_ids=tuple(people), as_of=date(2026, 10, 17))
    return SimpleNamespace(db=db_session, ay=ay.id, cls=cls, pids=people,
                           jia=jia, yi=yi, _td=timedelta)


def test_acceptance2_overlap_counts_per_person_per_batch(client, overlap_mixed_world):
    """审核 P2 两轮意见：重叠区按人按批统计有效应交批次，与 _window 分母
    同一判断（_counts_toward_denominator）。

    - 甲 3 批（b1 已交、c1 无行默认已交、c2 纯缺交）：a1/a2 因 09-25 请假
      经按天映射同日两批都按请假排除，b2「忘带」注记排除；legacy 空快照
      不算；
    - 乙 4 批（a1/a2/b1/c2 已交）：b2/c1 不在应交名单；
    - 同日多批（09-25/09-28/10-01 各 2 批）全部按批计入，不按天去重；
    - 日期范围按各自的有效批次单独返回（甲始于 09-28，乙始于 09-25）。"""
    data = _hw_get(client, overlap_mixed_world, window_days=30, window_mode='fixed')
    second = data['students'][0]['timeline'][1]
    assert second['window_truncated'] is True
    assert second['overlap_batches'] == 3
    assert second['overlap_first_date'] == '2025-09-28'
    assert second['overlap_last_date'] == '2025-10-03'
    yi = data['students'][1]['timeline'][1]
    assert yi['window_truncated'] is True
    assert yi['overlap_batches'] == 4
    assert yi['overlap_first_date'] == '2025-09-25'
    assert yi['overlap_last_date'] == '2025-10-03'
    # 与首场窗口分母同口径：甲首场 eligible=3、excused=2、ignored=1
    # （a1/a2 请假经按天映射排除、b2 忘带排除、b1/c1/c2 有效）；第二场
    # 截断窗口只含两批已交，重叠区批次未重复计入。
    first_hw = data['students'][0]['timeline'][0]['homework']
    assert (first_hw['eligible'], first_hw['excused'], first_hw['ignored']) == (3, 2, 1)
    assert (second['homework']['eligible'], second['homework']['excused'], second['homework']['ignored']) == (2, 0, 0)
    assert yi['homework']['eligible'] == 2


def test_acceptance3_causal_ranking_removed(client):
    """验收 3：AI 工具取消因果排名——homework_grade_correlation 不再输出
    subject_correlation，改为附观察性限制说明。"""
    from app.chat import tools

    schema = next(t for t in tools.TOOL_REGISTRY if t["name"] == "homework_grade_correlation")
    assert "哪门课缺交最影响成绩" not in schema["description"]
    assert "subject_correlation" not in schema["description"]

    service = __import__('app.homework.service', fromlist=['service'])
    assert not hasattr(service, "subject_correlation_ranking")

    router = __import__('app.homework.router', fromlist=['router'])
    assert not hasattr(router, "hw_correlation_subjects")
