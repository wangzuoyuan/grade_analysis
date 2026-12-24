"""关注回看：B2 主/次标签选人，B3 比较事实，C4 逐条复查。

旧 research API 保持兼容。本服务不写库；历史名单只由起点决定。
"""
from datetime import date, timedelta

from app.analysis import definitions as defs
from app.analysis import validity as val
from app.api import _queries as q
from app.api.homework import _person_events, _stats_excluded_ids, _visible_assignments, _parse_expected_ids
from app.core.errors import InvalidScopeParam
from app.diagnosis import thresholds as th
from app.diagnosis.changes import _ensure_exams_readable, _exam_date_of, student_change_decomposition
from app.diagnosis.features import (
    class_features,
    class_features_at_anchors,
    _group_exams,
    _homework_from,
    resolve_exam_key,
)
from app.diagnosis.research import (
    _check_year, _metric_options, _metric_change_of, _intervention_notes,
    LIMITATIONS_RETROSPECTIVE, rules_version_combined,
)
from app.diagnosis.interventions import (
    query_follow_ups,
    recommended_action_for_reason,
    target_items,
)
from app.diagnosis.review import metric_meta_or_422, unit_of_metric, metric_points, review_contrast
from app.diagnosis.types import LEGACY_TYPE_FACT_CODES, classify_student

CALC_VERSION = "p3-focus-v1"
# 仅用于本页变化展示；不修改诊断类型。百分点/等级分阈值为待校准的暂定值。
DISPLAY_THRESHOLDS = {"rank": th.TREND_DIRECTION_MIN_CHANGE, "percentile": 5, "grade_score": 3}


def _display_thresholds(db):
    return {**DISPLAY_THRESHOLDS, "rank": th.get_trend_thresholds(db)["direction_rank_change"]}


# 11 个历史类型名（A5 / #7 起只作兼容筛选口径）：事实引擎按 legacy_types 映射，
# 选人不再依赖「唯一主类型」；综合风险型保留为筛选（≥2 个风险维度），不作为标签。
PROBLEMS = ("明显偏科型", "持续下滑型", "短期下滑型", "临界下滑型", "稳定临界型", "临界上升型", "作业风险型", "综合风险型", "持续进步型", "稳定优秀型", "高位波动型")
TEACHING_PROBLEMS = ("持续下滑", "明显下滑", "作业风险型", "持续需要支持")


def _teaching_rows_at_anchor(
    db,
    ctx,
    problem,
    suppressed,
    *,
    anchor_exam_key=None,
    anchor_exam_name=None,
    anchor_exam_date=None,
):
    """教学域按起点考试唯一键（或当前）选人，严格限定任教学科，绝不跨域读班主任数据。"""
    from collections import Counter
    from app.diagnosis.attention import _learning_signals, read_settings, slice_teaching_exams_to_anchor
    from app.diagnosis.student_homework import _catalog, _observation
    from app.api.homework import homework_warnings
    from app.db.workspace_models import AcademicYear

    settings = read_settings(db, ctx)
    ay = db.get(AcademicYear, ctx.academic_year_id)
    _classes, exams = _catalog(db, ctx, ctx.subject)
    exams = [e for e in exams if e["date"] is None or e["date"] <= ctx.as_of]
    anchor_date = ctx.as_of
    if anchor_exam_key or anchor_exam_name:
        exams, matched_anchor = slice_teaching_exams_to_anchor(
            exams,
            anchor_exam_key=anchor_exam_key,
            anchor_exam_name=anchor_exam_name,
            anchor_exam_date=anchor_exam_date,
        )
        if matched_anchor is None or matched_anchor.get("date") is None:
            return [], False
        anchor_date = matched_anchor["date"]
    names = q.names_for(db, list(ctx.member_person_ids))
    hw_map = {}
    if problem == "作业风险型" and ay is not None:
        end = min(anchor_date, ay.end_date)
        start = max(ay.start_date, end - timedelta(days=29))
        if start <= end:
            warnings = homework_warnings(
                mode="teaching",
                academic_year_id=ctx.academic_year_id,
                teaching_class_id=ctx.class_ids[0] if len(ctx.class_ids) == 1 else None,
                subject=ctx.subject,
                min_missing=1,
                min_streak=2,
                date_from=start.isoformat(),
                date_to=end.isoformat(),
                db=db,
            ).model_dump()
            for w in warnings.get("students", []):
                hw_map[w["person_id"]] = f"连续缺交 {w['current_streak']} 天"
    result = []
    for pid in ctx.member_person_ids:
        if problem == "作业风险型":
            if pid in suppressed or pid not in hw_map:
                continue
            result.append(
                {
                    "person_id": pid,
                    "name": names.get(pid),
                    "reason": hw_map[pid],
                    "main_type": "作业风险型",
                    "is_secondary": False,
                    "features": {},
                }
            )
            continue
        relevant = [e for e in exams if pid in e["members"]]
        days = Counter(e["date"] for e in relevant if e["date"])
        pts = []
        for ex in relevant:
            ex["window_days"] = 14
            p = _observation(ex, pid, [], None, bool(ex["date"] and days[ex["date"]] > 1))
            reason = None if p["pair_reason"] == "insufficient_homework" else p["pair_reason"]
            pts.append(
                {
                    **{
                        k: p[k]
                        for k in (
                            "exam_key",
                            "exam_name",
                            "exam_date",
                            "grade",
                            "basis",
                            "achievement",
                            "percentile",
                        )
                    },
                    "reason": reason,
                }
            )
        sigs = _learning_signals(pts, settings)
        hit = next((s for s in sigs if s["title"] == problem), None)
        if hit is not None:
            result.append(
                {
                    "person_id": pid,
                    "name": names.get(pid),
                    "reason": hit["detail"],
                    "main_type": hit["title"],
                    "is_secondary": False,
                    "features": {},
                }
            )
    return result, True


