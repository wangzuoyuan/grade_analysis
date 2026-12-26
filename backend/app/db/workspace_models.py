"""合并版工作台模型：双域数据隔离的 P1 新表。

设计依据 ``docs/planning/03-architecture.md``：
- 单库内以 ``data_domain``（'homeroom' | 'teaching'）分区，两工作台默认隔离；
  只有显式 ``homeroom_teaching_link`` 关联的行政班↔教学班才按白名单共享。
- 学年（AcademicYear/Term）与入学届别（Cohort）分离；行政班/教学班成员
  均带有效期，历史不伪造精确起止。
- ``score_fact`` 统一存放按域分区的成绩事实：homeroom 域保留全科/总分，
  teaching 域只存任教学科；缺考存 NULL，绝不写 0。

命名说明（重要偏差）：既有 ``app.db.models`` 已占用表名 ``student_identity``
与 ``student_alias``（班主任版域内身份体系，P1 不动）。同一 MetaData 不允许
重名表，故本模块的新身份表命名为 ``ws_student_identity`` / ``ws_student_alias``，
作为带 ``data_domain`` 的跨域身份层；后续波次做身份合并时再统一收敛。

注意：新表的建表/变更统一走 Alembic（``backend/alembic``），不要依赖
``create_all`` 的隐式副作用；应用 schema 初始化见 ``app/db/schema.py``。
"""

from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    Column,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    event,
    text,
)
from sqlalchemy.orm import validates, relationship

from app.db.models import Base, engine


# ─────────────────────────────────────────────────────────────
# SQLite 外键真实开启：每个连接都要显式 PRAGMA foreign_keys=ON。
#
# R7 之后主注册点在 app.db.models 的 engine 创建处（checkout 监听，
# 应用/测试/迁移所有进程一律生效）；本函数保留供 alembic env 显式调用，
# 重复注册被 event.contains 防护，幂等无害。
# ─────────────────────────────────────────────────────────────

def _enable_sqlite_foreign_keys(dbapi_connection, connection_record, connection_proxy=None):  # noqa: ANN001
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON")
    finally:
        cursor.close()


def enable_sqlite_foreign_keys(target_engine=None) -> None:
    """为 engine（默认共享 engine）注册 PRAGMA foreign_keys=ON，幂等。"""
    target_engine = target_engine or engine
    if not event.contains(target_engine, "checkout", _enable_sqlite_foreign_keys):
        event.listen(target_engine, "checkout", _enable_sqlite_foreign_keys)


# ─────────────────────────────────────────────────────────────
# 学年 / 学期 / 届别
# ─────────────────────────────────────────────────────────────

class AcademicYear(Base):
    """学年，如 '2025-2026'。名称全局唯一，起止日期明确。"""
    __tablename__ = "academic_year"
    id = Column(Integer, primary_key=True)
    name = Column(String(32), nullable=False, unique=True)
    start_date = Column(Date, nullable=False)
    end_date = Column(Date, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class Term(Base):
    """学年内的学期，如 '上学期'。"""
    __tablename__ = "term"
    id = Column(Integer, primary_key=True)
    academic_year_id = Column(Integer, ForeignKey("academic_year.id"), nullable=False)
    name = Column(String(32), nullable=False)
    start_date = Column(Date, nullable=False)
    end_date = Column(Date, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint("academic_year_id", "name", name="uq_term_year_name"),
        Index("idx_term_academic_year", "academic_year_id"),
    )


class Cohort(Base):
    """入学届别（entry_year，如 2025 表示 2025 级）。注意：届别不是年级，
    年级随学年推进变化，不得用届别冒充年级，也不得用学号/姓名/班号单独
    认定跨域同一人。"""
    __tablename__ = "cohort"
    id = Column(Integer, primary_key=True)
    entry_year = Column(Integer, nullable=False, unique=True)
    label = Column(String(64), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


# ─────────────────────────────────────────────────────────────
# 域内身份（ws_ 前缀：与班主任版既有 student_identity/student_alias 区分）
# ─────────────────────────────────────────────────────────────

class WsStudentIdentity(Base):
    """域内“同一个人”的稳定内部 ID。data_domain 声明归属域；跨域同一人
    只能通过 homeroom_teaching_link 下的 linked_student 显式确认，
    同号/同名/同班号都不足以自动关联。display_name 仅为展示字段。"""
    __tablename__ = "ws_student_identity"
    id = Column(Integer, primary_key=True)
    data_domain = Column(String(16), nullable=False)
    display_name = Column(String(64), nullable=True)
    note = Column(Text, nullable=True)
    # 学校明细表的「学籍」代码（1=闵中学籍 3=文绮学籍 4=外省市体育生和复学），
    # 仅展示用，不参与身份解析；存量身份无值显示「—」。
    xueji = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        CheckConstraint(
            "data_domain IN ('homeroom', 'teaching')",
            name="ck_ws_identity_domain",
        ),
    )


class WsStudentAlias(Base):
    """学号等别名在某个数据域、某学年内的登记。学号保留字符串与前导零；
    唯一性不是裸学号全局唯一，而是 (identity, alias, domain, 学年)。

    alias_scope 为非空冗余列：SQLite 唯一约束把 NULL 视为互不相等，
    academic_year_id 为 NULL 的行会绕过含 NULL 的唯一键，因此用
    alias_scope 存 academic_year_id 的字符串或 'none' 参与唯一约束，
    写入时由应用层与 academic_year_id 同步维护。"""
    __tablename__ = "ws_student_alias"
    id = Column(Integer, primary_key=True)
    identity_id = Column(Integer, ForeignKey("ws_student_identity.id"), nullable=False)
    alias_value = Column(Text, nullable=False)
    data_domain = Column(String(16), nullable=False)
    source = Column(String(32), nullable=True)
    school = Column(String(64), nullable=True)
    academic_year_id = Column(Integer, ForeignKey("academic_year.id"), nullable=True)
    alias_scope = Column(String(16), nullable=False, default="none")
    valid_from = Column(Date, nullable=True)
    valid_to = Column(Date, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        CheckConstraint(
            "data_domain IN ('homeroom', 'teaching')",
            name="ck_ws_alias_domain",
        ),
        UniqueConstraint(
            "identity_id", "alias_value", "data_domain", "alias_scope",
            name="uq_ws_alias_identity_value",
        ),
        Index("idx_ws_alias_identity", "identity_id"),
    )


# ─────────────────────────────────────────────────────────────
# 行政班与教学班（成员均带有效期）
# ─────────────────────────────────────────────────────────────

class AdministrativeClass(Base):
    """行政班：某学年某年级某班号（UNIQUE）。年级 grade 是当下年级，
    不是入学届别。"""
    __tablename__ = "administrative_class"
    id = Column(Integer, primary_key=True)
    academic_year_id = Column(Integer, ForeignKey("academic_year.id"), nullable=False)
    grade = Column(Integer, nullable=False)  # 1=高一, 2=高二, 3=高三
    class_num = Column(Integer, nullable=False)
    label = Column(String(64), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint("academic_year_id", "grade", "class_num", name="uq_admin_class"),
        Index("idx_admin_class_year", "academic_year_id"),
    )


class Enrollment(Base):
    """学生在行政班中的在校记录（含座号与状态）。
    status: 'active' 在班 | 'transferred' 转班 | 'graduated' 毕业；
    离班写 valid_to + 状态，绝不物理删除。"""
    __tablename__ = "enrollment"
    id = Column(Integer, primary_key=True)
    admin_class_id = Column(Integer, ForeignKey("administrative_class.id"), nullable=False)
    identity_id = Column(Integer, ForeignKey("ws_student_identity.id"), nullable=False)
    seat_no = Column(Integer, nullable=True)
    status = Column(String(16), nullable=False, default="active")
    valid_from = Column(Date, nullable=False)
    valid_to = Column(Date, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint("admin_class_id", "identity_id", "valid_from", name="uq_enrollment"),
        Index("idx_enrollment_identity", "identity_id"),
    )


class TeachingClass(Base):
    """教学班：某学年某学科某标签（同名不同学年独立）。"""
    __tablename__ = "teaching_class"
    id = Column(Integer, primary_key=True)
    academic_year_id = Column(Integer, ForeignKey("academic_year.id"), nullable=False)
    subject = Column(String(32), nullable=False)
    grade = Column(Integer, nullable=True)  # 明确配置/实际导入确认，不从班名猜测
    label = Column(String(64), nullable=False)
    sort_order = Column(Integer, nullable=False, default=0)
    status = Column(String(16), nullable=False, default="active", server_default="active")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        CheckConstraint("status IN ('active', 'inactive')", name="ck_teaching_class_status"),
        UniqueConstraint("academic_year_id", "subject", "label", name="uq_teaching_class"),
        Index("idx_teaching_class_year", "academic_year_id"),
    )


@event.listens_for(TeachingClass, "before_insert")
def _allocate_teaching_class_id(mapper, connection, target):
    """After a class deletion, reserve new IDs atomically across all ORM creators.

    SQLite otherwise reuses the deleted maximum rowid. Old scope snapshots and
    browser requests must never address a different class with the same ID.
    The counter is installed by the deletion transaction; existing DBs need no DDL.
    """
    if target.id is None:
        row = connection.execute(text(
            "UPDATE homework_setting SET value = MAX(CAST(value AS INTEGER), "
            "COALESCE((SELECT MAX(id) FROM teaching_class), 0)) + 1 "
            "WHERE key = 'teaching_class_id_high_watermark' RETURNING value"
        )).first()
        if row is not None:
            target.id = int(row[0])


class TeachingClassMember(Base):
    """教学班成员及有效期。source 记录名册来源（manual/导入/关联投影），
    默认 manual。"""
    __tablename__ = "teaching_class_member"
    id = Column(Integer, primary_key=True)
    teaching_class_id = Column(Integer, ForeignKey("teaching_class.id"), nullable=False)
    identity_id = Column(Integer, ForeignKey("ws_student_identity.id"), nullable=False)
    valid_from = Column(Date, nullable=False)
    valid_to = Column(Date, nullable=True)
    source = Column(String(32), nullable=False, default="manual")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint(
            "teaching_class_id", "identity_id", "valid_from",
            name="uq_teaching_member",
        ),
        Index("idx_teaching_member_identity", "identity_id"),
    )


