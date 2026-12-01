#!/usr/bin/env python3
"""Read-only validation input coverage against version-pinned production artifacts.
Run from the selected Navigan checkout with PYTHONPATH=src. Reports scoped Kubernetes resource identities only. No Secret values,
manifest bodies, image references or presigned URLs are emitted.
"""
import argparse
from collections import Counter
import json
import re
from datetime import datetime, timezone
import boto3
from botocore.config import Config
from navigan.modules.migration_management.artifact_workspace import storage_prefix
from navigan.modules.migration_management.validation_scope import resolve_scope
from navigan.modules.migration_management.validation_preparation import (
    read_pinned_json, load_bundle, validate_admission_document, identity, PreparationError,
)

ACCOUNT = '905418045935'
REGION = 'ap-south-1'
PARENT = 'navigan-custmanagement-cfnstk'


def require(condition, code):
    if not condition:
        raise RuntimeError(code)


def decoded(value):
    return json.loads(value) if isinstance(value, str) else value


def safe_code(exc):
    if isinstance(exc, PreparationError) and re.fullmatch(r'[A-Z0-9_]{1,100}', str(exc)):
        return str(exc)
    code = getattr(exc, 'response', {}).get('Error', {}).get('Code')
    return code if isinstance(code, str) and re.fullmatch(r'[A-Za-z0-9_.-]{1,100}', code) else type(exc).__name__


