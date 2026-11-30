"""Conservative aggregation of authenticated, persisted validation observations.

No user-facing route accepts evidence. The trusted worker must verify report
bytes, execution identity and ownership before calling these functions.
"""
from .validation_contracts import evaluate_evidence
from .validation_preparation import digest


def cleanup_status(owned, observations, *, ledger_complete, provider_cleanup_verified):
    """Require a trusted complete ownership ledger and observed absence.

    404 must mean an authenticated target API observation for the exact identity;
    an HTTP timeout, permission error, delete receipt or replacement is not proof.
    Provider cleanup is independent of Kubernetes deletion (e.g. retained EBS).
    """
    if ledger_complete is not True or provider_cleanup_verified is not True:
        return 'CLEANUP_REQUIRED'
    keys=('apiVersion','kind','namespace','name','uid')
    def key(row):
        if not isinstance(row,dict): return None
        values=tuple(row.get(k) for k in keys)
        return values if all(isinstance(v,str) and v for v in values) else None
    expected=[key(r) for r in owned]
    seen=[key(r) for r in observations]
    if (None in expected or None in seen or len(set(expected))!=len(expected)
            or len(set(seen))!=len(seen) or set(seen)!=set(expected)):
        return 'CLEANUP_REQUIRED'
    if any(r.get('absenceVerified') is not True or r.get('httpStatus')!=404 for r in observations):
        return 'CLEANUP_REQUIRED'
    return 'VERIFIED'


def summarize(plan, records, *, current_binding, approved_plan_digest, expected_run_id,
              expected_executor_id, run_started_at, now, cleanup, run_terminal):
    """Aggregate task results; never change migration readiness or approval.

    records: (ValidationEvidence, verified sanitized report dict) pairs obtained
    from the trusted evidence store, not browser input. The caller verifies the
    authenticated execution and report provenance independently.
    """
    by_task={}
    for evidence,report in records:
        by_task.setdefault(evidence.taskId,[]).append((evidence,report))
    rows=[]
    unknown=set(by_task)-{t.taskId for t in plan.tasks}
    for task in plan.tasks:
        matches=by_task.get(task.taskId,[])
        item={'taskId':task.taskId,'capability':task.capability,'validationMode':task.validationMode,
              'status':'PENDING_EVIDENCE','reason':'EVIDENCE_MISSING_OR_DUPLICATE'}
        if len(matches)==1:
            evidence,report=matches[0]
            checked=evaluate_evidence(plan,evidence,current_binding=current_binding,
                approved_plan_digest=approved_plan_digest,expected_run_id=expected_run_id,
                expected_executor_id=expected_executor_id,run_started_at=run_started_at,now=now)
            if checked['status']!='EVIDENCE_MATCHED':
                item['reason']=checked['reason']
            elif (not isinstance(report,dict) or digest(report)!=evidence.reportDigest
                    or report.get('outcome')!=evidence.outcome or report.get('mode')!=evidence.validationMode
                    or report.get('inputDigest')!=task.inputDigest):
                item['reason']='REPORT_BINDING_MISMATCH'
            else:
                item.update(status=evidence.outcome,reason='MATCHED_TASK_EVIDENCE')
        rows.append(item)
    if cleanup!='VERIFIED': status='CLEANUP_REQUIRED'
    elif run_terminal is not True or unknown: status='PENDING_EVIDENCE'
    elif any(r['status']=='FAILED' for r in rows): status='FAILED'
    elif any(r['status']=='REMEDIATION_REQUIRED' for r in rows): status='REMEDIATION_REQUIRED'
    elif any(r['status']!='PASSED' for r in rows): status='PENDING_EVIDENCE'
    else: status='CHECKS_PASSED'
    return {'status':status,'tasks':rows,'cleanupStatus':cleanup,'executionReady':False,
            'limitations':['Task results cover only tested inputs and contexts. Separate migration approval and readiness evaluation remain required.']}