# ─────────────────────────────────────────────────────────────
# 行政班 ↔ 教学班 的受控关联（最高优先级边界）
# ─────────────────────────────────────────────────────────────

class HomeroomTeachingLink(Base):
    """行政班与教学班的显式关联。只有本表 active 且在有效期内的关联，
    才允许跨域读取白名单数据（share_categories，逗号分隔，默认
    'roster,current_subject_score'）。同班号/同名/同学号不得自动建关联；
    撤销写 status='cancelled' + cancelled_at，并递增 version（乐观锁），
    不物理删除。"""
    __tablename__ = "homeroom_teaching_link"
    id = Column(Integer, primary_key=True)
    admin_class_id = Column(Integer, ForeignKey("administrative_class.id"), nullable=False)
    teaching_class_id = Column(Integer, ForeignKey("teaching_class.id"), nullable=False)
    academic_year_id = Column(Integer, ForeignKey("academic_year.id"), nullable=False)
    subject = Column(String(32), nullable=False)
    valid_from = Column(Date, nullable=False)
    valid_to = Column(Date, nullable=True)
    share_categories = Column(Text, nullable=False, default="roster,current_subject_score")
    # 显式历史授权日期（契约 §1.2.2）：考试日期早于 share_history_from
    # ?? valid_from 的事实不得跨域共享；NULL 等于 valid_from（默认不开放
    # 生效前历史），显式授权可早于 valid_from。考试日期未知（NULL）的
    # 事实一律不共享。
    share_history_from = Column(Date, nullable=True)
    status = Column(String(16), nullable=False, default="active")
    version = Column(Integer, nullable=False, default=1)
    cancelled_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint(
            "admin_class_id", "teaching_class_id", "academic_year_id", "subject",
            name="uq_htl_class_pair",
        ),
        Index("idx_htl_admin_class", "admin_class_id"),
        Index("idx_htl_teaching_class", "teaching_class_id"),
    )


class LinkedStudent(Base):
    """关联班下“同一个人”的跨域映射：homeroom 侧 person ↔ teaching 侧
    person，必须由本人确认（confirm_basis 记录依据，如
    'manual_confirm:2025-09'）。绝不自动按学号/姓名合并。"""
    __tablename__ = "linked_student"
    id = Column(Integer, primary_key=True)
    link_id = Column(Integer, ForeignKey("homeroom_teaching_link.id"), nullable=False)
    homeroom_identity_id = Column(Integer, ForeignKey("ws_student_identity.id"), nullable=False)
    teaching_identity_id = Column(Integer, ForeignKey("ws_student_identity.id"), nullable=False)
    confirm_basis = Column(String(64), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint(
            "link_id", "homeroom_identity_id", "teaching_identity_id",
            name="uq_linked_student",
        ),
        Index("idx_linked_student_link", "link_id"),
    )


# ─────────────────────────────────────────────────────────────
# 迁移台账 / 来源映射
# ─────────────────────────────────────────────────────────────

class MigrationRun(Base):
    """一次双库迁移演练的台账（run_token 幂等键，stats_json 存计数摘要）。"""
    __tablename__ = "migration_run"
    id = Column(Integer, primary_key=True)
    run_token = Column(String(64), nullable=False)
    kind = Column(String(32), nullable=False)
    started_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    finished_at = Column(DateTime, nullable=True)
    status = Column(String(16), nullable=False)
    stats_json = Column(Text, nullable=True)


class SourceMap(Base):
    """旧库来源行 → 合并库目标行的映射。(source_fingerprint, source_table,
    source_pk) 唯一：同一来源行只能有一条映射记录；“同来源行只能有一个
    有效映射”由应用层切换 active 实现（SQLite 唯一约束表达不了部分唯一）。"""
    __tablename__ = "source_map"
    id = Column(Integer, primary_key=True)
    source_fingerprint = Column(String(128), nullable=False)
    source_table = Column(String(64), nullable=False)
    source_pk = Column(String(64), nullable=False)
    target_table = Column(String(64), nullable=False)
    target_id = Column(Integer, nullable=False)
    active = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint(
            "source_fingerprint", "source_table", "source_pk",
            name="uq_source_map_origin",
        ),
        Index("idx_source_map_target", "target_table", "target_id"),
    )


# ─────────────────────────────────────────────────────────────
# 成绩事实与导入批次
# ─────────────────────────────────────────────────────────────

class WorkspaceExamEvent(Base):
    """Stable cross-workspace event identity; merging never rewrites score values."""
    __tablename__ = "workspace_exam_event"
    id = Column(Integer, primary_key=True)
    academic_year_id = Column(Integer, ForeignKey("academic_year.id"), nullable=False)
    grade = Column(Integer, nullable=True)
    exam_name = Column(String(128), nullable=False)
    merged_into_id = Column(Integer, ForeignKey("workspace_exam_event.id"), nullable=True)
    data_revision = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime, default=datetime.utcnow)


class ScoreFact(Base):
    """按域分区的成绩事实。class_ref_id 为多态引用（不建数据库外键）：
    data_domain='homeroom' 时指 administrative_class.id，
    data_domain='teaching' 时指 teaching_class.id。

    score 可空：缺考存 NULL，读取侧显示“—”，绝不写 0。
    自然唯一键 = (data_domain, academic_year_id, exam_name, identity_id,
    subject 口径, total 口径)。subject/total_type 本身可空，而 SQLite 的
    UNIQUE 对 NULL 互不相等，无法直接进唯一键，故加非空冗余列
    subject_key/total_key（默认 ''，subject/total_type 为空时存 ''）。

    key 列由 ORM 自动同步（@validates 设值即同步 + before_insert/
    before_update flush 时以 subject/total_type 为准强制覆写），业务代码
    只写 subject/total_type 即可；显式设置 key 列不会生效（会被同步覆盖）。
    仅绕过 ORM 的 raw SQL / core 批量插入需要自行维护 key 列。"""
    __tablename__ = "score_fact"
    id = Column(Integer, primary_key=True)
    data_domain = Column(String(16), nullable=False)
    academic_year_id = Column(Integer, ForeignKey("academic_year.id"), nullable=False)
    exam_name = Column(String(128), nullable=False)
    exam_event_id = Column(Integer, ForeignKey("workspace_exam_event.id", name="fk_scorefact_event"), nullable=True)
    exam_date = Column(Date, nullable=True)
    # 原库考试日期可能只有 YYYY-MM。exam_date 仅在原始值为完整日时填写；
    # source_exam_date/precision 保留事实，避免为共享门伪造某一天。
    source_exam_date = Column(String(16), nullable=True)
    exam_date_precision = Column(String(8), nullable=False, default="day", server_default="day")
    class_ref_id = Column(Integer, nullable=True)
    identity_id = Column(Integer, ForeignKey("ws_student_identity.id"), nullable=False)
    subject = Column(String(32), nullable=True)
    total_type = Column(String(32), nullable=True)
    subject_key = Column(String(32), nullable=False, default="")
    total_key = Column(String(32), nullable=False, default="")
    score = Column(Float, nullable=True)
    # P3 §1.3：等级分/赋分（原始分仍在 score；缺考两者皆 NULL）
    grade_score = Column(Float, nullable=True)
    teaching_exam_id = Column(Integer, ForeignKey("teaching_exam_scope.id", name="fk_score_teaching_exam"), nullable=True)
    field_sources = Column(JSON, nullable=True)
    # 旧班主任版重点关注口径：总分行保留学籍/年级名次与年级百分位，
    # 单科行保留年级百分位。缺值保持 NULL，绝不按班内分数伪造年级口径。
    grade_percentile = Column(Float, nullable=True)
    xueji_rank = Column(Integer, nullable=True)
    grade_rank = Column(Integer, nullable=True)
    source = Column(String(32), nullable=False, default="p1_seed")
    data_revision = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        CheckConstraint(
            "data_domain IN ('homeroom', 'teaching')",
            name="ck_score_fact_domain",
        ),
        Index("uq_score_fact_natural_key", "data_domain", "academic_year_id", text("CASE WHEN exam_event_id IS NULL THEN 'name:' || exam_name ELSE 'event:' || exam_event_id END"),
              "identity_id", "subject_key", "total_key", unique=True),
        Index("idx_score_fact_scope", "data_domain", "academic_year_id", "identity_id"),
        Index("idx_score_fact_class_ref", "data_domain", "class_ref_id"),
    )

    @validates("subject", "total_type")
    def _sync_fact_key_on_set(self, key, value):
        """subject/total_type 一经赋值（含构造 kwargs）立即同步对应 key 列。"""
        key_col = "subject_key" if key == "subject" else "total_key"
        setattr(self, key_col, value or "")
        return value


class TeachingExamScope(Base):
    """教学单科考试；只含汇总表也可成立。"""
    __tablename__ = "teaching_exam_scope"
    id = Column(Integer, primary_key=True)
    academic_year_id = Column(Integer, ForeignKey("academic_year.id"), nullable=False)
    grade = Column(Integer, nullable=False)
    subject = Column(String(32), nullable=False)
    exam_name = Column(String(128), nullable=False)
    exam_event_id = Column(Integer, ForeignKey("workspace_exam_event.id", name="fk_teachingexamscope_event"), nullable=True)
    exam_date = Column(Date, nullable=False)
    class_snapshot = Column(JSON, nullable=False, default=list)
    aggregates = Column(JSON, nullable=False, default=list)
    data_revision = Column(Integer, nullable=False, default=1)
    __table_args__ = (
        Index("uq_teaching_exam_scope", "academic_year_id", "grade", "subject", text("CASE WHEN exam_event_id IS NULL THEN 'name:' || exam_name ELSE 'event:' || exam_event_id END"), unique=True),
        CheckConstraint("grade IN (1,2,3)", name="ck_teaching_exam_grade"),
    )


class TeachingComparisonRoster(Base):
    """对比参照；独立于管理班，旧版本保留。"""
    __tablename__ = "teaching_comparison_roster"
    id = Column(Integer, primary_key=True)
    academic_year_id = Column(Integer, ForeignKey("academic_year.id"), nullable=False)
    grade = Column(Integer, nullable=False)
    subject = Column(String(32), nullable=False)
    version = Column(Integer, nullable=False)
    source_exam_date = Column(Date, nullable=False)
    classes = Column(JSON, nullable=False, default=list)
    __table_args__ = (UniqueConstraint("academic_year_id", "grade", "subject", "version", name="uq_teaching_roster_version"),)


