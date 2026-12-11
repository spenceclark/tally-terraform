# The Spaces bucket that holds Terraform state for the platform and application stacks.
#
# Run once, by hand, with local state. It lives outside the cluster's lifecycle: destroying the
# cluster must not take the state with it. Creating the first bucket on an account starts the Spaces
# subscription (from $5/month).
#
#   SPACES_ACCESS_KEY_ID=... SPACES_SECRET_ACCESS_KEY=... DIGITALOCEAN_TOKEN=... terraform apply

terraform {
  required_version = "~> 1.17.3"
  required_providers {
    digitalocean = {
      source  = "digitalocean/digitalocean"
      version = "~> 2.111"
    }
  }
}

variable "region" {
  type    = string
  default = "ams3"
}

variable "bucket_name" {
  type    = string
  default = "tally-terraform-state"
}

provider "digitalocean" {}

resource "digitalocean_spaces_bucket" "state" {
  name   = var.bucket_name
  region = var.region
  acl    = "private"

  # Every state write is kept, so a bad apply can be rolled back by restoring an object version.
  versioning {
    enabled = true
  }

  lifecycle {
    prevent_destroy = true
  }
}

output "bucket" {
  value = digitalocean_spaces_bucket.state.name
}

output "endpoint" {
  value = "https://${var.region}.digitaloceanspaces.com"
}
