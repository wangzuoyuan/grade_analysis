"""B4（#11）可选目标线与跨线迁移回归。

对应 Issue #11 三条验收：
1. 无目标时不显示达标或临界名单，不影响成绩导入、趋势和跟进。
2. 示例线 61 等级分，55→58→58 与 67→64→58 显示不同路径；覆盖等于阈值、
   前百分比越小越靠前、缺考、过期、换线和参照人群变化。
3. 分组总数与适用人数可对账，目标可关闭，历史复查可追溯原版本。

样本全部合成（秦B甲～秦B己，教学域 T6/T8 + 班主任域 H6），ORM 直种不走
导入链路；数据目录由 tests/conftest.py 隔离（EXAM_TRACKER_DIR），不触碰
任何真实数据。v1_seed 教学域学生显示名为「秦甲·T」等，断言一律按
person_id（goal_seed.ids）定位。
"""

from datetime import date

import pytest

from app.db import workspace_models  # noqa: F401  注册进共享 MetaData

API = "/api/v1"

E1, E2, E3, E4 = "B4三月", "B4四月", "B4五月", "B4六月"
E_UNDATED = "B4无日期"
DATES = {E1: "2026-03-10", E2: "2026-04-10", E3: "2026-05-10", E4: "2026-06-10"}
SUBJECT = "物理"

# 等级分序列（61 线 / 临界带 3）：
# 甲 55→58→58→六月登记缺考：below→critical→critical = 持续未达（渐近但未过线；
#   六月缺考是数据缺口，分组回落最近一次可评估）
# 乙 67→64→58→缺考：met→met→critical = 连续达标→刚跌出（验收样例路径；
#   第四场缺考是数据缺口，不抹掉轨迹）
# 己（等级分线）64→63→58→61：met→met→critical→61 恰在线上 = 恢复达标样本
# 丙 61→60→无行：恰在线上（等于阈值算达标）→临界带内跌出
# 丁 全部登记缺考；戊（T8）70→66→62→60；己（T8）64→63→62→61
GRADE_SERIES = {
    "jia": [55, 58, 58, None],
    "yi": [67, 64, 58, None],
    "bing": [61, 60, None, None],
    "ding": [None, None, None, None],
    "wu": [70, 66, 62, 61],
    "ji": [64, 63, 58, 61],  # met→met→critical→61 恰在线上 = 恢复达标样本
}
# 前百分比序列（61% 线 / 临界带 5，数值越小越靠前）：
# 甲 62→60→55：critical→met→met；乙 50→55→61→63（61 恰在线上）；
# 戊 66→64→62→60：critical×3→met = 新进入；己 70→66→62→58（70 临界带外未达）
PERCENT_SERIES = {
    "jia": [0.62, 0.60, 0.55, None],
    "yi": [0.50, 0.55, 0.61, 0.63],
    "bing": [0.61, 0.58, None, None],
    "ding": [None, None, None, None],
    "wu": [0.66, 0.64, 0.62, 0.60],
    "ji": [0.70, 0.66, 0.62, 0.58],
}
# 注意：等级分戊 E4=61（恰在线上→恢复达标）；百分比戊 E4=60（met→新进入）


