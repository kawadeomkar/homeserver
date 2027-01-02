---
paths:
  - "roles/truenas/**"
  - "group_vars/nas/**"
  - "group_vars/all/smb.yml"
  - "group_vars/all/storage.yml"
  - "group_vars/all/timemachine.yml"
  - "group_vars/all/windowsbackup.yml"
  - "truenas.yml"
  - "tests/unit/test_truenas_*.py"
  - "tests/integration/truenas*.yml"
  - "tests/integration/fake_truenas.py"
---
Before changing this, read `roles/truenas/README.md`: it holds the design of what you are changing, what it refuses and
why, and what was seen on the real machines.
