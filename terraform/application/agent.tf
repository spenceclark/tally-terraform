# The managed agent, built from the files in agent/: the same files the app's contract tests
# check against its Pydantic models.

locals {
  agent_dir   = "${path.module}/../../agent"
  skill_dir   = "${local.agent_dir}/skills/money"
  tool_files  = sort(fileset("${local.agent_dir}/tools", "*.json"))
  tools       = [for f in local.tool_files : jsondecode(file("${local.agent_dir}/tools/${f}"))]
  skill_files = sort(fileset(local.skill_dir, "**"))
}

# A change to any file publishes a new skill version. Never rename or replace this resource:
# destroying a skill deletes all of its versions, including the ones older agent versions pin.
resource "anthropic_beta_skill" "money" {
  deletion_protection = var.deletion_protection

  dynamic "file" {
    for_each = toset(local.skill_files)
    content {
      path    = "money/${file.value}"
      content = file("${local.skill_dir}/${file.value}")
    }
  }
}

# Environments aren't versioned: a change here reaches every agent version at once. Keep it out
# of releases that change the agent's contract.
resource "anthropic_beta_environment" "tally" {
  name                = "tally"
  description         = "Tally's sandbox: Python standard library only, no network."
  deletion_protection = var.deletion_protection

  config = {
    cloud = {
      networking = {
        limited = {
          allow_package_managers = false
          allow_mcp_servers      = false
          allowed_hosts          = []
        }
      }
    }
  }
}

resource "anthropic_beta_agent" "tally" {
  name                = "Tally"
  description         = "Works out who owes whom from a description of shared spending."
  deletion_protection = var.deletion_protection

  model  = { id = "claude-sonnet-5-5" }
  system = file("${local.agent_dir}/instructions.md")

  tools = concat(
    [{
      agent_toolset_20260401 = {
        default_config = { enabled = true, permission_policy = "always_allow" }
        configs = [
          { web_fetch = { enabled = false } },
          { web_search = { enabled = false } },
        ]
      }
    }],
    [for t in local.tools : {
      custom = {
        name         = t.name
        description  = t.description
        input_schema = jsonencode(t.input_schema)
      }
    }],
  )

  # Pinned, not "latest": each agent version keeps the skill version it was released with.
  skills = [{
    custom = {
      skill_id = anthropic_beta_skill.money.id
      version  = anthropic_beta_skill.money.latest_version_id
    }
  }]
}
