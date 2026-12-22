"""全量只读数据 MCP 服务端测试（grade-analysis-data-mcp v2）。

覆盖：
- 未启用时完全不影响现有应用（无挂载、不导入 mcp SDK、/api 正常、/mcp 404）
- 启用但配置非法（token 缺失/空白/弱占位符/过短、非法策略 env）→ fail closed
- 认证防护：缺 token / 错 token / 畸形 Authorization → 401 + WWW-Authenticate，不泄露 token
- 协议握手与稳定面：initialize / tools/list（9 个稳定只读工具）/ resources/list（3 个动态资源）/ resources/read
- 动态 Schema 自发现：运行时向 SQLite 新增自定义表，不改 MCP 代码即刻在 get_data_catalog /
  describe_schema / query_table / execute_readonly_sql 中自动发现并可查
- 三层只读 SQL 攻防：拦截 INSERT/UPDATE/DELETE/CREATE/DROP/ALTER/PRAGMA/ATTACH/多语句注入/内部黑名单表
- 资源护栏：递归 CTE 超时中断（query_timeout）与行数上限截断（truncated=True）
- 可选策略裁剪：MCP_EXCLUDE_NOTES / MCP_INCLUDE_LEGACY_TABLES / MCP_ALLOWED_DOMAINS
- 传输安全：非法 Host 421 / 非法 Origin 403 / 无 Origin 放行 / 认证早于 Host 校验 / /mcp/ vs /mcp 307
- 本地 stdio 入口：无 MCP_BEARER_TOKEN 也可解析 --db-path 并构建 Server
- 保留既有的独立防回归守卫：旧聊天 HTTP 端点 404 + 旧 chat.tools 三键投影不变
"""

from __future__ import annotations

import json
import sqlite3
import sys
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.db import workspace_models  # noqa: F401

STRONG_TOKEN = "f" * 48  # >= 32 且非占位符

EXPECTED_TOOL_ORDER = (
    "get_data_catalog",
    "describe_schema",
    "query_table",
    "execute_readonly_sql",
    "get_students_dataset",
    "get_scores_dataset",
    "get_homework_dataset",
    "get_notes_and_interventions_dataset",
    "get_official_benchmarks_dataset",
)
EXPECTED_TOOLS = set(EXPECTED_TOOL_ORDER)

EXPECTED_RESOURCE_URIS = (
    "grade://catalog",
    "grade://semantics",
    "grade://sql-recipes",
)

LEGACY_TOOL_ORDER = (
    "list_exams",
    "student_lookup",
    "student_identity_lookup",
    "student_exam_detail",
    "student_trend",
    "student_learning_profile",
    "class_trend",
    "compare_classes",
    "focus_list",
    "subject_weakness",
    "subject_progress_ranking",
    "multi_exam_progress_ranking",
    "band_trend",
    "custom_rank_band_trend",
    "rank_range_filter",
    "rank_frequency_stat",
    "student_homework_summary",
    "class_homework_ranking",
    "homework_grade_correlation",
    "student_notes",
)
LEGACY_TOOLS = set(LEGACY_TOOL_ORDER)


def _set_mcp_env(
    monkeypatch,
    enabled="true",
    token=STRONG_TOKEN,
    hosts=None,
    origins=None,
    allowed_domains=None,
    include_legacy=None,
    exclude_notes=None,
    max_rows=None,
    sql_timeout_ms=None,
):
    monkeypatch.setenv("MCP_ENABLED", enabled)
    for key, val in (
        ("MCP_BEARER_TOKEN", token),
        ("MCP_ALLOWED_HOSTS", hosts),
        ("MCP_ALLOWED_ORIGINS", origins),
        ("MCP_ALLOWED_DOMAINS", allowed_domains),
        ("MCP_INCLUDE_LEGACY_TABLES", include_legacy),
        ("MCP_EXCLUDE_NOTES", exclude_notes),
        ("MCP_MAX_ROWS", max_rows),
        ("MCP_SQL_TIMEOUT_MS", sql_timeout_ms),
    ):
        if val is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, str(val))


def _import_fresh_main():
    for mod in list(sys.modules):
        if mod in ("app.main", "app.mcp_server", "app.mcp") or mod.startswith("app.mcp."):
            del sys.modules[mod]
    import app.main  # noqa: F401

    return sys.modules["app.main"]


_PROXY_ENV_VARS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
)


def _clear_proxy_env(monkeypatch):
    for var in _PROXY_ENV_VARS:
        monkeypatch.delenv(var, raising=False)