LEGACY_TYPE_LABELS = {
    "明显偏科型": "相对偏弱", "持续下滑型": "持续下降", "短期下滑型": "短期下降",
    "临界下滑型": "临界段 + 下降", "稳定临界型": "临界段 + 稳定", "临界上升型": "临界段 + 进步",
    "作业风险型": "作业异常", "综合风险型": "多项风险（历史口径）", "持续进步型": "持续进步",
    "稳定优秀型": "高分段 + 稳定", "高位波动型": "高分段 + 波动",
}
COMPOSITE_FACE_CODES = (
    ("short_term_decline", "sustained_decline"), ("position_weak",),
    ("relative_weakness",), ("homework_missing_30d", "homework_streak"),
)


def _problem_evidence(typed: dict, problem: str) -> str:
    """历史类型名对应的可查证依据：支撑它的事实句（不是类型标签本身）。"""
    facts = typed.get("facts") or []
    if problem == "综合风险型":
        hit = [fact for fact in facts if any(fact["code"] in group for group in COMPOSITE_FACE_CODES)]
        return "；".join(fact["detail"] for fact in hit) or problem
    codes = LEGACY_TYPE_FACT_CODES.get(problem, ())
    details = [fact["detail"] for fact in facts if fact["code"] in codes]
    if details:
        return "；".join(details)
    return next((item["basis"] for item in typed.get("evidence") or [] if item["type"] == problem), problem)


def _rows(cls, problem, suppressed):
    result = []
    for row in cls.get("students", []):
        features = row.get("features") or {}
        if problem == "作业风险型" and row["person_id"] in suppressed:
            continue
        typed = classify_student(features)
        # 历史类型兼容筛选：该生的任一历史类型命中即入选
        if problem not in (typed.get("legacy_types") or []):
            continue
        result.append({**row, "reason": _problem_evidence(typed, problem), "main_type": typed.get("main_type"), "is_secondary": problem != typed.get("main_type")})
    return result


