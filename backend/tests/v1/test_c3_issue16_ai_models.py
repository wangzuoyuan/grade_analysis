"""C3 / Issue #16：AI 模型连接管理与按用途选取（契约 p6-ai-mcp.md §3 v3）。

覆盖验收三条：
- 旧配置原样启动能聊天（无绑定连接 → chat 解析回退环境配置）；无密钥也能
  进入设置（GET /ai-models 空态 200）；切换解析模型（paper_parse 换绑）不影
  响对话（chat 解析不变）。
- 双协议（anthropic/openai）能力实测模拟：成功、超时、限流、仅文字（图像
  被拒）、无效 JSON、停用、回退；解析失败绝不把材料转发另一家（paper_parse
  绑定不可用时解析 None，不回退 chat 绑定；失败也只记本连接 detail）。
- 假密钥全链路验证：列表/详情只回掩码不回原文；测试端点 detail 脱敏；
  编辑留空 = 保持不变；import-env 导入后 chat 绑定生效且可恢复（解绑回退）。

全部用替身 SDK 与假密钥，不触网、无真实付费调用。
"""

import json
from types import SimpleNamespace

import pytest

ENDPOINT = "/api/v1/ai-models"
FAKE_KEY_A = "sk-fake-secret-key-aaaa-1234"
FAKE_KEY_B = "sk-fake-secret-key-bbbb-5678"


@pytest.fixture(autouse=True)
def _clean_env_config(monkeypatch):
    """隔离真实 backend/.env：涉及环境回退的路径一律走合成配置。

    resolve_model_config 的 env 回退在 app.chat.config 命名空间内调用
    get_chat_config；ai_models 的 env_fallback / import-env 用的是模块级
    导入的同一函数的两个名字——两个名字都 patch 才稳定。"""
    monkeypatch.setattr(
        "app.chat.config.get_chat_config",
        lambda env_file=None: SimpleNamespace(
            provider="anthropic",
            api_key="",
            base_url="",
            model="claude-env-model",
            max_tokens=16384,
            is_configured=False,
        ),
    )
    monkeypatch.setattr(
        "app.api.ai_models.get_chat_config",
        lambda: SimpleNamespace(
            provider="anthropic",
            api_key="",
            base_url="",
            model="claude-env-model",
            max_tokens=16384,
            is_configured=False,
        ),
    )


# 模块内测试共享同一 isolated schema：名称必须逐次唯一（重名校验 422）
_NAME_SEQ = iter(range(1, 10000))


def _create(client, name=None, provider="anthropic", api_key=FAKE_KEY_A,
            model="claude-test", base_url="", max_tokens=None):
    if name is None:
        name = f"连接{next(_NAME_SEQ)}"
    body = {
        "name": name,
        "provider": provider,
        "base_url": base_url,
        "api_key": api_key,
        "model": model,
        "remark": "合成测试连接",
    }
    if max_tokens is not None:
        body["max_tokens"] = max_tokens
    return client.post(ENDPOINT, json=body)


# ────────────────────── 空态与设置页可用性 ──────────────────────


def test_overview_empty_without_any_key(client):
    """无密钥也能进入设置：空连接 + 四用途未配置 + 环境回退不可用。"""
    r = client.get(ENDPOINT)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["connections"] == []
    assert [p["purpose"] for p in body["purposes"]] == [
        "chat", "paper_parse", "homework_link", "report",
    ]
    for p in body["purposes"]:
        assert p["resolvable"] is False
        assert p["source"] == "none"
    assert body["env_fallback"]["available"] is False


def test_overview_masks_env_fallback(client, monkeypatch):
    """环境配置已生效时，env_fallback 只回掩码，不回显原文密钥。"""
    monkeypatch.setattr(
        "app.api.ai_models.get_chat_config",
        lambda: SimpleNamespace(
            provider="anthropic", api_key=FAKE_KEY_A, base_url="https://gw.example",
            model="claude-env-model", max_tokens=16384, is_configured=True,
        ),
    )
    body = client.get(ENDPOINT).json()
    assert body["env_fallback"]["available"] is True
    assert body["env_fallback"]["api_key_set"] is True
    assert FAKE_KEY_A not in json.dumps(body)
    assert body["env_fallback"]["api_key_masked"].endswith("1234")
    assert "***" in body["env_fallback"]["api_key_masked"]


