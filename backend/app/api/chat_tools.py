"""P6 AI 会话只读工具注册表 + 会话作用域快照（契约 docs/contracts/p6-ai-mcp.md）。

红线（违反即返工）：
- 全部只读：handler 只做 /api/v1 既有 service/查询函数的薄封装
  （analysis/students/scores/homework/imports + _queries 的统一可读事实
  口径），绝不另写查询逻辑绕过 §1.4.1 五条件投影门，绝不触发表写入。
- 域投影：每个工具声明 domains；execute/tools_for_domain 按
  snapshot.data_domain 裁剪——teaching 会话拿不到教学班对比工具，
  homeroom 会话拿不到单科对比工具，越权工具调用返回错误文本。
- 跨学年/学期时间语义（唯一解析实现）：academic_year_id/year_offset 与
  term_id/term_offset 二选一；学年按 start_date 排序、以快照学年为锚；
  学期源 = ws_homework_semester（学期设置页/作业看板同一事实源；P1 Term
  表真实部署无数据且无维护入口，不再作为学期来源），term 锚点 = is_current=1
  的学期（无则含快照 as_of 的学期，再无则最新学期）；偏移只在非假期子序列
  上计数（名称含 暑假/寒假/假期 的条目不占编号，目录标 vacation=true 且
  term_offset=null，term_id 仍可直传查假期数据）；都不传=快照学年
  （与既有行为兼容）。get_academic_years 输出学年/学期目录与偏移标注
  （挂不上学年目录的作业学期进顶层 unmatched_semesters，绝不静默丢弃），
  配合系统提示第 6 条翻译规则让模型听懂「上学年/上学期/上上学年/这学期」。
  teaching 跨年由 _teaching_ctx_for_year 显式解析该学年同学科班集合，
  绝不把本学年班 id 传给其他学年。homeroom 跨年由 _homeroom_year_class
  按教师绑定班号解析该学年行政班（换届后新学年是新行；解析链与
  core.context 同一回退序：精确 → 换届回看唯一实例 → 未换届延续），
  解析不出/歧义返回可读错误，绝不猜（fix11）。
- 入参再校验：person_id/subject 等先过会话快照作用域，越界返回模型可读
  中文错误文本，绝不让异常栈穿透到模型。exam_name 由 _resolve_exam_name
  统一解析：精确命中直接用（候选清单列有同名，或 service 存在性门可答
  ——_exam_gate_in_year 兜住候选按查询时点成员过滤而漏列的考试）；唯一
  子串命中自动解析并在响应顶层 exam_resolved 注记全名；多场命中返回候选
  清单（名字+日期、按日期降序、最多 10 条）；零命中报不在范围并列出可用
  考试。模糊匹配候选与所选学年钉死、与 get_exam_list 完全同源
  （list_shared_exams service）；但完整精确考试名经 _exam_year_id_of 跨学
  年唯一定位到该考试所在学年（显式指年绝不改指、同名多学年不猜），响应
  数据正确性优先。
- scope 快照：resolve_scope_snapshot 在服务端解析并冻结（mode/data_domain/
  academic_year_id/class_ids/subject/link_id/link_version/links/member_person_ids/
  as_of/cohort_size）；detect_scope_drift 每次发消息前重新解析比对，任一
  漂移 → 409 link_version_conflict（A02：撤销关联/换班后旧会话立即失效）。
  snapshot["request"] 只是请求原参数的留痕，供服务端重放解析，绝不作为
  权限依据。
- Q01（审核）工具范围收窄：teaching 会话按快照 class_ids 显式重建
  WorkspaceContext（_teaching_ctx_of），单班会话绝不落回"全部所教班"并集；
  路由函数不接受班参时改走同一 _queries 门函数复刻端点装配（不自写 SQL），
  聚合前限制班级，绝不取回后裁剪。
- Q02（审核）关联版本绑定：快照冻结所有可见关联
  links=[{link_id, version, status, linked_pairs, pairs}]（homeroom 侧当前
  link + teaching 侧每个可见教学班的 active link）；execute_session_tool
  每轮工具调用前重验快照，失效抛 ScopeDriftError 由流层中止本轮流（不继
  续用旧上下文执行）。
- V01（审核）配对集合指纹：linked_pairs 只是对数，删除两对再交叉
  新增两对（数量不变）不改变任何 version——快照必须同时冻结排序后的实际
  (homeroom_identity_id, teaching_identity_id) 配对集合（pairs）；对外投影
  与 409 drift 载荷一律剔除 pairs（身份映射明细不进接口层，契约 §1）。
"""

import json
from dataclasses import dataclass
from datetime import date
from typing import Callable, Dict, List, Optional, Tuple

from pydantic import BaseModel

from app.api import _queries as q
from app.core.context import VALID_MODES, resolve_workspace_context
from app.core.errors import DomainError, InvalidScopeParam

# 工具层越界文本（契约 §2：越界返回"不在当前会话范围"文本，模型可读）
PERSON_OUT_OF_SCOPE = "该学生不在当前会话范围"
OBJECT_OUT_OF_SCOPE = "该学生/考试不在当前会话范围"


def _out_of_scope(detail: str) -> dict:
    return {"error": "resource_out_of_scope", "detail": detail}


# ────────────────────── 作用域快照：解析 / 冻结 / 漂移比对 ──────────────────────


def _frozen_links(db, ctx) -> list:
    """冻结当前上下文【所有可见关联】（Q02）：

    - homeroom 侧：当前行政班的 active link（ctx.link_id）；
    - teaching 侧：每个可见教学班的 active link（查询时点有效期内）。
    每条冻结 {link_id, version, status, linked_pairs, pairs}：version 覆盖
    取消/修改递增（cancel/share-scope 收紧都 +1）；V01 起同时冻结排序后的
    实际配对集合 pairs（[(h_id, t_id)]）——删除再交叉新增等数量不变的替换
    不改 version，只有配对集合指纹能拦住。撤销后重放解析拿不到该 link，
    links 集合必然变化 → 漂移。"""
    from app.api import _queries as _q
    from app.db.workspace_models import HomeroomTeachingLink, LinkedStudent

    frozen: list = []
    seen: set = set()

    def _freeze(link) -> None:
        if link is None or link.id in seen:
            return
        seen.add(link.id)
        # 排序后冻结实际身份对：指纹比对的唯一事实来源（V01）
        pairs = sorted(
            (int(h), int(t))
            for h, t in (
                db.query(
                    LinkedStudent.homeroom_identity_id,
                    LinkedStudent.teaching_identity_id,
                )
                .filter(LinkedStudent.link_id == link.id)
                .all()
            )
        )
        frozen.append(
            {
                "link_id": link.id,
                "version": int(link.version or 1),
                "status": link.status,
                "linked_pairs": len(pairs),
                # pairs 是快照内部冻结明细：对外投影（scope_public_view）与
                # 409 drift 载荷一律经 _links_public 剔除，身份映射名单绝不
                # 进接口层（契约 §1：明细按需查）
                "pairs": [[h, t] for h, t in pairs],
            }
        )

    if ctx.mode == "homeroom":
        if ctx.link_id is not None:
            _freeze(db.get(HomeroomTeachingLink, ctx.link_id))
    else:
        for tc_id in ctx.class_ids:
            _freeze(
                _q.active_link_for_teaching_class(
                    db, tc_id, ctx.academic_year_id, ctx.as_of
                )
            )
    return frozen


def _snapshot_of(db, ctx, *, mode, academic_year_id, class_id, teaching_class_id, subject) -> dict:
    """把 WorkspaceContext 冻结为不可变快照 dict（契约 §0 + §0.1 Q02）。"""
    return {
        "mode": ctx.mode,
        "data_domain": ctx.data_domain,
        "academic_year_id": ctx.academic_year_id,
        "class_ids": list(ctx.class_ids),
        "subject": ctx.subject,
        "link_id": ctx.link_id,
        "link_version": ctx.link_version,
        "links": _frozen_links(db, ctx),
        "member_person_ids": list(ctx.member_person_ids),
        "as_of": ctx.as_of.isoformat(),
        "cohort_size": len(ctx.member_person_ids),
        # 请求原参数留痕：仅供 detect_scope_drift 服务端重放解析（保证
        # "显式单班会话"重放时不被扩大为并集），不是权限来源
        "request": {
            "mode": mode,
            "academic_year_id": academic_year_id,
            "class_id": class_id,
            "teaching_class_id": teaching_class_id,
            "subject": subject,
        },
    }


def resolve_scope_snapshot(
    db,
    teacher_id: int,
    mode: str,
    academic_year_id: Optional[int] = None,
    class_id: Optional[int] = None,
    teaching_class_id: Optional[int] = None,
    subject: Optional[str] = None,
) -> dict:
    """服务端解析并冻结会话作用域快照（绝不信任客户端成员/学科）。

    - homeroom：subject 入参一律忽略（班主任视角学科由关联推导，客户端
      声明的学科不是权限凭证）；class_id 缺省取教师绑定班。
    - teaching：走 build_teaching_params（teaching_class_id 缺省 = 该学年
      同学科全部所教班并集；subject 缺省由教学班推导，多学科 422）。
    - 交叉参数误用（mode 与 class_id/teaching_class_id 不匹配）→ 422。
    """
    if mode not in VALID_MODES:
        raise InvalidScopeParam(
            "mode must be 'homeroom' or 'teaching'", details={"param": "mode"}
        )
    if mode == "homeroom":
        if teaching_class_id is not None:
            raise InvalidScopeParam(
                "teaching_class_id is only valid for teaching mode",
                details={"param": "teaching_class_id"},
            )
        params: dict = {"academic_year_id": academic_year_id}
        if class_id is not None:
            params["class_id"] = class_id
        # class_id 不存在/非绑定班由 resolve_workspace_context 统一 404，
        # 不向客户端区分回错误种类（避免泄露资源存在性）
        ctx = resolve_workspace_context(db, teacher_id, "homeroom", params)
    else:
        if class_id is not None:
            raise InvalidScopeParam(
                "class_id is only valid for homeroom mode",
                details={"param": "class_id"},
            )
        params, _subject, _ids = q.build_teaching_params(
            db, academic_year_id, teaching_class_id, subject
        )
        ctx = resolve_workspace_context(db, teacher_id, "teaching", params)
    return _snapshot_of(
        db,
        ctx,
        mode=mode,
        academic_year_id=academic_year_id,
        class_id=class_id,
        teaching_class_id=teaching_class_id,
        subject=subject,
    )


def _links_public(links) -> list:
    """links 的对外形状：剔除 pairs 身份映射明细（scope 投影与 409 drift
    载荷共用——契约 §1：接口层不泄露名单，明细按需经配对端点查）。"""
    return [
        {key: value for key, value in (item or {}).items() if key != "pairs"}
        for item in (links or [])
    ]


def scope_public_view(snapshot: dict) -> dict:
    """快照的对外投影：含 cohort_size 与冻结关联集合（仅 id/版本/状态/
    配对数，不含成员明单与 pairs 身份映射明细——契约 §1：明细按需查，
    接口层不泄露名单）。"""
    keys = (
        "mode",
        "data_domain",
        "academic_year_id",
        "class_ids",
        "subject",
        "link_id",
        "link_version",
        "links",
        "as_of",
        "cohort_size",
    )
    public = {key: snapshot.get(key) for key in keys}
    if public.get("links") is not None:
        public["links"] = _links_public(public["links"])
    return public


# 逐项比对的快照字段（as_of 是冻结时间本身，不参与漂移判定；
# links 结构复杂，在 detect_scope_drift 内按指纹单独比对）
_DRIFT_KEYS = (
    "mode",
    "academic_year_id",
    "class_ids",
    "subject",
    "link_id",
    "link_version",
    "member_person_ids",
)


def _links_fingerprint(links) -> list:
    """links 冻结集合的可排序指纹：取消/版本变/新增/移除/配对增删/同数
    配对替换（V01）任一变化都会改变指纹（Q02）。pairs 统一转 tuple，保证
    scope_json JSON 往返后的 list 与现场冻结的 list 归一可比。"""
    return sorted(
        (
            int(item.get("link_id") or 0),
            int(item.get("version") or 0),
            str(item.get("status") or ""),
            int(item.get("linked_pairs") or 0),
            tuple(tuple(pair) for pair in (item.get("pairs") or [])),
        )
        for item in (links or [])
    )


def detect_scope_drift(db, teacher_id: int, snapshot: dict) -> dict:
    """重放解析当前作用域并与快照逐项比对；返回漂移 dict（空 = 一致）。

    任何字段漂移（含 link 撤销/版本变/成员集合变化）都足以让旧会话作废
    （A02）；links 集合（Q02）按 _links_fingerprint 比对，覆盖取消/版本变/
    新增/移除与配对增删。重放解析本身失败（学年/班级配置被删等）视同
    全面漂移。调用方（messages 端点）把非空结果转 409 link_version_conflict。
    """
    request = snapshot.get("request") or {}
    try:
        current = resolve_scope_snapshot(
            db,
            teacher_id,
            request.get("mode") or snapshot.get("mode"),
            academic_year_id=request.get("academic_year_id"),
            class_id=request.get("class_id"),
            teaching_class_id=request.get("teaching_class_id"),
            subject=request.get("subject"),
        )
    except DomainError as exc:
        return {"scope_unresolvable": f"{exc.code}: {exc.message}"}
    drift: Dict[str, list] = {}
    for key in _DRIFT_KEYS:
        old, new = snapshot.get(key), current.get(key)
        if key in ("class_ids", "member_person_ids"):
            if sorted(old or []) != sorted(new or []):
                drift[key] = [old, new]
        elif old != new:
            drift[key] = [old, new]
    # Q02：可见关联集合 + 成员映射指纹（不改 version 的配对增删、V01 同数
    # 配对替换都逃不掉）；drift 载荷经 _links_public 剔除 pairs 明细
    old_links, new_links = snapshot.get("links"), current.get("links")
    if _links_fingerprint(old_links) != _links_fingerprint(new_links):
        drift["links"] = {
            "frozen": _links_public(old_links),
            "current": _links_public(new_links),
        }
    return drift


# ────────────────────── Q02：多轮工具执行期间的快照重验 ──────────────────────


class ScopeDriftError(RuntimeError):
    """多轮工具执行期间快照失效（Q02）：流前一次校验不足以保证随后工具
    调用安全，execute_session_tool 每轮执行前重验，失效即抛出，由流层
    发范围失效帧并中止本轮流（旧上下文绝不继续执行）。"""


def _assert_snapshot_fresh(db, snapshot: dict, teacher_id) -> None:
    """轻量重验：与 detect_scope_drift 同一重放比对语义；漂移即抛
    ScopeDriftError。teacher_id 缺省按单教师应用约定现场解析。"""
    if teacher_id is None:
        from app.api import current_teacher_id

        teacher_id = current_teacher_id(db)
    drift = detect_scope_drift(db, teacher_id, snapshot)
    if drift:
        raise ScopeDriftError(
            "会话范围已变化（关联撤销/版本变化/成员变化），本轮工具调用终止："
            + json.dumps(drift, ensure_ascii=False, default=str)
        )


