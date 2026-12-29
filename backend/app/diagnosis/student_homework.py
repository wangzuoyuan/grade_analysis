"""Personal, descriptive longitudinal homework/achievement analysis. No writes.

See docs/contracts/student-homework-analysis.md for denominators and limits.
"""
import math
from collections import Counter
from datetime import date, timedelta

from app.analysis.definitions import normalized_percentile
from app.analysis import validity as val
from app.api import _queries as q
from app.api import homework as hw
from app.core.errors import InvalidScopeParam, ResourceOutOfScope
from app.db.workspace_models import (
    AcademicYear,
    AdministrativeClass,
    TeachingClass,
    TeachingExamScope,
    WorkspaceExamEvent,
    WsHomeworkSemester,
)
from app.diagnosis.correlation import _as_context, _pearson, _spearman

MIN_EXAMS = 4
MIN_HOMEWORK = 3
MIN_EVALUATIONS = 3

# 提交率窗口模式：fixed=考试日前 N 天（N=window_days，既有口径）；
# between_exams=上一次考试次日至本次考试前（首场考试自本学期开始，
# 学期取作业学期设置 ws_homework_semester，无手工行时与作业模块同样
# 按学年日期二分推导）。逐科总览端点默认 between_exams（2026-10-23）。
WINDOW_MODES = ("fixed", "between_exams")

# 成绩口径按学科分（2026-10-22 起，与 app/chat/tools.py 的 metric_note 同一规则）：
# 高一全部学科用年级百分位；高二/三语数英用年级百分位，六选科用等级分。
# 生产现实：高二语数英 grade_score 全为 NULL 只有年级百分位，六选科反之——
# 旧「高二/三一律 grade_score」会把高二语数英整科排除出时间线。
CORE_SUBJECTS = ("语文", "数学", "英语")
# homework-student-subjects 总览端点的规范学科序（语数英在前，六选科随后）。
SUBJECT_ORDER = ("语文", "数学", "英语", "物理", "化学", "生物", "政治", "历史", "地理")


def _number(value):
    return float(value) if value is not None and math.isfinite(float(value)) else None


def _rounded(value):
    return round(value, 4) if value is not None else None


def _semester_spans(db, academic_year_id):
    """本学年的学期区间 [(start, end)]：作业学期设置（手工行）优先，
    缺表数据时与作业模块同规则按学年日期二分推导（auto）。"""
    if academic_year_id is None:
        return []
    rows = db.query(WsHomeworkSemester).filter(
        WsHomeworkSemester.academic_year_id == academic_year_id).order_by(WsHomeworkSemester.start_date).all()
    if rows:
        return [(r.start_date, r.end_date) for r in rows]
    ay = db.get(AcademicYear, academic_year_id)
    if ay is None:
        return []
    return [(date.fromisoformat(e.start_date), date.fromisoformat(e.end_date))
            for e in hw._derived_semester_entries(ay)]


def _semester_start(spans, day):
    """考试所在学期的开始日：落在某学期内取该学期起点；落在学期之间
    取最近一个已开始的学期；早于所有学期取最早学期起点；无学期数据
    返回 None（该场窗口不可计算，按既有缺失处理）。"""
    if day is None:
        return None
    started = [s for s, _ in spans if s <= day]
    if started:
        return max(started)
    return min(s for s, _ in spans) if spans else None


def _kendall_tau_b(xs, ys):
    concordance = untied_x = untied_y = 0
    for i in range(len(xs)):
        for j in range(i):
            dx = (xs[i] > xs[j]) - (xs[i] < xs[j])
            dy = (ys[i] > ys[j]) - (ys[i] < ys[j])
            concordance += dx * dy
            untied_x += dx != 0
            untied_y += dy != 0
    denominator = math.sqrt(untied_x * untied_y)
    return concordance / denominator if denominator else None