# ────────────────────── 解析链：env 回退 / db 优先 / 不跨家回退 ──────────────────────


def _resolve(purpose="chat", db=None):
    from app.chat.config import resolve_model_config

    return resolve_model_config(purpose, db)


def _db_session():
    from app.db.models import SessionLocal

    return SessionLocal()


def test_chat_falls_back_to_env_when_no_binding(client, monkeypatch):
    """旧配置原样启动能聊天：无绑定连接 → chat 解析走环境配置。"""
    monkeypatch.setattr(
        "app.chat.config.get_chat_config",
        lambda env_file=None: SimpleNamespace(
            provider="openai", api_key=FAKE_KEY_A, base_url="https://gw.example/v1",
            model="gpt-env-model", max_tokens=16384, is_configured=True,
        ),
    )
    config = _resolve("chat")
    assert config is not None
    assert (config.provider, config.model) == ("openai", "gpt-env-model")
    # 其他用途不吃环境回退
    assert _resolve("paper_parse") is None
    assert _resolve("homework_link") is None


def test_db_binding_overrides_env_for_chat(client, monkeypatch):
    """绑定生效后 chat 解析走 db 连接（导入/绑定即迁移为默认对话配置）。"""
    monkeypatch.setattr(
        "app.chat.config.get_chat_config",
        lambda env_file=None: SimpleNamespace(
            provider="anthropic", api_key=FAKE_KEY_A, base_url="",
            model="claude-env-model", max_tokens=16384, is_configured=True,
        ),
    )
    row = _create(client, name="绑定优先", provider="openai", model="gpt-db-model").json()
    client.put(f"{ENDPOINT}/purposes/chat", json={"connection_id": row["id"]})
    config = _resolve("chat", _db_session())
    assert config is not None
    assert (config.provider, config.model) == ("openai", "gpt-db-model")


def test_switching_parse_model_does_not_touch_chat(client):
    """切换解析模型不影响对话：paper_parse 换绑前后 chat 解析逐字段不变。"""
    a = _create(client, name="对话模型", model="claude-chat").json()
    b = _create(client, name="解析模型", provider="openai", model="gpt-parse").json()
    client.put(f"{ENDPOINT}/purposes/chat", json={"connection_id": a["id"]})
    client.put(f"{ENDPOINT}/purposes/paper_parse", json={"connection_id": b["id"]})
    db = _db_session()
    before = _resolve("chat", db)
    client.put(f"{ENDPOINT}/purposes/paper_parse", json={"connection_id": a["id"]})
    after = _resolve("chat", db)
    assert (before.provider, before.model, before.api_key) == (
        after.provider, after.model, after.api_key,
    )
    assert _resolve("paper_parse", db).model == "claude-chat"
    db.close()


def test_unusable_binding_never_falls_over_to_another_connection(client):
    """失败不把材料转发另一家：paper_parse 绑定连接停用 → 解析 None；
    绝不回退到 chat 的连接（哪怕该连接可用）。"""
    a = _create(client, name="可用对话模型", model="claude-ok").json()
    b = _create(client, name="停用的解析模型", model="claude-parse").json()
    client.put(f"{ENDPOINT}/purposes/chat", json={"connection_id": a["id"]})
    client.put(f"{ENDPOINT}/purposes/paper_parse", json={"connection_id": b["id"]})
    client.post(f"{ENDPOINT}/{b['id']}/enabled", json={"enabled": False})
    db = _db_session()
    assert _resolve("paper_parse", db) is None  # 不换家
    assert _resolve("chat", db) is not None  # chat 自身绑定不受影响
    db.close()


def test_disabled_connection_recovers_after_reenable(client):
    """停用 → 用途不可用；恢复 → 绑定立即重新生效（停用/恢复闭环）。"""
    a = _create(client, model="claude-x").json()
    client.put(f"{ENDPOINT}/purposes/report", json={"connection_id": a["id"]})
    db = _db_session()
    assert _resolve("report", db).model == "claude-x"
    client.post(f"{ENDPOINT}/{a['id']}/enabled", json={"enabled": False})
    assert _resolve("report", db) is None
    client.post(f"{ENDPOINT}/{a['id']}/enabled", json={"enabled": True})
    assert _resolve("report", db).model == "claude-x"
    db.close()


