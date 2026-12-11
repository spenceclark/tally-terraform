# TerraFormTally

Tally, the bill splitter, released to two platforms from one commit: the agent to Claude Managed
Agents and the web app to Kubernetes, both with Terraform and GitHub Actions. Work in progress for
the article "One Commit, Two Platforms" (plan: `terraform-article-outline.md`).

Built from two earlier versions:
- [Tally](https://github.com/spenceclark/Tally): the self-hosted original. The chat page and
  API come from here.
- [Tally on Claude Managed Agents](https://github.com/spenceclark/cma-tallky): the session client,
  models, evals and agent config come from here.

```text
agent/instructions.md          the system prompt
agent/tools/*.json             custom tool schemas: the agent/app contract
agent/skills/money/            penny-exact splitting, uploaded as a skill
src/tally/client.py            sessions: pinned to one agent version, state rebuilt from history
src/tally/web/                 FastAPI + chat page over sessions; no database, no volume
src/tally/evals.py             13 eval cases, a pass/fail release check
tests/test_contract.py         fails if agent/tools/ and the Pydantic models disagree
```

## Run locally

Needs [uv](https://docs.astral.sh/uv/) and an agent whose custom tools match `agent/tools/`.

```powershell
uv sync
copy .env.example .env    # then fill in the key and the agent ID, version and environment ID
uv run tally serve        # http://127.0.0.1:8000
uv run tally settle "Alice paid £60 for dinner for Alice, Bob and Cara."
uv run tally eval
```

Or in a container:

```powershell
docker build -t tally .
docker run -p 8000:8000 --env-file .env tally
```

`GET /version` reports the commit and agent version the running release was configured with.

## Agent versions

Each release talks to exactly one agent version (`TALLY_AGENT_VERSION`), and every session it
creates is pinned to it. A conversation started on another version is shown read-only: posting to
it returns 409, because this release's checks only understand its own version's tool contract.

## Quality gate

```powershell
uv run ruff check .
uv run ruff format --check .
uv run pyright
uv run pytest
```