@pytest.fixture(scope="module")
def goal_seed(v1_seed, client):
    """在 v1_seed 之上补种 B4 场景（教学域 T6/T8，全部合成姓名）。

    「B4无日期」只有戊一行：日期未知 → 无法核对有效期（显式缺口），
    且不干扰其余学生的主序列。丙五月起完全无成绩行（区别于登记缺考）。
    """
    from types import SimpleNamespace

    from app.db import workspace_models as wm
    from app.db.models import SessionLocal

    s = v1_seed
    db = SessionLocal()
    bing_t = wm.WsStudentIdentity(data_domain="teaching", display_name="秦B丙")
    db.add(bing_t)
    db.flush()
    member = wm.TeachingClassMember(teaching_class_id=s.t6_id, identity_id=bing_t.id)
    member.valid_from = date(2025, 9, 1)
    db.add(member)
    db.flush()
    ids = {
        "jia": s.jia_t_id, "yi": s.yi_t_id, "bing": bing_t.id, "ding": s.ding_t_id,
        "wu": s.wu_t_id, "ji": s.ji_t_id,
    }
    exams = [E1, E2, E3, E4]

    def fact(pid, class_id, exam, exam_date, grade, pct):
        db.add(wm.ScoreFact(
            data_domain="teaching", academic_year_id=s.ay_id, exam_name=exam,
            exam_date=date.fromisoformat(exam_date) if exam_date else None,
            class_ref_id=class_id, identity_id=pid,
            subject=SUBJECT, total_type=None,
            score=80.0 if grade is not None or pct is not None else None,
            grade_score=grade, grade_percentile=pct, source="b4-test",
        ))

    for key, pid in ids.items():
        class_id = s.t6_id if key in ("jia", "yi", "bing", "ding") else s.t8_id
        for idx, exam in enumerate(exams):
            if key == "bing" and exam in (E3, E4):
                continue  # 完全无成绩行
            fact(pid, class_id, exam, DATES[exam], GRADE_SERIES[key][idx], PERCENT_SERIES[key][idx])
    # 日期未知考试：只有戊有行（最早位，不冒充最新）
    fact(ids["wu"], s.t8_id, E_UNDATED, None, 58, 0.58)
    db.commit()
    yield SimpleNamespace(seed=s, ids=ids, ay_id=s.ay_id, t6_id=s.t6_id, t8_id=s.t8_id)
    db.close()


def _summary(client, seed, **params):
    resp = client.get(f"{API}/teaching/diagnosis/goals", params={
        "academic_year_id": seed.ay_id, "subject": SUBJECT, **params})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _student_goals(client, seed, name, **params):
    resp = client.get(f"{API}/teaching/diagnosis/goals/student", params={
        "person_id": seed.ids[name], "academic_year_id": seed.ay_id,
        "subject": SUBJECT, **params})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _create_line(client, seed, **overrides):
    payload = {
        "metric": "grade_score", "line_value": 61, "band_width": 3,
        "source": "school", "source_note": "校级示例线",
        "valid_from": "2026-01-01", "valid_to": "2026-12-31",
    }
    payload.update(overrides)
    resp = client.post(f"{API}/teaching/diagnosis/goals", params={
        "academic_year_id": seed.ay_id, "subject": SUBJECT}, json=payload)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _evaluation_of(summary, lineage_key):
    """按 lineage 取该线的评估结果（多线并存时互不干扰）。"""
    for ev in summary["evaluations"]:
        if ev["lineage_key"] == lineage_key:
            return ev
    return None


def _group_of(summary, seed, key, lineage_key):
    """按 person_id + lineage 定位学生在该线名单中的分组。"""
    ev = _evaluation_of(summary, lineage_key)
    if ev is None:
        return None, None
    for group in ev["groups"].values():
        for student in group["students"]:
            if student["person_id"] == seed.ids[key]:
                return group["label"], student
    return None, None


# ────────────── 验收 1：无目标时零名单、零影响 ──────────────


def test_no_goal_lines_produce_no_rosters(client, goal_seed):
    """未设目标：evaluations 为空、档案无任何目标线叠加。"""
    body = _summary(client, goal_seed)
    assert body["evaluations"] == []
    assert body["lines"] == []
    assert "不产生任何达标/临界名单" in body["note"]
    student = _student_goals(client, goal_seed, "yi")
    assert student["lines"] == []