def test_unbind_chat_restores_env_fallback(client, monkeypatch):
    """恢复语义：解绑 chat 后回到环境回退（不残留半绑定）。"""
    monkeypatch.setattr(
        "app.chat.config.get_chat_config",
        lambda env_file=None: SimpleNamespace(
            provider="anthropic", api_key=FAKE_KEY_A, base_url="",
            model="claude-env-model", max_tokens=16384, is_configured=True,
        ),
    )
    row = _create(client, model="claude-db").json()
    client.put(f"{ENDPOINT}/purposes/chat", json={"connection_id": row["id"]})
    assert _resolve("chat", _db_session()).model == "claude-db"
    r = client.put(f"{ENDPOINT}/purposes/chat", json={"connection_id": None})
    assert r.status_code == 200
    assert r.json()["connection_id"] is None
    assert _resolve("chat", _db_session()).model == "claude-env-model"


def test_homework_link_default_closed(client):
    """作业关联默认关闭：无绑定行 → 不解析、不承诺启用。"""
    p = next(p for p in client.get(ENDPOINT).json()["purposes"] if p["purpose"] == "homework_link")
    assert p["resolvable"] is False and p["connection_id"] is None


# ────────────────────── 密钥仅后端保存 ──────────────────────


def test_create_and_list_mask_secret(client):
    """列表/详情只回掩码与 api_key_set；响应任何位置不含密钥原文。"""
    r = _create(client)
    assert r.status_code == 200, r.text
    row = r.json()
    assert row["api_key_set"] is True
    assert FAKE_KEY_A not in json.dumps(row)
    assert row["api_key_masked"].startswith("sk-")
    assert row["api_key_masked"].endswith("1234")
    assert "***" in row["api_key_masked"]
    body = client.get(ENDPOINT).json()
    assert FAKE_KEY_A not in json.dumps(body)


def test_update_keeps_secret_when_blank(client):
    """编辑密钥留空 = 保持不变（绝不因编辑丢密钥）；显式新值 = 替换。"""
    row = _create(client).json()
    r = client.put(f"{ENDPOINT}/{row['id']}", json={"model": "claude-new"})
    updated = r.json()
    assert updated["api_key_set"] is True
    assert updated["api_key_masked"] == row["api_key_masked"]  # 密钥未动
    r2 = client.put(f"{ENDPOINT}/{row['id']}", json={"api_key": FAKE_KEY_B})
    assert r2.json()["api_key_masked"].endswith("5678")
    assert FAKE_KEY_B not in json.dumps(r2.json())


def test_update_clears_secret_with_empty_string(client):
    """显式空串 = 清空密钥（用途解析随之不可用）。"""
    row = _create(client).json()
    client.put(f"{ENDPOINT}/{row['id']}", json={"api_key": ""})
    updated = client.put(f"{ENDPOINT}/{row['id']}", json={"remark": "x"}).json()
    assert updated["api_key_set"] is False
    assert updated["api_key_masked"] == ""
    db = _db_session()
    client.put(f"{ENDPOINT}/purposes/chat", json={"connection_id": row["id"]})
    assert _resolve("chat", db) is None  # 无密钥连接不参与解析
    db.close()


# ────────────────────── 新增 / 编辑 / 删除检查 / 校验 ──────────────────────


def test_create_validates_provider_and_duplicate_name(client):
    assert client.post(ENDPOINT, json={"name": "x", "provider": "gemini", "model": "m"}).status_code == 422
    assert _create(client, name="重名").status_code == 200
    assert _create(client, name="重名").status_code == 422


def test_delete_checks_purpose_binding(client):
    """删除检查：被用途绑定 → 400 且列出用途；解绑后可删。"""
    row = _create(client).json()
    client.put(f"{ENDPOINT}/purposes/chat", json={"connection_id": row["id"]})
    r = client.delete(f"{ENDPOINT}/{row['id']}")
    assert r.status_code == 409
    assert r.json()["error"] == "ai_connection_in_use"
    assert "对话助手" in r.json()["detail"]
    client.put(f"{ENDPOINT}/purposes/chat", json={"connection_id": None})
    assert client.delete(f"{ENDPOINT}/{row['id']}").json()["deleted"] is True


def test_unknown_purpose_and_missing_connection(client):
    assert client.put(f"{ENDPOINT}/purposes/unknown", json={"connection_id": None}).status_code == 422
    assert client.get(f"{ENDPOINT}/purposes/unknown/status").status_code == 422
    assert client.put(f"{ENDPOINT}/purposes/chat", json={"connection_id": 999}).status_code == 404
    assert client.put(f"{ENDPOINT}/999", json={"model": "x"}).status_code == 404


