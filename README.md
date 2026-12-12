# Terraform and Tally

Tally, the bill splitter, released to two platforms from one commit: the agent to Claude Managed
Agents and the web app to Kubernetes, both with Terraform and GitHub Actions. Written for
the article ["One Commit, Two Platforms"](https://spencerclark.dev/blog/one-commit-two-platforms/).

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
src/tally/evals.py             15 eval cases, a pass/fail release check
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

## Deploy it yourself

Three Terraform stacks, each with its own lifecycle:

```text
terraform/bootstrap/     the Spaces bucket that holds the other two stacks' state (local state)
terraform/platform/      the DOKS cluster: one small node, created and destroyed by hand
terraform/application/   the agent, skill and environment on Claude Managed Agents, plus the
                         namespace, secret, Deployment and Service on the cluster
```

### Setup

You need a DigitalOcean account, a Claude Console organization with Managed Agents, and a fork of
this repository.

1. **Two Anthropic API keys.** A *deploy* key, which Terraform uses to manage the agent, and a
   *runtime* key, which the app uses to run sessions. Keep them separate: the runtime key goes into
   the cluster, the deploy key never does.
2. **DigitalOcean.** A personal access token, plus a Spaces access key pair.
3. **The state bucket**, once, from your machine:

   ```powershell
   $env:DIGITALOCEAN_TOKEN = "..."; $env:SPACES_ACCESS_KEY_ID = "..."; $env:SPACES_SECRET_ACCESS_KEY = "..."
   terraform -chdir=terraform/bootstrap init
   terraform -chdir=terraform/bootstrap apply
   ```

   The bucket is private and versioned, and has `prevent_destroy`. Its state stays local and
   gitignored. If you change the bucket name or region, change the `backend "s3"` blocks too.
4. **A GitHub environment called `production`**, limited to the `main` branch:
   - Secrets: `ANTHROPIC_DEPLOY_API_KEY`, `ANTHROPIC_RUNTIME_API_KEY`, `DIGITALOCEAN_TOKEN`,
     `SPACES_ACCESS_KEY_ID`, `SPACES_SECRET_ACCESS_KEY`, `LOGFIRE_TOKEN` (optional).
   - Variables: `ANTHROPIC_ORGANIZATION_ID`, `ANTHROPIC_WORKSPACE_ID`, `DO_REGION` (e.g. `ams3`).
5. **The cluster:** run the **platform** workflow with `apply` (about 8 minutes). Run it with
   `plan` first if you like.
6. **The first release:** run the **release** workflow by hand, or merge a change to `main`.

### Release

A merge to `main` that touches `src/`, `agent/`, `terraform/application/`, the `Dockerfile` or the
dependencies runs the **release** workflow:

1. **checks**: lint, types, tests, `terraform fmt` and `validate` (the same as on a pull request).
2. **image**: build, push to GHCR by digest, and check it can be pulled anonymously.
3. **deploy**: one `terraform apply`. If the agent changed, it publishes a new agent version
   first, and the Deployment rolls out pods pinned to that version. The apply fails if the rollout
   doesn't finish. The job summary shows the release manifest: commit, image digest, agent ID and
   version, skill version, environment.
4. **verify**: `GET /version` must match the manifest, and a smoke conversation must settle on
   that agent version.
5. **evaluate**: the 15 eval cases must pass.

All production runs share one concurrency group: one runs at a time, and a run is never cancelled
part-way. GitHub keeps only the newest waiting run, so merges in quick succession can skip one. Old conversations
stay readable after a release, but they're read-only on the new version (see *Agent versions*).

### Rollback

To put an earlier release's image and agent version back, run the **release** workflow by hand
with three values from that release's manifest (in its job summary): `image` (the digest), `commit`
and `agent_version`. It skips the checks, build and evals, applies `main`'s Terraform with that
image pinned to that agent version, and smoke-tests it. Conversations from that version are
writable again.

Everything else comes from `main`, so this isn't the earlier release exactly. Any change `main` has
made to the Deployment stays in place. If `main`'s agent files match the published agent, nothing
is republished; if they differ, the apply also publishes a new agent version (that the pods don't
use).

A rollback isn't sticky: the next release from `main` deploys `main` again. Fix `main` (or revert
the change) before merging anything else. Don't roll back by reverting the agent's Terraform: that
publishes a *new* agent version with the old definition, and every conversation on the current
version becomes read-only.

### Teardown

Application first, then the cluster. The agent, skill and environment have deletion protection, so
turn it off with an apply, then destroy. From your machine, with the release you're removing
(its image and commit, from the manifest):

```powershell
$env:AWS_ACCESS_KEY_ID = "<Spaces key>"; $env:AWS_SECRET_ACCESS_KEY = "<Spaces secret>"
$env:ANTHROPIC_API_KEY = "<deploy key>"; $env:DIGITALOCEAN_ACCESS_TOKEN = "<DO token>"
doctl kubernetes cluster kubeconfig save tally --expiry-seconds 3600
$env:KUBE_CONFIG_PATH = "$HOME\.kube\config"
$env:TF_VAR_anthropic_organization_id = "..."; $env:TF_VAR_anthropic_workspace_id = "..."
$env:TF_VAR_anthropic_runtime_api_key = "<runtime key>"
$env:TF_VAR_image = "<image digest>"; $env:TF_VAR_commit = "<commit>"
terraform -chdir=terraform/application init
terraform -chdir=terraform/application apply -var deletion_protection=false
terraform -chdir=terraform/application destroy -var deletion_protection=false
```

The environment and the skill (with all its versions) are deleted. The agent is only *archived*,
because the API has no way to delete an agent: it stays listed, and no new sessions can start on it.
Sessions aren't Terraform-managed, so existing ones are left as they are.

Then run the **platform** workflow with `destroy` and type `destroy tally` to confirm. The cluster
is created with `destroy_all_associated_resources`, so its volumes and load balancers go with it.
DigitalOcean deletes it in the background for a minute or two after the workflow finishes, so
check the control panel (or `doctl kubernetes cluster list`) afterwards.

The state bucket stays: it holds the (now empty) state of both stacks. Delete it by hand, after
removing `prevent_destroy`, only if you're done for good.

While the cluster is gone, a merge to `main` that triggers a release fails at the deploy step.

## Quality gate

```powershell
uv run ruff check .
uv run ruff format --check .
uv run pyright
uv run pytest
```