def compare_identities(selected, documents):
    """Diagnostic only. Never normalize, select, approve, or render a document."""
    fields = ('apiVersion', 'kind', 'namespace', 'name')
    def display(key):
        return {field: value if value is None or (isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_.:/-]{1,253}', value)) else '[invalid]' for field, value in zip(fields, key)}
    def differences(a, b):
        return [field for field, x, y in zip(fields, a, b) if x != y]
    order = lambda key: tuple(str(v) for v in key)
    exact = set()
    rows = []
    categories = Counter()
    for index, doc, linked in documents:
        candidates = sorted((k for k in selected if k[1] == doc[1] and k[3] == doc[3]), key=order)
        if doc in selected:
            category = 'EXACT'
            exact.add(doc)
        elif not candidates:
            category = 'NO_KIND_NAME_MATCH'
        elif len(candidates) > 1:
            category = 'AMBIGUOUS_KIND_NAME_MATCH'
        elif differences(doc, candidates[0]) == ['namespace']:
            category = 'NAMESPACE_MISSING' if doc[2] is None else 'NAMESPACE_DIFFERS'
        elif differences(doc, candidates[0]) == ['apiVersion']:
            category = 'API_VERSION_DIFFERS'
        else:
            category = 'MULTIPLE_FIELDS_DIFFER'
        categories[category] += 1
        rows.append({'bundleNumber': index, 'document': display(doc), 'category': category,
                     'candidates': [{'identity': display(k), 'differentFields': differences(doc, k)} for k in candidates],
                     'linkedWorkloads': [display(k) for k in linked]})
    return {'comparisonOnly': True, 'categories': dict(categories), 'documents': rows,
            'selectedWithoutExactMatch': [display(k) for k in sorted(selected-exact, key=order)],
            'selectedWithoutKindNameMatch': [display(k) for k in sorted(selected, key=order) if not any(k[1]==d[1] and k[3]==d[3] for _,d,_ in documents)]}


def inspect(session, migration_id, workspace_id):
    require(session.client('sts').get_caller_identity()['Account'] == ACCOUNT, 'ACCOUNT_MISMATCH')
    cfn = session.client('cloudformation')
    nested = cfn.describe_stack_resource(StackName=PARENT, LogicalResourceId='MigrationManagement')['StackResourceDetail']['PhysicalResourceId']
    function = cfn.describe_stack_resource(StackName=nested, LogicalResourceId='MigrationFunction')['StackResourceDetail']['PhysicalResourceId']
    cfg = session.client('lambda').get_function_configuration(FunctionName=function)
    env = cfg['Environment']['Variables']
    require(cfg['FunctionArn'].startswith(f'arn:aws:lambda:{REGION}:{ACCOUNT}:function:{PARENT}-') and env.get('DB_NAME') == 'navigan', 'PROD_FUNCTION_MISMATCH')
    db_arn = session.client('rds').describe_db_clusters(DBClusterIdentifier='aws-infra-platform-db')['DBClusters'][0]['DBClusterArn']
    require(db_arn.startswith(f'arn:aws:rds:{REGION}:{ACCOUNT}:cluster:'), 'PROD_DB_MISMATCH')
    rds = session.client('rds-data')
    def query(sql):
        r = rds.execute_statement(resourceArn=db_arn, secretArn=env['DB_SECRET_ARN'], database='navigan', formatRecordsAs='JSON', sql=sql,
            parameters=[{'name':'migration','value':{'stringValue':migration_id}}, {'name':'workspace','value':{'stringValue':workspace_id}}])
        return json.loads(r['formattedRecords'])
    rows = query('''SELECT m.version,m.status AS migration_status,m.customer_id,
        m.source_configuration->>'sourceClusterId' AS source_id,
        m.target_configuration->>'clusterId' AS target_id,m.target_platform,
        m.planning_draft AS draft,
        (SELECT s.delivery_configuration->'deploymentDiscovery'->'confirmations'
        FROM migration_management.source_clusters s WHERE s.source_cluster_id=w.source_cluster_id
        AND s.customer_id=m.customer_id) AS source_confirmations,w.workspace_id,w.source_cluster_id,w.inventory_digest,
        w.inventory_version,w.bucket_name,w.manifest_key,w.manifest_version,w.manifest_sha256,
        w.manifest, (SELECT i.inventory_digest FROM migration_management.migration_source_inventories i
        WHERE i.migration_id=m.migration_id ORDER BY i.inventory_version DESC LIMIT 1) AS latest_digest,
        (SELECT i.inventory_version FROM migration_management.migration_source_inventories i
        WHERE i.migration_id=m.migration_id ORDER BY i.inventory_version DESC LIMIT 1) AS latest_inventory_version,
        (SELECT a.assessment_version FROM migration_management.migration_assessments a
        WHERE a.migration_id=m.migration_id ORDER BY a.assessment_version DESC LIMIT 1) AS latest_assessment_version
        FROM migration_management.migrations m JOIN migration_management.artifact_workspaces w
        ON w.migration_id=m.migration_id AND w.customer_id=m.customer_id
        WHERE m.migration_id=:migration AND w.workspace_id=:workspace
        AND NOT EXISTS(SELECT 1 FROM migration_management.migration_audit_log l WHERE l.migration_id=m.migration_id AND l.action='MIGRATION_DELETED')''')
    require(len(rows) == 1, 'SCOPED_WORKSPACE_NOT_FOUND')
    row = rows[0]
    draft, index = decoded(row['draft']), decoded(row['manifest'])
    require(isinstance(draft,dict) and draft.get('workflow')=='SOURCE_FIRST' and draft.get('mode')=='SELECTED_WORKLOADS', 'SOURCE_FIRST_SCOPE_REQUIRED')
    require(row['source_id']==row['source_cluster_id'] and row['latest_digest']==row['inventory_digest']==draft.get('inventoryDigest') and row['inventory_version']==row['latest_inventory_version'] and draft.get('assessmentVersion')==row['latest_assessment_version'], 'SOURCE_SCOPE_STALE')
    require(row['migration_status'] not in {'CANCELLED','FAILED'}, 'MIGRATION_INACTIVE')
    require(index.get('workspaceId')==workspace_id and index.get('migrationId')==migration_id and index.get('customerId')==row['customer_id'], 'INDEX_SCOPE_MISMATCH')
    require(set(index.get('namespaces',[]))==set(draft.get('selectedNamespaces') or []), 'WORKSPACE_NAMESPACE_SCOPE_MISMATCH')
    bucket, kms, owner = (env.get(k) for k in ('MIGRATION_WORKSPACE_BUCKET','MIGRATION_WORKSPACE_KMS_KEY','MIGRATION_WORKSPACE_BUCKET_OWNER'))
    require(bucket==row['bucket_name'] and owner==ACCOUNT and bool(kms), 'STORAGE_CONFIGURATION_MISMATCH')
    prefix = storage_prefix(row['customer_id'],migration_id,workspace_id,index)
    s3 = session.client('s3',config=Config(connect_timeout=4,read_timeout=15,retries={'max_attempts':1}))
    from navigan.modules.migration_management.artifact_workspace import canonical
    persisted = read_pinned_json(s3,dict(bucket=bucket,key=row['manifest_key'],versionId=row['manifest_version'],sha256=row['manifest_sha256'],sizeBytes=len(canonical(index))),bucket=bucket,prefix=prefix,owner=owner,kms_key=kms)
    require(persisted==index,'INDEX_CONTENT_MISMATCH')
    artifacts = query('''SELECT a.artifact_id,a.kind,a.status,a.object_key,a.object_version,a.sha256,a.size_bytes,
        a.validation FROM migration_management.workspace_artifacts a
        JOIN migration_management.artifact_workspaces w USING(workspace_id)
        WHERE w.workspace_id=:workspace AND w.migration_id=:migration ORDER BY a.artifact_id LIMIT 101''')
    by_id={a['artifactId']:a for a in index.get('artifacts',[])}
    require(0<len(artifacts)<=100 and len(artifacts)==len(by_id) and {a['artifact_id'] for a in artifacts}==set(by_id), 'ARTIFACT_INDEX_MISMATCH')
    planned = [r for r in draft.get('resources',[]) if r.get('treatment') in {'MIGRATE','RECREATE'}]
    key=lambda r:(r.get('apiVersion'),r.get('kind'),r.get('namespace'),r.get('name'))
    selected = {key(r) for r in planned}
    require(selected and len(selected)==len(planned),'PLANNED_SCOPE_INVALID')
    observed=Counter(); valid=Counter(); blocked=Counter(); image_states=Counter(); formats=Counter(); states=Counter(); errors=Counter(); storage=Counter()
    identity_rows=[]
    scoped_documents=[]
    confirmations=decoded(row.get("source_confirmations") or [])
    require(isinstance(confirmations,list) and all(isinstance(c,dict) for c in confirmations), "SOURCE_CONFIRMATIONS_INVALID")
    for bundle_number, record in enumerate(artifacts, 1):
        original=by_id[record['artifact_id']]
        kind=record['kind']; status=record['status']; states[f'{kind}:{status}']+=1
        require(kind==original['kind'],'ARTIFACT_KIND_MISMATCH')
        if kind=='IMAGE':
            v=decoded(record.get('validation') or {})
            source_digest=original.get('source',{}).get('digest')
            ok=(status=='COLLECTED' and v.get('format')=='OCI_ARCHIVE' and v.get('integrity')=='VERIFIED' and v.get('content')=='COMPLETE' and v.get('digest')==source_digest and isinstance(source_digest,str) and bool(re.fullmatch(r'sha256:[0-9a-f]{64}',source_digest)))
            image_states['source_collection_verified' if ok else 'source_collection_pending']+=1
            continue
        if status=='EXCLUDED_FROM_REPLAY':
            storage['historical_review_receipts_not_replayed']+=1; continue
        if status!='COLLECTED':
            errors['ARTIFACT_NOT_COLLECTED']+=1;continue
        fmt=original.get('source',{}).get('format') or kind
        formats[str(fmt)]+=1
        if kind!='REPOSITORY_DEFINITION' or fmt!='MANIFESTS':
            errors['RENDERING_OR_RECOVERY_REVIEW_REQUIRED']+=1;continue
        try:
            pin=dict(bucket=bucket,key=record['object_key'],versionId=record['object_version'],sha256=record['sha256'],sizeBytes=record['size_bytes'])
            bundle=read_pinned_json(s3,pin,bucket=bucket,prefix=prefix,owner=owner,kms_key=kms)
            docs=load_bundle(bundle,{**original,'status':status,'contentFormat':'REPOSITORY_FILE_BUNDLE'})
            storage['plain_bundles_read_and_checksum_verified']+=1
        except Exception as exc:
            errors[safe_code(exc)]+=1;continue
        for doc in docs:
            scoped_documents.append((original,doc))
            try:
                ident=identity(doc)
                require(all(v is None or isinstance(v,str) for v in ident), "DOCUMENT_IDENTITY_INVALID")
                linked=tuple(key(w) for w in original.get("workloads", []) if isinstance(w,dict))
                identity_rows.append((bundle_number,ident,linked))
                if ident not in selected:
                    blocked['DOCUMENT_OUTSIDE_EXACT_SCOPE']+=1;continue
                observed[ident]+=1
                validate_admission_document(doc)
                valid[ident]+=1
            except Exception as exc:
                blocked[safe_code(exc)]+=1
    missing=selected-set(observed)
    shape_pending={k for k in selected if observed[k] and valid[k]!=1}
    duplicates={k for k in selected if observed[k]>1}
    coverage,_=resolve_scope(draft.get("resources",[]),scoped_documents,confirmations=confirmations)
    return dict(scopeResolution=coverage,savedConfirmationCount=len(confirmations),migrationId=migration_id,workspaceId=workspace_id,readOnly=True,targetPlatform=row['target_platform'],targetClusterId=row['target_id'],migrationVersion=row['version'],dataStrategy=draft.get('dataStrategy','UNDECIDED'),selectedResources=len(selected),selectedKinds=dict(Counter(k[1] for k in selected)),artifactStates=dict(states),definitionFormats=dict(formats),storageChecks=dict(storage),sourceImageCollection=dict(image_states),selectedPlainDefinitionCoverage=dict(matched=len(selected)-len(missing),missingByKind=dict(Counter(k[1] for k in missing)),shapePendingByKind=dict(Counter(k[1] for k in shape_pending)),duplicatesByKind=dict(Counter(k[1] for k in duplicates))),documentBlockers=dict(blocked),artifactBlockers=dict(errors),targetImagePublication='NOT_VERIFIED',runtimeExecution='DISABLED',readiness='NOT_ESTABLISHED')


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--profile',default='navigan');p.add_argument('--migration',required=True);p.add_argument('--workspace',required=True)
    a=p.parse_args()
    if not re.fullmatch(r'MIG-[a-f0-9]{32}',a.migration) or not re.fullmatch(r'AWS-[a-f0-9]{32}',a.workspace):p.error('Use exact scoped identifiers')
    try:
        result=inspect(boto3.Session(profile_name=a.profile,region_name=REGION),a.migration,a.workspace)
    except Exception as exc:
        code=str(exc) if type(exc) is RuntimeError and re.fullmatch(r'[A-Z0-9_]{1,100}',str(exc)) else safe_code(exc)
        print(json.dumps({'readOnly':True,'status':'BLOCKED','errorCode':code},indent=2));raise SystemExit(1) from None
    print(json.dumps(result,indent=2,sort_keys=True))

if __name__=='__main__':main()
