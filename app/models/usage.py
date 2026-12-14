from pydantic import BaseModel, ConfigDict, Field


class Usage(BaseModel):
    """统一 Token 统计口径，保留上游的用量分类。

    字段语义：

    - `input_tokens` / `output_tokens`：上游报告的输入 / 输出总量；
    - `cached_tokens`：输入中被上游缓存命中的部分（包含在 `input_tokens` 内）；
    - `reasoning_tokens`：输出中的推理 Token（包含在 `output_tokens` 内）；
    - `None` 表示上游未报告该分类（未知），`0` 表示上游明确报告为 0。

    把「未知」与「0」区分开，避免审计账本把缺失用量误记成真实消耗。
    """

    model_config = ConfigDict(extra="forbid")

    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    cached_tokens: int | None = Field(default=None, ge=0)
    reasoning_tokens: int | None = Field(default=None, ge=0)

    @property
    def is_known(self) -> bool:
        """输入与输出总量都已知时，才认为本次用量可核算。"""
        return self.input_tokens is not None and self.output_tokens is not None

    @property
    def total_tokens(self) -> int:
        """用于限流等必须有确定数值的场景：未知分类按 0 计入，不影响账本口径。"""
        return (self.input_tokens or 0) + (self.output_tokens or 0)