def _auth_headers(extra=None):
    h = {
        "Authorization": "Bearer " + STRONG_TOKEN,
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "Host": "localhost:8000",
    }
    if extra:
        h.update(extra)
    return h


def _no_host_auth_headers():
    h = _auth_headers()
    h.pop("Host", None)
    return h


def _post(client, body, headers):
    return client.post("/mcp/", json=body, headers=headers)


def _ok(resp):
    assert resp.status_code == 200, (resp.status_code, resp.text)
    return resp.json()


def _mcp_call(client, name, arguments=None, req_id=1):
    r = _ok(
        _post(
            client,
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments or {}},
            },
            _auth_headers(),
        )
    )
    return r["result"]


def _mcp_payload(client, name, arguments=None, req_id=1):
    result = _mcp_call(client, name, arguments, req_id)
    assert result.get("isError") is not True, result
    return json.loads(result["content"][0]["text"])


def _mcp_error(client, name, arguments=None, req_id=1):
    result = _mcp_call(client, name, arguments, req_id)
    assert result.get("isError") is True, result
    return json.loads(result["content"][0]["text"])


@pytest.fixture()
def mcp_app(monkeypatch):
    _set_mcp_env(monkeypatch)
    return _import_fresh_main().app


@pytest.fixture()
def client(mcp_app):
    with TestClient(mcp_app, base_url="http://localhost:8000") as c:
        yield c


@pytest.fixture(scope="module")
def sample_seed():
    """最小合成样本：包含学年、行政班、2 名学生、1 场考试（含缺考与真实 0 分）及 1 条成长记录。"""
    from app.db import workspace_models as wm
    from app.db.models import Exam, HomeworkSetting, SessionLocal, Teacher

    db = SessionLocal()
    db.merge(Teacher(id=1, name="测试班主任", target_class_high2=6))
    db.merge(HomeworkSetting(key="active_grade", value="2"))
    ay = wm.AcademicYear(
        name="2099-2100",
        start_date=date(2099, 9, 1),
        end_date=date(2100, 7, 15),
    )
    db.add(ay)
    db.flush()
    h6 = wm.AdministrativeClass(
        academic_year_id=ay.id, grade=2, class_num=6, label="测试高二6班"
    )
    db.add(h6)
    db.flush()

    s1 = wm.WsStudentIdentity(data_domain="homeroom", display_name="测试甲", xueji=1)
    s2 = wm.WsStudentIdentity(data_domain="homeroom", display_name="测试乙", xueji=3)
    db.add_all([s1, s2])
    db.flush()

    db.add_all([
        wm.Enrollment(admin_class_id=h6.id, identity_id=s1.id, status="active", valid_from=date(2099, 9, 1), seat_no=1),
        wm.Enrollment(admin_class_id=h6.id, identity_id=s2.id, status="active", valid_from=date(2099, 9, 1), seat_no=2),
        wm.ScoreFact(
            data_domain="homeroom",
            academic_year_id=ay.id,
            exam_name="2099期中",
            exam_date=date(2099, 11, 6),
            class_ref_id=h6.id,
            identity_id=s1.id,
            subject="语文",
            score=88.0,
            grade_percentile=0.15,
            source="synthetic-test",
        ),
        wm.ScoreFact(
            data_domain="homeroom",
            academic_year_id=ay.id,
            exam_name="2099期中",
            exam_date=date(2099, 11, 6),
            class_ref_id=h6.id,
            identity_id=s2.id,
            subject="语文",
            score=None,  # 缺考
            source="synthetic-test",
        ),
        wm.ScoreFact(
            data_domain="homeroom",
            academic_year_id=ay.id,
            exam_name="2099期中",
            exam_date=date(2099, 11, 6),
            class_ref_id=h6.id,
            identity_id=s2.id,
            subject="数学",
            score=0.0,  # 真实 0 分
            source="synthetic-test",
        ),
        wm.WsStudentNote(
            data_domain="homeroom",
            person_id=s1.id,
            date=date(2099, 11, 8),
            category="谈话",
            content="考后复盘谈话，状态积极。",
            status="open",
            problem="英语阅读速度慢",
            measures="每日限时 2 篇",
        ),
        # 往冻结旧表写 1 行，供 MCP_INCLUDE_LEGACY_TABLES 测试
        Exam(name="legacy_exam", grade=2, semester="上", exam_type="月考"),
    ])
    db.commit()
    yield {"ay_id": ay.id, "h6_id": h6.id, "s1_id": s1.id, "s2_id": s2.id}
    db.close()


