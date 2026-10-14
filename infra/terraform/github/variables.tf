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