def _correlation(pairs):
    """Four is a display policy, not statistical assurance. Ties use tau-b."""
    n = len(pairs)
    result = {"n": n, "r": None, "rho": None, "tau": None, "reason": None,
              "rho_without_one": None, "tau_without_one": None, "sensitive": False}
    xs, ys = [p[0] for p in pairs], [p[1] for p in pairs]
    if n >= 2 and len(set(xs)) < 2:
        result["reason"] = "homework_unchanged"
    elif n >= 2 and len(set(ys)) < 2:
        result["reason"] = "achievement_unchanged"
    elif n < MIN_EXAMS:
        result["reason"] = "insufficient_exams"
    if result["reason"]:
        return result
    result.update(r=_rounded(_pearson(xs, ys)), rho=_rounded(_spearman(xs, ys)), tau=_rounded(_kendall_tau_b(xs, ys)))
    for method, name in ((_kendall_tau_b, "tau_without_one"), (_spearman, "rho_without_one")):
        values = [method(xs[:i] + xs[i + 1:], ys[:i] + ys[i + 1:]) for i in range(n)]
        valid = [v for v in values if v is not None]
        if valid:
            lo, hi = min(valid), max(valid)
            result[name] = [_rounded(lo), _rounded(hi)]
            result["sensitive"] |= len(valid) != n or lo <= 0 <= hi or hi - lo > .5
    return result


def _homework_events(db, ctx, subject, homework_type):
    """Read projected snapshots once per batch, never once per student/exam.
    #14 起 homework_type 按"批次内容"匹配（hw._effective_content）。"""
    candidates = []
    for a, mapping in hw._visible_assignments(db, ctx, active_only=True):
        if a.subject == "考勤" or a.subject != subject:
            continue
        if homework_type and hw._effective_content(a) != homework_type:
            continue
        candidates.append((a, mapping))
    # 按天映射（2026-10-26）：当天其他批次登记的请假/出勤异常修正行口径
    day_flags = hw._day_exception_flags(
        db, ctx, [a.assigned_date for a, _m in candidates]
    )
    events = []
    for a, mapping in candidates:
        # A legacy reconstructed roster is not a confirmed denominator here.
        known = bool(hw._parse_expected_ids(a.expected_members_json))
        expected = set(hw._projected_expected(db, a, mapping)) if known else (
            set(mapping.values()) if mapping is not None else set(q.members_at(db, ctx.mode, [a.class_ref_id], a.assigned_date)))
        rows = dict((pid, row) for row, pid in hw._projected_submissions(db, a, mapping))
        flags_by_pid = day_flags.get(a.assigned_date) or {}
        if flags_by_pid:
            # 无行的映射成员也要注入合成行，否则 _window 会按默认已交统计
            for pid in sorted(set(rows) | (expected & set(flags_by_pid))):
                rows[pid] = hw._adjusted_submission(
                    a, pid, rows.get(pid), flags_by_pid.get(pid)
                )
        events.append((a.assigned_date, known, expected, rows, hw.corr_svc.correction_exam_meta(db, a)))
    return events


def _counts_toward_denominator(row):
    """该收交行是否计入提交率分母（窗口统计与重叠应交批次共用，单一实现）：
    无行 = 应交快照内默认已交；显式请假、忘带与出勤异常行不计分子分母。"""
    status = hw._effective_status(row) if row is not None else "submitted"
    if status == "excused":
        return False
    if row is not None and (hw._attendance_of(row.evaluation) or hw._forgot_of(row.evaluation)):
        return False
    return True


def _event_excluded_for_exam(db, corr_meta, exam):
    if not corr_meta or not exam:
        return False
    return hw.corr_svc.matches_exam_meta(
        db,
        corr_meta,
        exam_key=exam.get("key"),
        exam_name=exam.get("exam_name"),
        exam_date=exam.get("date"),
    )


