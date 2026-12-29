"""教学单科导入与官方质量分析。所有确认写入同一个事务。"""
import hashlib
import json
import secrets
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import or_, update
from sqlalchemy.orm import Session

from app.analysis import validity as val
from app.api import _queries as q, current_teacher_id, domain_endpoint
from app.core.errors import InvalidScopeParam, LinkVersionConflict, ResourceOutOfScope
from app.core.context import resolve_workspace_context
from app.db.models import get_db
from app.db.workspace_models import (AcademicYear, TeachingClass, TeachingClassMember,
    TeachingExamScope, TeachingComparisonRoster, TeachingClassQuality,
    ScoreFact, ImportBatch, WsStudentIdentity, WsStudentAlias)
from app.ingest.teaching_platform import parse, GRADE_LABELS, uses_percentile

router = APIRouter(prefix="/teaching/platform", tags=["teaching-platform"])
SCORE_FIELDS = ("score", "grade_score", "xueji_rank", "grade_percentile")


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def scope(db, year_id, grade, subject=None, target=None):
    ay = q.resolve_year(db, year_id)
    if grade not in (1,2,3):
        raise InvalidScopeParam("请明确选择高一、高二或高三")
    allowed = {r[0] for r in db.query(TeachingClass.subject).filter_by(academic_year_id=ay.id, status="active").all()}
    if not allowed:
        allowed = set(q.carryover_subjects(db, ay.id))
    subject = subject or (next(iter(allowed)) if len(allowed)==1 else None)
    if subject not in allowed:
        raise ResourceOutOfScope("学科不在本人任教范围")
    teacher_id = current_teacher_id(db)
    params,_,ids = q.build_teaching_params(db, ay.id, target, subject)
    params["grade"]=grade
    ctx = resolve_workspace_context(db, teacher_id, "teaching", params)
    tc = db.get(TeachingClass, target) if target else None
    if tc and (tc.grade not in (None,grade) or tc.academic_year_id != ay.id):
        raise InvalidScopeParam("目标教学班的年级或学年不匹配，请选择正确班级")
    return ay,subject,ctx,tc


from app.api import exam_events as events


def get_exam(db,s):
    query = db.query(TeachingExamScope).filter_by(academic_year_id=s["academic_year_id"],
        grade=s["grade"],subject=s["subject"],exam_name=s["exam_name"],exam_date=date.fromisoformat(s["exam_date"]))
    if s.get("resolved_event_id"):
        query = query.filter(TeachingExamScope.exam_event_id.in_(events.event_ids(db, s["resolved_event_id"])))
    elif s.get("exam_choice") == "new":
        query = query.filter(TeachingExamScope.exam_event_id.is_(None))
    return query.order_by(TeachingExamScope.id.desc()).first()


def get_roster(db,s):
    return db.query(TeachingComparisonRoster).filter_by(academic_year_id=s["academic_year_id"],
        grade=s["grade"],subject=s["subject"]).order_by(TeachingComparisonRoster.version.desc()).first()


def state(db,s,ctx):
    exam = get_exam(db,s)
    roster = get_roster(db,s)
    facts = db.query(ScoreFact).filter_by(data_domain="teaching",academic_year_id=s["academic_year_id"],
        subject=s["subject"],exam_name=s["exam_name"]).order_by(ScoreFact.id).all()
    aliases = db.query(WsStudentAlias).filter_by(data_domain="teaching").order_by(WsStudentAlias.id).all()
    from app.api.imports import _scope_snapshot
    return digest({"context":_scope_snapshot(ctx,s.get("teaching_class_id"),"platform"),
        "classes":[(t.id,t.grade,t.label,t.status) for t in db.query(TeachingClass).filter_by(academic_year_id=s["academic_year_id"],subject=s["subject"]).order_by(TeachingClass.id)],
        "members":[(m.id,m.identity_id,m.teaching_class_id,m.valid_from,m.valid_to) for m in db.query(TeachingClassMember).filter(TeachingClassMember.teaching_class_id.in_(list(ctx.class_ids))).order_by(TeachingClassMember.id)],
        "roster":(roster.version,roster.classes) if roster else None,
        "exam":(exam.id,exam.exam_date,exam.class_snapshot,exam.aggregates,exam.data_revision) if exam else None,
        "quality":[(v.id,v.metrics,v.data_revision) for v in db.query(TeachingClassQuality).filter_by(exam_id=exam.id).order_by(TeachingClassQuality.id)] if exam else [],
        "facts":[(f.id,f.identity_id,f.class_ref_id,f.teaching_exam_id,f.data_revision,*[getattr(f,k) for k in SCORE_FIELDS]) for f in facts],
        "aliases":[(a.id,a.identity_id,a.alias_value,a.academic_year_id,a.valid_from,a.valid_to) for a in aliases]})


def class_key(c):
    return c["class_kind"]+":"+c["class_label"]


def merged_files(s):
    students,classes,aggregates = {},{},[]
    errors=[]
    for f in s["files"]:
        if not f.get("parsed_ok"):
            errors.append({"file":f["filename"],"message":f.get("message")})
            continue
        for row in f["rows"]:
            row = {**row,"source":{"filename":f["filename"],"sheet":f["sheet"],"row":row["source_row"]}}
            row["field_sources"]={k:row["source"] for k in SCORE_FIELDS if row.get(k) is not None}
            old=students.get(row["alias"])
            if old:
                if old["name"]!=row["name"]:
                    errors.append({"alias":row["alias"],"message":"同学号不同姓名"})
                for k in SCORE_FIELDS:
                    if row.get(k) is not None and old.get(k) is not None and row[k]!=old[k]:
                        errors.append({"alias":row["alias"],"field":k,"existing":old[k],"incoming":row[k]})
                    elif row.get(k) is not None:
                        old[k]=row[k]
                        old["field_sources"][k]=row["source"]
            else:
                students[row["alias"]]=row
        for row in f["classes"]:
            key=class_key(row)
            old=classes.get(key)
            if old and any(old.get(k)!=row.get(k) for k in ("metrics","teacher_name","class_type")):
                errors.append({"class_label":row["class_label"],"message":"批内同班级统计不同"})
            classes[key]=row
        aggregates.extend(f["aggregates"])
    unique={digest({k:v for k,v in a.items() if k!="source"}):a for a in aggregates}
    return students,classes,list(unique.values()),errors


