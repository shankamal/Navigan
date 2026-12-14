"""Offline target preview from reviewed selections and server-owned registration.

The policy is deployment-owned configuration, not a registry write grant. A
registered target/connector binding is not an authenticated execution session.
No preview seals a plan, publishes an image, or asserts runtime readiness.
"""
import json
import os
import re
from typing import Literal
from datetime import datetime, timezone

from pydantic import Field, model_validator

from .models import Model, Namespace
from .validation_contracts import Identifier
from .validation_preparation import digest, require
from .validation_rendering import HOST, REPO, SHA
from .validation_scope import resource_key
from .discovery_coverage import _freshness
from .storage_evidence import storage_mappings_supported
from .validation_integration import prepare_target_package


class ImageDestination(Model):
    sourceImage: str = Field(min_length=1, max_length=1024)
    targetRepository: str = Field(min_length=3, max_length=512)


class ClaimSelection(Model):
    namespace: Namespace
    statefulSet: str = Field(min_length=1, max_length=253)
    template: str = Field(min_length=1, max_length=253)
    sourceClaim: str = Field(min_length=1, max_length=253)
    ordinal: int = Field(ge=0, le=2147483647)


class TargetPreviewSelection(Model):
    retainSourceNamespaces: Literal[True]
    images: list[ImageDestination] = Field(max_length=100)
    claimBindings: list[ClaimSelection] = Field(default_factory=list, max_length=2000)

    @model_validator(mode='after')
    def unique(self):
        if len({i.sourceImage for i in self.images}) != len(self.images):
            raise ValueError('Select one destination per source image.')
        if len({(c.namespace,c.sourceClaim) for c in self.claimBindings}) != len(self.claimBindings):
            raise ValueError('Select one binding per source claim.')
        return self


def repository_name(value):
    host, sep, path = value.partition('/') if isinstance(value,str) else ('','','')
    return bool(sep and HOST.fullmatch(host) and host != 'localhost' and REPO.fullmatch(path))


def target_registration(service, migration, context):
    # Reuse the customer-scoped Cluster Management repository used by target
    # selection. Never accept identity, environment, or connector IDs from UI.
    from navigan.modules.cluster_management.repository import Repository as ClusterRepository
    config = migration.get('target_configuration') or {}
    repo = ClusterRepository(service.repo.db, service.principal)
    target = repo.get(context['targetClusterId'])
    service.access.require_customer(target['customer_id'], target['created_by'])
    require(config.get('targetType') == 'EXISTING_CLUSTER' and target['customer_id'] == context['customerId']
            and target['cluster_id'] == config.get('clusterId') == context['targetClusterId']
            and target['cluster_name'] == config.get('clusterName')
            and target['platform'] == config.get('platform') == context['targetPlatform']
            and target['environment_id'] == config.get('environmentId')
            and target['environment_approved_version'] == config.get('environmentApprovedVersion')
            and target['status'] == 'ACTIVE' and (target.get('workflow') or {}).get('ownershipStatus') != 'ARCHIVED',
            'TARGET_REGISTRATION_CHANGED')
    return repo, target


def registered_target(service, migration, context, *, refresh_target=False):
    repo, target = target_registration(service, migration, context)
    assessed = service.repo.get_target_assessment(migration['migration_id']).get('assessment') or {}
    snapshot = assessed.get('snapshot') or {}
    live = repo.runtime_inventory(target['cluster_id'], cluster=target)
    require(assessed.get('targetClusterId') == target['cluster_id']
            and assessed.get('assessmentVersion') == context['assessmentVersion']
            and digest(snapshot) == context['targetInventoryDigest']
            and _freshness(snapshot.get('observedAt'),snapshot.get('inventoryExpiresAt') or snapshot.get('expiresAt')) == 'CURRENT'
            and snapshot.get('source') == 'CLUSTER_MANAGEMENT_CONNECTOR'
            and snapshot.get('naviganClusterId') == target['cluster_id']
            and snapshot.get('platform') == target['platform']
            and snapshot.get('clusterName') == target['cluster_name']
            and live.get('status') in {'READY','DEGRADED'}
            and bool(snapshot.get('connectorId')) and snapshot.get('connectorId') == live.get('connectorId'),
            'TARGET_REGISTERED_INVENTORY_CHANGED')
    previous_revision = snapshot.get('sourceRevision')
    live_revision = live.get('sourceRevision')
    if (previous_revision is None or previous_revision != live_revision
            or snapshot.get('observedAt') != live.get('observedAt')
            or snapshot.get('expiresAt') != live.get('expiresAt')):
        require(assessed.get('evidenceLevel') == 'CONNECTOR_RUNTIME_INVENTORY'
                and snapshot.get('coverageComplete') is False
                and type(previous_revision) is int and type(live_revision) is int and live_revision > previous_revision
                and _freshness(live.get('observedAt'), live.get('expiresAt')) == 'CURRENT',
                'TARGET_REGISTERED_INVENTORY_CHANGED')
        candidate = service._build_target_snapshot(target['cluster_id'], target, live)
        if refresh_target:
            # Use the same observation for rendering and the persisted assessment.
            saved = service.repo.save_target_assessment(
                migration['migration_id'], target['cluster_id'], candidate,
            )['assessment']
            require(saved.get('assessmentVersion') == context['assessmentVersion']
                    and saved.get('targetClusterId') == target['cluster_id'] and saved.get('snapshot') == candidate,
                    'TARGET_REGISTERED_INVENTORY_CHANGED')
            context['targetInventoryDigest'] = digest(candidate)
        else:
            # Compare all projected evidence except refresh metadata and keep
            # the original snapshot bound to the sealed plan.
            refresh_fields = {'sourceRevision', 'observedAt', 'expiresAt', 'inventoryExpiresAt'}
            saved_evidence = {key: value for key, value in snapshot.items() if key not in refresh_fields}
            live_evidence = {key: value for key, value in candidate.items() if key not in refresh_fields}
            require(digest(saved_evidence) == digest(live_evidence), 'TARGET_REGISTERED_INVENTORY_CHANGED')
    identity = {k:target[k] for k in ('cluster_id','cluster_name','customer_id','environment_id','environment_approved_version','platform')}
    identity['connectorId'] = live['connectorId']
    return identity


