# Navigan engineering and session continuity

Navigan is an existing API-based, cloud-agnostic and container-distribution-agnostic platform. Preserve approved architecture, API contracts, authorization, backward compatibility and existing delivery patterns. Follow applicable nested AGENTS.md files.

## Start from verified evidence

- Read CURRENT_STATE.md and ACTIVE_TASK.md in docs/context-continuity. Check the relevant repository ref and, when needed for execution, the actual checkout, branch, HEAD and working tree. Read the specific handoff or code needed for the task. Older checkpoints are historical evidence.
- State material discrepancies alongside the work. Continue through routine context recovery and inspection in the same turn. If the laptop checkout is inaccessible, do the independent repository review first and request only the missing local evidence needed for the next decision.
- Use Git for source and commit evidence, CI for test evidence, and environment-specific receipts or checks for deployment evidence. Reuse verified results while their inputs and target remain applicable.

## Carry approved work through

- The latest user instruction defines the objective. Within approved scope, inspect, implement, handle recoverable failures, test, review the diff and prepare the result without intermediate approvals. Progress updates do not end work.
- Obtain explicit approval for material scope, architecture, design or security changes. Publishing, merging and production deployment are separate approval gates. Reuse approval already granted for the same action and scope. Preserve user changes and obtain authorization for destructive operations.
- If a step is blocked, continue independent work. When user action is needed, give one copyable command block with the working directory and environment, expected output, and the exact result to return. Include dependent commands in the same block when they can safely run in sequence. Never leave the user with only a status update.
- Use ChatGPT for analysis and review and the user's regular WSL terminal for local execution. Use existing CI for checks it can cover once publication is approved. After a failed attempt, change the approach based on the failure or report the exact blocker. Avoid repeating a passing build or test unless its inputs changed.
- For source-access work, also check docs/context-continuity/docs/NAVIGAN_SOURCE_ACCESS_UI_STATUS.md and relevant later evidence.

## Build, deploy and checkpoint

- BUILD ends with the agreed implementation, appropriate test evidence, reviewed diff and a recoverable candidate. DEPLOY follows the separate release approval and includes target verification, rollback readiness and post-deployment checks. Use the existing pipeline and release procedures.
- Update CURRENT_STATE.md and ACTIVE_TASK.md when a verified milestone or active objective changes. Record the exact commit or recoverable diff, tests, rollout evidence, gaps and next executable action. Keep detailed history in linked handoffs. Never store credentials or signed URLs.