def identities(db,s,students,confirmations=None,new_aliases=(),enforce=False):
    from app.api.imports import _resolve_file_students
    mapping,new,conflicts,candidates = _resolve_file_students(db,"teaching",s["academic_year_id"],
        list(students.values()),date.fromisoformat(s["exam_date"]))
    if conflicts:
        # conflicts 只剩「本学年在册同号异名」；跨学年/未标学年的历史
        # 同号异名走 candidates（学号被新一届复用的正常形态），由用户在
        # 候选清单里显式选择接续或新建，不再整批 409 死锁。
        raise LinkVersionConflict("学号姓名冲突，整批拒绝",details={"conflicts":conflicts})
    confirmations=confirmations or {}
    by_alias={}
    for c in candidates:
        by_alias.setdefault(c["alias"],[]).append(c)
    invalid=[a for a in new_aliases if a not in by_alias]
    if invalid:
        raise InvalidScopeParam("identity_new_aliases 含未出现在候选清单的学号，声明无效",
            details={"invalid_aliases":sorted(invalid)})
    pending=[]
    for alias,choices in by_alias.items():
        if alias in new_aliases:
            # 显式新建：补进新建档队列（不接续历史 identity，历史学生记录不动）
            new.append(students[alias])
        elif alias in confirmations:
            if confirmations[alias] not in {c["person_id"] for c in choices}:
                raise InvalidScopeParam("所选身份不属于该学号的候选")
            mapping[alias]=confirmations[alias]
        else:
            pending.extend(choices)
    if enforce and pending:
        raise LinkVersionConflict("请先逐项确认历史身份",details={"identity_candidates":pending})
    return mapping,new,pending


def auto_assignments(db, s, mapping, students, ctx):
    """按学号自动分班：多个教学班的明细合并成一个文件时，学生身份由学号
    解析后，在其本人任教学科、年级匹配的教学班里找考试当日成员有效期
    覆盖该生的班级，唯一命中才归属。返回 ({alias: class_id}, errors)；
    无法唯一归属的学生逐个报错，沿用整批零写入防线。"""
    classes = [c for c in db.query(TeachingClass).filter_by(
        academic_year_id=s["academic_year_id"], subject=s["subject"]).order_by(TeachingClass.id)
        if c.id in ctx.class_ids and c.grade in (None, s["grade"])]
    at = date.fromisoformat(s["exam_date"])
    rows = db.query(TeachingClassMember.teaching_class_id, TeachingClassMember.identity_id).filter(
        TeachingClassMember.teaching_class_id.in_([c.id for c in classes]),
        TeachingClassMember.valid_from <= at,
        or_(TeachingClassMember.valid_to.is_(None), TeachingClassMember.valid_to >= at)).all()
    by_person = {}
    for cid, pid in rows:
        by_person.setdefault(pid, set()).add(cid)
    labels = {c.id: c.label for c in classes}
    assignments, errors = {}, []
    for alias in students:
        ident = mapping.get(alias)
        if ident is None:
            errors.append({"alias": alias, "message": "学号未解析为已有学生（新学生或身份待确认）；自动分班要求学生已在教学班名册中"})
            continue
        hits = by_person.get(ident, set())
        if len(hits) == 1:
            assignments[alias] = next(iter(hits))
        elif not hits:
            errors.append({"alias": alias, "message": "学号不在你任教的任何教学班名册中，无法自动分班"})
        else:
            names = "、".join(sorted(labels.get(c, str(c)) for c in hits))
            errors.append({"alias": alias, "message": f"学号同时属于 {names}，无法自动分班，请分班上传或修正名册"})
    return assignments, errors


