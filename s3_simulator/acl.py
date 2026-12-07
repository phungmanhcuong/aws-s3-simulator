"""ACLs, ListBuckets, bucket names and ExpectedBucketOwner, as recorded on real S3 (2026-12-07, features_0_3.json).

Buckets made today have ObjectOwnership BucketOwnerEnforced and Block Public Access on, so most ACL calls are refused;
the order of the two refusals differs between operations, and both orders are recorded.
"""
from __future__ import annotations

import base64
import re

ACCOUNT = "123456789012"
CANNED = ("private", "public-read", "public-read-write", "authenticated-read", "aws-exec-read", "bucket-owner-read",
          "bucket-owner-full-control", "log-delivery-write")
PUBLIC = ("public-read", "public-read-write", "authenticated-read")
GROUP = "http://acs.amazonaws.com/groups/"
GRANT_PARAMS = ("GrantFullControl", "GrantRead", "GrantReadACP", "GrantWrite", "GrantWriteACP", "AccessControlPolicy")
RESERVED_SUFFIX = ("-s3alias", "--ol-s3", ".mrap", "--table-s3")
NOT_SUPPORTED = ("AccessControlListNotSupported", "The bucket does not allow ACLs")


def _err(*a, **k):
    from .engine import S3Error
    return S3Error(*a, **k)


def _owner():
    from .engine import OWNER
    return OWNER


def grants(acl: str) -> list:
    """The grants a canned ACL gives, for a writer that is the bucket owner (the only account here)."""
    owner = {"Grantee": {"ID": _owner(), "Type": "CanonicalUser"}, "Permission": "FULL_CONTROL"}
    group = lambda name, perm: {"Grantee": {"Type": "Group", "URI": GROUP + name}, "Permission": perm}  # noqa: E731
    extra = {"public-read": [group("global/AllUsers", "READ")],
             "public-read-write": [group("global/AllUsers", "READ"), group("global/AllUsers", "WRITE")],
             "authenticated-read": [group("global/AuthenticatedUsers", "READ")],
             "log-delivery-write": [group("s3/LogDelivery", "WRITE"), group("s3/LogDelivery", "READ_ACP")]}
    return [owner] + extra.get(acl, [])


def check_bucket_name(name: str):
    """Real S3's naming rules for general purpose buckets; botocore already refuses characters outside [a-zA-Z0-9.-_]."""
    if not 3 <= len(name) <= 63:                                # length first, then the suffixes (recorded)
        raise _err(400, "InvalidBucketName", "The specified bucket is not valid.", BucketName=name)
    if name.endswith(RESERVED_SUFFIX):
        raise _err(403, "AccessDenied", "The requested bucket name ends with a reserved suffix")
    if name.endswith("--x-s3"):                                 # a directory bucket name needs its own configuration
        raise _err(400, "MalformedXML", "The XML you provided was not well-formed or did not validate against our "
                                        "published schema")
    if name.endswith("-an"):                                    # account-regional namespace buckets (recorded)
        raise _err(400, "MissingNamespaceHeader", "The requested bucket is an account-regional namespace bucket, but your "
                                                  "request is missing the required x-amz-bucket-namespace header.")
    ok = (3 <= len(name) <= 63 and re.fullmatch(r"[a-z0-9][a-z0-9.-]*[a-z0-9]", name) and ".." not in name
          and ".-" not in name and "-." not in name and not re.fullmatch(r"\d+\.\d+\.\d+\.\d+", name)
          and not name.startswith(("xn--", "sthree-", "amzn-s3-demo-")))
    if not ok:
        raise _err(400, "InvalidBucketName", "The specified bucket is not valid.", BucketName=name)


