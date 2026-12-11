"""Azure OpenAI 适配器：请求/响应结构与 OpenAI 兼容，差异集中在鉴权方式。"""

from __future__ import annotations

from typing import Any

from openai import AsyncAzureOpenAI

from ..core.errors import GatewayError
from ..models.model_target import ModelTarget
from .openai_compatible import OpenAICompatibleProvider


class AzureOpenAIProvider(OpenAICompatibleProvider):
    """Azure OpenAI 使用 `api-key` 请求头与 `api-version` 查询参数。

    端点由 `base_url` 提供，API 版本通过 `extra_params.api_version` 配置。
    """

    def _create_client(self, target: ModelTarget) -> AsyncAzureOpenAI:
        api_version = (target.extra_params or {}).get("api_version")
        if not target.base_url or not api_version:
            raise GatewayError(
                "PROVIDER_NOT_CONFIGURED",
                "Azure OpenAI 需要 base_url 与 extra_params.api_version",
                502,
            )
        kwargs: dict[str, Any] = {
            "azure_endpoint": target.base_url,
            "api_key": target.api_key,
            "api_version": api_version,
            "max_retries": 0,
        }
        headers = self._default_headers(target)
        if headers:
            kwargs["default_headers"] = headers
        return AsyncAzureOpenAI(**kwargs)
