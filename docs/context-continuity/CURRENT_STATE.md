# Navigan current state

## Batch 2 local checkpoint

- WSL worktree `~/Navigan-batch02-main`, branch `feature/migration-batch02`, based on `2f531e8`.
- Recovered export revision handling and namespace ambiguity reporting. Added stale-evidence guidance, export handoff and input styling, and offline reporting for verified controller-managed claim bindings.
- Focused backend suites passed in WSL on Python 3.14.4. The latest target-package, rendering, and preview run passed 72 tests. Frontend typecheck passed, 56 workflow tests passed, and both focused export handoff cases passed.
- The previously saved report showed 0 of 22 source definitions verified. The updated code still needs assessment against the actual export. Visual verification and live private EKS validation remain pending.

## Verified baseline

- Batch 1 reached GitHub main in [PR #35](https://github.com/shankamal/Navigan/pull/35) at [cce8048](https://github.com/shankamal/Navigan/commit/cce8048402084915a2f8d84f4d25524e8ef4bd50). All four GitHub CI workflows passed on the reviewed head `27b1b79`.
- The 30 November release handoff records the Batch 1 PROD rollout. The saved validation draft reported 0 of 22 selected source definitions verified. Retain this as diagnostic evidence. Live DEV/PROD parity was not verified during PR #35.
- The two local Dockerfile permission edits and GuardDuty source reconciliation were outside PR #35. Their source integration and validation remain open. The production migration ledger also remains a separate reconciliation item.
- Batch 2 recovery work may exist in the user's WSL checkout or saved patch. Its exact diff and test status need local verification.

See [ACTIVE_TASK.md](ACTIVE_TASK.md) for the next action and [README.md](README.md) for historical references.
