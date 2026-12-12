"""The Deployment and the app's settings have to agree, and a settings error mustn't leak keys.

V3 added a required setting that the tests supplied and the Deployment didn't. Every check passed,
agent v3 was published, and the new pod exited at startup. These tests catch both halves of that.
"""

import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from tally.settings import Settings

DEPLOYMENT = Path(__file__).parents[1] / "terraform" / "application" / "kubernetes.tf"


def env_name(field: str) -> str:
    alias = Settings.model_fields[field].validation_alias
    return alias if isinstance(alias, str) else f"TALLY_{field.upper()}"


def test_the_deployment_sets_every_required_setting() -> None:
    deployment_env = set(re.findall(r'name\s*=\s*"([A-Z][A-Z0-9_]*)"', DEPLOYMENT.read_text()))
    required = {env_name(f) for f, info in Settings.model_fields.items() if info.is_required()}
    assert required, "expected some required settings"
    assert required <= deployment_env, f"not set on the Deployment: {required - deployment_env}"


def test_a_settings_error_does_not_print_its_inputs(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("TALLY_AGENT_ID", "TALLY_AGENT_VERSION", "TALLY_ENVIRONMENT_ID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TALLY_AGENT_ID", "agent_test")
    monkeypatch.setenv("LOGFIRE_TOKEN", "pretend-logfire-token-value")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "pretend-anthropic-key-value")
    with pytest.raises(ValidationError) as error:
        Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    message = str(error.value)
    assert "Field required" in message
    # Pydantic shortens a long input from the middle, so it's the *end* of a key that would show.
    assert "input_value" not in message
    assert "token-value" not in message
    assert "key-value" not in message
