"""Phase 2 security, onboarding, credential lifecycle, and eligibility regression tests."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from alembic.config import Config
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker
from typer.testing import CliRunner

import app.cli as cli_module
from alembic import command
from app.credentials import (
    ConnectionState,
    CredentialManager,
    CredentialValidationError,
    ProviderCategory,
    ProviderConnectionRegistry,
    ProviderOnboardingService,
    ResearchCredentialVerifier,
    SecretRedactor,
    SecureBackendError,
    assert_no_secret_in_payload,
    verify_secure_keyring_backend,
)
from app.database.models import AuditLog, Base, ProviderCredential
from app.inference.base import InferenceProvider
from app.inference.config import InferenceConfig
from app.inference.discovery import build_default_inference_providers
from app.inference.eligibility import EligibilityEngine, FreeEligibilityStatus
from app.inference.registry import InferenceModelRegistry
from app.inference.router import InferenceRouter
from app.inference.schemas.capability import (
    BudgetPolicy,
    CostClassification,
    ModelCapabilities,
    RoutingMode,
    TaskProfile,
)
from app.inference.schemas.model import InferenceHealth, ModelProfileInfo
from app.inference.schemas.request import InferenceRequest, RoutingRequirement
from app.providers.discovery import ProviderDiscovery


class InMemoryTestKeyring:
    """Explicit unit-test-only keyring backend (never touches macOS Keychain)."""

    def __init__(self) -> None:
        self._store: dict[tuple[str, str], str] = {}

    def set_password(self, service: str, username: str, password: str) -> None:
        self._store[(service, username)] = password

    def get_password(self, service: str, username: str) -> str | None:
        return self._store.get((service, username))

    def delete_password(self, service: str, username: str) -> None:
        if (service, username) not in self._store:
            raise KeyError(f"{service}:{username}")
        del self._store[(service, username)]


class _FakeFailKeyring:
    __module__ = "keyring.backends.fail"


class _FakePlaintextKeyring:
    __module__ = "keyrings.alt.file"


class _StubInferenceProvider(InferenceProvider):
    def __init__(
        self,
        provider_type: str,
        *,
        health: InferenceHealth,
        models: list[ModelProfileInfo] | None = None,
        fail_health: Exception | None = None,
    ) -> None:
        self.provider_type = provider_type
        self._health = health
        self._models = models or []
        self._fail_health = fail_health

    async def health_check(self) -> InferenceHealth:
        if self._fail_health is not None:
            raise self._fail_health
        return self._health

    async def discover_models(self) -> list[ModelProfileInfo]:
        return list(self._models)

    async def get_capabilities(self, model_id: str) -> ModelCapabilities:
        return ModelCapabilities()

    async def generate(self, request: InferenceRequest):
        raise NotImplementedError

    async def stream(self, request: InferenceRequest):
        raise NotImplementedError
        yield  # pragma: no cover

    async def get_usage(self, request_id: str):
        return None

    async def close(self) -> None:
        return None


def _make_session(tmp_path: Path):
    db_path = tmp_path / "phase2.db"
    eng = create_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(eng)
    factory = sessionmaker(bind=eng)
    return eng, factory, factory(), db_path


def test_valid_key_add_retrieve_rotate_revoke_and_no_secret_in_sqlite(tmp_path: Path) -> None:
    eng, _, session, _ = _make_session(tmp_path)
    keyring = InMemoryTestKeyring()
    manager = CredentialManager(session, keyring_backend=keyring, allow_test_backend=True)

    secret_v1 = "gsk_TESTSECRET_111122223333"
    secret_v2 = "gsk_TESTSECRET_444455556666"

    meta = manager.add_credential("groq", "inference", secret_v1, actor="test")
    assert meta.has_secret_in_store is True
    assert meta.rotation_count == 0
    assert meta.auth_method == "keychain_api_key"

    val, src = manager.retrieve_credential("groq", authorized_provider="groq")
    assert val == secret_v1
    assert src == "keychain"

    # Rotation increments rotation_count and replaces stored value.
    rotated = manager.rotate_credential("groq", "inference", secret_v2, actor="test")
    assert rotated.rotation_count == 1
    assert rotated.rotated_at is not None
    val2, _ = manager.retrieve_credential("groq", authorized_provider="groq")
    assert val2 == secret_v2

    # Secrets MUST NEVER appear in SQLite provider_credentials or audit_logs.
    raw_rows = session.query(ProviderCredential).all()
    raw_audits = session.query(AuditLog).all()
    assert_no_secret_in_payload([r.__dict__ for r in raw_rows], [secret_v1, secret_v2])
    assert_no_secret_in_payload([a.__dict__ for a in raw_audits], [secret_v1, secret_v2])

    # Revocation deletes from Keychain and marks revoked.
    revoked = manager.revoke_credential("groq", actor="test")
    assert revoked is not None
    assert revoked.has_secret_in_store is False
    assert revoked.revoked_at is not None
    val3, src3 = manager.retrieve_credential("groq", authorized_provider="groq")
    assert val3 is None
    assert src3 == "revoked"
    eng.dispose()


def test_invalid_secret_format_and_cross_provider_denied(tmp_path: Path) -> None:
    eng, _, session, _ = _make_session(tmp_path)
    keyring = InMemoryTestKeyring()
    manager = CredentialManager(session, keyring_backend=keyring, allow_test_backend=True)

    for bad in ("", "   ", "short", "your-key-here", "gsk_bad\nnewline", "xxxxxxxxxxxx"):
        with pytest.raises(CredentialValidationError):
            manager.add_credential("groq", "inference", bad)

    secret = "gsk_VALIDSECRET_999988887777"
    manager.add_credential("groq", "inference", secret)

    with pytest.raises(CredentialValidationError, match="Cross-provider"):
        manager.retrieve_credential("groq", authorized_provider="gemini")
    eng.dispose()


def test_keychain_unavailable_and_plaintext_rejected_no_fallback(tmp_path: Path) -> None:
    eng, _, session, _ = _make_session(tmp_path)

    for bad_backend in (_FakeFailKeyring(), _FakePlaintextKeyring()):
        status = verify_secure_keyring_backend(bad_backend)
        assert status.is_secure is False
        assert status.available is False

        manager = CredentialManager(session, keyring_backend=bad_backend)
        with pytest.raises(SecureBackendError):
            manager.add_credential("groq", "inference", "gsk_SHOULDNOTSTORE_12345")

    # Even InMemoryTestKeyring is rejected unless explicitly enabled for unit tests.
    status_no_flag = verify_secure_keyring_backend(InMemoryTestKeyring(), allow_test_backend=False)
    assert status_no_flag.is_secure is False
    eng.dispose()


def test_expired_credential_refused_and_flagged(tmp_path: Path) -> None:
    eng, _, session, _ = _make_session(tmp_path)
    keyring = InMemoryTestKeyring()
    manager = CredentialManager(session, keyring_backend=keyring, allow_test_backend=True)

    past = datetime.now(UTC) - timedelta(hours=2)
    secret = "gsk_EXPIREDKEY_1234567890"
    manager.add_credential("groq", "inference", secret, expires_at=past)

    val, src = manager.retrieve_credential("groq", authorized_provider="groq")
    assert val is None
    assert src == "expired"

    statuses = manager.get_status("groq")
    assert statuses[0].is_expired is True
    assert statuses[0].connection_status == "credential_expired"
    eng.dispose()


def test_secret_redactor_scrubs_registered_and_pattern_secrets() -> None:
    secret = "custom_super_secret_token_xyz"
    redactor = SecretRedactor([secret])
    msg = f"Failed using {secret} and gsk_AbCdEfGhIjKlMnOpQr1234 and AIzaSyA12345678901234567890"
    clean = redactor.redact(msg)
    assert secret not in clean
    assert "gsk_AbCdEfGhIjKlMnOpQr1234" not in clean
    assert "AIzaSyA12345678901234567890" not in clean
    assert clean.count("[REDACTED]") == 3


def test_db_reopening_preserves_metadata_not_secrets(tmp_path: Path) -> None:
    eng1, _, session1, db_path = _make_session(tmp_path)
    keyring = InMemoryTestKeyring()
    secret = "sk-or-v1-PERSIST_TEST_1234567890"
    CredentialManager(session1, keyring_backend=keyring, allow_test_backend=True).add_credential(
        "openrouter", "inference", secret, account_ref="acct-1"
    )
    session1.close()
    eng1.dispose()

    eng2 = create_engine(f"sqlite:///{db_path}")
    session2 = sessionmaker(bind=eng2)()
    manager2 = CredentialManager(session2, keyring_backend=keyring, allow_test_backend=True)
    meta = manager2.get_status("openrouter")
    assert len(meta) == 1
    assert meta[0].account_ref == "acct-1"
    assert meta[0].has_secret_in_store is True
    assert_no_secret_in_payload(db_path.read_bytes().decode("latin1", errors="ignore"), [secret])
    session2.close()
    eng2.dispose()


def test_onboarding_native_coding_auth_outage_access_denied_quota_and_research(
    tmp_path: Path,
) -> None:
    eng, _, session, _ = _make_session(tmp_path)
    keyring = InMemoryTestKeyring()
    manager = CredentialManager(session, keyring_backend=keyring, allow_test_backend=True)

    async def fake_coding_discoverer() -> list[ProviderDiscovery]:
        return [
            ProviderDiscovery(
                provider_type="codex",
                display_name="OpenAI Codex",
                executable_path=None,
                version="0.179.0",
                acp_supported=False,
                usage_supported=True,
                authentication="AUTHENTICATED",
            ),
            ProviderDiscovery(
                provider_type="copilot",
                display_name="GitHub Copilot",
                executable_path="/usr/local/bin/copilot",
                version="1.0.129",
                acp_supported=True,
                usage_supported=True,
                authentication="UNKNOWN",
            ),
        ]

    groq_secret = "gsk_DENIED_KEY_1234567890"
    openrouter_secret = "sk-or-QUOTA_KEY_1234567890"
    sambanova_secret = "sb_OUTAGE_KEY_1234567890"
    tavily_secret = "tvly-RESEARCH_KEY_1234567890"

    def fake_inference_factory(*_args, **_kwargs):
        return {
            "ollama": _StubInferenceProvider(
                "ollama",
                health=InferenceHealth(
                    provider_type="ollama",
                    status="HEALTHY",
                    sdk_installed=True,
                    authenticated=True,
                    message="running",
                ),
                models=[
                    ModelProfileInfo(
                        size_bytes=815_000_000,
                        context_limit=32768,
                        provider_type="ollama",
                        model_id="gemma3:1b",
                        display_name="Gemma 3 1B",
                        execution_location="local",
                        cost_classification=CostClassification.FREE_LOCAL,
                    )
                ],
            ),
            "groq": _StubInferenceProvider(
                "groq",
                health=InferenceHealth(
                    provider_type="groq",
                    status="OFFLINE",
                    sdk_installed=True,
                    authenticated=False,
                    message=f"HTTP 401 unauthorized with {groq_secret}",
                ),
            ),
            "openrouter": _StubInferenceProvider(
                "openrouter",
                health=InferenceHealth(
                    provider_type="openrouter",
                    status="DEGRADED",
                    sdk_installed=True,
                    authenticated=True,
                    message="HTTP 429 rate limit exceeded",
                ),
            ),
            "sambanova": _StubInferenceProvider(
                "sambanova",
                health=InferenceHealth(
                    provider_type="sambanova",
                    status="OFFLINE",
                    sdk_installed=True,
                    authenticated=False,
                ),
                fail_health=RuntimeError(f"connection timeout {sambanova_secret}"),
            ),
            "gemini": _StubInferenceProvider(
                "gemini",
                health=InferenceHealth(
                    provider_type="gemini",
                    status="UNCONFIGURED",
                    sdk_installed=True,
                    authenticated=False,
                ),
            ),
        }

    def research_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True})

    research_client = httpx.AsyncClient(transport=httpx.MockTransport(research_handler))
    service = ProviderOnboardingService(
        session,
        credential_manager=manager,
        coding_discoverer=fake_coding_discoverer,
        inference_providers_factory=fake_inference_factory,
        research_verifier=ResearchCredentialVerifier(http_client=research_client),
    )

    async def _run() -> None:
        try:
            # Native coding agent preserves billing bucket separation (no OPENAI_API_KEY).
            codex_report = await service.connect_provider("codex")
            assert codex_report.connection_state == ConnectionState.AUTHENTICATED
            assert codex_report.billing_bucket == "chatgpt_subscription"
            assert codex_report.auth_source == "native_cli"

            # An installed agent with unknown sign-in is not called connected or missing.
            copilot_report = await service.test_provider("copilot")
            assert copilot_report.connection_state == ConnectionState.INSTALLED
            assert copilot_report.authenticated is False
            assert copilot_report.missing_suggestion is not None

            # Access denied redacts secret from detail.
            groq_report = await service.connect_provider("groq", secrets={"api_key": groq_secret})
            assert groq_report.connection_state == ConnectionState.ACCESS_DENIED
            assert groq_secret not in groq_report.detail

            # Quota exhaustion (429).
            or_report = await service.connect_provider(
                "openrouter", secrets={"api_key": openrouter_secret}
            )
            assert or_report.connection_state == ConnectionState.TEMPORARILY_EXHAUSTED
            assert or_report.eligibility_status == FreeEligibilityStatus.TEMPORARILY_EXHAUSTED

            # Provider outage preserves stored credential and redacts error.
            sn_report = await service.connect_provider(
                "sambanova", secrets={"api_key": sambanova_secret}
            )
            assert sn_report.connection_state == ConnectionState.CONNECTED
            assert sambanova_secret not in sn_report.detail
            assert manager.retrieve_credential("sambanova", authorized_provider="sambanova")[0]

            # Research credential onboarding NEVER claims search execution is operational.
            tv_report = await service.connect_provider(
                "tavily", secrets={"api_key": tavily_secret}
            )
            assert tv_report.category == ProviderCategory.RESEARCH
            assert tv_report.execution_implemented is False
            assert tv_report.healthy is False
            assert tv_report.connection_state == ConnectionState.AUTHENTICATED

            # Billable probe refused under FREE_ONLY.
            with pytest.raises(CredentialValidationError, match="FREE_ONLY"):
                await service.connect_provider(
                    "groq", secrets={"api_key": groq_secret}, allow_billable_probe=True
                )

            # Full discovery works with Ollama alone and includes suggestions.
            full = await service.discover_all()
            assert full.free_only_enforced is True
            assert full.paid_api_enabled is False
            assert "gemma3:1b" in full.ollama_models
            assert any(
                r.provider_type == "gemini"
                and r.connection_state == ConnectionState.NOT_CONFIGURED
                for r in full.inference_providers
            )

            # Disconnect removes Keychain secret.
            disc = service.disconnect_provider("tavily")
            assert disc.connection_state == ConnectionState.NOT_CONFIGURED
            _, src = manager.retrieve_credential("tavily", authorized_provider="tavily")
            assert src == "revoked"
        finally:
            await research_client.aclose()

    asyncio.run(_run())
    eng.dispose()


def test_free_only_excludes_unknown_pricing_expired_eligibility_paid_and_tool_mismatch(
    tmp_path: Path,
) -> None:
    eng, _, session, _ = _make_session(tmp_path)
    registry = InferenceModelRegistry(session)

    unknown_model = ModelProfileInfo(
        context_limit=32768,
        provider_type="openrouter",
        model_id="mystery/unknown-price",
        display_name="Unknown Price",
        execution_location="hosted",
        cost_classification=CostClassification.UNKNOWN,
    )
    paid_model = ModelProfileInfo(
        context_limit=32768,
        provider_type="groq",
        model_id="paid/flagship",
        display_name="Paid Model",
        execution_location="hosted",
        cost_classification=CostClassification.PAID,
    )
    local_no_tools = ModelProfileInfo(
        size_bytes=815_000_000,
        context_limit=32768,
        provider_type="ollama",
        model_id="gemma3:1b",
        display_name="Gemma 3 1B",
        execution_location="local",
        cost_classification=CostClassification.FREE_LOCAL,
        capabilities=ModelCapabilities(tool_calling=False, streaming=True),
    )
    for model in (unknown_model, paid_model, local_no_tools):
        registry.upsert_model(model)

    # Eligibility engine classifies unknown pricing as UNKNOWN and expired record safely.
    elig = EligibilityEngine(default_ttl_seconds=60)
    unknown_rec = elig.evaluate(unknown_model)
    assert unknown_rec.status == FreeEligibilityStatus.UNKNOWN

    # FREE_ONLY routing refuses unknown pricing, paid models, and tool-calling mismatch.
    router = InferenceRouter(session, config=InferenceConfig())
    req_tools = RoutingRequirement(
        mode=RoutingMode.FREE_ONLY,
        profile=TaskProfile.CODE_GENERATION,
        required_capabilities=["tool_calling"],
        budget_policy=BudgetPolicy.FREE_ONLY,
    )
    decision = router.route(req_tools)
    assert decision.selected is None
    assert decision.excluded

    # FREE_ONLY request without tool calling selects local free model (no paid fallback).
    req_general = RoutingRequirement(
        mode=RoutingMode.FREE_ONLY,
        profile=TaskProfile.SMALL_WORKER,
        budget_policy=BudgetPolicy.FREE_ONLY,
    )
    decision2 = router.route(req_general)
    assert decision2.selected is not None
    assert decision2.selected.model_id == "gemma3:1b"
    assert decision2.selected.cost_classification == CostClassification.FREE_LOCAL
    eng.dispose()


def test_discovery_reads_keychain_credentials_without_env(tmp_path: Path, monkeypatch) -> None:
    eng, _, session, _ = _make_session(tmp_path)
    keyring = InMemoryTestKeyring()
    manager = CredentialManager(session, keyring_backend=keyring, allow_test_backend=True)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    secret = "gsk_KEYCHAIN_DISCOVERY_998877"
    manager.add_credential("groq", "inference", secret)

    adapters = build_default_inference_providers(credential_manager=manager)
    assert adapters["groq"]._api_key == secret  # type: ignore[attr-defined]
    eng.dispose()


def test_alembic_migration_upgrade_downgrade_reupgrade_isolated(tmp_path: Path) -> None:
    db_file = tmp_path / "alembic_test.db"
    backend_dir = Path(__file__).resolve().parents[2]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_file}")

    command.upgrade(cfg, "head")
    eng = create_engine(f"sqlite:///{db_file}")
    assert "provider_credentials" in inspect(eng).get_table_names()
    eng.dispose()

    command.downgrade(cfg, "f6a4b1c3d507")
    eng = create_engine(f"sqlite:///{db_file}")
    assert "provider_credentials" not in inspect(eng).get_table_names()
    eng.dispose()

    command.upgrade(cfg, "head")
    eng = create_engine(f"sqlite:///{db_file}")
    assert "provider_credentials" in inspect(eng).get_table_names()
    eng.dispose()


def test_cli_phase2_commands_smoke(tmp_path: Path, monkeypatch) -> None:
    eng, factory, session, _ = _make_session(tmp_path)
    keyring = InMemoryTestKeyring()
    manager = CredentialManager(session, keyring_backend=keyring, allow_test_backend=True)

    async def fake_coding() -> list[ProviderDiscovery]:
        return []

    def fake_inference(*_args, **_kwargs):
        return {
            "ollama": _StubInferenceProvider(
                "ollama",
                health=InferenceHealth(
                    provider_type="ollama",
                    status="HEALTHY",
                    sdk_installed=True,
                    authenticated=True,
                    message="running",
                ),
                models=[],
            )
        }

    service = ProviderOnboardingService(
        session,
        credential_manager=manager,
        registry=ProviderConnectionRegistry(),
        coding_discoverer=fake_coding,
        inference_providers_factory=fake_inference,
    )

    monkeypatch.setattr(cli_module, "db", lambda: factory())
    monkeypatch.setattr(cli_module, "_get_provider_onboarding", lambda _s: service)
    monkeypatch.setattr(
        cli_module,
        "CredentialManager",
        lambda s: CredentialManager(s, keyring_backend=keyring, allow_test_backend=True),
    )

    runner = CliRunner()
    prepared = runner.invoke(cli_module.app, ["db", "upgrade"])
    assert prepared.exit_code == 0, prepared.output

    async def one_agent(**_kwargs):
        found = ("copilot", "GitHub Copilot", "/x/copilot", "1.0", True, True, "UNKNOWN")
        return [ProviderDiscovery(*found)]

    monkeypatch.setattr("app.diagnostics.discover_providers", one_agent)
    for args in (
        ["setup", "--non-interactive"],
        ["providers", "list"],
        ["providers", "test", "ollama"],
        ["providers", "inspect", "tavily"],
        ["credentials", "status"],
        ["doctor"],
        ["disconnect", "tavily"],
    ):
        result = runner.invoke(cli_module.app, args)
        assert result.exit_code == 0, f"{args} failed: {result.output}"

    # Ensure secret arg is rejected (connect accepts only provider ID, never API key arg).
    bad_connect = runner.invoke(cli_module.app, ["connect", "groq", "gsk_LEAKED_ON_CLI_123456"])
    assert bad_connect.exit_code != 0
    # Unused helper import check
    assert isinstance(SimpleNamespace(), SimpleNamespace)
    session.close()
    eng.dispose()


# ---------------------------------------------------------------------------
# Stage 0.1R2 R12: assert_no_secret_in_payload short-secret & fail-closed tests
# ---------------------------------------------------------------------------


def test_assert_no_secret_in_payload_detects_short_secret() -> None:
    with pytest.raises(CredentialValidationError):
        assert_no_secret_in_payload({"note": "tok=s3c"}, ["s3c"])


def test_assert_no_secret_in_payload_ignores_empty_secret() -> None:
    assert_no_secret_in_payload({"note": "ordinary payload"}, [""])


def test_assert_no_secret_in_payload_ignores_whitespace_only_secret() -> None:
    assert_no_secret_in_payload({"note": "ordinary payload"}, ["   ", "\t\n"])


def test_assert_no_secret_in_payload_does_not_leak_secret_in_error() -> None:
    secret = "z9x"
    with pytest.raises(CredentialValidationError) as exc_info:
        assert_no_secret_in_payload({"leak": secret}, [secret])
    assert secret not in str(exc_info.value)


def test_assert_no_secret_in_payload_fails_closed_when_repr_raises() -> None:
    secret_detail = "INTERNAL_REPR_BOOM_TOKEN"

    class _ExplodingRepr:
        def __repr__(self) -> str:
            raise RuntimeError(secret_detail)

    with pytest.raises(CredentialValidationError) as exc_info:
        assert_no_secret_in_payload(_ExplodingRepr(), ["abc"])
    assert secret_detail not in str(exc_info.value)
    assert exc_info.value.__cause__ is None