def _window(events, pid, start, end, *, db=None, exam=None):
    counts = dict(submitted=0, missing=0, eligible=0, excused=0, ignored=0,
                  negative=0, evaluated=0, unknown_batches=0)
    days = set()
    for ev_item in events:
        assigned, known, expected, rows = ev_item[:4]
        corr_meta = ev_item[4] if len(ev_item) > 4 else None
        if not start <= assigned < end:
            continue
        if _event_excluded_for_exam(db, corr_meta, exam):
            continue
        if not known:
            # Batch count, not an invented personal denominator.
            if pid in expected:
                counts["unknown_batches"] += 1
            continue
        if pid not in expected:
            continue
        row = rows.get(pid)
        status = hw._effective_status(row) if row is not None else "submitted"
        if not _counts_toward_denominator(row):
            if status == "excused":
                counts["excused"] += 1
            else:
                counts["ignored"] += 1
            continue
        days.add(assigned)
        counts["eligible"] += 1
        if status == "missing":
            counts["missing"] += 1
        else:
            counts["submitted"] += 1
            evaluation = hw._quality_text(row.evaluation) if row is not None else ""
            if evaluation:
                counts["evaluated"] += 1
                if hw._evaluation_tone(evaluation) == "negative":
                    counts["negative"] += 1
    return {**counts, "days": len(days),
            "submission_rate": _rounded(counts["submitted"] / counts["eligible"]) if counts["eligible"] else None,
            "negative_rate": _rounded(counts["negative"] / counts["evaluated"]) if counts["evaluated"] else None,
            "evaluation_coverage": _rounded(counts["evaluated"] / counts["submitted"]) if counts["submitted"] else None}


def _catalog(db, ctx, subject):
    model = TeachingClass if ctx.mode == "teaching" else AdministrativeClass
    classes = {row.id: row for row in db.query(model).filter(model.id.in_(ctx.class_ids)).all()}
    platform = {row.id: row for row in db.query(TeachingExamScope).filter(
        TeachingExamScope.academic_year_id == ctx.academic_year_id,
        TeachingExamScope.subject == subject).all()} if ctx.mode == "teaching" else {}
    roots = q.canonical_map(db, ctx.academic_year_id)
    grouped = {}
    membership_cache = {}
    for entry in q.readable_facts(db, ctx):
        f = entry.fact
        if f.subject != subject or f.total_type is not None:
            continue
        cls = classes.get(entry.class_ref_id)
        class_grade = cls.grade if cls is not None else None
        exam = platform.get(f.teaching_exam_id)
        event = db.get(WorkspaceExamEvent, roots[f.exam_event_id]) if f.exam_event_id else None
        exam_grade = event.grade if event and event.grade is not None else exam.grade if exam else class_grade
        conflict = (exam is not None or event is not None) and class_grade is not None and exam_grade != class_grade
        # IDs keep same-name platform exams in different grades separate.
        precision = f.exam_date_precision or "day"
        day = f.exam_date if precision == "day" else None
        if day is not None:
            membership_key = (entry.class_ref_id, day)
            if membership_key not in membership_cache:
                membership_cache[membership_key] = set(q.members_at(db, ctx.mode, [entry.class_ref_id], day))
            if entry.person_id not in membership_cache[membership_key]:
                continue
        key = q.fact_key(db, f, roots) if f.exam_event_id else f"platform:{exam.id}" if exam else f"{q.fact_key(db, f, roots)}:grade:{exam_grade}"
        bucket = grouped.setdefault(key, dict(key=key, subject=subject,
            exam_name=event.exam_name if event else f.exam_name, date=day,
            grade=exam_grade, grade_conflict=False, date_conflict=False, classes=set(), facts={}))
        bucket["grade_conflict"] |= conflict
        bucket["date_conflict"] |= day != bucket["date"] or (exam is not None and day is not None and day != exam.exam_date)
        bucket["classes"].add(entry.class_ref_id)
        bucket["facts"].setdefault(entry.person_id, f)
    # Per-class historical membership: an empty history never falls back to today.
    for exam in grouped.values():
        day = exam["date"]
        allowed = set()
        if day is not None:
            for class_id in exam["classes"]:
                key = (class_id, day)
                if key not in membership_cache:
                    membership_cache[key] = set(q.members_at(db, ctx.mode, [class_id], day))
                allowed.update(membership_cache[key])
        else:
            # Undated records remain visible as missing-date evidence, not pairs.
            allowed = set(exam["facts"])
        exam["members"] = allowed.intersection(ctx.member_person_ids)
    return classes, sorted(grouped.values(), key=lambda e: (e["date"] is None, e["date"] or ctx.as_of, e["key"]))


