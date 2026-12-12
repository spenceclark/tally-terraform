# The application stack: the managed agent on Anthropic's platform and the app on Kubernetes,
# released together by one apply (.github/workflows/release.yml).
#
#   agent.tf       the agent, its skill and its environment (Anthropic provider)
#   kubernetes.tf  the namespace, the runtime key, the Deployment and the Service
#
# The agent's version flows into the Deployment through the dependency graph: change the prompt,
# a tool or the skill and the same apply publishes a new agent version and rolls out pods that pin
# it. Terraform orders the two; it doesn't make them atomic.
#
# The cluster comes from a kubeconfig (KUBE_CONFIG_PATH), not from the platform state, so this
# stack works against any Kubernetes cluster.

terraform {
  required_version = "~> 1.17.3"

  backend "s3" {
    endpoints = { s3 = "https://ams3.digitaloceanspaces.com" }
    bucket    = "tally-terraform-state"
    key       = "application/terraform.tfstate"

    skip_credentials_validation = true
    skip_requesting_account_id  = true
    skip_metadata_api_check     = true
    skip_region_validation      = true
    skip_s3_checksum            = true
    region                      = "us-east-1"
    use_lockfile                = true
  }

  required_providers {
    anthropic = {
      source  = "anthropics/anthropic"
      version = "= 0.1.0"
    }
    kubernetes = {
      source  = "hashicorp/kubernetes"
      version = "~> 3.6.0"
    }
  }
}

# --------------------------------------------------------------------------- inputs

# Both IDs are guards: the provider stops if the key belongs to another organization or workspace.
variable "anthropic_organization_id" {
  type = string
}

variable "anthropic_workspace_id" {
  type = string
}

# The release's image, by digest: a tag can be moved, a digest can't.
variable "image" {
  type        = string
  description = "e.g. ghcr.io/owner/repo@sha256:..."

  validation {
    condition     = can(regex("@sha256:[0-9a-f]{64}$", var.image))
    error_message = "The image must be pinned by digest (…@sha256:<64 hex>)."
  }
}

variable "commit" {
  type        = string
  description = "The Git SHA being released, shown by the app's /version."
}

# Empty for a normal release: the pods use the agent version this apply leaves current. A rollback
# sets it, with the image and commit of an earlier release, to put that exact pairing back without
# touching the agent. A string, because the workflow passes an empty input as "", not null.
variable "pinned_agent_version" {
  type    = string
  default = ""

  validation {
    condition     = can(regex("^([1-9][0-9]*)?$", var.pinned_agent_version))
    error_message = "pinned_agent_version must be empty or a version number like 2."
  }
}

locals {
  # The agent version the pods talk to.
  deployed_agent_version = (
    var.pinned_agent_version == ""
    ? anthropic_beta_agent.tally.version
    : tonumber(var.pinned_agent_version)
  )
}

# The app's own API key: a different key from the one Terraform deploys with. Ephemeral, so it
# reaches the cluster through a write-only argument and is never stored in state or a saved plan.
variable "anthropic_runtime_api_key" {
  type      = string
  sensitive = true
  ephemeral = true
}

variable "logfire_token" {
  type      = string
  sensitive = true
  ephemeral = true
  default   = null
}

# Write-only values can't be compared with what's deployed, so Terraform only re-sends them when
# this number changes. Bump it after rotating a key.
variable "secrets_revision" {
  type    = number
  default = 1
}

# On for real use. Destroying the skill deletes every version of it, which breaks every older
# agent version that pins one, so a destroy should be a deliberate two-step: set false, apply, destroy.
variable "deletion_protection" {
  type    = bool
  default = true
}

variable "namespace" {
  type    = string
  default = "tally"
}

provider "anthropic" {
  organization_id = var.anthropic_organization_id
  workspace_id    = var.anthropic_workspace_id
}

provider "kubernetes" {}

# --------------------------------------------------------------------------- the release manifest

output "release" {
  description = "What this apply released: the pairing of app and agent."
  value = {
    commit         = var.commit
    image          = var.image
    agent_id       = anthropic_beta_agent.tally.id
    agent_version  = local.deployed_agent_version       # what the pods use
    agent_latest   = anthropic_beta_agent.tally.version # what this config last published
    pinned         = var.pinned_agent_version != ""     # true for a rollback
    skill_id       = anthropic_beta_skill.money.id
    skill_version  = anthropic_beta_skill.money.latest_version_id
    environment_id = anthropic_beta_environment.tally.id
    namespace      = kubernetes_namespace_v1.tally.metadata[0].name
    deployment     = kubernetes_deployment_v1.tally.metadata[0].name
  }
}