# ─────────────────────── 未启用：完全不影响现有应用 ───────────────────────


def test_disabled_no_mount_and_apis_healthy(monkeypatch):
    _set_mcp_env(monkeypatch, enabled="")
    for m in [k for k in sys.modules if k == "mcp" or k.startswith("mcp.")]:
        del sys.modules[m]
    main = _import_fresh_main()
    from starlette.routing import Mount

    assert not any(isinstance(r, Mount) and r.path == "/mcp" for r in main.app.routes)
    assert not any(k == "mcp" or k.startswith("mcp.") for k in sys.modules)
    with TestClient(main.app) as c:
        assert c.get("/api/health").json()["ok"] is True
        assert c.post("/mcp/", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).status_code == 404
        assert (
            c.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                follow_redirects=False,
            ).status_code
            == 404
        )


# ─────────────────────── 启用但配置非法：fail closed ───────────────────────


def test_enabled_missing_or_weak_token_fails_closed(monkeypatch):
    from app import mcp_server

    _set_mcp_env(monkeypatch, token=None)
    with pytest.raises(mcp_server.MCPConfigError):
        mcp_server.mount_mcp()

    for bad in [
        "   ",
        "changeme",
        "your_token_here",
        "secret",
        "12345678",
        "short-token-1234",
        "f" * 31,
    ]:
        _set_mcp_env(monkeypatch, token=bad)
        with pytest.raises(mcp_server.MCPConfigError):
            mcp_server.mount_mcp()


def test_invalid_policy_env_fails_closed(monkeypatch):
    from app import mcp_server

    _set_mcp_env(monkeypatch, allowed_domains="homeroom,admin")
    with pytest.raises(mcp_server.MCPConfigError):
        mcp_server.mount_mcp()

    _set_mcp_env(monkeypatch, max_rows="999999")
    with pytest.raises(mcp_server.MCPConfigError):
        mcp_server.mount_mcp()


def test_main_import_fails_closed_when_enabled_without_token(monkeypatch):
    _set_mcp_env(monkeypatch, token=None)
    with pytest.raises(Exception) as excinfo:
        _import_fresh_main()
    assert "MCP_BEARER_TOKEN" in str(excinfo.value)


# ─────────────────────── 认证与传输防护 ───────────────────────


def test_auth_401_without_leaking_token(client):
    r_missing = _post(
        client,
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Host": "localhost:8000",
        },
    )
    assert r_missing.status_code == 401
    assert r_missing.headers["www-authenticate"].startswith("Bearer")
    assert STRONG_TOKEN not in r_missing.text

    for bad in ["Basic abc", "Bearer", "bearer ", "Bearer wrong-token", STRONG_TOKEN]:
        r = _post(
            client,
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            _auth_headers({"Authorization": bad}),
        )
        assert r.status_code == 401, bad
        assert STRONG_TOKEN not in r.text


def test_invalid_host_421_and_auth_before_host(mcp_app, monkeypatch):
    _clear_proxy_env(monkeypatch)
    with TestClient(mcp_app, base_url="http://evil.example.com:8000") as c:
        assert (
            _post(c, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, _no_host_auth_headers()).status_code
            == 421
        )
        # 认证早于 Host 校验
        assert (
            c.post(
                "/mcp/",
                json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                headers={**_no_host_auth_headers(), "Authorization": "Bearer wrong-token"},
            ).status_code
            == 401
        )


def test_invalid_origin_and_canonical_redirect(client):
    # 非法 Origin → 403
    assert (
        _post(
            client,
            {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
            _auth_headers({"Origin": "https://evil.example"}),
        ).status_code
        == 403
    )
    # /mcp/ 规范 URL 直达 200，不被重定向掩盖
    r_ok = client.post(
        "/mcp/",
        json={"jsonrpc": "2.0", "id": 4, "method": "tools/list"},
        headers=_auth_headers(),
        follow_redirects=False,
    )
    assert r_ok.status_code == 200
    # /mcp 无尾斜杠 → 307 /mcp/
    r_redir = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 5, "method": "tools/list"},
        headers=_auth_headers(),
        follow_redirects=False,
    )
    assert r_redir.status_code == 307
    assert r_redir.headers["location"].endswith("/mcp/")


