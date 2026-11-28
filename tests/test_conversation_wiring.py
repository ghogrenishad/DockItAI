"""Application wiring tests for the external conversation dependencies."""

from __future__ import annotations

import json

from dockit.api import app as app_module
from dockit.core.config import Settings


def test_conversation_uses_cluster_client_and_resolves_redis_password_from_secret(
    monkeypatch,
) -> None:
    seen: dict[str, object] = {}

    class _SecretsClient:
        def get_secret_value(self, *, SecretId: str) -> dict[str, str]:
            seen["secret_id"] = SecretId
            return {"SecretString": json.dumps({"password": "redis-password"})}

    class _ClusterClient:
        @classmethod
        def from_url(cls, url: str, *, password: str, decode_responses: bool) -> object:
            seen.update(
                {
                    "url": url,
                    "password": password,
                    "decode_responses": decode_responses,
                }
            )
            return object()

    def _client(service_name: str, *, region_name: str) -> object:
        seen.setdefault("clients", []).append((service_name, region_name))
        if service_name == "secretsmanager":
            return _SecretsClient()
        return object()

    monkeypatch.setattr(app_module.boto3, "client", _client)
    monkeypatch.setattr(app_module.redis, "RedisCluster", _ClusterClient)
    settings = Settings(
        DOCKIT_REDIS_URL="rediss://dockit-pilot-appuser@cache.example:6379",
        DOCKIT_REDIS_SECRET_ARN="arn:aws:secretsmanager:ap-south-1:123456789012:secret:dockit",
        AWS_REGION="ap-south-1",
        AGENTCORE_RUNTIME_ARN="arn:aws:bedrock-agentcore:ap-south-1:123456789012:harness/example",
    )

    assert app_module._conversation_orchestrator(settings) is not None
    assert seen["secret_id"] == settings.redis_secret_arn
    assert seen["url"] == settings.redis_url
    assert seen["password"] == "redis-password"
    assert seen["decode_responses"] is True
    assert seen["clients"] == [
        ("secretsmanager", "ap-south-1"),
        ("bedrock-agentcore", "ap-south-1"),
    ]


def test_conversation_is_disabled_when_redis_secret_is_invalid(monkeypatch) -> None:
    class _SecretsClient:
        def get_secret_value(self, *, SecretId: str) -> dict[str, str]:
            del SecretId
            return {"SecretString": "not-json"}

    monkeypatch.setattr(app_module.boto3, "client", lambda *_args, **_kwargs: _SecretsClient())
    settings = Settings(
        DOCKIT_REDIS_URL="rediss://dockit-pilot-appuser@cache.example:6379",
        DOCKIT_REDIS_SECRET_ARN="arn:aws:secretsmanager:ap-south-1:123456789012:secret:dockit",
        AWS_REGION="ap-south-1",
        AGENTCORE_RUNTIME_ARN="arn:aws:bedrock-agentcore:ap-south-1:123456789012:harness/example",
    )

    assert app_module._conversation_orchestrator(settings) is None