class TeachingClassQuality(Base):
    __tablename__ = "teaching_class_quality"
    id = Column(Integer, primary_key=True)
    exam_id = Column(Integer, ForeignKey("teaching_exam_scope.id"), nullable=False)
    class_kind = Column(String(16), nullable=False)
    class_label = Column(String(64, collation="BINARY"), nullable=False)
    metrics = Column(JSON, nullable=False, default=dict)
    source = Column(JSON, nullable=False, default=dict)
    data_revision = Column(Integer, nullable=False, default=1)
    __table_args__ = (
        UniqueConstraint("exam_id", "class_kind", "class_label", name="uq_teaching_quality"),
        CheckConstraint("class_kind IN ('teaching','administrative')", name="ck_teaching_quality_kind"),
    )


class WorkspaceClassAverage(Base):
    """导入的全年级班级均分表。

    这类数据不是某个学生的成绩事实，也不能从当前行政班的 ScoreFact
    反推。按工作台、学年、考试和班号独立保存，供班主任考试详情展示
    各班真实均分及班级排名。JSON 字段保留不同年级各自的学科与总分口径。
    """

    __tablename__ = "workspace_class_average"
    id = Column(Integer, primary_key=True)
    data_domain = Column(String(16), nullable=False)
    academic_year_id = Column(Integer, ForeignKey("academic_year.id"), nullable=False)
    exam_name = Column(String(128), nullable=False)
    exam_event_id = Column(Integer, ForeignKey("workspace_exam_event.id", name="fk_workspaceclassaverage_event"), nullable=True)
    exam_date = Column(Date, nullable=True)
    grade = Column(Integer, nullable=False)
    class_type = Column(String(32), nullable=True)
    class_num = Column(Integer, nullable=False)
    teacher_name = Column(String(64), nullable=True)
    subject_averages = Column(JSON, nullable=False, default=dict)
    total_averages = Column(JSON, nullable=False, default=dict)
    source = Column(String(255), nullable=False, default="import")
    data_revision = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        CheckConstraint(
            "data_domain IN ('homeroom', 'teaching')",
            name="ck_workspace_class_average_domain",
        ),
        Index("uq_workspace_class_average_natural_key", "data_domain", "academic_year_id", text("CASE WHEN exam_event_id IS NULL THEN 'name:' || exam_name ELSE 'event:' || exam_event_id END"),
              "grade", "class_num", unique=True),
        Index(
            "idx_workspace_class_average_scope",
            "data_domain", "academic_year_id", "exam_name", "grade",
        ),
    )


class WorkspaceRankBand(Base):
    """导入的全年级名次段表（如「六门总分名次段表」「三门总分名次段表」）。

    与班级均分表同构的官方导出：每行一个班级，给出该班在各名次段的
    人数。不是学生成绩事实，不能从 ScoreFact 反推；按工作台、学年、
    考试、总分口径（total_type，如 '3+3'/'主三门'）和班号独立保存。
    bands 为有序数组 [{label, lo, hi, count}]，段序与文件列序一致。
    """

    __tablename__ = "workspace_rank_band"
    id = Column(Integer, primary_key=True)
    data_domain = Column(String(16), nullable=False)
    academic_year_id = Column(Integer, ForeignKey("academic_year.id"), nullable=False)
    exam_name = Column(String(128), nullable=False)
    exam_event_id = Column(Integer, ForeignKey("workspace_exam_event.id", name="fk_workspacerankband_event"), nullable=True)
    exam_date = Column(Date, nullable=True)
    grade = Column(Integer, nullable=False)
    total_type = Column(String(32), nullable=False)
    class_num = Column(Integer, nullable=False)
    teacher_name = Column(String(64), nullable=True)
    bands = Column(JSON, nullable=False, default=list)
    source = Column(String(255), nullable=False, default="import")
    data_revision = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        CheckConstraint(
            "data_domain IN ('homeroom', 'teaching')",
            name="ck_workspace_rank_band_domain",
        ),
        Index("uq_workspace_rank_band_natural_key", "data_domain", "academic_year_id", text("CASE WHEN exam_event_id IS NULL THEN 'name:' || exam_name ELSE 'event:' || exam_event_id END"),
              "grade", "total_type", "class_num", unique=True),
        Index(
            "idx_workspace_rank_band_scope",
            "data_domain", "academic_year_id", "exam_name", "grade",
        ),
    )


class SourceArchiveRecord(Base):
    """未安全业务化的来源行只读归档。

    归档也是迁移去向，不能以 verify 的 not_migrated 标签替代；业务读路径
    不读取本表。payload_json 保留原行，供后续人工转换/审计使用。
    """
    __tablename__ = "source_archive_record"
    id = Column(Integer, primary_key=True)
    source_fingerprint = Column(String(128), nullable=False)
    source_table = Column(String(64), nullable=False)
    source_pk = Column(String(64), nullable=False)
    data_domain = Column(String(16), nullable=False)
    archive_reason = Column(String(128), nullable=False)
    payload_json = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        CheckConstraint("data_domain IN ('homeroom', 'teaching')", name="ck_archive_domain"),
        UniqueConstraint("source_fingerprint", "source_table", "source_pk", name="uq_archive_origin"),
        Index("idx_archive_origin", "source_fingerprint", "source_table"),
    )


class SourceProjectionMap(Base):
    """一条来源记录可投影到多个目标对象的可审计映射。"""
    __tablename__ = "source_projection_map"
    id = Column(Integer, primary_key=True)
    data_domain = Column(String(16), nullable=False)
    source_fingerprint = Column(String(128), nullable=False)
    source_table = Column(String(64), nullable=False)
    source_pk = Column(String(128), nullable=False)
    target_table = Column(String(64), nullable=False)
    target_id = Column(Integer, nullable=False)
    projection_kind = Column(String(32), nullable=False)
    status = Column(String(16), nullable=False, default="projected")
    reason = Column(String(128), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    __table_args__ = (UniqueConstraint("data_domain", "source_fingerprint", "source_table", "source_pk", "target_table", "target_id", "projection_kind", name="uq_projection_origin_target"),)

@event.listens_for(ScoreFact, "before_insert")
@event.listens_for(ScoreFact, "before_update")
def _sync_score_fact_keys_on_flush(mapper, connection, target):  # noqa: ANN001
    """flush 兜底：无论对象如何构造/修改，落库前以 subject/total_type 为准
    强制覆写 key 列（显式设置的 key 值不生效）。"""
    target.subject_key = target.subject or ""
    target.total_key = target.total_type or ""




class PendingImportRow(Base):
    """迁移待核实区（P7 契约 v2 §4.1 Q04）：被隔离来源行的持久暂存。

    隔离必须有真实门：撞号同名、占位/临时学号（_anon:/TMP）、未知学年、
    教师任教学科未配置等**不能安全转换**的来源行绝不写入
    Enrollment/ScoreFact/HomeworkSubmission 等业务表，而是原行完整
    （raw_json）落本表等待人工确认；业务读路径天然查不到这些行。
    确认导入后由迁移管线补写业务表并删除本表登记（幂等）。
    (source_fingerprint, source_table, source_pk) 定位唯一来源行，
    与 SourceMap 的映射键同构，但本表行没有也不该有业务行映射。"""

    __tablename__ = "pending_import_row"
    id = Column(Integer, primary_key=True)
    source_fingerprint = Column(String(128), nullable=False)
    source_table = Column(String(64), nullable=False)
    source_pk = Column(String(64), nullable=False)
    data_domain = Column(String(16), nullable=False)
    reason = Column(String(128), nullable=False)
    raw_json = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        CheckConstraint(
            "data_domain IN ('homeroom', 'teaching')",
            name="ck_pending_import_domain",
        ),
        Index("idx_pending_import_origin", "source_fingerprint", "source_table", "source_pk"),
    )


class ImportBatch(Base):
    """两阶段导入的预览批次：token 幂等键，scope_json 记录解析出的
    作用域快照，content_digest 防内容漂移；确认时校验状态与有效期。"""
    __tablename__ = "import_batch"
    id = Column(Integer, primary_key=True)
    token = Column(String(64), nullable=False, unique=True)
    data_domain = Column(String(16), nullable=False)
    scope_json = Column(Text, nullable=True)
    content_digest = Column(String(128), nullable=True)
    status = Column(String(16), nullable=False, default="pending")
    created_at = Column(DateTime, default=datetime.utcnow)
    expires_at = Column(DateTime, nullable=True)

    __table_args__ = (
        CheckConstraint(
            "data_domain IN ('homeroom', 'teaching')",
            name="ck_import_batch_domain",
        ),
    )


# ─────────────────────────────────────────────────────────────
# 作业批次与逐人状态（契约 §2.1，R10 冻结最小契约；完整录入/预警属 P5）
# ─────────────────────────────────────────────────────────────

