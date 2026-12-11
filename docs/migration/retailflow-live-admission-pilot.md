# RetailFlow live admission pilot

Review plan, 11 December 2026. Approval covers preparation of this plan. Each production infrastructure change, validator activation, and validation submission follows its existing approval process.

## Scope and baseline

| Item | Reviewed value |
| --- | --- |
| Target | Existing Navigan-managed EKS cluster `dbs-sims-clus2`, `CLU-ab5d1625584e4c7197112c7c590698ae`, `ap-south-1` |
| Namespace | `retailflow` |
| Source export | `EXP-1a9922b3e97042b49e7d1e70792ce48f` |
| Offline comparison | `VAL-07f5acba650c4263957113cc8d307d57`, 17 rendered definitions, two controller-managed claims, six image publication requests |
| Production prerequisites | Database 036 and 037 and the API foundation are deployed. Live admission and registry dispatch are disabled. |
| Existing worker | ECS validator service is idle at zero tasks. Its current task points at a collector image. Its task role has no EKS access entry. |
| Verified network evidence | The managed CodeBuild installer reached and authenticated to the private EKS API. Reachability from the ECS validator runtime remains unverified. |

The pilot goal is one authenticated Kubernetes server-side admission dry run. Keep staging, traffic changes, data movement and workload deployment as later gates. Image publication requests and controller-managed claim mappings in the offline preview are planning evidence.

## Execution path

Use the **existing Navigan Migration Management workflow and ECS validator service** for one approved job. Reuse the private EKS transport, server-side renderer, approval checks, and audit records. Keep the cluster system repository within its system-utilities scope.

The offline result exposes a report. Navigan stores private rendered task inputs when it prepares a live-enabled plan. Create a fresh live draft from the approved export and reviewed mappings when the executor is ready. Compare its package and scope with the offline baseline and review any difference before submission. Use the server-produced inputs.

### Gates in order

| Gate | Action and evidence required |
| --- | --- |
| **1. Approve the managed setup path** | The existing CodeBuild installer completed the read-only inspection. Review and release the fixed bootstrap operation, then approve its run for the registered target and reviewed namespace. |
| **2. Prepare the scoped worker** | Review promotion or pull authorization for the built validator digest `sha256:95142f659bf338e045add555a96e84f7b1e1197e0132900d657fd4f04dba1c4f`. Prepare a validator task revision, the dedicated database login and task identity, and private connectivity. Keep service desired count at zero while preparing. |
| **3. Verify Kubernetes safeguards** | Verify the exact target, the `retailflow` namespace, the fail-closed dry-run policy and binding, and the scoped RBAC. Once the bootstrap receipt has been reviewed, obtain separate approval to map the dedicated worker role to the validator group. Verify effective access and safeguards for that identity before the worker can issue workload requests. |
| **4. Prove readiness and enable the pilot** | Enroll only the reviewed target and namespace. Attest from the worker network and verify the fresh heartbeat. Use a reviewed PROD registry activation release. The current PROD foundation release helper stages disabled dispatch, and its fixed-target option uses the legacy path. Review the missing registry activation release control and verify the registration scope before enabling dispatch. |
| **5. Run one approved validation** | Refresh target evidence, create the live draft, and review the per-resource scope. Submit and obtain independent approval. Run one admission job. The worker sends namespaced create requests with `dryRun=All` and strict field validation. Capture accepted, rejected and blocked results and verify no workload changes persisted. |

## Review tools

- `scripts/prepare-validator-bootstrap.py` renders a private review directory from the exact EKS cluster ARN, workload namespace, and reviewed worker task role. It emits separate dry-run policy and RBAC YAML plus the proposed EKS access entry. The namespace reader grants only `get` on the exact Namespace. Verify the admission guard before establishing the worker's group binding and EKS access. The renderer performs no AWS or cluster calls.
- `scripts/deploy-migration-api-prod.py --scoped-validator-activation FOUNDATION_PLAN --pilot-target-id CLU_ID --pilot-namespace NAMESPACE` is a read-only preflight. It checks the reviewed deployed foundation code, database migrations, JWT route ownership, and that the requested registration is the sole enabled registration with current attestation and heartbeat. Add `--prepare` only after release preparation approval. That prepares a configuration-only change set. The saved plan rechecks the package checksum, exact template scope, and registration before execution. Missing or differently protected routes block preparation and must be reviewed separately.
- Keep the approved pilot as the only enabled registration while the PROD dispatch flags are active for this proof. The registry flags are service-wide. The API and worker enforce each target's registered scope. Further enrollment and continuing dispatch require their own review.
- The exact authorized private bootstrap operation and worker identities still need verification in production. Use these review artifacts to plan the changes. Applying the artifacts, changing AWS access, starting the worker, and enabling dispatch are distinct production steps.

