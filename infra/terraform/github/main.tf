resource "github_repository" "testbed" {
  name        = var.repository
  description = "KubeEdge and EdgeMesh testbed for OpenWrt-class edge nodes"
  visibility  = "private"

  has_issues   = true
  has_projects = false
  has_wiki     = false

  allow_merge_commit     = false
  allow_squash_merge     = true
  allow_rebase_merge     = false
  allow_auto_merge       = true
  delete_branch_on_merge = true


  lifecycle {
    prevent_destroy = true
  }
}

resource "github_repository_vulnerability_alerts" "testbed" {
  repository = github_repository.testbed.name
  enabled    = true
}

resource "github_workflow_repository_permissions" "testbed" {
  repository                       = github_repository.testbed.name
  default_workflow_permissions     = "read"
  can_approve_pull_request_reviews = true
}

resource "github_branch_default" "main" {
  repository = github_repository.testbed.name
  branch     = "main"
}

resource "github_branch_protection" "main" {
  count = var.enable_branch_protection ? 1 : 0

  repository_id                   = github_repository.testbed.node_id
  pattern                         = "main"
  enforce_admins                  = false
  required_linear_history         = true
  allows_force_pushes             = false
  allows_deletions                = false
  require_conversation_resolution = true

  required_status_checks {
    strict   = true
    contexts = var.required_status_checks
  }
}