# ────────────────────── 能力实测：双协议模拟 ──────────────────────


class _FakeAnthropic:
    """anthropic.Anthropic 替身：按 capability 编排结果/异常。"""

    behavior: dict = {}

    def __init__(self, api_key=None, base_url=None, timeout=None):
        self.api_key = api_key

    class _Text:
        type = "text"
        text = "OK"

    class _ToolUse:
        type = "tool_use"
        input = {"value": "ok"}

    class _Message:
        def __init__(self, blocks, stop_reason="end_turn"):
            self.content = blocks
            self.stop_reason = stop_reason

    class _Messages:
        def create(self, **kwargs):
            cap = _FakeAnthropic.behavior.get("capability")
            fail = _FakeAnthropic.behavior.get("fail")
            if fail is not None:
                raise fail
            if cap == "text":
                return _FakeAnthropic._Message([_FakeAnthropic._Text()])
            if cap == "image":
                return _FakeAnthropic._Message([_FakeAnthropic._Text()])
            return _FakeAnthropic._Message([_FakeAnthropic._ToolUse()])

    messages = _Messages()


class _FakeOpenAICompletions:
    def create(self, **kwargs):
        cap = _FakeAnthropic.behavior.get("capability")
        fail = _FakeAnthropic.behavior.get("fail")
        if fail is not None:
            raise fail
        content = {"text": "OK", "image": "是", "structured": '{"value": "ok"}'}[cap]
        choice = SimpleNamespace(message=SimpleNamespace(content=content), finish_reason="stop")
        return SimpleNamespace(choices=[choice])


class _FakeOpenAI:
    def __init__(self, api_key=None, base_url=None, timeout=None):
        self.api_key = api_key

    chat = SimpleNamespace(completions=_FakeOpenAICompletions())


@pytest.fixture()
def fake_sdk(monkeypatch):
    """把两个 SDK 的同步客户端换成替身（能力实测路径不触网）。"""
    import anthropic
    import openai

    monkeypatch.setattr(anthropic, "Anthropic", _FakeAnthropic)
    monkeypatch.setattr(openai, "OpenAI", _FakeOpenAI)
    return _FakeAnthropic.behavior


def test_capability_text_image_structured_ok_both_providers(client, fake_sdk):
    """两协议三能力各实测成功 → abilities 记 ok；响应不含密钥原文。"""
    for provider, model in (("anthropic", "claude-t"), ("openai", "gpt-t")):
        row = _create(client, name=f"{provider}-ok", provider=provider,
                      model=model, api_key=FAKE_KEY_B).json()
        for capability in ("text", "image", "structured"):
            fake_sdk.clear()
            fake_sdk["capability"] = capability
            r = client.post(f"{ENDPOINT}/{row['id']}/test", json={"capability": capability})
            assert r.status_code == 200, r.text
            body = r.json()
            assert body["status"] == "ok", body
            assert FAKE_KEY_B not in json.dumps(body)
            abilities = body["abilities"][capability]
            assert abilities["status"] == "ok"
            assert abilities["tested_at"]
        overview = client.get(ENDPOINT).json()
        conn = next(c for c in overview["connections"] if c["id"] == row["id"])
        assert all(conn["abilities"][k]["status"] == "ok" for k in ("text", "image", "structured"))


def test_capability_failures_recorded_and_never_rerouted(client, fake_sdk):
    """超时 / 限流 / 仅文字（图像被拒）：如实记 failed，不改测另一家，
    detail 不含密钥原文（假密钥脱敏）。"""
    row = _create(client).json()
    cases = [
        ("text", RuntimeError("connection timed out after 30s")),
        ("image", RuntimeError("400 image input not supported by this model")),
        ("structured", RuntimeError("429 rate limited, retry later")),
    ]
    for capability, exc in cases:
        fake_sdk.clear()
        fake_sdk["capability"] = capability
        fake_sdk["fail"] = exc
        r = client.post(f"{ENDPOINT}/{row['id']}/test", json={"capability": capability})
        body = r.json()
        assert body["status"] == "failed"
        assert "timed out" in body["detail"] or "not supported" in body["detail"] or "429" in body["detail"]
    overview = client.get(ENDPOINT).json()
    conn = next(c for c in overview["connections"] if c["id"] == row["id"])
    assert conn["abilities"]["text"]["status"] == "failed"
    assert conn["abilities"]["image"]["status"] == "failed"
    assert conn["abilities"]["structured"]["status"] == "failed"
    assert FAKE_KEY_A not in json.dumps(conn)


