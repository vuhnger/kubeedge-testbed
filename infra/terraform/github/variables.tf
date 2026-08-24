variable "owner" {
  type        = string
  default     = "vuhnger"
  description = "GitHub account that owns the repository."
}

variable "repository" {
  type        = string
  default     = "kubeedge-testbed"
  description = "Name of the repository holding the testbed."
}

variable "required_status_checks" {
  type        = list(string)
  default     = ["python", "go", "terraform", "manifests", "shell"]
  description = "Jobs from .github/workflows/validate.yaml that must pass before main accepts a merge."
}

variable "enable_branch_protection" {
  type        = bool
  default     = false
  description = "Branch protection on a private repository needs a paid GitHub plan. Leave false on the free plan."
}
