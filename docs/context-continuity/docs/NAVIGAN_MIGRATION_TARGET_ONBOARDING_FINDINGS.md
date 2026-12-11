# Migration target onboarding findings

## RetailFlow checkpoint, 11 December 2026

The guided production assessment loaded export `EXP-1a9922b3e97042b49e7d1e70792ce48f`, reviewed six image mappings and two StatefulSet claim bindings, and produced offline draft `VAL-b1a0175d09124f9688483b06e9d8b6e4`. It rendered 17 definitions. The claims remain covered by StatefulSet templates and require separate storage evidence.

The user confirmed there is no separate DEV cluster and selected the existing private production EKS cluster `dbs-sims-clus2` (`CLU-ab5d1625584e4c7197112c7c590698ae`, `ap-south-1`) for the first authenticated admission dry run. The shared validator remains the design for existing and future targets.

The read-only PROD preflight confirmed an active private-only endpoint, `API_AND_CONFIG_MAP` authentication, an active Migration API at checksum `rDcGATW2jbXjI16F9cOugJIU/1e2KQ27WW6DN7aeaoI=`, runtime validation disabled, and EKS admission, registry dispatch and fixed target unset. Validator ECS desired and running counts were zero and its IAM role lacked an EKS access entry. Production ledger entries `036` and `037` were absent. Private worker connectivity, scoped RBAC and the dry-run admission guard still need verification. WSL timed out at the private endpoint and the Headlamp identity could not list roles.

[Hosted build #2](https://github.com/shankamal/Navigan/actions/runs/48756102085) built the pinned validator revision `a999fbc45783f6a2d02fbc09fdd13c70fef6e384` and published the DEV image digest `sha256:95142f659bf338e045add555a96e84f7b1e1197e0132900d657fd4f04dba1c4f`. The hosted runner resolved the self-hosted runner queue blockage. WSL release attempts exposed dependency DNS and download failures, a full temporary filesystem, and build-log visibility issues. Confirm immutable artifact provenance and the production task's pull access as independent release checks.

Before this checkpoint, the source artifacts were collected and two historical Job runs were excluded with review receipts. Guided assessment initially failed to load eligible exports and mappings despite fresh target evidence. The nameless inventory fix restored eligible export selection, and the publication-binding fix restored reuse of the reviewed export. Preserve the export, assessment and preview bindings across retries. Use the guided choices for authorized repositories and captured claim candidates, and keep an authenticated workflow smoke check in the release checklist. Source export eligibility, offline rendering, live admission, and runtime readiness each have independent evidence.

## Follow-up for Navigan cluster provisioning and registration

These are requirements to carry forward for review. The [shared validator onboarding procedure](../../migration/shared-target-validator-onboarding.md) remains the implementation reference.

| Area | Provisioning or registration requirement |
| --- | --- |
| Platform prerequisites | Check that the environment's migration database and API support the shared registry before offering target validation. Surface missing migrations, API configuration, and artifact access as distinct blockers. |
| Target identity and connectivity | Use the registered cluster identity, customer, environment and platform. Use a worker network that can resolve and reach the target's private API and give operators a way to verify access from that network. |
| Executor identity | Use the approved per-target worker IAM role and scoped database identity. On EKS, verify the exact IAM principal can authenticate and that its Kubernetes RBAC covers only the reviewed namespaces and the required evidence reads. |
| Admission guard | Verify the dry-run policy and binding for the executor identity. Capture RBAC and admission enforcement as separate evidence. |
| Enrollment and lifecycle | Use the same audited registration for clusters created by Navigan and clusters enrolled later. Record approved namespace scope, current attestation, heartbeat, disablement and revocation. Make retries idempotent and show the specific remaining prerequisite to the operator. |
| Workload prerequisites | Surface target namespace and secret setup, reviewed storage class and StatefulSet claim behavior, target registry digest and workload pull authorization before execution review. Keep these checks distinct from an admission pass. |
| Acceptance evidence | Verify the first authenticated dry run and confirm it persists zero workload objects. Onboard a second target using the same procedure and verify isolation. Retain the evidence before reporting target readiness. |

## Production foundation preparation

Use `scripts/deploy-migration-api-prod.py --profile navigan --scoped-validator-foundation` from a clean, approved release checkout for the read-only readiness check. It checks the live API and Layout v2 collector baseline, matches ledger checksums for `034` and `035`, and reports the pending `036` and `037` files and missing NOLOGIN groups. The API package overlays only the shared validator modules onto the verified production ZIP.

After approval to create release artifacts, add `--prepare` to save the database prerequisite plan and the unexecuted API-only CloudFormation change set. Review the database change and role bootstrap separately. The saved API plan rechecks the schema ledger, group roles, package and release revision before applying the code. Executor activation, including private connectivity and admission enforcement, follows its own production approval.
