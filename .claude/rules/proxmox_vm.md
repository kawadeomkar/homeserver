---
paths:
  - "roles/proxmox_vm/**"
  - "group_vars/proxmox/vms.yml"
  - "group_vars/proxmox/storage.yml"
  - "group_vars/proxmox/haos.yml"
  - "tests/unit/test_proxmox_vm_plan.py"
  - "tests/integration/haos_power.yml"
  - "tests/integration/kubernetes.yml"
---
Before changing this, read `roles/proxmox_vm/README.md`: it holds the design of what you are changing, what it refuses and
why, and what was seen on the real machines.
