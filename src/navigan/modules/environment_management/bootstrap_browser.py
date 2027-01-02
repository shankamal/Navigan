"""Private customer-admin consent template delivery for a governed BRQ.

Only the API may call this after tenant/RBAC, request version, phase and
independent-approval checks. Reuse the existing discovery Quick Create
pattern, including the browser-only download/upload fallback. No AWS
customer call, role creation or Terraform execution occurs here.
"""
import json
import re
from urllib.parse import parse_qs, urlencode, urlsplit

from botocore.exceptions import ClientError

from .bootstrap_contract import BootstrapContractError, digest, require

LINK_SECONDS = 600
# The console's upload form documents 1,024 characters. The CloudFormation
# ValidateTemplate, GetTemplateSummary and CreateStack APIs accept 5,120.
# Flag longer Quick Create links explicitly. Never truncate a signature.
CONSOLE_URL_LIMIT = 1024
TEMPLATE_URL_LIMIT = 5120


def _publish(s3, bucket, key, owner, kms, body, expected_digest):
    """A retry may sign an existing version, never overwrite or trust metadata alone."""
    target = dict(Bucket=bucket, Key=key, ExpectedBucketOwner=owner)
    try:
        obj = s3.put_object(**target, Body=body, ContentType="application/json", CacheControl="no-store",
                            IfNoneMatch="*", ServerSideEncryption="aws:kms", SSEKMSKeyId=kms,
                            Metadata={"template-sha256": expected_digest})
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") not in {"PreconditionFailed", "412"}:
            raise
        try:
            obj = s3.get_object(**target)
            stream = obj["Body"]
            try:
                require(obj.get("Metadata", {}).get("template-sha256") == expected_digest
                        and obj.get("ContentLength") == len(body)
                        and stream.read(len(body) + 1) == body, "GRANT_TEMPLATE_MISMATCH")
            finally:
                stream.close()
        except Exception:
            raise BootstrapContractError("AUTHORIZATION_TEMPLATE_UNVERIFIED") from None
    version = obj.get("VersionId")
    require(isinstance(version, str) and version not in {"", "null"}
            and obj.get("ServerSideEncryption") == "aws:kms"
            and obj.get("SSEKMSKeyId") == kms, "AUTHORIZATION_TEMPLATE_NOT_VERSIONED")
    return version


def _check_signed_url(signed, bucket, region, key, version):
    """Validate the SDK result without rewriting the signed query string."""
    url = urlsplit(signed)
    query = parse_qs(url.query, keep_blank_values=True, strict_parsing=True)
    require(url.scheme == "https" and url.netloc == f"{bucket}.s3.{region}.amazonaws.com"
            and url.path == "/" + key and not url.fragment
            and query.get("versionId") == [version]
            and query.get("X-Amz-Algorithm") == ["AWS4-HMAC-SHA256"]
            and query.get("X-Amz-Expires") == [str(LINK_SECONDS)]
            and query.get("X-Amz-SignedHeaders") == ["host"]
            and all(len(values) == 1 and values[0] for values in query.values())
            and {"X-Amz-Credential", "X-Amz-Signature", "X-Amz-Date"} <= query.keys(),
            "AUTHORIZATION_LINK_INVALID")


def validate_authorization(*, binding, phase, template,
                           bucket_owner, kms_key_arn, dedicated_resources=None):
    """Validate grant scope and return the digest to bind to this exact template."""
    require(phase in {"PLAN", "APPLY"}, "GRANT_TEMPLATE_MISMATCH")
    require(re.fullmatch(r"[0-9]{12}", bucket_owner) and bucket_owner != binding.account_id
            and kms_key_arn.split(":")[4] == bucket_owner, "AUTHORIZATION_STORAGE_SCOPE_MISMATCH")
    resources = template.get("Resources", {})
    expected = {"PlanningRole"}
    if phase == "APPLY":
        expected = {"ApplyRole"}
        if dedicated_resources is None:
            expected.update({"NodeBoundary", "ProvisioningBoundary"})
        elif "EKS_NODE_ROLE" in dedicated_resources:
            expected.add("NodeBoundary")
    require(set(resources) == expected, "GRANT_RESOURCE_SCOPE_MISMATCH")
    role = resources["PlanningRole" if phase == "PLAN" else "ApplyRole"]
    require(role.get("Type") == "AWS::IAM::Role"
            and role.get("Properties", {}).get("RoleName") == binding.role_arn(phase).rsplit("/", 1)[1]
            and role.get("Condition") == "ExpectedAccountAndRegion", "GRANT_ROLE_SCOPE_MISMATCH")
    return digest(template)


def authorization_response(s3, *, binding, phase, template, expected_digest, dedicated_plan=False,
                           bucket, bucket_owner, kms_key_arn, dedicated_resources=None):
    actual_digest = validate_authorization(binding=binding, phase=phase, template=template, bucket_owner=bucket_owner,
                                           kms_key_arn=kms_key_arn, dedicated_resources=dedicated_resources)
    require(actual_digest == expected_digest, "GRANT_TEMPLATE_MISMATCH")
    name = "NaviganBootstrap" + phase.title() + "-" + binding.request_id[4:]
    result = {"phase": phase, "accountId": binding.account_id, "region": binding.region,
              "stackName": name, "template": json.dumps(template, indent=2) + "\n",
              "templateSha256": expected_digest}
    if not s3 or not bucket:
        return result
    key = f"bootstrap/authorization/{binding.account_id}/{binding.lineage_id}/{phase.lower()}/{expected_digest}.json"
    try:
        version = _publish(s3, bucket, key, bucket_owner, kms_key_arn,
                           result["template"].encode(), expected_digest)
    except BootstrapContractError:
        return {**result, "launchStatus": "VERIFICATION_FAILED"}
    except Exception:
        return {**result, "launchStatus": "PUBLISH_FAILED"}
    try:
        signed = s3.generate_presigned_url("get_object", Params={"Bucket": bucket, "Key": key, "VersionId": version},
                                            ExpiresIn=LINK_SECONDS)
        extended = len(signed) > CONSOLE_URL_LIMIT
        dedicated = dedicated_plan if phase == "PLAN" else bool(dedicated_resources)
        if extended and (not dedicated or len(signed) > TEMPLATE_URL_LIMIT):
            return {**result, "launchStatus": "URL_TOO_LONG"}
        _check_signed_url(signed, bucket, kms_key_arn.split(":")[3], key, version)
    except Exception:
        # Never propagate SDK details, signed URLs or grant data in diagnostics.
        return {**result, "launchStatus": "SIGNING_FAILED"}
    launch = (f"https://{binding.region}.console.aws.amazon.com/cloudformation/home?"
              f"region={binding.region}#/stacks/create/review?" +
              urlencode({"templateURL": signed, "stackName": name}))
    return {**result, "launchUrl": launch, "expiresInSeconds": LINK_SECONDS,
            "launchStatus": "EXTENDED_URL" if extended else "READY"}