# ────────────────────── service 薄封装辅助 ──────────────────────


def _teaching_ctx_of(db, snapshot: dict):
    """按快照重建 teaching WorkspaceContext（Q01）：显式钉住快照冻结的
    班级集合与学科，绝不缺省回 build_teaching_params 的"全部所教班"并集
    （单班会话被工具扩大成并集即 Q01 缺陷）。"""
    from app.api import current_teacher_id
    from app.core.context import resolve_workspace_context

    params = {
        "academic_year_id": snapshot["academic_year_id"],
        "teaching_class_id": list(snapshot["class_ids"]),
        "subject": snapshot["subject"],
    }
    return resolve_workspace_context(
        db, current_teacher_id(db), "teaching", params
    )


def _single_class_id(snapshot: dict):
    """单班会话返回该班 id，并集会话返回 None（路由函数缺省=并集，
    与快照重验后的并集语义一致；Q01 红线：单班绝不允许走缺省）。"""
    class_ids = snapshot.get("class_ids") or []
    return class_ids[0] if len(class_ids) == 1 else None


def _call_service(func, **kwargs):
    """调用 /api/v1 service 函数本体（functools.wraps 把原函数留在
    __wrapped__；绕过 domain_endpoint 装饰器让 DomainError 保留为异常，
    由工具层统一转模型可读错误文本）。"""
    raw = getattr(func, "__wrapped__", func)
    return raw(**kwargs)


def _dump(result):
    if isinstance(result, BaseModel):
        return result.model_dump(mode="json")
    return result


def _as_of(snapshot: dict) -> date:
    return date.fromisoformat(snapshot["as_of"])


def _member_guard(snapshot: dict, person_id) -> Optional[dict]:
    """person_id 必须在会话快照成员集合内（入参再过作用域校验）。"""
    if person_id is None or person_id not in set(snapshot.get("member_person_ids") or []):
        return _out_of_scope(PERSON_OUT_OF_SCOPE)
    return None


def _format_exam_catalog(exams: list, limit: int = 10) -> str:
    """候选/可用考试清单的模型可读文本（名字+日期，同名多场附稳定 exam_key，
    每行一条，最多 limit 条）。exams 直接用 service 天然序。"""
    name_counts: Dict[str, int] = {}
    for e in exams[:limit]:
        name_counts[e["exam_name"]] = name_counts.get(e["exam_name"], 0) + 1
    lines = []
    for e in exams[:limit]:
        key = e.get("exam_key")
        suffix = f"，标识：{key}" if key and name_counts.get(e["exam_name"], 0) > 1 else ""
        lines.append(f"- {e['exam_name']}（考试日期：{e.get('exam_date') or '未知'}{suffix}）")
    return "\n".join(lines)


def _exam_candidates(db, snapshot: dict, year_id: int) -> list:
    """候选考试清单：与 get_exam_list 工具完全同源（list_shared_exams
    service，域/班/学年钉法照抄 _tool_get_exam_list）——考试名模糊匹配的
    候选由此生成，绝不另写查询逻辑。调用方必须先解析年份再传 year_id
    （候选限定在所选学年）。"""
    from app.api.imports import list_shared_exams

    if snapshot["mode"] == "homeroom":
        result = _call_service(
            list_shared_exams,
            mode="homeroom",
            academic_year_id=year_id,
            # fix11：跨年先解析该学年行政班（换届后新学年是新行，快照班
            # id 配其他学年必被核心解析拒绝）；同学年即快照班，行为不变
            class_id=_homeroom_year_class(db, snapshot, year_id),
            teaching_class_id=None,
            subject=None,
            db=db,
        )
    else:
        # Q01：单班会话显式传 teaching_class_id（绝不缺省成"全部所教班"
        # 并集）；跨年时本学年班 id 绝不传给其他学年 → 传 None 并钉住
        # 任教学科（service 按该学年同学科班集合解析）。
        result = _call_service(
            list_shared_exams,
            mode="teaching",
            academic_year_id=year_id,
            class_id=None,
            teaching_class_id=(
                _single_class_id(snapshot)
                if year_id == snapshot["academic_year_id"]
                else None
            ),
            subject=snapshot.get("subject"),
            db=db,
        )
    return _dump(result).get("exams", [])


def _resolve_exam_name(
    db, snapshot: dict, args: dict, year_id: int
) -> Tuple[Optional[str], Optional[str], Optional[dict]]:
    """exam_name 统一解析（工具层唯一实现，含模糊匹配）。返回
    (exam_name, resolved_note, err)：err 非 None 时调用方直接返回；
    resolved_note 非 None 时调用方把它作为 ``exam_resolved`` 注记合进
    有数据返回的响应顶层。

    - 精确命中 → (原名, None, None)：既有行为完全不变（响应无注记）。
      精确命中 = 候选清单列有同名，或 service 存在性门可答
      （_exam_gate_in_year——候选清单按【查询时点成员】过滤，会漏列
      service 实际可答的考试：考试维度读端点按【考试时点成员】解析人群
      （F08），当期成员为空/考后变动时精确名曾被误判「不在范围」）；
    - 无精确但子串唯一命中（用户片段是考试名的子串，如「期中」）→
      (全名, 全名, None)：自动解析为该场，响应顶层注明 exam_resolved；
    - 多场子串命中 → (None, None, invalid_scope_param 候选清单)：每条
      考试名+考试日期、按日期降序、最多 10 条，注明选一场后重试；
    - 零命中 → (None, None, resource_out_of_scope 可读错误)：注明不在
      当前会话范围并列出该范围可用考试（最多 10 条），模型可一步自纠。
    exam_name 缺失 → invalid_scope_param（沿用原 _require_exam_name 语义）。
    DomainError（如该学年班未配置）原样向上抛，由 execute_session_tool
    统一转译为模型可读错误。
    """
    raw = (args.get("exam_name") or "").strip()
    if not raw:
        return None, None, {
            "error": "invalid_scope_param",
            "detail": "exam_name 必填",
        }
    exams = _exam_candidates(db, snapshot, year_id)
    # 1) 显式 exam_key（含已归并源 event:<id>）归并到规范根后精确命中：直接定位，绝不按名称混并
    from app.api import exam_events as events
    from app.db.workspace_models import WorkspaceExamEvent

    raw_canon = events.canonical_selector(db, raw) if raw.startswith("event:") else raw
    visible_keys = {e.get("exam_key") for e in exams if e.get("exam_key")}
    if raw_canon in visible_keys:
        return raw_canon, None, None
    # 2) 同名异日多场考试：按纯名称调用必须拒绝并列出日期与 exam_key，禁止静默混并
    exact_name_matches = [e for e in exams if e["exam_name"] == raw]
    if len(exact_name_matches) > 1:
        return None, None, {
            "error": "invalid_scope_param",
            "detail": (
                f"考试名「{raw}」对应 {len(exact_name_matches)} 场不同日期的考试，"
                f"请用对应考试标识（exam_key）重试：\n{_format_exam_catalog(exact_name_matches)}"
            ),
        }
    if len(exact_name_matches) == 1:
        # 唯一精确命中保留原名（兼容 exam_resolved 与旧调用方；下游分析端点再按
        # resolve_stable_exam_key 统一归并去重）
        return raw, None, None
    # 2b) 已归并旧事件名称：仅当其规范根在当前可见考试清单内时解析到该根键
    roots = events.canonical_map(db, year_id)
    merged_root_keys = sorted(
        {
            f"event:{roots[row[0]]}"
            for row in db.query(WorkspaceExamEvent.id)
            .filter_by(academic_year_id=year_id, exam_name=raw)
            .all()
            if row[0] in roots and f"event:{roots[row[0]]}" in visible_keys
        }
    )
    if len(merged_root_keys) == 1:
        return merged_root_keys[0], None, None
    if len(merged_root_keys) > 1:
        matched_exams = [e for e in exams if e.get("exam_key") in set(merged_root_keys)]
        return None, None, {
            "error": "invalid_scope_param",
            "detail": (
                f"考试名「{raw}」对应 {len(merged_root_keys)} 场不同日期的考试，"
                f"请用对应考试标识（exam_key）重试：\n{_format_exam_catalog(matched_exams)}"
            ),
        }
    if _exam_gate_in_year(db, snapshot, year_id, raw):
        return raw, None, None
    matches = [e for e in exams if raw in e["exam_name"]]
    if len(matches) == 1:
        resolved = matches[0]["exam_name"]
        return resolved, resolved, None
    if len(matches) > 1:
        return None, None, {
            "error": "invalid_scope_param",
            "detail": (
                f"考试名「{raw}」匹配到 {len(matches)} 场考试，无法唯一确定，"
                f"请选一场后用完整考试名重试：\n{_format_exam_catalog(matches)}"
            ),
        }
    if exams:
        return None, None, {
            "error": "resource_out_of_scope",
            "detail": (
                f"考试「{raw}」不在当前会话范围；当前范围可用考试如下"
                f"（可用完整名称重试）：\n{_format_exam_catalog(exams)}"
            ),
        }
    return None, None, {
        "error": "resource_out_of_scope",
        "detail": (
            f"考试「{raw}」不在当前会话范围（当前范围所选学年暂无已导入考试）"
        ),
    }


# ────────────────────── 跨学年/学期时间语义（唯一解析实现） ──────────────────────
# 用户说「上学年/上学期/上上学年/这学期」时，模型只需传 year_offset /
# term_offset；具体 id 换算在这唯一一份辅助里完成（新工具与既有工具共用）。


def _ordered_years(db) -> list:
    """全部学年（数据源 = shared.list_academic_years service，同源）按
    start_date 升序重排——service 返回降序，重排仅为 offset 换算定序，
    不另写查询。"""
    from app.api.shared import list_academic_years

    years = _dump(_call_service(list_academic_years, db=db))["years"]
    return sorted(years, key=lambda item: (item["start_date"], item["id"]))


def _ordered_terms(db) -> list:
    """全部作业学期拍平（数据源 = ws_homework_semester 表，学期设置页/
    作业看板同一事实源）按 start_date 升序——跨学年的 term_offset（如 -1
    落到上一学年第二学期）由此天然成立。

    直接 db.query 该表而非 _call_service homework.list_homework_semesters：
    该 service 按单学年解析、无表数据时回退「推导学期」（id=null，无法作
    为 term_id 直传），且返回条目不带 academic_year_id——既满足不了
    get_academic_years 按学年挂接与 unmatched_semesters 识别，也满足不了
    term_id 直传。目录类直读在本文件已有先例（_frozen_links 直读
    HomeroomTeachingLink/LinkedStudent），不属于业务事实投影门范畴。"""
    from app.db.workspace_models import WsHomeworkSemester

    rows = (
        db.query(WsHomeworkSemester)
        .order_by(WsHomeworkSemester.start_date.asc(), WsHomeworkSemester.id.asc())
        .all()
    )
    return [
        {
            "id": row.id,
            "academic_year_id": row.academic_year_id,
            "name": row.name,
            "start_date": row.start_date.isoformat(),
            "end_date": row.end_date.isoformat(),
            "is_current": bool(row.is_current),
            "mode": row.mode,
        }
        for row in rows
    ]


def _is_vacation_term(name) -> bool:
    """假期条目判定：名称含 暑假/寒假/假期（学期设置页常建「XX学年暑假」
    等作业真空区间）。假期保留在目录里（查假期作业仍有用，term_id 可直传），
    但不参与「上/下学期」相对换算——否则「上学期」会解析到假期真空区间。"""
    name = str(name or "")
    return "暑假" in name or "寒假" in name or "假期" in name


def _term_anchor_index(terms: list, as_of_iso: str) -> Optional[int]:
    """学期锚点（唯一实现，_resolve_term_arg 与 get_academic_years 共用）：
    调用方传入【非假期子序列】（假期条目已被 _is_vacation_term 剔除）。
    is_current=1 的学期优先（与学期设置页「当前学期」同一口径）；无则取含
    快照 as_of 的学期；再无则最新学期；空 → None。"""
    index = next((i for i, term in enumerate(terms) if term.get("is_current")), None)
    if index is not None:
        return index
    index = next(
        (
            i
            for i, term in enumerate(terms)
            if term["start_date"] <= as_of_iso <= term["end_date"]
        ),
        None,
    )
    if index is None and terms:
        return len(terms) - 1
    return index


def _int_or_error(value, label: str):
    if isinstance(value, bool) or not isinstance(value, int):
        return None, {"error": "invalid_scope_param", "detail": f"{label} 必须是整数"}
    return value, None


def _resolve_year_arg(db, snapshot: dict, args: dict):
    """year 参数二选一解析（工具层唯一实现）：

    - ``academic_year_id``（int）直传；
    - ``year_offset``（int，0=本学年、-1=上学年、-2=上上学年）由服务端把
      全部学年按 start_date 排序、以快照学年为锚换算成具体 id；越界返回
      可读错误并列出全部可用学年名称；
    - 都不传 → None（调用方用 snapshot["academic_year_id"]，与既有行为
      完全兼容）；
    - 同传 → 可读错误 dict。
    """
    year_id = args.get("academic_year_id")
    offset = args.get("year_offset")
    if year_id is not None and offset is not None:
        return {
            "error": "invalid_scope_param",
            "detail": "academic_year_id 与 year_offset 只能提供一个",
        }
    if year_id is None and offset is None:
        return None
    if year_id is not None:
        checked, err = _int_or_error(year_id, "academic_year_id")
        return checked if err is None else err
    offset, err = _int_or_error(offset, "year_offset")
    if err:
        return err
    years = _ordered_years(db)
    anchor_index = next(
        (
            index
            for index, year in enumerate(years)
            if year["id"] == snapshot.get("academic_year_id")
        ),
        None,
    )
    if anchor_index is None:
        return {
            "error": "invalid_scope_param",
            "detail": "快照学年不在学年目录中，无法换算 year_offset",
        }
    target = anchor_index + offset
    if target < 0 or target >= len(years):
        catalog = "、".join(year["name"] for year in years)
        return {
            "error": "invalid_scope_param",
            "detail": (
                f"year_offset={offset} 超出可用学年范围"
                f"（当前学年 {years[anchor_index]['name']}）；可用学年：{catalog}"
            ),
        }
    return years[target]["id"]


