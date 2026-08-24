terraform {
  required_version = ">= 1.9.0"

  required_providers {
    openstack = {
      source  = "terraform-provider-openstack/openstack"
      version = "3.4.0"
    }
    local = {
      source  = "hashicorp/local"
      version = "2.5.2"
    }
  }
}

provider "openstack" {
  cloud = var.openstack_cloud
}

module "testbed" {
  source = "../../modules/testbed"

  environment             = var.environment
  topology_source         = var.topology_source
  availability_zone       = var.availability_zone
  network_name            = var.network_name
  key_pair                = var.key_pair
  instances               = var.instances
  management_source_cidrs = var.management_source_cidrs
  inventory_output_path   = "${path.root}/../../../ansible/inventory/${var.environment}.addresses.yaml"
}

output "node_addresses" {
  value = module.testbed.node_addresses
}
