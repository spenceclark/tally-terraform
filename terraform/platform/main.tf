# The platform: one small DigitalOcean Kubernetes cluster, created for the experiment and destroyed
# afterwards. Provisioned and destroyed by .github/workflows/platform.yml, never by a release.
#
# The application stack doesn't read this state. It gets a kubeconfig for whatever cluster it's
# pointed at, so it works the same against any other cluster.

terraform {
  required_version = "~> 1.17.3"

  # State lives in the Spaces bucket made by terraform/bootstrap, outside the cluster's lifecycle.
  # Credentials come from AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY (the Spaces key pair).
  backend "s3" {
    endpoints = { s3 = "https://ams3.digitaloceanspaces.com" }
    bucket    = "tally-terraform-state"
    key       = "platform/terraform.tfstate"

    # Spaces is S3-compatible but not AWS: skip the AWS-only checks (per DigitalOcean's guide).
    skip_credentials_validation = true
    skip_requesting_account_id  = true
    skip_metadata_api_check     = true
    skip_region_validation      = true
    skip_s3_checksum            = true
    region                      = "us-east-1"

    # Lock with a conditional write (If-None-Match). Spaces honours it: tested 11 Dec.
    use_lockfile = true
  }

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

variable "cluster_name" {
  type    = string
  default = "tally"
}

# An exact DOKS slug, not "latest 1.37": otherwise a new patch release would turn an unchanged
# apply into a cluster upgrade. `doctl kubernetes options versions` lists what's available.
variable "kubernetes_version" {
  type    = string
  default = "1.37.2-do.1"
}

# The smallest size DOKS offers ($12/month, $0.018/hour on 11 Dec).
variable "node_size" {
  type    = string
  default = "s-1vcpu-2gb"
}

variable "node_count" {
  type    = number
  default = 1
}

provider "digitalocean" {}

resource "digitalocean_kubernetes_cluster" "tally" {
  name    = var.cluster_name
  region  = var.region
  version = var.kubernetes_version

  ha            = false # a single control plane is free; HA isn't needed for the experiment
  auto_upgrade  = false # upgrades only through this file
  surge_upgrade = false

  # On destroy, also delete load balancers and volumes that Kubernetes created, so nothing
  # chargeable outlives the cluster.
  destroy_all_associated_resources = true

  tags = ["tally", "terraform"]

  node_pool {
    name       = "default"
    size       = var.node_size
    node_count = var.node_count
    tags       = ["tally"]
  }
}

# Deliberately no kubeconfig output: it's an admin credential. (It is still in the state file,
# which is why the state bucket is private and only the platform and release workflows can read it.)
output "cluster_name" {
  value = digitalocean_kubernetes_cluster.tally.name
}

output "cluster_id" {
  value = digitalocean_kubernetes_cluster.tally.id
}

output "region" {
  value = digitalocean_kubernetes_cluster.tally.region
}

output "kubernetes_version" {
  value = digitalocean_kubernetes_cluster.tally.version
}
