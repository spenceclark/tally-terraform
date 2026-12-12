# The app on Kubernetes. No volume and no claim: conversations live in the managed sessions, so a
# pod holds nothing worth keeping and any pod can serve any conversation.

resource "kubernetes_namespace_v1" "tally" {
  metadata {
    name = var.namespace
  }
}

# The runtime key reaches the cluster through write-only data: Terraform sends it, and never
# records it in state or a plan file.
resource "kubernetes_secret_v1" "tally" {
  metadata {
    name      = "tally"
    namespace = kubernetes_namespace_v1.tally.metadata[0].name
  }

  data_wo = merge(
    { ANTHROPIC_API_KEY = var.anthropic_runtime_api_key },
    var.logfire_token == null ? {} : { LOGFIRE_TOKEN = var.logfire_token },
  )
  data_wo_revision = var.secrets_revision
}

locals {
  labels = { "app.kubernetes.io/name" = "tally" }
}

resource "kubernetes_deployment_v1" "tally" {
  metadata {
    name      = "tally"
    namespace = kubernetes_namespace_v1.tally.metadata[0].name
    labels    = local.labels
  }

  lifecycle {
    precondition {
      condition     = local.deployed_agent_version <= anthropic_beta_agent.tally.version
      error_message = "pinned_agent_version is newer than any version the agent has."
    }
  }

  # Wait for the new pods to be ready. If they never are, the apply fails here, after the agent
  # has already been updated: Terraform orders the two platforms, it can't roll one back.
  wait_for_rollout = true

  timeouts {
    create = "5m"
    update = "5m"
  }

  spec {
    replicas                  = 1
    min_ready_seconds         = 5
    progress_deadline_seconds = 180
    revision_history_limit    = 5

    selector {
      match_labels = local.labels
    }

    # One new pod starts before the old one stops: for a while both serve, each pinned to its
    # own agent version. The node has room for two (see terraform/evidence/platform-run-apply.txt).
    strategy {
      type = "RollingUpdate"
      rolling_update {
        max_surge       = "1"
        max_unavailable = "0"
      }
    }

    template {
      metadata {
        labels = merge(local.labels, {
          "tally/agent-version" = tostring(local.deployed_agent_version)
        })
        annotations = {
          # Pods restart when the secrets are re-sent; the secret itself has no checksum to watch.
          "tally/secrets-revision" = tostring(var.secrets_revision)
        }
      }

      spec {
        automount_service_account_token = false
        # Longer than one turn (~13 s), so a pod being replaced finishes the turn it's in.
        termination_grace_period_seconds = 60

        security_context {
          run_as_non_root = true
          run_as_user     = 1000 # the image's `tally` user; runAsNonRoot needs it numeric
          run_as_group    = 1000
          seccomp_profile {
            type = "RuntimeDefault"
          }
        }

        container {
          name  = "tally"
          image = var.image

          port {
            name           = "http"
            container_port = 8000
          }

          # The pairing this release made. The app pins new sessions to exactly this version, and
          # refuses to continue sessions pinned to any other.
          env {
            name  = "TALLY_AGENT_ID"
            value = anthropic_beta_agent.tally.id
          }
          env {
            name  = "TALLY_AGENT_VERSION"
            value = tostring(local.deployed_agent_version)
          }
          env {
            name  = "TALLY_ENVIRONMENT_ID"
            value = anthropic_beta_environment.tally.id
          }
          env {
            name  = "TALLY_COMMIT"
            value = var.commit
          }
          env {
            name = "ANTHROPIC_API_KEY"
            value_from {
              secret_key_ref {
                name = kubernetes_secret_v1.tally.metadata[0].name
                key  = "ANTHROPIC_API_KEY"
              }
            }
          }
          env {
            name = "LOGFIRE_TOKEN"
            value_from {
              secret_key_ref {
                name     = kubernetes_secret_v1.tally.metadata[0].name
                key      = "LOGFIRE_TOKEN"
                optional = true
              }
            }
          }

          # Sized for a single s-1vcpu-2gb node with two pods during a rollout. The request is
          # what the scheduler reserves. No CPU limit: startup is Python imports (Logfire
          # mostly), and a 500m limit made it take 13 s on the node, twice as long as unthrottled.
          resources {
            requests = {
              cpu    = "100m"
              memory = "192Mi"
            }
            limits = {
              memory = "384Mi"
            }
          }

          # The first check waits out startup, so a normal start logs no "probe failed" warnings.
          readiness_probe {
            http_get {
              path = "/healthz"
              port = "http"
            }
            initial_delay_seconds = 10
            period_seconds        = 5
            failure_threshold     = 3
          }

          liveness_probe {
            http_get {
              path = "/healthz"
              port = "http"
            }
            initial_delay_seconds = 30
            period_seconds        = 20
            failure_threshold     = 3
          }

          # Give the Service time to stop routing here before the process gets SIGTERM.
          lifecycle {
            pre_stop {
              exec {
                command = ["sleep", "5"]
              }
            }
          }

          security_context {
            allow_privilege_escalation = false
            capabilities {
              drop = ["ALL"]
            }
          }
        }
      }
    }
  }
}

# Cluster-internal only. The demo reaches it with `kubectl port-forward`: no load balancer.
resource "kubernetes_service_v1" "tally" {
  metadata {
    name      = "tally"
    namespace = kubernetes_namespace_v1.tally.metadata[0].name
    labels    = local.labels
  }

  spec {
    selector = local.labels
    port {
      name        = "http"
      port        = 80
      target_port = "http"
    }
  }
}