def focus_cohorts(db, ctx):
    """当前名单一次提供；历史日期不可证明时不生成伪历史队列（支持班主任与教学双域）。"""
    exams = q.readable_exam_summaries(db, ctx)
    suppressed = _stats_excluded_ids(db, ctx.data_domain, ctx.class_ids)
    cohorts = []
    if ctx.mode == "teaching":
        exam_meta = []
        for e in exams:
            has_exact = bool(e.get("exam_date") and len(str(e["exam_date"])) == 10)
            exam_meta.append(
                {
                    "exam_name": e["exam_name"],
                    "exam_key": _summary_group_key(e),
                    "exam_date": e["exam_date"],
                    "historical_available": has_exact,
                }
            )
        for basis, entry in [("current_time_point", None)] + [
            ("exam_anchor", e) for e in exam_meta if e["historical_available"]
        ]:
            ekey = entry["exam_key"] if entry else None
            ename = entry["exam_name"] if entry else None
            edate = entry["exam_date"] if entry else None
            for problem in TEACHING_PROBLEMS:
                members, ok = _teaching_rows_at_anchor(
                    db,
                    ctx,
                    problem,
                    suppressed,
                    anchor_exam_key=ekey,
                    anchor_exam_name=ename,
                    anchor_exam_date=edate,
                )
                if not ok:
                    continue
                cohorts.append(
                    {
                        "cohort": f"focus:{problem}@{ekey}" if ekey else f"current-focus:{problem}",
                        "kind": "focus",
                        "type_name": problem,
                        "exam_name": ename,
                        "exam_key": ekey,
                        "membership_basis": basis,
                        "student_count": len(members),
                        "person_ids": [r["person_id"] for r in members],
                    }
                )
        from app.diagnosis.interventions import options_for

        return {
            "calc_version": CALC_VERSION,
            "mode": "teaching",
            "default_membership_basis": "exam_anchor",
            "as_of": ctx.as_of.isoformat(),
            "academic_year_id": ctx.academic_year_id,
            "exams": exam_meta,
            "cohorts": cohorts,
            "metric_options": options_for(db, ctx),
            "display_thresholds": _display_thresholds(db),
            "limitations": [LIMITATIONS_RETROSPECTIVE],
        }
    anchor_keys = [e.get("exam_key") or e["exam_name"] for e in exams]
    anchored = class_features_at_anchors(db, ctx, ctx.academic_year_id, anchor_keys)
    current = anchored[None]  # 多锚点读取已包含当前桶，无须再次查询整班事实
    for basis, entry, cls in [("current_time_point", None, current)] + [
        ("exam_anchor", e, anchored[e.get("exam_key") or e["exam_name"]]) for e in exams
        if (anchored[e.get("exam_key") or e["exam_name"]].get("anchor") or {}).get("date_resolved")
    ]:
        ekey = _summary_group_key(entry) if entry is not None else None
        ename = entry["exam_name"] if entry is not None else None
        for problem in PROBLEMS:
            members = _rows(cls, problem, suppressed)
            # 保留零人数供切换时说明，避免老师不知道该问题能否筛选。
            cohorts.append({
                "cohort": f"focus:{problem}@{ekey}" if ekey else f"current-focus:{problem}",
                "kind": "focus", "type_name": problem, "exam_name": ename, "exam_key": ekey,
                # 历史类型名对应的事实口径名称（展示用；筛选仍用 type_name）
                "type_label": LEGACY_TYPE_LABELS.get(problem, problem),
                "membership_basis": basis, "student_count": len(members),
                "person_ids": [r["person_id"] for r in members],
            })
    return {"calc_version": CALC_VERSION, "mode": "homeroom", "default_membership_basis": "exam_anchor",
            "as_of": ctx.as_of.isoformat(), "academic_year_id": ctx.academic_year_id,
            # 展示用名称 + 稳定定位键（修复 3，键空间=B1 分组键：无事件事实
            # exam_key==exam_name），前端切换/回看传 key 或唯一名均可
            "exams": [{"exam_name": e["exam_name"], "exam_key": _summary_group_key(e),
                       "exam_date": e["exam_date"],
                       "historical_available": bool((anchored[e.get("exam_key") or e["exam_name"]].get("anchor") or {}).get("date_resolved"))} for e in exams],
            "cohorts": cohorts, "metric_options": _metric_options(db, ctx),
            # A5 / #7：规则版本随输出（选人按事实规则 + 历史类型兼容口径）
            "rules_version": rules_version_combined(),
            "rules_version_detail": {
                "features": th.CALC_VERSION, "facts": th.RULES_VERSION, "focus": CALC_VERSION,
            },
            "display_thresholds": _display_thresholds(db), "limitations": [LIMITATIONS_RETROSPECTIVE]}


