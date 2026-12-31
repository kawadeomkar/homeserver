---
paths:
  - "roles/tailscale_policy/**"
  - "group_vars/all/tailscale.yml"
  - "tailnet.yml"
  - "tests/unit/test_tailscale_policy_filters.py"
  - "tests/integration/tailnet.yml"
  - "tests/integration/test_tailnet_policy.py"
  - "tests/integration/fake_tailscale_api.py"
---
Before changing this, read `roles/tailscale_policy/README.md`: it holds the design of what you are changing, what it refuses and
why, and what was seen on the real tailnet. `group_vars/all/tailscale.yml` feeds `roles/proxmox_tailscale` too: read
its README as well before changing a value both read.
