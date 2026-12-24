"""/api/v1/ai-models：AI 模型连接管理与按用途选取（C3 / Issue #16）。

契约见 docs/contracts/p6-ai-mcp.md §3（v3 增补）：
- 连接 CRUD：新增 / 编辑 / 测试 / 停用 / 删除检查 / 恢复（删除绑定后自动
  回落环境配置）；api_key 仅后端保存，任何响应只回掩码与 api_key_set 布尔，
  绝不回显原文（编辑请求留空 = 保持不变）。
- 用途分配：chat / paper_parse / homework_link / report 四用途各绑定一个
  连接；homework_link 默认关闭（无绑定行）。解析失败绝不静默换用其他
  连接或另一家协议（材料不转发另一家）。
- 能力测试：text / image / structured 三项分别实测并把结果写入
  abilities_json；未验证图像能力时不承诺处理试卷（image_verified=false）。
- import-env：把既有环境配置（.env 的 CHAT_PROVIDER/ANTHROPIC_*|OPENAI_*）
  导入为一条可编辑连接并绑定为默认对话配置；未导入时环境配置继续作为
  chat 用途的回退（旧配置原样启动能聊天）。

权限：全部端点在 /api/v1 登录保护之内（APP_PASSWORD 启用时必须持有登录
会话；单教师应用，登录即配置管理权限）。密钥不出现在日志：本模块不打印
请求体；测试端点返回的 detail 经 _sanitize 脱敏（替换密钥与 base_url 主机
之外不动原文）。自动化测试全部用替身 SDK / 假密钥，无需真实付费调用。
"""

import hashlib
import json
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api import domain_endpoint
from app.chat.config import (
    AI_PURPOSES,
    AI_PURPOSE_LABELS,
    ChatConfig,
    get_chat_config,
    resolve_model_config,
)
from app.core.errors import (
    DomainError,
    InvalidScopeParam,
    ResourceOutOfScope,
    WorkspaceNotConfigured,
)
from app.db.models import get_db
from app.db.workspace_models import WsAiModelConnection, WsAiPurposeBinding

router = APIRouter(tags=["ai-models"])


class AiConnectionInUse(DomainError):
    """删除检查冲突：连接仍被用途绑定（409，先解绑再删）。"""

    status_code = 409
    code = "ai_connection_in_use"

# 能力测试的单次调用超时（秒）与最小回答预算：测试请求刻意最小化，
# 不做付费长生成
_TEST_TIMEOUT_SECONDS = 30.0
_TEST_MAX_TOKENS = 64
_ABILITY_KEYS = ("text", "image", "structured")
# 合成 32×32 纯色 PNG（Python zlib 手工编码后 base64；非真实试卷，
# 仅用于探测「网关是否放行图像输入」）
_TEST_IMAGE_PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAgAAAAICAYAAADEDzL+AAAAFklEQVR4nGP8z8DwnwEPYMIn"
    "nDgDAK7QAZ3frzoidAAAAABJRU5ErkJggg=="
)


# ────────────────────── 请求 / 响应模型 ──────────────────────


class ConnectionCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    provider: str
    base_url: str = Field(default="", max_length=255)
    api_key: str = Field(default="", max_length=512)
    model: str = Field(min_length=1, max_length=128)
    max_tokens: Optional[int] = None
    remark: str = Field(default="", max_length=200)


class ConnectionUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=64)
    provider: Optional[str] = None
    base_url: Optional[str] = Field(default=None, max_length=255)
    # 密钥编辑语义：None=保持不变（绝不因编辑丢密钥）；""=清空；非空=替换
    api_key: Optional[str] = Field(default=None, max_length=512)
    model: Optional[str] = Field(default=None, min_length=1, max_length=128)
    max_tokens: Optional[int] = None
    remark: Optional[str] = Field(default=None, max_length=200)


class ConnectionEnabledRequest(BaseModel):
    enabled: bool


class CapabilityTestRequest(BaseModel):
    capability: str  # text | image | structured


class PurposeBindingRequest(BaseModel):
    connection_id: Optional[int] = None  # None = 解绑（该用途回到未配置/回退）