def test_disabled_line_produces_no_rosters_and_no_labels(client, goal_seed):
    """停用后：汇总无评估、档案无临界标签；重新启用后恢复。"""
    line = _create_line(client, goal_seed)
    assert len(_summary(client, goal_seed)["evaluations"]) == 1
    resp = client.post(
        f"{API}/teaching/diagnosis/goals/{line['id']}/enabled",
        params={"academic_year_id": goal_seed.ay_id, "subject": SUBJECT},
        json={"enabled": False})
    assert resp.status_code == 200, resp.text
    disabled = resp.json()
    body = _summary(client, goal_seed)
    assert body["evaluations"] == []
    assert [l["enabled"] for l in body["lines"]] == [False]
    student = _student_goals(client, goal_seed, "yi")
    assert student["lines"] == []
    # 停用后用旧版本 id 操作被拒（版本已推进）
    resp = client.post(
        f"{API}/teaching/diagnosis/goals/{line['id']}/enabled",
        params={"academic_year_id": goal_seed.ay_id, "subject": SUBJECT},
        json={"enabled": True})
    assert resp.status_code == 422, resp.text
    # 用最新版本 id 重新启用，名单恢复
    resp = client.post(
        f"{API}/teaching/diagnosis/goals/{disabled['id']}/enabled",
        params={"academic_year_id": goal_seed.ay_id, "subject": SUBJECT},
        json={"enabled": True})
    assert resp.status_code == 200
    assert len(_summary(client, goal_seed)["evaluations"]) == 1


# ────────────── 验收 2：61 等级分示例线与边界 ──────────────


def test_example_line_61_two_paths_diverge(client, goal_seed):
    """55→58→58 与 67→64→58 必须显示不同路径：持续未达 vs 连续达标后刚跌出。"""
    line = _create_line(client, goal_seed)
    body = _summary(client, goal_seed, teaching_class_id=goal_seed.t6_id)
    ev = _evaluation_of(body, line["lineage_key"])
    assert ev["line"]["line_value"] == 61 and ev["line"]["metric"] == "grade_score"

    label_jia, jia = _group_of(body, goal_seed, "jia", line["lineage_key"])
    # 六月登记缺考是数据缺口：分组回落到最近一次可评估（五月的持续未达），
    # 缺考场次本身仍以不可比+原因显示在历次距离里
    assert label_jia == "持续未达"
    assert jia["migration"]["streak_n"] == 3
    main_jia = [p for p in jia["distances"] if p["exam_name"] in (E1, E2, E3)]
    assert [(p["value"], p["state"]) for p in main_jia] == [
        (55.0, "below"), (58.0, "critical"), (58.0, "critical")]
    assert main_jia[0]["distance_text"] == "距线 6分"
    assert main_jia[1]["distance_text"] == "距线 3分（临界带内）"

    label_yi, yi = _group_of(body, goal_seed, "yi", line["lineage_key"])
    assert label_yi == "刚跌出"
    main_yi = [p for p in yi["distances"] if p["exam_name"] in (E1, E2, E3)]
    assert [(p["value"], p["state"]) for p in main_yi] == [
        (67.0, "met"), (64.0, "met"), (58.0, "critical")]
    assert yi["migration"]["label"] == "刚跌出"
    assert main_yi[0]["distance_text"] == "比线靠前 6分"
    # 乙第四场登记缺考：数据缺口，轨迹止于第三场
    june_yi = next(p for p in yi["distances"] if p["exam_name"] == E4)
    assert june_yi["state"] == "not_comparable"
    assert june_yi["reason"] == "等级分未导入"


def test_equals_threshold_counts_as_met(client, goal_seed):
    """等于阈值：61 恰在线上算达标；60 落入临界带 → 刚跌出。"""
    line = _create_line(client, goal_seed)
    body = _summary(client, goal_seed, teaching_class_id=goal_seed.t6_id)
    label, bing = _group_of(body, goal_seed, "bing", line["lineage_key"])
    assert label == "刚跌出"
    assert bing["distances"][0]["state"] == "met"
    assert bing["distances"][0]["value"] == 61.0
    assert bing["distances"][0]["distance_text"] == "恰在线上"
    assert bing["distances"][1]["state"] == "critical"
    assert bing["distances"][1]["distance_text"] == "距线 1分（临界带内）"