class HomeworkAssignment(Base):
    """作业布置批次（契约 §2.1，R10 冻结最小契约；完整录入/预警规则属 P5）。

    #14（2026-12-24）起作业按**内容**录入：content 为新内容字段（长文本，
    可空——班主任侧常只登记收交不写内容）；homework_type（作业种类）废弃
    为兼容列，仅历史批次保留旧分类值、且只在缺 content 时作历史说明，
    新批次恒 NULL。同日同科多份作业靠批次 ID（batch_token 幂等键）区别，
    不再依赖种类。expected_members_json 为应交成员快照（提交率分母以此
    为准，不取当天班级人数）。source 记录批次来源（teacher=教师录入；
    E2 订正布置等后续来源经 preview 请求 source 字段扩展）。"""
    __tablename__ = "homework_assignment"
    id = Column(Integer, primary_key=True)
    data_domain = Column(String(16), nullable=False)
    # class_ref_id 多态引用（不建数据库外键，同 ScoreFact 语义）：
    # data_domain='homeroom' 时指 administrative_class.id，
    # data_domain='teaching' 时指 teaching_class.id。
    class_ref_id = Column(Integer, nullable=False)
    academic_year_id = Column(Integer, ForeignKey("academic_year.id"), nullable=False)
    subject = Column(String(32), nullable=False)
    # 旧种类列：NOT NULL 约束已解除（迁移 0027），停止新写入，仅历史值兼容读取
    homework_type = Column(String(32), nullable=True)
    # 作业内容（长文本，可空）；展示与筛选口径见 api/homework.py 的 _effective_content
    content = Column(Text, nullable=True)
    assigned_date = Column(Date, nullable=False)
    due_date = Column(Date, nullable=True)
    batch_token = Column(String(64), nullable=False, unique=True)
    expected_members_json = Column(Text, nullable=False)
    revision = Column(Integer, nullable=False, default=1)
    status = Column(String(16), nullable=False, default="active")
    # 批次来源（#14 为 E2 保留）：teacher=教师工作台录入；后续来源（如
    # E2 订正布置）经 preview 请求 source 字段持久化，UI 不采集。
    # server_default 保证裸 SQL 写入方（迁移/备份恢复脚本）不受影响（同 0010 惯例）
    source = Column(String(32), nullable=False, default="teacher", server_default="teacher")
    # ── E2 / #25 来源试卷与订正快照元数据（E3 / #26 共享 source_paper_version_id，不建表级 FK） ──
    source_paper_version_id = Column(Integer, nullable=True)
    source_exam_event_id = Column(
        Integer, ForeignKey("workspace_exam_event.id", ondelete="SET NULL"), nullable=True
    )
    source_exam_name = Column(String(128), nullable=True)
    source_exam_date = Column(Date, nullable=True)
    # personal_loss | selected_units | full_paper | manual | None
    correction_mode = Column(String(24), nullable=True)
    source_paper_revision = Column(Integer, nullable=True)
    source_paper_version_no = Column(Integer, nullable=True)
    source_paper_variant = Column(String(64), nullable=True)
    source_data_fingerprint = Column(String(64), nullable=True)
    source_unit_ids_json = Column(Text, nullable=True)
    source_include_zero_loss = Column(
        Integer, nullable=False, default=0, server_default="0"
    )
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        CheckConstraint(
            "data_domain IN ('homeroom', 'teaching')",
            name="ck_homework_assignment_domain",
        ),
        CheckConstraint(
            "status IN ('active', 'revoked')",
            name="ck_homework_assignment_status",
        ),
        Index("idx_homework_assignment_scope", "data_domain", "class_ref_id"),
        Index("idx_homework_assignment_source_paper", "source_paper_version_id"),
        Index("idx_homework_assignment_source_exam", "source_exam_event_id"),
    )


class HomeworkSubmission(Base):
    """逐人作业例外（契约 §2.1）：同人同批次唯一；无缺交/请假记录默认
    已交；evaluation 另列，不得从评价内容推断缺交。"""
    __tablename__ = "homework_submission"
    id = Column(Integer, primary_key=True)
    assignment_id = Column(Integer, ForeignKey("homework_assignment.id"), nullable=False)
    person_id = Column(Integer, ForeignKey("ws_student_identity.id"), nullable=False)
    submission_status = Column(String(16), nullable=False)
    evaluation = Column(Text, nullable=True)
    submitted_at = Column(DateTime, nullable=True)
    revision = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        CheckConstraint(
            "submission_status IN ('submitted', 'missing', 'excused', 'unknown')",
            name="ck_homework_submission_status",
        ),
        UniqueConstraint("assignment_id", "person_id", name="uq_homework_submission"),
        Index("idx_homework_submission_assignment", "assignment_id"),
    )


class WsHomeworkCorrectionItem(Base):
    """订正批次的逐人逐题快照（E2 / #25，迁移 0032）。

    设计要点：
    - 冻结布置时的题目、得分、满分、失分、作答、参考答案、考点与来源试卷修订号；
    - 作业收交状态（homework_submission.submission_status）与逐题改对状态
      （correction_status: pending / corrected / still_wrong）严格分离，互不静默修改；
    - 任何订正操作绝不回写原考试成绩（ws_paper_item_score / score_fact）；
    - 重新核分经教师确认同步后，移出的题目保留 is_active=0 与 removed_at_revision。"""
    __tablename__ = "ws_homework_correction_item"
    id = Column(Integer, primary_key=True)
    assignment_id = Column(
        Integer, ForeignKey("homework_assignment.id", ondelete="CASCADE"), nullable=False
    )
    person_id = Column(Integer, ForeignKey("ws_student_identity.id"), nullable=False)
    unit_id = Column(String(128), nullable=False)
    unit_kind = Column(String(24), nullable=False, default="item")
    item_id = Column(String(64), nullable=True)
    group_key = Column(String(64), nullable=True)
    label = Column(String(128), nullable=False)
    question_no = Column(String(32), nullable=True)
    sub_no = Column(String(32), nullable=True)
    paper_path = Column(String(128), nullable=True)
    page_label = Column(String(64), nullable=True)
    question_type = Column(String(32), nullable=True)
    scoring_mode = Column(String(24), nullable=True)
    member_labels_json = Column(JSON, nullable=True)
    score_snapshot = Column(Float, nullable=True)
    max_points_snapshot = Column(Float, nullable=True)
    loss_snapshot = Column(Float, nullable=True)
    category_snapshot = Column(String(24), nullable=True)
    status_snapshot = Column(String(32), nullable=True)
    status_label_snapshot = Column(String(32), nullable=True)
    raw_answer_snapshot = Column(Text, nullable=True)
    reference_answer_snapshot = Column(Text, nullable=True)
    primary_kp_snapshot = Column(String(128), nullable=True)
    secondary_kps_json = Column(JSON, nullable=True)
    max_points_source_snapshot = Column(String(32), nullable=True)
    max_points_evidence_snapshot = Column(Text, nullable=True)
    source_paper_revision = Column(Integer, nullable=False, default=1)
    display_order = Column(Integer, nullable=False, default=0, server_default="0")
    is_active = Column(Integer, nullable=False, default=1, server_default="1")
    removed_at_revision = Column(Integer, nullable=True)
    correction_status = Column(
        String(24), nullable=False, default="pending", server_default="pending"
    )
    correction_note = Column(Text, nullable=True)
    corrected_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        CheckConstraint("is_active IN (0, 1)", name="ck_hw_corr_item_active"),
        CheckConstraint(
            "correction_status IN ('pending', 'corrected', 'still_wrong')",
            name="ck_hw_corr_item_status",
        ),
        UniqueConstraint(
            "assignment_id", "person_id", "unit_id", name="uq_hw_correction_item"
        ),
        Index(
            "idx_hw_corr_item_assign_person",
            "assignment_id",
            "person_id",
            "is_active",
        ),
    )


class WsHomeworkCorrectionRevision(Base):
    """订正批次快照修订历史（E2 / #25，迁移 0032）。

    记录创建（action='created'）与重新核分教师确认同步（action='synced_regrade'）
    时的完整逐人题单、应交名单、来源修订号/指纹以及原始布置范围（scope_mode /
    scope_identity_ids），保证历史可回溯且同步不扩大/丢失原始范围。"""
    __tablename__ = "ws_homework_correction_revision"
    id = Column(Integer, primary_key=True)
    assignment_id = Column(
        Integer, ForeignKey("homework_assignment.id", ondelete="CASCADE"), nullable=False
    )
    snapshot_version = Column(Integer, nullable=False)
    action = Column(String(24), nullable=False)
    source_paper_version_id = Column(Integer, nullable=True)
    source_paper_revision = Column(Integer, nullable=False)
    source_data_fingerprint = Column(String(64), nullable=True)
    expected_members_json = Column(Text, nullable=False)
    diff_summary_json = Column(JSON, nullable=True)
    snapshot_payload_json = Column(JSON, nullable=False)
    actor_teacher_id = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint(
            "assignment_id", "snapshot_version", name="uq_hw_correction_rev"
        ),
        Index("idx_hw_corr_rev_assign", "assignment_id"),
    )


# ─────────────────────────────────────────────────────────────
# 档案 / 学期（P4/P5 契约表，集成者随 P3 批次预建，迁移 0005）
# ─────────────────────────────────────────────────────────────

class WsStudentNote(Base):
    """工作台域内学生档案（P4 契约 §4，N01 隔离红线）。

    homeroom 域档案（谈话/家访/家长沟通/奖惩等私密内容）绝不进入 teaching
    工作台；反向亦然。关联班**不共享档案**（ADR-005 白名单无 notes）。
    person_id 即 ws 域身份，无学号聚合问题。"""
    __tablename__ = "ws_student_note"
    id = Column(Integer, primary_key=True)
    data_domain = Column(String(16), nullable=False)
    person_id = Column(Integer, ForeignKey("ws_student_identity.id"), nullable=False)
    date = Column(Date, nullable=False)
    category = Column(String(16), nullable=False)  # 谈话/观察/家访/家长沟通/奖惩/其他
    content = Column(Text, nullable=False)
    follow_up = Column(Text, nullable=True)
    follow_up_done = Column(Integer, nullable=False, default=0)
    # ── P2-C4 轻量干预扩展（契约 docs/diagnosis-roadmap/p2-contracts.md §5.1）──
    # 既有 follow_up/follow_up_done 之上新增可选列；全可空 → 旧数据完全兼容
    # （status 为 NULL 的行 = 旧档案/非干预记录，行为与语义一律不变）。
    # status='open' 的行即「未关闭干预」；done/dismissed 为关闭态（与
    # follow_up_done 同步，见 app/api/students_mgmt.py 的收口规则）。
    # 取值合法性（open/done/dismissed）由 API 层校验——迁移走 ALTER ADD
    # COLUMN（不重建表、不动 ck_ws_note_domain），故此处不设 CHECK 约束，
    # 保持 create_all 新库与迁移旧库 schema 一致。
    problem = Column(Text, nullable=True)             # 问题
    subject_scope = Column(String(32), nullable=True)  # 任教学科（空=不区分学科）
    measures = Column(Text, nullable=True)            # 措施
    target_metric = Column(String(64), nullable=True)  # 目标指标，如 total:主三门 / subject:数学
    baseline_value = Column(JSON, nullable=True)      # 基线值+口径 {"value","unit","exam_name",...}
    start_date = Column(Date, nullable=True)          # 干预开始日（复查对照锚点）
    review_date = Column(Date, nullable=True)         # 计划复查日
    status = Column(String(16), nullable=True)        # open/done/dismissed；NULL=非干预
    targets = relationship("WsInterventionTarget", cascade="all, delete-orphan", order_by="WsInterventionTarget.id")
    source = Column(String(32), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    # Q06 回退增量依赖 updated_at 越界发现"已存在行的修改"；档案 PATCH
    # 走 ORM 属性赋值，onupdate 自动触碰（缺此列时修改会静默漏出增量清单）
    updated_at = Column(
        DateTime, nullable=True, default=datetime.utcnow, onupdate=datetime.utcnow
    )

    __table_args__ = (
        CheckConstraint(
            "data_domain IN ('homeroom', 'teaching')",
            name="ck_ws_note_domain",
        ),
        Index("idx_ws_note_person", "data_domain", "person_id"),
        Index("idx_ws_note_date", "date"),
        Index("idx_ws_note_status", "status"),
    )


class WsHomeworkSemester(Base):
    """作业学期（P5 契约 §5）：auto=按日期自动推算，manual=手工日期；
    重复编辑/重叠返回 4xx（H06），不 500。"""
    __tablename__ = "ws_homework_semester"
    id = Column(Integer, primary_key=True)
    academic_year_id = Column(Integer, ForeignKey("academic_year.id"), nullable=False)
    name = Column(String(32), nullable=False)
    start_date = Column(Date, nullable=False)
    end_date = Column(Date, nullable=False)
    is_current = Column(Integer, nullable=False, default=0)
    mode = Column(String(8), nullable=False, default="auto")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        CheckConstraint("mode IN ('auto', 'manual')", name="ck_ws_semester_mode"),
        UniqueConstraint("academic_year_id", "name", name="uq_ws_semester_year_name"),
        Index("idx_ws_semester_year", "academic_year_id"),
    )


