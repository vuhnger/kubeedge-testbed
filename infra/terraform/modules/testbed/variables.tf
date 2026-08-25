variable "environment" {
  type        = string
  description = "Testbed environment this stack belongs to, matching topology/<environment>.yaml."
}

variable "topology_source" {
  type        = string
  description = "Repository path of the topology file these variables were generated from."
}

variable "availability_zone" {
  type        = string
  description = "NREC availability zone the instances are created in."
}

variable "network_name" {
  type        = string
  description = "Name of the NREC network the instances attach to."
}

variable "key_pair" {
  type        = string
  description = "Name of the OpenStack key pair injected into instances that support cloud-init."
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
  description = "Instances to create, generated from the topology file by tools/testbed."
}

variable "root_volume_gb_per_os" {
  type        = map(number)
  default     = { debian = 20, openwrt = 8 }
  description = "Size of the root volume created for each instance, keyed by operating system."
}

variable "inventory_output_path" {
  type        = string
  description = "Path the Ansible address inventory is written to after apply."
}
