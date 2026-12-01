# Batch 2 workload migration scope

Persistent data migration is handled outside Navigan. The workload planning UI has no data migration strategy selector. Navigan continues to include PVC definitions and check target storage mappings, capacity, access modes, and CSI compatibility.

New saves use the existing external-data value. New validation drafts can use older saved workload scopes with legacy data-strategy values. Their digests still bind the exact saved scope. Existing validation records preserve their original evidence and decisions. Create a fresh validation draft to use the new behavior.

This change adds no infrastructure or database migration. The Batch 2 validator stack was last reported at zero tasks. The latest reported PROD UI draft showed 0 of 22 source definitions verified. Source preparation and authorized target validation remain separate prerequisites for workload execution.

Run the focused migration planning, readiness, storage and validation tests on the Batch 2 branch before release. After the matching frontend and API are released through the existing PROD process, reopen the pilot scope, check PVC mappings and create a fresh validation draft. Confirm that the dropdown and the strategy-conflict blocker are absent and review any remaining source and target findings.
