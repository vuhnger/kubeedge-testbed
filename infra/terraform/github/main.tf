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
