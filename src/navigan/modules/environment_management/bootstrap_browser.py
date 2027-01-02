"""Private customer-admin consent template delivery for a governed BRQ.

Only the API may call this after tenant/RBAC, request version, phase and
independent-approval checks. Reuse the existing discovery Quick Create
pattern, including the browser-only download/upload fallback. No AWS
customer call, role creation or Terraform execution occurs here.
"""
import json
import re
from urllib.parse import urlencode

from botocore.exceptions import ClientError

from .bootstrap_contract import digest, require

LINK_SECONDS = 600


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
        obj = s3.get_object(**target)
        stream = obj["Body"]
        try:
            require(obj.get("Metadata", {}).get("template-sha256") == expected_digest
                    and obj.get("ContentLength") == len(body)
                    and stream.read(len(body) + 1) == body, "GRANT_TEMPLATE_MISMATCH")
        finally:
            stream.close()
    version = obj.get("VersionId")
    require(isinstance(version, str) and version not in {"", "null"}
            and obj.get("ServerSideEncryption") == "aws:kms"
            and obj.get("SSEKMSKeyId") == kms, "AUTHORIZATION_TEMPLATE_NOT_VERSIONED")
    return version


def authorization_response(s3, *, binding, phase, template, expected_digest,
                           bucket, bucket_owner, kms_key_arn, dedicated_resources=None):
    require(phase in {"PLAN", "APPLY"} and digest(template) == expected_digest,
            "GRANT_TEMPLATE_MISMATCH")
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
        signed = s3.generate_presigned_url("get_object", Params={"Bucket": bucket, "Key": key, "VersionId": version},
                                            ExpiresIn=LINK_SECONDS)
        if isinstance(signed, str) and signed.startswith("https://") and len(signed) <= 1024:
            result["launchUrl"] = (f"https://{binding.region}.console.aws.amazon.com/cloudformation/home?"
                                   f"region={binding.region}#/stacks/create/review?" +
                                   urlencode({"templateURL": signed, "stackName": name}))
            result["expiresInSeconds"] = LINK_SECONDS
    except Exception:
        # Never log signed URLs, template content or AWS error details.
        # Return the identical authorized template for browser-only upload.
        pass
    return result
