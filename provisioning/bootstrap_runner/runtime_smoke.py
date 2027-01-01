"""No-customer, provider-backed smoke test for the dedicated worker image.

The prepare stage uses only provider-registry access, with a read-only lock.
The plan stage MUST run in a network-isolated container: loopback STS is the
only permitted endpoint. No AWS credentials, cloud backend, or apply.
"""
from copy import deepcopy
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Thread
from urllib.parse import parse_qs

from executor import PROVIDER_LOCK_SHA256, PROVIDER_VERSION
from navigan.modules.environment_management.bootstrap_contract import BootstrapContractError, DEDICATED_ACTIONS, dedicated_names
from navigan.modules.environment_management.bootstrap_spec import certify_resource_projection, spec

ROOT = Path("/smoke")
LOCK = Path(__file__).with_name(".terraform.lock.hcl")
TF = "/usr/local/bin/terraform"
ACCOUNT = "123456789012"
CUSTOMER = "CUS-runtime-smoke"
VERSION = "1.16.2"


def document():
    return spec(
        {"accountId": ACCOUNT, "region": "ap-south-1", "customerId": CUSTOMER,
         "requestId": "BRQ-" + "a" * 32,
         "desiredResources": {
             "EKS_CLUSTER_ROLE": "NaviganEksClusterRole-runtime-smoke",
             "EKS_NODE_ROLE": "NaviganEksNodeRole-runtime-smoke",
             "PROVISIONING_ROLE": "NaviganProvisioningRole",
             "EXTERNAL_ID_SECRET": f"navigan/provisioning/{CUSTOMER}/{ACCOUNT}/external-id",
         }},
        {role: f"arn:aws:iam::900000000000:role/{role}"
         for role in ("execution", "validation", "automatic", "manual")},
        "x" * 64, f"arn:aws:kms:ap-south-1:{ACCOUNT}:key/12345678-aaaa-bbbb-cccc-123456789abc",
        PROVIDER_VERSION,
    )


def run(*args):
    # Never inherit credentials, Terraform overrides, or output plan JSON.
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(ROOT),
           "AWS_SHARED_CREDENTIALS_FILE": str(ROOT / "credentials"),
           "AWS_CONFIG_FILE": str(ROOT / "aws-config"), "AWS_EC2_METADATA_DISABLED": "true",
           "TF_IN_AUTOMATION": "1", "TF_INPUT": "0", "CHECKPOINT_DISABLE": "1"}
    result = subprocess.run([TF, *args], cwd=ROOT, env=env, capture_output=True, timeout=240)
    if result.returncode:
        # Synthetic test data only. Diagnostics identify provider/schema failures.
        sys.stderr.write(result.stderr.decode("utf-8", errors="replace")[-6000:])
        raise RuntimeError(f"Terraform smoke failed: {args[0]} ({result.returncode})")
    return result.stdout


