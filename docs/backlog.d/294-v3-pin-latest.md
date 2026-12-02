---
number: 294
rank: 112
title: Version-addressable v3 loader
stage: 'Research · costs (arms.load_costs, pre-registration check)'
size: S
status: proposed
---
- **294. Version-addressable v3 loader.** Value: ADR 0084 amendment 2026-12-02 (b), pin rule: from the merge of `cor-2026-11-15.6`, a new v3 pre-registration pins the latest published v3 version, and `.5` is priced only for registrations made before that merge. Today `load_costs` finds one v3 file (`cost_of_record_v3.yaml`, `.5`). Acceptance: version-addressable v3 loader. `load_costs` resolves `config/cost_of_record_<version>.yaml` from the pin, so `.5` pins keep resolving without editing `arm_costs.yaml`. The pre-registration check refuses a v3 pin older than the latest version published before the registration's timestamp. Test: a registration dated after the `.6` merge that pins `.5` raises. Must land before the first `.6` screen is registered.
