"""Private customer-admin consent template delivery for a governed BRQ.

Only the API may call this after tenant/RBAC, request version, phase and
independent-approval checks. Reuse the existing discovery Quick Create
pattern, including the browser-only download/upload fallback. No AWS
customer call, role creation or Terraform execution occurs here.
"""
import json
import re
from urllib.parse import urlencode

from .bootstrap_contract import digest, require

LINK_SECONDS = 600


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
    # The immutable template key can be reused for a subsequent presigned
    # link only if exact version and encryption are verified by the API.
    # This call uses a new immutable object per authorized template.
    key = f"bootstrap/authorization/{binding.account_id}/{binding.lineage_id}/{phase.lower()}/{expected_digest}.json"
    try:
        obj = s3.put_object(Bucket=bucket, Key=key, Body=result["template"].encode(),
                            ContentType="application/json", CacheControl="no-store", ExpectedBucketOwner=bucket_owner,
                            IfNoneMatch="*", ServerSideEncryption="aws:kms", SSEKMSKeyId=kms_key_arn,
                            Metadata={"template-sha256": expected_digest})
        version = obj.get("VersionId")
        require(isinstance(version, str) and version not in {"", "null"}
                and obj.get("ServerSideEncryption") == "aws:kms"
                and obj.get("SSEKMSKeyId") == kms_key_arn, "AUTHORIZATION_TEMPLATE_NOT_VERSIONED")
        signed = s3.generate_presigned_url("get_object", Params={"Bucket": bucket, "Key": key, "VersionId": version},
                                            ExpiresIn=LINK_SECONDS)
        if isinstance(signed, str) and signed.startswith("https://") and len(signed) <= 1024:
            result["launchUrl"] = (f"https://{binding.region}.console.aws.amazon.com/cloudformation/home?"
                                   f"region={binding.region}#/stacks/quickcreate?" +
                                   urlencode({"templateURL": signed, "stackName": name}))
            result["expiresInSeconds"] = LINK_SECONDS
    except Exception:
        # Never log signed URLs, template content or AWS error details.
        # Return the identical authorized template for browser-only upload.
        pass
    return result