def _selection(db, ctx, cohort, from_exam, from_entry=None):
    if cohort.startswith("current-focus:"):
        problem, anchor = cohort[len("current-focus:"):], None
    elif cohort.startswith("focus:") and "@" in cohort:
        problem, anchor = cohort[len("focus:"):].rsplit("@", 1)
        valid_anchors = {from_exam}
        if from_entry is not None:
            valid_anchors.add(from_entry.get("exam_name"))
            valid_anchors.add(from_entry.get("exam_key"))
            valid_anchors.add(_summary_group_key(from_entry))
        if anchor not in valid_anchors:
            raise InvalidScopeParam("历史关注名单必须按起点考试判定")
    else:
        raise InvalidScopeParam("请选择关注问题")
    suppressed = _stats_excluded_ids(db, ctx.data_domain, ctx.class_ids)
    if ctx.mode == "teaching":
        if problem not in TEACHING_PROBLEMS:
            raise InvalidScopeParam("未知的教学关注问题")
        if anchor is not None and from_entry is not None:
            members, ok = _teaching_rows_at_anchor(
                db,
                ctx,
                problem,
                suppressed,
                anchor_exam_key=_summary_group_key(from_entry),
                anchor_exam_name=from_entry["exam_name"],
                anchor_exam_date=from_entry.get("exam_date"),
            )
        else:
            members, ok = _teaching_rows_at_anchor(
                db, ctx, problem, suppressed, anchor_exam_key=anchor, anchor_exam_name=anchor
            )
        if anchor and not ok:
            raise InvalidScopeParam("起点考试日期不足，无法还原当时名单；请切换当前问题学生")
        return problem, members, "exam_anchor" if anchor else "current_time_point"
    if problem not in PROBLEMS:
        raise InvalidScopeParam("未知的关注问题")
    homeroom_anchor = (
        from_entry.get("exam_key") if (anchor is not None and from_entry is not None) else anchor
    )
    cls = class_features(db, ctx, ctx.academic_year_id, anchor_exam=homeroom_anchor)
    if anchor and not (cls.get("anchor") or {}).get("date_resolved"):
        raise InvalidScopeParam("起点考试日期不足，无法还原当时名单；请切换当前问题学生")
    return problem, _rows(cls, problem, suppressed), "exam_anchor" if anchor else "current_time_point"


def _direction(change, unit, display_thresholds=None):
    t = (display_thresholds or DISPLAY_THRESHOLDS)[unit]
    oriented = change if unit == "grade_score" else -change
    return "进步" if oriented >= t else "退步" if oriented <= -t else "未达变化阈值"


def _metric_sides(decomposition, meta, unit):
    rows = decomposition.get("totals" if unit == "rank" else "subjects", [])
    key = "total_type" if unit == "rank" else "subject"
    row = next((r for r in rows if r[key] == meta["key"]), {})
    field = {"rank": "rank", "percentile": "percentile", "grade_score": "grade_score"}[unit]
    factor = 100 if unit == "percentile" else 1
    return {side: (row.get(side) or {}).get(field) * factor if (row.get(side) or {}).get(field) is not None else None for side in ("from", "to")}


