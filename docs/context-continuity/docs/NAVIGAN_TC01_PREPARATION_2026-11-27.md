# TC-01 source preparation — 27 November 2026


- Verified deployed static API baseline: `c71af79758b45333f599cb45d6854dc19ed1c395`; the 27 November production Lambda package checksum matched the reviewed release. The functional report exercised the new checks, but all 22 selected resources remained pending evidence.
- TC-01 increment: distinguish Namespace and Secret prerequisites from ordinary missing source definitions; preserve exact saved source namespace confirmations; exclude only exact explicitly retired definitions; provide per-resource preparation findings; reject a prepared runtime plan when selected PVCs contradict `NO_PERSISTENT_DATA`.
- Focused snapshot test result: 136 passed using the uploaded Migration sources and the required repository dependency excerpts. Full checkout regression, publication and deployment are not established.
- No changes to collector implementation, runtime enablement, frontend, database or infrastructure. Target readiness remains false. Do not deploy this partial candidate.
- Missing dependency definitions remain unresolved. Existing discovery reports dependency source candidates, but workspace planning currently ignores separate dependency candidates. Next: design/review bounded dependency artifact enrollment with exact source provenance, selection, no new Secret material collection, and explicit namespace confirmations; complete reviewed target mapping/rendering, registry publication and authorized runtime executor integration. No inference of target resource absence, ownership or readiness.
- Detailed handoff: [TC-01 source preparation](docs/NAVIGAN_TC01_PREPARATION_2026-11-27.md).

## Acceptance boundary

Candidate source preparation only. Namespace and Secret prerequisite evidence, standalone dependency artifact enrollment, target mapping/rendering, image publication, live executor, evidence persistence, cleanup and functional deployment acceptance remain open. No production action authorized.
