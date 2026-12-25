"""Mẫu nhà cung cấp AI.

Địa chỉ lấy từ tài liệu chính thức (đối chiếu ngày 25/12/2026). Sai địa chỉ nghĩa là
gửi khóa API nhầm chỗ, nên phải kiểm tra lại tài liệu trước khi sửa.
"""

from dataclasses import dataclass

CUSTOM_PROVIDER = "custom"
ENV_SCOPE = "env"


@dataclass(frozen=True)
class ProviderPreset:
    code: str
    label: str
    base_url: str
    key_url: str
    api_style: str = "openai"
    token_param: str = "max_tokens"
    lists_models: bool = True


_PRESETS = (
    ProviderPreset(
        "openai",
        "OpenAI",
        "https://api.openai.com/v1",
        "https://platform.openai.com/api-keys",
        token_param="max_completion_tokens",
    ),
    ProviderPreset(
        "gemini",
        "Google Gemini",
        "https://generativelanguage.googleapis.com/v1beta/openai",
        "https://aistudio.google.com/apikey",
    ),
    ProviderPreset(
        "anthropic",
        "Anthropic Claude",
        "https://api.anthropic.com/v1",
        "https://platform.claude.com/keys/api-keys",
        api_style="anthropic",
    ),
    ProviderPreset(
        "openrouter",
        "OpenRouter",
        "https://openrouter.ai/api/v1",
        "https://openrouter.ai/keys",
    ),
    ProviderPreset(
        "groq",
        "Groq",
        "https://api.groq.com/openai/v1",
        "https://console.groq.com/keys",
        token_param="max_completion_tokens",
    ),
    # docs.x.ai chuyển hướng sang docs.grok.com, nơi ghi địa chỉ api.grok.com.
    ProviderPreset(
        "xai", "xAI Grok", "https://api.grok.com/v1", "https://console.x.ai"
    ),
    ProviderPreset(
        "mistral",
        "Mistral",
        "https://api.mistral.ai/v1",
        "https://console.mistral.ai/api-keys",
    ),
    ProviderPreset(
        "deepseek",
        "DeepSeek",
        "https://api.deepseek.com",
        "https://platform.deepseek.com/api_keys",
    ),
    ProviderPreset(
        "cerebras",
        "Cerebras",
        "https://api.cerebras.ai/v1",
        "https://cloud.cerebras.ai",
        token_param="max_completion_tokens",
    ),
    ProviderPreset(
        "zai",
        "GLM quốc tế (Z.ai)",
        "https://api.z.ai/api/paas/v4",
        "https://z.ai/manage-apikey/apikey-list",
        lists_models=False,
    ),
    ProviderPreset(
        "bigmodel",
        "GLM Trung Quốc (BigModel)",
        "https://open.bigmodel.cn/api/paas/v4",
        "https://open.bigmodel.cn/usercenter/apikeys",
        lists_models=False,
    ),
)

PRESETS: dict[str, ProviderPreset] = {preset.code: preset for preset in _PRESETS}
