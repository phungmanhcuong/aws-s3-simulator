"""Bucket configurations (policy, CORS, lifecycle, default encryption, public access block, ownership controls),
UploadPartCopy, and the lifecycle Expiration header; each answer as recorded on real S3 (2026-12-05)."""
from __future__ import annotations

import copy
import datetime
import hashlib
import json
import re

CORS_METHODS = ("GET", "PUT", "POST", "DELETE", "HEAD")
OWNERSHIP = ("BucketOwnerPreferred", "ObjectWriter", "BucketOwnerEnforced")
DEFAULT_ENCRYPTION = {"Rules": [{"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"},
                                 "BucketKeyEnabled": False, "BlockedEncryptionTypes": {"EncryptionType": ["SSE-C"]}}]}
DEFAULT_ACCESS_BLOCK = {"BlockPublicAcls": True, "IgnorePublicAcls": True, "BlockPublicPolicy": True,
                        "RestrictPublicBuckets": True}
MALFORMED = "The XML you provided was not well-formed or did not validate against our published schema"


def _err(*a, **k):
    from .engine import S3Error
    return S3Error(*a, **k)


class Config:
    def _conf(self, b, name: str, default=None):
        return b.__dict__.setdefault("_conf", {}).get(name, copy.deepcopy(default))

    def _set(self, b, name: str, value):
        if value is None:
            b.__dict__.setdefault("_conf", {}).pop(name, None)
        else:
            b.__dict__.setdefault("_conf", {})[name] = value

    # -------------------------------------------------------------------------------- policy
    def op_PutBucketPolicy(self, p, request):
        b = self._bucket(p)
        text = p["Policy"]
        if not text.lstrip().startswith("{"):
            raise _err(400, "MalformedPolicy", "Policies must be valid JSON and the first byte must be '{'")
        try:
            doc = json.loads(text)
        except ValueError:
            raise _err(400, "MalformedPolicy", "Policies must be valid JSON and the first byte must be '{'") from None
        if not doc.get("Statement"):
            raise _err(400, "MalformedPolicy", "Could not parse the policy: Statement is empty!")
        self._set(b, "policy", text)
        return 204, {}

    def op_GetBucketPolicy(self, p, request):
        policy = self._conf(self._bucket(p), "policy")
        if policy is None:
            raise _err(404, "NoSuchBucketPolicy", "The bucket policy does not exist")
        return 200, {"Policy": policy}

    def op_DeleteBucketPolicy(self, p, request):
        self._set(self._bucket(p), "policy", None)
        return 204, {}

    # -------------------------------------------------------------------------------- CORS
    def op_PutBucketCors(self, p, request):
        b = self._bucket(p)
        rules = (p.get("CORSConfiguration") or {}).get("CORSRules") or []
        for r in rules:
            for m in r.get("AllowedMethods") or []:
                if m not in CORS_METHODS:
                    raise _err(400, "InvalidRequest", f"Found unsupported HTTP method in CORS config. Unsupported method "
                                                      f"is {m}")
        self._set(b, "cors", copy.deepcopy(rules))
        return 200, {}

    def op_GetBucketCors(self, p, request):
        rules = self._conf(self._bucket(p), "cors")
        if rules is None:
            raise _err(404, "NoSuchCORSConfiguration", "The CORS configuration does not exist")
        return 200, {"CORSRules": copy.deepcopy(rules)}

    def op_DeleteBucketCors(self, p, request):
        self._set(self._bucket(p), "cors", None)
        return 204, {}

    # -------------------------------------------------------------------------------- lifecycle
    def op_PutBucketLifecycleConfiguration(self, p, request):
        b = self._bucket(p)
        rules = (p.get("LifecycleConfiguration") or {}).get("Rules") or []
        for r in rules:
            if r.get("Status") not in ("Enabled", "Disabled"):
                raise _err(400, "MalformedXML", MALFORMED)
            days = (r.get("Expiration") or {}).get("Days")
            if days is not None and days <= 0:
                raise _err(400, "InvalidArgument", "'Days' for Expiration action must be a positive integer")
        size = p.get("TransitionDefaultMinimumObjectSize") or "all_storage_classes_128K"
        if size not in ("all_storage_classes_128K", "varies_by_storage_class"):
            raise _err(400, "InvalidArgument", f"TransitionDefaultMinimumObjectSize {size!r} is not a known value")
        self._set(b, "lifecycle", {"rules": copy.deepcopy(rules), "size": size})
        return 200, {"TransitionDefaultMinimumObjectSize": size}

    def op_GetBucketLifecycleConfiguration(self, p, request):
        conf = self._conf(self._bucket(p), "lifecycle")
        if conf is None:
            raise _err(404, "NoSuchLifecycleConfiguration", "The lifecycle configuration does not exist")
        return 200, {"TransitionDefaultMinimumObjectSize": conf["size"], "Rules": copy.deepcopy(conf["rules"])}

    def op_DeleteBucketLifecycle(self, p, request):
        self._set(self._bucket(p), "lifecycle", None)
        return 204, {}

    @staticmethod
    def _rule_covers(rule: dict, v) -> bool:
        """Whether a lifecycle rule applies to this object: its prefix, tags and size limits, alone or under And."""
        given = rule.get("Filter") or {"Prefix": rule.get("Prefix")}
        both = given.get("And") or {}
        tags = [(t["Key"], t["Value"]) for t in ([given["Tag"]] if given.get("Tag") else []) + (both.get("Tags") or [])]
        have = [(t["Key"], t["Value"]) for t in v.tags]
        prefixes = [x["Prefix"] for x in (given, both) if x.get("Prefix")]
        above = [x["ObjectSizeGreaterThan"] for x in (given, both) if x.get("ObjectSizeGreaterThan") is not None]
        below = [x["ObjectSizeLessThan"] for x in (given, both) if x.get("ObjectSizeLessThan") is not None]
        return all(v.key.startswith(x) for x in prefixes) and all(t in have for t in tags) and \
            all(len(v.data) > n for n in above) and all(len(v.data) < n for n in below)

    def _expiration(self, b, v) -> dict:
        """The Expiration header of an object a lifecycle rule will expire: midnight UTC after the days have passed."""
        conf = self._conf(b, "lifecycle")
        for r in (conf or {}).get("rules") or []:
            days = (r.get("Expiration") or {}).get("Days")
            if r.get("Status") == "Enabled" and days and self._rule_covers(r, v):
                day = (v.last_modified.astimezone(datetime.timezone.utc).date() + datetime.timedelta(days=days + 1))
                return {"Expiration": f'expiry-date="{day.strftime("%a, %d %b %Y")} 00:00:00 GMT", '
                                      f'rule-id="{r.get("ID", "")}"'}
        return {}

    # -------------------------------------------------------------------------------- encryption, access, ownership
    def op_PutBucketEncryption(self, p, request):
        b = self._bucket(p)
        rules = (p.get("ServerSideEncryptionConfiguration") or {}).get("Rules") or []
        for r in rules:
            alg = (r.get("ApplyServerSideEncryptionByDefault") or {}).get("SSEAlgorithm")
            if alg not in ("AES256", "aws:kms", "aws:kms:dsse"):
                raise _err(400, "MalformedXML", MALFORMED)
        shown = []
        for r in rules:
            row = {"ApplyServerSideEncryptionByDefault": copy.deepcopy(r["ApplyServerSideEncryptionByDefault"]),
                   "BucketKeyEnabled": bool(r.get("BucketKeyEnabled", False)),
                   "BlockedEncryptionTypes": copy.deepcopy(r.get("BlockedEncryptionTypes") or {"EncryptionType": ["SSE-C"]})}
            shown.append(row)
        self._set(b, "encryption", {"Rules": shown})
        return 200, {}

    def op_GetBucketEncryption(self, p, request):
        return 200, {"ServerSideEncryptionConfiguration": self._conf(self._bucket(p), "encryption", DEFAULT_ENCRYPTION)}

    def op_DeleteBucketEncryption(self, p, request):
        self._set(self._bucket(p), "encryption", None)            # back to the default, as on S3
        return 204, {}

    def op_PutPublicAccessBlock(self, p, request):
        b = self._bucket(p)
        given = p.get("PublicAccessBlockConfiguration") or {}
        self._set(b, "access", {k: bool(given.get(k, False)) for k in DEFAULT_ACCESS_BLOCK})
        b.__dict__["_access_deleted"] = False
        return 200, {}

    def op_GetPublicAccessBlock(self, p, request):
        b = self._bucket(p)
        if b.__dict__.get("_access_deleted"):
            raise _err(404, "NoSuchPublicAccessBlockConfiguration", "The public access block configuration was not found")
        return 200, {"PublicAccessBlockConfiguration": self._conf(b, "access", DEFAULT_ACCESS_BLOCK)}

    def op_DeletePublicAccessBlock(self, p, request):
        b = self._bucket(p)
        self._set(b, "access", None)
        b.__dict__["_access_deleted"] = True
        return 204, {}

    def op_PutBucketOwnershipControls(self, p, request):
        b = self._bucket(p)
        rules = (p.get("OwnershipControls") or {}).get("Rules") or []
        if not rules or any(r.get("ObjectOwnership") not in OWNERSHIP for r in rules):
            raise _err(400, "MalformedXML", MALFORMED)
        self._ownership_change(b, rules)
        self._set(b, "ownership", copy.deepcopy(rules))
        b.__dict__["_ownership_deleted"] = False
        return 200, {}

    def op_GetBucketOwnershipControls(self, p, request):
        b = self._bucket(p)
        if b.__dict__.get("_ownership_deleted"):
            raise _err(404, "OwnershipControlsNotFoundError", "The bucket ownership controls were not found")
        return 200, {"OwnershipControls": {"Rules": self._conf(b, "ownership",
                                                               [{"ObjectOwnership": "BucketOwnerEnforced"}])}}

    def op_DeleteBucketOwnershipControls(self, p, request):
        b = self._bucket(p)
        self._set(b, "ownership", None)
        b.__dict__["_ownership_deleted"] = True
        return 204, {}

    # -------------------------------------------------------------------------------- UploadPartCopy
    def op_UploadPartCopy(self, p, request):
        from .engine import S3Error, _no_such_bucket, checksum
        b = self._bucket(p)
        up = self._upload(b, p)
        src = p["CopySource"]
        if isinstance(src, str):              # botocore sends "bucket/key?versionId=..."
            import urllib.parse
            path, _, query = src.partition("?")
            sb, _, sk = urllib.parse.unquote(path.lstrip("/")).partition("/")
            src = {"Bucket": sb, "Key": sk}
            if query.startswith("versionId="):
                src["VersionId"] = query[len("versionId="):]
        sbucket = self.buckets.get(src["Bucket"])
        if sbucket is None:
            raise _no_such_bucket()
        s = self._find(sbucket, src["Key"], src.get("VersionId"))
        self._copy_conditions(p, s)
        data = s.data
        rng = p.get("CopySourceRange")
        if rng:
            m = re.fullmatch(r"bytes=(\d+)-(\d+)", rng)
            if not m or int(m.group(1)) > int(m.group(2)):
                raise S3Error(400, "InvalidArgument", "The x-amz-copy-source-range value must be of the form bytes=first-last "
                                                      "where first and last are the zero-based offsets of the first and last "
                                                      "bytes to copy")
            if int(m.group(2)) >= len(data):
                raise S3Error(400, "InvalidArgument", f"Range specified is not valid for source object of size: "
                                                      f"{len(data)}")
            data = data[int(m.group(1)):int(m.group(2)) + 1]
        n = p["PartNumber"]
        etag = '"%s"' % hashlib.md5(data, usedforsecurity=False).hexdigest()
        now = self.clock()
        up.parts[n] = (etag, data, now)
        out = {"ServerSideEncryption": "AES256", **(up.attrs.get("_sse") or {}),
               "CopyPartResult": {"ETag": etag, "LastModified": now}}
        alg = up.attrs.get("_alg")
        up.attrs.setdefault("_sums", {})[n] = checksum(alg or "CRC32", data)
        if alg:                                    # named only when the upload was created with an algorithm (recorded)
            out["CopyPartResult"][f"Checksum{alg}"] = up.attrs["_sums"][n]
        if s.version_id != "null":
            out["CopySourceVersionId"] = s.version_id
        if up.attrs.get("_version_id"):
            out["VersionId"] = up.attrs["_version_id"]
        return 200, out
