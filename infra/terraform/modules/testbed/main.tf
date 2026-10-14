locals {
  instances_by_name = { for instance in var.instances : instance.name => instance }

  root_volume_gb = { debian = 20, openwrt = 8 }

  cluster_ports = {
    kubernetes_api  = 6443
    cloudhub_quic   = 10001
    cloudhub_ws     = 10000
    cloudstream     = 10003
    edgemesh_tunnel = 20006
  }
}

resource "openstack_networking_secgroup_v2" "testbed" {
  name        = "${var.environment}-testbed"
  description = "KubeEdge testbed ${var.environment}, generated from ${var.topology_source}"
}

resource "openstack_networking_secgroup_v2" "bastion" {
  name        = "${var.environment}-testbed-bastion"
  description = "Management ingress for the cloud node only, generated from ${var.topology_source}"
}

resource "openstack_networking_secgroup_rule_v2" "ssh_from_management" {
  for_each = toset(var.management_source_cidrs)

  security_group_id = openstack_networking_secgroup_v2.bastion.id
  direction         = "ingress"
  ethertype         = "IPv4"
  protocol          = "tcp"
  port_range_min    = 22
  port_range_max    = 22
  remote_ip_prefix  = each.value
}

resource "openstack_networking_secgroup_rule_v2" "kubernetes_api_from_management" {
  for_each = toset(var.management_source_cidrs)

  security_group_id = openstack_networking_secgroup_v2.bastion.id
  direction         = "ingress"
  ethertype         = "IPv4"
  protocol          = "tcp"
  port_range_min    = local.cluster_ports.kubernetes_api
  port_range_max    = local.cluster_ports.kubernetes_api
  remote_ip_prefix  = each.value
}

resource "openstack_networking_secgroup_rule_v2" "within_testbed_tcp" {
  security_group_id = openstack_networking_secgroup_v2.testbed.id
  direction         = "ingress"
  ethertype         = "IPv4"
  protocol          = "tcp"
  remote_group_id   = openstack_networking_secgroup_v2.testbed.id
}

resource "openstack_networking_secgroup_rule_v2" "within_testbed_udp" {
  security_group_id = openstack_networking_secgroup_v2.testbed.id
  direction         = "ingress"
  ethertype         = "IPv4"
  protocol          = "udp"
  remote_group_id   = openstack_networking_secgroup_v2.testbed.id
}

resource "openstack_networking_secgroup_rule_v2" "within_testbed_icmp" {
  security_group_id = openstack_networking_secgroup_v2.testbed.id
  direction         = "ingress"
  ethertype         = "IPv4"
  protocol          = "icmp"
  remote_group_id   = openstack_networking_secgroup_v2.testbed.id
}

data "openstack_images_image_v2" "instance_image" {
  for_each = local.instances_by_name

  name        = each.value.image
  most_recent = true
}

resource "openstack_compute_instance_v2" "node" {
  for_each = local.instances_by_name

  name              = each.value.name
  flavor_name       = each.value.flavor
  availability_zone = var.availability_zone
  key_pair          = each.value.operating_system == "openwrt" ? null : var.key_pair
  security_groups = each.value.role == "cloud" ? [
    openstack_networking_secgroup_v2.testbed.name,
    openstack_networking_secgroup_v2.bastion.name,
  ] : [openstack_networking_secgroup_v2.testbed.name]

  image_id = each.value.root_disk == "volume" ? null : data.openstack_images_image_v2.instance_image[each.key].id

  dynamic "block_device" {
    for_each = each.value.root_disk == "volume" ? [each.value] : []

    content {
      uuid                  = data.openstack_images_image_v2.instance_image[each.key].id
      source_type           = "image"
      destination_type      = "volume"
      volume_size           = local.root_volume_gb[each.value.operating_system]
      boot_index            = 0
      delete_on_termination = true
    }
  }

  network {
    name = var.network_name
  }

  metadata = {
    managed_by      = "tools/testbed"
    topology_source = var.topology_source
    testbed_role    = each.value.role
  }
}

resource "local_file" "ansible_addresses" {
  filename        = "${path.root}/../../../ansible/inventory/${var.environment}.addresses.yaml"
  file_permission = "0644"

  content = yamlencode({
    all = {
      hosts = {
        for name, instance in openstack_compute_instance_v2.node :
        name => {
          ansible_host = instance.access_ip_v4
        }
      }
    }
  })
}
