import base64
import hashlib
import json
import unittest
from copy import deepcopy

import yaml

from navigan.modules.migration_management.artifact_workspace import plan_artifacts
from navigan.modules.migration_management.dependency_artifact_planning import validate_dependency_confirmations
from navigan.modules.migration_management.deployment_sources import analyze_repository, build_report, config_digest
from navigan.modules.migration_management.repository_collector import CollectionError, collect
from navigan.modules.migration_management.validation_preparation import PreparationError, load_bundle
from navigan.modules.migration_management.validation_scope import resolve_scope


def setup_case(namespace, dependency_kind, dependency_name, unrelated_kind, *, omitted=True):
    repo = 'example/application'
    commit = 'a' * 40
    path = 'kubernetes/dependencies.yaml'
    workload = dict(apiVersion='apps/v1', kind='Deployment', namespace=namespace, name='app')
    dependency = dict(apiVersion='v1', kind=dependency_kind, namespace=namespace, name=dependency_name)
    unrelated_api = 'rbac.authorization.k8s.io/v1' if unrelated_kind == 'RoleBinding' else 'v1'
    documents = [
        dict(apiVersion='v1', kind=dependency_kind,
             metadata={'name': dependency_name, **({} if omitted else {'namespace': namespace})}),
        dict(apiVersion=unrelated_api, kind=unrelated_kind, metadata={'name': 'unrelated'}),
    ]
    raw = yaml.safe_dump_all(documents).encode()
    blob = hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest()

    def fetch(url, token=None):
        if '/commits/' in url:
            return {'sha': commit}
        if '/trees/' in url:
            return {'tree': [dict(path=path, sha=blob, size=len(raw), type='blob', mode='100644')]}
        if url.endswith(blob):
            return {'encoding': 'base64', 'content': base64.b64encode(raw).decode()}
        raise AssertionError(url)

    analyzed = analyze_repository({'repository': repo, 'revision': 'main'}, fetch=fetch)
    config = {'repositories': [{'repository': repo, 'revision': 'main'}], 'registries': []}
    decision = dict(dependency, repository=repo, commit=commit, filePath=path)
    if omitted:
        config['confirmations'] = [decision]
    analysis = {'configurationDigest': config_digest(config), 'inventoryDigest': 'digest',
                'analyzedAt': '2026-12-08T00:00:00Z', 'repositories': [analyzed]}
    validate_dependency_confirmations(config, {}, analysis, configuration_digest=config_digest(config))
    source = {'source_cluster_id': 'SRC-test', 'delivery_configuration': {
        'deploymentDiscovery': config, 'deploymentAnalysis': analysis}}
    inventory = {'inventoryDigest': 'digest', 'resources': [
        dict(workload, dependencyReferences=[{'kind': dependency_kind, 'name': dependency_name}]), dependency,
    ]}
    report = build_report({'migration_id': 'MIG-test'}, inventory, source)
    planned = [dict(workload, treatment='MIGRATE'), dict(dependency, treatment='RECREATE', dependency=True)]
    return report, planned, fetch, config, documents[0]


def repository_artifacts(report, planned):
    return [a for a in plan_artifacts(report, [planned[0]['namespace']], planned_resources=planned)
            if a['kind'] == 'REPOSITORY_DEFINITION']


class SelectedDependencyCollectionTests(unittest.TestCase):
    def test_collects_only_selected_dependency_and_resolves_its_namespace(self):
        for case in [('retailflow', 'ServiceAccount', 'retailflow-api', 'RoleBinding', True),
                     ('store', 'ConfigMap', 'settings', 'Secret', False)]:
            with self.subTest(case=case):
                report, planned, fetch, config, document = setup_case(*case[:4], omitted=case[4])
                artifact, = repository_artifacts(report, planned)
                bundle = collect(artifact['source'], fetch=fetch)
                self.assertEqual(bundle['document'], document)
                self.assertNotIn('unrelated', json.dumps(bundle))
                docs = load_bundle(bundle, dict(artifact, status='COLLECTED', contentFormat='REPOSITORY_FILE_BUNDLE'))
                coverage, resolved = resolve_scope(planned, [(artifact, docs[0])],
                                                   confirmations=config.get('confirmations', []))
                self.assertEqual(coverage['admissionShapeVerified'], 1)
                self.assertEqual(resolved[0]['metadata']['namespace'], case[0])
                self.assertEqual(coverage['blockers'], {'SELECTED_DEFINITION_MISSING': 1})

    def test_requires_in_scope_workload_dependency_and_current_analysis(self):
        report, planned, _, _, _ = setup_case('shop', 'ServiceAccount', 'runner', 'RoleBinding')
        self.assertEqual(repository_artifacts(report, planned[:1]), [])
        self.assertEqual(repository_artifacts(report, planned[1:]), [])
        retired = [planned[0], dict(planned[1], treatment='RETIRE')]
        self.assertEqual(repository_artifacts(report, retired), [])
        unconfirmed = deepcopy(report)
        unconfirmed['configuration']['confirmations'] = []
        self.assertEqual(repository_artifacts(unconfirmed, planned), [])
        stale = dict(report, analysisCurrent=False)
        self.assertEqual(repository_artifacts(stale, planned), [])

    def test_rejects_a_different_blob_and_a_different_collected_object(self):
        report, planned, fetch, _, _ = setup_case('shop', 'ServiceAccount', 'runner', 'RoleBinding')
        artifact, = repository_artifacts(report, planned)
        source = artifact['source']
        with self.assertRaisesRegex(CollectionError, 'DOCUMENT_BLOB_CHANGED'):
            collect(dict(source, gitBlob='b' * 40), fetch=fetch)
        bundle = collect(source, fetch=fetch)
        bundle['document']['metadata']['name'] = 'unexpected'
        with self.assertRaisesRegex(PreparationError, 'BUNDLE_DOCUMENT_SELECTION_MISMATCH'):
            load_bundle(bundle, dict(artifact, status='COLLECTED', contentFormat='REPOSITORY_FILE_BUNDLE'))