def test_missing_exam_and_missing_row_not_comparable(client, goal_seed):
    """登记缺考、完全无行、日期未知各显其因，绝不转 0；缺考打断连续。"""
    line = _create_line(client, goal_seed)
    body = _summary(client, goal_seed, teaching_class_id=goal_seed.t6_id)
    _, jia = _group_of(body, goal_seed, "jia", line["lineage_key"])
    june = next(p for p in jia["distances"] if p["exam_name"] == E4)
    assert june["state"] == "not_comparable"
    assert june["reason"] == "缺考"
    # 丙五月起完全无行：不产生点位（与档案序列同纪律），历次距离止于四月
    _, bing = _group_of(body, goal_seed, "bing", line["lineage_key"])
    assert [p["exam_name"] for p in bing["distances"]] == [E1, E2]
    # 日期未知考试（戊）：无法核对有效期 → 不可比
    body_all = _summary(client, goal_seed)
    _, wu = _group_of(body_all, goal_seed, "wu", line["lineage_key"])
    undated = next(p for p in wu["distances"] if p["exam_name"] == E_UNDATED)
    assert undated["state"] == "not_comparable"
    assert undated["reason"] == "考试日期未知，无法核对目标线有效期"
    # 缺考打断连续：甲的连续序列只含前三场
    assert jia["migration"]["streak_n"] == 3


def test_expired_line_outside_validity(client, goal_seed):
    """过期：有效期外的场次不产生标签；有效期内的场次照常判定。"""
    line = _create_line(client, goal_seed, valid_from="2026-06-01", valid_to="2026-06-30")
    body_all = _summary(client, goal_seed)
    _, ji = _group_of(body_all, goal_seed, "ji", line["lineage_key"])
    for p in ji["distances"]:
        if p["exam_name"] in (E1, E2, E3):
            assert p["state"] == "not_comparable"
            assert p["reason"] == "不在目标线有效期内"
    june = next(p for p in ji["distances"] if p["exam_name"] == E4)
    assert june["state"] == "met"
    assert june["version_no"] == 1


def test_line_change_uses_effective_version_per_exam(client, goal_seed):
    """换线：三月按 v1(61)、四五月按 v2(59) 判定，各场记录所用版本。"""
    line = _create_line(client, goal_seed)
    resp = client.put(
        f"{API}/teaching/diagnosis/goals/{line['id']}",
        params={"academic_year_id": goal_seed.ay_id, "subject": SUBJECT},
        json={
            "metric": "grade_score", "line_value": 59, "band_width": 2,
            "source": "school", "source_note": "四月起调整线",
            "valid_from": "2026-04-01", "valid_to": "2026-12-31",
        })
    assert resp.status_code == 200, resp.text
    v2 = resp.json()
    assert v2["version_no"] == 2
    body = _summary(client, goal_seed, teaching_class_id=goal_seed.t6_id)
    _, jia = _group_of(body, goal_seed, "jia", line["lineage_key"])
    bymarch = [p for p in jia["distances"] if p["exam_name"] in (E1, E2, E3)]
    # 三月 55 vs 61（v1）：below；四五月 58 vs 59（v2）：critical（带 2）
    assert [(p["version_no"], p["state"]) for p in bymarch] == [
        (1, "below"), (2, "critical"), (2, "critical")]
    assert bymarch[1]["distance_text"] == "距线 1分（临界带内）"
    # 换线后己（全班范围）：64（vs61 met）→63（vs59 met）→58（vs59 critical，
    # 临界带 [57,59)）→61（vs59 met）
    body_all = _summary(client, goal_seed)
    _, ji_all = _group_of(body_all, goal_seed, "ji", line["lineage_key"])
    assert [(p["version_no"], p["state"])
            for p in ji_all["distances"] if p["exam_name"] in (E1, E2, E3, E4)] == [
        (1, "met"), (2, "met"), (2, "critical"), (2, "met")]
    # 历史可追溯：history 返回两个版本全字段
    resp = client.get(
        f"{API}/teaching/diagnosis/goals/{line['id']}/history",
        params={"academic_year_id": goal_seed.ay_id, "subject": SUBJECT})
    assert resp.status_code == 200, resp.text
    versions = resp.json()["versions"]
    assert [v["version_no"] for v in versions] == [1, 2]
    assert versions[0]["line_value"] == 61 and versions[1]["line_value"] == 59


