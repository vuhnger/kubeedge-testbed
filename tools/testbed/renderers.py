from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

import yaml

from .topology import CLOUD_ROLE, EDGE_ROLE, Node, Topology

TERRAFORM_VARIABLES_PATH = "infra/terraform/envs/{environment}/topology.auto.tfvars.json"
ANSIBLE_INVENTORY_PATH = "infra/ansible/inventory/{environment}.static.yaml"
CLUSTER_CONFIGMAP_PATH = "workloads/overlays/{environment}/generated/testbed-topology.yaml"
CLOUDCORE_VALUES_PATH = "platform/overlays/{environment}/cloudcore-values.yaml"
EDGEMESH_VALUES_PATH = "platform/overlays/{environment}/edgemesh-values.yaml"

DEFAULT_ROOT_DISK = "volume"

CONFIGMAP_NAME = "testbed-topology"
CONFIGMAP_NAMESPACE = "testbed-system"


def render_all(topology: Topology) -> dict[str, str]:
    rendered = {
        ANSIBLE_INVENTORY_PATH.format(environment=topology.environment): render_ansible_inventory(topology),
    }
    if topology.cluster:
        path = CLUSTER_CONFIGMAP_PATH.format(environment=topology.environment)
        rendered[path] = render_cluster_configmap(topology)
    if topology.provider == "openstack":
        path = TERRAFORM_VARIABLES_PATH.format(environment=topology.environment)
        rendered[path] = render_terraform_variables(topology)
    if topology.cluster:
        path = CLOUDCORE_VALUES_PATH.format(environment=topology.environment)
        rendered[path] = render_cloudcore_values(topology)
        path = EDGEMESH_VALUES_PATH.format(environment=topology.environment)
        rendered[path] = render_edgemesh_values(topology)
    return rendered


class RenderError(ValueError):
    pass


def render_edgemesh_values(topology: Topology) -> str:
    cloud_nodes = topology.nodes_with_role(CLOUD_ROLE)
    advertise_address = topology.cluster.get("advertise_address")

    if not cloud_nodes:
        raise RenderError(f"{topology.environment} declares no cloud node to relay the tunnel through")
    if not advertise_address:
        raise RenderError(
            f"{topology.environment} has no cluster.advertise_address, so the EdgeMesh agents would "
            "get no relay node. Without one the libp2p peers never find each other and every "
            "cross-node service dial fails with 'failed to find any peer in table', which looks "
            "like a broken workload rather than a missing address."
        )

    agent: dict[str, Any] = {
        "relayNodes": [{"nodeName": cloud_nodes[0].name, "advertiseAddress": [advertise_address]}]
    }

    patch = {
        "apiVersion": "helm.toolkit.fluxcd.io/v2",
        "kind": "HelmRelease",
        "metadata": {"name": "edgemesh", "namespace": "kubeedge"},
        "spec": {"values": {"agent": agent}},
    }
    return _to_yaml(patch)


def render_cloudcore_values(topology: Topology) -> str:
    cloud_hub: dict[str, Any] = {"nodeLimit": topology.cluster.get("edge_node_limit", 10)}
    advertise_address = topology.cluster.get("advertise_address")
    if advertise_address:
        cloud_hub["advertiseAddress"] = [advertise_address]

    patch = {
        "apiVersion": "helm.toolkit.fluxcd.io/v2",
        "kind": "HelmRelease",
        "metadata": {"name": "cloudcore", "namespace": "kubeedge"},
        "spec": {"values": {"cloudCore": {"modules": {"cloudHub": cloud_hub}}}},
    }
    return _to_yaml(patch)


def render_terraform_variables(topology: Topology) -> str:
    settings = topology.provider_settings
    variables = {
        "environment": topology.environment,
        "topology_source": str(topology.source_path),
        "availability_zone": settings.get("availability_zone"),
        "network_name": settings.get("network"),
        "key_pair": topology.ssh_key_pair,
        "instances": [_terraform_instance(node, settings) for node in topology.nodes],
    }
    return json.dumps(variables, indent=2, sort_keys=True) + "\n"