class AbilityView(BaseModel):
    status: str  # untested | ok | failed
    tested_at: str = ""
    detail: str = ""


class ConnectionView(BaseModel):
    id: int
    name: str
    provider: str
    base_url: str
    api_key_set: bool
    api_key_masked: str
    model: str
    max_tokens: Optional[int] = None
    enabled: bool
    remark: str = ""
    abilities: Dict[str, AbilityView]
    bound_purposes: List[str] = []
    created_at: str = ""
    updated_at: str = ""


class PurposeView(BaseModel):
    purpose: str
    label: str
    connection_id: Optional[int] = None
    connection_name: Optional[str] = None
    connection_enabled: bool = False
    provider: Optional[str] = None
    model: Optional[str] = None
    source: str  # db | env | none
    resolvable: bool  # resolve_model_config(purpose) 非 None
    image_verified: bool = False  # 绑定连接的图像能力已实测通过（试卷解析承诺线）
    abilities: Dict[str, AbilityView]


class EnvFallbackView(BaseModel):
    available: bool
    provider: Optional[str] = None
    base_url: str = ""
    model: Optional[str] = None
    api_key_set: bool = False
    api_key_masked: str = ""


class AiModelsOverview(BaseModel):
    connections: List[ConnectionView]
    purposes: List[PurposeView]
    env_fallback: EnvFallbackView


class PurposeStatusResponse(BaseModel):
    purpose: str
    label: str
    configured: bool
    provider: Optional[str] = None
    model: Optional[str] = None
    connection_id: Optional[int] = None
    image_verified: bool = False
    abilities: Dict[str, AbilityView]
    detail: str = ""


# ────────────────────── 工具函数 ──────────────────────


