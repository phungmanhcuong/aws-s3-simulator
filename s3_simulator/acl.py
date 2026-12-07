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
EC2_READER = "6aa5a366c34c1cbe25dc49211496e913e0351eb0e8c37aa3477e40942ec6b97c"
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
             "log-delivery-write": [group("s3/LogDelivery", "WRITE"), group("s3/LogDelivery", "READ_ACP")],
             # the EC2 service account reads the object (its canonical id; recorded as a second CanonicalUser grant)
             "aws-exec-read": [{"Grantee": {"ID": EC2_READER, "Type": "CanonicalUser"}, "Permission": "READ"}],
             "bucket-owner-read": []}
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
        if b.__dict__.get("_access_deleted") and not b.__dict__.get("_conf", {}).get("access"):
            return False                                  # no public access block configuration at all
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
        if owner is not None and not re.fullmatch(r"\d{12}", str(owner)) and head and p.get("Bucket") in self.buckets:
            raise _err(400, "400", "Bad Request")                 # HEAD: no body, the status is the code (recorded)
        if owner is not None and not re.fullmatch(r"\d{12}", str(owner)) and p.get("_listing"):
            raise _err(400, "InvalidBucketOwnerAWSAccountID", "The value of the expected bucket owner parameter must be "
                                                              f"an AWS Account ID... [{owner}]")   # before the bucket
        if owner is None or p.get("Bucket") not in self.buckets:
            return
        if not re.fullmatch(r"\d{12}", str(owner)):
            raise _err(400, "InvalidBucketOwnerAWSAccountID", "The value of the expected bucket owner parameter must be "
                                                              f"an AWS Account ID... [{owner}]")
        if owner != ACCOUNT:
            raise _err(403, "403", "Forbidden") if head else _err(403, "AccessDenied", "Access Denied")

    # ----------------------------------------------------------------------------------------- operations
    def _shown(self, b, stored) -> list:
        """ACLs are off under BucketOwnerEnforced: the owner has full control, whatever was granted before; with
        IgnorePublicAcls the public grants are not shown (both recorded)."""
        if self._ownership(b) == "BucketOwnerEnforced":
            return grants("private")
        shown = stored or grants("private")
        if not b.__dict__.get("_access_deleted") or b.__dict__.get("_conf", {}).get("access"):
            if self._conf(b, "access", {"IgnorePublicAcls": True}).get("IgnorePublicAcls"):
                shown = [g for g in shown if g["Grantee"].get("URI", "").rsplit("/", 1)[-1] not in
                         ("AllUsers", "AuthenticatedUsers")]
        return shown

    def op_GetBucketAcl(self, p, request):
        b = self._bucket(p)
        return 200, {"Owner": {"ID": _owner()}, "Grants": self._shown(b, b.__dict__.get("_grants"))}

    def op_PutBucketAcl(self, p, request):
        b = self._bucket(p)
        b.__dict__["_grants"] = self._acl_for_write(b, p, "PutBucketAcl", b.name, acl_call=True)
        return 200, {}

    def op_GetObjectAcl(self, p, request):
        b = self._bucket(p)
        v = self._find(b, p["Key"], p.get("VersionId"))
        return 200, {"Owner": {"ID": _owner()}, "Grants": self._shown(b, v.__dict__.get("_grants"))}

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
        every = sorted(n for n in self.buckets if n.startswith(prefix))
        token = p.get("ContinuationToken")
        if token:
            try:
                if not token.startswith("sim"):
                    raise ValueError(token)
                after = base64.urlsafe_b64decode(token[3:].encode()).decode().split("\x00")[0]
            except Exception:  # noqa: BLE001
                raise _err(400, "InvalidArgument", "The continuation token provided is incorrect") from None
            every = [n for n in every if n > after]
        page = every[:limit] if limit is not None else every
        more = limit is not None and len(every) > limit           # counted before the region filter (recorded)
        names = [n for n in page if p.get("BucketRegion") is None or self.buckets[n].region == p["BucketRegion"]]
        out = {"Buckets": [{"Name": n, "CreationDate": self.buckets[n].__dict__.get("_created") or self.clock(),
                            "BucketRegion": self.buckets[n].region, "BucketArn": f"arn:aws:s3:::{n}"} for n in names],
               "Owner": {"ID": _owner()}}
        if more:                                   # a new opaque token every time, as on S3
            self.__dict__["_token_n"] = self.__dict__.get("_token_n", 0) + 1
            out["ContinuationToken"] = "sim" + base64.urlsafe_b64encode(
                f"{page[-1]}\x00{self._token_n}".encode()).decode()
        if p.get("Prefix") is not None:
            out["Prefix"] = p["Prefix"]
        return 200, out

    def _ownership_change(self, b, rules: list):
        """Switching to BucketOwnerEnforced is refused while the bucket ACL grants more than the owner (recorded)."""
        if rules and rules[0].get("ObjectOwnership") == "BucketOwnerEnforced" and \
                len(b.__dict__.get("_grants") or grants("private")) > 1:
            raise _err(400, "InvalidBucketAclWithObjectOwnership", "Bucket cannot have ACLs set with ObjectOwnership's "
                                                                   "BucketOwnerEnforced setting")