def _observation(exam, pid, events, previous_day, same_day, *, db=None):
    # 成绩口径按学科分（与 app/chat/tools.py 及 CORE_SUBJECTS 同一规则）：
    # 高一全部学科用年级百分位；高二/三语数英用年级百分位（100−前百分比，
    # 归一逻辑与高一相同），六选科（物化生政史地）用等级分。subject 由
    # _catalog 写入 exam（attention 等复用方经 _catalog 同样带出，不改签名）。
    # A1 统一口径：缺考/非法原始分行经 evaluate_fact_validity 屏蔽残留百分位/等级分。
    subject = exam.get("subject")
    day, grade = exam["date"], exam["grade"]
    fact = exam["facts"].get(pid)
    fv = val.evaluate_fact_validity(fact, grade=grade, subject=subject)
    raw = fv.score
    percentile_basis = grade == 1 or (grade in (2, 3) and subject in CORE_SUBJECTS)
    basis = "grade_percentile" if percentile_basis else "grade_score" if grade in (2, 3) else None
    percentile = fv.grade_percentile if fv.is_valid else None
    value = None
    reason = None
    if grade not in (1, 2, 3):
        reason = "grade_missing"
    elif exam["grade_conflict"]:
        reason = "grade_conflict"
    elif not fv.is_valid:
        reason = "score_missing"
    elif percentile_basis:
        if percentile is not None:
            value = 100 * (1 - percentile)
        else:
            reason = "percentile_missing"
    else:
        value = fv.grade_score
        if value is None:
            reason = "grade_score_missing"
    if day is None or exam["date_conflict"]:
        reason = "exact_date_missing"
    elif same_day:
        reason = "same_day_exams"
    window_day = day if not exam["date_conflict"] else None
    if exam.get("window_mode") == "between_exams":
        # 区间口径：上一次考试次日至本次考试前；首场（同年级无前场）自
        # 本学期开始。span_start 由调用方按考试日期解析好放在 exam 上
        # （attention 等复用方不带该键 → 走 fixed 既有口径）。
        if window_day and previous_day:
            start = previous_day + timedelta(days=1)
        elif window_day:
            start = exam.get("span_start")
        else:
            start = None
    else:
        start = max(window_day - timedelta(days=exam["window_days"]), previous_day + timedelta(days=1)) if window_day and previous_day else (
            window_day - timedelta(days=exam["window_days"]) if window_day else None)
    homework = _window(events, pid, start, day, db=db, exam=exam) if start is not None else None
    if reason is None and (homework is None or homework["eligible"] < MIN_HOMEWORK):
        reason = "insufficient_homework"
    if reason is None and homework["unknown_batches"] > homework["eligible"]:
        reason = "denominator_unknown_over_half"
    # C2/#15：fixed 口径下理论窗口 [考试日-N, 考试日) 与上一场窗口有交集时，
    # 实际窗口已从上一场次日截断——如实标注截断与落在重叠区的有效应交批次
    # （这些批次不会被重复计入两场提交率；按截断口径只计入上一场或不计入）。
    # 批次按人按批统计（同日多批不合并），与 _window 共用 _counts_toward_denominator
    # 的有效应交口径：请假、忘带与出勤异常行不计入；分母未知批次不进任何人的
    # 分母，不算重叠应交。日期范围单独返回，避免把天数显示成批数。
    # between_exams 区间口径天然不重叠，恒不标注。
    untruncated_start = (window_day - timedelta(days=exam["window_days"])) if (
        window_day and exam.get("window_mode") != "between_exams") else None
    truncated = bool(
        start is not None and untruncated_start is not None and start > untruncated_start)
    overlap_batches = 0
    overlap_first = overlap_last = None
    if truncated and previous_day:
        for ev_item in events:
            assigned, known, expected, rows = ev_item[:4]
            corr_meta = ev_item[4] if len(ev_item) > 4 else None
            if not (untruncated_start <= assigned < previous_day):
                continue
            if _event_excluded_for_exam(db, corr_meta, exam):
                continue
            if not known or pid not in expected:
                continue
            if not _counts_toward_denominator(rows.get(pid)):
                continue
            overlap_batches += 1
            if overlap_first is None or assigned < overlap_first:
                overlap_first = assigned
            if overlap_last is None or assigned > overlap_last:
                overlap_last = assigned
    return dict(exam_key=exam["key"], exam_name=exam["exam_name"], exam_date=day.isoformat() if day else None,
        grade=grade, basis=basis, raw_score=raw, percentile=_rounded(percentile) if basis == "grade_percentile" else None,
        achievement=_rounded(value), window_start=start.isoformat() if start else None,
        window_end=(day - timedelta(days=1)).isoformat() if day and start is not None and start < day else None,
        window_truncated=truncated,
        window_start_untruncated=untruncated_start.isoformat() if truncated else None,
        overlap_batches=overlap_batches,
        overlap_first_date=overlap_first.isoformat() if truncated and overlap_first else None,
        overlap_last_date=overlap_last.isoformat() if truncated and overlap_last else None,
        homework=homework, pair_reason=reason, gain=None, submission_change=None)