def test_percent_rank_line_smaller_is_better(client, goal_seed):
    """前百分比线 61%：58%（更靠前）达标、70% 未达、62% 临界带内、61 恰在线上。"""
    line = _create_line(client, goal_seed, metric="percent_rank", line_value=61,
                        band_width=5, source="teacher", source_note=None,
                        valid_from=None, valid_to=None)
    body_all = _summary(client, goal_seed)
    ev = _evaluation_of(body_all, line["lineage_key"])
    assert ev["line"]["direction"] == "lower_better"
    label, ji = _group_of(body_all, goal_seed, "ji", line["lineage_key"])
    ji_first = next(p for p in ji["distances"] if p["exam_name"] == E1)
    assert ji_first["value"] == 70.0
    assert ji_first["state"] == "below"
    assert ji_first["distance_text"] == "距线 9个百分点"
    _, jia = _group_of(body_all, goal_seed, "jia", line["lineage_key"])
    pcts = [p for p in jia["distances"] if p["exam_name"] in (E1, E2, E3)]
    assert [(p["value"], p["state"]) for p in pcts] == [
        (62.0, "critical"), (60.0, "met"), (55.0, "met")]
    # 乙 61% 恰在线上算达标
    _, yi = _group_of(body_all, goal_seed, "yi", line["lineage_key"])
    yi_third = next(p for p in yi["distances"] if p["exam_name"] == E3)
    assert yi_third["value"] == 61.0
    assert yi_third["state"] == "met"
    # 戊：critical×3 → met = 首次跨入（新进入）
    label_wu, wu = _group_of(body_all, goal_seed, "wu", line["lineage_key"])
    assert label_wu == "新进入"
    assert [(p["value"], p["state"])
            for p in wu["distances"] if p["exam_name"] in (E1, E2, E3, E4)] == [
        (66.0, "critical"), (64.0, "critical"), (62.0, "critical"), (60.0, "met")]


def test_population_change_breaks_comparability(client, goal_seed):
    """参照人群变化：线只适用 T6 时，T8 学生逐场不可比（人群不符）。"""
    line = _create_line(client, goal_seed, class_ids=[goal_seed.t6_id], source="teacher")
    body = _summary(client, goal_seed)  # 全部所教班（T6+T8）
    ev = _evaluation_of(body, line["lineage_key"])
    label, wu = _group_of(body, goal_seed, "wu", line["lineage_key"])
    assert label == "不可比"
    assert wu["group_reason"] == "参照人群不符（考试时班级不在适用人群）"
    assert all(p["state"] == "not_comparable" for p in wu["distances"])
    assert ev["excluded_population"]["n"] == 2  # 戊、己
    assert ev["population_n"] == ev["applicable_n"] - ev["excluded_population"]["n"]


# ────────────── 验收 3：对账、关闭与历史追溯 ──────────────


def test_group_counts_reconcile_with_applicable_population(client, goal_seed):
    """分组总数与适用人数可对账：各组和 == applicable_n == 范围成员数。"""
    line = _create_line(client, goal_seed)
    body = _summary(client, goal_seed)  # T6+T8 全班
    ev = _evaluation_of(body, line["lineage_key"])
    assert ev["applicable_n"] == 6
    assert ev["counts_total"] == ev["applicable_n"]
    assert sum(ev["counts"].values()) == ev["counts_total"]
    assert ev["counts"]["not_comparable"] >= 1


