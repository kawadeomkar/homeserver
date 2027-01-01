#!/usr/bin/python

DOCUMENTATION = r"""
---
module: contract_read
short_description: Compare the shapes of a machine's answers with its fake's
description:
  - Makes every read of one system on the module's own fixed list (C(module_utils/contract_reads.py)), each one a
    role's code makes too, and compares each answer's shape, its key paths and types, with the fake's in O(fakes).
  - Takes no read as an option, so it can be asked for nothing outside its list, which only reads.
  - Returns the differences alone, each a path the fake's answer has too. No value, no key the fake does not have and
    no message of the machine's leaves the module.
  - A machine or a read that does not answer is reported, not a failure of the task; the caller decides what it means.
options:
  system:
    description:
      - The system to read. V(nas), V(router) and V(tailnet) are read through their APIs and V(cluster) with
        C(talosctl), from the machine the module runs on; V(proxmox) with C(pvesh get) and C(qm guest cmd) on the host.
    type: str
    choices: [nas, proxmox, router, tailnet, cluster]
    required: true
  fakes:
    description: The fake's shapes, by read, as C(tests/integration/contract_fakes.py) prints them for this system.
    type: dict
    required: true
  hosts:
    description: The NAS's addresses, in the order to try them, or the router's one.
    type: list
    elements: str
    default: []
  port:
    description: The port the NAS's or the router's API answers on.
    type: int
    default: 443
  key:
    description: The NAS's API key, the router's, or the tailnet policy client's id.
    type: str
    default: ""
  secret:
    description: The router's API secret, or the tailnet policy client's.
    type: str
    default: ""
  validate_certs:
    description: Whether to check the NAS's or the router's certificate chain.
    type: bool
    default: false
  cert_sha256:
    description:
      - The SHA-256 of the certificate the NAS or the router must present before the key is sent. Without it and
        without O(validate_certs), nothing is sent.
    type: str
    default: ""
  url:
    description: Tailscale's API, C(https) and without a slash at its end.
    type: str
    default: ""
  ca:
    description: A CA file to check O(url)'s certificate with; empty, the system's.
    type: str
    default: ""
  nodes:
    description: The cluster's nodes' addresses.
    type: list
    elements: str
    default: []
  talosconfig:
    description: The talosconfig C(talosctl) reads the nodes with, whose CA each node's certificate is checked against.
    type: str
    default: ""
  timeout:
    description: Seconds each read may take.
    type: int
    default: 30
attributes:
  check_mode:
    support: full
  diff_mode:
    support: none
  platform:
    platforms: posix
extends_documentation_fragment:
  - ansible.builtin.action_common_attributes
"""

EXAMPLES = r"""
- name: Compare the NAS's answers with its fake's
  contract_read:
    system: nas
    fakes: "{{ contracts_fakes.nas }}"
    hosts: ["{{ truenas_static_address }}"]
    key: "{{ vault_truenas_api_key }}"
    cert_sha256: "{{ truenas_api_cert_sha256 }}"
  register: found
"""

RETURN = r"""
reads:
  description:
    - Every read, in the list's order, with the roles that make it and its C(differences), each the path and both
      sides' types in words, and C(nothing), which side, when the two answers shared no path to compare; or, for
      a read without an answer, C(unread), why.
  type: list
  elements: dict
  returned: always
  sample:
    - name: pool.query
      by: [truenas, status]
      differences: [{path: "[].healthy", fake: boolean, machine: missing}]
"""

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.contract_reads import compare, shapes


def main():
    module = AnsibleModule(
        argument_spec=dict(
            system=dict(type="str", choices=["nas", "proxmox", "router", "tailnet", "cluster"], required=True),
            fakes=dict(type="dict", required=True),
            hosts=dict(type="list", elements="str", default=[]),
            port=dict(type="int", default=443),
            key=dict(type="str", default="", no_log=True),
            secret=dict(type="str", default="", no_log=True),
            validate_certs=dict(type="bool", default=False),
            cert_sha256=dict(type="str", default=""),
            url=dict(type="str", default=""),
            ca=dict(type="str", default=""),
            nodes=dict(type="list", elements="str", default=[]),
            talosconfig=dict(type="str", default=""),
            timeout=dict(type="int", default=30),
        ),
        supports_check_mode=True,
    )
    system = module.params["system"]
    given = {**module.params, "hosts": [host for host in module.params["hosts"] if host]}
    try:
        reads = compare(system, module.params["fakes"], shapes(system, given))
    except Exception as error:  # noqa: BLE001 - its text, or a traceback's, may quote what the machine answered
        module.fail_json(msg=f"{system}: the reads failed ({type(error).__name__})")
    module.exit_json(changed=False, reads=reads)


if __name__ == "__main__":
    main()
