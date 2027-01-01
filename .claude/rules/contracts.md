---
paths:
  - "roles/contracts/**"
  - "group_vars/*/contracts.yml"
  - "contracts.yml"
  - "scripts/runbooks/contracts.md"
  - "tests/unit/test_contract_*.py"
  - "tests/policy/test_contracts.py"
  - "tests/integration/test_contracts.py"
  - "tests/integration/contract_fakes.py"
---
Before changing this, read `roles/contracts/README.md`: it holds the design of what you are changing, what may leave the
machines and what never does, and why. The repository is public: nothing here may print a value or a machine's own name.