def test_allowed_hosts_configurable(monkeypatch):
    _clear_proxy_env(monkeypatch)
    _set_mcp_env(monkeypatch, hosts="grade.example.com,grade.example.com:*,localhost:8000")
    main = _import_fresh_main()
    with TestClient(main.app, base_url="https://grade.example.com") as c:
        r = c.post(
            "/mcp/",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers=_no_host_auth_headers(),
        )
        assert r.status_code == 200


# ─────────────────────── 协议握手、9 工具稳定面与 3 资源 ───────────────────────


def test_initialize_tools_and_resources_catalog(client, sample_seed):
    init = _ok(
        _post(
            client,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "test-agent", "version": "1.0"},
                },
            },
            _auth_headers(),
        )
    )
    assert init["result"]["serverInfo"]["name"] == "grade-analysis-data-mcp"
    assert init["result"]["instructions"]

    tools_resp = _ok(_post(client, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, _auth_headers()))
    tools = tools_resp["result"]["tools"]
    assert [t["name"] for t in tools] == list(EXPECTED_TOOL_ORDER)
    for t in tools:
        ann = t["annotations"]
        assert ann["readOnlyHint"] is True
        assert ann["destructiveHint"] is False
        assert ann["idempotentHint"] is True
        assert ann["openWorldHint"] is False

    # 旧应用内分析工具已彻底解耦，不再出现在 MCP 目录且不可调用
    unknown = _mcp_error(client, "get_exam_stats", {"mode": "homeroom"}, req_id=3)
    assert unknown["error"] == "unknown_tool"

    res_list = _ok(_post(client, {"jsonrpc": "2.0", "id": 4, "method": "resources/list"}, _auth_headers()))
    uris = [r["uri"] for r in res_list["result"]["resources"]]
    assert uris == list(EXPECTED_RESOURCE_URIS)

    for idx, uri in enumerate(EXPECTED_RESOURCE_URIS, start=10):
        res_read = _ok(
            _post(
                client,
                {"jsonrpc": "2.0", "id": idx, "method": "resources/read", "params": {"uri": uri}},
                _auth_headers(),
            )
        )
        contents = res_read["result"]["contents"]
        assert len(contents) == 1
        assert contents[0]["uri"] == uri
        assert contents[0]["text"]


# ─────────────────────── 动态 Schema 自发现（未来新表实时可见） ───────────────────────


def test_dynamic_schema_discovery_for_future_tables(client, sample_seed):
    """不改任何 MCP 代码，运行时在 SQLite 建新表后，四个自发现/通用工具立即感知并可查。"""
    from app.mcp.config import resolve_db_path

    db_path = resolve_db_path()
    rw = sqlite3.connect(db_path)
    try:
        rw.execute(
            "CREATE TABLE IF NOT EXISTS future_custom_metric ("
            "id INTEGER PRIMARY KEY, student_name TEXT NOT NULL, score_index REAL)"
        )
        rw.execute("DELETE FROM future_custom_metric")
        rw.execute(
            "INSERT INTO future_custom_metric (student_name, score_index) VALUES ('测试甲', 98.5)"
        )
        rw.commit()
    finally:
        rw.close()

    try:
        catalog = _mcp_payload(client, "get_data_catalog", {}, req_id=20)
        table_map = {t["name"]: t for t in catalog["tables"]}
        assert "future_custom_metric" in table_map
        assert table_map["future_custom_metric"]["category"] == "custom_or_new"
        assert table_map["future_custom_metric"]["row_count"] == 1

        schema = _mcp_payload(
            client,
            "describe_schema",
            {"tables": ["future_custom_metric"], "include_samples": True},
            req_id=21,
        )
        tbl = schema["tables"][0]
        assert [c["name"] for c in tbl["columns"]] == ["id", "student_name", "score_index"]
        assert tbl["sample_rows"][0]["student_name"] == "测试甲"

        qres = _mcp_payload(
            client,
            "query_table",
            {
                "table": "future_custom_metric",
                "filters": [{"column": "score_index", "op": "gte", "value": 90}],
            },
            req_id=22,
        )
        assert qres["total_count"] == 1
        assert qres["rows"][0]["score_index"] == 98.5

        sql_res = _mcp_payload(
            client,
            "execute_readonly_sql",
            {"sql": "SELECT student_name, score_index FROM future_custom_metric"},
            req_id=23,
        )
        assert sql_res["rows"] == [{"student_name": "测试甲", "score_index": 98.5}]
    finally:
        rw = sqlite3.connect(db_path)
        try:
            rw.execute("DROP TABLE IF EXISTS future_custom_metric")
            rw.commit()
        finally:
            rw.close()