def _terraform_instance(node: Node, settings: Mapping[str, Any]) -> dict[str, Any]:
    image_key = "cloud_image" if node.role == CLOUD_ROLE else "edge_image"
    return {
        "name": node.name,
        "role": node.role,
        "operating_system": node.operating_system,
        "flavor": node.placement["flavor"],
        "image": settings.get(image_key),
        "labels": dict(node.labels),
        "root_disk": str(node.placement.get("root_disk") or DEFAULT_ROOT_DISK),
    }


def render_ansible_inventory(topology: Topology) -> str:
    inventory = {
        "all": {
            "children": {
                CLOUD_ROLE: {"hosts": _inventory_hosts(topology, CLOUD_ROLE)},
                EDGE_ROLE: {
                    "hosts": _inventory_hosts(topology, EDGE_ROLE),
                    "vars": _edge_connection_vars(topology),
                },
            },
            "vars": {
                "testbed_generated_by": _generated_by(topology),
                "testbed_environment": topology.environment,
                "testbed_provider": topology.provider,
            },
        },
    }
    return _to_yaml(inventory)


def _edge_connection_vars(topology: Topology) -> dict[str, Any]:
    cloud_nodes = topology.nodes_with_role(CLOUD_ROLE)
    if not cloud_nodes:
        return {}
    jump_user = topology.ssh_user_for(cloud_nodes[0])
    jump_host = "{{ hostvars['" + cloud_nodes[0].name + "'].ansible_host }}"
    return {
        "ansible_ssh_common_args": (
            f"-o ProxyJump={jump_user}@{jump_host} -o StrictHostKeyChecking=accept-new"
        ),
    }


def _inventory_hosts(topology: Topology, role: str) -> dict[str, dict[str, Any]]:
    return {node.name: _inventory_host(topology, node) for node in topology.nodes_with_role(role)}


def _inventory_host(topology: Topology, node: Node) -> dict[str, Any]:
    host: dict[str, Any] = {
        "ansible_user": topology.ssh_user_for(node),
        "testbed_role": node.role,
        "testbed_labels": dict(node.labels),
        "testbed_os": node.operating_system,
        "testbed_control_interface": node.interfaces.get("control"),
        "testbed_data_interface": node.interfaces.get("data"),
        "testbed_cpu_millicores": node.resources.cpu_millicores,
        "testbed_memory_mb": node.resources.memory_mb,
    }
    address = node.placement.get("address")
    if address:
        host["ansible_host"] = address
    return host


def render_cluster_configmap(topology: Topology) -> str:
    payload = {
        "environment": topology.environment,
        "provider": topology.provider,
        "nodes": [_configmap_node(node) for node in topology.nodes],
    }
    configmap = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {
            "name": CONFIGMAP_NAME,
            "namespace": CONFIGMAP_NAMESPACE,
            "annotations": {"testbed.thesis.uio.no/generated-by": _generated_by(topology)},
        },
        "data": {
            "environment": topology.environment,
            "topology.json": json.dumps(payload, indent=2, sort_keys=True) + "\n",
        },
    }
    return _to_yaml(configmap)


def _configmap_node(node: Node) -> dict[str, Any]:
    return {
        "name": node.name,
        "role": node.role,
        "operatingSystem": node.operating_system,
        "labels": dict(node.labels),
        "interfaces": dict(node.interfaces),
        "resources": {
            "cpuMillicores": node.resources.cpu_millicores,
            "memoryMb": node.resources.memory_mb,
        },
    }


def _generated_by(topology: Topology) -> str:
    return f"tools/testbed from {topology.source_path}; do not edit by hand"


class _BlockStyleDumper(yaml.SafeDumper):
    pass


def _represent_multiline_string(dumper: yaml.SafeDumper, value: str) -> yaml.ScalarNode:
    style = "|" if "\n" in value else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=style)


_BlockStyleDumper.add_representer(str, _represent_multiline_string)


def _to_yaml(document: Mapping[str, Any]) -> str:
    return yaml.dump(
        document,
        Dumper=_BlockStyleDumper,
        sort_keys=False,
        default_flow_style=False,
        width=120,
    )