def deployment_policy(identity):
    """Explicit exact destination policy; missing policy fails closed."""
    instance = os.environ.get('MIGRATION_PLATFORM_INSTANCE_ID','')
    raw = os.environ.get('MIGRATION_TARGET_PREPARATION_POLICY','')
    require(bool(re.fullmatch(r'[A-Za-z0-9_-]{1,128}', instance)) and 0 < len(raw) <= 32768,
            'TARGET_PREPARATION_POLICY_REQUIRED')
    try:
        policies = json.loads(raw)
    except ValueError:
        require(False,'TARGET_PREPARATION_POLICY_INVALID')
    require(isinstance(policies,list) and 0 < len(policies) <= 100
            and all(isinstance(p,dict) and set(p)=={'customerId','environmentId','targetClusterId','targetPlatform','repositories'}
                    and all(isinstance(p[k],str) and p[k] for k in ('customerId','environmentId','targetClusterId','targetPlatform'))
                    and isinstance(p['repositories'],list) and len(p['repositories']) <= 100
                    and all(repository_name(r) for r in p['repositories']) for p in policies), 'TARGET_PREPARATION_POLICY_INVALID')
    matches = [p for p in policies if (p['customerId'],p['environmentId'],p['targetClusterId'],p['targetPlatform']) ==
               (identity['customer_id'],identity['environment_id'],identity['cluster_id'],identity['platform'])]
    require(len(matches)==1,'TARGET_PREPARATION_POLICY_REQUIRED')
    repositories = sorted(set(matches[0]['repositories']))
    return instance,repositories


def build_package(service, migration, context, export, artifacts, selection, *, read_bundle, confirmations, refresh_target=False):
    """Return the public preview and private server-rendered inputs separately."""
    selection = TargetPreviewSelection.model_validate(selection)
    registered = registered_target(service,migration,context,refresh_target=refresh_target)
    instance, allowed = deployment_policy(registered)
    draft = migration['planning_draft']
    inventory = service.repo.get_source_inventory(migration['migration_id']).get('inventory') or {}
    require(inventory.get('inventoryDigest') == context['sourceInventoryDigest'] and isinstance(inventory.get('resources'),list),
            'TARGET_PREPARATION_SOURCE_INVENTORY_CHANGED')
    selected = [resource_key(r) for r in draft['resources'] if r.get('treatment') in {'MIGRATE','RECREATE'}]
    storage = draft.get('storageMappings') or []
    reviewed = [mapping for mapping in storage if mapping.get('status') == 'REVIEWED']
    if reviewed:
        assessment = service.repo.get_target_assessment(migration['migration_id']).get('assessment') or {}
        snapshot = assessment.get('snapshot') or {}
        require(digest(snapshot) == context['targetInventoryDigest'], 'TARGET_REGISTERED_INVENTORY_CHANGED')
        require(storage_mappings_supported(inventory['resources'], set(selected), snapshot, reviewed),
                'STORAGE_MAPPING_EVIDENCE_INSUFFICIENT')
    namespaces = sorted({k[2] for k in selected if k[2] and k[1] not in {'Secret','Namespace'}})
    images = []
    for choice in selection.images:
        require(repository_name(choice.targetRepository) and choice.targetRepository in allowed,
                'PUBLICATION_DESTINATION_NOT_AUTHORIZED')
        matches = {a.get('source',{}).get('digest') for a in artifacts if a.get('kind')=='IMAGE'
                   and a.get('status')=='COLLECTED' and a.get('source',{}).get('reference')==choice.sourceImage}
        require(len(matches)==1 and all(isinstance(d,str) and SHA.fullmatch(d) for d in matches),
                'COLLECTED_IMAGE_DIGEST_UNVERIFIED')
        sha = next(iter(matches))
        images.append({'sourceImage':choice.sourceImage,'sourceDigest':sha,'targetImage':choice.targetRepository+'@'+sha,'status':'REVIEWED'})
    bound = {**context,'migrationId':migration['migration_id'],'platformInstanceId':instance,
             'environmentId':registered['environment_id'],'targetIdentityDigest':digest(registered),'exportId':export['exportId']}
    # User selections are intent only. Renderer validates them against the
    # exact pinned definitions and current source records; no ownership
    # approvals, target GETs, registry evidence or credentials are invented.
    result = prepare_target_package(export,bound,artifacts,draft,read_bundle=read_bundle,
                  namespace_mappings=[{'sourceNamespace':ns,'targetNamespace':ns,'status':'REVIEWED'} for ns in namespaces],
                  storage_mappings=storage,image_mappings=images,allowed_repositories=allowed,
                  now=datetime.now(timezone.utc),confirmations=confirmations,
                  claim_bindings=[{**c.model_dump(),'status':'REVIEWED'} for c in selection.claimBindings],source_resources=inventory['resources'],
                  use_collected_image_references=True)
    # Never serialize private package. Keep report explicitly offline and
    # bind the exact selection/policy to the saved diagnostic snapshot.
    snapshot = {'status':'OFFLINE_TARGET_PACKAGE_SNAPSHOT','selectionDigest':digest(selection.model_dump()),
            'policyDigest':digest({'instance':instance,'identity':registered,'repositories':allowed}),
            'registrationDigest':digest(registered),'report':result['report']}
    return snapshot, result['package']