class HomeworkStatsExclusion(Base):
    """作业统计排除（ADR-023）：行存在即该生在本班被排除作业统计——
    缺交不计入看板、排行与预警；相关性与个人明细/批次明细保留（沿用
    老教学版 ClassRoster.excluded 语义，记录永不删除，只影响聚合展示）。
    class_ref_id 按 data_domain 解释：homeroom=administrative_class.id，
    teaching=teaching_class.id；排除仅作用于该班自身，不跨班传播。"""
    __tablename__ = "homework_stats_exclusion"
    id = Column(Integer, primary_key=True)
    data_domain = Column(String(16), nullable=False)
    class_ref_id = Column(Integer, nullable=False)
    identity_id = Column(Integer, ForeignKey("ws_student_identity.id"), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        CheckConstraint(
            "data_domain IN ('homeroom', 'teaching')",
            name="ck_hw_stats_exclusion_domain",
        ),
        UniqueConstraint(
            "data_domain", "class_ref_id", "identity_id",
            name="uq_hw_stats_exclusion",
        ),
        Index("idx_hw_stats_exclusion_class", "data_domain", "class_ref_id"),
    )


# ─────────────────────────────────────────────────────────────
# AI 会话（P6 契约 p6-ai-mcp.md，集成者随二轮返工批次预建，迁移 0006）
# ─────────────────────────────────────────────────────────────

class ChatSession(Base):
    """AI/MCP 会话的不可变作用域快照（P6 契约 §1，A02 红线）。

    创建时服务端解析 scope 并冻结为 scope_json（mode/data_domain/
    academic_year_id/class_ids/subject/link_id/link_version/
    member_person_ids/as_of）；每次请求重新解析比对，漂移（link 撤销/
    版本变/成员变）→ 409，绝不信任客户端成员列表。"""
    __tablename__ = "chat_session"
    id = Column(Integer, primary_key=True)
    type = Column(String(8), nullable=False, default="chat")  # chat | mcp
    scope_json = Column(Text, nullable=False)
    status = Column(String(8), nullable=False, default="open")
    created_at = Column(DateTime, default=datetime.utcnow)
    closed_at = Column(DateTime, nullable=True)

    __table_args__ = (
        CheckConstraint("type IN ('chat', 'mcp')", name="ck_chat_session_type"),
        CheckConstraint("status IN ('open', 'closed')", name="ck_chat_session_status"),
    )


class ChatMessage(Base):
    """P6 服务端会话历史（契约 p6-ai-mcp §0.1 Q03，迁移 0007）。

    会话内多轮对话与工具事件的持久化：messages 端点组装"历史（截断）+ 本次输入"；
    范围漂移后历史禁止复用（409），但保留只读。"""
    __tablename__ = "chat_message"
    id = Column(Integer, primary_key=True)
    session_id = Column(Integer, ForeignKey("chat_session.id"), nullable=False)
    role = Column(String(16), nullable=False)  # user | assistant
    content = Column(Text, nullable=False)
    tool_events_json = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        Index("idx_chat_message_session", "session_id"),
    )


# 契约面向别名：P1 契约（docs/contracts/p1-api.md §2）以 StudentIdentity /
# StudentAlias 指称域内身份/别名；实现因既有 H 表占用同名表名而加 ws_ 前缀
# （ws_student_identity / ws_student_alias）。保留契约名作为模块级别名，
# 供 API 层与测试按契约引用，不改任何表结构。
StudentIdentity = WsStudentIdentity
StudentAlias = WsStudentAlias


class WsInterventionTarget(Base):
    """Each metric retains its own baseline, follow-up state, and classroom/result evidence."""
    __tablename__ = "ws_intervention_target"
    id = Column(Integer, primary_key=True)
    note_id = Column(Integer, ForeignKey("ws_student_note.id", ondelete="CASCADE"), nullable=False)
    metric = Column(String(64), nullable=False)
    baseline_value = Column(JSON, nullable=True)
    status = Column(String(16), nullable=False, default="open")
    closed_at = Column(DateTime, nullable=True)
    # B3 (#10): per-target result & classroom evidence (independent of closing status)
    result_note = Column(Text, nullable=True)
    classroom_evidence = Column(Text, nullable=True)
    evidence_date = Column(Date, nullable=True)
    outcome_status = Column(String(24), nullable=True)
    __table_args__ = (
        UniqueConstraint("note_id", "metric", name="uq_intervention_target_metric"),
        CheckConstraint("status IN ('open','done','dismissed')", name="ck_intervention_target_status"),
    )


class WsAttentionQueueAction(Base):
    """Unified attention queue teacher actions (B3 #10): manual_add, defer, verify, praise.

    Strictly isolated by data_domain + academic_year_id (+ subject_scope in teaching).
    """
    __tablename__ = "ws_attention_queue_action"
    id = Column(Integer, primary_key=True)
    data_domain = Column(String(16), nullable=False)
    academic_year_id = Column(Integer, ForeignKey("academic_year.id"), nullable=False)
    subject_scope = Column(String(32), nullable=True)
    person_id = Column(Integer, ForeignKey("ws_student_identity.id"), nullable=False)
    action_type = Column(String(24), nullable=False)  # manual_add | defer | verify | praise
    reason = Column(Text, nullable=True)
    defer_until = Column(Date, nullable=True)
    evidence_key = Column(String(128), nullable=True)
    # B6 (#13)：手动补选时刻系统是否也在提醒该生（0=未提醒，1=原已提醒，
    # NULL=0025 之前的旧补选未记录）。漏报抽查据此区分「补选且系统漏报」
    # 与「补选但系统本已提醒」，补选总数绝不直接当漏报率。
    already_warned = Column(Integer, nullable=True)
    active = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        CheckConstraint(
            "data_domain IN ('homeroom', 'teaching')",
            name="ck_attention_queue_action_domain",
        ),
        CheckConstraint(
            "action_type IN ('manual_add', 'defer', 'verify', 'praise')",
            name="ck_attention_queue_action_type",
        ),
        Index(
            "idx_attention_queue_action_scope",
            "data_domain",
            "academic_year_id",
            "person_id",
        ),
    )
class WsGoalLine(Base):
    """可选目标线（B4 / #11）：跨线迁移的判定基准，追加式版本行。

    版本模型：每次创建/修改/停用都追加一行（lineage_key 相同、version_no
    递增，旧行一律不改写），「当前生效」= 同 lineage 中 version_no 最大的
    一行；enabled=0 的行表示该目标线已停用。历史复查（转跟进快照）靠
    lineage_key + version_no 回溯原版本。

    版本行不可变是有意为之：业务分段（长期名次分段/AnalysisConfig）与本表
    完全独立——分段不自动升级成目标线，目标线也不写回通用阈值存储
    （#11「不建立第二套通用阈值存储」）。

    metric 为比较单位（app.analysis.comparable.UNIT_META 的键）：
    grade_score（等级分，越大越好）/ percent_rank（年级前%，越小越好）/
    raw_score（原始分，越大越好）。direction 冗余存档（随版本快照输出），
    读取侧仍以 UNIT_META 的 smaller_is_better 为准，两者不一致以
    UNIT_META 为准并在输出中标注。

    band_width 为临界带宽度（同单位、不含线本身）：higher_better 的临界带
    = [line - band, line)，lower_better = (line, line + band]；0 = 无临界带。
    等于线一律算达标（边界规则固定，随输出说明）。
    """

    __tablename__ = "ws_goal_line"
    id = Column(Integer, primary_key=True)
    lineage_key = Column(String(64), nullable=False)
    version_no = Column(Integer, nullable=False, default=1)
    data_domain = Column(String(16), nullable=False)
    academic_year_id = Column(Integer, ForeignKey("academic_year.id"), nullable=True)
    subject = Column(String(32), nullable=True)
    metric = Column(String(16), nullable=False)
    line_value = Column(Float, nullable=False)
    band_width = Column(Float, nullable=False, default=0)
    direction = Column(String(16), nullable=False)
    source = Column(String(16), nullable=False, default="teacher")
    source_note = Column(String(200), nullable=True)
    grade = Column(Integer, nullable=True)
    class_ids = Column(JSON, nullable=True)
    valid_from = Column(Date, nullable=True)
    valid_to = Column(Date, nullable=True)
    enabled = Column(Integer, nullable=False, default=1)
    created_by = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        CheckConstraint(
            "data_domain IN ('homeroom', 'teaching')",
            name="ck_goal_line_domain",
        ),
        CheckConstraint(
            "metric IN ('grade_score', 'percent_rank', 'raw_score')",
            name="ck_goal_line_metric",
        ),
        CheckConstraint(
            "direction IN ('higher_better', 'lower_better')",
            name="ck_goal_line_direction",
        ),
        CheckConstraint("source IN ('school', 'teacher')", name="ck_goal_line_source"),
        CheckConstraint("enabled IN (0, 1)", name="ck_goal_line_enabled"),
        UniqueConstraint("lineage_key", "version_no", name="uq_goal_line_version"),
        Index("idx_goal_line_scope", "data_domain", "academic_year_id", "subject", "metric"),
    )


