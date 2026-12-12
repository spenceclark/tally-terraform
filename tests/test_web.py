"""The web API against the fake platform, in-process."""

import pytest
from fastapi.testclient import TestClient

from tally.settings import Settings
from tally.web.app import create_app

from .fakes import (
    EVEN_SPLIT,
    LEDGER,
    REPLY,
    FakeAnthropic,
    Step,
    event,
    idle,
    tally_script,
    text_content,
)

SETTINGS = Settings(
    agent_id="agent_test",
    agent_version=2,
    environment_id="env_test",
    request_timeout_seconds=120,
    commit="abc",
)


@pytest.fixture
def fake() -> FakeAnthropic:
    return FakeAnthropic(tally_script)


@pytest.fixture
def client(fake: FakeAnthropic) -> TestClient:
    return TestClient(create_app(SETTINGS, client_factory=fake.as_client, observability=False))


def test_the_app_starts_with_logfire_instrumentation(fake: FakeAnthropic) -> None:
    """The container runs with instrumentation on; the other tests run with it off."""
    app = create_app(SETTINGS, client_factory=fake.as_client, observability=True)
    with TestClient(app) as started:  # runs the lifespan, like uvicorn does
        assert started.get("/healthz").status_code == 200


def test_the_chat_page_is_served(client: TestClient) -> None:
    response = client.get("/")
    assert response.status_code == 200
    assert "<title>Tally</title>" in response.text


def test_health_and_version(client: TestClient) -> None:
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/version").json() == {
        "commit": "abc",
        "agent_id": "agent_test",
        "agent_version": 2,
        "environment_id": "env_test",
    }


def test_a_chat_round_trip(client: TestClient) -> None:
    assert client.get("/api/conversations").json() == []

    created = client.post("/api/conversations", json={"question": EVEN_SPLIT})
    assert created.status_code == 201
    body = created.json()
    assert body["reply"] == REPLY
    assert body["agent_version"] == 2
    assert body["rejections"] == []
    assert body["used_sandbox"] is True
    assert body["settled"] is True

    [summary] = client.get("/api/conversations").json()
    assert summary["id"] == body["id"]
    assert summary["title"] == EVEN_SPLIT
    assert summary["agent_version"] == 2
    assert summary["writable"] is True

    follow_up = client.post(
        f"/api/conversations/{body['id']}/messages", json={"question": "Who owes the most?"}
    )
    assert follow_up.status_code == 200
    assert follow_up.json()["settled"] is False

    detail = client.get(f"/api/conversations/{body['id']}").json()
    assert detail["writable"] is True
    assert [m["role"] for m in detail["messages"]] == ["user", "assistant"] * 2
    assert body["repaid"] == detail["repaid"] == []


def test_repayments_come_back_as_data() -> None:
    message = "Alice paid £60 for dinner for Alice, Bob and Cara. Bob's already paid her back £20."
    ledger = {
        **LEDGER,
        "repayments": [{"from_person": "Bob", "to_person": "Alice", "amount": "20.00"}],
    }
    settlement = {
        "transfers": [{"from_person": "Cara", "to_person": "Alice", "amount": "20.00"}],
        "explanation": "Cara pays Alice £20; Bob already has.",
    }

    def script(message: str) -> list[Step]:
        return [
            ("tool", "record_ledger", ledger),
            ("tool", "submit_settlement", settlement),
            ("text", "Cara pays Alice £20.00."),
        ]

    fake = FakeAnthropic(script)
    client = TestClient(create_app(SETTINGS, client_factory=fake.as_client, observability=False))
    body = client.post("/api/conversations", json={"question": message}).json()
    assert body["rejections"] == []
    repaid = [{"from_person": "Bob", "to_person": "Alice", "amount": "20.00"}]
    assert body["repaid"] == repaid
    # Another request (another pod) rebuilds them from the session's history.
    assert client.get(f"/api/conversations/{body['id']}").json()["repaid"] == repaid


def test_a_v1_chat_still_opens_when_its_ledger_predates_repayments(
    client: TestClient, fake: FakeAnthropic
) -> None:
    """A V1 session's accepted ledger has no `repayments`, which this release can't read. The
    chat still opens, read-only, with its messages; it just has no repayments to show."""
    old = fake.sessions.add("agent_test", 1, title="from v1")
    v1_ledger = {k: v for k, v in LEDGER.items() if k != "repayments"}
    use = event("agent.custom_tool_use", name="record_ledger", input=v1_ledger)
    old.log += [
        event("user.message", content=text_content(EVEN_SPLIT)),
        use,
        event(
            "user.custom_tool_result", custom_tool_use_id=use.id, content=text_content("Accepted.")
        ),
        event("agent.message", content=text_content(REPLY)),
        idle("end_turn"),
    ]
    detail = client.get(f"/api/conversations/{old.id}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["writable"] is False
    assert [m["text"] for m in body["messages"]] == [EVEN_SPLIT, REPLY]
    assert body["repaid"] == []


def test_a_chat_from_another_agent_version_is_read_only(
    client: TestClient, fake: FakeAnthropic
) -> None:
    old = fake.sessions.add("agent_test", 1, title="from v1")
    [summary] = client.get("/api/conversations").json()
    assert (summary["agent_version"], summary["writable"]) == (1, False)
    assert client.get(f"/api/conversations/{old.id}").json()["writable"] is False

    response = client.post(f"/api/conversations/{old.id}/messages", json={"question": "Hi"})
    assert response.status_code == 409
    assert "started on agent v1" in response.json()["detail"]
    assert old.log == []  # nothing was sent


def test_another_agents_sessions_are_not_served(client: TestClient, fake: FakeAnthropic) -> None:
    other = fake.sessions.add("agent_other", 2)
    assert client.get("/api/conversations").json() == []
    assert client.get(f"/api/conversations/{other.id}").status_code == 404
    response = client.post(f"/api/conversations/{other.id}/messages", json={"question": "Hi"})
    assert response.status_code == 404


def test_an_unknown_conversation_is_not_found(client: TestClient) -> None:
    assert client.get("/api/conversations/sesn_nope").status_code == 404


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/conversations", {"question": ""}),
        ("/api/conversations/sesn_1/messages", {}),
        ("/api/conversations/not-a-session/messages", {"question": "hi"}),
    ],
    ids=["empty-question", "no-question", "bad-id"],
)
def test_bad_requests_are_rejected(client: TestClient, path: str, body: dict[str, str]) -> None:
    assert client.post(path, json=body).status_code == 422


def test_health_checks_are_kept_out_of_the_access_log() -> None:
    import logging

    from tally.web.app import HideHealthChecks

    def access(path: str) -> logging.LogRecord:
        return logging.LogRecord(
            "uvicorn.access",
            logging.INFO,
            __file__,
            0,
            '%s - "%s %s HTTP/%s" %d',
            ("10.0.0.1:1234", "GET", path, "1.1", 200),
            None,
        )

    hide = HideHealthChecks()
    assert not hide.filter(access("/healthz"))
    assert hide.filter(access("/version"))
    assert hide.filter(access("/healthz?full=1"))  # only the exact probe path is hidden
    assert hide.filter(logging.LogRecord("x", logging.INFO, __file__, 0, "no args", None, None))
