"""Which agent this release talks to, from the environment.

In CMA these IDs came from `claude-lock.json`, written by `ant apply`. Here Terraform owns the
agent, and it sets them on the Kubernetes Deployment from the resources it manages. A pod therefore
knows exactly one agent version: the one it was released with.

Values come from real environment variables first, then `.env`.
"""

import os
from functools import cache

from pydantic import Field, PositiveInt, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="TALLY_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        # A validation error otherwise prints the raw inputs, keys and tokens included, to the
        # pod's log (V3's crash did, before this).
        hide_input_in_errors=True,
    )

    agent_id: str = Field(description="The managed agent, e.g. 'agent_01...'")
    agent_version: PositiveInt = Field(
        description="The agent version this release was built against. New sessions pin it."
    )
    environment_id: str = Field(description="The container environment, e.g. 'env_01...'")
    commit: str = Field(default="dev", description="Git SHA of this release, shown by /version")
    request_timeout_seconds: PositiveInt = Field(
        default=120,
        description="How long one call to the platform may take before the app gives up",
    )
    budget_cents: PositiveInt = Field(
        default=50, description="Per-session spend ceiling in US cents, enforced by the platform"
    )

    # Read without the prefix so the standard variable names work.
    anthropic_api_key: SecretStr | None = Field(default=None, validation_alias="ANTHROPIC_API_KEY")
    logfire_token: SecretStr | None = Field(default=None, validation_alias="LOGFIRE_TOKEN")

    def export_keys(self) -> None:
        """The Anthropic SDK and Logfire read os.environ, not `.env`: copy keys across."""
        for name, value in [
            ("ANTHROPIC_API_KEY", self.anthropic_api_key),
            ("LOGFIRE_TOKEN", self.logfire_token),
        ]:
            if value is not None:
                os.environ.setdefault(name, value.get_secret_value())


@cache
def get_settings() -> Settings:
    return Settings()  # pyright: ignore[reportCallIssue]  (required fields come from the env)