# ─────────────────────── 三层只读 SQL 攻防 + 超时与截断 ───────────────────────


def test_readonly_sql_blocks_mutations_ddl_pragma_and_hidden_tables(client, sample_seed):
    bad_statements = [
        "INSERT INTO academic_year (name, start_date, end_date) VALUES ('x', '2099-01-01', '2099-12-31')",
        "UPDATE ws_student_identity SET display_name = 'hacked'",
        "DELETE FROM score_fact",
        "DROP TABLE score_fact",
        "CREATE TABLE evil (id INT)",
        "ALTER TABLE score_fact ADD COLUMN evil INT",
        "PRAGMA table_info(score_fact)",
        "ATTACH DATABASE ':memory:' AS mem",
        "SELECT 1; DELETE FROM score_fact",
        "SELECT * FROM chat_session",
        "SELECT * FROM alembic_version",
        "SELECT * FROM exam",  # 默认隐藏遗留表
    ]
    for idx, sql in enumerate(bad_statements, start=40):
        err = _mcp_error(client, "execute_readonly_sql", {"sql": sql}, req_id=idx)
        assert err["error"] in ("invalid_sql", "readonly_violation"), (sql, err)

    # 数据完好无损
    check = _mcp_payload(
        client,
        "execute_readonly_sql",
        {"sql": "SELECT COUNT(*) AS c FROM ws_student_identity"},
        req_id=60,
    )
    assert check["rows"][0]["c"] == 2


def test_readonly_sql_truncation_and_timeout(client, sample_seed, monkeypatch):
    # 行数上限截断
    res = _mcp_payload(
        client,
        "execute_readonly_sql",
        {
            "sql": (
                "WITH RECURSIVE cnt(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM cnt WHERE x < 20) "
                "SELECT x FROM cnt"
            ),
            "limit": 5,
        },
        req_id=70,
    )
    assert res["row_count"] == 5
    assert res["truncated"] is True
    assert "hint" in res

    # 超时中止
    monkeypatch.setenv("MCP_SQL_TIMEOUT_MS", "100")
    timeout_err = _mcp_error(
        client,
        "execute_readonly_sql",
        {
            "sql": (
                "WITH RECURSIVE spin(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM spin WHERE x < 50000000) "
                "SELECT SUM(x) FROM spin"
            )
        },
        req_id=71,
    )
    assert timeout_err["error"] == "query_timeout"


def test_readonly_sql_disambiguates_duplicate_column_names(client, sample_seed):
    """P2 回归：重名输出列不得静默覆盖，须生成唯一列名并同步更新 columns 与 renamed_columns。"""
    res = _mcp_payload(
        client,
        "execute_readonly_sql",
        {"sql": "SELECT 1 AS id, 2 AS id"},
        req_id=72,
    )
    assert res["columns"] == ["id", "id__2"]
    assert res["rows"] == [{"id": 1, "id__2": 2}]
    assert res["renamed_columns"] == {"id__2": "id"}

    # 即使查询结果里本身已含 id__2，消歧也不会与其碰撞
    res_coll = _mcp_payload(
        client,
        "execute_readonly_sql",
        {"sql": "SELECT 1 AS id, 2 AS id, 3 AS id__2"},
        req_id=73,
    )
    assert res_coll["columns"] == ["id", "id__3", "id__2"]
    assert res_coll["rows"] == [{"id": 1, "id__3": 2, "id__2": 3}]
    assert res_coll["renamed_columns"] == {"id__3": "id"}


def test_metadata_and_expensive_view_counts_respect_sql_timeout(client, sample_seed, monkeypatch):
    """P2 回归：元数据目录与 describe_schema 对昂贵视图的计数同样受 MCP_SQL_TIMEOUT_MS 中止保护。"""
    from app.mcp.config import resolve_db_path

    db_path = resolve_db_path()
    rw = sqlite3.connect(db_path)
    try:
        rw.execute("DROP VIEW IF EXISTS v_expensive_recursive_test")
        rw.execute(
            "CREATE VIEW v_expensive_recursive_test AS "
            "WITH RECURSIVE spin(x) AS ("
            "  SELECT 1 UNION ALL SELECT x + 1 FROM spin WHERE x < 50000000"
            ") SELECT x FROM spin"
        )
        rw.commit()
    finally:
        rw.close()

    monkeypatch.setenv("MCP_SQL_TIMEOUT_MS", "100")
    try:
        err_desc = _mcp_error(
            client,
            "describe_schema",
            {"tables": ["v_expensive_recursive_test"]},
            req_id=74,
        )
        assert err_desc["error"] == "query_timeout"

        err_cat = _mcp_error(client, "get_data_catalog", {}, req_id=75)
        assert err_cat["error"] == "query_timeout"
    finally:
        rw = sqlite3.connect(db_path)
        try:
            rw.execute("DROP VIEW IF EXISTS v_expensive_recursive_test")
            rw.commit()
        finally:
            rw.close()