def _summarize(pid, name, alias, labels, timeline, uncertain_order=False):
    level, gain, quality = [], [], []
    previous = None
    unordered = uncertain_order or any(p["exam_date"] is None for p in timeline)
    for point in timeline:
        h = point["homework"]
        # No bridging over missing exams, uncertain dates, or a grade change.
        if (not unordered and previous is not None and point["achievement"] is not None
                and previous["achievement"] is not None and point["exam_date"] and previous["exam_date"]
                and point["exam_date"] > previous["exam_date"]
                and point["grade"] == previous["grade"] and point["basis"] == previous["basis"]
                and point["pair_reason"] not in ("same_day_exams", "exact_date_missing", "grade_conflict")
                and previous["pair_reason"] not in ("same_day_exams", "exact_date_missing", "grade_conflict")):
            point["gain"] = _rounded(point["achievement"] - previous["achievement"])
            prev_h = previous["homework"]
            if h and prev_h and h["submission_rate"] is not None and prev_h["submission_rate"] is not None:
                point["submission_change"] = _rounded(h["submission_rate"] - prev_h["submission_rate"])
        if point["pair_reason"] is None:
            level.append((h["submission_rate"], point["achievement"]))
            if point["gain"] is not None:
                gain.append((h["submission_rate"], point["gain"]))
            if h["evaluated"] >= MIN_EVALUATIONS and h["evaluation_coverage"] >= .5:
                quality.append((h["negative_rate"], point["achievement"]))
        previous = point
    grades = {p["grade"] for p in timeline if p["grade"] is not None}
    mixed = len(grades) > 1
    correlations = {key: _correlation(pairs) for key, pairs in
                    (("submission", level), ("progress", gain), ("negative", quality))}
    if mixed:
        for result in correlations.values():
            result.update(r=None, rho=None, tau=None, reason="mixed_grades", rho_without_one=None, tau_without_one=None, sensitive=False)
    if not mixed:
        if correlations["negative"]["reason"] == "insufficient_exams":
            correlations["negative"]["reason"] = "insufficient_evaluations"
        if correlations["progress"]["reason"] == "insufficient_exams":
            correlations["progress"]["reason"] = "insufficient_progress_pairs"
    caveats = []
    if unordered:
        caveats.append("部分考试日期不完整，无法确认相邻顺序，暂不计算较上次进步。")
    truncated_points = [p for p in timeline if p.get("window_truncated")]
    if truncated_points:
        caveats.append(
            f"{len(truncated_points)} 场考试的考前窗口与上一场有重叠，已从上一场考试次日截断，"
            "重叠批次不会重复计入两场提交率。"
        )
    if len(level) < 10:
        caveats.append("有效考试较少，结果仅供初步观察；4场是展示策略，不代表稳定关系或统计显著。")
    if level and max(x for x, _ in level) - min(x for x, _ in level) < .1:
        caveats.append("提交率集中，难以区分变化；请结合明确评价与作业内容观察。")
    if level and len({x for x, _ in level}) < 3:
        caveats.append("提交率不同取值少，并列较多，相关方向容易受少数考试影响。")
    if len(quality) < MIN_EXAMS:
        caveats.append("明确评价覆盖不足的窗口未参与评价关联；没有评价不等于作业质量好。")
    if any(p["homework"] and p["homework"]["unknown_batches"] for p in timeline):
        caveats.append("有未记录应交名单的批次被排除；提交率只统计已明确应交名单的作业。")
    if any(r["sensitive"] for r in correlations.values()):
        caveats.append("删去一场考试后相关方向或大小明显变化，暂不据此判断稳定关系。")
    latest = next((p for p in reversed(timeline) if p["exam_date"]), None)
    if not level:
        advice = "先核对考试指标与考前收交记录，补齐缺失后再观察个人趋势。"
    elif correlations["submission"]["reason"] == "homework_unchanged" or max(x for x, _ in level) - min(x for x, _ in level) < .1:
        advice = "收交率变化很少，优先记录订正、准确性等明确评价，再结合考试变化回看。"
    elif latest and latest["gain"] is not None and latest["gain"] < 0:
        advice = "回看最近一次考试的错题与作业内容，区分完成、理解和迁移；记录跟进后继续观察。"
    else:
        advice = "结合逐场变化选择一次具体跟进，持续记录后再回看；暂不把同向变化解释为作业带来的提分。"
    return dict(person_id=pid, name=name, alias=alias, class_labels=labels, timeline=timeline,
                correlations=correlations, latest_change=latest, paired_n=len(level),
                excluded_reasons=dict(Counter(p["pair_reason"] for p in timeline if p["pair_reason"])),
                advice=advice, caveats=caveats)


