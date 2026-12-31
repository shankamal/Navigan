# PR126 governed bootstrap execution — draft review checkpoint

## Verified baseline and authorization — 31 December 2026
- GitHub main `3bbb50b3e0f65a960bff10257a46010b477b702a` (PR125); operator receipt shows PROD frontend task 137, rollback 136, database revision 045, unchanged backend. No live AWS inspection in this session and no new production or customer changes.
- User approved the dedicated bootstrap executor, browser-based customer authorization, additive DB changes, consolidated UI, publication of a draft PR and GitHub CI. Merge, production preview/execution and live customer authorization remain separate gates. DEV deployment is not requested.
- Local isolated candidate `e720d1c99d275e3b7a79dd8d164ce73b2b97d90d` (synthetic history, not an upstream Git SHA); reconstructed 44-path implementation delta only. All existing base blobs or new-path absence were checked on exact GitHub main. Reviewed implementation manifest SHA256 `2dc553cc1ed7a39af8a9928ee591d25425eca0ff2f8453c7ff8b5c09ff97829c`. A dedicated continuity checkpoint accompanies the draft; existing historical pointer documents remain unchanged. No unrelated baseline or synthetic history published.

## Implemented candidate
- Dedicated create-only, separately authorized PLAN/APPLY worker, immutable certificate, separate independent approval, attempt and provider-result binding, encrypted versioned artifact/state storage and account-global lineage reservation; no existing cluster runner changes.
- Browser customer grants scoped to one request and verified AWS account. Exact pinned image, module and plan identity; no arbitrary browser input accepted as Terraform source or runtime command. Opt-in release configuration and JWT GET/POST execution path; generated OpenAPI and SAM contracts.
- Migration 046 adds an immutable execution ledger and restricted DB grants. Existing manually completed records are preserved; governed requests cannot fall through to legacy names-only verification or external-ID auto-registration. Final verification checks role identities, trust, tags, boundaries and attached policies before registering the provisioning external ID. Full inline-policy verification is by APPLY worker; independent current inline-policy recheck is not implemented through discovery.
- Engineer and architect use state-specific next actions and independent approvals in the existing Navigan UI. Historical connections/BRQs/lineages generate a scoped ownership-review workflow. Previous tenant identity, raw state and credentials are not returned. Both historical review findings remain blocked until a safe retirement or adoption workflow has authoritative evidence. The Treadstone draft and previous account state/KMS must remain intact.

## Actual local test evidence
- Full frontend: 89 files, 943 tests passed; TypeScript and Next production build passed. OpenAPI generated exactly and route allowlist regression fixed.
- 68 governed bootstrap tests passed; 123 existing environment/cloud-connection/onboarding/discovery/SAM regression tests passed using exact unchanged source overlays.
- Two real PostgreSQL tests added but skipped locally (no disposable DB). Local runtime has no Docker/Terraform/PostgreSQL/cfn-lint; actual runner image/provider, real database migration, CloudFormation/IAM/CodeBuild and authenticated browser AWS behavior not independently verified.

## Next action / release blockers
1. Publish as draft for CI only. Capture exact upstream commit, actual PR and CI job results. Correct failures within approved scope; do not label the draft complete merely because ordinary CI passes.
2. Validate PostgreSQL 046 permissions/constraints and dedicated pinned runner/provider execution with no production/customer mutation. Resolve remaining account-state reconciliation design and safe handling before asserting end-to-end onboarding. No customer WSL workaround.
3. Consolidate scoped PROD preview/deploy/rollback packaging for frontend, EnvironmentFunction, additive migration and dedicated infrastructure. Confirm unrelated runtime components unchanged. Separate approvals required for merge, production execution and customer AWS changes. No safe deployment command exists yet.

Historical continuity preserved in prior repository docs and version 4 of the private implementation checkpoint.

## Legacy ownership retirement resolution — subsequent PR126 candidate

- The retired legacy workspace receipt is operator evidence, not an automatic authorization. It remains private, outside source control. An existing trusted platform migration-owner DB administrator can register a strictly scoped verified receipt; API principals have SELECT only. The registrar provides a no-write preview and requires matching scope digest for a transaction protected by the physical-account lock. No competing prior governed lineage is permitted.
- Separate authenticated Architect review of the exact registered evidence and historical facts is mandatory. The reviewer cannot be the custodian, request creator or review requester. The worker and control plane revalidate the retirement proof, previous connection revocation, retained eligible KMS reference and absence of conflicting names; normal independent plan and execution gates remain enforced. Fresh accounts use the unchanged no-history path. No existing Terraform state is imported, modified, destroyed or uploaded.
- Local focused tests passed (71 existing governed bootstrap and new retirement-path tests, 3 registration tests and 8 frontend component tests). Real PostgreSQL privilege/constraint integration and comprehensive repository CI must run against this exact revision before merger. No production/customer changes occurred; actual registration, independent review and authenticated onboarding remain pending. Release gate still requires exact merged-source preview and distinct promotion approval.