def _resolve_term_arg(db, snapshot: dict, args: dict):
    """term 参数二选一解析（仅 get_student_notes 等需要学期的工具）：

    - ``term_id``（int）直传 = ws_homework_semester.id（学期设置页同一 id），
      可直指假期条目（暑假/寒假）查假期数据；``term_offset``（int，0=本学期、
      -1=上一学期）在【非假期子序列】上排平换算（假期条目不占编号——否则
      「上学期」会落到作业真空的假期区间），锚点 = is_current 的非假期学期
      （无则含快照 as_of 的非假期学期，再无则最新非假期学期）——跨学年时
      自动落到上一学年第二学期；
    - 都不传 → None；同传/非法/无学期 → 可读错误 dict。
    """
    term_id = args.get("term_id")
    offset = args.get("term_offset")
    if term_id is not None and offset is not None:
        return {
            "error": "invalid_scope_param",
            "detail": "term_id 与 term_offset 只能提供一个",
        }
    if term_id is None and offset is None:
        return None
    if term_id is not None:
        checked, err = _int_or_error(term_id, "term_id")
        return checked if err is None else err
    offset, err = _int_or_error(offset, "term_offset")
    if err:
        return err
    terms = _ordered_terms(db)
    work = [term for term in terms if not _is_vacation_term(term["name"])]
    if not work:
        return {
            "error": "invalid_scope_param",
            "detail": "库中尚未建立学期，无法换算 term_offset",
        }
    anchor_index = _term_anchor_index(work, _as_of(snapshot).isoformat())
    if anchor_index is None:
        return {
            "error": "invalid_scope_param",
            "detail": "库中尚未建立学期，无法换算 term_offset",
        }
    target = anchor_index + offset
    if target < 0 or target >= len(work):
        catalog = "、".join(term["name"] for term in work)
        return {
            "error": "invalid_scope_param",
            "detail": (
                f"term_offset={offset} 超出可用学期范围"
                f"（当前学期 {work[anchor_index]['name']}）；可用学期：{catalog}"
            ),
        }
    return work[target]["id"]


def _year_id_of(db, snapshot: dict, args: dict) -> Tuple[Optional[int], Optional[dict]]:
    """既有工具参数化共用入口：解析 year 参数；无参 → 快照学年。
    返回 (year_id, error)；error 非 None 时调用方直接返回。"""
    resolved = _resolve_year_arg(db, snapshot, args)
    if isinstance(resolved, dict):
        return None, resolved
    return (resolved if resolved is not None else snapshot["academic_year_id"]), None


def _exam_gate_in_year(db, snapshot: dict, year_id: int, exam_name: str) -> bool:
    """「这场考试在 year_id 学年对当前会话而言 service 实际可答吗」——
    精确名放行/跨学年定位的服务端存在性判据。复用 analysis 读端点同一
    扇存在性门（_exam_exists_for_homeroom / _exam_exists_for_teaching，
    域+学年级、不限班级），绝不另写第二套过滤；数据读取仍全部由 service
    在其自身门禁（班级钉定/成员口径/投影门）内产出——本判据只决定精确
    名是否放行，放行后 service 答什么工具就回什么（含合法空态），与页面
    端点逐字段同源（A01），工具层不放大权限。

    为什么候选清单之外还需要这扇门：候选（_exam_candidates /
    readable_exam_summaries）按【查询时点成员】过滤（F09），而考试维度
    读端点按【考试时点成员】解析人群（F08 members_at）——当期成员为空
    或考后变动时（新学年名册未导入、as_of 晚于名册生效日等），候选会
    漏列 service 本可正常回答的考试，精确名曾被误判「不在当前会话范围」。

    homeroom 非快照学年拿不到「该学年当期解析的关联」，投影门退为本域
    存在性（从严：宁可让模型显式指年重试，绝不借快照关联跨年放大范围）。
    """
    from types import SimpleNamespace

    from app.api.analysis import (
        _exam_exists_for_homeroom,
        _exam_exists_for_teaching,
    )

    if snapshot["mode"] == "homeroom":
        return _exam_exists_for_homeroom(
            db,
            SimpleNamespace(
                academic_year_id=year_id,
                link_id=(
                    snapshot.get("link_id")
                    if year_id == snapshot["academic_year_id"]
                    else None
                ),
            ),
            exam_name,
        )
    return _exam_exists_for_teaching(db, year_id, exam_name)


def _exam_year_id_of(db, snapshot: dict, args: dict) -> Tuple[Optional[int], Optional[dict]]:
    """考试名工具专用学年入口（_year_id_of 之上的一层；仅解析 exam_name
    的 handler 使用，其余工具仍直接用 _year_id_of，行为不变）。

    学年钉定是为模糊匹配消歧（候选清单限定所选学年）；但用户给出完整
    【精确考试名】时，它在教师可见范围内落在哪个学年是客观事实——响应
    数据正确性优先，直接定位到该考试所在学年：

    1. 先照常 _year_id_of 解析（显式 academic_year_id / year_offset /
       缺省快照学年；解析错误原样返回）；
    2. 无 exam_name（strip 后空）或用户显式给了学年参数 → 原样返回
       year_id（显式指年 = 用户自己圈定范围，绝不擅自改指其他学年；
       无考试名则无可定位。exam_names 多项列表工具 get_rank_frequency
       即属前者：逐项解析仍在 _resolve_exam_name 于既定学年内进行）；
    3. 精确名定位：当前 year_id 内已可答（候选精确同名或 service 存在性
       门，同 _resolve_exam_name 精确判据）→ 返回原 year_id；否则遍历
       全部学年收集可答学年（单学年候选解析抛 DomainError → 跳过该学年
       继续不向上传）；
    4. 可答学年恰好 1 个 → 返回该学年 id（跨学年定位）；0 个或 ≥2 个 →
       返回原 year_id 沿用既有错误路径（同名多学年不猜）。

    跨学年定位不产生 exam_resolved 注记：响应回显考试名与数据，模型
    可自见。
    """
    year_id, err = _year_id_of(db, snapshot, args)
    if err:
        return None, err
    raw = (args.get("exam_name") or "").strip()
    if not raw:
        return year_id, None
    if args.get("academic_year_id") is not None or args.get("year_offset") is not None:
        return year_id, None

    def answerable(year: int) -> bool:
        try:
            if any(
                e["exam_name"] == raw or e.get("exam_key") == raw
                for e in _exam_candidates(db, snapshot, year)
            ):
                return True
        except DomainError:
            return False
        return _exam_gate_in_year(db, snapshot, year, raw)

    if answerable(year_id):
        return year_id, None
    matched = [
        year["id"]
        for year in _ordered_years(db)
        if year["id"] != year_id and answerable(year["id"])
    ]
    if len(matched) == 1:
        return matched[0], None
    return year_id, None


def _teaching_ctx_for_year(db, snapshot: dict, year_id: int):
    """teaching 会话按目标学年重建 ctx（跨年参数化，Q01 同约束）：

    - 目标学年 == 快照学年 → _teaching_ctx_of（原行为不变）；
    - 跨年 → 绝不把本学年教学班 id 传给其他学年（班 id 本就属于特定学年，
      service 会 404）；改用 build_teaching_params 显式解析【该学年同任教
      学科】教学班集合后构建 ctx——学科钉住快照任教学科，绝不扩大到非任
      教学科。该学年本学科确无班（含延续回退落空）→ 可读中文错误。
    """
    if year_id == snapshot["academic_year_id"]:
        return _teaching_ctx_of(db, snapshot)
    from app.api import current_teacher_id
    from app.core.context import resolve_workspace_context
    from app.core.errors import WorkspaceNotConfigured

    try:
        params, _subject, _class_ids = q.build_teaching_params(
            db, year_id, None, snapshot["subject"]
        )
    except WorkspaceNotConfigured:
        # build_teaching_params 的英文 409 换成模型可读中文（范围不变：
        # 显式学科 + 该学年班集合，未发生任何扩大）
        raise InvalidScopeParam(
            "该学年无任教学科教学班",
            details={"academic_year_id": year_id, "subject": snapshot.get("subject")},
        )
    return resolve_workspace_context(db, current_teacher_id(db), "teaching", params)


# ────────────────── fix11：homeroom 跨年班级解析（服务端，绝不猜） ──────────────────
# 换届后新学年的行政班是新行（AdministrativeClass 每年一行，id 不同），
# 「本班」跨学年的稳定身份是教师绑定的班号（Teacher.target_class_high{1,2,3}
# + homework_setting.active_grade）：换届沿班号在新学年建 grade+1 新行，
# 旧学年行原地保留。跨年查历史学年绝不能把快照（新学年）班 id 配旧学年
# 传给 resolve_workspace_context（100% ResourceOutOfScope，probe 11A）；
# 必须先按绑定班号解析出该学年的行政班行，再带着 {学年, class_id} 走核心
# 解析。解析链与 core.context._resolve_homeroom 的回退序逐字一致（① 当届
# 年级+绑定班号精确 → ② 换届后回看：该学年班号命中任一绑定班号的唯一实例
# → ③ 未换届延续 carryover），保证工具层选中的班与核心解析永不打架；
# 解析不出/歧义 → 可读中文错误（歧义列候选班），绝不猜、绝不放宽范围。


def _year_name(db, year_id: int) -> str:
    """学年显示名（错误文案用；行不存在时回退 id 字符串）。"""
    from app.db.workspace_models import AcademicYear

    row = db.get(AcademicYear, year_id)
    return (row.name if row is not None and row.name else str(year_id))


def _homeroom_year_class(db, snapshot: dict, year_id: int) -> int:
    """homeroom 会话按目标学年解析行政班 id（fix11 唯一实现）。

    - 目标学年 == 快照学年 → 快照行政班（原行为零变化；快照本就由同一
      解析链产生，且每轮工具调用前经 Q02 漂移重验）；
    - 跨年 → 照 core.context._resolve_homeroom 的回退序解析该学年的
      「本班」：① (学年, 当届年级, 绑定班号) 精确命中（UNIQUE 保证唯一）；
      ② 换届后回看历史学年：该学年内班号命中教师任一绑定班号的唯一实例
      （当年本班在低年级）；③ 未换届延续：目标学年还没建本班 → 最近一个
      更早学年沿绑定对 (年级, 班号) 的班（q.carryover_homeroom_class，
      零写入）。
    - 错误分类与核心解析同款（绝不另造口径）：学年不存在 →
      ResourceOutOfScope；解析不出/歧义 → WorkspaceNotConfigured，
      detail 为可读中文（歧义列出候选班），绝不猜、绝不退化为全年级。
    """
    if year_id == snapshot.get("academic_year_id"):
        return snapshot["class_ids"][0]
    from app.api import current_teacher_id
    from app.core.errors import ResourceOutOfScope, WorkspaceNotConfigured
    from app.db.models import Teacher
    from app.db.workspace_models import AcademicYear, AdministrativeClass
    from app.rollover.service import get_active_grade

    teacher = db.get(Teacher, current_teacher_id(db))
    ay = db.get(AcademicYear, year_id)
    if ay is None:
        # 同 core._resolve_academic_year 的分类（ResourceOutOfScope），只是
        # 提前到工具层，避免带着坏 id 深入 service
        raise ResourceOutOfScope(
            f"academic_year_id={year_id} 不存在", details={"academic_year_id": year_id}
        )
    if teacher is None:
        raise WorkspaceNotConfigured("教师身份缺失，无法解析跨学年行政班")
    grade = int(get_active_grade(db))
    bound_pairs = [
        (g, getattr(teacher, f"target_class_high{g}"))
        for g in (1, 2, 3)
        if getattr(teacher, f"target_class_high{g}") is not None
    ]
    bound_nums = {num for _g, num in bound_pairs}
    rows = (
        db.query(AdministrativeClass)
        .filter(AdministrativeClass.academic_year_id == year_id)
        .all()
    )
    # ① 精确：该学年 + 当届年级 + 绑定班号
    active_num = dict(bound_pairs).get(grade)
    if active_num is not None:
        for row in rows:
            if row.grade == grade and row.class_num == active_num:
                return row.id
    # ② 换届后回看：该学年内班号命中任一绑定班号的唯一实例
    alt = [row for row in rows if row.class_num in bound_nums]
    if len(alt) == 1 and alt[0].grade in (1, 2, 3):
        return alt[0].id
    # ③ 未换届延续：最近一个更早学年沿绑定对的班（同 context.py）
    carried = q.carryover_homeroom_class(db, teacher, year_id)
    if carried is not None:
        return carried.id
    # 解析不出/歧义 → 可读错误（错误类同核心解析，绝不猜）
    year_label = f"「{_year_name(db, year_id)}」"
    if not bound_nums:
        raise WorkspaceNotConfigured(
            f"教师尚未绑定任何年级的行政班班号，无法解析目标学年{year_label}的行政班；"
            "请先在工作台完成班级绑定"
        )
    nums_label = "、".join(str(n) for n in sorted(bound_nums))
    if len(alt) > 1:
        candidates = "、".join(
            row.label or f"{row.grade}年级{row.class_num}班" for row in alt
        )
        raise WorkspaceNotConfigured(
            f"目标学年{year_label}按教师绑定班号（{nums_label}）匹配到 "
            f"{len(alt)} 个行政班，无法唯一确定是哪一个：{candidates}；"
            "请先在该学年明确本班（核对教师班级绑定或清理重复班）后重试"
        )
    raise WorkspaceNotConfigured(
        f"目标学年{year_label}没有本人行政班（绑定班号 {nums_label} 在该学年"
        "无班级行，也无更早学年的延续班），无法跨学年查询该学年数据"
    )


def _year_scope_snapshot(db, snapshot: dict, year_id: int) -> dict:
    """跨年目标学年的同源作用域快照（fix11）：

    - homeroom：_homeroom_year_class 解析该学年行政班后经
      resolve_workspace_context 重建（成员/关联 = 该学年该班口径，
      academic_year_id == year_id——diagnosis 侧 _check_year 的硬要求）；
    - teaching：沿 _teaching_ctx_for_year 同口径（该学年任教学科班集合，
      学科钉快照任教学科；无班 → 可读错误）。
    仅跨年调用；快照学年由调用方直接用会话快照（行为不变）。
    """
    from app.api import current_teacher_id

    if snapshot["mode"] == "homeroom":
        ctx = resolve_workspace_context(
            db,
            current_teacher_id(db),
            "homeroom",
            {
                "academic_year_id": year_id,
                "class_id": _homeroom_year_class(db, snapshot, year_id),
            },
        )
        return _snapshot_of(
            db,
            ctx,
            mode="homeroom",
            academic_year_id=year_id,
            class_id=ctx.class_ids[0],
            teaching_class_id=None,
            subject=snapshot.get("subject"),
        )
    ctx = _teaching_ctx_for_year(db, snapshot, year_id)
    return _snapshot_of(
        db,
        ctx,
        mode="teaching",
        academic_year_id=year_id,
        class_id=None,
        teaching_class_id=None,
        subject=snapshot.get("subject"),
    )


def _optional_int(args: dict, name: str):
    """可选整数参数：缺省 None；类型非法 → 可读错误。"""
    value = args.get(name)
    if value is None:
        return None, None
    return _int_or_error(value, name)


def _optional_iso_date(args: dict, name: str):
    """可选 ISO 日期参数（from/to 等）：缺省 None；格式非法 → 可读错误。"""
    raw = (args.get(name) or "").strip()
    if not raw:
        return None, None
    try:
        return date.fromisoformat(raw), None
    except ValueError:
        return None, {
            "error": "invalid_scope_param",
            "detail": f"{name} 必须是 ISO 日期（YYYY-MM-DD）",
        }


def _teaching_subject_guard(snapshot: dict, subject: Optional[str]):
    """teaching 会话学科守卫（与 get_scores_table 同一红线）：任教学科之外
    一律拒绝；homeroom 原样放行（班主任可见全科）。返回 (subject, error)，
    error 非 None 时调用方直接返回。"""
    if snapshot["mode"] != "teaching":
        return subject, None
    if subject is not None and subject != snapshot.get("subject"):
        return None, _out_of_scope(
            f"该学科不在当前会话范围（当前任教学科：{snapshot.get('subject')}）"
        )
    return snapshot.get("subject"), None


