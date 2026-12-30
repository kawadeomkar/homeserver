---
paths:
  - "roles/proxmox_tailscale/**"
  - "group_vars/proxmox/tailscale.yml"
  - "group_vars/all/tailscale.yml"
  - "tests/unit/test_proxmox_tailscale_filters.py"
  - "tests/integration/proxmox_tailscale.yml"
  - "tests/integration/test_tailscale.py"
  - "tests/integration/fake_tailscale.py"
  - "tests/integration/fake_tailscale_bin/**"
---
Before changing this, read `roles/proxmox_tailscale/README.md`: it holds the design of what you are changing, what it refuses and
why, and what was seen on the real machines.
