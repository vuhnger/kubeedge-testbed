output "node_addresses" {
  description = "Public address of every instance in the testbed, keyed by node name."
  value = {
    for name, instance in openstack_compute_instance_v2.node :
    name => {
      ipv4 = instance.access_ip_v4
      ipv6 = instance.access_ip_v6
    }
  }
}

output "security_group_name" {
  description = "Name of the security group every testbed instance is a member of."
  value       = openstack_networking_secgroup_v2.testbed.name
}
