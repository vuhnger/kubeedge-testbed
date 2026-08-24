output "repository_url" {
  description = "HTTPS clone URL of the repository these settings apply to."
  value       = github_repository.testbed.http_clone_url
}