# ────────────────────── 只读工具的 handler ──────────────────────


def _tool_search_students(db, snapshot: dict, args: dict) -> dict:
    """学生搜索：students list service 同源名册（homeroom_roster /
    teaching_roster），再收敛到会话快照成员集合 + 姓名/学号子串匹配。
    跨年（fix11）：按解析出的学年查名册且【成员收敛改用目标学年名册】
    ——homeroom 先解析该学年行政班（换届后新学年是新行）、teaching 沿
    该学年任教学科班集合，成员集合 = 同一服务端解析器算出的
    member_person_ids（本人班级/本人任教学科班在该学年的成员，范围限制
    不放宽、绝不扩到全年级）；本学年查询行为不变（仍收敛快照成员）。"""
    year_id, err = _year_id_of(db, snapshot, args)
    if err:
        return err
    needle = (args.get("q") or "").strip()
    same_year = year_id == snapshot["academic_year_id"]
    if snapshot["mode"] == "homeroom":
        roster = q.homeroom_roster(
            db,
            # fix11：跨年解析该学年行政班（同学年即快照班，行为不变）
            _homeroom_year_class(db, snapshot, year_id),
            _as_of(snapshot),
            year_id,
        )
    else:
        if same_year:
            scope_ids = list(snapshot["class_ids"])
        else:
            # 跨年教学：该学年同学科教学班集合，绝不复用本学年班 id
            scope_ids = q.teaching_class_ids_for_subject(
                db, year_id, snapshot.get("subject")
            )
        roster = q.teaching_roster(db, scope_ids, _as_of(snapshot), year_id)
    if same_year:
        members = set(snapshot.get("member_person_ids") or [])
    else:
        # 跨年成员收敛：目标学年名册同款服务端口径（不放宽范围限制）
        members = set(
            _year_scope_snapshot(db, snapshot, year_id).get("member_person_ids")
            or []
        )
    rows = [item for item in roster if item["person_id"] in members]
    if needle:
        rows = [
            item
            for item in rows
            if needle in (item.get("name") or "")
            or (item.get("alias") and needle in item["alias"])
        ]
    return {
        "mode": snapshot["mode"],
        "cohort_size": snapshot["cohort_size"],
        "matched": len(rows),
        "students": rows,
    }


def _tool_get_student_profile(db, snapshot: dict, args: dict) -> dict:
    guard = _member_guard(snapshot, args.get("person_id"))
    if guard:
        return guard
    year_id, err = _year_id_of(db, snapshot, args)
    if err:
        return err
    if snapshot["mode"] == "homeroom":
        from app.api.students import homeroom_student_profile

        result = _call_service(
            homeroom_student_profile,
            person_id=args["person_id"],
            academic_year_id=year_id,
            # fix11：跨年解析该学年行政班（换届后新学年是新行；查教师
            # 本人班级历史）；同学年即快照班，行为不变
            class_id=_homeroom_year_class(db, snapshot, year_id),
            term_id=None,
            db=db,
        )
    else:
        from app.api.students import teaching_student_profile

        result = _call_service(
            teaching_student_profile,
            person_id=args["person_id"],
            academic_year_id=year_id,
            # Q01：单班会话钉住该班（并集会话由 service 按同学科并集重建，
            # 语义与快照一致，多轮重验保证期间无漂移）。跨年时本学年班 id
            # 绝不传给其他学年（service 会 404）→ 传 None，service 按该学年
            # 同学科班集合解析（单教师应用=本人该学年历史班）。
            teaching_class_id=(
                _single_class_id(snapshot)
                if year_id == snapshot["academic_year_id"]
                else None
            ),
            term_id=None,
            db=db,
        )
    return _dump(result)


def _tool_get_exam_list(db, snapshot: dict, args: dict) -> dict:
    year_id, err = _year_id_of(db, snapshot, args)
    if err:
        return err
    # 与考试名模糊匹配（_exam_candidates）完全同源：同一 service、同一钉法
    result = {"exams": _exam_candidates(db, snapshot, year_id)}
    if snapshot["mode"] == "teaching":
        from app.db.workspace_models import TeachingExamScope
        official = db.query(TeachingExamScope).filter_by(
            academic_year_id=year_id, subject=snapshot.get("subject")
        ).order_by(TeachingExamScope.exam_date.desc()).all()
        if official:
            result["comparison_exams"] = [{"exam_id":e.id,"exam_name":e.exam_name,
                "grade":e.grade,"exam_date":str(e.exam_date),"subject":e.subject,
                "note":"官方对比可用；学生明细须另经成员范围校验"} for e in official]
    return result


def _tool_get_exam_stats(db, snapshot: dict, args: dict) -> dict:
    year_id, err = _exam_year_id_of(db, snapshot, args)
    if err:
        return err
    exam_name, resolved, err = _resolve_exam_name(db, snapshot, args, year_id)
    if err:
        return err
    if snapshot["mode"] == "homeroom":
        from app.api.analysis import homeroom_exam_stats

        result = _call_service(
            homeroom_exam_stats,
            exam_name=exam_name,
            academic_year_id=year_id,
            class_id=_homeroom_year_class(db, snapshot, year_id),  # fix11 跨年解析
            term_id=None,
            db=db,
        )
    else:
        from app.api.analysis import teaching_exam_stats

        result = _call_service(
            teaching_exam_stats,
            exam_name=exam_name,
            # 跨年不传本学年班 id（service 404）；该 service 无学科参数，
            # 学科由目标学年教学班推导（单教师应用=本人该学年任教学科；
            # 多学科学年 service 422 可读报错，绝不猜测）
            teaching_class_id=(
                _single_class_id(snapshot)
                if year_id == snapshot["academic_year_id"]
                else None
            ),
            academic_year_id=year_id,
            term_id=None,
            db=db,
        )
    data = _dump(result)
    if resolved:
        data["exam_resolved"] = resolved
    return data


def _tool_get_scores_table(db, snapshot: dict, args: dict) -> dict:
    year_id, err = _exam_year_id_of(db, snapshot, args)
    if err:
        return err
    exam_name, resolved, err = _resolve_exam_name(db, snapshot, args, year_id)
    if err:
        return err
    subject = (args.get("subject") or "").strip() or None
    if (
        snapshot["mode"] == "teaching"
        and subject is not None
        and subject != snapshot.get("subject")
    ):
        # teaching 会话的全科/总分越权请求：任教学科之外一律拒绝
        return _out_of_scope(
            f"该学科不在当前会话范围（当前任教学科：{snapshot.get('subject')}）"
        )
    if snapshot["mode"] == "homeroom":
        from app.api.scores import query_scores

        result = _call_service(
            query_scores,
            mode="homeroom",
            academic_year_id=year_id,
            term_id=None,
            exam_name=exam_name,
            db=db,
        )
        data = _dump(result)
    else:
        # Q01：query_scores 路由不接受班参（teaching 缺省=并集），单班
        # 会话薄调它会扩成全部所教班。改按快照班级重建 ctx，经同一
        # readable_facts 门复刻端点装配（不自写 SQL、聚合前限制班级）；
        # 跨年由 _teaching_ctx_for_year 显式解析该学年同学科班集合。
        from app.analysis import validity as val
        from app.api.schemas import TeachingScoreRow, TeachingScoresResponse
        from app.api.students import _metadata

        ctx = _teaching_ctx_for_year(db, snapshot, year_id)
        entries = q.readable_facts(db, ctx, exam_name)
        rows = []
        for e in sorted(entries, key=lambda x: (x.person_id, x.fact.subject or "")):
            fv = val.evaluate_fact_validity(e.fact, subject=e.fact.subject)
            rows.append(
                TeachingScoreRow(
                    person_id=e.person_id,
                    name=None,
                    subject=e.fact.subject,
                    score=fv.score,  # 缺考/非法保持 null，绝不转 0
                    source_domain=e.source_domain,
                )
            )
        all_ids = sorted({r.person_id for r in rows})
        name_map = q.names_for(db, all_ids)
        for r in rows:
            r.name = name_map.get(r.person_id)
        data = _dump(
            TeachingScoresResponse(
                metadata=_metadata(
                    ctx, fact_revisions=[e.fact.data_revision for e in entries]
                ),
                rows=rows,
            )
        )
    if subject is not None:
        # homeroom 会话按学科收窄输出：只保留该学科行（总分/他科行一并
        # 剔除；投影门与冲突裁决已在 service 内执行，这里仅收窄视图）
        data["rows"] = [
            row for row in data.get("rows", []) if row.get("subject") == subject
        ]
    if resolved:
        data["exam_resolved"] = resolved
    return data


def _tool_get_homework_summary(db, snapshot: dict, args: dict) -> dict:
    group_by = args.get("group_by") or "week"
    if group_by not in ("day", "week", "month"):
        return {"error": "invalid_scope_param", "detail": "group_by 仅支持 day/week/month"}
    year_id, err = _year_id_of(db, snapshot, args)
    if err:
        return err

    def _parse(name: str) -> Tuple[Optional[date], Optional[dict]]:
        raw = (args.get(name) or "").strip()
        if not raw:
            return None, None
        try:
            return date.fromisoformat(raw), None
        except ValueError:
            return None, {
                "error": "invalid_scope_param",
                "detail": f"{name} 必须是 ISO 日期（YYYY-MM-DD）",
            }

    range_from, err1 = _parse("from")
    if err1:
        return err1
    range_to, err2 = _parse("to")
    if err2:
        return err2

    from app.api.homework import homework_dashboard

    same_year = year_id == snapshot["academic_year_id"]
    if snapshot["mode"] == "homeroom":
        result = _call_service(
            homework_dashboard,
            mode="homeroom",
            class_id=_homeroom_year_class(db, snapshot, year_id),  # fix11 跨年解析
            teaching_class_id=None,
            academic_year_id=year_id,
            subject=None,
            homework_type=None,
            group_by=group_by,
            db=db,
        )
    else:
        # Q01：单班会话显式传 teaching_class_id，绝不缺省成全部所教班并集；
        # 跨年时改传 None 并钉住任教学科（该学年同学科班集合由 service 解析）
        result = _call_service(
            homework_dashboard,
            mode="teaching",
            class_id=None,
            teaching_class_id=(
                _single_class_id(snapshot) if same_year else None
            ),
            academic_year_id=year_id,
            subject=snapshot.get("subject"),
            homework_type=None,
            group_by=group_by,
            db=db,
        )
    data = _dump(result)
    if range_from is not None or range_to is not None:
        kept = []
        for group in data.get("groups", []):
            try:
                label = date.fromisoformat(group["label"])
            except (KeyError, ValueError):
                continue
            if range_from is not None and label < range_from:
                continue
            if range_to is not None and label > range_to:
                continue
            kept.append(group)
        data["groups"] = kept
    data["range"] = {"from": args.get("from"), "to": args.get("to")}
    return data


def _tool_get_homework_student(db, snapshot: dict, args: dict) -> dict:
    guard = _member_guard(snapshot, args.get("person_id"))
    if guard:
        return guard
    year_id, err = _year_id_of(db, snapshot, args)
    if err:
        return err
    from app.api.homework import homework_student

    result = _call_service(
        homework_student,
        person_id=args["person_id"],
        mode=snapshot["mode"],
        class_id=(
            # fix11：跨年解析该学年行政班（同学年即快照班，行为不变）
            _homeroom_year_class(db, snapshot, year_id)
            if snapshot["mode"] == "homeroom"
            else None
        ),
        # Q01：teaching 单班会话钉住该班（并集会话缺省语义一致）；跨年时
        # 本学年班 id 绝不传给其他学年 → None（service 按该学年班集合解析）
        teaching_class_id=(
            _single_class_id(snapshot)
            if snapshot["mode"] == "teaching"
            and year_id == snapshot["academic_year_id"]
            else None
        ),
        academic_year_id=year_id,
        db=db,
    )
    return _dump(result)


def _tool_get_homework_correlation(db, snapshot: dict, args: dict) -> dict:
    """成绩 × 作业提交率相关性（P2-C1 起改调 app.diagnosis.correlation
    同源模块：Pearson r + Spearman rho 双指标、考前窗口 [考试日−N, 考试日)
    不含考后作业、学校段位分层 + 全班；契约 docs/diagnosis-roadmap/
    p2-contracts.md §2.5）。

    对外参数与错误语义保持（p6 契约）：
    - exam_name 必传（支持部分名称模糊匹配）；homeroom 缺 subject →
      invalid_scope_param（subject 指定哪科作业，X 侧过滤保持）；
      teaching 钉住任教学科（模型传什么都不扩大范围）。
    - total_type（homeroom 缺省主三门）映射为 metric=total:{total_type}
      （definitions.metric_meta 词表校验）。
    - 跨年参数照旧透传：按目标学年重建同源快照（homeroom 恒钉快照行政班；
      teaching 跨年改解析该学年同学科班集合，Q01 同约束）。
    返回体只加不删：旧键 metadata/pairs/n/r/direction/caveats 保留
    （y 由此前的名次改为成绩分数、direction 值域随之改为
    submit_up_score_up/submit_up_score_down——P2 契约 §2.2 y=成绩指标），
    新增 rho/layers/sample/window_days/window_start/window_end/note/
    calc_version="p2-v1" 等。
    """
    year_id, err = _exam_year_id_of(db, snapshot, args)
    if err:
        return err
    exam_name, resolved, err = _resolve_exam_name(db, snapshot, args, year_id)
    if err:
        return err
    subject = (args.get("subject") or "").strip()
    if snapshot["mode"] == "teaching":
        subject = snapshot.get("subject") or subject
    if not subject:
        return {
            "error": "invalid_scope_param",
            "detail": "subject 必填（如 物理）；teaching 会话默认用任教学科",
        }
    try:
        window_days = int(args.get("window_days") or 14)
    except (TypeError, ValueError):
        return {
            "error": "invalid_scope_param",
            "detail": "window_days 必须是 14 或 30",
        }
    if window_days not in (14, 30):
        return {
            "error": "invalid_scope_param",
            "detail": "window_days 必须是 14 或 30",
        }
    from app.api import current_teacher_id
    from app.diagnosis.correlation import exam_homework_correlation

    # 与旧 service 取数同一作用域（同源 resolve_scope_snapshot 重建）：
    # homeroom 跨年先解析该学年行政班（fix11；同学年即快照班）；teaching
    # 同年钉单班（Q01 绝不扩大成并集）、跨年改传 None 并钉住任教学科
    # （service 按该学年同学科班集合解析）。
    scope = resolve_scope_snapshot(
        db,
        current_teacher_id(db),
        snapshot["mode"],
        academic_year_id=year_id,
        class_id=(
            _homeroom_year_class(db, snapshot, year_id)
            if snapshot["mode"] == "homeroom"
            else None
        ),
        teaching_class_id=(
            _single_class_id(snapshot)
            if snapshot["mode"] == "teaching"
            and year_id == snapshot["academic_year_id"]
            else None
        ),
        subject=snapshot.get("subject"),
    )
    if snapshot["mode"] == "homeroom":
        metric = f"total:{(args.get('total_type') or '').strip() or '主三门'}"
    else:
        metric = f"subject:{subject}"
    if args.get("person_id") is not None:
        from app.diagnosis.student_homework import student_homework_analysis
        person_id, error = _int_or_error(args.get("person_id"), "person_id")
        if error:
            return error
        data = student_homework_analysis(
            db, scope, subject=subject, window_days=window_days,
            person_id=person_id, end_exam_name=exam_name,
            homework_type=(args.get("homework_type") or "").strip() or None,
        )
        if resolved:
            data["exam_resolved"] = resolved
        return data
    data = exam_homework_correlation(
        db,
        scope,
        exam_name,
        window_days=window_days,
        metric=metric,
        homework_subject=subject,
        homework_type=(args.get("homework_type") or "").strip() or None,
    )
    if resolved:
        data["exam_resolved"] = resolved
    return data


