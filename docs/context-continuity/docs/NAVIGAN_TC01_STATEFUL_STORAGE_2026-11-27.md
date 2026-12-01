# TC-01 StatefulSet storage — 27 November 2026

## 27 November 2026 — TC-01 StatefulSet storage rendering (local candidate)

- Production API remains at `c71af79758b45333f599cb45d6854dc19ed1c395`, checksum verified during prior release. User confirmed 123 focused WSL rendering tests passed, after 157 source-preparation and 122 dependency-enrollment tests (overlapping suites; do not sum as unique cases).
- Extended internal target manifest rendering to accept explicitly reviewed StatefulSet claim bindings for exact selected PVC identities and captured source inventory. The generated claim name and ordinal are consistency checks, not independent ownership proof. Require each active ordinal and captured source template/replica evidence, preserve source claim capacity/access/volume mode and require a consistent reviewed target mapping across replicas. Block standalone PVC definitions for represented claims and independently referenced claims in the selected manifests. Render only the StatefulSet template for those reviewed bindings; record represented identities separately; never silently omit unrelated missing definitions. No inference from claim naming alone.
- The candidate remains offline and not ready for execution. The strict existing preparation gate is unchanged. Reviewed binding inputs and inventory must be resolved from authenticated, version-bound backend records; no persistence or UI review workflow for these bindings exists yet. Source inventory does not prove actual PVC controller ownership. Existing target claims, retention policy, CSI provisioning/mount, target authorization and data migration are not established; workload-only scope retained. No Secret handling, registry publication, target cluster operations, or deployment added.
- Focused reconstructed-snapshot regression: 138 passed across rendering, scope, core and integration. WSL application and focused regression for this increment pending. No Git commit, push or production deployment. Shared collector compatibility review remains outstanding.
- Next: expose a governed preparation review with current source/target evidence and explicit binding confirmation; resolve standalone namespace-less dependency files without guessing identity; implement target resource conflict/reuse evidence, registry publication and authorized runtime validation. Avoid deploying disconnected helper increments.
- Handoff: [TC-01 StatefulSet storage](docs/NAVIGAN_TC01_STATEFUL_STORAGE_2026-11-27.md).

## Acceptance boundary

This is a deterministic preparation candidate only. Never use a user-supplied binding or stale inventory as trusted ownership evidence. A separately governed review, target collision checks, admission and runtime evidence are mandatory before migration.
