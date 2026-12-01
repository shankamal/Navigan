# Navigan current state

## Batch 2 local checkpoint

- WSL worktree `~/Navigan-batch02-main`, branch `feature/migration-batch02`, based on `2f531e8`.
- Recovered export revision handling and namespace ambiguity reporting. Added stale-evidence guidance, export handoff and input styling, and offline reporting for verified controller-managed claim bindings.
- Focused backend suites passed in WSL on Python 3.14.4. The latest target-package, rendering, and preview run passed 72 tests. Frontend typecheck passed, 56 workflow tests passed, and both focused export handoff cases passed.
- The previously saved report showed 0 of 22 source definitions verified. The updated code still needs assessment against the actual export. Visual verification and live private EKS validation remain pending.
- The approved Batch 2 design reuses the existing PROD ECS placement with a dedicated validator task and scoped role. The target `dbs-sims-clus2` is private-only and the existing worker subnets are in the target VPC. Validator network reachability and Kubernetes authorization still need verification.
- The admission candidate adds server-side plan sealing, independent approval, queued jobs, a dedicated validator image and ECS template, and redacted admission results in the existing plan UI. WSL passed 74 focused backend tests, frontend typecheck, 21 frontend tests, disposable PostgreSQL migrations through 035 and validator grant checks. The local AMD64 validator image `navigan/batch02-validator:local-3d7bdfb3a9` built and imported successfully. No image was pushed and no PROD deployment has been verified.
- The quota increment passed 14 focused WSL tests and frontend typecheck. It displays policy counts and coverage status from lease-bound ResourceQuota and LimitRange reads. A subsequent draft compares rendered workloads and claims with the pinned target inventory for scheduling and StorageClass/CSI evidence. The placement draft still needs WSL tests. Actual scheduling, free quota headroom, and CSI provisioning or mounting require further evidence.

## Verified baseline

- Batch 1 reached GitHub main in [PR #35](https://github.com/shankamal/Navigan/pull/35) at [cce8048](https://github.com/shankamal/Navigan/commit/cce8048402084915a2f8d84f4d25524e8ef4bd50). All four GitHub CI workflows passed on the reviewed head `27b1b79`.
- The 30 November release handoff records the Batch 1 PROD rollout. The saved validation draft reported 0 of 22 selected source definitions verified. Retain this as diagnostic evidence. Live DEV/PROD parity was not verified during PR #35.
- The two local Dockerfile permission edits and GuardDuty source reconciliation were outside PR #35. Their source integration and validation remain open. The production migration ledger also remains a separate reconciliation item.
- Batch 2 recovery work may exist in the user's WSL checkout or saved patch. Its exact diff and test status need local verification.

See [ACTIVE_TASK.md](ACTIVE_TASK.md) for the next action and [README.md](README.md) for historical references.