def test_scores_dataset_month_only_date_to_includes_whole_month(client, sample_seed):
    """P2 回归：get_scores_dataset 传 date_to='YYYY-MM' 时必须包含当月全部按日与按月记录。"""
    from app.db import workspace_models as wm
    from app.db.models import SessionLocal

    db = SessionLocal()
    try:
        db.add_all([
            wm.ScoreFact(
                data_domain="homeroom",
                academic_year_id=sample_seed["ay_id"],
                exam_name="2099年11月月考",
                exam_date=None,
                source_exam_date="2099-11",
                exam_date_precision="month",
                class_ref_id=sample_seed["h6_id"],
                identity_id=sample_seed["s1_id"],
                subject="英语",
                score=91.0,
                source="synthetic-test",
            ),
            wm.ScoreFact(
                data_domain="homeroom",
                academic_year_id=sample_seed["ay_id"],
                exam_name="2099年12月月考",
                exam_date=date(2099, 12, 1),
                class_ref_id=sample_seed["h6_id"],
                identity_id=sample_seed["s1_id"],
                subject="英语",
                score=93.0,
                source="synthetic-test",
            ),
        ])
        db.commit()
    finally:
        db.close()

    # 同月起止 YYYY-MM：应包含 2099-11-06（按日）和 2099-11（按月），排除 2099-12-01
    nov = _mcp_payload(
        client,
        "get_scores_dataset",
        {"date_from": "2099-11", "date_to": "2099-11"},
        req_id=76,
    )
    exam_names = {r["exam_name"] for r in nov["rows"]}
    assert "2099期中" in exam_names
    assert "2099年11月月考" in exam_names
    assert "2099年12月月考" not in exam_names

    # 非法月份返回明确参数错误
    bad = _mcp_error(
        client,
        "get_scores_dataset",
        {"date_to": "2099-13"},
        req_id=77,
    )
    assert bad["error"] == "invalid_param"


def test_slow_mcp_query_does_not_block_event_loop(mcp_app, sample_seed, monkeypatch):
    """P2 回归：MCP 同步数据库调用在独立有界线程池执行，慢查询期间普通 FastAPI 接口仍可及时响应。"""
    import asyncio
    import threading
    import time

    import httpx

    import app.mcp.server as mcp_server_mod

    started_evt = threading.Event()
    worker_threads: list[str] = []

    def slow_catalog(policy, args):
        worker_threads.append(threading.current_thread().name)
        started_evt.set()
        time.sleep(0.35)
        return mcp_server_mod.build_data_catalog(policy)

    orig_spec = mcp_server_mod.TOOL_BY_NAME["get_data_catalog"]
    slow_spec = mcp_server_mod.DataToolSpec(
        name=orig_spec.name,
        description=orig_spec.description,
        input_schema=orig_spec.input_schema,
        handler=slow_catalog,
    )
    monkeypatch.setitem(mcp_server_mod.TOOL_BY_NAME, "get_data_catalog", slow_spec)

    async def _run_concurrent():
        async with mcp_app.router.lifespan_context(mcp_app):
            transport = httpx.ASGITransport(app=mcp_app)
            async with httpx.AsyncClient(transport=transport, base_url="http://localhost:8000") as ac:
                mcp_task = asyncio.create_task(
                    ac.post(
                        "/mcp/",
                        json={
                            "jsonrpc": "2.0",
                            "id": 90,
                            "method": "tools/call",
                            "params": {"name": "get_data_catalog", "arguments": {}},
                        },
                        headers=_auth_headers(),
                    )
                )
                # 等待慢查询进入工作线程
                for _ in range(50):
                    if started_evt.is_set():
                        break
                    await asyncio.sleep(0.01)
                assert started_evt.is_set(), "MCP 慢查询未启动"

                t0 = time.monotonic()
                health_resp = await ac.get("/api/health")
                health_elapsed = time.monotonic() - t0

                mcp_resp = await mcp_task
                return health_resp, health_elapsed, mcp_resp

    health_resp, health_elapsed, mcp_resp = asyncio.run(_run_concurrent())
    assert health_resp.status_code == 200
    assert health_resp.json()["ok"] is True
    assert mcp_resp.status_code == 200
    assert not mcp_resp.json()["result"].get("isError")
    # 慢查询耗时 0.35s，/api/health 应在事件循环未被阻塞的情况下迅速返回
    assert health_elapsed < 0.2, f"/api/health 被 MCP 慢查询阻塞了 {health_elapsed:.3f}s"
    assert worker_threads and worker_threads[0].startswith("mcp-db")