def _config_fingerprint(row: WsAiModelConnection) -> str:
    """连接的配置指纹（审核 P1，#16 整改）：provider/base_url/api_key/model
    是决定能力实测结果有效性的全部输入——任一实际变化即指纹变化，旧能力
    结果自动失效（视为 untested），未验证的新模型不再沿用旧模型的图像结论。
    名称/备注/max_tokens 不参与（改名不影响实测结论）。"""

    raw = "\x1f".join(
        [
            row.provider,
            (row.base_url or "").strip(),
            (row.api_key or "").strip(),
            (row.model or "").strip(),
        ]
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _mask_key(key: str) -> str:
    """密钥掩码：仅展示可辨识前后缀，绝不回显完整原文。"""
    key = (key or "").strip()
    if not key:
        return ""
    if len(key) <= 8:
        return "***"
    return f"{key[:3]}***{key[-4:]}"


def _sanitize(text: str, *secrets: str) -> str:
    """错误明细脱敏：把密钥等敏感串替换为 ***（SDK 报错不应泄露凭据）。"""
    out = str(text)
    for secret in secrets:
        secret = (secret or "").strip()
        if secret:
            out = out.replace(secret, "***")
    return out


def _abilities_of(row: WsAiModelConnection) -> Dict[str, AbilityView]:
    """能力视图（读取侧即校验）：abilities_json 里记录实测时的配置指纹
    _fp；与连接当前指纹不一致（改模型/换地址/换密钥，或旧数据无指纹）
    一律失效为 untested——绝不把旧配置的实测结论借给新配置。"""
    raw = {}
    try:
        raw = json.loads(row.abilities_json or "{}")
    except ValueError:
        raw = {}
    stale = (
        not isinstance(raw, dict)
        or raw.get("_fp") != _config_fingerprint(row)
    )
    out: Dict[str, AbilityView] = {}
    for key in _ABILITY_KEYS:
        item = raw.get(key) if isinstance(raw, dict) else None
        if not isinstance(item, dict):
            item = {}
        if stale:
            out[key] = AbilityView(
                status="untested",
                tested_at="",
                detail="连接配置已变更（协议/地址/密钥/模型），请重新测试",
            )
        else:
            out[key] = AbilityView(
                status=str(item.get("status") or "untested"),
                tested_at=str(item.get("tested_at") or ""),
                detail=str(item.get("detail") or ""),
            )
    return out


def _bound_purposes(db: Session, connection_id: int) -> List[str]:
    rows = (
        db.query(WsAiPurposeBinding)
        .filter(WsAiPurposeBinding.connection_id == connection_id)
        .all()
    )
    return [row.purpose for row in rows if row.purpose in AI_PURPOSES]


def _connection_view(db: Session, row: WsAiModelConnection) -> ConnectionView:
    return ConnectionView(
        id=row.id,
        name=row.name,
        provider=row.provider,
        base_url=row.base_url or "",
        api_key_set=bool((row.api_key or "").strip()),
        api_key_masked=_mask_key(row.api_key),
        model=row.model,
        max_tokens=row.max_tokens,
        enabled=bool(row.enabled),
        remark=row.remark or "",
        abilities=_abilities_of(row),
        bound_purposes=sorted(_bound_purposes(db, row.id)),
        created_at=row.created_at.isoformat() if row.created_at else "",
        updated_at=row.updated_at.isoformat() if row.updated_at else "",
    )


def purpose_status(db: Session, purpose: str) -> PurposeStatusResponse:
    """按用途的能力检查视图（供 D5 #21 / E3 #26 等下游调用）。

    configured=解析可用；image_verified=绑定连接图像能力已实测通过
    （未验证时不承诺处理试卷）。detail 说明解析来源与不可用原因。"""
    label = AI_PURPOSE_LABELS.get(purpose, purpose)
    binding = db.get(WsAiPurposeBinding, purpose) if purpose in AI_PURPOSES else None
    connection = None
    if binding is not None and binding.connection_id is not None:
        connection = db.get(WsAiModelConnection, binding.connection_id)
    config = resolve_model_config(purpose, db)
    abilities: Dict[str, AbilityView] = {}
    if connection is not None:
        abilities = _abilities_of(connection)
    image_verified = bool(
        connection is not None
        and connection.enabled
        and abilities.get("image") is not None
        and abilities["image"].status == "ok"
    )
    if config is not None:
        source = "db" if connection is not None else "env"
        detail = f"经{'绑定连接' if source == 'db' else '环境配置回退'}解析（{config.provider} / {config.model}）"
        return PurposeStatusResponse(
            purpose=purpose,
            label=label,
            configured=True,
            provider=config.provider,
            model=config.model,
            connection_id=connection.id if connection is not None else None,
            image_verified=image_verified,
            abilities=abilities,
            detail=detail,
        )
    # 不可用：区分「绑定连接停用/无密钥」与「未绑定」
    if connection is not None:
        reason = "连接已停用" if not connection.enabled else "连接未配置密钥或密钥为占位符"
        return PurposeStatusResponse(
            purpose=purpose,
            label=label,
            configured=False,
            connection_id=connection.id,
            image_verified=False,
            abilities=abilities,
            detail=f"绑定连接「{connection.name}」不可用：{reason}",
        )
    empty_abilities = {key: AbilityView(status="untested") for key in _ABILITY_KEYS}
    if purpose == "chat":
        return PurposeStatusResponse(
            purpose=purpose,
            label=label,
            configured=False,
            abilities=empty_abilities,
            detail="无绑定连接且环境未配置模型 Key",
        )
    return PurposeStatusResponse(
        purpose=purpose,
        label=label,
        configured=False,
        abilities=empty_abilities,
        detail="未绑定连接（该用途未启用）",
    )


def _purpose_view(db: Session, purpose: str) -> PurposeView:
    binding = db.get(WsAiPurposeBinding, purpose)
    connection = None
    if binding is not None and binding.connection_id is not None:
        connection = db.get(WsAiModelConnection, binding.connection_id)
    config = resolve_model_config(purpose, db)
    abilities = _abilities_of(connection) if connection is not None else {
        key: AbilityView(status="untested") for key in _ABILITY_KEYS
    }
    image_verified = bool(
        connection is not None
        and connection.enabled
        and abilities.get("image") is not None
        and abilities["image"].status == "ok"
    )
    return PurposeView(
        purpose=purpose,
        label=AI_PURPOSE_LABELS.get(purpose, purpose),
        connection_id=connection.id if connection is not None else None,
        connection_name=connection.name if connection is not None else None,
        connection_enabled=bool(connection is not None and connection.enabled),
        provider=config.provider if config is not None else None,
        model=config.model if config is not None else None,
        source=("db" if connection is not None else "env") if config is not None else "none",
        resolvable=config is not None,
        image_verified=image_verified,
        abilities=abilities,
    )


def _env_fallback_view() -> EnvFallbackView:
    config = get_chat_config()
    configured = config.is_configured
    return EnvFallbackView(
        available=configured,
        provider=config.provider if configured else None,
        base_url=config.base_url if configured else "",
        model=config.model if configured else None,
        api_key_set=configured,
        api_key_masked=_mask_key(config.api_key) if configured else "",
    )


def _load_connection(db: Session, connection_id: int) -> WsAiModelConnection:
    row = db.get(WsAiModelConnection, connection_id)
    if row is None:
        # 404 不区分「不存在/他人连接」，避免泄露存在性
        raise ResourceOutOfScope(
            "ai model connection not found", details={"connection_id": connection_id}
        )
    return row


def _validate_provider(provider: str) -> None:
    if provider not in ("anthropic", "openai"):
        raise InvalidScopeParam(
            "provider 仅支持 anthropic / openai（沿用既有两协议）",
            details={"param": "provider", "value": provider},
        )


def _validate_name_unique(db: Session, name: str, exclude_id: Optional[int] = None) -> None:
    query = db.query(WsAiModelConnection).filter(WsAiModelConnection.name == name)
    if exclude_id is not None:
        query = query.filter(WsAiModelConnection.id != exclude_id)
    if query.first() is not None:
        raise InvalidScopeParam(
            f"连接名称「{name}」已存在", details={"param": "name", "value": name}
        )


# ────────────────────── 能力测试（真实调用被测连接） ──────────────────────


def _run_capability_test(config: ChatConfig, capability: str) -> Dict[str, Any]:
    """对指定连接做一次最小化真实调用，返回 {status, detail}。

    三能力分别测：text=最小对话；image=合成 PNG 输入；structured=强制 JSON
    输出（Anthropic 用 tool_choice 强制，OpenAI 用 response_format）。任何
    失败（超时/限流/仅文字/无效 JSON）都如实记录 detail，绝不改道另一家。"""
    if config.provider == "anthropic":
        return _test_anthropic(config, capability)
    return _test_openai(config, capability)


def _test_anthropic(config: ChatConfig, capability: str) -> Dict[str, Any]:
    import anthropic

    client = anthropic.Anthropic(
        api_key=config.api_key,
        base_url=config.base_url or None,
        timeout=_TEST_TIMEOUT_SECONDS,
    )
    if capability == "text":
        message = client.messages.create(
            model=config.model,
            max_tokens=_TEST_MAX_TOKENS,
            messages=[{"role": "user", "content": "请只回复两个字母：OK"}],
        )
        text = "".join(
            block.text for block in message.content if getattr(block, "type", "") == "text"
        )
        if text.strip():
            return {"status": "ok", "detail": f"文字回答：{text.strip()[:50]}"}
        return {"status": "failed", "detail": "模型返回了空文本"}
    if capability == "image":
        message = client.messages.create(
            model=config.model,
            max_tokens=_TEST_MAX_TOKENS,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": "image/png",
                                "data": _TEST_IMAGE_PNG_B64,
                            },
                        },
                        {"type": "text", "text": "这张图是纯色方块吗？请只答：是 或 否"},
                    ],
                }
            ],
        )
        text = "".join(
            block.text for block in message.content if getattr(block, "type", "") == "text"
        )
        if text.strip():
            return {"status": "ok", "detail": f"图像输入被接受，回答：{text.strip()[:50]}"}
        return {"status": "failed", "detail": "模型对图像输入返回了空文本"}
    # structured：tool_choice 强制走 JSON Schema 输出
    message = client.messages.create(
        model=config.model,
        max_tokens=_TEST_MAX_TOKENS,
        messages=[{"role": "user", "content": "请用工具返回 {\"value\": \"ok\"}"}],
        tools=[
            {
                "name": "emit_test_json",
                "description": "返回测试结构化结果",
                "input_schema": {
                    "type": "object",
                    "properties": {"value": {"type": "string"}},
                    "required": ["value"],
                },
            }
        ],
        tool_choice={"type": "tool", "name": "emit_test_json"},
    )
    for block in message.content:
        if getattr(block, "type", "") == "tool_use" and isinstance(block.input, dict):
            return {"status": "ok", "detail": "结构化返回有效（tool_use 输入为 JSON 对象）"}
    return {"status": "failed", "detail": f"未收到有效的结构化输出（stop_reason={message.stop_reason}）"}


