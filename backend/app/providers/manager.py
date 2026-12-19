from app.providers.antigravity.adapter import AntigravityACPProvider
from app.providers.base import AgentProvider
from app.providers.codex.adapter import CodexSDKProvider
from app.providers.copilot.adapter import CopilotACPProvider
from app.providers.executable import find_provider_executable


class ProviderManager:
    def get(self, provider_type: str) -> AgentProvider:
        if provider_type == "antigravity":
            return AntigravityACPProvider(executable=find_provider_executable("agy"))
        if provider_type == "copilot":
            return CopilotACPProvider(executable=find_provider_executable("copilot"))
        if provider_type == "codex":
            return CodexSDKProvider()
        raise KeyError(provider_type)