def test_official_benchmarks_pagination_520_rows_and_all_mode_meta(client, sample_seed):
    """第二轮 P2 回归：520 条（26 场 × 20 班）官方班级均分可通过两页 500 + 20 完整无重复取回，
    且单类模式与 all 模式均准确汇报 total_count / truncated / next_offset / pagination。"""
    from app.db import workspace_models as wm
    from app.db.models import SessionLocal

    inserted_ids: list[int] = []
    db = SessionLocal()
    try:
        objs = []
        for exam_idx in range(1, 27):
            month = 1 + (exam_idx - 1) // 3
            day = 1 + ((exam_idx - 1) % 3) * 8
            for class_num in range(1, 21):
                objs.append(
                    wm.WorkspaceClassAverage(
                        data_domain="homeroom",
                        academic_year_id=sample_seed["ay_id"],
                        exam_name=f"2099模拟考{exam_idx:02d}",
                        exam_date=date(2099, month, day),
                        grade=2,
                        class_type="平行",
                        class_num=class_num,
                        subject_averages={"语文": 80.0 + class_num * 0.1},
                        total_averages={"主三门": 240.0 + class_num},
                        source="synthetic-pagination",
                    )
                )
        db.add_all(objs)
        db.commit()
        inserted_ids = [o.id for o in objs]
    finally:
        db.close()

    try:
        page1 = _mcp_payload(
            client,
            "get_official_benchmarks_dataset",
            {"benchmark_type": "class_averages"},
            req_id=91,
        )
        assert page1["total_count"] == 520
        assert page1["row_count"] == 500
        assert page1["limit"] == 500
        assert page1["offset"] == 0
        assert page1["truncated"] is True
        assert page1["next_offset"] == 500
        assert page1["pagination"]["class_averages"]["total_count"] == 520
        assert page1["pagination"]["class_averages"]["truncated"] is True

        page2 = _mcp_payload(
            client,
            "get_official_benchmarks_dataset",
            {"benchmark_type": "class_averages", "offset": page1["next_offset"]},
            req_id=92,
        )
        assert page2["total_count"] == 520
        assert page2["row_count"] == 20
        assert page2["offset"] == 500
        assert page2["truncated"] is False
        assert page2["next_offset"] is None

        ids1 = [r["id"] for r in page1["class_averages"]]
        ids2 = [r["id"] for r in page2["class_averages"]]
        assert len(ids1) == 500 and len(ids2) == 20
        assert len(set(ids1) & set(ids2)) == 0
        assert set(ids1) | set(ids2) == set(inserted_ids)

        # all 模式下同样汇报各分区的分页截断状态与说明
        all_res = _mcp_payload(
            client,
            "get_official_benchmarks_dataset",
            {"benchmark_type": "all"},
            req_id=93,
        )
        assert all_res["truncated"] is True
        assert all_res["pagination"]["class_averages"] == {
            "total_count": 520,
            "row_count": 500,
            "limit": 500,
            "offset": 0,
            "truncated": True,
            "next_offset": 500,
        }
        assert "pagination_note" in all_res
    finally:
        db = SessionLocal()
        try:
            db.query(wm.WorkspaceClassAverage).filter(
                wm.WorkspaceClassAverage.source == "synthetic-pagination"
            ).delete(synchronize_session=False)
            db.commit()
        finally:
            db.close()