def _tool_get_class_comparison(db, snapshot: dict, args: dict) -> dict:
    """教学班对比：路由 teaching_class_compare 不接受班参（恒并集），Q01
    下按快照班级重建 ctx 并复刻端点装配——直接复用端点自己的聚合助手
    （_queries/readable_facts 门），聚合前限制班级，不自写 SQL。跨年由
    _teaching_ctx_for_year 显式解析该学年同学科班集合。"""
    # 新教学平台考试以年级/考试 ID 唯一定位，汇总表不依赖学生考试列表。
    from app.db.workspace_models import TeachingExamScope
    from app.api.teaching_platform import comparison
    year_id, err = _year_id_of(db, snapshot, args)
    if err:
        return err
    query = db.query(TeachingExamScope).filter_by(academic_year_id=year_id, subject=snapshot.get("subject"))
    if args.get("exam_id") is not None:
        query = query.filter_by(id=args["exam_id"])
    elif args.get("exam_name"):
        query = query.filter_by(exam_name=str(args["exam_name"]).strip())
    else:
        query = query.filter_by(id=-1)
    if args.get("grade") is not None:
        query = query.filter_by(grade=args["grade"])
    choices = query.all()
    if len(choices) > 1:
        return {"error":"invalid_scope_param","detail":"同名考试跨年级，请指定 grade 或 exam_id",
                "candidates":[{"exam_id":e.id,"grade":e.grade,"exam_name":e.exam_name} for e in choices]}
    if len(choices) == 1:
        ctx = _teaching_ctx_for_year(db,snapshot,year_id)
        return comparison(db,choices[0],ctx)
    if args.get("exam_id") is not None:
        return {"error":"resource_out_of_scope","detail":"考试不在当前会话学年和学科范围"}
    year_id, err = _exam_year_id_of(db, snapshot, args)
    if err:
        return err
    exam_name, resolved, err = _resolve_exam_name(db, snapshot, args, year_id)
    if err:
        return err
    from app.analysis import validity as val
    from app.api.analysis import (
        _avg,
        _class_labels,
        _exam_exists_for_teaching,
    )
    from app.api.analysis_schemas import ClassCompareEntry, ClassCompareResponse
    from app.core.errors import ResourceOutOfScope

    ctx = _teaching_ctx_for_year(db, snapshot, year_id)
    class_ids = list(ctx.class_ids)
    if not _exam_exists_for_teaching(db, ctx.academic_year_id, exam_name):
        raise ResourceOutOfScope(
            "exam not found in teaching domain", details={"exam_name": exam_name}
        )
    # A1 统一口径：与教学班级对比端点同源，排除非本场年级教学班、屏蔽非法原始分
    scope = val.resolve_exam_applicable_scope(db, ctx, exam_name, class_ids=class_ids)
    applicable_ids = list(scope.applicable_class_ids)
    labels = _class_labels(db, applicable_ids)
    classes = []
    small_sample = False
    for tc_id in applicable_ids:
        cls_avail = val.evaluate_exam_availability(
            db,
            ctx,
            exam_name,
            subject=ctx.subject,
            metric_kind="raw_score",
            class_ids=[tc_id],
        )
        valid = [
            fv.score
            for fv in cls_avail.by_person.values()
            if fv.is_valid and fv.score is not None
        ]
        if len(valid) < 5:
            small_sample = True
        classes.append(
            ClassCompareEntry(
                teaching_class_id=tc_id,
                class_label=labels.get(tc_id, ""),
                member_count=len(valid),
                subject_avg=_avg(valid),
                score_basis="raw",
                source="estimated",
            )
        )
    data = _dump(ClassCompareResponse(classes=classes, small_sample=small_sample))
    if resolved:
        data["exam_resolved"] = resolved
    return data


# ────────────────────── 新增 15 个只读工具的 handler ──────────────────────


def _tool_get_class_averages(db, snapshot: dict, args: dict) -> dict:
    """官方全年级班级均分表（ADR-025）：只读 workspace_class_average 导入
    事实，不用本班学生成绩反推。"""
    year_id, err = _exam_year_id_of(db, snapshot, args)
    if err:
        return err
    exam_name, resolved, err = _resolve_exam_name(db, snapshot, args, year_id)
    if err:
        return err
    from app.api.analysis import homeroom_class_averages

    result = _call_service(
        homeroom_class_averages,
        exam_name=exam_name,
        academic_year_id=year_id,
        class_id=_homeroom_year_class(db, snapshot, year_id),  # fix11：跨年解析该学年本人班
        term_id=None,
        db=db,
    )
    data = _dump(result)
    if resolved:
        data["exam_resolved"] = resolved
    return data


def _tool_get_weekly_focus(db, snapshot: dict, args: dict) -> dict:
    """本周关注（四维信号加权）：“本周”天然以当前日期为基准，不收时间参数。"""
    from app.api.analysis import homeroom_weekly_focus

    result = _call_service(
        homeroom_weekly_focus,
        academic_year_id=snapshot["academic_year_id"],
        class_id=snapshot["class_ids"][0],
        term_id=None,
        db=db,
    )
    return _dump(result)


def _tool_get_exam_focus(db, snapshot: dict, args: dict) -> dict:
    """单场考试重点关注：进退步/波动/偏科/临界。"""
    year_id, err = _exam_year_id_of(db, snapshot, args)
    if err:
        return err
    exam_name, resolved, err = _resolve_exam_name(db, snapshot, args, year_id)
    if err:
        return err
    from app.api.analysis import homeroom_exam_focus

    result = _call_service(
        homeroom_exam_focus,
        exam_name=exam_name,
        academic_year_id=year_id,
        class_id=_homeroom_year_class(db, snapshot, year_id),  # fix11 跨年解析
        term_id=None,
        db=db,
    )
    data = _dump(result)
    if resolved:
        data["exam_resolved"] = resolved
    return data


def _tool_get_student_trends(db, snapshot: dict, args: dict) -> dict:
    """跨学年分段趋势：响应按学年分组输出（ctx 学年只定成员与投影门，
    快照学年即可）；person 已过快照成员守卫，service 内再校验一次。"""
    guard = _member_guard(snapshot, args.get("person_id"))
    if guard:
        return guard
    from app.api.analysis import homeroom_trends

    result = _call_service(
        homeroom_trends,
        person_id=args["person_id"],
        academic_year_id=snapshot["academic_year_id"],
        class_id=snapshot["class_ids"][0],
        term_id=None,
        db=db,
    )
    return _dump(result)


def _tool_get_rank_metrics(db, snapshot: dict, args: dict) -> dict:
    """可用名次指标发现（frequency 模式，供 get_rank_frequency 选 metric）。"""
    from app.api.analysis import homeroom_rank_metrics

    result = _call_service(
        homeroom_rank_metrics,
        mode="frequency",
        academic_year_id=snapshot["academic_year_id"],
        class_id=snapshot["class_ids"][0],
        term_id=None,
        db=db,
    )
    return _dump(result)


def _tool_get_rank_frequency(db, snapshot: dict, args: dict) -> dict:
    """名次/百分位/等级分频次统计：exam_names 为逗号分隔多场考试名，每项
    经 _resolve_exam_name 逐项解析（任一项多命中/零命中 → 注明「第 N 项」
    的可读错误）；任一项模糊命中时响应顶层 exam_resolved 注记解析后全名
    序列（逗号连接，与入参同序）。"""
    metric = (args.get("metric") or "").strip()
    if not metric:
        return {
            "error": "invalid_scope_param",
            "detail": "metric 必填（先用 get_rank_metrics 查可用指标）",
        }
    exam_names = (args.get("exam_names") or "").strip()
    if not exam_names:
        return {
            "error": "invalid_scope_param",
            "detail": 'exam_names 必填，多场考试用英文逗号分隔（如 "2025期中,2025期末"）',
        }
    year_id, err = _exam_year_id_of(db, snapshot, args)
    if err:
        return err
    items = [item.strip() for item in exam_names.split(",") if item.strip()]
    resolved_items: List[str] = []
    fuzzy_resolved = False
    for index, item in enumerate(items, start=1):
        one, note, item_err = _resolve_exam_name(
            db, snapshot, {"exam_name": item}, year_id
        )
        if item_err:
            # 任一项多命中/零命中：注明第 N 项后原样返回可读错误
            item_err = dict(item_err)
            item_err["detail"] = f"exam_names 第 {index} 项「{item}」：" + str(
                item_err.get("detail")
            )
            return item_err
        resolved_items.append(one)
        if note:
            fuzzy_resolved = True
    from app.api.analysis import homeroom_rank_frequency

    result = _call_service(
        homeroom_rank_frequency,
        metric=metric,
        exam_names=",".join(resolved_items),
        academic_year_id=year_id,
        class_id=_homeroom_year_class(db, snapshot, year_id),  # fix11 跨年解析
        term_id=None,
        db=db,
    )
    data = _dump(result)
    if fuzzy_resolved:
        data["exam_resolved"] = ",".join(resolved_items)
    return data


def _tool_get_rank_range(db, snapshot: dict, args: dict) -> dict:
    """按指标类型筛选区间名单：总分=名次区间（如 主三门 1–100 名）；
    语数英/高一全科=年级前百分位区间（0–100，越小越靠前）；
    选考科目=等级分区间（40–70）。"""
    year_id, err = _exam_year_id_of(db, snapshot, args)
    if err:
        return err
    exam_name, resolved, err = _resolve_exam_name(db, snapshot, args, year_id)
    if err:
        return err
    metric = (args.get("metric") or "").strip()
    if not metric:
        return {
            "error": "invalid_scope_param",
            "detail": "metric 必填（先用 get_rank_metrics 查可用指标）",
        }
    rank_min, err = _optional_int(args, "rank_min")
    if err:
        return err
    rank_max, err = _optional_int(args, "rank_max")
    if err:
        return err
    from app.api.analysis import homeroom_rank_range

    result = _call_service(
        homeroom_rank_range,
        exam_name=exam_name,
        metric=metric,
        rank_min=rank_min if rank_min is not None else 1,
        rank_max=rank_max if rank_max is not None else 100,
        academic_year_id=year_id,
        class_id=_homeroom_year_class(db, snapshot, year_id),  # fix11 跨年解析
        term_id=None,
        db=db,
    )
    data = _dump(result)
    if resolved:
        data["exam_resolved"] = resolved
    return data


def _tool_get_rank_distribution(db, snapshot: dict, args: dict) -> dict:
    """单场考试名次分布（每 40 名一档）。"""
    year_id, err = _exam_year_id_of(db, snapshot, args)
    if err:
        return err
    exam_name, resolved, err = _resolve_exam_name(db, snapshot, args, year_id)
    if err:
        return err
    from app.api.analysis import homeroom_rank_distribution

    result = _call_service(
        homeroom_rank_distribution,
        exam_name=exam_name,
        academic_year_id=year_id,
        class_id=_homeroom_year_class(db, snapshot, year_id),  # fix11 跨年解析
        term_id=None,
        db=db,
    )
    data = _dump(result)
    if resolved:
        data["exam_resolved"] = resolved
    return data


def _tool_get_score_bands(db, snapshot: dict, args: dict) -> dict:
    """高分/临界/薄弱段位分布。阈值口径为年级名次：metric 缺省 total
    （score 模式当前必 409 不可计算——绝不把名次阈值当分数比较）；subject
    缺省由 service 报可读错误（total 模式传 total_type 如 主三门）。"""
    year_id, err = _exam_year_id_of(db, snapshot, args)
    if err:
        return err
    exam_name, resolved, err = _resolve_exam_name(db, snapshot, args, year_id)
    if err:
        return err
    from app.api.analysis import homeroom_bands

    result = _call_service(
        homeroom_bands,
        exam_name=exam_name,
        subject=(args.get("subject") or "").strip() or None,
        metric=(args.get("metric") or "").strip() or "total",
        academic_year_id=year_id,
        class_id=_homeroom_year_class(db, snapshot, year_id),  # fix11 跨年解析
        term_id=None,
        db=db,
    )
    data = _dump(result)
    if resolved:
        data["exam_resolved"] = resolved
    return data


def _tool_get_homework_warnings(db, snapshot: dict, args: dict) -> dict:
    """作业缺交/连续缺交预警（service 默认区间=当前学期；跨年查询传对应
    academic_year_id；schema 对模型暴露 from/to，handler 映射为 service 的
    date_from/date_to）。"""
    year_id, err = _year_id_of(db, snapshot, args)
    if err:
        return err
    range_from, err = _optional_iso_date(args, "from")
    if err:
        return err
    range_to, err = _optional_iso_date(args, "to")
    if err:
        return err
    min_missing, err = _optional_int(args, "min_missing")
    if err:
        return err
    min_streak, err = _optional_int(args, "min_streak")
    if err:
        return err
    subject, err = _teaching_subject_guard(
        snapshot, (args.get("subject") or "").strip() or None
    )
    if err:
        return err
    from app.api.homework import homework_warnings

    result = _call_service(
        homework_warnings,
        mode=snapshot["mode"],
        class_id=(
            # fix11：跨年解析该学年行政班（同学年即快照班，行为不变）
            _homeroom_year_class(db, snapshot, year_id)
            if snapshot["mode"] == "homeroom"
            else None
        ),
        # Q01：teaching 单班会话钉住该班；跨年时本学年班 id 绝不传给其他
        # 学年 → None，service 按钉住的 subject 解析该学年班集合
        teaching_class_id=(
            _single_class_id(snapshot)
            if snapshot["mode"] == "teaching"
            and year_id == snapshot["academic_year_id"]
            else None
        ),
        academic_year_id=year_id,
        subject=subject,
        homework_type=(args.get("homework_type") or "").strip() or None,
        min_missing=min_missing if min_missing is not None else 2,
        min_streak=min_streak,
        date_from=range_from.isoformat() if range_from else None,
        date_to=range_to.isoformat() if range_to else None,
        db=db,
    )
    return _dump(result)


