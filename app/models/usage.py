from pydantic import BaseModel, ConfigDict, Field


class Usage(BaseModel):
    """统一输入与输出 Token 统计口径，用于成本和用量治理。"""
    model_config = ConfigDict(extra="forbid")

    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)