## Managed private inspection

The review candidate adds a fixed inspection operation to both maintained installer buildspecs. It uses the existing CodeBuild project and its private EKS service identity. The inspection path accepts the registered target and approved namespace, reads the named Kubernetes objects, emits a sanitized summary, and exits before connector installation. The outcome reports configuration presence and content. It does not attest dry-run enforcement for the actual validator identity.

From a clean reviewed checkout, use the launcher without `--start` to verify the production registry, private endpoint, installer role and VPC, and whether the exact reviewed buildspec is installed.

```bash
python scripts/inspect-validator-prerequisites-prod.py --profile navigan \
  --target-id CLU-ab5d1625584e4c7197112c7c590698ae --namespace retailflow
```

A result of `reviewedBuildspecInstalled: false` requires a separate review of the installed and proposed CodeBuild source definitions and an approved installer release. Once the reviewed definition is installed and a production inspection is approved, run the same launcher with `--start --request-id <approved-request-id>`. The request uses the existing installation payload field and the fixed project buildspec. The launcher refuses to start a build with a different definition. Use the returned build ID to review its CloudWatch evidence. Report missing or mismatched objects before proposing any reconciliation.

The PROD Prototype inspection `NaviganClusterInstaller:f80abe76-c563-41e5-b649-c7ac38cd7828` completed for `dbs-sims-clus2`. It reported an absent `retailflow` namespace and absent validator guard and RBAC objects.

## Managed private bootstrap

The bootstrap candidate creates the exact workload namespace when absent, reads back the dry-run policy and its completed type check, verifies the denying binding, and then creates and verifies the scoped roles and bindings. It reuses matching objects and stops on drift. An interrupted run may leave matching objects in place. Inspect the failure before resuming with a new approved request ID.

Use the launcher with `--bootstrap` for the read-only preflight. The bootstrap uses the separate `NAVIGAN_VALIDATOR_BOOTSTRAP` input, which the routine connector caller's environment-override policy excludes. Before the first write, verify the installed buildspec and live caller permissions. After execution approval, add `--start --request-id <approved-request-id>` and retain the build receipt. `BOOTSTRAP_COMPLETED` verifies the named objects' live configuration. Effective authorization and dry-run behavior for the worker identity require their own pilot evidence.

## Completion and stop conditions

- Record the live plan ID, job ID, target ID, approved namespace, package digest, executor registration revision, and sanitized admission results. Mark rejected or blocked resources with an actionable reason. Track runtime and storage evidence in the later staging gate.
- Verify the guard through its live policy and binding, the worker's scope, and the dry-run request and receipt evidence. Use authorized audit or before-and-after object evidence to corroborate zero persistence. A normal write to production is outside the pilot. Prove denial of non-dry-run writes in an approved disposable environment or through existing verified guard evidence.
- Stop on unavailable bootstrap access, wrong cluster or namespace, missing guard, stale registration or package, unexpected requests, or missing runtime evidence for the private worker path. Take no further dispatch after a failed gate.
- After the pilot, disable dispatch and return the worker service to zero unless a later approval covers continued use. Revoke the target binding when required by the approved rollback plan. Preserve the result and existing offline previews.

## Review dependencies

- [Migration reference architecture](migration-reference-architecture.md)
- [Shared target validator onboarding](shared-target-validator-onboarding.md)
- [Validator worker configuration](../../infrastructure/modules/migration-management/validation-worker-service.yaml)
- [Kubernetes validator RBAC and dry-run guard](../../infrastructure/modules/migration-management/validation-worker-rbac.yaml)