def test_describe_schema_samples_respect_global_max_rows(client, sample_seed, monkeypatch):
    """第二轮 P3 回归：MCP_MAX_ROWS=1 时，describe_schema(include_samples=True) 无论默认还是
    显式传入更大 sample_limit，样本行数均不超过 MCP_MAX_ROWS。"""
    monkeypatch.setenv("MCP_MAX_ROWS", "1")

    default_res = _mcp_payload(
        client,
        "describe_schema",
        {"tables": ["ws_student_identity"], "include_samples": True},
        req_id=94,
    )
    tbl_default = default_res["tables"][0]
    assert tbl_default["row_count"] == 2
    assert len(tbl_default["sample_rows"]) == 1

    explicit_res = _mcp_payload(
        client,
        "describe_schema",
        {"tables": ["ws_student_identity"], "include_samples": True, "sample_limit": 5},
        req_id=95,
    )
    tbl_explicit = explicit_res["tables"][0]
    assert tbl_explicit["row_count"] == 2
    assert len(tbl_explicit["sample_rows"]) == 1


# ─────────────────────── 可选数据策略裁剪 ───────────────────────


def test_policy_exclude_notes_legacy_and_single_domain(client, sample_seed, monkeypatch):
    # 1. MCP_EXCLUDE_NOTES=true：笔记数据集 + SQL 同时拦截
    monkeypatch.setenv("MCP_EXCLUDE_NOTES", "true")
    assert _mcp_error(client, "get_notes_and_interventions_dataset", {}, req_id=80)["error"] == "notes_excluded_by_policy"
    assert (
        _mcp_error(client, "execute_readonly_sql", {"sql": "SELECT * FROM ws_student_note"}, req_id=81)["error"]
        == "readonly_violation"
    )
    monkeypatch.delenv("MCP_EXCLUDE_NOTES", raising=False)

    # 2. 默认隐藏 legacy 表，但目录提示有数据的遗留表；开启后可见可查
    cat_default = _mcp_payload(client, "get_data_catalog", {}, req_id=82)
    assert any(t["name"] == "exam" for t in cat_default["hidden_legacy_tables_with_data"])
    monkeypatch.setenv("MCP_INCLUDE_LEGACY_TABLES", "true")
    legacy_q = _mcp_payload(client, "query_table", {"table": "exam"}, req_id=83)
    assert legacy_q["total_count"] == 1
    monkeypatch.delenv("MCP_INCLUDE_LEGACY_TABLES", raising=False)

    # 3. MCP_ALLOWED_DOMAINS=teaching：收窄单域时拒绝 homeroom 请求且关闭自由 SQL
    monkeypatch.setenv("MCP_ALLOWED_DOMAINS", "teaching")
    assert (
        _mcp_error(client, "get_scores_dataset", {"data_domain": "homeroom"}, req_id=84)["error"]
        == "domain_not_allowed"
    )
    assert (
        _mcp_error(client, "execute_readonly_sql", {"sql": "SELECT 1"}, req_id=85)["error"]
        == "sql_disabled_in_restricted_domain"
    )
    monkeypatch.delenv("MCP_ALLOWED_DOMAINS", raising=False)


# ─────────────────────── 本地 stdio 入口（无需 Bearer Token） ───────────────────────


def test_stdio_cli_works_without_bearer_token(monkeypatch, sample_seed):
    from app.mcp.cli import parse_args
    from app.mcp.config import resolve_db_path
    from app.mcp.server import build_mcp_server

    monkeypatch.delenv("MCP_BEARER_TOKEN", raising=False)
    monkeypatch.delenv("MCP_ENABLED", raising=False)
    db_path = resolve_db_path()
    ns = parse_args(["--db-path", db_path])
    assert ns.db_path == db_path

    server = build_mcp_server(explicit_db_path=ns.db_path)
    assert server.name == "grade-analysis-data-mcp"


# ─────────────── 保留既有非 MCP 防回归守卫 ───────────────


def test_legacy_chat_endpoints_offline(mcp_app, monkeypatch):
    _clear_proxy_env(monkeypatch)
    with TestClient(mcp_app) as c:
        assert c.get("/api/chat/config").status_code == 404
        assert c.post("/api/chat", json={"messages": [], "context": {}}).status_code == 404


def test_public_tools_exactly_registry_projection():
    from app.chat.tools import TOOLS, TOOL_REGISTRY

    assert len(TOOL_REGISTRY) == 20
    assert len(TOOLS) == 20
    expected = [
        {
            "name": e["name"],
            "description": e["description"],
            "input_schema": e["input_schema"],
        }
        for e in TOOL_REGISTRY
    ]
    assert TOOLS == expected
    assert [t["name"] for t in TOOLS] == list(LEGACY_TOOL_ORDER)
    for entry in TOOL_REGISTRY:
        assert entry["read_only"] is True