def _tool_get_homework_assignments(db, snapshot: dict, args: dict) -> dict:
    """作业批次分页列表（assigned_date 降序，返回含 assignment_id，配合
    get_homework_assignment_detail 查逐人明细）；schema 暴露 from/to，
    handler 映射为 service 的 from_date/to_date。跨年按 _year_id_of 解析
    （2026-10-23 补齐：academic_year_id/year_offset，同学年行为不变）。"""
    year_id, err = _year_id_of(db, snapshot, args)
    if err:
        return err
    range_from, err = _optional_iso_date(args, "from")
    if err:
        return err
    range_to, err = _optional_iso_date(args, "to")
    if err:
        return err
    limit, err = _optional_int(args, "limit")
    if err:
        return err
    subject, err = _teaching_subject_guard(
        snapshot, (args.get("subject") or "").strip() or None
    )
    if err:
        return err
    from app.api.homework import homework_assignments_list

    result = _call_service(
        homework_assignments_list,
        mode=snapshot["mode"],
        class_id=(
            # fix11：跨年解析该学年行政班（同学年即快照班，行为不变）
            _homeroom_year_class(db, snapshot, year_id)
            if snapshot["mode"] == "homeroom"
            else None
        ),
        # Q01：teaching 单班会话钉住该班（绝不缺省成全部所教班并集）；跨年
        # 时本学年班 id 绝不传给其他学年 → None（service 按该学年班集合解析）
        teaching_class_id=(
            _single_class_id(snapshot)
            if snapshot["mode"] == "teaching"
            and year_id == snapshot["academic_year_id"]
            else None
        ),
        academic_year_id=year_id,
        subject=subject,
        homework_type=(args.get("homework_type") or "").strip() or None,
        from_date=range_from.isoformat() if range_from else None,
        to_date=range_to.isoformat() if range_to else None,
        limit=limit if limit is not None else 100,
        db=db,
    )
    return _dump(result)


def _tool_get_homework_assignment_detail(db, snapshot: dict, args: dict) -> dict:
    """单批次逐人明细；归属校验由 service 的 _load_accessible_assignment
    承担（越界 404 → 统一转模型可读错误文本）。跨年按 _year_id_of 解析
    （2026-10-23 补齐：批次 id 属特定学年，指错学年自然 404 越界文本）。"""
    assignment_id, err = _int_or_error(args.get("assignment_id"), "assignment_id")
    if err:
        return err
    year_id, err = _year_id_of(db, snapshot, args)
    if err:
        return err
    from app.api.homework import homework_assignment_detail

    result = _call_service(
        homework_assignment_detail,
        assignment_id=assignment_id,
        mode=snapshot["mode"],
        class_id=(
            # fix11：跨年解析该学年行政班（同学年即快照班，行为不变）
            _homeroom_year_class(db, snapshot, year_id)
            if snapshot["mode"] == "homeroom"
            else None
        ),
        # Q01：teaching 单班会话钉住该班；跨年时本学年班 id 绝不传给其他学年
        teaching_class_id=(
            _single_class_id(snapshot)
            if snapshot["mode"] == "teaching"
            and year_id == snapshot["academic_year_id"]
            else None
        ),
        academic_year_id=year_id,
        db=db,
    )
    return _dump(result)


def _tool_get_student_notes(db, snapshot: dict, args: dict) -> dict:
    """成长/谈话档案（仅教师手动档案，系统内部标记由 service 排除）；
    支持学年与学期相对时间（year_offset/term_offset）。

    学期参数语义（时间语义批次修正）：term_id/term_offset 指向
    ws_homework_semester（学期设置页同一事实源）。service list_notes 的
    term_id 属 P1 学期体系（真实部署无数据、无维护入口），不再透传——
    解析出作业学期后在工具层按学期起止日期过滤 service 返回的档案 date
    （与 get_homework_summary 的 from/to 工具层过滤同一模式）。"""
    guard = _member_guard(snapshot, args.get("person_id"))
    if guard:
        return guard
    year_id, err = _year_id_of(db, snapshot, args)
    if err:
        return err
    term_id = _resolve_term_arg(db, snapshot, args)
    if isinstance(term_id, dict):
        return term_id
    term = None
    if term_id is not None:
        terms = _ordered_terms(db)
        term = next((item for item in terms if item["id"] == term_id), None)
        if term is None:
            catalog = "、".join(item["name"] for item in terms) or "（无）"
            return {
                "error": "invalid_scope_param",
                "detail": f"term_id={term_id} 不存在；可用学期：{catalog}",
            }
    from app.api.students_mgmt import list_notes

    result = _call_service(
        list_notes,
        mode=snapshot["mode"],
        person_id=args["person_id"],
        academic_year_id=year_id,
        # 与 Q01 钉班一致：homeroom 跨年解析该学年行政班（fix11，同学年即
        # 快照班）；teaching 单班钉班、跨年不传本学年班 id
        class_id=(
            _homeroom_year_class(db, snapshot, year_id)
            if snapshot["mode"] == "homeroom"
            else None
        ),
        teaching_class_id=(
            _single_class_id(snapshot)
            if snapshot["mode"] == "teaching"
            and year_id == snapshot["academic_year_id"]
            else None
        ),
        # P1 Term 表学期真实无数据：绝不透传 term_id（过滤见 docstring）
        term_id=None,
        subject=None,
        db=db,
    )
    data = _dump(result)
    if term is not None:
        start = date.fromisoformat(term["start_date"])
        end = date.fromisoformat(term["end_date"])
        kept = []
        for note in data.get("notes", []):
            try:
                note_date = date.fromisoformat(note["date"])
            except (KeyError, TypeError, ValueError):
                continue
            if start <= note_date <= end:
                kept.append(note)
        data["notes"] = kept
        # 附上生效学期（模型可核对区间；不传学期参数时无此键=不过滤；
        # term_id 直传假期条目时 vacation=true，区间即假期起止）
        data["term"] = {
            "id": term["id"],
            "name": term["name"],
            "start_date": term["start_date"],
            "end_date": term["end_date"],
            "vacation": _is_vacation_term(term["name"]),
        }
    return data


def _tool_get_academic_years(db, snapshot: dict, args: dict) -> dict:
    """学年+学期目录（时间语义锚点）：学期源 = ws_homework_semester
    （学期设置页同一事实源，学期名即用户维护名称如「2026学年第一学期」，
    模型可按名称直接匹配取起止日期）；每条学年/学期带 is_current 与
    year_offset/term_offset 标注。假期条目（暑假/寒假/假期）仍列出并标
    ``vacation: true``，但 ``term_offset: null`` 不占编号——「上/下学期」
    偏移只在非假期子序列上计数（两者共用同一实现）。作业学期挂的
    academic_year_id 对不上学年目录时不静默丢弃，收入顶层
    unmatched_semesters。"""
    years = _ordered_years(db)
    terms = _ordered_terms(db)
    work = [term for term in terms if not _is_vacation_term(term["name"])]
    anchor_year_id = snapshot.get("academic_year_id")
    anchor_year_index = next(
        (i for i, year in enumerate(years) if year["id"] == anchor_year_id), None
    )
    anchor_term_index = _term_anchor_index(work, _as_of(snapshot).isoformat())
    # 偏移只在非假期子序列上计数；假期条目查不到映射 → term_offset=null
    term_offset_by_id = {
        term["id"]: index - anchor_term_index
        for index, term in enumerate(work)
    }
    current_term_id = (
        work[anchor_term_index]["id"] if anchor_term_index is not None else None
    )
    known_year_ids = {year["id"] for year in years}
    unmatched = [term for term in terms if term["academic_year_id"] not in known_year_ids]

    def _term_view(term: dict) -> dict:
        return {
            "id": term["id"],
            "name": term["name"],
            "start_date": term["start_date"],
            "end_date": term["end_date"],
            "vacation": _is_vacation_term(term["name"]),
            "is_current": term["id"] == current_term_id,
            "term_offset": term_offset_by_id.get(term["id"]),
        }

    return {
        "current_date": snapshot.get("as_of"),
        "current_academic_year_id": anchor_year_id,
        "current_term_id": current_term_id,
        "years": [
            {
                "id": year["id"],
                "name": year["name"],
                "start_date": year["start_date"],
                "end_date": year["end_date"],
                "is_current": year["id"] == anchor_year_id,
                "year_offset": (
                    index - anchor_year_index
                    if anchor_year_index is not None
                    else None
                ),
                "terms": [
                    _term_view(term)
                    for term in terms
                    if term["academic_year_id"] == year["id"]
                ],
            }
            for index, year in enumerate(years)
        ],
        # 挂不上学年目录的作业学期（如目录外学年被删的孤儿行）：原样列出，
        # 绝不静默丢弃——模型可据此告知用户目录与学期设置不一致
        "unmatched_semesters": [
            {
                "id": term["id"],
                "academic_year_id": term["academic_year_id"],
                "name": term["name"],
                "start_date": term["start_date"],
                "end_date": term["end_date"],
                "is_current": term["is_current"],
                "vacation": _is_vacation_term(term["name"]),
                "term_offset": term_offset_by_id.get(term["id"]),
            }
            for term in unmatched
        ],
    }


def _tool_get_exam_students(db, snapshot: dict, args: dict) -> dict:
    """单场考试逐人分科+总分矩阵——“全班这次考多少分”的宽表视角。
    与 get_scores_table 分工：后者逐人分数行（教学域单科），本工具班主任
    域分科矩阵，每人一行含选科等级分、年级百分位、学籍与各总分口径名次
    （跨域冲突注记已随 Q10 规范值链路于 2026-10-20 退役）。"""
    year_id, err = _exam_year_id_of(db, snapshot, args)
    if err:
        return err
    exam_name, resolved, err = _resolve_exam_name(db, snapshot, args, year_id)
    if err:
        return err
    from app.api.analysis import homeroom_exam_students

    result = _call_service(
        homeroom_exam_students,
        exam_name=exam_name,
        academic_year_id=year_id,
        class_id=_homeroom_year_class(db, snapshot, year_id),  # fix11 跨年解析
        term_id=None,
        db=db,
    )
    data = _dump(result)
    subject = (args.get("subject") or "").strip()
    if subject and "error" not in data:
        # 按学科收窄视图（可读数据范围已在 service 内裁决，这里仅收窄展示）
        for student in data.get("students", []):
            student["scores"] = {
                key: value
                for key, value in (student.get("scores") or {}).items()
                if key == subject
            }
    if resolved:
        data["exam_resolved"] = resolved
    return data


def _tool_get_diagnosis_summary(db, snapshot: dict, args: dict) -> dict:
    """诊断摘要（P1-B4，契约 docs/diagnosis-roadmap/p1-contracts.md §6.3）：
    「学生页诊断卡 / 班主任首页类型分布卡 / AI 工具」三处同源——AI 侧薄封装，
    数据 = B1 诊断特征层（app.diagnosis.features）+ B2 类型引擎
    （app.diagnosis.types），与页面端点完全同一 service，绝不另写计算。

    - person_id 传 → 单生汇总：features（六类指标）+ types（主类型/次标签/
      证据）；person_id 先过会话快照成员守卫。
    - person_id 缺省 → 班级汇总：class_features（每生 features 列表 + 班级级
      汇总）+ 每生 classify 结果（类型分布由此聚合）。
    - B1/B2 端点未部署（P1-B4 分支）→ 返回 not_available 可读引导（模型改用
      既有工具）；合并后 import 成立即自动接线，本 handler 无需再改。
    - fix11 跨年：按目标学年重建同源快照（homeroom 解析该学年行政班 /
      teaching 该学年任教学科班集合）再调 features——_check_year 要求
      scope.academic_year_id == year；学生不在【该学年】名册 → 可读说明。
      快照学年行为零变化。
    只读；scope 语义照契约 §0.2——快照即已解析作用域，homeroom 全科+总分、
    teaching 仅任教学科，绝不跨域取数；输出携带口径版本 calc_version=p1-v1。
    """
    person_id, err = _optional_int(args, "person_id")
    if err:
        return err
    year_id, err = _year_id_of(db, snapshot, args)
    if err:
        return err
    try:
        from app.diagnosis.features import class_features, student_features
        from app.diagnosis.types import classify_student
    except ImportError:
        # 待接线点：P1-B1/B2 合并后此分支自然失效（import 成立即走下方
        # 真实数据路径），主控接线时无需改动本工具。
        return {
            "error": "not_available",
            "detail": (
                "诊断摘要暂不可用：诊断特征层（P1-B1/B2 端点）尚未部署到当前"
                "环境。可先用 get_student_profile / get_exam_focus / "
                "get_weekly_focus / get_homework_warnings 等既有工具查看成绩与"
                "关注名单；诊断端点上线后本工具将自动提供同源 features/types"
                "（只读，口径版本 p1-v1）。"
            ),
        }
    # fix11 跨年：diagnosis 侧 _check_year 硬要求 scope.academic_year_id ==
    # year，且成员口径必须是【该学年本班名册】——按目标学年重建同源快照
    # （homeroom 解析该学年行政班；teaching 沿该学年任教学科班集合）。
    # 快照学年沿用会话快照（原行为零变化）。
    if year_id == snapshot["academic_year_id"]:
        scope = snapshot
        if person_id is not None:
            guard = _member_guard(snapshot, person_id)
            if guard:
                return guard
    else:
        scope = _year_scope_snapshot(db, snapshot, year_id)
        if person_id is not None and person_id not in set(
            scope.get("member_person_ids") or []
        ):
            return _out_of_scope(
                f"该学生不在目标学年「{_year_name(db, year_id)}」的班级名册"
                "范围内，无法查询该学年诊断摘要"
            )
    if person_id is not None:
        features = student_features(db, scope, person_id, year_id)
        return {
            "summary_kind": "student",
            "academic_year_id": year_id,
            "calc_version": "p1-v1",
            "features": features,
            "types": classify_student(features),
        }
    cls = class_features(db, scope, year_id)
    # class_features 每生列表键名契约注释未冻结（§2 仅写「每生 features 的
    # 列表 + 班级级汇总」）：主读 students，兼容 features 键（接线时如实际
    # 键名不同，只改这一行）。
    rows = (
        (cls.get("students") if isinstance(cls, dict) else None)
        or (cls.get("features") if isinstance(cls, dict) else None)
        or []
    )
    return {
        "summary_kind": "class",
        "academic_year_id": year_id,
        "calc_version": "p1-v1",
        "class_features": cls,
        "types_by_person": [
            {
                "person_id": (row or {}).get("person_id"),
                # B1 class_features 的行为 {person_id, name, features} 包装；
                # 裸 features dict（无 features 键）按原样传入。
                "types": classify_student(
                    (row or {}).get("features")
                    if isinstance((row or {}).get("features"), dict)
                    else (row or {})
                ),
            }
            for row in rows
        ],
    }


# ────────────────── 2026-10-23 AI 覆盖补齐：三个近期端点的薄封装 ──────────────────