def test_migration_distinction_recovered_sustained_baseline(client, goal_seed):
    """区分恢复、刚跌出与基线：乙=刚跌出（验收样例）；戊=恢复达标（跌出后
    恰在线上回归）；丙=刚跌出；丁（全缺考）无迁移标签。"""
    line = _create_line(client, goal_seed)
    body = _summary(client, goal_seed, teaching_class_id=goal_seed.t6_id)
    _, yi = _group_of(body, goal_seed, "yi", line["lineage_key"])
    assert yi["migration"]["key"] == "just_fell_out"
    _, bing = _group_of(body, goal_seed, "bing", line["lineage_key"])
    assert bing["migration"]["key"] == "just_fell_out"
    _, ding = _group_of(body, goal_seed, "ding", line["lineage_key"])
    assert ding["migration"] is None
    label_ding, _ = _group_of(body, goal_seed, "ding", line["lineage_key"])
    assert label_ding == "不可比"
    # 恢复达标：己 met→met→critical→61 恰在线上（曾达标→跌出→回归）
    body_all = _summary(client, goal_seed)
    label_ji, ji = _group_of(body_all, goal_seed, "ji", line["lineage_key"])
    assert label_ji == "恢复达标"
    assert ji["migration"]["key"] == "recovered"


def test_followup_snapshot_traces_original_version(client, goal_seed):
    """转跟进：快照记录原版本（lineage_key+version_no+线定义+历次距离），
    重复转跟进被拒；停用后旧证据失效。"""
    line = _create_line(client, goal_seed)
    body = _summary(client, goal_seed, teaching_class_id=goal_seed.t6_id)
    _, jia = _group_of(body, goal_seed, "jia", line["lineage_key"])
    resp = client.post(
        f"{API}/teaching/diagnosis/goals/{jia['person_id']}/follow-ups",
        params={"academic_year_id": goal_seed.ay_id, "subject": SUBJECT},
        json={
            "lineage_key": line["lineage_key"], "evidence_key": jia["evidence_key"],
            "measures": "每周面批作业并跟踪临界带距离", "review_date": "2026-12-31",
        })
    assert resp.status_code == 200, resp.text

    from app.db.models import SessionLocal
    from app.db.workspace_models import WsStudentNote

    db = SessionLocal()
    note = db.get(WsStudentNote, resp.json()["id"])
    snapshot = note.baseline_value
    assert snapshot["source"] == "goal-line-v1"
    assert snapshot["lineage_key"] == line["lineage_key"]
    assert snapshot["version_no"] == 1
    assert snapshot["line"]["line_value"] == 61
    assert len(snapshot["distances"]) == 5  # 2025期中 + 四场（无日期场次甲无行）
    assert snapshot["migration"]["label"] == "持续未达"
    db.close()

    # 同线重复转跟进被拒
    resp = client.post(
        f"{API}/teaching/diagnosis/goals/{jia['person_id']}/follow-ups",
        params={"academic_year_id": goal_seed.ay_id, "subject": SUBJECT},
        json={
            "lineage_key": line["lineage_key"], "evidence_key": jia["evidence_key"],
            "measures": "再次跟进", "review_date": "2026-12-31",
        })
    assert resp.status_code == 409, resp.text

    # 过期证据（错误 evidence_key）被拒
    resp = client.post(
        f"{API}/teaching/diagnosis/goals/{jia['person_id']}/follow-ups",
        params={"academic_year_id": goal_seed.ay_id, "subject": SUBJECT},
        json={
            "lineage_key": line["lineage_key"], "evidence_key": "stale-key",
            "measures": "过期证据", "review_date": "2026-12-31",
        })
    assert resp.status_code == 409, resp.text

    # 停用后不再产生临界标签，跟进入口同样关闭（名单已不存在）
    resp = client.post(
        f"{API}/teaching/diagnosis/goals/{line['id']}/enabled",
        params={"academic_year_id": goal_seed.ay_id, "subject": SUBJECT},
        json={"enabled": False})
    assert resp.status_code == 200
    body = _summary(client, goal_seed, teaching_class_id=goal_seed.t6_id)
    assert _evaluation_of(body, line["lineage_key"]) is None
    resp = client.post(
        f"{API}/teaching/diagnosis/goals/{jia['person_id']}/follow-ups",
        params={"academic_year_id": goal_seed.ay_id, "subject": SUBJECT},
        json={
            "lineage_key": line["lineage_key"], "evidence_key": jia["evidence_key"],
            "measures": "停用后转跟进", "review_date": "2026-12-31",
        })
    assert resp.status_code == 409, resp.text