def plan(db, s, mapping, ctx=None):
    students,classes,aggregates,errors=merged_files(s)
    assignments={}
    if s.get("auto_assign") and students:
        assignments,auto_errors=auto_assignments(db,s,mapping,students,ctx)
        errors.extend(auto_errors)
    exam=get_exam(db,s)
    changes,conflicts,score_plans,quality_plans=[],[],[],[]
    if exam and str(exam.exam_date)!=s["exam_date"]:
        errors.append({"message":"同范围同名考试日期不同"})
    for alias,row in students.items():
        if s.get("auto_assign") and alias not in assignments:
            continue
        ident=mapping.get(alias)
        class_id=assignments.get(alias) if s.get("auto_assign") else s["teaching_class_id"]
        from app.api.imports import _natural_fact
        existing = _natural_fact(db, "teaching", s["academic_year_id"], s["exam_name"], ident,
            s["subject"], None, s.get("resolved_event_id"), date.fromisoformat(s["exam_date"])) if ident else None
        if existing and (existing.class_ref_id!=class_id or existing.teaching_exam_id not in (None,exam.id if exam else None)):
            errors.append({"alias":alias,"message":"已有成绩属于其他班级/考试范围"})
            continue
        if existing and (existing.exam_date is None or str(existing.exam_date)!=s["exam_date"]):
            errors.append({"alias":alias,"field":"exam_date","existing":str(existing.exam_date) if existing.exam_date else None,
                "incoming":s["exam_date"],"message":"已有成绩的考试日期不同或未明确，请先核对；补录不改写日期"})
            continue
        supplement=s["operation"]=="supplement"
        if supplement and not existing:
            errors.append({"alias":alias,"message":"补录前需先有本工作台的原始分成绩；从班主任同步过来的成绩请在班主任工作台补录"})
            continue
        if supplement and row.get("score") is not None and row["score"]!=existing.score:
            errors.append({"alias":alias,"field":"score","existing":existing.score,"incoming":row["score"],"message":"补录不能修改原始分"})
        fields = ("xueji_rank","grade_percentile") if supplement and uses_percentile(s["grade"], s["subject"]) else ("grade_score",) if supplement else SCORE_FIELDS
        updates={k:row[k] for k in fields if row.get(k) is not None and (not existing or getattr(existing,k)!=row[k])}
        for k,v in updates.items():
            before=getattr(existing,k) if existing else None
            change={"entity":f"{row['name']}（{alias}）","field":k,"existing":before,"incoming":v,"source":row["field_sources"][k]}
            changes.append(change)
            if before is not None:
                conflicts.append(change)
        score_plans.append((row,existing,updates))
    for key,row in classes.items():
        existing=db.query(TeachingClassQuality).filter_by(exam_id=exam.id,class_kind=row["class_kind"],class_label=row["class_label"]).one_or_none() if exam else None
        # 教师和班型也是考试事实的一部分，与指标一同核对。
        new_metrics={**row["metrics"],"teacher_name":row["teacher_name"],"class_type":row["class_type"]}
        for k,v in new_metrics.items():
            before=(existing.metrics or {}).get(k) if existing else None
            if v is not None and v!=before:
                change={"entity":key,"field":k,"existing":before,"incoming":v,"source":row["source"]}
                changes.append(change)
                if before is not None:
                    conflicts.append(change)
        quality_plans.append((row,existing,new_metrics))
    if exam:
        old_aggregates={(a["class_kind"],a["label"]):a for a in exam.aggregates or []}
        for a in aggregates:
            old=old_aggregates.get((a["class_kind"],a["label"]))
            if old and (old["metrics"]!=a["metrics"] or old["coverage"]!=a["coverage"]):
                change={"entity":a["label"],"field":"aggregate","existing":old["metrics"],"incoming":a["metrics"],"source":a["source"]}
                changes.append(change)
                conflicts.append(change)
    roster=get_roster(db,s)
    baseline = exam.class_snapshot if exam else roster.classes if roster else []
    wanted={class_key(c):dict(c) for c in baseline}
    roster_changes=[]
    provided_kinds={c["class_kind"] for c in classes.values()}
    if s.get("replace_roster"):
        for key,c in list(wanted.items()):
            if c["class_kind"] in provided_kinds and key not in classes:
                wanted.pop(key)
                roster_changes.append({"action":"remove","class_kind":c["class_kind"],"class_label":c["class_label"]})
    for key,c in classes.items():
        if key not in wanted:
            tc=db.query(TeachingClass).filter_by(academic_year_id=s["academic_year_id"],subject=s["subject"],label=c["class_label"]).first() if c["class_kind"]=="teaching" else None
            if tc and tc.grade!=s["grade"] and not (tc.grade is None and (tc.id==s.get("teaching_class_id") or tc.id in set(assignments.values()))):
                tc=None
            wanted[key]={"class_kind":c["class_kind"],"class_label":c["class_label"],"class_type":c["class_type"],"teacher_name":c["teacher_name"],"managed_class_id":tc.id if tc else None,**({"paper_type":c["paper_type"]} if c.get("paper_type") else {})}
            roster_changes.append({"action":"add","class_kind":c["class_kind"],"class_label":c["class_label"]})
        else:
            wanted[key]={**wanted[key],**{k:c[k] for k in ("class_type","teacher_name","paper_type") if c.get(k) is not None}}
    if exam and exam.class_snapshot and roster_changes:
        change={"entity":s["exam_name"],"field":"class_snapshot","existing":exam.class_snapshot,"incoming":list(wanted.values())}
        changes.append(change)
        conflicts.append(change)
    return {"changes":changes,"conflicts":conflicts,"errors":errors,"roster_changes":roster_changes,
        "snapshot":list(wanted.values()),"score_plans":score_plans,"quality_plans":quality_plans,"aggregates":aggregates,
        "assignments":assignments}


@router.post("/imports/preview")
@domain_endpoint
async def preview(request: Request, db: Session=Depends(get_db)):
    form=await request.form()
    try:
        year_id=int(form.get("academic_year_id", ""))
        grade=int(form.get("grade", ""))
        target=int(form["teaching_class_id"]) if form.get("teaching_class_id") else None
        auto=form.get("auto_assign")=="true"
        exam_date=date.fromisoformat(str(form.get("exam_date", "")))
    except (ValueError,TypeError):
        raise InvalidScopeParam("请明确填写学年、年级、考试日期和有效班级") from None
    if target and auto:
        raise InvalidScopeParam("指定教学班与按学号自动分班不能同时选择")
    ay,subject,ctx,tc=scope(db,year_id,grade,form.get("subject"),target)
    name=str(form.get("exam_name", "")).strip()
    operation=str(form.get("operation", "initial"))
    if not name or len(name)>128 or operation not in ("initial","supplement"):
        raise InvalidScopeParam("考试名称必填，导入类型须为首次/补录")
    if not ay.start_date<=exam_date<=ay.end_date:
        raise InvalidScopeParam("考试日期不在目标学年内")
    files=[]
    for upload in form.getlist("files"):
        if not getattr(upload,"filename",None):
            continue
        data=await upload.read()
        try:
            f=parse(data,upload.filename,grade,subject)
            f["parsed_ok"]=True
        except Exception as exc:
            f={"filename":upload.filename,"parsed_ok":False,"kind":"unknown","message":str(exc),"rows":[],"classes":[],"aggregates":[]}
        f["content_digest"]=hashlib.sha256(data).hexdigest()
        files.append(f)
    if not files:
        raise InvalidScopeParam("请选择 .xlsx 文件")
    if any(f["rows"] for f in files) and tc is None and not auto:
        raise InvalidScopeParam("学生明细须选择「按学号自动分到各教学班」或指定教学班；纯质量表无需选择")
    s={"kind":"teaching_platform","academic_year_id":ay.id,"grade":grade,"subject":subject,
        "exam_name":name,"exam_date":exam_date.isoformat(),"teaching_class_id":target,"operation":operation,"files":files,
        "replace_roster":form.get("replace_roster")=="true","auto_assign":auto}
    s["exam_resolution"] = events.candidates(db, ctx, name, grade, s["exam_date"])
    s["resolved_event_id"] = s["exam_resolution"]["selected"]
    students,_,_,_=merged_files(s)
    mapping,new,candidates=identities(db,s,students)
    p=plan(db,s,mapping,ctx)
    existing_scores = {
        row["alias"]: (existing.score if existing is not None else None)
        for row, existing, _ in p["score_plans"]
        if existing is not None
    }
    contradictions_all = []
    for f in files:
        if f.get("parsed_ok") and f.get("rows"):
            c_list, c_warnings = val.inspect_import_row_contradictions(
                f["rows"],
                subject_fallback=subject,
                existing_scores=existing_scores if operation == "supplement" else None,
                operation=operation,
            )
            if c_warnings:
                f["warnings"] = list(f.get("warnings") or []) + c_warnings
            if c_list:
                f["contradictions"] = c_list
                contradictions_all.extend({**item, "file": f["filename"]} for item in c_list)
    s["state_digest"]=state(db,s,ctx)
    token=secrets.token_hex(24)
    expires=datetime.utcnow()+timedelta(minutes=30)
    db.add(ImportBatch(token=token,data_domain="teaching",scope_json=json.dumps(s,ensure_ascii=False),
        content_digest=digest([f["content_digest"] for f in files]),expires_at=expires))
    db.commit()
    return {"token":token,"expires_at":expires.isoformat(),"scope":{k:s[k] for k in ("academic_year_id","grade","subject","exam_name","exam_date","operation")},
        "items":[{k:v for k,v in f.items() if k not in ("rows",)} | {"row_count":len(f["rows"])} for f in files],
        **{k:p[k] for k in ("changes","conflicts","errors","roster_changes")},
        "contradictions":contradictions_all,
        "new_students":new,"identity_candidates":candidates,"exam_resolution":s["exam_resolution"]}