class LocalSTS(BaseHTTPRequestHandler):
    calls = 0

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        if parse_qs(body.decode()).get("Action") != ["GetCallerIdentity"]:
            self.send_error(403)
            return
        type(self).calls += 1
        response = (
            '<GetCallerIdentityResponse xmlns="https://sts.amazonaws.com/doc/2011-06-15/">'
            '<GetCallerIdentityResult><Arn>arn:aws:iam::' + ACCOUNT + ':role/Smoke</Arn>'
            '<UserId>AROATESTFIXTURE:Smoke</UserId><Account>' + ACCOUNT + '</Account>'
            '</GetCallerIdentityResult><ResponseMetadata><RequestId>fixture</RequestId>'
            '</ResponseMetadata></GetCallerIdentityResponse>'
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/xml")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)

    def log_message(self, *_args):
        pass


def write_config(value):
    (ROOT / "main.tf.json").write_text(json.dumps(value, sort_keys=True))


def dedicated_document(kinds, executable=False):
    region, environment = "ap-south-1", "Payments-DEV3"
    names = dedicated_names(CUSTOMER, ACCOUNT, region, environment)
    return spec({"accountId": ACCOUNT, "region": region, "customerId": CUSTOMER,
                 "requestId": "BRQ-" + "b" * 32, "dedicatedEnvironment": environment, "dedicatedApply": executable,
                 "dedicatedConnectionId": "CAC-" + "c" * 32,
                 "missingResources": list(kinds), "requestedActions": [DEDICATED_ACTIONS[k] for k in kinds],
                 "desiredResources": {k: names[k] for k in kinds}}, {}, None, None, PROVIDER_VERSION)


def prepare():
    assert os.getuid() != 0, "Worker must run as non-root"
    lock = LOCK.read_bytes()
    assert sha256(lock).hexdigest() == PROVIDER_LOCK_SHA256
    (ROOT / ".terraform.lock.hcl").write_bytes(lock)
    assert json.loads(run("version", "-json"))["terraform_version"] == VERSION
    # Validate the exact generated production configuration, but don't initialize S3.
    write_config(document())
    run("init", "-backend=false", "-lockfile=readonly", "-input=false", "-no-color")
    run("validate", "-no-color")
    write_config(dedicated_document(DEDICATED_ACTIONS))
    run("validate", "-no-color")
    assert sha256((ROOT / ".terraform.lock.hcl").read_bytes()).hexdigest() == PROVIDER_LOCK_SHA256
    print("PINNED_PROVIDER_INIT_AND_EXACT_MODULE_VALIDATE_OK", flush=True)


def offline_plan():
    assert os.getuid() != 0, "Worker must run as non-root"
    # Fail if any non-loopback interface exists: no path to real AWS.
    assert {p.name for p in Path("/sys/class/net").iterdir()} == {"lo"}, "Network isolation required"
    assert sha256((ROOT / ".terraform.lock.hcl").read_bytes()).hexdigest() == PROVIDER_LOCK_SHA256
    server = HTTPServer(("127.0.0.1", 0), LocalSTS)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        exact = document()
        fixture = deepcopy(exact)
        fixture["terraform"].pop("backend")
        fixture["provider"]["aws"].update({
            "endpoints": [{"sts": f"http://127.0.0.1:{server.server_port}"}],
            "skip_region_validation": True,
        })
        write_config(fixture)
        credentials = ROOT / "credentials"
        credentials.write_text("[customer]\naws_access_key_id=AKIA0000000000000000\n"
                               "aws_secret_access_key=0000000000000000000000000000000000000000\n")
        credentials.chmod(0o600)
        run("plan", "-input=false", "-refresh=false", "-lock=false", "-out=saved.tfplan", "-no-color")
        assert LocalSTS.calls > 0, "Account validation did not use local STS"
        plan = json.loads(run("show", "-json", "saved.tfplan"))
        # Only attribute names and JSON value types for synthetic fixtures.
        # Never print a plan, policies, account credentials or Terraform state.
        for change in plan["resource_changes"]:
            fields = change["change"]
            print("PROVIDER_PLAN_SHAPE", change["address"],
                  json.dumps({"afterTypes": {k: type(v).__name__ for k, v in fields["after"].items()},
                              "unknown": fields["after_unknown"]}, sort_keys=True), flush=True)
        facts = certify_resource_projection(plan, exact, VERSION)
        assert len(facts) == 8
        # A real provider plan must still be refused if a fixed approved value is changed.
        altered = deepcopy(plan)
        altered["resource_changes"][0]["change"]["actions"] = ["delete"]
        try:
            certify_resource_projection(altered, exact, VERSION)
        except BootstrapContractError:
            pass
        else:
            raise AssertionError("Unexpected action passed certification")
        print("ISOLATED_PROVIDER_SAVED_PLAN_CERTIFIED EIGHT_CREATE_ONLY_RESOURCES", flush=True)
        from itertools import combinations
        cases = [(kinds, True) for size in (1, 2, 3) for kinds in combinations(DEDICATED_ACTIONS, size)]
        for kinds, executable in [(tuple(DEDICATED_ACTIONS), False), *cases]:
            dedicated = dedicated_document(kinds, executable)
            scoped = deepcopy(dedicated)
            scoped["terraform"].pop("backend")
            scoped["provider"] = fixture["provider"]
            write_config(scoped)
            (ROOT / "saved.tfplan").unlink()
            calls = LocalSTS.calls
            run("plan", "-input=false", "-refresh=false", "-lock=false", "-out=saved.tfplan", "-no-color")
            assert LocalSTS.calls > calls
            scoped_plan = json.loads(run("show", "-json", "saved.tfplan"))
            # Match the shared test's shape-only diagnostics. Never emit values.
            for resource in scoped_plan["resource_changes"]:
                if resource["type"] in {"aws_kms_key", "aws_kms_alias"}:
                    change = resource["change"]
                    print("KMS_PLAN_SHAPE", resource["type"],
                          json.dumps({"types": {k: type(v).__name__ for k, v in change["after"].items()},
                                      "unknown": sorted(change["after_unknown"])}, sort_keys=True), flush=True)
            facts = certify_resource_projection(scoped_plan, dedicated, VERSION)
            assert len(facts) == sum(len(entries) for entries in dedicated["resource"].values())
            if "KMS_KEY" in kinds:
                # Hold the reference list fixed and change only the JSON expression.
                substituted = deepcopy(scoped_plan)
                alias, = [r for r in substituted["configuration"]["root_module"]["resources"]
                          if r["address"] == "aws_kms_alias.environment"]
                alias["expressions"]["target_key_id"]["constant_value"] = "existing-key"
                try:
                    certify_resource_projection(substituted, dedicated, VERSION)
                except BootstrapContractError as error:
                    assert str(error) == "UNAPPROVED_KMS_TARGET"
                else:
                    raise AssertionError("Substituted alias target passed certification")
                print("ISOLATED_ALIAS_SUBSTITUTION_REFUSED", flush=True)
            print("ISOLATED_DEDICATED_CREATES_CERTIFIED", *kinds, flush=True)
    finally:
        server.shutdown()
        server.server_close()
        for name in ("credentials", "saved.tfplan", "main.tf.json"):
            (ROOT / name).unlink(missing_ok=True)


if __name__ == "__main__":
    {"prepare": prepare, "offline-plan": offline_plan}[sys.argv[1]]()