def test_goal_list_and_history_management(client, goal_seed):
    """管理卡数据面：list 返回当前版本与 history_count；历史含全部版本。"""
    line = _create_line(client, goal_seed)
    resp = client.put(
        f"{API}/teaching/diagnosis/goals/{line['id']}",
        params={"academic_year_id": goal_seed.ay_id, "subject": SUBJECT},
        json={"metric": "grade_score", "line_value": 62, "band_width": 0,
              "source": "teacher", "source_note": "第二次调整"})
    assert resp.status_code == 200, resp.text
    updated = resp.json()
    resp = client.get(
        f"{API}/teaching/diagnosis/goals/list",
        params={"academic_year_id": goal_seed.ay_id, "subject": SUBJECT,
                "include_history": "true"})
    assert resp.status_code == 200, resp.text
    lines = resp.json()["lines"]
    target = next(l for l in lines if l["lineage_key"] == line["lineage_key"])
    assert target["id"] == updated["id"]
    assert target["version_no"] == 2 and target["line_value"] == 62
    assert target["history_count"] == 2
    assert len(target["history"]) == 2
    assert target["history"][0]["line_value"] == 61


def test_payload_validation_guards(client, goal_seed):
    """参数护栏：越界线值、跨科目、越权班级、日期倒置、旧版本更新。"""
    base = {"academic_year_id": goal_seed.ay_id, "subject": SUBJECT}
    # percent_rank 线值越界
    resp = client.post(f"{API}/teaching/diagnosis/goals", params=base, json={
        "metric": "percent_rank", "line_value": 120, "source": "teacher"})
    assert resp.status_code == 422, resp.text
    # 教学域科目必须=任教学科
    resp = client.post(f"{API}/teaching/diagnosis/goals", params=base, json={
        "metric": "grade_score", "line_value": 61, "source": "teacher",
        "subject": "化学"})
    assert resp.status_code == 422, resp.text
    # 适用人群班级越权（T6/T8 之外的班）：404 不泄露资源存在性
    resp = client.post(f"{API}/teaching/diagnosis/goals", params=base, json={
        "metric": "grade_score", "line_value": 61, "source": "teacher",
        "class_ids": [999999]})
    assert resp.status_code == 404, resp.text
    # 有效期倒置
    resp = client.post(f"{API}/teaching/diagnosis/goals", params=base, json={
        "metric": "grade_score", "line_value": 61, "source": "teacher",
        "valid_from": "2026-06-01", "valid_to": "2026-01-01"})
    assert resp.status_code == 422, resp.text
    # 基于旧版本更新被拒（防旧表单覆盖新版本）
    line = _create_line(client, goal_seed)
    client.put(
        f"{API}/teaching/diagnosis/goals/{line['id']}", params=base,
        json={"metric": "grade_score", "line_value": 63, "band_width": 0,
              "source": "teacher"})
    resp = client.put(
        f"{API}/teaching/diagnosis/goals/{line['id']}", params=base,
        json={"metric": "grade_score", "line_value": 60, "band_width": 0,
              "source": "teacher"})
    assert resp.status_code == 422, resp.text





