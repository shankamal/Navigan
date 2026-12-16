"""Offline regression checks for the verified pilot fixes; no AWS access."""

import json
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
RENDER = runpy.run_path(str(ROOT / "scripts/render-connector-installer-buildspec.py"))
SOURCES = RENDER["SOURCES"]
MODULE = ROOT / "infrastructure/modules/migration-management"
PAYLOAD = {
    "operation": "bootstrap-staging-preflight", "schemaVersion": "1.0",
    "clusterId": "CLU-" + "a" * 32,
    "clusterArn": "arn:aws:eks:ap-south-1:123456789012:cluster/review-target",
    "namespace": "review-app",
}


class CfnLoader(yaml.SafeLoader):
    pass


def cfn_tag(loader, tag, node):
    if isinstance(node, yaml.ScalarNode):
        value = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        value = loader.construct_mapping(node, deep=True)
    return {tag: value}


CfnLoader.add_multi_constructor("!", cfn_tag)


class TestStagingOperationalRepairs(unittest.TestCase):
    def test_scoped_execution_role_logging(self):
        for kind, prefix in (("preflight", "StagingPreflight"), ("writer", "StagingWriter")):
            with self.subTest(kind=kind):
                file_name = "staging-preflight-worker-service.yaml" if kind == "preflight" else "staging-writer-service.yaml"
                template = yaml.load((MODULE / file_name).read_text(), Loader=CfnLoader)
                resources = template["Resources"]
                policy_id = prefix + "ExecutionLogsPolicy"
                policy = resources[policy_id]
                self.assertEqual(policy["Type"], "AWS::IAM::Policy")
                self.assertEqual(policy["Properties"]["Roles"], [
                    {"Select": [1, {"Split": ["/", {"Ref": "ExecutionRoleArn"}]}]},
                ])
                self.assertEqual(policy["Properties"]["PolicyDocument"]["Statement"], [{
                    "Effect": "Allow",
                    "Action": ["logs:CreateLogStream", "logs:PutLogEvents"],
                    "Resource": {"Sub": (
                        "arn:${AWS::Partition}:logs:${AWS::Region}:${AWS::AccountId}:log-group:"
                        + "${" + prefix + "Logs}:log-stream:staging-" + kind + "/staging-" + kind + "/*"
                    )},
                }])
                self.assertEqual(resources[prefix + "Service"]["DependsOn"], policy_id)
                self.assertEqual(template["Parameters"]["DesiredCount"]["Default"], 0)

    def test_inline_wrappers_are_reviewed_lossless_and_bounded(self):
        for source in SOURCES:
            with self.subTest(source=source.name):
                reviewed = source.read_text()
                inline = RENDER["inline_path"](source).read_text()
                RENDER["check"](reviewed, inline)
                self.assertLessEqual(len(inline.encode()), RENDER["LIMIT"])
                for body in (reviewed, inline):
                    script, = yaml.safe_load(body)["phases"]["build"]["commands"]
                    subprocess.run(["bash", "-n"], input=script, text=True, check=True)
                with self.assertRaises(ValueError):
                    RENDER["check"](reviewed, inline.replace("sha256sum --check", "true #", 1))
                self.assertIn(
                    f'buildspec = file("${{path.module}}/{RENDER["inline_path"](source).name}")',
                    source.with_name("main.tf").read_text(),
                )

    def test_preflight_manifest_matches_reviewed_read_only_rbac(self):
        fixed = list(yaml.safe_load_all((MODULE / "staging-preflight-worker-rbac.yaml").read_text()))
        for source in SOURCES:
            body = source.read_text()
            manifest_text = body.split("<<'PREFLIGHT_MANIFESTS_JSON'\n", 1)[1].split(
                "\n        PREFLIGHT_MANIFESTS_JSON", 1,
            )[0]
            manifests = json.loads(manifest_text)
            self.assertEqual(manifests[:3], fixed)
            self.assertEqual(len(manifests), 6)
            self.assertEqual(manifests[3]["rules"], [{
                "apiGroups": [""], "resources": ["namespaces"],
                "resourceNames": ["namespace-placeholder"], "verbs": ["get"],
            }])
            self.assertEqual([x["kind"] for x in manifests[4:]], ["ClusterRoleBinding", "RoleBinding"])
            self.assertEqual(manifests[4]["subjects"], [{
                "kind": "Group", "name": "navigan-staging-preflight", "apiGroup": "rbac.authorization.k8s.io",
            }])
            self.assertEqual(manifests[5]["subjects"], manifests[4]["subjects"])

    def test_privileged_preflight_bootstrap_rejected_before_aws_on_wrong_input(self):
        for source in SOURCES:
            inline = RENDER["inline_path"](source)
            script, = yaml.safe_load(inline.read_text())["phases"]["build"]["commands"]
            for privileged, routine in (
                (None, PAYLOAD),
                (PAYLOAD, {**PAYLOAD, "operation": "inspect-migration-validator"}),
                ({**PAYLOAD, "namespace": "kube-system"}, None),
                ({**PAYLOAD, "unreviewed": True}, None),
            ):
                with self.subTest(source=source.name, privileged=privileged, routine=routine):
                    with tempfile.TemporaryDirectory() as directory:
                        path = Path(directory)
                        fake = path / "aws"
                        fake.write_text('#!/bin/sh\ntouch "$AWS_CALLED"\nexit 88\n')
                        fake.chmod(0o700)
                        env = {
                            **os.environ, "AWS_CALLED": str(path / "called"),
                            "PATH": f"{directory}:{os.environ['PATH']}",
                        }
                        for name, payload in (
                            ("NAVIGAN_VALIDATOR_BOOTSTRAP", privileged),
                            ("NAVIGAN_CONNECTOR_INSTALLATION", routine),
                        ):
                            env.pop(name, None)
                            if payload is not None:
                                env[name] = json.dumps(payload)
                        result = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True)
                        self.assertNotEqual(result.returncode, 0)
                        self.assertFalse((path / "called").exists())


if __name__ == "__main__":
    unittest.main()