class WsAlertFeedback(Base):
    """预警有效性教师反馈（B6 / #13）：对单条系统提醒实例的轻量评价。

    提醒实例稳定键 ``alert_key`` 由规则版本 + 作用域 + 学生 + 触发事实哈希
    组成（见 app.diagnosis.feedback.alert_key_of）：同一考试重算产生相同
    key（不重复计数）；规则版本变更产生新 key（旧版本反馈按追加行原样保留）；
    同人多条规则各自成键（可分别反馈）。

    版本模型沿用 ws_goal_line 的追加式版本行：修改反馈 = 旧行 active 置 0 +
    追加 version_no+1 的新行（修改可追溯，旧行一律不改写 feedback 值）。
    feedback='retracted' 表示教师撤回了原反馈（仍是独立版本行）。

    处置进度与暂缓（defer/verify/跟进建档）不存本表——由
    ws_attention_queue_action 与 ws_student_note 另存，反馈与处置是两个
    独立维度，统计时分别核对，绝不互相推导。

    subject_key 为非空冗余列（subject_scope 为空存 ''）：SQLite 的 UNIQUE
    对 NULL 互不相等，无法表达「班主任域同键唯一」（先例：ScoreFact 的
    subject_key/total_key）。
    """

    __tablename__ = "ws_alert_feedback"
    id = Column(Integer, primary_key=True)
    data_domain = Column(String(16), nullable=False)
    academic_year_id = Column(Integer, ForeignKey("academic_year.id"), nullable=False)
    subject_scope = Column(String(32), nullable=True)
    subject_key = Column(String(32), nullable=False, default="")
    person_id = Column(Integer, ForeignKey("ws_student_identity.id"), nullable=False)
    alert_key = Column(String(64), nullable=False)
    # score_decline | homework_risk | teaching_learning | follow_up
    alert_kind = Column(String(32), nullable=False)
    fact_code = Column(String(64), nullable=True)
    record_id = Column(Integer, nullable=True)  # follow_up 提醒的 ws_student_note.id
    exam_key = Column(String(128), nullable=True)  # 触发考试（作业/复查类可空）
    exam_name = Column(String(128), nullable=True)  # 可读考试名（lead_time 取数用）
    rules_version = Column(String(32), nullable=False)
    feedback = Column(String(24), nullable=False)
    comment = Column(Text, nullable=True)
    evidence_snapshot = Column(JSON, nullable=True)  # 反馈时刻的触发事实快照（追溯）
    version_no = Column(Integer, nullable=False, default=1)
    active = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        CheckConstraint(
            "data_domain IN ('homeroom', 'teaching')",
            name="ck_alert_feedback_domain",
        ),
        CheckConstraint(
            "feedback IN ('helpful', 'duplicate', 'false_positive', 'bad_data', 'retracted')",
            name="ck_alert_feedback_value",
        ),
        CheckConstraint("active IN (0, 1)", name="ck_alert_feedback_active"),
        UniqueConstraint(
            "data_domain",
            "academic_year_id",
            "subject_key",
            "person_id",
            "alert_key",
            "version_no",
            name="uq_alert_feedback_version",
        ),
        Index(
            "idx_alert_feedback_scope",
            "data_domain",
            "academic_year_id",
            "subject_key",
            "active",
        ),
    )


class WsMissedAlertSample(Base):
    """未提醒抽查样本（B6 / #13）：从当前未被系统提醒覆盖的学生中按稳定
    种子抽样，教师逐一核查「属漏报 / 提醒合理缺失」。

    抽查与补选是两条独立证据线：漏报率只按本表已核查样本计（样本量小只
    展示事实并注明），绝不把补选总数当漏报率；未核查样本一律 pending，
    不并入任何占比。同一批次（batch_id）内同人唯一；重复生成同窗口批次
    返回既有样本，不重复抽样。
    """

    __tablename__ = "ws_missed_alert_sample"
    id = Column(Integer, primary_key=True)
    data_domain = Column(String(16), nullable=False)
    academic_year_id = Column(Integer, ForeignKey("academic_year.id"), nullable=False)
    subject_scope = Column(String(32), nullable=True)
    subject_key = Column(String(32), nullable=False, default="")
    person_id = Column(Integer, ForeignKey("ws_student_identity.id"), nullable=False)
    batch_id = Column(String(64), nullable=False)
    window_start = Column(Date, nullable=True)
    window_end = Column(Date, nullable=True)
    sampled_at = Column(DateTime, default=datetime.utcnow)
    # pending（未核查）| not_missing（提醒合理缺失）| missed（系统漏报）| skipped（跳过）
    check_status = Column(String(24), nullable=False, default="pending")
    comment = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        CheckConstraint(
            "data_domain IN ('homeroom', 'teaching')",
            name="ck_missed_alert_sample_domain",
        ),
        CheckConstraint(
            "check_status IN ('pending', 'not_missing', 'missed', 'skipped')",
            name="ck_missed_alert_sample_status",
        ),
        UniqueConstraint(
            "data_domain",
            "academic_year_id",
            "subject_key",
            "person_id",
            "batch_id",
            name="uq_missed_alert_sample_batch",
        ),
        Index(
            "idx_missed_alert_sample_scope",
            "data_domain",
            "academic_year_id",
            "subject_key",
            "batch_id",
        ),
    )


class WsAiModelConnection(Base):
    """AI 模型连接（C3 / #16，迁移 0026）：多模型连接与用途分配的主表。

    - 沿用既有 OpenAI / Anthropic 两协议；一个连接 = 一组（协议、地址、
      密钥、模型名）。api_key 仅后端保存：API 响应一律掩码，绝不回显。
    - enabled=0 表示停用（可随时恢复为 1）；停用连接不参与用途解析。
    - abilities_json 记录三项能力的实测结果（文字/图像/结构化，含配置
      指纹 _fp），未经 test 端点验证的能力一律 untested——未验证图像
      能力时不承诺处理试卷。
    - 删除前须经用途引用检查（ws_ai_purpose_binding），被引用不可删。
    """

    __tablename__ = "ws_ai_model_connection"
    id = Column(Integer, primary_key=True)
    name = Column(String(64), nullable=False)
    provider = Column(String(16), nullable=False)  # 'anthropic' | 'openai'
    base_url = Column(String(255), nullable=False, default="")
    api_key = Column(String(512), nullable=False, default="")  # 仅后端保存，对外掩码
    model = Column(String(128), nullable=False)
    max_tokens = Column(Integer, nullable=True)  # None = 默认 16384（仅 Anthropic 分支使用）
    enabled = Column(Integer, nullable=False, default=1)
    abilities_json = Column(JSON, nullable=True)
    remark = Column(String(200), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        CheckConstraint(
            "provider IN ('anthropic', 'openai')", name="ck_ai_conn_provider"
        ),
        CheckConstraint("enabled IN (0, 1)", name="ck_ai_conn_enabled"),
        UniqueConstraint("name", name="uq_ai_conn_name"),
    )


class WsAiPurposeBinding(Base):
    """AI 用途 → 连接绑定（C3 / #16，迁移 0026）。

    purpose 四类：chat（对话助手）/ paper_parse（试卷解析，供 D5 #21）/
    homework_link（作业关联，供 E3 #26，默认关闭——无绑定行即关闭）/
    report（学情报告）。解析优先级：绑定且连接启用 → 生效；否则 chat 用途
    回退环境配置（旧行为），其余用途视为未配置。禁止解析失败时静默换用
    其他连接/协议（材料不转发另一家）。"""

    __tablename__ = "ws_ai_purpose_binding"
    purpose = Column(String(32), primary_key=True)
    connection_id = Column(
        Integer, ForeignKey("ws_ai_model_connection.id"), nullable=True
    )
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        CheckConstraint(
            "purpose IN ('chat', 'paper_parse', 'homework_link', 'report')",
            name="ck_ai_purpose",
        ),
    )


# ─────────────────────────────────────────────────────────────
# 按卷存储与动态小题分（D2 / #18，对齐 D1 / #17 契约）
# ─────────────────────────────────────────────────────────────

class WsPaperVersion(Base):
    """试卷版本：按考试根事件、学科与卷别（如 main/A/B）版本化存储。

    D3（#19）确认与修订：
    - revision_counter 单调整卷修订计数（确认/修订/撤销各 +1），核对页提交
      base_revision 必须等于当前值，防错版本与并发写互相覆盖。
    - stats_stale 在已确认分值被修订后置 1，通知统计（#22/D6）刷新既有结果；
      统计刷新后由消费方清 0。
    - paper_max_source/evidence 记录全卷总分的依据（official/rubric/paper/
      shared_rule/teacher），绝不从最高分或合计倒推。
    """
    __tablename__ = "ws_paper_version"
    id = Column(Integer, primary_key=True)
    academic_year_id = Column(Integer, ForeignKey("academic_year.id"), nullable=False)
    exam_event_id = Column(Integer, ForeignKey("workspace_exam_event.id"), nullable=True)
    exam_name = Column(String(128), nullable=False)
    exam_date = Column(Date, nullable=True)
    subject = Column(String(32), nullable=False)
    paper_variant = Column(String(32), nullable=False, default="main", server_default="main")
    version_no = Column(Integer, nullable=False, default=1, server_default="1")
    status = Column(String(16), nullable=False, default="draft", server_default="draft")
    paper_max = Column(Float, nullable=True)
    paper_max_source = Column(String(32), nullable=True)
    paper_max_evidence = Column(Text, nullable=True)
    answer_layout = Column(String(32), nullable=True)
    source_label = Column(String(128), nullable=True)
    confirmed_at = Column(DateTime, nullable=True)
    revision_counter = Column(Integer, nullable=False, default=1, server_default="1")
    stats_stale = Column(Integer, nullable=False, default=0, server_default="0")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        CheckConstraint(
            "status IN ('draft', 'confirmed', 'archived')",
            name="ck_paper_version_status",
        ),
        Index(
            "idx_paper_version_scope",
            "academic_year_id",
            "exam_event_id",
            "subject",
            "paper_variant",
        ),
    )