class ConfirmRequest(BaseModel):
    token: str
    exam_choice: int | str | None = None
    revise: bool=False
    accept_roster_changes: bool=False
    identity_confirmations: dict[str,int]=Field(default_factory=dict)
    identity_new_aliases: list[str]=Field(default_factory=list)


@router.post("/imports/confirm")
@domain_endpoint
def confirm(req: ConfirmRequest, db: Session=Depends(get_db)):
    from app.api.shared import _load_preview_batch
    from app.api.imports import _valid_member_row
    batch=_load_preview_batch(db,req.token)
    s=json.loads(batch.scope_json or "{}")
    if s.get("kind")!="teaching_platform":
        raise LinkVersionConflict("不是教学平台预览令牌")
    try:
        # 先取得 SQLite 写锁，再重读和校验预览版本，避免并发确认丢失修订。
        claimed=db.execute(update(ImportBatch).where(ImportBatch.id==batch.id,ImportBatch.status=="pending").values(status="applying"))
        if claimed.rowcount!=1:
            raise LinkVersionConflict("令牌已消费")
        ay,subject,ctx,tc=scope(db,s["academic_year_id"],s["grade"],s["subject"],s["teaching_class_id"])
        if state(db,s,ctx)!=s["state_digest"]:
            raise LinkVersionConflict("预览后的数据或范围已变化，请重新预览")
        s["resolved_event_id"] = events.resolve(db, ctx, s["exam_name"], s["grade"], s["exam_date"],
            s.get("exam_resolution"), req.exam_choice)
        s["exam_choice"] = req.exam_choice
        students,_,_,_=merged_files(s)
        mapping,new,candidates=identities(db,s,students,req.identity_confirmations,req.identity_new_aliases,True)
        p=plan(db,s,mapping,ctx)
        if p["errors"]:
            raise LinkVersionConflict("整批校验失败，零写入",details={"conflicts":p["errors"]})
        if p["conflicts"] and not req.revise:
            raise LinkVersionConflict("存在不同值，请核对差异后确认修订",details={"conflicts":p["conflicts"]})
        if p["roster_changes"] and not req.accept_roster_changes:
            raise LinkVersionConflict("请确认新增对比参照；不会加入管理班或名册",details={"roster_changes":p["roster_changes"]})
        if s["operation"]=="supplement" and new:
            raise LinkVersionConflict("补录不创建学生")
        exam=get_exam(db,s)
        if s.get("resolved_event_id") is None:
            s["resolved_event_id"] = events.create_event(db, ay.id, s["grade"], s["exam_name"])
        if not exam:
            exam=TeachingExamScope(academic_year_id=ay.id,grade=s["grade"],subject=subject,
                exam_name=s["exam_name"],exam_event_id=s["resolved_event_id"],exam_date=date.fromisoformat(s["exam_date"]),class_snapshot=[],aggregates=[])
            db.add(exam)
            db.flush()
        events.ensure_grade(db, s["resolved_event_id"], s["grade"])
        exam.exam_event_id = s["resolved_event_id"]
        prior={"snapshot":exam.class_snapshot,"aggregates":exam.aggregates,"revision":exam.data_revision}
        changed_snapshot=exam.class_snapshot!=p["snapshot"]
        exam.class_snapshot=p["snapshot"]
        # 同一汇总覆盖/标签的修订替换本项；未上传的保留，不因补录丢失。
        aggregate_map={(a["class_kind"],a["label"]):a for a in exam.aggregates or []}
        for a in p["aggregates"]:
            key=(a["class_kind"],a["label"])
            old=aggregate_map.get(key)
            if not old or {k:v for k,v in old.items() if k!="source"}!={k:v for k,v in a.items() if k!="source"}:
                aggregate_map[key]=a
        next_aggregates=list(aggregate_map.values())
        if changed_snapshot or digest(exam.aggregates)!=digest(next_aggregates) or p["changes"]:
            exam.data_revision=(exam.data_revision or 1)+1
        exam.aggregates=next_aggregates
        roster=get_roster(db,s)
        if p["quality_plans"] and (roster is None or exam.exam_date>=roster.source_exam_date):
            current={class_key(c):c for c in roster.classes} if roster else {}
            incoming={class_key(c):c for c in p["snapshot"] if class_key(c) in {class_key(row) for row,_,_ in p["quality_plans"]}}
            if s.get("replace_roster"):
                kinds={c["class_kind"] for c in incoming.values()}
                current={k:c for k,c in current.items() if c["class_kind"] not in kinds or k in incoming}
            current.update(incoming)
            if not roster or digest(list(current.values()))!=digest(roster.classes) or exam.exam_date>roster.source_exam_date:
                db.add(TeachingComparisonRoster(academic_year_id=ay.id,grade=s["grade"],subject=subject,
                    version=roster.version+1 if roster else 1,source_exam_date=exam.exam_date,classes=list(current.values())))
        created=members=imported=revised=skipped=0
        start=max(ay.start_date,exam.exam_date)
        for item in new:
            ident=WsStudentIdentity(data_domain="teaching",display_name=item["name"])
            db.add(ident)
            db.flush()
            mapping[item["alias"]]=ident.id
            created+=1
        if tc and students and s["operation"]=="initial":
            tc.grade=s["grade"]
            for alias in students:
                pid=mapping[alias]
                if not db.query(WsStudentAlias).filter_by(identity_id=pid,data_domain="teaching",academic_year_id=ay.id,alias_value=alias).first():
                    db.add(WsStudentAlias(identity_id=pid,data_domain="teaching",academic_year_id=ay.id,
                        alias_scope=str(ay.id),alias_value=alias,source="platform_import",valid_from=start))
                if _valid_member_row(db,tc.id,pid,exam.exam_date) is None:
                    # 曾离班不能通过成绩导入静默重新招入。
                    if db.query(TeachingClassMember).filter_by(teaching_class_id=tc.id,identity_id=pid).first():
                        raise LinkVersionConflict("该学生考试时不在目标班，请先核对成员有效期")
                    db.add(TeachingClassMember(teaching_class_id=tc.id,identity_id=pid,valid_from=start,source="platform_import"))
                    members+=1
        if s.get("auto_assign") and students and s["operation"]=="initial":
            # 自动分班即名册匹配，学生已是各班考试当日有效成员；只回填缺年级的班级信息，不新增成员。
            for cid in set(p["assignments"].values()):
                auto_tc=db.get(TeachingClass,cid)
                if auto_tc and auto_tc.grade is None:
                    auto_tc.grade=s["grade"]
        for row,existing,updates in p["score_plans"]:
            if existing is None:
                existing=ScoreFact(data_domain="teaching",academic_year_id=ay.id,exam_name=exam.exam_name,
                    exam_date=exam.exam_date,subject=subject,identity_id=mapping[row["alias"]],
                    class_ref_id=p["assignments"].get(row["alias"]) if s.get("auto_assign") else tc.id,
                    teaching_exam_id=exam.id,source="platform_import",score=None)
                db.add(existing)
                imported+=1
            elif updates:
                revised+=1
                existing.data_revision=(existing.data_revision or 1)+1
            else:
                skipped+=1
            existing.exam_event_id=exam.exam_event_id
            existing.teaching_exam_id=exam.id
            for k,v in updates.items():
                setattr(existing,k,v)
            existing.field_sources={**(existing.field_sources or {}),**{k:row["field_sources"][k] for k in updates}}
        for row,existing,metrics in p["quality_plans"]:
            clean={k:v for k,v in metrics.items() if v is not None}
            if existing is None:
                db.add(TeachingClassQuality(exam_id=exam.id,class_kind=row["class_kind"],class_label=row["class_label"],metrics=metrics,source=row["source"]))
                imported+=1
            elif any(existing.metrics.get(k)!=v for k,v in clean.items()):
                existing.metrics={**existing.metrics,**clean}
                existing.source=row["source"]
                existing.data_revision+=1
                revised+=1
            else:
                skipped+=1
        s["receipt"]={"changes":p["changes"],"previous_exam":prior}
        batch.scope_json=json.dumps(s,ensure_ascii=False)
        batch.status="confirmed"
        db.commit()
        return {"exam_id":exam.id,"imported":imported,"revised":revised,"skipped":skipped,"students_created":created,"members_synced":members}
    except Exception:
        db.rollback()
        raise


