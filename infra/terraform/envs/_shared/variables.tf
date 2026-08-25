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