class WsPaperSourceColumn(Base):
    """原始表格列坐标、表头文本及解析角色（含人工纠正覆盖）。"""
    __tablename__ = "ws_paper_source_column"
    id = Column(Integer, primary_key=True)
    paper_version_id = Column(
        Integer, ForeignKey("ws_paper_version.id", ondelete="CASCADE"), nullable=False
    )
    sheet_name = Column(String(128), nullable=True)
    col_index = Column(Integer, nullable=False)
    col_letter = Column(String(16), nullable=False)
    header_row_start = Column(Integer, nullable=False, default=1)
    header_row_end = Column(Integer, nullable=False, default=1)
    header_top = Column(Text, nullable=True)
    header_bottom = Column(Text, nullable=True)
    raw_header = Column(Text, nullable=False)
    col_role = Column(String(32), nullable=False)
    override_role = Column(String(32), nullable=True)
    paired_col_index = Column(Integer, nullable=True)
    group_key = Column(String(64), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint("paper_version_id", "col_index", name="uq_paper_source_col"),
        Index("idx_paper_source_col_version", "paper_version_id"),
    )


class WsPaperScoringItem(Base):
    """计分项：与原列对应，绝不从最高分猜满分（max_points 默认 NULL）。

    D3（#19）确认与修订：
    - 确认动作把 review_status 置 confirmed 并 confirm_seq +1；再确认即修订，
      旧值保存在 ws_paper_revision_log（来源与版本可追溯）。
    - reference_answer 可空：无参考答案也能确认分值与考点。
    - conflict_json 存未裁定冲突（如实得分超满分：候选满分 vs 观察最高分），
      教师裁定（调整满分或修正分数）后随下次确认清除。
    """
    __tablename__ = "ws_paper_scoring_item"
    id = Column(Integer, primary_key=True)
    paper_version_id = Column(
        Integer, ForeignKey("ws_paper_version.id", ondelete="CASCADE"), nullable=False
    )
    item_id = Column(String(64), nullable=False)
    col_key = Column(String(64), nullable=False)
    source_col_index = Column(Integer, nullable=False)
    answer_col_index = Column(Integer, nullable=True)
    source_label = Column(Text, nullable=False)
    question_no = Column(String(32), nullable=True)
    sub_no = Column(String(32), nullable=True)
    group_key = Column(String(64), nullable=True)
    group_label = Column(String(128), nullable=True)
    has_answer_col = Column(Integer, nullable=False, default=0, server_default="0")
    is_optional = Column(Integer, nullable=False, default=0, server_default="0")
    max_points = Column(Float, nullable=True)
    max_points_evidence = Column(Text, nullable=True)
    max_points_source = Column(
        String(32), nullable=False, default="unknown", server_default="unknown"
    )
    question_type = Column(String(32), nullable=True)
    # regular 必做 / optional 选做 / bonus 加分 / excluded 不计分（契约 §4 枚举；
    # 全卷合计只取 regular，导入的 is_optional 与此联动）
    scoring_mode = Column(String(16), nullable=False, default="regular", server_default="regular")
    reference_answer = Column(Text, nullable=True)
    answer_evidence = Column(Text, nullable=True)
    answer_source = Column(String(32), nullable=True)
    paper_path = Column(String(128), nullable=True)
    primary_kp = Column(String(128), nullable=True)
    secondary_kps = Column(JSON, nullable=True)
    review_status = Column(String(16), nullable=False, default="draft", server_default="draft")
    confirm_seq = Column(Integer, nullable=False, default=0, server_default="0")
    confirmed_by = Column(Integer, nullable=True)
    confirmed_at = Column(DateTime, nullable=True)
    conflict_json = Column(JSON, nullable=True)
    sort_order = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        CheckConstraint(
            "review_status IN ('draft', 'candidate', 'review', 'confirmed')",
            name="ck_paper_item_review_status",
        ),
        UniqueConstraint("paper_version_id", "item_id", name="uq_paper_item_id"),
        UniqueConstraint("paper_version_id", "col_key", name="uq_paper_item_col_key"),
        Index("idx_paper_item_version", "paper_version_id"),
    )


class WsPaperItemGroup(Base):
    """题组 / 跨题汇总关系（如组 8 或混合组 9、16、17），用于核对且防重计。

    D3（#19）：组满分可只知整组总分（如整题 8 分、两问无明细），确认时记录
    来源与证据；与子项满分核对——齐全必须相等、部分已知必须小于（绝不倒推
    缺失满分）。
    """
    __tablename__ = "ws_paper_item_group"
    id = Column(Integer, primary_key=True)
    paper_version_id = Column(
        Integer, ForeignKey("ws_paper_version.id", ondelete="CASCADE"), nullable=False
    )
    group_key = Column(String(64), nullable=False)
    group_label = Column(String(128), nullable=False)
    parent_header = Column(Text, nullable=True)
    max_points = Column(Float, nullable=True)
    max_points_source = Column(String(32), nullable=True)
    max_points_evidence = Column(Text, nullable=True)
    member_item_ids = Column(JSON, nullable=False)
    source_col_index = Column(Integer, nullable=True)
    is_mixed = Column(Integer, nullable=False, default=0, server_default="0")
    confirm_seq = Column(Integer, nullable=False, default=0, server_default="0")
    confirmed_by = Column(Integer, nullable=True)
    confirmed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint("paper_version_id", "group_key", name="uq_paper_group_key"),
        Index("idx_paper_group_version", "paper_version_id"),
    )


class WsPaperClassImport(Base):
    """单个教学班的小题分导入记录，支持复用同卷标注与撤销重导。"""
    __tablename__ = "ws_paper_class_import"
    id = Column(Integer, primary_key=True)
    paper_version_id = Column(
        Integer, ForeignKey("ws_paper_version.id", ondelete="CASCADE"), nullable=False
    )
    academic_year_id = Column(Integer, ForeignKey("academic_year.id"), nullable=False)
    exam_event_id = Column(Integer, ForeignKey("workspace_exam_event.id"), nullable=True)
    teaching_class_id = Column(Integer, ForeignKey("teaching_class.id"), nullable=False)
    filename = Column(String(256), nullable=False)
    file_format = Column(String(16), nullable=False)
    content_digest = Column(String(128), nullable=False)
    status = Column(String(16), nullable=False, default="confirmed", server_default="confirmed")
    column_mapping_json = Column(JSON, nullable=True)
    summary_json = Column(JSON, nullable=True)
    reverted_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        CheckConstraint(
            "status IN ('confirmed', 'reverted')",
            name="ck_paper_class_import_status",
        ),
        Index(
            "idx_paper_class_import_scope",
            "paper_version_id",
            "teaching_class_id",
            "status",
        ),
    )


class WsPaperStudentResponse(Base):
    """单班单学生的逐卷作答头信息：学号保留文本前导零，冲突行暂缓。"""
    __tablename__ = "ws_paper_student_response"
    id = Column(Integer, primary_key=True)
    class_import_id = Column(
        Integer, ForeignKey("ws_paper_class_import.id", ondelete="CASCADE"), nullable=False
    )
    paper_version_id = Column(
        Integer, ForeignKey("ws_paper_version.id", ondelete="CASCADE"), nullable=False
    )
    teaching_class_id = Column(Integer, ForeignKey("teaching_class.id"), nullable=False)
    identity_id = Column(Integer, ForeignKey("ws_student_identity.id"), nullable=True)
    row_index = Column(Integer, nullable=False)
    student_id_text = Column(Text, nullable=True)
    student_name = Column(String(64), nullable=True)
    match_status = Column(String(32), nullable=False)
    row_status = Column(String(16), nullable=False, default="committed", server_default="committed")
    reported_total = Column(Float, nullable=True)
    computed_total = Column(Float, nullable=True)
    total_diff = Column(Float, nullable=True)
    has_rounding_diff = Column(Integer, nullable=False, default=0, server_default="0")
    check_notes = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        CheckConstraint(
            "match_status IN ('matched', 'duplicate_name', 'conflict', 'unmatched', 'absent')",
            name="ck_paper_resp_match_status",
        ),
        CheckConstraint(
            "row_status IN ('committed', 'held')",
            name="ck_paper_resp_row_status",
        ),
        Index("idx_paper_resp_import", "class_import_id"),
        Index("idx_paper_resp_identity", "paper_version_id", "identity_id"),
    )


class WsPaperItemScore(Base):
    """逐人逐题实得分与作答：缺考/空卷/选做未选存 NULL，真实零分存 0.0。"""
    __tablename__ = "ws_paper_item_score"
    id = Column(Integer, primary_key=True)
    response_id = Column(
        Integer, ForeignKey("ws_paper_student_response.id", ondelete="CASCADE"), nullable=False
    )
    paper_version_id = Column(
        Integer, ForeignKey("ws_paper_version.id", ondelete="CASCADE"), nullable=False
    )
    scoring_item_id = Column(
        Integer, ForeignKey("ws_paper_scoring_item.id", ondelete="CASCADE"), nullable=False
    )
    identity_id = Column(Integer, ForeignKey("ws_student_identity.id"), nullable=True)
    score = Column(Float, nullable=True)
    score_status = Column(String(24), nullable=False)
    raw_answer = Column(Text, nullable=True)
    raw_score_text = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        CheckConstraint(
            "score_status IN ('scored', 'zero', 'absent', 'blank', 'optional_unselected', 'invalid')",
            name="ck_paper_item_score_status",
        ),
        UniqueConstraint("response_id", "scoring_item_id", name="uq_paper_resp_item"),
        Index("idx_paper_item_score_item", "scoring_item_id"),
        Index("idx_paper_item_score_version", "paper_version_id"),
    )


class WsPaperRevisionLog(Base):
    """试卷与小题导入的修订/撤销/复用审计日志。"""
    __tablename__ = "ws_paper_revision_log"
    id = Column(Integer, primary_key=True)
    paper_version_id = Column(
        Integer, ForeignKey("ws_paper_version.id", ondelete="CASCADE"), nullable=False
    )
    action = Column(String(32), nullable=False)
    actor_teacher_id = Column(Integer, nullable=True)
    detail_json = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        Index("idx_paper_revision_version", "paper_version_id"),
    )