def _imbalance(db, ctx, pid, decomposition, from_exam, to_exam, member):
    # B3 提供单科前后值，基准百分位按同场可读事实取值，不用名次估算。
    # 修复 3：buckets 的键是分组 key（event:N / 无事件=考试名），入参传
    # key 或唯一考试名都先 resolve_exam_key 归一，绝不拿名称直查 key 空间。
    buckets = _group_exams(q.readable_facts(db, ctx, member_ids=[pid]), db)
    base = {}
    for side, exam in (("from", from_exam), ("to", to_exam)):
        key = resolve_exam_key(buckets, exam)
        fact = (buckets.get(key) or {}).get("totals", {}).get("主三门") if key is not None else None
        fv = val.evaluate_fact_validity(fact, total_type="主三门") if fact is not None else None
        base[side] = fv.grade_percentile if fv is not None and fv.is_valid else None
    severe = set(((member.get("features") or {}).get("indicators") or {}).get("imbalance", {}).get("severe", []))
    details = []
    for row in decomposition.get("subjects", []):
        if row["subject"] not in severe:
            continue
        fp, tp = row["from"].get("percentile"), row["to"].get("percentile")
        fg = round((fp - base["from"]) * 100, 2) if fp is not None and base["from"] is not None else None
        tg = round((tp - base["to"]) * 100, 2) if tp is not None and base["to"] is not None else None
        if fg is None or tg is None:
            verdict = "暂不可比"
        elif tg < fg and tp > fp:
            verdict = "差距缩小，但该科退步"
        elif tg <= fg - DISPLAY_THRESHOLDS["percentile"] and tp <= fp:
            verdict = "短板差距缩小，且该科未退步"
        elif tg >= fg + DISPLAY_THRESHOLDS["percentile"]:
            verdict = "短板差距扩大"
        else:
            verdict = "差距未达变化阈值"
        details.append({"subject": row["subject"], "from_percentile": round(fp * 100, 2) if fp is not None else None,
                        "to_percentile": round(tp * 100, 2) if tp is not None else None,
                        "from_overall_percentile": round(base["from"] * 100, 2) if base["from"] is not None else None,
                        "to_overall_percentile": round(base["to"] * 100, 2) if base["to"] is not None else None,
                        "from_gap": fg, "to_gap": tg, "verdict": verdict,
                        "missing_reason": row.get("missing_reason") if fg is None or tg is None else None})
    valid = [r for r in details if r["from_gap"] is not None and r["to_gap"] is not None]
    # 多个短板不合并成虚假单一名次贡献；逐科展示，人数分类仅作提示。
    if not valid:
        verdict = "暂不可比"
    elif any(r["verdict"] == "差距缩小，但该科退步" for r in valid):
        verdict = "需核查：差距缩小但单科退步"
    elif any(r["verdict"] == "短板差距扩大" for r in valid):
        verdict = "短板差距扩大"
    elif all(r["verdict"] == "短板差距缩小，且该科未退步" for r in valid):
        verdict = "短板有所改善" if len(valid) == len(details) else "部分学科改善，其余暂不可比"
    else:
        verdict = "短板仍需关注"
    return details, verdict, bool(valid)


def _homework_compare(db, ctx, pid, from_day, to_day):
    if from_day is None or to_day is None:
        return {"comparable": False, "reason": "考试日期不足，无法确定两个作业窗口"}
    events, axes = _person_events(db, ctx, pid, academic_year_id=ctx.academic_year_id)
    visible = {a.id: (a, mapping) for a, mapping in _visible_assignments(db, ctx, active_only=True)}
    events = [(a, submission) for a, submission in events if a.id in visible]
    axes = {key: [a for a in axis if a.id in visible] for key, axis in axes.items()}
    sides = {}
    for side, end in (("from", from_day), ("to", to_day)):
        start = end - timedelta(days=29)
        behavior = _homework_from(ctx.mode, events, axes, end)
        # 只计该生被明确纳入应交名单的有效作业批次；旧无分母不能冒充全交。
        # event 包含明确应交的默认已交行及真实例外行；同班但未要求该生提交的
        # 批次不能算该生的缺分母旧记录。
        batches = {a.id: a for a, _ in events if a.subject != "考勤" and start <= a.assigned_date <= end}
        eligible = [a for a in batches.values() if pid in {visible[a.id][1].get(source_id) if visible[a.id][1] is not None else source_id for source_id in _parse_expected_ids(a.expected_members_json)}]
        sides[side] = {"start": start.isoformat(), "end": end.isoformat(), "missing": behavior["missing_30d"],
                       "streak_days": behavior["current_streak_days"], "valid_batches": len(eligible),
                       "subjects": sorted({a.subject for a in eligible}), "legacy_batches": len(batches) - len(eligible)}
    comparable = all(s["valid_batches"] > 0 and s["legacy_batches"] == 0 for s in sides.values())
    return {**sides, "comparable": comparable,
            "reason": "缺交次数受批次数和学科构成影响，先核对覆盖，再判断是否改善" if comparable else "无有效应交名单或窗口覆盖不足，不能把缺交次数下降认作改善"}