def _tool_get_rank_bands(db, snapshot: dict, args: dict) -> dict:
    """全年级名次段表（读随考试导入的《总分名次段表》，2026-10-20 上线端点
    homeroom_rank_bands 的薄封装）：各班与全年级在各名次段的人数，不从
    学生名次现算——与 get_rank_distribution（本班学生名次每 40 名一档现算）
    数据来源不同。total_type 透传（缺省/非法口径由 service 回退该场默认
    口径，available_total_types 列出可选）。"""
    year_id, err = _exam_year_id_of(db, snapshot, args)
    if err:
        return err
    exam_name, resolved, err = _resolve_exam_name(db, snapshot, args, year_id)
    if err:
        return err
    from app.api.analysis import homeroom_rank_bands

    result = _call_service(
        homeroom_rank_bands,
        exam_name=exam_name,
        total_type=(args.get("total_type") or "").strip() or None,
        academic_year_id=year_id,
        class_id=_homeroom_year_class(db, snapshot, year_id),  # fix11：跨年解析该学年本人班
        term_id=None,
        db=db,
    )
    data = _dump(result)
    if resolved:
        data["exam_resolved"] = resolved
    return data


def _tool_get_teaching_score_bands(db, snapshot: dict, args: dict) -> dict:
    """任教学科分数段分析（2026-10-18 上线端点 teaching_exam_score_bands 的
    薄封装）：当前范围每个教学班一列 + 合并列，5/10/20 分一段（左闭右开）。
    不暴露 teaching_class_id——Q01 钉班：同学年单班会话显式传该班、并集
    会话传 None（合并列语义）、跨年绝不把本学年班 id 传给其他学年（service
    按该学年任教学科班集合解析）；band_width 透传（非法值由 service 422，
    错误文本经 execute_session_tool 统一转给模型）。"""
    year_id, err = _exam_year_id_of(db, snapshot, args)
    if err:
        return err
    exam_name, resolved, err = _resolve_exam_name(db, snapshot, args, year_id)
    if err:
        return err
    from app.api.analysis import teaching_exam_score_bands

    band_width = args.get("band_width")
    result = _call_service(
        teaching_exam_score_bands,
        exam_name=exam_name,
        band_width=(
            # 非整数/缺省交回 service 默认 10；整数非法值（如 7）由 service
            # 422 白名单拒绝（SCORE_BAND_WIDTHS = {5,10,20}）
            band_width
            if isinstance(band_width, int) and not isinstance(band_width, bool)
            else 10
        ),
        teaching_class_id=(
            # Q01：单班会话钉住该班（绝不缺省成全部所教班并集）；跨年时本
            # 学年班 id 绝不传给其他学年 → None（service 解析该学年班集合）
            _single_class_id(snapshot)
            if year_id == snapshot["academic_year_id"]
            else None
        ),
        academic_year_id=year_id,
        term_id=None,
        db=db,
    )
    data = _dump(result)
    if resolved:
        data["exam_resolved"] = resolved
    return data


def _tool_get_homework_student_subjects(db, snapshot: dict, args: dict) -> dict:
    """单个学生逐学科作业×成绩总览（2026-10-22 上线端点
    homeroom_student_homework_subjects 的薄封装，仅班主任域）：全科并列，
    成绩口径按学科自适应（高一全科与高二/三语数英=年级百分位换算、高二/三
    六选科=等级分），未选修/无成绩事实的学科由 service 跳过。2026-10-23 起
    window_mode 默认 between_exams（提交率区间=上一次考试次日至本次考试前，
    首场自本学期开始）；fixed=考试日前 window_days 天的旧口径。person_id
    先过快照成员守卫；跨年由 _year_id_of 解析后传该学年行政班（fix11），
    service 在目标学年名册内再校验（越界 404 → 可读错误文本）。"""
    guard = _member_guard(snapshot, args.get("person_id"))
    if guard:
        return guard
    year_id, err = _year_id_of(db, snapshot, args)
    if err:
        return err
    window_mode = (args.get("window_mode") or "between_exams").strip()
    if window_mode not in ("fixed", "between_exams"):
        return {
            "error": "invalid_scope_param",
            "detail": "window_mode 必须是 fixed 或 between_exams",
        }
    try:
        window_days = int(args.get("window_days") or 14)
    except (TypeError, ValueError):
        return {
            "error": "invalid_scope_param",
            "detail": "window_days 必须是 14 或 30",
        }
    if window_days not in (14, 30):
        return {
            "error": "invalid_scope_param",
            "detail": "window_days 必须是 14 或 30",
        }
    from app.diagnosis.correlation_router import homeroom_student_homework_subjects

    result = _call_service(
        homeroom_student_homework_subjects,
        person_id=args["person_id"],
        window_days=window_days,
        window_mode=window_mode,
        academic_year_id=year_id,
        class_id=_homeroom_year_class(db, snapshot, year_id),  # fix11：跨年解析该学年行政班
        db=db,
    )
    return _dump(result)


# ────────────────────── 注册表（domains 声明 + 域投影） ──────────────────────


@dataclass(frozen=True)
class WsToolSpec:
    name: str
    description: str
    input_schema: dict
    domains: Tuple[str, ...]  # 允许出现的会话域（"homeroom"/"teaching"）
    handler: Callable[[object, dict, dict], dict]


_PERSON_SCHEMA = {
    "type": "object",
    "properties": {
        "person_id": {"type": "integer", "description": "会话范围内学生身份 ID"}
    },
    "required": ["person_id"],
}
# exam_name 统一模糊匹配语义（工具层 _resolve_exam_name 同一实现）：
# 精确命中直接用；唯一子串命中自动解析并在响应 exam_resolved 注明；
# 多命中返回候选清单；零命中报不在范围并列出可用考试。
_EXAM_NAME_DESC = (
    "考试名称，支持部分名称模糊匹配（如“期中”）；唯一命中自动解析"
    "并在响应 exam_resolved 注明，多命中返回候选清单"
)
_EXAM_SCHEMA = {
    "type": "object",
    "properties": {"exam_name": {"type": "string", "description": _EXAM_NAME_DESC}},
    "required": ["exam_name"],
}

# 跨学年相对时间参数（描述统一：二选一、缺省本学年；服务端 _resolve_year_arg
# 唯一解析）。既有 9 工具与多数新工具共用。
_YEAR_ARGS_SCHEMA = {
    "academic_year_id": {
        "type": "integer",
        "description": "可选，学年 ID；与 year_offset 二选一，缺省当前学年",
    },
    "year_offset": {
        "type": "integer",
        "description": "可选，相对学年偏移：0=本学年，-1=上学年，-2=上上学年；与 academic_year_id 二选一",
    },
}
# 学期相对时间参数（仅 get_student_notes）。学期 = ws_homework_semester
# （学期设置页同一 ID 体系）。
_TERM_ARGS_SCHEMA = {
    "term_id": {
        "type": "integer",
        "description": "可选，学期 ID（ws_homework_semester.id，学期设置页同一 ID）；与 term_offset 二选一",
    },
    "term_offset": {
        "type": "integer",
        "description": "可选，相对学期偏移：0=本学期，-1=上一学期（假期条目如暑假不占编号，-1 跳过假期；跨学年自动落到上一学年第二学期）；与 term_id 二选一",
    },
}


def _schema_with_year_args(properties: dict, required: Optional[list] = None) -> dict:
    """在既有 properties 上追加跨学年参数（保持既有键不变）。"""
    schema = {
        "type": "object",
        "properties": {**properties, **_YEAR_ARGS_SCHEMA},
    }
    if required:
        schema["required"] = list(required)
    return schema


