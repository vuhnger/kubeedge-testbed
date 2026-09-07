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