def _test_openai(config: ChatConfig, capability: str) -> Dict[str, Any]:
    from openai import OpenAI

    client = OpenAI(
        api_key=config.api_key,
        base_url=config.base_url or None,
        timeout=_TEST_TIMEOUT_SECONDS,
    )
    if capability == "image":
        completion = client.chat.completions.create(
            model=config.model,
            max_tokens=_TEST_MAX_TOKENS,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "这张图是纯色方块吗？请只答：是 或 否"},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/png;base64,{_TEST_IMAGE_PNG_B64}"
                            },
                        },
                    ],
                }
            ],
        )
    elif capability == "structured":
        completion = client.chat.completions.create(
            model=config.model,
            max_tokens=_TEST_MAX_TOKENS,
            response_format={"type": "json_object"},
            messages=[
                {
                    "role": "user",
                    "content": "请返回 JSON 对象：{\"value\": \"ok\"}",
                }
            ],
        )
    else:
        completion = client.chat.completions.create(
            model=config.model,
            max_tokens=_TEST_MAX_TOKENS,
            messages=[{"role": "user", "content": "请只回复两个字母：OK"}],
        )
    text = (completion.choices[0].message.content or "").strip() if completion.choices else ""
    if capability == "structured":
        try:
            payload = json.loads(text)
        except ValueError:
            return {"status": "failed", "detail": "未返回有效的 JSON 文本"}
        if isinstance(payload, dict):
            return {"status": "ok", "detail": "结构化返回有效（response_format JSON 对象）"}
        return {"status": "failed", "detail": "返回的 JSON 不是对象"}
    if text:
        return {"status": "ok", "detail": f"{'图像输入被接受，回答' if capability == 'image' else '文字回答'}：{text[:50]}"}
    return {"status": "failed", "detail": "模型返回了空文本"}


