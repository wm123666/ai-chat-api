from string import Template

from ..config.prompts import PROMPT_TEMPLATES
from ..core.errors import GatewayError
from ..models.message import Message, PromptSelection
from ..models.request import LLMRequest


def render_prompt(selection: PromptSelection) -> Message:
    """从受控模板库渲染系统提示词，调用方只能传版本和变量。"""
    template = PROMPT_TEMPLATES.get((selection.name, selection.version))
    if template is None:
        raise GatewayError("unknown_prompt_template", "Prompt 模板不存在", 400)
    try:
        content = Template(template.system_template).substitute(selection.variables)
    except KeyError as exc:
        raise GatewayError(
            "missing_prompt_variable",
            f"缺少 Prompt 变量: {exc.args[0]}",
            400,
        ) from exc
    return Message(role="system", content=content)


def build_messages(request: LLMRequest) -> list[Message]:
    """将模板系统消息统一注入调用上下文，避免 Prompt 分散在各个 Agent 中。"""
    if request.prompt is None:
        return request.messages
    return [render_prompt(request.prompt), *request.messages]