def test_capability_invalid_json_for_openai_structured(client, fake_sdk):
    """无效 JSON：OpenAI response_format 下模型仍回非法文本 → 如实记 failed。"""
    row = _create(client, name="openai-bad-json", provider="openai",
                  model="gpt-bad", api_key=FAKE_KEY_B).json()
    fake_sdk.clear()
    fake_sdk["capability"] = "structured"

    class _Bad:
        def create(self, **kwargs):
            choice = SimpleNamespace(message=SimpleNamespace(content="这不是JSON"), finish_reason="stop")
            return SimpleNamespace(choices=[choice])

    import openai
    monkey_openai = _Bad()
    # 直接替换 completions 行为（同一 fixture 的客户端工厂已替换）
    _FakeOpenAI.chat = SimpleNamespace(completions=monkey_openai)
    try:
        body = client.post(f"{ENDPOINT}/{row['id']}/test", json={"capability": "structured"}).json()
    finally:
        _FakeOpenAI.chat = SimpleNamespace(completions=_FakeOpenAICompletions())
    assert body["status"] == "failed"
    assert "JSON" in body["detail"]


def test_capability_rejected_for_disabled_and_missing_key(client, fake_sdk):
    """停用连接测试 → 400；无密钥连接测试 → 400（不发起任何调用）。"""
    row = _create(client, name="停用后测", api_key="").json()
    assert client.post(f"{ENDPOINT}/{row['id']}/test", json={"capability": "text"}).status_code == 422
    client.post(f"{ENDPOINT}/{row['id']}/enabled", json={"enabled": False})
    r = client.post(f"{ENDPOINT}/{row['id']}/test", json={"capability": "text"})
    assert r.status_code == 422
    assert "停用" in r.json()["detail"]
    assert client.post(f"{ENDPOINT}/{row['id']}/test", json={"capability": "magic"}).status_code == 422


def test_image_verified_gate(client, fake_sdk):
    """未验证图像能力时不承诺处理试卷：image_verified 只有 image=ok 才 true。"""
    row = _create(client, name="图像门", model="claude-img").json()
    client.put(f"{ENDPOINT}/purposes/paper_parse", json={"connection_id": row["id"]})
    status = client.get(f"{ENDPOINT}/purposes/paper_parse/status").json()
    assert status["configured"] is True and status["image_verified"] is False
    fake_sdk.clear()
    fake_sdk["capability"] = "image"
    assert client.post(f"{ENDPOINT}/{row['id']}/test", json={"capability": "image"}).json()["status"] == "ok"
    status = client.get(f"{ENDPOINT}/purposes/paper_parse/status").json()
    assert status["image_verified"] is True


def test_config_change_invalidates_ability_results(client, fake_sdk):
    """审核 P1：provider/base_url/api_key/model 任一实际变化后，旧能力
    结果失效（untested），新模型绝不沿用旧模型的图像结论；仅改名称
    保留状态；改回原配置后按指纹匹配恢复旧结果。"""
    row = _create(client, name="指纹回归", model="claude-img", api_key=FAKE_KEY_A).json()
    client.put(f"{ENDPOINT}/purposes/paper_parse", json={"connection_id": row["id"]})
    fake_sdk.clear()
    fake_sdk["capability"] = "image"
    assert client.post(f"{ENDPOINT}/{row['id']}/test", json={"capability": "image"}).json()["status"] == "ok"

    # 1) 仅改名称/备注：指纹不变，状态保留
    client.put(f"{ENDPOINT}/{row['id']}", json={"name": "指纹回归-改名", "remark": "仅改名"})
    conn = next(c for c in client.get(ENDPOINT).json()["connections"] if c["id"] == row["id"])
    assert conn["abilities"]["image"]["status"] == "ok"
    status = client.get(f"{ENDPOINT}/purposes/paper_parse/status").json()
    assert status["image_verified"] is True

    # 2) 换模型（审核复现场景）：abilities 失效为 untested、image_verified=false，
    #    status 已是新 model——下游不再把未测模型当作已验证
    updated = client.put(f"{ENDPOINT}/{row['id']}", json={"model": "claude-other"}).json()
    assert updated["model"] == "claude-other"
    assert updated["abilities"]["image"]["status"] == "untested"
    assert "配置已变更" in updated["abilities"]["image"]["detail"]
    status = client.get(f"{ENDPOINT}/purposes/paper_parse/status").json()
    assert status["model"] == "claude-other"
    assert status["image_verified"] is False
    assert status["abilities"]["image"]["status"] == "untested"

    # 3) 换 api_key 同样失效（凭据实际变化）
    client.put(f"{ENDPOINT}/{row['id']}", json={"api_key": FAKE_KEY_B})
    conn = next(c for c in client.get(ENDPOINT).json()["connections"] if c["id"] == row["id"])
    assert conn["abilities"]["image"]["status"] == "untested"

    # 4) 改回原配置（原 model + 原 api_key）：指纹匹配，旧结果恢复
    client.put(f"{ENDPOINT}/{row['id']}", json={"model": "claude-img", "api_key": FAKE_KEY_A})
    status = client.get(f"{ENDPOINT}/purposes/paper_parse/status").json()
    assert status["abilities"]["image"]["status"] == "ok"
    assert status["image_verified"] is True


