---
paths:
  - "roles/opnsense/**"
  - "group_vars/all/router.yml"
  - "group_vars/all/lan.yml"
  - "group_vars/router/**"
  - "router.yml"
  - "tests/unit/test_opnsense_*.py"
  - "tests/integration/router.yml"
  - "tests/integration/test_opnsense.py"
  - "tests/integration/test_opnsense_nat.py"
  - "tests/integration/fake_opnsense.py"
---
Before changing this, read `roles/opnsense/README.md`: it holds the design of what you are changing, what it refuses and
why, and what was seen on the real machines.
