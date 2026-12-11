# Phase 0 spike: how does the Anthropic provider version things?
#
# Local state, no cluster. `terraform_data.deployment` stands in for the Kubernetes Deployment: it
# consumes the agent version the way the real one will (as an env var), so `plan` shows whether a
# change to the prompt or the skill flows through to it in the same apply.
#
#   ANTHROPIC_API_KEY=<deploy key> terraform apply

terraform {
  required_version = ">= 1.11"
  required_providers {
    anthropic = {
      source  = "anthropics/anthropic"
      version = "= 0.1.0"
    }
  }
}

# Both IDs are guards: the provider stops if the key belongs to another organization or workspace.
# The API reports them in the `anthropic-organization-id` / `anthropic-workspace-id` response headers.
variable "anthropic_organization_id" {
  type = string
}

variable "anthropic_workspace_id" {
  type = string
}

provider "anthropic" {
  organization_id = var.anthropic_organization_id
  workspace_id    = var.anthropic_workspace_id
}

locals {
  agent_dir   = "${path.module}/../../agent"
  skill_dir   = "${local.agent_dir}/skills/money"
  tool_files  = sort(fileset("${local.agent_dir}/tools", "*.json"))
  tools       = [for f in local.tool_files : jsondecode(file("${local.agent_dir}/tools/${f}"))]
  skill_files = sort(fileset(local.skill_dir, "**"))
}

resource "anthropic_beta_skill" "money" {
  deletion_protection = false # spike only

  dynamic "file" {
    for_each = toset(local.skill_files)
    content {
      path    = "money/${file.value}"
      content = file("${local.skill_dir}/${file.value}")
    }
  }
}

resource "anthropic_beta_environment" "tally" {
  name                = "tally-spike"
  description         = "Phase 0 spike: Python standard library only, no network."
  deletion_protection = false # spike only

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
  name                = "Tally (spike)"
  description         = "Splits shared spending. Phase 0 provider spike."
  deletion_protection = false # spike only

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

  skills = [{
    custom = {
      skill_id = anthropic_beta_skill.money.id
      version  = anthropic_beta_skill.money.latest_version_id
    }
  }]
}

# Stands in for the Kubernetes Deployment's env vars.
resource "terraform_data" "deployment" {
  input = {
    TALLY_AGENT_ID       = anthropic_beta_agent.tally.id
    TALLY_AGENT_VERSION  = tostring(anthropic_beta_agent.tally.version)
    TALLY_ENVIRONMENT_ID = anthropic_beta_environment.tally.id
  }
}

output "agent_id" {
  value = anthropic_beta_agent.tally.id
}

output "agent_version" {
  value = anthropic_beta_agent.tally.version
}

output "environment_id" {
  value = anthropic_beta_environment.tally.id
}

output "skill_id" {
  value = anthropic_beta_skill.money.id
}

output "skill_version" {
  value = anthropic_beta_skill.money.latest_version_id
}