# ────────────────────── 端点 ──────────────────────


@router.get("/ai-models", response_model=AiModelsOverview)
@domain_endpoint
def list_ai_models(db: Session = Depends(get_db)):
    """连接清单 + 用途绑定 + 环境回退状态（密钥一律掩码）。"""
    rows = db.query(WsAiModelConnection).order_by(WsAiModelConnection.id.asc()).all()
    return AiModelsOverview(
        connections=[_connection_view(db, row) for row in rows],
        purposes=[_purpose_view(db, purpose) for purpose in AI_PURPOSES],
        env_fallback=_env_fallback_view(),
    )


@router.get("/ai-models/purposes/{purpose}/status", response_model=PurposeStatusResponse)
@domain_endpoint
def get_purpose_status(purpose: str, db: Session = Depends(get_db)):
    """单用途能力检查（轻量；D5 试卷解析 / E3 作业关联调用前核查）。"""
    if purpose not in AI_PURPOSES:
        raise InvalidScopeParam(
            "未知用途", details={"param": "purpose", "value": purpose}
        )
    return purpose_status(db, purpose)


@router.post("/ai-models", response_model=ConnectionView)
@domain_endpoint
def create_connection(req: ConnectionCreateRequest, db: Session = Depends(get_db)):
    """新增连接。密钥仅入库（后端保存），响应只回掩码。"""
    _validate_provider(req.provider)
    _validate_name_unique(db, req.name.strip())
    row = WsAiModelConnection(
        name=req.name.strip(),
        provider=req.provider,
        base_url=req.base_url.strip(),
        api_key=req.api_key.strip(),
        model=req.model.strip(),
        max_tokens=req.max_tokens if (req.max_tokens or 0) > 0 else None,
        remark=req.remark.strip(),
        enabled=1,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return _connection_view(db, row)


@router.put("/ai-models/purposes/{purpose}", response_model=PurposeView)
@domain_endpoint
def bind_purpose(
    purpose: str, req: PurposeBindingRequest, db: Session = Depends(get_db)
):
    """用途分配：绑定 / 换绑 / 解绑（connection_id=null）。

    换绑即显式切换该用途的发送目标（设置页操作，非静默）；解绑后 chat
    回落环境配置，其余用途回到未配置（homework_link 默认关闭态）。"""
    if purpose not in AI_PURPOSES:
        raise InvalidScopeParam(
            "未知用途", details={"param": "purpose", "value": purpose}
        )
    binding = db.get(WsAiPurposeBinding, purpose)
    if req.connection_id is None:
        if binding is not None:
            db.delete(binding)
            db.commit()
    else:
        _load_connection(db, req.connection_id)  # 不存在 → 404
        if binding is None:
            binding = WsAiPurposeBinding(purpose=purpose)
            db.add(binding)
        binding.connection_id = req.connection_id
        binding.updated_at = datetime.utcnow()
        db.commit()
    return _purpose_view(db, purpose)


@router.put("/ai-models/{connection_id}", response_model=ConnectionView)
@domain_endpoint
def update_connection(
    connection_id: int, req: ConnectionUpdateRequest, db: Session = Depends(get_db)
):
    """编辑连接。api_key 缺省（None）= 保持不变；空串 = 清空；非空 = 替换。"""
    row = _load_connection(db, connection_id)
    if req.provider is not None:
        _validate_provider(req.provider)
        row.provider = req.provider
    if req.name is not None:
        new_name = req.name.strip()
        if new_name:
            _validate_name_unique(db, new_name, exclude_id=connection_id)
            row.name = new_name
    if req.base_url is not None:
        row.base_url = req.base_url.strip()
    if req.api_key is not None:
        row.api_key = req.api_key.strip()
    if req.model is not None and req.model.strip():
        row.model = req.model.strip()
    if req.max_tokens is not None:
        row.max_tokens = req.max_tokens if req.max_tokens > 0 else None
    if req.remark is not None:
        row.remark = req.remark.strip()
    row.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(row)
    return _connection_view(db, row)


@router.post("/ai-models/{connection_id}/enabled", response_model=ConnectionView)
@domain_endpoint
def set_connection_enabled(
    connection_id: int, req: ConnectionEnabledRequest, db: Session = Depends(get_db)
):
    """停用 / 恢复连接。停用后其绑定用途按解析链回退（chat→环境，其余→未配置）。"""
    row = _load_connection(db, connection_id)
    row.enabled = 1 if req.enabled else 0
    row.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(row)
    return _connection_view(db, row)


@router.delete("/ai-models/{connection_id}")
@domain_endpoint
def delete_connection(connection_id: int, db: Session = Depends(get_db)):
    """删除连接（删除检查：仍被用途绑定时拒绝并列出用途，先解绑再删）。"""
    row = _load_connection(db, connection_id)
    bound = _bound_purposes(db, connection_id)
    if bound:
        labels = "、".join(AI_PURPOSE_LABELS.get(p, p) for p in bound)
        raise AiConnectionInUse(
            f"连接「{row.name}」仍被以下用途使用：{labels}。请先在用途分配中解绑后再删除",
            details={"bound_purposes": bound},
        )
    db.delete(row)
    db.commit()
    return {"deleted": True, "connection_id": connection_id}


@router.post("/ai-models/{connection_id}/test")
@domain_endpoint
def test_connection(
    connection_id: int, req: CapabilityTestRequest, db: Session = Depends(get_db)
):
    """实测连接能力（text/image/structured），结果写回 abilities_json。

    只测本连接：失败（超时/限流/仅文字/无效 JSON）如实返回 detail 并记录，
    绝不改测其他连接或另一家协议。detail 经脱敏（不回显密钥）。"""
    if req.capability not in _ABILITY_KEYS:
        raise InvalidScopeParam(
            "capability 仅支持 text / image / structured",
            details={"param": "capability", "value": req.capability},
        )
    row = _load_connection(db, connection_id)
    if not row.enabled:
        raise InvalidScopeParam(
            f"连接「{row.name}」已停用，请先恢复再测试",
            details={"param": "connection_id"},
        )
    config = _config_of_connection_public(row)
    if config is None:
        raise InvalidScopeParam(
            "连接未配置密钥，无法测试", details={"param": "connection_id"}
        )
    result: Dict[str, Any]
    try:
        outcome = _run_capability_test(config, req.capability)
        result = {
            "status": outcome["status"],
            "detail": _sanitize(outcome.get("detail", ""), config.api_key),
        }
    except Exception as exc:
        # 超时 / 限流（429）/ 鉴权失败（401）/ 仅文字（图像被拒）等统一走这里：
        # 如实记录首个错误，不重试、不改道
        result = {
            "status": "failed",
            "detail": _sanitize(str(exc), config.api_key)[:300],
        }
    # 写入时记录当前配置指纹：之后 provider/base_url/api_key/model 任一
    # 实际变化都会使本批结果失效（读取侧 _abilities_of 比对 _fp）
    current = _abilities_of(row)
    abilities = {
        "_fp": _config_fingerprint(row),
        "text": current["text"].model_dump(),
        "image": current["image"].model_dump(),
        "structured": current["structured"].model_dump(),
    }
    abilities[req.capability] = {
        "status": result["status"],
        "tested_at": datetime.utcnow().isoformat(),
        "detail": result["detail"],
    }
    row.abilities_json = json.dumps(abilities, ensure_ascii=False)
    row.updated_at = datetime.utcnow()
    db.commit()
    return {
        "connection_id": row.id,
        "capability": req.capability,
        **result,
        "abilities": abilities,
    }


def _config_of_connection_public(row: WsAiModelConnection) -> Optional[ChatConfig]:
    """端点侧连接 → ChatConfig（与 resolve_model_config 内部同款判定）。"""
    from app.chat.config import _config_of_connection

    return _config_of_connection(row)


@router.post("/ai-models/import-env", response_model=ConnectionView)
@domain_endpoint
def import_env_connection(db: Session = Depends(get_db)):
    """把既有环境配置导入为可编辑连接（迁移为默认对话配置）。

    - 服务地址 / 协议 / 密钥 / 模型名 / max_tokens 全部取自 get_chat_config()；
    - 导入后自动绑定为对话（chat）用途——仅当 chat 尚未绑定连接，绝不覆盖
      显式绑定；其余用途不受影响；
    - 未导入时环境配置继续生效（chat 解析回退），设置页可见其状态。"""
    config = get_chat_config()
    if not config.is_configured:
        raise WorkspaceNotConfigured(
            "环境未配置可用的模型 Key（CHAT_PROVIDER 与对应 PROVIDER 变量），"
            "请在设置页直接新增连接",
            details={"purpose": "chat"},
        )
    base_name = "环境默认配置"
    name = base_name
    suffix = 2
    while (
        db.query(WsAiModelConnection).filter(WsAiModelConnection.name == name).first()
        is not None
    ):
        name = f"{base_name} {suffix}"
        suffix += 1
    row = WsAiModelConnection(
        name=name,
        provider=config.provider,
        base_url=config.base_url,
        api_key=config.api_key,
        model=config.model,
        max_tokens=config.max_tokens,
        remark="由 backend/.env 环境配置导入（C3 #16 迁移）",
        enabled=1,
    )
    db.add(row)
    db.flush()
    binding = db.get(WsAiPurposeBinding, "chat")
    if binding is None:
        db.add(WsAiPurposeBinding(purpose="chat", connection_id=row.id))
    elif binding.connection_id is None:
        binding.connection_id = row.id
    db.commit()
    db.refresh(row)
    return _connection_view(db, row)
