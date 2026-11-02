terraform {
  required_version = ">= 1.9.0"

  required_providers {
    openstack = {
      source  = "terraform-provider-openstack/openstack"
      version = "3.4.0"
    }
  }
}

provider "openstack" {
  cloud = "nrec"
}

variable "management_source_cidrs" {
  type        = list(string)
  description = "IPv4 ranges allowed to reach SSH and the Kubernetes API on the bastion."
  default     = ["129.240.0.0/16", "193.157.0.0/16"]

  validation {
    condition     = length(var.management_source_cidrs) > 0 && !contains(var.management_source_cidrs, "0.0.0.0/0")
    error_message = "Name the ranges that need management access; 0.0.0.0/0 exposes SSH and the cluster API to the internet."
  }
}

locals {
  topology = yamldecode(file("${path.module}/../../topology.yaml"))
  images   = yamldecode(file("${path.module}/../../versions.yaml")).vm_images
  management_rules = {
    for rule in setproduct(var.management_source_cidrs, [22, 6443]) : "${rule[0]}:${rule[1]}" => rule
  }
}

resource "openstack_networking_secgroup_v2" "testbed" {
  name        = "testbed"
  description = "Traffic between the KubeEdge testbed nodes"
}

resource "openstack_networking_secgroup_v2" "bastion" {
  name        = "testbed-bastion"
  description = "Management ingress for the cloud node only"
}

resource "openstack_networking_secgroup_rule_v2" "management" {
  for_each = local.management_rules

  security_group_id = openstack_networking_secgroup_v2.bastion.id
  direction         = "ingress"
  ethertype         = "IPv4"
  protocol          = "tcp"
  port_range_min    = each.value[1]
  port_range_max    = each.value[1]
  remote_ip_prefix  = each.value[0]
}

resource "openstack_networking_secgroup_rule_v2" "within_testbed" {
  for_each = toset(["tcp", "udp", "icmp"])

  security_group_id = openstack_networking_secgroup_v2.testbed.id
  direction         = "ingress"
  ethertype         = "IPv4"
  protocol          = each.value
  remote_group_id   = openstack_networking_secgroup_v2.testbed.id
}

data "openstack_images_image_v2" "by_role" {
  for_each = local.images

  name        = each.value
  most_recent = true
}

resource "openstack_compute_instance_v2" "node" {
  for_each = local.topology.nodes

  name              = each.key
  flavor_name       = each.value.flavor
  availability_zone = local.topology.availability_zone
  key_pair          = each.value.role == "cloud" ? local.topology.key_pair : null
  image_id          = data.openstack_images_image_v2.by_role[each.value.role].id
  security_groups = each.value.role == "cloud" ? [
    openstack_networking_secgroup_v2.testbed.name,
    openstack_networking_secgroup_v2.bastion.name,
  ] : [openstack_networking_secgroup_v2.testbed.name]

  network {
    name = local.topology.network
  }
}