TOOL_REGISTRY: List[WsToolSpec] = [
    WsToolSpec(
        name="search_students",
        description="按姓名/学号关键字搜索当前会话范围内的学生名单（含 person_id/姓名/学号，按学号排序）",
        input_schema=_schema_with_year_args(
            {"q": {"type": "string", "description": "姓名或学号关键字，可留空返回全部"}}
        ),
        domains=("homeroom", "teaching"),
        handler=_tool_search_students,
    ),
    WsToolSpec(
        name="get_student_profile",
        description="查询单个学生的成绩画像（学科/考试/分数；仅当前会话域内学科口径）",
        input_schema=_schema_with_year_args(
            {"person_id": _PERSON_SCHEMA["properties"]["person_id"]},
            required=["person_id"],
        ),
        domains=("homeroom", "teaching"),
        handler=_tool_get_student_profile,
    ),
    WsToolSpec(
        name="get_exam_list",
        description="列出当前会话范围内可读的考试（名称/日期/科目集合）",
        input_schema=_schema_with_year_args({}),
        domains=("homeroom", "teaching"),
        handler=_tool_get_exam_list,
    ),
    WsToolSpec(
        name="get_exam_stats",
        description="查询单场考试的班内统计（均分/最高最低/有效与缺考人数；班主任视角含全科与总分，教师视角仅任教学科）",
        input_schema=_schema_with_year_args(
            {"exam_name": _EXAM_SCHEMA["properties"]["exam_name"]},
            required=["exam_name"],
        ),
        domains=("homeroom", "teaching"),
        handler=_tool_get_exam_stats,
    ),
    WsToolSpec(
        name="get_scores_table",
        description="查询单场考试的逐人成绩表（homeroom 含全科+总分，teaching 仅任教学科）",
        input_schema=_schema_with_year_args(
            {
                "exam_name": {"type": "string", "description": _EXAM_NAME_DESC},
                "subject": {
                    "type": "string",
                    "description": "可选，按学科过滤（teaching 会话仅接受任教学科）",
                },
            },
            required=["exam_name"],
        ),
        domains=("homeroom", "teaching"),
        handler=_tool_get_scores_table,
    ),
    WsToolSpec(
        name="get_homework_summary",
        description="按日/周/月汇总作业批次与缺交情况，可用 from/to（ISO 日期）限定区间",
        input_schema=_schema_with_year_args(
            {
                "from": {"type": "string", "description": "起始日期 YYYY-MM-DD"},
                "to": {"type": "string", "description": "结束日期 YYYY-MM-DD"},
                "group_by": {"type": "string", "enum": ["day", "week", "month"]},
            }
        ),
        domains=("homeroom", "teaching"),
        handler=_tool_get_homework_summary,
    ),
    WsToolSpec(
        name="get_homework_student",
        description="查询单个学生的作业事件流与连续缺交情况",
        input_schema=_schema_with_year_args(
            {"person_id": _PERSON_SCHEMA["properties"]["person_id"]},
            required=["person_id"],
        ),
        domains=("homeroom", "teaching"),
        handler=_tool_get_homework_student,
    ),
    WsToolSpec(
        name="get_homework_correlation",
        description=(
            "查看单个学生时必须传person_id（先用search_students查身份），返回该生截至exam_name的"
            "多次考试与考前作业纵向分析：高一年级百分位，高二三等级分，绝不用班级相关推断个人。"
            "不传person_id时兼容旧班级分析。"
            "计算「作业提交率 × 成绩」的 Pearson r 与 Spearman rho 相关，回答"
            "“交作业越勤的学生成绩是否更好”“缺交和成绩有没有关系”。"
            "X=考前窗口（window_days=14|30，不含考试当日与考后作业）内的作业"
            "提交率（忘带/请假/出勤不计入分子分母）；Y=成绩分数：homeroom 口径"
            "为指定总分口径分数（total_type 默认主三门，需传 subject 指定哪科"
            "作业），teaching 口径为任教学科单科分数（固定会话学科）。输出按"
            "该场学校段位（高分/临界/薄弱）+ 全班分层给出 r/rho 与样本数，"
            "n<8、零方差或分母未知占比>50% 的层不可计算。exam_name 必传"
            "（支持部分名称模糊匹配，如“期中”）。相关仅描述统计关联，"
            "不构成因果或提分保证。"
        ),
        input_schema=_schema_with_year_args(
            {
                "person_id": {"type": "integer", "description": "个人分析必传，来自当前范围search_students的身份ID"},
                "exam_name": {"type": "string", "description": _EXAM_NAME_DESC},
                "subject": {
                    "type": "string",
                    "description": "作业学科（homeroom 必填如 物理；teaching 固定任教学科）",
                },
                "window_days": {
                    "type": "integer",
                    "enum": [14, 30],
                    "description": "可选，考前窗口天数（默认 14；不含考试当日与考后作业）",
                },
                "homework_type": {
                    "type": "string",
                    "description": "可选，按作业种类过滤提交率（如 练习册）",
                },
                "total_type": {
                    "type": "string",
                    "description": "homeroom 可选，总分口径（默认主三门）",
                },
            },
            required=["exam_name"],
        ),
        domains=("homeroom", "teaching"),
        handler=_tool_get_homework_correlation,
    ),
    WsToolSpec(
        name="get_class_comparison",
        description="查询单场教学班级对比：教学平台考试含官方质量分析与来源；旧模板返回本人班样本估算。可用 get_exam_list 的 comparison_exams 中 exam_id 定位",
        input_schema=_schema_with_year_args(
            {"exam_name": _EXAM_SCHEMA["properties"]["exam_name"],
             "exam_id":{"type":"integer","description":"教学平台考试 ID，与 exam_name 二选一"},
             "grade":{"type":"integer","enum":[1,2,3],"description":"高一/高二/高三，同名考试用于消歧"}},
            required=[],
        ),
        domains=("teaching",),
        handler=_tool_get_class_comparison,
    ),
    # ────────────────── 新增 15 个只读工具（跨学年时间语义） ──────────────────
    WsToolSpec(
        name="get_class_averages",
        description=(
            "查询单场考试的官方全年级班级均分表（随考试导入的班级均分事实，"
            "非本班成绩反推）：各班各科/各总分口径均分、总分指标包（均分/"
            "及格率/高分率/低分率/标准差，文件未提供的指标为 null）与 "
            "total_ranks 排名（平行班/实验班按班型分组各排的名次，不是全"
            "年级名次）、本班班号；口径由该场考试实际导入内容动态生成。"
            "选科均分为 0 表示该班无人选该科，不是真实分数，不得计入平均、"
            "比较或当最低分。班主任专属。"
        ),
        input_schema=_schema_with_year_args(
            {"exam_name": {"type": "string", "description": _EXAM_NAME_DESC}},
            required=["exam_name"],
        ),
        domains=("homeroom",),
        handler=_tool_get_class_averages,
    ),
    WsToolSpec(
        name="get_weekly_focus",
        description=(
            "查询班主任本周关注名单（四维信号加权：连续缺交、本周缺交激增、"
            "最近考试进退步/波动/偏科/临界、谈话跟进待办）；“本周”天然以"
            "当前日期为基准。班主任专属。"
        ),
        input_schema={"type": "object", "properties": {}},
        domains=("homeroom",),
        handler=_tool_get_weekly_focus,
    ),
    WsToolSpec(
        name="get_exam_focus",
        description=(
            "查询单场考试的重点关注学生：明显进退步、波动风险、临界/薄弱段、"
            "严重偏科、稳定优秀（含前次名次与名次变化）。班主任专属。"
        ),
        input_schema=_schema_with_year_args(
            {"exam_name": {"type": "string", "description": _EXAM_NAME_DESC}},
            required=["exam_name"],
        ),
        domains=("homeroom",),
        handler=_tool_get_exam_focus,
    ),
    WsToolSpec(
        name="get_student_trends",
        description=(
            "查询单个学生的跨学年分段成绩趋势（按学年分组的历次考试"
            "分数/等第/名次点）。班主任专属。"
        ),
        input_schema={
            "type": "object",
            "properties": {
                "person_id": _PERSON_SCHEMA["properties"]["person_id"]
            },
            "required": ["person_id"],
        },
        domains=("homeroom",),
        handler=_tool_get_student_trends,
    ),
    WsToolSpec(
        name="get_rank_metrics",
        description=(
            "查询当前年级可用的名次统计指标清单（metric 值/名称/口径类型），"
            "供 get_rank_frequency / get_rank_range 选参。班主任专属。"
        ),
        input_schema={"type": "object", "properties": {}},
        domains=("homeroom",),
        handler=_tool_get_rank_metrics,
    ),
    WsToolSpec(
        name="get_rank_frequency",
        description=(
            "按指标统计多场考试的名次档/百分位/等第频次（每生每档次数），"
            "exam_names 为逗号分隔的多场考试名（如 \"2025期中,2025期末\"），"
            "每项支持部分名称模糊匹配。"
            "metric 先用 get_rank_metrics 查。班主任专属。"
        ),
        input_schema=_schema_with_year_args(
            {
                "metric": {
                    "type": "string",
                    "description": "指标（get_rank_metrics 返回的 value，如 total:主三门）",
                },
                "exam_names": {
                    "type": "string",
                    "description": (
                        "逗号分隔的多场考试名，如 \"2025期中,2025期末\"；每项支持部分名称"
                        "模糊匹配（如“期中”），任一项多命中/零命中会报错并注明第几项，"
                        "解析成功且含模糊项时响应 exam_resolved 注明逐项解析结果"
                    ),
                },
            },
            required=["metric", "exam_names"],
        ),
        domains=("homeroom",),
        handler=_tool_get_rank_frequency,
    ),
    WsToolSpec(
        name="get_rank_range",
        description=(
            "按指标类型筛选区间学生名单：总分=名次区间（如 主三门 1–100 名）；"
            "语数英与高一各学科=年级前百分位区间（0–100，越小越靠前）；"
            "选考科目=等级分区间（40–70）。含班内名次换算。"
            "metric 先用 get_rank_metrics 查。班主任专属。"
        ),
        input_schema=_schema_with_year_args(
            {
                "exam_name": {"type": "string", "description": _EXAM_NAME_DESC},
                "metric": {
                    "type": "string",
                    "description": "指标（get_rank_metrics 返回的 value）",
                },
                "rank_min": {
                    "type": "integer",
                    "description": "可选，区间下限，单位随指标（名次/前%/等级分，默认 1）",
                },
                "rank_max": {
                    "type": "integer",
                    "description": "可选，区间上限，单位随指标（名次/前%/等级分，默认 100）",
                },
            },
            required=["exam_name", "metric"],
        ),
        domains=("homeroom",),
        handler=_tool_get_rank_range,
    ),
    WsToolSpec(
        name="get_rank_distribution",
        description=(
            "查询单场考试全班的年级名次分布（总分各口径、每 40 名一档计数）。"
            "班主任专属。"
        ),
        input_schema=_schema_with_year_args(
            {"exam_name": {"type": "string", "description": _EXAM_NAME_DESC}},
            required=["exam_name"],
        ),
        domains=("homeroom",),
        handler=_tool_get_rank_distribution,
    ),
    WsToolSpec(
        name="get_score_bands",
        description=(
            "查询高分段/临界段/薄弱段学生名单（段位阈值口径为年级名次；"
            "subject 传总分口径如 主三门）。当前范围无名次数据时返回不可"
            "计算错误，绝不把名次阈值当分数比较。班主任专属。"
        ),
        input_schema=_schema_with_year_args(
            {
                "exam_name": {"type": "string", "description": _EXAM_NAME_DESC},
                "subject": {
                    "type": "string",
                    "description": "总分口径（total_type，如 主三门）；缺省报可读错误",
                },
                "metric": {
                    "type": "string",
                    "enum": ["total", "score"],
                    "description": "可选，段位口径（默认 total；score 当前不可计算）",
                },
            },
            required=["exam_name"],
        ),
        domains=("homeroom",),
        handler=_tool_get_score_bands,
    ),
    WsToolSpec(
        name="get_homework_warnings",
        description=(
            "查询作业缺交/连续缺交/负面评价/忘带预警名单（按人聚合，"
            "含最近缺交记录）；可用 subject/min_missing/min_streak 过滤，"
            "from/to（ISO 日期）限定区间，缺省为当前学期。"
        ),
        input_schema=_schema_with_year_args(
            {
                "subject": {
                    "type": "string",
                    "description": "可选，按学科过滤（teaching 会话仅接受任教学科）",
                },
                "homework_type": {
                    "type": "string",
                    "description": "可选，按作业种类过滤",
                },
                "min_missing": {"type": "integer", "description": "可选，最少缺交次数（默认 2）"},
                "min_streak": {"type": "integer", "description": "可选，最小连续缺交次数"},
                "from": {"type": "string", "description": "起始日期 YYYY-MM-DD"},
                "to": {"type": "string", "description": "结束日期 YYYY-MM-DD"},
            }
        ),
        domains=("homeroom", "teaching"),
        handler=_tool_get_homework_warnings,
    ),
    WsToolSpec(
        name="get_homework_assignments",
        description=(
            "查询作业批次列表（按布置日期降序，含已交/缺交/请假计数与 "
            "assignment_id）；可用 subject/homework_type/from/to/limit 过滤。"
            "拿到 assignment_id 后可用 get_homework_assignment_detail 查逐人明细。"
        ),
        input_schema=_schema_with_year_args(
            {
                "subject": {
                    "type": "string",
                    "description": "可选，按学科过滤（teaching 会话仅接受任教学科）",
                },
                "homework_type": {
                    "type": "string",
                    "description": "可选，按作业种类/名称过滤（如 练习册）",
                },
                "from": {"type": "string", "description": "起始日期 YYYY-MM-DD"},
                "to": {"type": "string", "description": "结束日期 YYYY-MM-DD"},
                "limit": {"type": "integer", "description": "可选，返回条数（默认 100）"},
            }
        ),
        domains=("homeroom", "teaching"),
        handler=_tool_get_homework_assignments,
    ),
    WsToolSpec(
        name="get_homework_assignment_detail",
        description=(
            "查询单个作业批次的逐人明细（应交名单与每人的收交状态/评价/"
            "出勤异常/忘带标记）；assignment_id 来自 get_homework_assignments。"
        ),
        input_schema=_schema_with_year_args(
            {
                "assignment_id": {
                    "type": "integer",
                    "description": "作业批次 ID（get_homework_assignments 返回）",
                }
            },
            required=["assignment_id"],
        ),
        domains=("homeroom", "teaching"),
        handler=_tool_get_homework_assignment_detail,
    ),
    WsToolSpec(
        name="get_student_notes",
        description=(
            "查询单个学生的成长/谈话档案（教师手动记录：谈话/观察/家访/"
            "家长沟通/奖惩等，按日期降序）；支持学年与学期相对时间参数。"
        ),
        input_schema={
            "type": "object",
            "properties": {
                "person_id": _PERSON_SCHEMA["properties"]["person_id"],
                **_YEAR_ARGS_SCHEMA,
                **_TERM_ARGS_SCHEMA,
            },
            "required": ["person_id"],
        },
        domains=("homeroom", "teaching"),
        handler=_tool_get_student_notes,
    ),
    WsToolSpec(
        name="get_academic_years",
        description=(
            "查询全部学年与学期目录（含起止日期、是否当前、year_offset/"
            "term_offset 相对偏移标注）；学期即学期设置页维护的作业学期，"
            "名称形如「2026学年第一学期」，可按名称直接匹配取起止日期。"
            "用于把「上学年/上学期」等相对时间换算成参数，或取学期起止"
            "日期换算作业区间 from/to。"
        ),
        input_schema={"type": "object", "properties": {}},
        domains=("homeroom", "teaching"),
        handler=_tool_get_academic_years,
    ),
    WsToolSpec(
        name="get_exam_students",
        description=(
            "查询单场考试全班逐人「分科+总分」矩阵（每人各科分数、选科等级"
            "分、年级百分位、学籍与各总分口径名次一行的宽表）；与 "
            "get_scores_table 分工：后者逐人分数行，本工具班主任分科矩阵含"
            "名次与百分位。班主任专属。"
        ),
        input_schema=_schema_with_year_args(
            {
                "exam_name": {"type": "string", "description": _EXAM_NAME_DESC},
                "subject": {
                    "type": "string",
                    "description": "可选，预留按学科收窄（当前矩阵已含全科）",
                },
            },
            required=["exam_name"],
        ),
        domains=("homeroom",),
        handler=_tool_get_exam_students,
    ),
    # ────────────────── P1-B4：诊断摘要（第 25 个工具） ──────────────────
    WsToolSpec(
        name="get_diagnosis_summary",
        description=(
            "查询单生或班级的诊断学情摘要（只读，口径版本 p1-v1；与学生页诊断卡、"
            "班主任首页类型分布卡同一数据源与同一口径）。传 person_id 返回该生"
            "六类特征（当前水平/趋势/稳定性/偏科/作业行为/教师关注）与类型判定"
            "（主类型+次标签+证据，数据不足如实标注、不强行归类）；缺省 person_id "
            "返回班级每生类型汇总与班级级特征，适合回答「班里有哪些学生需要重点"
            "关注」「某某属于什么类型」。"
        ),
        input_schema=_schema_with_year_args(
            {
                "person_id": {
                    "type": "integer",
                    "description": "可选，会话范围内学生身份 ID；缺省=班级汇总",
                }
            }
        ),
        domains=("homeroom", "teaching"),
        handler=_tool_get_diagnosis_summary,
    ),
    # ────────────────── 2026-10-23 AI 覆盖补齐（第 26-28 个工具） ──────────────────
    WsToolSpec(
        name="get_rank_bands",
        description=(
            "查询单场考试的全年级名次段表（读随考试导入的《总分名次段表》，"
            "不从学生名次现算）：各班与全年级在各名次段的人数，可切换总分"
            "口径；与 get_rank_distribution（按本班学生名次现算、每40名一档）"
            "数据来源不同，问「全年级各班名次段人数」用本工具。班主任专属。"
        ),
        input_schema=_schema_with_year_args(
            {
                "exam_name": {"type": "string", "description": _EXAM_NAME_DESC},
                "total_type": {
                    "type": "string",
                    "description": (
                        "可选，总分口径（如 3+3总分/主三门总分）；缺省用该场"
                        "默认口径，返回的 available_total_types 列出可选"
                    ),
                },
            },
            required=["exam_name"],
        ),
        domains=("homeroom",),
        handler=_tool_get_rank_bands,
    ),
    WsToolSpec(
        name="get_teaching_score_bands",
        description=(
            "查询单场考试任教学科的分数段分析（原始分，5/10/20 分一段，"
            "左闭右开）：每个教学班一列 + 当前范围合并列，含本段/累计人数与"
            "比例、有效人数/最高/最低/均分/标准差；仅本人教学班口径，不含"
            "年级或官方列。任课教师专属。"
        ),
        input_schema=_schema_with_year_args(
            {
                "exam_name": {"type": "string", "description": _EXAM_NAME_DESC},
                "band_width": {
                    "type": "integer",
                    "description": "可选，段宽（5/10/20），默认 10",
                },
            },
            required=["exam_name"],
        ),
        domains=("teaching",),
        handler=_tool_get_teaching_score_bands,
    ),
    WsToolSpec(
        name="get_homework_student_subjects",
        description=(
            "查询单个学生逐学科的作业×成绩总览（全科并列）：每科一条按考试"
            "次序的时间线（成绩口径按学科自适应：高一全部学科与高二/三语数英"
            "用年级百分位（换算为 100−前百分比，越大越好），高二/三六选科用"
            "等级分）+ 作业提交率；未选修/无成绩事实的学科自动跳过。提交率"
            "统计区间默认为上一次考试次日至本次考试前（首场考试自本学期开始），"
            "window_mode=fixed 可改回考试日前 window_days 天（14 或 30）。"
            "与 get_homework_correlation（单科完整相关性分析）分工：本工具"
            "一次看全科概览。班主任专属。"
        ),
        input_schema=_schema_with_year_args(
            {
                "person_id": {
                    "type": "integer",
                    "description": "会话范围内学生身份 ID（search_students 获取）",
                },
                "window_mode": {
                    "type": "string",
                    "description": "可选，between_exams（默认，两次考试之间，首场自本学期开始）或 fixed（考试日前固定天数）",
                },
                "window_days": {
                    "type": "integer",
                    "description": "可选，仅 window_mode=fixed 时生效的窗口天数（14 或 30），默认 14",
                },
            },
            required=["person_id"],
        ),
        domains=("homeroom",),
        handler=_tool_get_homework_student_subjects,
    ),
]

_REGISTRY_BY_NAME: Dict[str, WsToolSpec] = {spec.name: spec for spec in TOOL_REGISTRY}

TOOL_NAMES: Tuple[str, ...] = tuple(spec.name for spec in TOOL_REGISTRY)


def tools_for_domain(domain: str) -> List[dict]:
    """按会话域投影出 Anthropic tools 形状（domains 过滤，顺序即注册顺序）。"""
    return [
        {
            "name": spec.name,
            "description": spec.description,
            "input_schema": spec.input_schema,
        }
        for spec in TOOL_REGISTRY
        if domain in spec.domains
    ]


def execute_session_tool(db, snapshot: dict, name: str, args: Optional[dict], teacher_id=None) -> dict:
    """会话内工具执行入口：域投影校验 + 快照重验（Q02：每轮工具调用前
    重放比对，失效抛 ScopeDriftError 由流层中止本轮流）+ 入参作用域校验 +
    DomainError/异常兜底转模型可读错误文本（绝不让栈穿透）。无写操作工具。"""
    spec = _REGISTRY_BY_NAME.get(name)
    domain = snapshot.get("data_domain") or snapshot.get("mode")
    if spec is None or domain not in spec.domains:
        return {
            "error": "tool_not_in_scope",
            "detail": f"工具 {name} 不在当前会话可用范围（会话域：{domain}）",
        }
    # Q02：执行前重验（撤销关联/版本变/配对增删/成员漂移 → 中止，
    # 模型绝不会再拿到旧范围数据；MCP 单次调用路径同样受此保护）
    _assert_snapshot_fresh(db, snapshot, teacher_id)
    try:
        result = spec.handler(db, snapshot, dict(args or {}))
    except DomainError as exc:
        # service 层 404（考试不在本域/学生越界等）→ 契约越界文本
        if exc.code == "resource_out_of_scope":
            return {"error": exc.code, "detail": OBJECT_OUT_OF_SCOPE}
        return {"error": exc.code, "detail": exc.message}
    except Exception as exc:  # 工具层兜底：模型只见错误文本
        return {"error": "tool_failed", "detail": str(exc)}
    return result if isinstance(result, dict) else {"result": result}


def dump_scope_snapshot(snapshot: dict) -> str:
    """快照 → ChatSession.scope_json（统一序列化入口，保证与漂移比对
    字段一致）。"""
    return json.dumps(snapshot, ensure_ascii=False)