def test_percent_scale_storage_is_normalized(client, goal_seed):
    """兼容库内百分数刻度：grade_percentile 存 61（意味前 61%）按 0.61 归一化
    （validity.sanitize_percentile 同一换算），绝不读原始列换算成 6100。"""
    from datetime import date as d

    from app.db import workspace_models as wm
    from app.db.models import SessionLocal

    db = SessionLocal()
    s = goal_seed.seed
    ident = wm.WsStudentIdentity(data_domain="teaching", display_name="秦B庚")
    db.add(ident)
    db.flush()
    member = wm.TeachingClassMember(teaching_class_id=s.t8_id, identity_id=ident.id)
    member.valid_from = date(2026, 9, 1)
    db.add(member)
    for exam, day, pct_scale in (("B4P三月", "2026-03-10", 61), ("B4P四月", "2026-04-10", 70)):
        db.add(wm.ScoreFact(
            data_domain="teaching", academic_year_id=s.ay_id, exam_name=exam,
            exam_date=d.fromisoformat(day), class_ref_id=s.t8_id,
            identity_id=ident.id, subject=SUBJECT, total_type=None,
            score=80.0, grade_score=61 if pct_scale == 61 else 58,
            grade_percentile=pct_scale,  # 百分数刻度原始存储
            source="b4-test",
        ))
    db.commit()
    db.close()

    line = _create_line(client, goal_seed, metric="percent_rank", line_value=61,
                        band_width=0, source="teacher", source_note=None,
                        valid_from=None, valid_to=None)
    body_all = _summary(client, goal_seed)
    ev = _evaluation_of(body_all, line["lineage_key"])
    student = next(
        st for group in ev["groups"].values() for st in group["students"]
        if st["name"] == "秦B庚"
    )
    pts = [p for p in student["distances"] if p["exam_name"] == "B4P三月"]
    assert pts[0]["value"] == 61.0  # 归一化后=前 61%
    assert pts[0]["state"] == "met"  # 恰在线上
    april = next(p for p in student["distances"] if p["exam_name"] == "B4P四月")
    assert april["value"] == 70.0
    assert april["state"] == "below"


def test_homeroom_domain_main3_line(client, goal_seed):
    """班主任域：subject=None 的线取主三门总分行，percent_rank 生效。"""
    from datetime import date as d

    from app.db import workspace_models as wm
    from app.db.models import SessionLocal

    db = SessionLocal()
    s = goal_seed.seed
    # H6 主三门补两场百分位（2026 春季）
    for exam, day, pcts in (
        ("B4H三月", "2026-03-20", {"jia_h": 0.55, "yi_h": 0.66}),
        ("B4H四月", "2026-04-20", {"jia_h": 0.52, "yi_h": 0.60}),
    ):
        for key, pct in pcts.items():
            pid = getattr(s, f"{key}_id")
            db.add(wm.ScoreFact(
                data_domain="homeroom", academic_year_id=s.ay_id, exam_name=exam,
                exam_date=d.fromisoformat(day), class_ref_id=s.h6_id,
                identity_id=pid, subject=None, total_type="主三门",
                score=250.0, grade_percentile=pct, source="b4-test",
            ))
    db.commit()
    db.close()

    resp = client.post(f"{API}/homeroom/diagnosis/goals", params={
        "academic_year_id": goal_seed.ay_id}, json={
        "metric": "percent_rank", "line_value": 61, "band_width": 5,
        "source": "school", "source_note": "年级前61%线"})
    assert resp.status_code == 200, resp.text
    line = resp.json()
    resp = client.get(f"{API}/homeroom/diagnosis/goals", params={
        "academic_year_id": goal_seed.ay_id})
    assert resp.status_code == 200, resp.text
    ev = _evaluation_of(resp.json(), line["lineage_key"])
    students = {st["person_id"]: st
                for group in ev["groups"].values() for st in group["students"]}
    jia = students[goal_seed.seed.jia_h_id]
    assert [(p["exam_name"], p["value"], p["state"])
            for p in jia["distances"] if p["exam_name"].startswith("B4H")] == [
        ("B4H三月", 55.0, "met"), ("B4H四月", 52.0, "met")]
    yi = students[goal_seed.seed.yi_h_id]
    yi_march = next(p for p in yi["distances"] if p["exam_name"] == "B4H三月")
    yi_april = next(p for p in yi["distances"] if p["exam_name"] == "B4H四月")
    assert yi_march["state"] == "critical"  # 66 在 (61, 66] 临界带内
    assert yi_april["state"] == "met"       # 60 <= 61 达标