def test_status_without_any_tested_ability(client):
    """旧数据（abilities_json 无指纹）/ 从未测试：一律按 untested 处理。
    绑定走 report 用途（不碰 chat 绑定状态，避免污染后续用例）。"""
    row = _create(client, name="从未测试").json()
    status = client.get(f"{ENDPOINT}/purposes/report/status").json()
    client.put(f"{ENDPOINT}/purposes/report", json={"connection_id": row["id"]})
    status = client.get(f"{ENDPOINT}/purposes/report/status").json()
    assert status["configured"] is True
    assert status["image_verified"] is False
    assert all(a["status"] == "untested" for a in status["abilities"].values())


# ────────────────────── import-env（迁移为默认对话配置） ──────────────────────


@pytest.fixture()
def env_with_key(monkeypatch):
    config = SimpleNamespace(
        provider="openai", api_key=FAKE_KEY_B, base_url="https://gw.example/v1",
        model="gpt-env-model", max_tokens=16384, is_configured=True,
    )
    monkeypatch.setattr("app.api.ai_models.get_chat_config", lambda: config)
    monkeypatch.setattr(
        "app.chat.config.get_chat_config",
        lambda env_file=None: config,
    )
    return config


def test_import_env_creates_connection_and_binds_chat(client, env_with_key):
    """迁移：环境配置导入为连接并绑定为默认对话配置；密钥掩码。"""
    r = client.post(f"{ENDPOINT}/import-env")
    assert r.status_code == 200, r.text
    row = r.json()
    assert row["name"] == "环境默认配置"
    assert (row["provider"], row["model"]) == ("openai", "gpt-env-model")
    assert row["api_key_set"] is True and FAKE_KEY_B not in json.dumps(row)
    db = _db_session()
    config = _resolve("chat", db)
    assert (config.provider, config.model) == ("openai", "gpt-env-model")
    db.close()


def test_import_env_repeated_names_and_no_overwrite(client, env_with_key):
    """重复导入不覆盖既有 chat 绑定；名称自动去重。"""
    first = client.post(f"{ENDPOINT}/import-env").json()
    other = _create(client, name="手工连接", model="claude-manual").json()
    client.put(f"{ENDPOINT}/purposes/chat", json={"connection_id": other["id"]})
    second = client.post(f"{ENDPOINT}/import-env").json()
    # 名称自动去重（模块内共享库，前面的测试可能已占用基础名）
    assert second["name"] != first["name"]
    assert second["name"].startswith("环境默认配置")
    assert first["id"] != second["id"]
    assert _resolve("chat", _db_session()).model == "claude-manual"  # 不覆盖显式绑定


def test_import_env_without_key_409(client):
    """环境未配置 → 409 workspace_not_configured（与聊天同款语义）。"""
    r = client.post(f"{ENDPOINT}/import-env")
    assert r.status_code == 409
    assert r.json()["error"] == "workspace_not_configured"
    assert "环境未配置" in r.json()["detail"]


def test_resolve_rejects_unknown_purpose():
    import pytest as _pytest

    from app.chat.config import resolve_model_config

    with _pytest.raises(ValueError):
        resolve_model_config("nope", None)
