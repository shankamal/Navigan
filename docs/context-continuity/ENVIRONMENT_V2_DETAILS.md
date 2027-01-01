# Environment-2.0 Phase 1 · 1 January 2027

## Baseline and scope

The user requested a parallel workflow in the Navigan workspace, one validated step at a time. This milestone covers the sidebar and five environment details. Keep existing connections and the original Environments workflow. Retiring code or data requires separate dependency, migration, retention and rollback review after full validation.

The previous pointer files stopped at PR124. Git history on main confirms PR125 (`3bbb50b`, consolidated environment wizard and revisions), PR126 (`d2089a4`, governed bootstrap and migration 046) and PR127 (`82f83eb09b691958dd261905c531340d0fa8f373`, bootstrap status and expired-plan recovery with migration 047). The older architecture note describing Environment Management as absent is obsolete. The current module, API contracts and role checks govern this work.

The operator's 1 January receipt records PR127 PROD verification, migration 047 committed, EnvironmentFunction and policy updated, healthy frontend task 139 and previous task 138. No customer mutation, Terraform apply or cluster restart was reported. No live AWS check was performed here. Authenticated bootstrap recovery, fresh planning authorization and customer administrator access work remain separate. Preserve existing requests, ownership evidence and approval boundaries.

## Local implementation

The isolated checkout started clean at the main commit above. Implementation commit `7389b9c431d6fb815c1392ec19cd1080e7a4029c` on `feat/environment-v2-details` changes seven frontend files. SHA256 of the full-index binary implementation diff is `62d4160a4c2d95efe4d61a9127c9445ffa6dd655b45127dd0e1188701a9a36f2`. This checkpoint and the two continuity pointers follow in a documentation commit.

- `frontend/src/shared/components/app-shell.tsx` and `frontend/src/app/(workspace)/environment-v2/page.tsx` add a separate menu entry, breadcrumb and route. Both navigation and the page require the Cloud Engineer role and effective `environment.create` permission.
- `frontend/src/modules/environment-management/components/environment-v2.tsx` and `environment-v2.css` reuse the workspace scope, authenticated customer services, environment metadata and registered cloud connection list. Only active customers with supported AWS/EKS metadata and their own verified connections can pass. The account supplies a supported default region or the engineer selects one. Environment type comes from metadata. The name must be nonblank and at most 150 characters.
- Check details refreshes customer, connection and metadata reads. A change in customer, account binding, region, type or name invalidates the result. Missing connections link to the selected customer's Cloud Accounts. API errors block confirmation and offer retry. The check does not reserve a name, test live cloud access or attest resource readiness.
- `frontend/tests/app-shell.test.tsx`, `frontend/tests/environment-v2.test.tsx` and `frontend/scripts/check-environments.mjs` cover navigation, permissions, customer isolation, changes in eligibility, errors, retries, desktop and mobile behavior, and read-only requests.

The remaining setup steps are informational. Form edits are local to the page. No draft writes, discovery, provisioning, approval, new API, backend, schema, IAM, dependency or infrastructure changes. No publication, merge, deployment or customer action.

## Verification and next action

- Before editing, 73 tests passed across the shell and existing environment suites. Final focused tests passed 43/43 in India time. The complete final frontend suite passed 966/966 in 90 files under UTC. TypeScript, Prettier, the Next production build and Git whitespace checks passed.
- An earlier India-time suite run passed 963 tests and failed two Upgrade scheduling cases. Both failures reproduced on the unmodified PR127 source. The tests use local noon on 1 January 2027 as a future time. It had passed in India during validation. The Upgrade file passed 35/35 under UTC before noon UTC. Expect those fixtures to expire in CI too. Keep any scheduling-test correction separate.
- The bundled browser launcher lacked its executable and the Playwright download was blocked. A temporary Chromium 158 installation outside the checkout ran the repository scripts with synthetic identity and intercepted APIs. The new route passed at 1440 and 390 pixels with zero platform writes. Existing environment, login, customer and dual runtime configuration checks passed. No live customer or authenticated PROD acceptance was attempted.
- Next obtain publication approval for this candidate, verify the main branch and reviewed delta again, then publish for CI. Require separate merge and production approvals. Validate real Cloud Engineer scope, unauthorized direct access, a missing connection and the existing wizard after an approved rollout. For Phase 2, review the existing registered-connection discovery contract and inventory checks before implementing read-only discovery. Keep resource selection, missing-resource guidance, naming, review and execution in subsequent stages.
