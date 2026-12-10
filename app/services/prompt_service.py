"""提示词模板服务：模板存于 PostgreSQL，使用 Jinja2 渲染。"""

from jinja2 import StrictUndefined, TemplateSyntaxError, UndefinedError, meta
from jinja2.sandbox import SandboxedEnvironment
from sqlalchemy.orm import Session

from ..core.errors import GatewayError
from ..models.message import Message, PromptSelection
from ..models.request import LLMRequest
from ..orm.database import SessionLocal
from ..orm.models import PromptTemplate

# 沙箱环境限制模板内可访问的对象，StrictUndefined 保证缺变量时立即报错而非渲染为空
_ENV = SandboxedEnvironment(undefined=StrictUndefined, autoescape=False)


def list_variables(template: str) -> list[str]:
    """解析模板中声明的变量名，用于表单生成、预览和保存前校验。"""
    try:
        ast = _ENV.parse(template)
    except TemplateSyntaxError as exc:
        raise GatewayError(
            "invalid_prompt_template",
            f"模板语法错误：{exc.message}（第 {exc.lineno} 行）",
            400,
        ) from exc
    return sorted(meta.find_undeclared_variables(ast))


def render_template_text(template: str, variables: dict[str, str]) -> str:
    """按变量渲染模板正文。"""
    try:
        return _ENV.from_string(template).render(**variables)
    except UndefinedError as exc:
        raise GatewayError(
            "missing_prompt_variable",
            f"缺少 Prompt 变量：{exc.message}",
            400,
        ) from exc
    except TemplateSyntaxError as exc:
        raise GatewayError(
            "invalid_prompt_template",
            f"模板语法错误：{exc.message}（第 {exc.lineno} 行）",
            400,
        ) from exc


def get_prompt_or_404(db: Session, template_id: str) -> PromptTemplate:
    """按主键读取模板；不存在时抛 404 的 GatewayError，供页面与 API 共用。"""
    row = db.query(PromptTemplate).filter(PromptTemplate.id == template_id).first()
    if row is None:
        raise GatewayError("PROMPT_NOT_FOUND", "Prompt 模板不存在", 404)
    return row


def get_template_text(name: str, version: str) -> str | None:
    """读取启用状态的模板正文，调用方只传名称与版本。"""
    db = SessionLocal()
    try:
        row = (
            db.query(PromptTemplate.template)
            .filter(
                PromptTemplate.name == name,
                PromptTemplate.version == version,
                PromptTemplate.is_active.is_(True),
            )
            .first()
        )
        return row[0] if row else None
    finally:
        db.close()


def render_prompt(selection: PromptSelection) -> Message:
    """从数据库模板库渲染系统提示词，调用方只能传版本和变量。"""
    template = get_template_text(selection.name, selection.version)
    if template is None:
        raise GatewayError("unknown_prompt_template", "Prompt 模板不存在或已停用", 400)
    content = render_template_text(template, selection.variables)
    return Message(role="system", content=content)


def build_messages(request: LLMRequest) -> list[Message]:
    """将模板系统消息统一注入调用上下文，避免 Prompt 分散在各个 Agent 中。"""
    if request.prompt is None:
        return request.messages
    return [render_prompt(request.prompt), *request.messages]