def checked_exam(db,exam_id):
    exam=db.get(TeachingExamScope,exam_id)
    if not exam:
        raise ResourceOutOfScope("考试不存在")
    _,_,ctx,_=scope(db,exam.academic_year_id,exam.grade,exam.subject)
    return exam,ctx


@router.get("/exams")
@domain_endpoint
def list_exams(academic_year_id:int,grade:int,subject:str|None=None,db:Session=Depends(get_db)):
    ay,subject,_,_=scope(db,academic_year_id,grade,subject)
    rows = db.query(TeachingExamScope).filter_by(academic_year_id=ay.id,grade=grade,subject=subject).order_by(TeachingExamScope.exam_date.desc(),TeachingExamScope.id.desc())
    roots = events.canonical_map(db, ay.id)
    exams = {}
    for e in rows:
        key = roots[e.exam_event_id] if e.exam_event_id else f"platform:{e.id}"
        exams.setdefault(key, {"id":e.id,"exam_name":events.exam_label(db, f"event:{key}") if e.exam_event_id else e.exam_name,
            "exam_date":e.exam_date.isoformat(),"grade":e.grade,"subject":e.subject})
    return {"exams":list(exams.values())}


def student_rows(db,exam,ctx,target=None,*,return_coverage=False):
    from app.api.analysis import _rank_map
    all_scope_classes = list(db.query(TeachingClass).filter(TeachingClass.id.in_(list(ctx.class_ids))).all()) if ctx.class_ids else []
    ids=[c.id for c in all_scope_classes if c.academic_year_id==exam.academic_year_id and c.subject==exam.subject and c.grade==exam.grade]
    other_grade_ids=[c.id for c in all_scope_classes if c.academic_year_id==exam.academic_year_id and c.subject==exam.subject and c.grade in (1,2,3) and c.grade!=exam.grade]
    unknown_grade_ids=[c.id for c in all_scope_classes if c.academic_year_id==exam.academic_year_id and c.subject==exam.subject and c.grade is None]
    if target is not None:
        if target not in ids:
            raise ResourceOutOfScope("教学班不在该考试年级范围")
        ids=[target]
        other_grade_ids=[]
        unknown_grade_ids=[]
    if not ids:
        if return_coverage:
            return [], val.build_coverage_summary(())
        return []
    selector=f"event:{events.canonical_id(db, exam.exam_event_id)}" if exam.exam_event_id else exam.exam_name
    # 归并考试可跨多日：事实各自保留自己的 exam_date，绝不能把整场考试
    # 钉死在单一 exam_date 上（否则次日事实被日期过滤静默丢弃）。成员
    # 口径逐日期解析——每条 fact 按它自己的考试日期做考试当日成员检查
    # （铁律不放松：不在该日期名册/共享范围上的学生绝不出现）。
    fact_dates={exam.exam_date}
    if exam.exam_event_id is not None:
        rows=(events.filter_exam(db.query(ScoreFact).filter(
            ScoreFact.data_domain=="teaching",ScoreFact.academic_year_id==exam.academic_year_id,
            ScoreFact.class_ref_id.in_(ids),ScoreFact.subject==exam.subject),db,ScoreFact,selector)
            .with_entities(ScoreFact.exam_date).distinct().all())
        fact_dates.update(d for (d,) in rows if d is not None)
    members_by_date={d:set(q.members_at(db,"teaching",ids,d)) for d in fact_dates}
    all_members=sorted(set().union(*members_by_date.values())) if members_by_date else []
    entries=q.readable_facts(db,ctx,selector,member_ids=all_members,class_ids=ids,teaching_exam_id=exam.id)
    if exam.exam_event_id is not None:
        entries=[e for e in entries
            if e.person_id in members_by_date.get(e.fact.exam_date or exam.exam_date,())]
    else:
        entries=[e for e in entries if e.fact.exam_date==exam.exam_date and
            (e.fact.teaching_exam_id==exam.id or e.source_domain=="homeroom") and
            e.person_id in members_by_date.get(exam.exam_date,())]
    validities={e.person_id: val.evaluate_fact_validity(e.fact, grade=exam.grade, subject=exam.subject) for e in entries}
    ranks=_rank_map([(e.person_id,validities[e.person_id].score) for e in entries])
    names=q.names_for(db,[e.person_id for e in entries])
    labels={c.id:c.label for c in db.query(TeachingClass).filter(TeachingClass.id.in_(ids))}
    out=[{"person_id":e.person_id,"name":names.get(e.person_id),"class_id":e.class_ref_id,
        "class_label":labels.get(e.class_ref_id),"score":validities[e.person_id].score,
        "grade_score":validities[e.person_id].grade_score,
        "grade_label":GRADE_LABELS.get(validities[e.person_id].grade_score),
        "xueji_rank":validities[e.person_id].xueji_rank,
        "grade_percentile":validities[e.person_id].grade_percentile,
        "rank":ranks.get(e.person_id),"source_domain":e.source_domain,
        "status":validities[e.person_id].status} for e in entries]
    if not return_coverage:
        return out
    per_member_validities = [
        validities.get(pid) or val.evaluate_fact_validity(None, grade=exam.grade, subject=exam.subject)
        for pid in all_members
    ]
    other_members = set().union(*(q.members_at(db, "teaching", other_grade_ids, d) for d in fact_dates)) if other_grade_ids else set()
    unknown_members = set().union(*(q.members_at(db, "teaching", unknown_grade_ids, d) for d in fact_dates)) if unknown_grade_ids else set()
    all_taught = set(all_members) | other_members | unknown_members
    expected_status = val.EXPECTED_STATUS_NEEDS_CHECK if unknown_members else val.EXPECTED_STATUS_CONFIRMED
    expected_note = "存在未设置年级的教学班，无法确认是否适用本场考试，应考人数待核对" if unknown_members else None
    cov = val.build_coverage_summary(
        per_member_validities,
        metric_kind="raw_score",
        expected_status=expected_status,
        expected_note=expected_note,
        other_grade_excluded_count=len(other_members - set(all_members)),
        taught_total_count=len(all_taught),
    )
    return out, cov


