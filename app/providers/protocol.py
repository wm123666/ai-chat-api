"""供应商传输适配器协议。

`Provider` 只描述「把统一请求翻译成单个厂商协议、返回统一结果」的能力，
不关心候选解析、限流、重试与审计——这些由 `LLMGateway` 统一编排。

按 `request.model` 动态路由的链路是：

    request.model -> 候选 ModelTarget -> target.provider -> Provider 适配器

因此适配器是无状态的传输层：同一个适配器实例可被多个候选模型复用，
具体的鉴权参数（api_key / base_url / extra_params）与模型名都从 `ModelTarget` 读取。
"""
from __future__ import annotations

from typing import AsyncIterator, Protocol, runtime_checkable

from ..models.model_config import ModelConfig
from ..models.model_target import ModelTarget
from ..models.request import LLMRequest, StructuredOutput
from ..models.usage import Usage


class StreamSink:
    """流式调用的共享上下文。

    适配器在流结束前把最终用量写入 `sink.usage`（含 cached / reasoning 细分），
    编排层据此归还并发、登记 TPM 并写入审计；首 Token 延迟由编排层在收到首块时统一度量。
    `finish_reason` 记录上游的结束原因（stop / length / content_filter 等），
    适配器在收到终态时写入，网关据此区分成功、截断与失败终态。
    """

    def __init__(self) -> None:
        # 默认全部为 None（未知）：只有上游真正回报用量后才写入具体数值，
        # 避免把「没有收到 usage」误记成 0 Token。
        self.usage = Usage()
        self.finish_reason: str | None = None


@runtime_checkable
class Provider(Protocol):
    """所有供应商适配器都必须实现的传输接口。"""

    async def complete(
        self,
        request: LLMRequest,
        target: ModelTarget,
        model_config: ModelConfig,
        timeout_seconds: float,
        output: StructuredOutput | None,
    ) -> tuple[str, Usage]:
        """单次非流式调用，返回 (content, usage)。模型名由 target 决定。"""
        ...

    def stream(
        self,
        request: LLMRequest,
        target: ModelTarget,
        model_config: ModelConfig,
        timeout_seconds: float,
        output: StructuredOutput | None,
        sink: StreamSink,
    ) -> AsyncIterator[str]:
        """流式调用，逐块产出增量文本；用量通过 sink 回传。"""
        ...


@runtime_checkable
class ResponsesCapable(Protocol):
    """可选能力：支持 OpenAI Responses API 形态的适配器。

    协议由网关按候选模型的 `extra_params.protocol` 决定（默认 Chat Completions）。
    声明为 `responses` 但适配器未实现该协议时，编排层会跳过该候选，
    对调用方而言仍是同一个入口与同一套输入输出。
    """

    async def complete_responses(
        self,
        request: LLMRequest,
        target: ModelTarget,
        model_config: ModelConfig,
        timeout_seconds: float,
        output: StructuredOutput | None,
    ) -> tuple[str, Usage]:
        ...

    def stream_responses(
        self,
        request: LLMRequest,
        target: ModelTarget,
        model_config: ModelConfig,
        timeout_seconds: float,
        output: StructuredOutput | None,
        sink: StreamSink,
    ) -> AsyncIterator[str]:
        ...