def student_homework_analysis(db, scope, subject=None, window_days=14,
                              homework_type=None, person_id=None, end_exam_name=None, grade=None,
                              window_mode="fixed"):
    ctx = _as_context(scope)
    if window_days not in (14, 30) or isinstance(window_days, bool):
        raise InvalidScopeParam("window_days 必须是14或30")
    if grade is not None and grade not in (1, 2, 3):
        raise InvalidScopeParam("grade 必须是1、2或3")
    if window_mode not in WINDOW_MODES:
        raise InvalidScopeParam("window_mode 必须是 fixed 或 between_exams")
    if ctx.mode == "teaching":
        subject = ctx.subject
    subject = (subject or "").strip()
    if not subject or subject == "考勤":
        raise InvalidScopeParam("请选择作业和成绩的同一学科")
    if person_id is not None and person_id not in ctx.member_person_ids:
        raise ResourceOutOfScope("person not in current scope")
    classes, all_exams = _catalog(db, ctx, subject)
    exams = [e for e in all_exams if grade is None or e["grade"] == grade]
    unordered_people = set().union(*(e["members"] for e in exams if e["date"] is None or e["date_conflict"]))
    cutoff_note = ""
    if end_exam_name:
        matches = [e for e in all_exams if e["key"] == end_exam_name or e["exam_name"] == end_exam_name or e["key"].rsplit(":grade:", 1)[0] == end_exam_name or (end_exam_name.startswith("legacy:") and e["exam_name"] == end_exam_name[7:].rsplit("|", 1)[0] and str(e["date"] or "") == end_exam_name.rsplit("|", 1)[1])]
        if len(matches) > 1 and grade is not None:
            matches = [e for e in matches if e["grade"] == grade]
        if not matches:
            raise ResourceOutOfScope("截止考试不在当前学科和班级范围")
        if len(matches) > 1:
            raise InvalidScopeParam("截止考试同名，请先选择明确年级和班级")
        anchor = matches[0]
        if anchor["date"] is None or anchor["date_conflict"]:
            # Without a day, ordering earlier exams is unknowable; show this one.
            exams = [e for e in exams if e["key"] == anchor["key"]]
            cutoff_note = "截止考试日期不完整或冲突，无法确定此前范围，本次只保留截止场明细。"
        else:
            exams = [e for e in exams if e["date"] is not None and e["date"] <= anchor["date"]]
    events = _homework_events(db, ctx, subject, homework_type)
    # 区间口径的学期起点按考试日期解析一次（exam dict 为各学生共享对象，
    # 同一场考试起点一致）；fixed 口径不用。
    semester_spans = _semester_spans(db, ctx.academic_year_id) if window_mode == "between_exams" else []
    ids = [person_id] if person_id is not None else list(ctx.member_person_ids)
    names = q.names_for(db, ids)
    aliases = q.aliases_for(db, ids, ctx.mode, ctx.academic_year_id)
    # Current roster classes for labels/filtering, never inferred from names.
    members_by_class = {cid: set(q.members_at(db, ctx.mode, [cid], ctx.as_of)) for cid in classes}
    students = []
    for pid in ids:
        relevant = [e for e in exams if pid in e["members"]]
        own_classes = [c for cid, c in classes.items() if pid in members_by_class[cid]]
        if grade is not None and not relevant and not any(c.grade == grade for c in own_classes):
            continue
        days = Counter(e["date"] for e in relevant if e["date"] is not None)
        timeline = []
        prev_by_grade = {}
        for exam in relevant:
            exam["window_days"] = window_days
            exam["window_mode"] = window_mode
            exam["span_start"] = _semester_start(semester_spans, exam["date"])
            previous_day = prev_by_grade.get(exam["grade"])
            timeline.append(_observation(exam, pid, events, previous_day, days[exam["date"]] > 1, db=db))
            if exam["date"] is not None and not exam["date_conflict"]:
                prev_by_grade[exam["grade"]] = exam["date"]
        students.append(_summarize(pid, names.get(pid), aliases.get(pid), [c.label for c in own_classes], timeline,
                                   uncertain_order=pid in unordered_people))
    students.sort(key=lambda s: q.roster_sid_sort_key(s["alias"], None, s["name"], s["person_id"]))
    window_note = ("不含考试当日与考后作业；提交率统计区间为上一次考试次日至本次考试前，"
                   "首场考试自本学期开始（学期取作业学期设置）。"
                   if window_mode == "between_exams" else
                   "不含考试当日与考后作业，窗口不重复使用上一场考前作业；"
                   "窗口与上一场重叠时从上一场次日截断并在明细标注重叠批次。")
    return dict(calc_version="student-homework-v2", mode=ctx.mode, academic_year_id=ctx.academic_year_id,
                subject=subject, window_days=window_days, window_mode=window_mode, end_exam_name=end_exam_name,
                minimum_exams=MIN_EXAMS, minimum_homework=MIN_HOMEWORK, students=students,
                note="成绩标准按学科区分：高一全科和高二/三语数英用年级百分位（越小越靠前，计算时转换为 100−前百分比）；"
                     "高二/三六选科（物化生政史地）用等级分。"
                     + window_note +
                     "相关性仅反映该学生的同步变化，不代表作业直接带来提分；时间变化、考试内容和记录偏差仍可能影响结果。" + cutoff_note)