class WsPaperStatsCache(Base):
    """本地小题得分率统计缓存（D6 / #22，迁移 0030）。

    - 按 (paper_version_id, scope_key) 持久化本地计算结果，严禁跨卷混用；
    - 通过 revision_counter 与 data_fingerprint（含名册/导入/得分/计分项/题组/豁免）
      双重校验失效；D3 修订/撤销或 D2 导入/撤销将 stats_stale 置 1 后自动清旧重算；
    - 统计逻辑纯本地计算，不调用任何 AI 模型。
    """
    __tablename__ = "ws_paper_stats_cache"
    id = Column(Integer, primary_key=True)
    paper_version_id = Column(
        Integer, ForeignKey("ws_paper_version.id", ondelete="CASCADE"), nullable=False
    )
    scope_key = Column(String(128), nullable=False)
    revision_counter = Column(Integer, nullable=False)
    data_fingerprint = Column(String(64), nullable=False)
    payload_json = Column(JSON, nullable=False)
    computed_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint(
            "paper_version_id",
            "scope_key",
            name="uq_paper_stats_cache_scope",
        ),
        Index("idx_paper_stats_cache_version", "paper_version_id"),
    )


# ─────────────────────────────────────────────────────────────
# 跨考试知识点追踪与标准目录（D7 / #23，迁移 0031）
# ─────────────────────────────────────────────────────────────

class WsKnowledgePoint(Base):
    """标准知识点目录：稳定编号（kp_code）+ 标准名称 + 学科域与消歧说明。

    支持同义词（WsKnowledgePointAlias）与重名异义（允许同学科下同名但不同
    kp_code/domain/disambiguation_note 的独立知识点）。合并时源条目标记
    status='merged' 并记录 merged_into_id，历史修订全量写入 ws_kp_revision_log。
    """
    __tablename__ = "ws_knowledge_point"
    id = Column(Integer, primary_key=True)
    subject = Column(String(32), nullable=False)
    kp_code = Column(String(64), nullable=False)
    canonical_name = Column(String(128), nullable=False)
    domain = Column(String(64), nullable=True)
    disambiguation_note = Column(Text, nullable=True)
    status = Column(String(16), nullable=False, default="active", server_default="active")
    merged_into_id = Column(
        Integer, ForeignKey("ws_knowledge_point.id", ondelete="SET NULL"), nullable=True
    )
    revision_no = Column(Integer, nullable=False, default=1, server_default="1")
    created_by = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        CheckConstraint(
            "status IN ('active', 'merged', 'archived')",
            name="ck_kp_status",
        ),
        UniqueConstraint("subject", "kp_code", name="uq_kp_subject_code"),
        Index("idx_kp_subject_status", "subject", "status"),
    )


class WsKnowledgePointAlias(Base):
    """标准知识点别名表：支持同义词归并与模型建议（需人工确认）。"""
    __tablename__ = "ws_knowledge_point_alias"
    id = Column(Integer, primary_key=True)
    kp_id = Column(
        Integer, ForeignKey("ws_knowledge_point.id", ondelete="CASCADE"), nullable=False
    )
    subject = Column(String(32), nullable=False)
    alias_text = Column(String(128), nullable=False)
    normalized_alias = Column(String(128), nullable=False)
    source = Column(String(16), nullable=False, default="teacher", server_default="teacher")
    confirm_state = Column(
        String(16), nullable=False, default="confirmed", server_default="confirmed"
    )
    created_by = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        CheckConstraint(
            "confirm_state IN ('suggested', 'confirmed')",
            name="ck_kp_alias_confirm_state",
        ),
        UniqueConstraint("kp_id", "normalized_alias", name="uq_kp_alias_per_kp"),
        Index("idx_kp_alias_lookup", "subject", "normalized_alias"),
    )


class WsPaperItemKpLink(Base):
    """试卷计分项 ↔ 标准知识点的人工确认关联关系。

    红线（#23）：
    - 模型只提建议（confirm_state='suggested'），绝不替教师自动确认；
    - 仅 confirm_state='confirmed' 且 role='primary' 的关联参与跨考试得分汇总；
    - 每道计分项至多一个已确认主考点（primary），辅助标签（secondary）仅检索不计分。
    """
    __tablename__ = "ws_paper_item_kp_link"
    id = Column(Integer, primary_key=True)
    paper_version_id = Column(
        Integer, ForeignKey("ws_paper_version.id", ondelete="CASCADE"), nullable=False
    )
    scoring_item_id = Column(
        Integer, ForeignKey("ws_paper_scoring_item.id", ondelete="CASCADE"), nullable=False
    )
    kp_id = Column(
        Integer, ForeignKey("ws_knowledge_point.id", ondelete="CASCADE"), nullable=False
    )
    role = Column(String(16), nullable=False)
    confirm_state = Column(
        String(16), nullable=False, default="suggested", server_default="suggested"
    )
    source = Column(String(24), nullable=False, default="teacher", server_default="teacher")
    raw_label = Column(String(128), nullable=True)
    cognitive_action = Column(String(64), nullable=True)
    difficulty_evidence = Column(Text, nullable=True)
    confirmed_by = Column(Integer, nullable=True)
    confirmed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        CheckConstraint(
            "role IN ('primary', 'secondary')",
            name="ck_item_kp_role",
        ),
        CheckConstraint(
            "confirm_state IN ('suggested', 'confirmed')",
            name="ck_item_kp_confirm_state",
        ),
        UniqueConstraint("scoring_item_id", "kp_id", "role", name="uq_item_kp_role"),
        Index("idx_item_kp_paper", "paper_version_id", "role", "confirm_state"),
        Index("idx_item_kp_kp", "kp_id", "role", "confirm_state"),
    )


class WsKnowledgePointRevisionLog(Base):
    """知识点目录、别名、合并与题目绑定确认的修订审计日志。"""
    __tablename__ = "ws_kp_revision_log"
    id = Column(Integer, primary_key=True)
    subject = Column(String(32), nullable=False)
    kp_id = Column(
        Integer, ForeignKey("ws_knowledge_point.id", ondelete="SET NULL"), nullable=True
    )
    action = Column(String(32), nullable=False)
    actor_teacher_id = Column(Integer, nullable=True)
    detail_json = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        Index("idx_kp_rev_kp", "kp_id"),
        Index("idx_kp_rev_subject", "subject", "created_at"),
    )


# ─────────────────────────────────────────────────────────────
# 考后按需关联作业与知识点（E3 / #26，迁移 0032）
# ─────────────────────────────────────────────────────────────

class WsHomeworkKpLink(Base):
    """作业批次 ↔ 标准知识点关联表（E3 / #26）。

    红线：
    - 日常保存作业零模型调用；仅教师主动点击才产生 source='ai',
      confirm_state='suggested' 建议；
    - 仅 confirm_state='confirmed' 参与按题/按生回查与跨考试复用；
    - 同批次同标准考点唯一去重（uq_hw_kp_link_pair）；
    - 未关联不影响任何作业提交率统计；缺交不推断错因，已交不推断已掌握。
    """
    __tablename__ = "ws_homework_kp_link"
    id = Column(Integer, primary_key=True)
    assignment_id = Column(
        Integer, ForeignKey("homework_assignment.id", ondelete="CASCADE"), nullable=False
    )
    kp_id = Column(
        Integer, ForeignKey("ws_knowledge_point.id", ondelete="CASCADE"), nullable=False
    )
    subject = Column(String(32), nullable=False)
    confirm_state = Column(
        String(16), nullable=False, default="suggested", server_default="suggested"
    )
    source = Column(String(24), nullable=False, default="teacher", server_default="teacher")
    suggested_for_paper_version_id = Column(
        Integer, ForeignKey("ws_paper_version.id", ondelete="SET NULL"), nullable=True
    )
    evidence_excerpt = Column(Text, nullable=True)
    reason = Column(Text, nullable=True)
    matched_questions_json = Column(JSON, nullable=True)
    material_excerpt = Column(Text, nullable=True)
    confirmed_by = Column(Integer, nullable=True)
    confirmed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        CheckConstraint(
            "confirm_state IN ('suggested', 'confirmed', 'ignored', 'revoked')",
            name="ck_hw_kp_link_confirm_state",
        ),
        CheckConstraint(
            "source IN ('teacher', 'ai', 'paper_reuse')",
            name="ck_hw_kp_link_source",
        ),
        UniqueConstraint("assignment_id", "kp_id", name="uq_hw_kp_link_pair"),
        Index("idx_hw_kp_link_assignment", "assignment_id", "confirm_state"),
        Index("idx_hw_kp_link_kp", "kp_id", "confirm_state"),
        Index("idx_hw_kp_link_subject", "subject", "confirm_state"),
    )


class WsPaperHomeworkExclusion(Base):
    """按本场试卷排除已确认的作业↔知识点复用关联（下次再考可复用或排除，不破坏历史场次）。"""
    __tablename__ = "ws_paper_homework_exclusion"
    id = Column(Integer, primary_key=True)
    paper_version_id = Column(
        Integer, ForeignKey("ws_paper_version.id", ondelete="CASCADE"), nullable=False
    )
    assignment_id = Column(
        Integer, ForeignKey("homework_assignment.id", ondelete="CASCADE"), nullable=False
    )
    kp_id = Column(
        Integer, ForeignKey("ws_knowledge_point.id", ondelete="CASCADE"), nullable=False
    )
    reason = Column(Text, nullable=True)
    created_by = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint(
            "paper_version_id", "assignment_id", "kp_id", name="uq_paper_hw_kp_excl"
        ),
        Index("idx_paper_hw_excl_paper", "paper_version_id"),
    )


class WsHomeworkKpLinkLog(Base):
    """作业↔知识点关联、确认、修改、忽略、撤销及本场排除的审计日志。"""
    __tablename__ = "ws_homework_kp_link_log"
    id = Column(Integer, primary_key=True)
    assignment_id = Column(
        Integer, ForeignKey("homework_assignment.id", ondelete="CASCADE"), nullable=False
    )
    kp_id = Column(
        Integer, ForeignKey("ws_knowledge_point.id", ondelete="SET NULL"), nullable=True
    )
    paper_version_id = Column(
        Integer, ForeignKey("ws_paper_version.id", ondelete="SET NULL"), nullable=True
    )
    action = Column(String(32), nullable=False)
    actor_teacher_id = Column(Integer, nullable=True)
    detail_json = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        Index("idx_hw_kp_log_assignment", "assignment_id", "created_at"),
    )