def _resolve_summary(summaries, given):
    """入参考试标识（exam_key 或唯一考试名）→ readable_exam_summaries 条目。

    修复 3：同名多场时只有 exam_key 能唯一定位（名称匹配 >1 条 → None，
    绝不静默取第一条）；summary 的 legacy 键（legacy:名称|日期）与 B1
    分组键（名称）在此统一被 exam_key/exam_name 双收覆盖。"""
    matches = [
        e for e in summaries
        if e.get("exam_key") == given or e["exam_name"] == given
    ]
    return matches[0] if len(matches) == 1 else None


def _summary_group_key(entry):
    """summary 条目 → B1 _group_exams 键空间（事件=event:N；legacy=考试名）。"""
    key = entry.get("exam_key") or entry["exam_name"]
    return entry["exam_name"] if str(key).startswith("legacy:") else key


def focus_outcome(db, ctx, cohort, from_exam, to_exam, metric):
    _check_year(ctx, ctx.academic_year_id)
    if from_exam == to_exam:
        raise InvalidScopeParam("请选择不同的起点与终点考试")
    _ensure_exams_readable(db, ctx, [from_exam, to_exam])
    # 校验考试顺序与时间线过滤一律按稳定 key（修复 3）：入参传 key 或唯一
    # 考试名均先解析到同一 summary 条目，输出展示用人类可读名称。
    summaries = q.readable_exam_summaries(db, ctx)
    from_entry, to_entry = _resolve_summary(summaries, from_exam), _resolve_summary(summaries, to_exam)
    if from_entry is None or to_entry is None:
        bad = from_exam if from_entry is None else to_exam
        raise InvalidScopeParam(
            "考试不在当前范围的回看清单中（同名多场请用 exam_key 定位）",
            details={"exam_name": bad, "available_exams": [
                f"{e['exam_name']} ({_summary_group_key(e)})" for e in summaries]},
        )
    from_label, to_label = from_entry["exam_name"], to_entry["exam_name"]
    group_keys = [_summary_group_key(e) for e in summaries]  # summary 序=日期降序
    from_key, to_key = _summary_group_key(from_entry), _summary_group_key(to_entry)
    if group_keys.index(from_key) <= group_keys.index(to_key):
        raise InvalidScopeParam("终点考试必须晚于起点考试")
    problem, members, basis = _selection(db, ctx, cohort, from_exam, from_entry=from_entry)
    problem_metric = metric in ("problem:imbalance", "problem:homework")
    if metric == "problem:imbalance" and problem != "明显偏科型":
        raise InvalidScopeParam("偏科指标仅适用于偏科关注名单")
    if metric == "problem:homework" and problem != "作业风险型":
        raise InvalidScopeParam("作业指标仅适用于作业风险名单")
    meta = metric_meta_or_422(db, ctx, metric) if not problem_metric else None
    unit = unit_of_metric(meta) if meta else "percentile" if metric == "problem:imbalance" else "count"
    display_thresholds = _display_thresholds(db)
    notes = _intervention_notes(db, ctx)
    note_counts = {}
    for note in notes:
        note_counts[note.person_id] = note_counts.get(note.person_id, 0) + 1
    students, excluded = [], []
    from_day, to_day = _exam_date_of(db, ctx, from_exam), _exam_date_of(db, ctx, to_exam)
    ascending = list(reversed(group_keys))  # 升序时间线
    lo, hi = ascending.index(from_key), ascending.index(to_key)
    window_keys = set(ascending[lo:hi + 1])
    for member in members:
        pid = member["person_id"]
        decomposition = student_change_decomposition(db, ctx, pid, from_exam, to_exam)
        row = {"person_id": pid, "name": member.get("name"), "reason": member["reason"],
               "main_type": member["main_type"], "is_secondary": member["is_secondary"],
               "follow_up_count": note_counts.get(pid, 0), "change": None, "from_value": None, "to_value": None,
               "imbalance": [], "homework": None, "timeline": [], "missing_reason": None}
        if metric == "problem:imbalance":
            details, direction, comparable = _imbalance(db, ctx, pid, decomposition, from_exam, to_exam, member)
            row.update(imbalance=details, direction=direction, comparable=comparable)
            if not comparable:
                row["missing_reason"] = "原短板学科或主三门基准缺考／缺少百分位，暂不可比"
                row["incomparable_reason_code"] = "percentile_missing"
                row["recommended_action"] = recommended_action_for_reason(
                    "percentile_missing", ctx.mode, allow_classroom_evidence=False
                )
        elif metric == "problem:homework":
            h = _homework_compare(db, ctx, pid, from_day, to_day)
            row.update(homework=h, comparable=h["comparable"], direction="核对作业覆盖" if h["comparable"] else "暂不可比")
            if not h["comparable"]:
                row["missing_reason"] = h["reason"]
                row["incomparable_reason_code"] = "homework_incomparable"
                row["recommended_action"] = recommended_action_for_reason(
                    "homework_incomparable", ctx.mode, allow_classroom_evidence=False
                )
        else:
            change, reason = _metric_change_of(decomposition, meta, unit)
            sides = _metric_sides(decomposition, meta, unit)
            row.update(change=change, from_value=sides["from"], to_value=sides["to"], comparable=change is not None,
                       missing_reason=reason, direction=_direction(change, unit, display_thresholds) if change is not None else "暂不可比")
            if change is None:
                code = reason or "no_comparable_exam"
                row["incomparable_reason_code"] = code
                row["recommended_action"] = recommended_action_for_reason(
                    code, ctx.mode, allow_classroom_evidence=False
                )
            points = metric_points(db, ctx, pid, metric)
            row["timeline"] = [{**p, "value": round(p["value"] * 100, 2) if unit == "percentile" and p["value"] is not None else p["value"]}
                               for p in points if p.get("exam_key") in window_keys]
        row["improved_preserved"] = bool(
            basis == "exam_anchor" and row["direction"] in ("进步", "短板有所改善")
        )
        if row["comparable"]:
            students.append(row)
        else:
            excluded.append(row)
    # 先呈现需要核查的人；不把关注排序当风险概率。
    students.sort(key=lambda r: (0 if any(s in r["direction"] for s in ("退步", "扩大", "需核查")) else 1, r["person_id"]))
    return {"calc_version": CALC_VERSION, "mode": ctx.mode, "as_of": ctx.as_of.isoformat(), "cohort": cohort, "problem": problem,
            "membership_basis": basis, "from_exam": from_label, "to_exam": to_label,
            "from_exam_key": from_key, "to_exam_key": to_key,
            "from_exam_date": from_day.isoformat() if from_day else None, "to_exam_date": to_day.isoformat() if to_day else None,
            "fixed_headers": {
                "from_label": f"起点：{from_label}（{from_day.isoformat() if from_day else '日期未知'}）",
                "to_label": f"终点：{to_label}（{to_day.isoformat() if to_day else '日期未知'}）",
            },
            "metric": metric, "metric_unit": unit, "threshold": display_thresholds.get(unit),
            "threshold_provisional": unit in ("percentile", "grade_score"),
            "selected_n": len(members), "comparable_n": len(students), "excluded_n": len(excluded),
            "students": students, "excluded_students": excluded,
            "summary": {"improved_n": sum(r["direction"] in ("进步", "短板有所改善") for r in students),
                        "needs_check_n": sum(any(w in r["direction"] for w in ("退步", "扩大", "需核查", "仍需", "部分", "覆盖")) for r in students)},
            "rules_version": rules_version_combined(),
            "rules_version_detail": {
                "features": th.CALC_VERSION, "facts": th.RULES_VERSION, "focus": CALC_VERSION,
            },
            "limitations": [LIMITATIONS_RETROSPECTIVE, "名单来自当前名册；历史转出学生不属于本次类型回看。"]}


def follow_ups(db, ctx, *, filter_key: str = "all", kind: str = "all", as_of=None):
    """统一跟进与到期复查列表（与行动首页共用 interventions.query_follow_ups）。"""
    unified = query_follow_ups(db, ctx, as_of=as_of, filter_key=filter_key, kind=kind)
    return {
        "calc_version": CALC_VERSION,
        "as_of": unified["as_of"],
        "timezone": unified["timezone"],
        "active_filter": unified["active_filter"],
        "active_kind": unified["active_kind"],
        "matched_n": unified["matched_n"],
        "records": unified["records"],
        "summary": unified["summary"],
        "counts": unified["counts"],
        "units": unified["units"],
        "date_windows": unified["date_windows"],
        "limitations": [LIMITATIONS_RETROSPECTIVE],
    }
