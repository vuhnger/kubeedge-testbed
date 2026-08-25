variable "management_source_cidrs" {
  type        = list(string)
  description = "IPv4 ranges allowed to reach SSH and the Kubernetes API on the bastion."
  default     = ["129.240.0.0/16", "193.157.0.0/16"]

  validation {
    condition     = length(var.management_source_cidrs) > 0 && !contains(var.management_source_cidrs, "0.0.0.0/0")
    error_message = "Name the ranges that need management access; 0.0.0.0/0 exposes SSH and the cluster API to the internet."
  }
}

variable "environment" {
  type = string
}

variable "topology_source" {
  type = string
}

variable "availability_zone" {
  type = string
}

variable "network_name" {
  type = string
}

variable "key_pair" {
  type = string
}

variable "instances" {
  type = list(object({
    name             = string
    role             = string
    operating_system = string
    flavor           = string
    image            = string
    labels           = map(string)
    root_disk        = string
  }))
}

variable "openstack_cloud" {
  type        = string
  default     = "nrec"
  description = "Name of the cloud entry in ~/.config/openstack/clouds.yaml."
}