@router.get("/exams/{exam_id}/students")
@domain_endpoint
def students(exam_id:int,teaching_class_id:int|None=None,db:Session=Depends(get_db)):
    exam,ctx=checked_exam(db,exam_id)
    rows,cov=student_rows(db,exam,ctx,teaching_class_id,return_coverage=True)
    return {"students":sorted(rows,key=lambda r:(r["rank"] is None,r["rank"] or 0,r["person_id"])),
        "coverage":cov,
        "metadata":{"grade":exam.grade,"subject":exam.subject,"membership_basis":"exam","rank_basis":"selected_managed_classes"}}


def comparison(db,exam,ctx):
    from app.analysis import class_compare_stats as ccs
    from app.db.models import Teacher
    quality={r.class_kind+":"+r.class_label:r for r in db.query(TeachingClassQuality).filter_by(exam_id=exam.id)}
    # 「我教的班级」判定（2026-10-22 柱状图高亮）：教学班按导入时 label 命中
    # 我管理的教学班（managed_class_id）；行政班无教学班对应，改按官方质量表
    # 任课教师与当前教师同名判定（单人系统，同名风险可忽略）。
    _teacher=db.get(Teacher,ctx.teacher_id)
    _teacher_name=_teacher.name if _teacher else None
    # 按班独立取数与覆盖统计（在跨班去重前检查同人重叠，并按 A1 validity 状态区分缺考与无效成绩）。
    managed_ids=sorted({c["managed_class_id"] for c in exam.class_snapshot if c.get("managed_class_id")})
    per_class_rows={}
    per_class_cov={}
    expected_by_managed={}
    sample_persons_by_class={}
    for cid in managed_ids:
        cls_members=set(q.members_at(db, "teaching", [cid], exam.exam_date))
        try:
            cls_rows, cls_cov = student_rows(db, exam, ctx, target=cid, return_coverage=True)
        except ResourceOutOfScope:
            cls_rows, cls_cov = [], None
        per_class_rows[cid]=cls_rows
        per_class_cov[cid]=cls_cov
        expected_by_managed[cid]=(
            cls_cov.get("expected_count") if cls_cov is not None else len(cls_members)
        )
        # 在跨班去重前记录每个教学班的成员集合（考试当日名册 + 本班有效实考学生）以准确识别同人重叠
        sample_persons_by_class[cid]=cls_members | {
            r["person_id"] for r in cls_rows if r.get("score") is not None
        }
    classes=[]
    for c in exam.class_snapshot:
        row=quality.get(class_key(c))
        metrics=row.metrics if row else {}
        managed_id=c.get("managed_class_id")
        all_class_samples=per_class_rows.get(managed_id, []) if managed_id is not None else []
        cls_cov=per_class_cov.get(managed_id) if managed_id is not None else None
        sample=[r for r in all_class_samples if r["score"] is not None]
        sample_stats=None
        estimated=None
        if sample:
            sample_stats=ccs.compute_distribution_stats([r["score"] for r in sample])
            # 仅按 A1 明确缺考状态计数，绝不将 invalid_score / not_selected 算作缺考
            absent_count=(
                int(cls_cov["absent_count"])
                if cls_cov is not None and cls_cov.get("absent_count") is not None
                else sum(1 for r in all_class_samples if r.get("status") == val.STATUS_ABSENT)
            )
            sample_stats["missing_count"]=absent_count
            sample_stats["invalid_count"]=(
                int(cls_cov.get("invalid_score_count", 0))
                if cls_cov is not None
                else sum(1 for r in all_class_samples if r.get("status") == val.STATUS_INVALID_SCORE)
            )
            sample_stats["expected_count"]=expected_by_managed.get(managed_id)
            estimated=sample_stats["avg"]
        source="official" if row else "estimated" if sample else "unavailable"
        actual_count=metrics.get("actual_count") if row else (len(sample) if sample else None)
        expected_count=metrics.get("expected_count") if row else (expected_by_managed.get(managed_id) if managed_id is not None else None)
        paper_type=metrics.get("paper_type") or c.get("paper_type")
        full_score=metrics.get("full_score")
        is_managed=bool(managed_id) or (
            _teacher_name is not None and c.get("teacher_name")==_teacher_name)
        classes.append({
            **c,
            "id":class_key(c),
            "metrics":metrics,
            "source":source,
            "raw_avg":metrics.get("raw_avg") if row else estimated,
            "grade_avg":metrics.get("grade_avg") if row else None,
            "actual_count":actual_count,
            "expected_count":expected_count,
            "paper_type":paper_type,
            "full_score":full_score,
            "small_sample":bool(actual_count is not None and 0 < actual_count < ccs.SMALL_SAMPLE_THRESHOLD),
            "sample_stats":sample_stats if source=="estimated" else None,
            "sample_count":len(sample),
            "provenance":row.source if row else None,
            "is_managed":is_managed,
            "raw_rank":None,
            "grade_rank":None,
            "raw_diff":None,
            "grade_diff":None,
            "raw_rank_source":None,
            "grade_rank_source":None,
        })

    def _ref_input(c, basis):
        field="raw_avg" if basis=="raw" else "grade_avg"
        return {
            "id":c["id"],
            "class_label":c["class_label"],
            "value":c.get(field),
            "actual_count":c.get("actual_count"),
            "source":c["source"],
            "class_kind":c["class_kind"],
            "class_type":c.get("class_type"),
            "paper_type":c.get("paper_type"),
            "full_score":c.get("full_score") if basis=="raw" else None,
            "bands":(c.get("metrics") or {}).get("bands") or [],
        }

    def _estimated_overlap(group_classes):
        seen=set()
        for c in group_classes:
            cid=c.get("managed_class_id")
            if cid is None:
                continue
            pids=sample_persons_by_class.get(cid, set())
            if seen & pids:
                return True
            seen |= pids
        return False

    # 1. 按 (class_kind, source, class_type, paper_type) 分开计算组内排名（同分同名次），
    # 实考 0 人班不参与排名；有效 0 分班（actual_count > 0 且均分 0）不被丢弃。
    for basis in ("raw", "grade"):
        if basis=="grade" and uses_percentile(exam.grade, exam.subject):
            continue
        field="raw_avg" if basis=="raw" else "grade_avg"
        rank_buckets={}
        for c in classes:
            if c["source"]=="unavailable":
                continue
            bucket_key=(c["class_kind"], c["source"], c.get("class_type") or "", c.get("paper_type") or "")
            rank_buckets.setdefault(bucket_key, []).append(c)
        for bucket in rank_buckets.values():
            # 原始分口径下若同组存在不同已知满分（即使卷别为空），停用跨满分原始分排名
            if basis=="raw" and len(ccs.distinct_full_scores(bucket))>1:
                continue
            ranks=ccs.min_ranks_for_classes([(c["id"], c.get(field), c.get("actual_count")) for c in bucket])
            for c in bucket:
                c[basis+"_rank"]=ranks.get(c["id"])
                if c[basis+"_rank"] is not None:
                    c[basis+"_rank_source"]=(
                        "computed_within_group" if c["source"]=="official" else "computed_sample_only"
                    )

    # 2. 分开行政班与教学班，各自计算组级与同层次班型汇总（绝不跨班类合并人数或均分）。
    kind_order=[k for k in ("administrative", "teaching") if any(c["class_kind"]==k for c in classes)]
    kind_labels={"administrative":"行政班", "teaching":"教学班"}
    groups=[]
    group_overall_map={}
    all_warnings=[]
    for kind in kind_order:
        kind_classes=[c for c in classes if c["class_kind"]==kind]
        kind_aggs=[a for a in (exam.aggregates or []) if a.get("class_kind")==kind]
        official_classes=[c for c in kind_classes if c["source"]=="official"]
        estimated_classes=[c for c in kind_classes if c["source"]=="estimated"]
        unavailable_classes=[c for c in kind_classes if c["source"]=="unavailable"]
        paper_types=sorted({str(c["paper_type"]).strip() for c in kind_classes if c.get("paper_type")})
        class_types=list(dict.fromkeys(c.get("class_type") for c in kind_classes if c.get("class_type")))
        known_kind_full_scores=ccs.distinct_full_scores(kind_classes)
        est_overlap=_estimated_overlap(estimated_classes)
        # 官方教学班默认无互斥人群证据（除非有同范围官方汇总行）；行政班天然互斥。
        allow_kind_weighted=(
            (kind=="administrative")
            if official_classes and not estimated_classes
            else (not est_overlap if estimated_classes and not official_classes else False)
        )
        kind_overall={"raw":None, "grade":None}
        kind_warnings=[]
        for basis in ("raw", "grade"):
            if basis=="grade" and uses_percentile(exam.grade, exam.subject):
                continue
            field="raw_avg" if basis=="raw" else "grade_avg"
            ref, w=ccs.compute_reference_mean(
                [_ref_input(c, basis) for c in kind_classes],
                value_field="value",
                aggregates=kind_aggs,
                aggregate_metric_field=field,
                expected_total_classes=len(kind_classes),
                has_population_overlap=est_overlap if not official_classes else False,
                allow_weighted_without_aggregate=allow_kind_weighted,
                require_band_sum_match=(basis=="grade"),
                is_full_grade_scope=(
                    bool(official_classes)
                    and not estimated_classes
                    and len(paper_types)<=1
                    and (basis!="raw" or len(known_kind_full_scores)<=1)
                ),
                scope_label=kind_labels.get(kind, kind) if len(kind_order)>1 else None,
                check_full_score_conflict=(basis=="raw"),
            )
            kind_overall[basis]=ref
            for msg in w:
                if msg not in kind_warnings:
                    kind_warnings.append(msg)
        group_overall_map[kind]=kind_overall

        # 班型内汇总（同层次班型分开）
        by_class_type=[]
        for ctype in class_types:
            sub=[c for c in kind_classes if c.get("class_type")==ctype]
            sub_overall={"raw":None, "grade":None}
            for basis in ("raw", "grade"):
                if basis=="grade" and uses_percentile(exam.grade, exam.subject):
                    continue
                field="raw_avg" if basis=="raw" else "grade_avg"
                sub_ref, _=ccs.compute_reference_mean(
                    [_ref_input(c, basis) for c in sub],
                    value_field="value",
                    aggregates=kind_aggs,
                    aggregate_metric_field=field,
                    expected_total_classes=len(sub),
                    has_population_overlap=False,
                    allow_weighted_without_aggregate=(kind=="administrative"),
                    require_band_sum_match=(basis=="grade"),
                    is_full_grade_scope=False,
                    scope_label=ctype,
                    check_full_score_conflict=(basis=="raw"),
                )
                sub_overall[basis]=sub_ref
            sub_actuals=[c["actual_count"] for c in sub if c.get("actual_count") is not None]
            by_class_type.append({
                "class_type":ctype,
                "class_ids":[c["id"] for c in sub],
                "total_actual_count":sum(sub_actuals) if len(sub_actuals)==len(sub) else None,
                "overall":sub_overall,
            })

        actuals=[c["actual_count"] for c in kind_classes if c.get("actual_count") is not None]
        expecteds=[c["expected_count"] for c in kind_classes if c.get("expected_count") is not None]
        groups.append({
            "class_kind":kind,
            "class_kind_label":kind_labels.get(kind, kind),
            "class_types":class_types,
            "paper_types":paper_types,
            "class_ids":[c["id"] for c in kind_classes],
            "official_count":len(official_classes),
            "estimated_count":len(estimated_classes),
            "unavailable_count":len(unavailable_classes),
            "total_classes":len(kind_classes),
            "total_actual_count":sum(actuals) if len(actuals)==len(kind_classes) and (kind=="administrative" or not est_overlap) else None,
            "total_expected_count":sum(expecteds) if len(expecteds)==len(kind_classes) and (kind=="administrative" or not est_overlap) else None,
            "small_sample_classes":[c["class_label"] for c in kind_classes if c["small_sample"]],
            "coverage_complete":len(official_classes)==len(kind_classes) and len(kind_classes)>0,
            "has_population_overlap":est_overlap if estimated_classes else False,
            "mixed_paper_types":len(paper_types)>1,
            "mixed_full_scores":len(known_kind_full_scores)>1,
            "overall":kind_overall,
            "by_class_type":by_class_type,
            "aggregates":kind_aggs,
            "warnings":kind_warnings,
        })

    # 3. 顶层 overall：跨行政班/教学班或不同卷别保持 None（向后兼容 + 防重叠冒充全级）；
    # 单一班类时与该组同源。
    overall={"raw":None, "grade":None}
    if len(kind_order)==1:
        only_kind=kind_order[0]
        overall=dict(group_overall_map[only_kind])
        all_warnings.extend(groups[0]["warnings"])
    elif len(kind_order)>1:
        all_warnings.append("行政班与教学班存在同人重叠，已分开展示与统计，不合并计算全级总均分")

    # 4. 每班均差：优先对齐本班所属班类的参考基准（同来源且参与统计的有效班）。
    for basis in ("raw", "grade"):
        if basis=="grade" and uses_percentile(exam.grade, exam.subject):
            continue
        field="raw_avg" if basis=="raw" else "grade_avg"
        for c in classes:
            ref=group_overall_map.get(c["class_kind"], {}).get(basis)
            if (
                ref is not None
                and ref.get("value") is not None
                and c["source"]==ref.get("source")
                and ccs.is_participating_class(c.get(field), c.get("actual_count"))
            ):
                c[basis+"_diff"]=round(float(c[field])-float(ref["value"]), 4)
            else:
                c[basis+"_diff"]=None

    if classes and overall["raw"] is None and not all_warnings:
        all_warnings.append("暂不合并计算总体均分：各班数据来源不同，或教学班与行政班可能存在重复学生；均差显示 —")
    if any(c["metrics"].get("stddev_basis")=="unspecified" for c in classes):
        all_warnings.append("官方标准差未注明原始分还是等级分，按原表值展示")
    if any(c["small_sample"] for c in classes):
        all_warnings.append("部分班级实考人数不足 5 人（样本不足），解读均分与名次时请注意")

    known_full_scores=sorted({float(c["full_score"]) for c in classes if c.get("full_score") is not None})
    exam_full_score=known_full_scores[0] if len(known_full_scores)==1 else None
    all_paper_types=sorted({str(c["paper_type"]).strip() for c in classes if c.get("paper_type")})
    cutline_source=(
        "按学校质量分析表分数段（原表）"
        if uses_percentile(exam.grade, exam.subject)
        else "按学校质量分析表 11 档等级（A+ 至 E，原表）"
    )
    return {
        "exam":{
            "id":exam.id,
            "exam_name":exam.exam_name,
            "grade":exam.grade,
            "subject":exam.subject,
            "exam_date":str(exam.exam_date),
            "full_score":exam_full_score,
            "grade_full_score":None if uses_percentile(exam.grade, exam.subject) else 70.0,
            "paper_types":all_paper_types,
        },
        "metadata":{
            "mode":"teaching",
            "membership_basis":"exam_snapshot",
            "data_revision":exam.data_revision,
            "quantile_method":ccs.QUANTILE_METHOD,
            "quantile_method_label":ccs.QUANTILE_METHOD_LABEL,
            "cutline_source":cutline_source,
            "rank_source":"系统按同班类/同班型/同来源均分降序计算（同分同名次，非学校原表名次）",
        },
        "classes":classes,
        "overall":overall,
        "groups":groups,
        "aggregates":list(exam.aggregates or []),
        "warnings":list(dict.fromkeys(all_warnings)),
    }


@router.get("/exams/{exam_id}/compare")
@domain_endpoint
def compare(exam_id:int,db:Session=Depends(get_db)):
    exam,ctx=checked_exam(db,exam_id)
    return comparison(db,exam,ctx)