class Acls:
    # --------------------------------------------------------------------------------------------- helpers
    def _ownership(self, b) -> str:
        if b.__dict__.get("_ownership_deleted"):
            return "ObjectWriter"
        rules = self._conf(b, "ownership", [{"ObjectOwnership": "BucketOwnerEnforced"}])
        return rules[0]["ObjectOwnership"]

    def _blocks_public_acls(self, b) -> bool:
        return bool(self._conf(b, "access", {"BlockPublicAcls": True}).get("BlockPublicAcls"))

    def _public_denied(self, action: str, resource: str):
        return _err(403, "AccessDenied", f"User: arn:aws:iam::{ACCOUNT}:root is not authorized to perform: "
                                         f"s3:{action} on resource: \"arn:aws:s3:::{resource}\" because public ACLs are "
                                         "prevented by the BlockPublicAcls setting in S3 Block Public Access.")

    def _acl_for_write(self, b, p: dict, action: str, resource: str, acl_call: bool) -> list:
        """The grants an object or bucket gets from a write with ACL, or the refusal real S3 gives. For PutObject the
        ownership setting is checked first; for PutObjectAcl / PutBucketAcl the public-ACL block is (recorded)."""
        acl = p.get("ACL")
        if any(p.get(k) for k in GRANT_PARAMS):
            if self._ownership(b) == "BucketOwnerEnforced":
                raise _err(400, *NOT_SUPPORTED)
            from .engine import NotSimulated
            raise NotSimulated("explicit grants (Grant*, AccessControlPolicy) are not simulated; use a canned ACL")
        if acl is None:
            return grants("private")
        if acl not in CANNED:
            raise _err(400, "InvalidArgument", "")                # recorded with an empty message
        enforced = self._ownership(b) == "BucketOwnerEnforced"
        public = acl in PUBLIC and self._blocks_public_acls(b)
        if acl_call:
            if public:
                raise self._public_denied(action, resource)
            if enforced:
                raise _err(400, *NOT_SUPPORTED)
        else:
            if enforced and acl not in ("private", "bucket-owner-full-control"):
                raise _err(400, *NOT_SUPPORTED)
            if public:
                raise self._public_denied(action, resource)
        return grants(acl)

    def _check_expected_owner(self, p: dict, head: bool):
        source = p.get("CopySource")
        if p.get("ExpectedSourceBucketOwner") is not None and source:
            import urllib.parse
            bucket = source.get("Bucket") if isinstance(source, dict) else \
                urllib.parse.unquote(str(source).lstrip("/")).split("/", 1)[0]
            self._check_expected_owner({"Bucket": bucket, "ExpectedBucketOwner": p["ExpectedSourceBucketOwner"]}, head)
        owner = p.get("ExpectedBucketOwner")
        if owner is None or p.get("Bucket") not in self.buckets:
            return
        if not re.fullmatch(r"\d{12}", str(owner)):
            raise _err(400, "InvalidBucketOwnerAWSAccountID", "The value of the expected bucket owner parameter must be "
                                                              f"an AWS Account ID... [{owner}]")
        if owner != ACCOUNT:
            raise _err(403, "403", "Forbidden") if head else _err(403, "AccessDenied", "Access Denied")

    # ----------------------------------------------------------------------------------------- operations
    def op_GetBucketAcl(self, p, request):
        b = self._bucket(p)
        return 200, {"Owner": {"ID": _owner()}, "Grants": b.__dict__.get("_grants") or grants("private")}

    def op_PutBucketAcl(self, p, request):
        b = self._bucket(p)
        b.__dict__["_grants"] = self._acl_for_write(b, p, "PutBucketAcl", b.name, acl_call=True)
        return 200, {}

    def op_GetObjectAcl(self, p, request):
        b = self._bucket(p)
        v = self._find(b, p["Key"], p.get("VersionId"))
        return 200, {"Owner": {"ID": _owner()}, "Grants": v.__dict__.get("_grants") or grants("private")}

    def op_PutObjectAcl(self, p, request):
        b = self._bucket(p)
        v = self._find(b, p["Key"], p.get("VersionId"))
        v.__dict__["_grants"] = self._acl_for_write(b, p, "PutObjectAcl", f"{b.name}/{p['Key']}", acl_call=True)
        return 200, {}

    def op_ListBuckets(self, p, request):
        region = request.get("region") or "us-east-1"
        if p.get("BucketRegion") is not None and p["BucketRegion"] != region:
            raise _err(400, "InvalidArgument", "Requests with bucket-region specified must be made to the corresponding "
                                               "regional endpoint")
        limit = p.get("MaxBuckets")
        if limit is not None and not 1 <= limit <= 10000:
            raise _err(400, "InvalidArgument", "Argument max-buckets must be an integer between 1 and 10000")
        prefix = p.get("Prefix") or ""
        names = sorted(n for n, b in self.buckets.items() if n.startswith(prefix)
                       and (p.get("BucketRegion") is None or b.region == p["BucketRegion"]))
        token = p.get("ContinuationToken")
        if token:
            after = base64.urlsafe_b64decode(token.encode()).decode()
            names = [n for n in names if n > after]
        more = limit is not None and len(names) > limit
        names = names[:limit] if limit is not None else names
        out = {"Buckets": [{"Name": n, "CreationDate": self.buckets[n].__dict__.get("_created") or self.clock(),
                            "BucketRegion": self.buckets[n].region, "BucketArn": f"arn:aws:s3:::{n}"} for n in names],
               "Owner": {"ID": _owner()}}
        if more:
            out["ContinuationToken"] = base64.urlsafe_b64encode(names[-1].encode()).decode()
        if p.get("Prefix") is not None:
            out["Prefix"] = p["Prefix"]
        return 200, out

    def _ownership_change(self, b, rules: list):
        """Switching to BucketOwnerEnforced is refused while the bucket ACL grants more than the owner (recorded)."""
        if rules and rules[0].get("ObjectOwnership") == "BucketOwnerEnforced" and \
                len(b.__dict__.get("_grants") or grants("private")) > 1:
            raise _err(400, "InvalidBucketAclWithObjectOwnership", "Bucket cannot have ACLs set with ObjectOwnership's "
                                                                   "BucketOwnerEnforced setting")
