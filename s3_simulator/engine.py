"""The S3 engine: buckets, objects, versions and multipart uploads in memory.

Every response field, status code, error code and message here was taken from recordings of real Amazon S3
(tests/fixtures/real). `Engine.call(operation, params, request)` returns (HTTP status, parsed response) in the form
botocore's parser gives, or raises S3Error.
"""
from __future__ import annotations

import base64
import binascii
import datetime
import hashlib
import re
import secrets
import urllib.parse
import uuid
import zlib
from dataclasses import dataclass, field
from typing import Optional

from . import checks, notifications
from .acl import CANNED, Acls, check_bucket_name
from .config import Config
from .notifications import Notifications

STORAGE_CLASSES = {"STANDARD", "REDUCED_REDUNDANCY", "STANDARD_IA", "ONEZONE_IA", "INTELLIGENT_TIERING", "GLACIER",
                   "DEEP_ARCHIVE", "GLACIER_IR", "EXPRESS_ONEZONE"}
MIN_PART = 5 * 1024 * 1024
OWNER = "75aa57f09aa0c8caeab4f8c24e99d10f8e7faeebf76c078efc7c6caea54ba06a"


class S3Error(Exception):
    def __init__(self, status: int, code: str, message: str, **extra):
        super().__init__(f"{code}: {message}")
        self.status, self.code, self.message, self.extra = status, code, message, extra


class Clock:
    """The simulator's time: the current UTC time plus whatever you add. Called, it returns an aware datetime;
    `advance(seconds)` moves it, so a presigned URL can expire without sleeping."""

    def __init__(self):
        self.offset = 0.0

    def __call__(self) -> datetime.datetime:
        return datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=self.offset)

    def advance(self, seconds: float):
        self.offset += float(seconds)


class NotSimulated(NotImplementedError):
    """The operation or option is outside what this simulator covers (see docs/limits.md)."""


def _no_such_bucket():
    return S3Error(404, "NoSuchBucket", "The specified bucket does not exist")


def _when(value) -> datetime.datetime:
    """A date condition as botocore sends it: a datetime, or text in the HTTP date form."""
    if isinstance(value, datetime.datetime):
        return value if value.tzinfo else value.replace(tzinfo=datetime.timezone.utc)
    import email.utils
    try:
        return email.utils.parsedate_to_datetime(str(value))
    except ValueError:                                 # any other text boto3 takes for a date, such as "2026-01-31"
        import botocore.utils
        return botocore.utils.parse_to_aware_datetime(value)


def _url(text: str) -> str:
    """A key in a listing with EncodingType=url: a space is +, and ~ is encoded too (recorded)."""
    return urllib.parse.quote_plus(text, safe="/").replace("~", "%7E")


def _no_such_key():
    return S3Error(404, "NoSuchKey", "The specified key does not exist.")


def _no_such_upload():
    return S3Error(404, "NoSuchUpload", "The specified upload does not exist. The upload ID may be invalid, or the "
                                         "upload may have been aborted or completed.")


PRECONDITION = "At least one of the pre-conditions you specified did not hold"
TAG_CHARS = re.compile(r"[\w\s+\-=.:/@]*", re.UNICODE)


def _tags_from_header(value) -> list:
    """The x-amz-tagging header ("a=1&b=2") as a tag list, with real S3's errors."""
    if not isinstance(value, str):
        return list(value or [])
    pairs = urllib.parse.parse_qsl(value, keep_blank_values=True)
    if len({k for k, _ in pairs}) != len(pairs):
        raise S3Error(400, "InvalidArgument", "The header 'x-amz-tagging' shall be encoded as UTF-8 then URLEncoded URL "
                                              "query parameters without tag name duplicates.",
                      ArgumentName="x-amz-tagging", ArgumentValue=value)
    return [{"Key": k, "Value": v} for k, v in pairs]


def _check_tags(tags: list, bucket: bool = False) -> list:
    """Tag rules of real S3: 10 per object, unique keys, key 1-128 and value 0-256 characters of a fixed set, no aws:."""
    if not bucket and len(tags) > 10:
        raise S3Error(400, "BadRequest", "Object tags cannot be greater than 10")
    seen = set()
    for tag in tags:
        k, v = tag.get("Key", ""), tag.get("Value", "")
        if k.startswith("aws:"):
            raise S3Error(400, "InvalidTag", "System tags cannot be added/updated by requester" if bucket
                          else "Your TagKey cannot be prefixed with aws:", TagKey=k)
        if bucket and k.lower().startswith("aws:"):
            raise S3Error(400, "InvalidTag", 'Invalid Tag. Tags cannot start with "aws:"(case insensitive) unless they '
                                             'are System Tags that start with "aws:"(case sensitive)', TagKey=k)
        if not 1 <= len(k) <= 128 or not TAG_CHARS.fullmatch(k):
            raise S3Error(400, "InvalidTag", "The TagKey you have provided is invalid", TagKey=k)
        if len(v) > 256 or not TAG_CHARS.fullmatch(v):
            raise S3Error(400, "InvalidTag", "The TagValue you have provided is invalid", TagValue=v)
        if k in seen:
            raise S3Error(400, "InvalidTag", "Cannot provide multiple Tags with the same key", TagKey=k)
        seen.add(k)
    return [dict(x) for x in tags]


def _int_arg(p: dict, name: str, label: str, default: int) -> int:
    """A numeric list argument with real S3's two errors: negative, and past the 32-bit range."""
    n = p.get(name, default)
    if n > 2147483647:
        raise S3Error(400, "InvalidArgument", f"Provided {label} not an integer or within integer range",
                      ArgumentName=label, ArgumentValue=str(n))
    if n < 0:
        raise S3Error(400, "InvalidArgument", f"Argument {label} must be an integer between 0 and 2147483647",
                      ArgumentName=label, ArgumentValue=str(n))
    return n


def _check_key(key: str):
    if len(key.encode()) > 1024:
        raise S3Error(400, "KeyTooLongError", "Your key is too long", MaxSizeAllowed="1024",
                      Size=str(len(key.encode())))
    if key == "..":                       # the request path collapses: real S3 answers a bare 400
        raise S3Error(400, "400", "Bad Request")


def _b64(value: str, size: int):
    try:
        raw = base64.b64decode(value.encode(), validate=True)
    except (binascii.Error, ValueError):
        return None
    return raw if len(raw) == size else None


# ------------------------------------------------------------------------------------------------- checksums
def _crc64nvme_table() -> list:
    poly, table = 0x9A6C9329AC4BC9B5, []
    for i in range(256):
        crc = i
        for _ in range(8):
            crc = (crc >> 1) ^ poly if crc & 1 else crc >> 1
        table.append(crc)
    return table


_CRC64 = _crc64nvme_table()


def crc64nvme(data: bytes) -> int:
    crc = 0xFFFFFFFFFFFFFFFF
    table = _CRC64
    for b in data:
        crc = table[(crc ^ b) & 0xFF] ^ (crc >> 8)
    return crc ^ 0xFFFFFFFFFFFFFFFF


def _crc32c_table() -> list:
    table = []
    for n in range(256):
        c = n
        for _ in range(8):
            c = (c >> 1) ^ 0x82F63B78 if c & 1 else c >> 1
        table.append(c)
    return table


CRC32C_TABLE = _crc32c_table()


def crc32c(data: bytes) -> int:
    """CRC-32C (Castagnoli), in pure Python."""
    c, table = 0xFFFFFFFF, CRC32C_TABLE
    for byte in data:
        c = table[(c ^ byte) & 0xFF] ^ (c >> 8)
    return c ^ 0xFFFFFFFF


def raw_checksum(algorithm: str, data: bytes) -> bytes:
    return base64.b64decode(checksum(algorithm, data))


def checksum(algorithm: str, data: bytes) -> str:
    if algorithm == "CRC32":
        raw = zlib.crc32(data).to_bytes(4, "big")
    elif algorithm == "CRC32C":
        raw = crc32c(data).to_bytes(4, "big")
    elif algorithm == "CRC64NVME":
        raw = crc64nvme(data).to_bytes(8, "big")
    elif algorithm == "SHA1":
        raw = hashlib.sha1(data, usedforsecurity=False).digest()
    elif algorithm == "SHA256":
        raw = hashlib.sha256(data).digest()
    else:
        raise NotSimulated(f"checksum algorithm {algorithm}")
    return base64.b64encode(raw).decode()


# ------------------------------------------------------------------------------------------------- state
@dataclass
class Version:
    key: str
    version_id: str
    last_modified: datetime.datetime
    delete_marker: bool = False
    data: bytes = b""
    etag: str = ""
    content_type: str = "binary/octet-stream"
    metadata: dict = field(default_factory=dict)
    headers: dict = field(default_factory=dict)       # CacheControl, ContentDisposition, ContentEncoding, ...
    storage_class: str = "STANDARD"
    tags: list = field(default_factory=list)
    checksum_algorithm: str = "CRC32"
    checksum_value: str = ""
    checksum_type: str = "FULL_OBJECT"
    part_sums: Optional[list] = None      # COMPOSITE: the checksum of each part, in order
    seq: int = 0                          # order of writes, for conditions on multipart uploads
    part_sizes: Optional[list] = None     # sizes of the parts of a multipart object, in order


@dataclass
class Upload:
    upload_id: str
    key: str
    initiated: datetime.datetime
    attrs: dict
    parts: dict = field(default_factory=dict)         # number -> (etag, data, last modified)


@dataclass
class Bucket:
    name: str
    region: str
    versioning: Optional[str] = None
    mfa_delete: Optional[str] = None
    tags: Optional[list] = None
    keys: dict = field(default_factory=dict)          # key -> [Version, ...] oldest first
    uploads: dict = field(default_factory=dict)
    finished_uploads: set = field(default_factory=set)
    completed: dict = field(default_factory=dict)     # upload id -> the answer of its completion


HEADER_PARAMS = ("CacheControl", "ContentDisposition", "ContentEncoding", "ContentLanguage", "WebsiteRedirectLocation",
                 "Expires")


class Engine(Config, Acls, Notifications):
    def __init__(self, clock=None):
        self.targets: dict = {}            # "sqs", "sns", "lambda" -> where notifications go
        self.sent: list = []               # every notification, for tests to read
        self.events: list = []             # what the running request did, sent when it has succeeded
        self.sequencer = 0x5F0000000000    # grows with every event of an object
        self.buckets: dict = {}
        self.clock = clock or Clock()

    # -- helpers
    def call(self, operation: str, params: dict, request: dict) -> tuple:
        method = getattr(self, "op_" + operation, None)
        if method is None:
            raise NotSimulated(f"s3.{operation} is not simulated")
        refused = checks.not_simulated(params) + notifications.not_simulated(params)
        if refused:
            raise NotSimulated(f"{operation} with {', '.join(refused)}")
        wrong = checks.bad_value(params)
        if wrong:
            raise S3Error(400, "InvalidArgument", f"{wrong[0]} {wrong[1]!r} is not one of {', '.join(wrong[2])}",
                          ArgumentName=wrong[0], ArgumentValue=wrong[1])
        if params.get("EncodingType") not in (None, "url") and params.get("Bucket") in self.buckets:
            raise S3Error(400, "InvalidArgument", "Invalid Encoding Method specified in Request",
                          ArgumentName="encoding-type", ArgumentValue=params["EncodingType"])
        self._check_expected_owner({**params, "_listing": operation == "ListObjectsV2"},
                                   head=operation in ("HeadObject", "HeadBucket"))
        self.events = []
        answer = method(params, request)
        self._announce()
        return answer

    def _bucket(self, params: dict) -> Bucket:
        b = self.buckets.get(params["Bucket"])
        if b is None:
            raise _no_such_bucket()
        return b

    @staticmethod
    def _body(params: dict) -> bytes:
        body = params.get("Body", b"")
        if hasattr(body, "read"):
            body = body.read()
        if isinstance(body, str):
            body = body.encode()
        return bytes(body or b"")

    @staticmethod
    def _new_id() -> str:
        return secrets.token_urlsafe(24)[:32].replace("-", ".")

    @staticmethod
    def _current(b: Bucket, key: str) -> Optional[Version]:
        versions = b.keys.get(key)
        return versions[-1] if versions else None

    def _find(self, b: Bucket, key: str, version_id: Optional[str], tagging: bool = False) -> Version:
        """The version a GET/HEAD/copy source addresses, or the S3 error for it."""
        _check_key(key)
        versions = b.keys.get(key) or []
        if version_id is None:
            if versions and versions[-1].delete_marker and tagging:
                raise S3Error(405, "MethodNotAllowed", "The specified method is not allowed against this resource.",
                              Method="GET", ResourceType="DeleteMarker")
            if not versions or versions[-1].delete_marker:
                raise _no_such_key()
            return versions[-1]
        if version_id != "null" and not re.fullmatch(r"[A-Za-z0-9._]{32}", version_id):
            raise S3Error(400, "InvalidArgument", "Invalid version id specified", ArgumentName="versionId",
                          ArgumentValue=version_id)
        for v in versions:
            if v.version_id == version_id:
                if v.delete_marker:
                    raise S3Error(405, "MethodNotAllowed", "The specified method is not allowed against this resource.")
                return v
        raise S3Error(404, "NoSuchVersion", "The specified version does not exist.", Key=key, VersionId=version_id)

    def _store(self, b: Bucket, v: Version) -> Version:
        self.seq = getattr(self, "seq", 0) + 1
        v.seq = self.seq
        """Add a version as the bucket's versioning state says: a new id when enabled, else replace the null one."""
        versions = b.keys.setdefault(v.key, [])
        if b.versioning == "Enabled":
            v.version_id = self._new_id()
        else:
            v.version_id = "null"
            versions[:] = [x for x in versions if x.version_id != "null"]
        versions.append(v)
        return v

    def _store_upload(self, b: Bucket, v: Version, up: "Upload") -> Version:
        """A finished multipart upload takes the version id and the place in the history of the moment it was started, so an
        object written in between stays the latest (three recordings). Without versioning the later write wins."""
        self.seq = getattr(self, "seq", 0) + 1
        v.version_id = up.attrs.get("_version_id") or "null"
        versions = b.keys.setdefault(v.key, [])
        if v.version_id == "null":
            versions[:] = [x for x in versions if x.version_id != "null"]
        v.seq, v.__dict__["_stored"] = up.attrs["_seq"], self.seq
        versions.insert(sum(1 for x in versions if x.seq < v.seq), v)
        return v

    def _make(self, b: Bucket, key: str, data: bytes, params: dict, request: dict, etag: Optional[str] = None,
              algorithm: Optional[str] = None) -> Version:
        sc = params.get("StorageClass") or "STANDARD"
        if sc not in STORAGE_CLASSES:
            raise S3Error(400, "InvalidStorageClass", "The storage class you specified is not valid",
                          StorageClassRequested=sc)
        _check_key(key)
        algorithm = algorithm or request.get("checksum_algorithm") or "CRC32"
        tags = _check_tags(_tags_from_header(params.get("Tagging")))
        raw_meta = params.get("Metadata") or {}
        metadata = {k.lower(): str(v).strip() for k, v in raw_meta.items()}      # header values lose outer spaces
        if len(metadata) != len(raw_meta):
            # two keys that differ only in case become one header twice: the signature no longer matches
            raise S3Error(403, "SignatureDoesNotMatch", "The request signature we calculated does not match the "
                          "signature you provided. Check your key and signing method.")
        if sum(len(k.encode()) + len(str(v).encode()) for k, v in raw_meta.items()) > 2048:
            raise S3Error(400, "MetadataTooLarge", "Your metadata headers exceed the maximum allowed metadata size",
                          MaxSizeAllowed="2048")
        return Version(key=key, version_id="null", last_modified=self.clock(), data=data,
                       etag=etag or '"%s"' % hashlib.md5(data, usedforsecurity=False).hexdigest(),
                       content_type=params.get("ContentType") or "binary/octet-stream",
                       metadata=metadata,
                       headers={k: params[k] for k in HEADER_PARAMS if params.get(k) is not None},
                       storage_class=sc, tags=tags, checksum_algorithm=algorithm,
                       checksum_value=checksum(algorithm, data))

    # -- buckets
    def op_CreateBucket(self, p, request):
        name = p["Bucket"]
        check_bucket_name(name)
        if p.get("ACL") not in (None, *CANNED):
            raise S3Error(400, "InvalidArgument", "")                 # as recorded for PutObject and PutBucketAcl
        endpoint = request.get("region") or "us-east-1"
        constraint = (p.get("CreateBucketConfiguration") or {}).get("LocationConstraint")
        if constraint == "us-east-1" and endpoint == "us-east-1":       # recorded (location_0_3.json)
            raise S3Error(400, "InvalidLocationConstraint", "The specified location-constraint is not valid")
        # a regional endpoint takes only its own region; the us-east-1 (global) endpoint takes any other (recorded)
        if endpoint != "us-east-1" and (constraint or "us-east-1") != endpoint or \
                (endpoint != "us-east-1" and constraint == "us-east-1"):
            raise S3Error(400, "IllegalLocationConstraintException", f"The {constraint or 'unspecified'} location "
                          "constraint is incompatible for the region specific endpoint this request was sent to.")
        if name in self.buckets and endpoint == "us-east-1" and self.buckets[name].region == "us-east-1":
            return 200, {"Location": f"/{name}", "BucketArn": f"arn:aws:s3:::{name}"}    # us-east-1: 200 again
        if name in self.buckets:
            raise S3Error(409, "BucketAlreadyOwnedByYou", "Your previous request to create the named bucket succeeded "
                                                          "and you already own it.", BucketName=name)
        region = (p.get("CreateBucketConfiguration") or {}).get("LocationConstraint") or "us-east-1"
        ownership = p.get("ObjectOwnership") or "BucketOwnerEnforced"
        if ownership == "BucketOwnerEnforced" and (p.get("ACL") not in (None, "private") or
                                                   any(p.get(k) for k in ("GrantFullControl", "GrantRead", "GrantReadACP",
                                                                          "GrantWrite", "GrantWriteACP"))):
            raise S3Error(400, "InvalidBucketAclWithObjectOwnership", "Bucket cannot have ACLs set with ObjectOwnership's "
                                                                      "BucketOwnerEnforced setting")
        b = Bucket(name, region)
        b.__dict__["_created"] = self.clock()
        if p.get("ObjectOwnership"):
            self._set(b, "ownership", [{"ObjectOwnership": p["ObjectOwnership"]}])
        if p.get("ACL") in ("public-read", "public-read-write", "authenticated-read"):
            raise S3Error(400, "InvalidBucketAclWithBlockPublicAccessError", "Bucket cannot have public ACLs set with "
                                                                              "BlockPublicAccess enabled")
        if p.get("ACL"):
            b.__dict__["_grants"] = self._acl_for_write(b, p, "CreateBucket", name, acl_call=False)
        self.buckets[name] = b
        if region == "us-east-1":
            return 200, {"Location": f"/{name}", "BucketArn": f"arn:aws:s3:::{name}"}
        return 200, {"Location": f"http://{name}.s3.amazonaws.com/", "BucketArn": f"arn:aws:s3:::{name}"}

    def op_DeleteBucket(self, p, request):
        b = self._bucket(p)
        if any(b.keys.values()):
            raise S3Error(409, "BucketNotEmpty", "The bucket you tried to delete is not empty"
                          + (". You must delete all versions in the bucket." if b.versioning else ""), BucketName=b.name)
        del self.buckets[b.name]
        return 204, {}

    def op_HeadBucket(self, p, request):
        b = self.buckets.get(p["Bucket"])
        if b is None:
            raise S3Error(404, "404", "Not Found")
        return 200, {"BucketArn": f"arn:aws:s3:::{b.name}", "BucketRegion": b.region, "AccessPointAlias": False}

    def op_GetBucketLocation(self, p, request):
        b = self._bucket(p)
        return 200, {"LocationConstraint": None if b.region == "us-east-1" else b.region}

    def op_PutBucketVersioning(self, p, request):
        b = self._bucket(p)
        conf = p.get("VersioningConfiguration") or {}
        status = conf.get("Status")
        if status is None:
            raise S3Error(400, "IllegalVersioningConfigurationException", "The Versioning element must be specified")
        if status not in ("Enabled", "Suspended") or conf.get("MFADelete") not in (None, "Enabled", "Disabled"):
            raise S3Error(400, "MalformedXML", "The XML you provided was not well-formed or did not validate against "
                                               "our published schema")
        if p.get("MFA"):                  # no device belongs to this account here, as on S3 for an unknown one
            serial, _, token = str(p["MFA"]).rpartition(" ")
            raise S3Error(403, "NotDeviceOwnerError", f"The device with serial number {serial} that generated token "
                                                      f"{token} is not owned by the authenticated user")
        if conf.get("MFADelete") == "Enabled":
            raise S3Error(403, "AccessDenied", "Mfa Authentication must be used for this request")
        b.versioning = status
        if conf.get("MFADelete"):
            b.mfa_delete = conf["MFADelete"]
        return 200, {}

    def op_GetBucketVersioning(self, p, request):
        b = self._bucket(p)
        out = {"Status": b.versioning} if b.versioning else {}
        if b.mfa_delete:
            out["MFADelete"] = b.mfa_delete
        return 200, out

    def op_PutBucketTagging(self, p, request):
        b = self._bucket(p)
        b.tags = _check_tags(list((p.get("Tagging") or {}).get("TagSet") or []), bucket=True) or None   # empty: none
        return 204, {}

    def op_GetBucketTagging(self, p, request):
        b = self._bucket(p)
        if b.tags is None:
            raise S3Error(404, "NoSuchTagSet", "The TagSet does not exist", BucketName=b.name)
        return 200, {"TagSet": [dict(t) for t in b.tags]}

    def op_DeleteBucketTagging(self, p, request):
        self._bucket(p).tags = None
        return 204, {}

    # -- objects
    def op_PutObject(self, p, request):
        b = self._bucket(p)
        _check_key(p["Key"])
        cur = self._current(b, p["Key"])
        exists = cur is not None and not cur.delete_marker
        not_implemented = S3Error(501, "NotImplemented", "A header you provided implies functionality that is not "
                                                         "implemented", Header="If-None-Match")
        if p.get("IfNoneMatch") and (p["IfNoneMatch"] != "*" or p.get("IfMatch")):
            raise not_implemented          # only "If-None-Match: *" alone is a conditional write
        if p.get("IfMatch") == "*":
            raise not_implemented
        if p.get("IfNoneMatch") == "*" and exists:
            raise S3Error(412, "PreconditionFailed", PRECONDITION, Condition="If-None-Match")
        if p.get("IfMatch") and (not exists or cur.etag.strip('"') != p["IfMatch"].strip('"')):
            if not exists:
                raise _no_such_key()
            raise S3Error(412, "PreconditionFailed", PRECONDITION, Condition="If-Match")
        data = self._body(p)
        if p.get("ContentMD5") is not None:
            md5 = _b64(p["ContentMD5"], 16)
            if md5 is None:
                raise S3Error(400, "InvalidDigest", "The Content-MD5 you specified was invalid.",
                              **{"Content-MD5": p["ContentMD5"]})
            if md5 != hashlib.md5(data, usedforsecurity=False).digest():
                raise S3Error(400, "BadDigest", "The Content-MD5 you specified did not match what we received.")
        given = [(a, p[f"Checksum{a}"]) for a in ("CRC32", "CRC32C", "CRC64NVME", "SHA1", "SHA256")
                 if p.get(f"Checksum{a}") is not None]
        if given:
            alg, value = given[0]
            if p.get("ChecksumAlgorithm") and p["ChecksumAlgorithm"] != alg:
                raise S3Error(400, "InvalidRequest", "Value for x-amz-sdk-checksum-algorithm header is invalid.")
            size = {"CRC32": 4, "CRC32C": 4, "CRC64NVME": 8, "SHA1": 20, "SHA256": 32}[alg]
            if _b64(value, size) is None:
                raise S3Error(400, "InvalidRequest", f"Value for x-amz-checksum-{alg.lower()} header is invalid.")
            if value != checksum(alg, data):
                raise S3Error(400, "BadDigest", f"The {alg} you specified did not match the calculated checksum.")
            request = {**request, "checksum_algorithm": alg}
        acl = self._acl_for_write(b, p, "PutObject", f"{b.name}/{p['Key']}", acl_call=False)
        sse = self._sse_kms(p, request, b)
        v = self._store(b, self._make(b, p["Key"], data, p, request,
                                      etag='"%s"' % secrets.token_hex(16) if sse else None))   # SSE-KMS: no MD5 ETag
        self._happened(b, "ObjectCreated:Put", v.key, v)
        v.__dict__["_grants"], v.__dict__["_sse"] = acl, sse
        out = {**self._expiration(b, v), "ETag": v.etag,
               f"Checksum{v.checksum_algorithm}": v.checksum_value, "ChecksumType": v.checksum_type,
               "ServerSideEncryption": "AES256", **(sse or {})}
        if v.version_id != "null":
            out["VersionId"] = v.version_id
        return 200, out

    def _sse_kms(self, p: dict, request: dict, b: Optional[Bucket] = None) -> Optional[dict]:
        """SSE-KMS with the account's aws/s3 key, given on the call or by the bucket's default encryption (recorded);
        a key id without aws:kms is refused."""
        if p.get("SSEKMSKeyId") and p.get("ServerSideEncryption") not in ("aws:kms", "aws:kms:dsse"):
            raise S3Error(400, "InvalidArgument", "Server Side Encryption with AWS KMS managed key requires HTTP header "
                                                  "x-amz-server-side-encryption : aws:kms")
        if p.get("ServerSideEncryption") is None and b is not None:
            rule = next(iter((self._conf(b, "encryption", None) or {}).get("Rules") or []), None)
            default = (rule or {}).get("ApplyServerSideEncryptionByDefault") or {}
            if default.get("SSEAlgorithm") in ("aws:kms", "aws:kms:dsse"):
                p = {**p, "ServerSideEncryption": default["SSEAlgorithm"], "SSEKMSKeyId": default.get("KMSMasterKeyID"),
                     "BucketKeyEnabled": p.get("BucketKeyEnabled", rule.get("BucketKeyEnabled"))}
        if p.get("ServerSideEncryption") not in ("aws:kms", "aws:kms:dsse"):
            return None
        region = request.get("region") or "us-east-1"
        key = p.get("SSEKMSKeyId") or self.__dict__.setdefault("_aws_s3_keys", {}).setdefault(
            region, f"arn:aws:kms:{region}:123456789012:key/{uuid.uuid4()}")      # the account's aws/s3 key per region
        out = {"ServerSideEncryption": p["ServerSideEncryption"], "SSEKMSKeyId": key}
        if p.get("BucketKeyEnabled") and p["ServerSideEncryption"] == "aws:kms":
            out["BucketKeyEnabled"] = True
        return out

    def _object_fields(self, v: Version, request: dict, full: bool, head: bool, versioned: bool = False) -> dict:
        out = {"AcceptRanges": "bytes", "LastModified": v.last_modified, "ContentLength": len(v.data), "ETag": v.etag}
        if request.get("checksum_mode") == "ENABLED" and full:
            out[f"Checksum{v.checksum_algorithm}"] = v.checksum_value
            out["ChecksumType"] = v.checksum_type
        if v.version_id != "null" or versioned:
            out["VersionId"] = v.version_id
        out.update(v.headers)
        out["ContentType"] = v.content_type
        out["ServerSideEncryption"] = "AES256"
        out["Metadata"] = dict(v.metadata)
        out.update(v.__dict__.get("_sse") or {})
        if v.storage_class != "STANDARD":
            out["StorageClass"] = v.storage_class
        if v.tags:
            out["TagCount"] = len(v.tags)
        return out

    def _read(self, p, request, head: bool):
        b = self.buckets.get(p["Bucket"])
        part = p.get("PartNumber")
        if part is not None and b is not None:
            if not 1 <= part <= 10000:
                raise S3Error(400, "400", "Bad Request") if head else S3Error(
                    400, "InvalidArgument", "Part number must be an integer between 1 and 10000, inclusive",
                    ArgumentName="partNumber", ArgumentValue=str(part))
            if p.get("Range"):
                raise S3Error(400, "400", "Bad Request") if head else S3Error(
                    400, "InvalidRequest", "Cannot specify both Range header and partNumber query parameter")
        try:
            if b is None:
                raise _no_such_bucket()
            v = self._find(b, p["Key"], p.get("VersionId"))
        except S3Error as e:
            if head:                      # a HEAD answer has no body: botocore reports the status as the code
                names = {400: "Bad Request", 404: "Not Found", 405: "Method Not Allowed"}
                raise S3Error(e.status, str(e.status), names.get(e.status, "Error")) from None
            raise
        etag = v.etag.strip('"')
        if p.get("ChecksumMode") not in (None, "ENABLED"):
            raise S3Error(400, "400", "Bad Request") if head else S3Error(
                400, "InvalidArgument", "x-amz-checksum-mode header is invalid.")
        if v.storage_class in ("GLACIER", "DEEP_ARCHIVE") and not head:
            raise S3Error(403, "InvalidObjectState", "The operation is not valid for the object's storage class",
                          StorageClass=v.storage_class)
        if p.get("IfMatch") and p["IfMatch"] != "*" and p["IfMatch"].strip('"') != etag:
            if head:
                raise S3Error(412, "412", "Precondition Failed")
            raise S3Error(412, "PreconditionFailed", PRECONDITION, Condition="If-Match")
        if p.get("IfNoneMatch") and p["IfNoneMatch"].strip('"') in (etag, "*"):
            raise S3Error(304, "304", "Not Modified")
        now, changed = self.clock(), v.last_modified
        since, until = p.get("IfModifiedSince"), p.get("IfUnmodifiedSince")
        if until is not None and not p.get("IfMatch") and changed > _when(until):
            if head:
                raise S3Error(412, "412", "Precondition Failed")
            raise S3Error(412, "PreconditionFailed", PRECONDITION, Condition="If-Unmodified-Since")
        # a date in the future is ignored, as on S3; with If-None-Match the date is not looked at
        if since is not None and not p.get("IfNoneMatch") and _when(since) <= now and changed <= _when(since):
            raise S3Error(304, "304", "Not Modified")
        data, status, extra = v.data, 200, {}
        if part is not None:
            sizes = v.part_sizes if v.part_sizes is not None else [len(v.data)]
            if part > len(sizes):
                raise S3Error(416, "416", "Requested Range Not Satisfiable") if head else S3Error(
                    416, "InvalidPartNumber", "The requested partnumber is not satisfiable",
                    PartNumberRequested=str(part), ActualPartCount=str(len(sizes)))
            start = sum(sizes[:part - 1])
            if len(v.data):
                data, status = v.data[start:start + sizes[part - 1]], 206
                extra["ContentRange"] = f"bytes {start}-{start + sizes[part - 1] - 1}/{len(v.data)}"
            if v.part_sizes is not None:
                extra["PartsCount"] = len(sizes)
            if v.part_sums and not head and request.get("checksum_mode") == "ENABLED":     # that part's own checksum
                extra.update({f"Checksum{v.checksum_algorithm}": v.part_sums[part - 1], "ChecksumType": "COMPOSITE"})
        rng = p.get("Range")
        m = re.fullmatch(r"bytes=(\d*)-(\d*)", rng or "")
        if rng and m and (m.group(1) or m.group(2)):
            size = len(v.data)
            ignore = False                # a range real S3 does not act on: the whole object, status 200
            if m.group(1):
                start = int(m.group(1))
                end = min(int(m.group(2)) if m.group(2) else size - 1, size - 1)
                if m.group(2) and int(m.group(2)) < start:
                    ignore = True
            else:
                start, end = max(size - int(m.group(2)), 0), size - 1
                if int(m.group(2)) == 0:
                    start = size          # "bytes=-0" can never be satisfied
                elif size == 0:
                    ignore = True
            if not ignore:
                if start >= size:
                    if head:
                        raise S3Error(416, "416", "Requested Range Not Satisfiable")
                    raise S3Error(416, "InvalidRange", "The requested range is not satisfiable", RangeRequested=rng,
                                  ActualObjectSize=str(size))
                data, status = v.data[start:end + 1], 206
                extra["ContentRange"] = f"bytes {start}-{end}/{size}"
        out = self._object_fields(v, request, full=len(data) == len(v.data), head=head,
                                  versioned=b.versioning is not None)
        for name in ("CacheControl", "ContentDisposition", "ContentEncoding", "ContentLanguage", "ContentType",
                     "Expires"):
            if p.get("Response" + name) is not None and (not head or name == "ContentType"):
                out[name] = p["Response" + name]
        out.update(self._expiration(b, v))
        if out.get("Expires") is not None:      # botocore gives the header as a date and as the text it received
            raw = out["Expires"]
            text = raw if isinstance(raw, str) else _when(raw).strftime("%a, %d %b %Y %H:%M:%S GMT")
            out["ExpiresString"] = text
            try:
                out["Expires"] = _when(text)
            except (TypeError, ValueError):
                out.pop("Expires")              # text that is not a date: botocore keeps only the text

        out["ContentLength"] = len(data)
        out.update(extra)
        if not head:
            out["Body"] = data
        return status, out

    def op_GetObject(self, p, request):
        return self._read(p, request, head=False)

    def op_HeadObject(self, p, request):
        return self._read(p, request, head=True)

    def _delete(self, b: Bucket, key: str, version_id: Optional[str]) -> dict:
        _check_key(key)
        versions = b.keys.get(key) or []
        if version_id is not None:
            if version_id != "null" and not re.fullmatch(r"[A-Za-z0-9._]{32}", version_id):
                raise S3Error(400, "InvalidArgument", "Invalid version id specified", ArgumentName="versionId",
                              ArgumentValue=version_id)
            for v in versions:
                if v.version_id == version_id:
                    versions.remove(v)
                    self._happened(b, "ObjectRemoved:Delete", key, v)
                    if not versions:
                        b.keys.pop(key, None)
                    return {"DeleteMarker": True, "VersionId": version_id} if v.delete_marker else \
                        {"VersionId": version_id}
            return {"VersionId": version_id}
        if b.versioning is None:
            if b.keys.pop(key, None):
                self._happened(b, "ObjectRemoved:Delete", key)
            return {}
        marker = Version(key=key, version_id="null", last_modified=self.clock(), delete_marker=True)
        self._store(b, marker)
        self._happened(b, "ObjectRemoved:DeleteMarkerCreated", key, marker)
        return {"DeleteMarker": True, "VersionId": marker.version_id}

    def _if_match(self, b: Bucket, key: str, wanted: Optional[str]):
        """If-Match on a write or delete: a missing object is NoSuchKey, another ETag PreconditionFailed."""
        if not wanted:
            return
        cur = self._current(b, key)
        if cur is None or cur.delete_marker:
            raise _no_such_key()
        if wanted != "*" and cur.etag.strip('"') != wanted.strip('"'):
            raise S3Error(412, "PreconditionFailed", PRECONDITION, Condition="If-Match")

    def op_DeleteObject(self, p, request):
        b = self._bucket(p)
        if p.get("IfMatch") and p.get("VersionId"):
            raise S3Error(501, "NotImplemented", "A header you provided implies functionality that is not implemented",
                          Header="If-Match")
        self._if_match(b, p["Key"], p.get("IfMatch"))
        return 204, self._delete(b, p["Key"], p.get("VersionId"))

    def op_DeleteObjects(self, p, request):
        b = self._bucket(p)
        spec = p.get("Delete") or {}
        if not spec.get("Objects") or len(spec["Objects"]) > 1000:        # 1 to 1000 keys (recorded)
            raise S3Error(400, "MalformedXML", "The XML you provided was not well-formed or did not validate against "
                                               "our published schema")
        deleted, errors, done = [], [], set()
        for o in spec["Objects"]:
            if (o["Key"], o.get("VersionId")) in done:      # the same key twice is deleted and reported once
                continue
            done.add((o["Key"], o.get("VersionId")))
            if o.get("ETag") and o.get("VersionId"):
                errors.append({"Key": o["Key"], "VersionId": o["VersionId"], "Code": "NotImplemented",
                               "Message": "A form field you provided implies functionality that is not implemented"})
                continue
            if o.get("ETag"):
                cur = self._current(b, o["Key"])
                if cur is None or cur.delete_marker:      # a condition on a key that is not there (recorded)
                    errors.append({"Code": "NoSuchKey", "Key": o["Key"], "Message": "The specified key does not exist."})
                    continue
                if o["ETag"] != "*" and cur.etag.strip('"') != o["ETag"].strip('"'):
                    errors.append({"Code": "PreconditionFailed", "Key": o["Key"], "Message": PRECONDITION})
                    continue
            try:
                r = self._delete(b, o["Key"], o.get("VersionId"))
            except S3Error:
                errors.append({"Key": o["Key"], "VersionId": o["VersionId"], "Code": "NoSuchVersion",
                               "Message": "The specified version does not exist."})
                continue
            entry = {"Key": o["Key"]}
            if o.get("VersionId"):
                entry["VersionId"] = o["VersionId"]
                if r.get("DeleteMarker"):
                    entry.update(DeleteMarker=True, DeleteMarkerVersionId=o["VersionId"])
            elif r.get("DeleteMarker"):
                entry.update(DeleteMarker=True, DeleteMarkerVersionId=r["VersionId"])
            deleted.append(entry)
        out = {} if spec.get("Quiet") or not deleted else {"Deleted": deleted}
        if errors:
            out["Errors"] = sorted(errors, key=lambda e: e["Key"]) if any(o.get("ETag") for o in spec["Objects"]) \
                else errors
        return 200, out

    def _copy_conditions(self, p: dict, s: "Version"):
        """The CopySourceIf* conditions of CopyObject and UploadPartCopy."""
        setag = s.etag.strip('"')
        if (p.get("CopySourceIfMatch") and p["CopySourceIfMatch"].strip('"') not in (setag, "*")) or \
                (p.get("CopySourceIfNoneMatch") and p["CopySourceIfNoneMatch"].strip('"') in (setag, "*")):
            raise S3Error(412, "PreconditionFailed", PRECONDITION)
        now = self.clock()
        if (p.get("CopySourceIfUnmodifiedSince") is not None and not p.get("CopySourceIfMatch")
                and s.last_modified > _when(p["CopySourceIfUnmodifiedSince"])) or \
                (p.get("CopySourceIfModifiedSince") is not None and not p.get("CopySourceIfNoneMatch")
                 and _when(p["CopySourceIfModifiedSince"]) <= now
                 and s.last_modified <= _when(p["CopySourceIfModifiedSince"])):
            raise S3Error(412, "PreconditionFailed", PRECONDITION)

    def op_CopyObject(self, p, request):
        dst = self._bucket(p)
        src = p["CopySource"]
        if isinstance(src, str):
            path, _, query = src.partition("?")
            path = path[1:] if path.startswith("/") else path
            sb, _, sk = urllib.parse.unquote(path).partition("/")
            if not sb:
                raise S3Error(400, "InvalidArgument", "Invalid copy source bucket name",
                              ArgumentName="x-amz-copy-source", ArgumentValue=src)
            if not sk:
                raise S3Error(400, "InvalidArgument", "Invalid copy source object key",
                              ArgumentName="x-amz-copy-source", ArgumentValue=src)
            src = {"Bucket": sb, "Key": sk}
            if query.startswith("versionId="):
                src["VersionId"] = query[len("versionId="):]
        if p.get("MetadataDirective") not in (None, "COPY", "REPLACE"):
            raise S3Error(400, "InvalidArgument", "Unknown metadata directive.",
                          ArgumentName="x-amz-metadata-directive", ArgumentValue=p["MetadataDirective"])
        if p.get("TaggingDirective") not in (None, "COPY", "REPLACE"):
            raise S3Error(400, "InvalidArgument", "Unknown tagging directive.",
                          ArgumentName="x-amz-tagging-directive", ArgumentValue=p["TaggingDirective"])
        sbucket = self.buckets.get(src["Bucket"])
        if sbucket is None:
            raise _no_such_bucket()
        try:
            s = self._find(sbucket, src["Key"], src.get("VersionId"))
        except S3Error as e:
            if e.code == "MethodNotAllowed":
                raise S3Error(400, "InvalidRequest", "The source of a copy request may not specifically refer to a "
                                                     "delete marker by version id.") from None
            if e.code == "InvalidArgument" and src.get("VersionId"):
                raise S3Error(400, "InvalidRequest", "Invalid Request") from None
            raise
        if s.storage_class in ("GLACIER", "DEEP_ARCHIVE"):
            raise S3Error(403, "InvalidObjectState", "Operation is not valid for the source object's storage class",
                          StorageClass=s.storage_class)
        self._copy_conditions(p, s)
        cur = self._current(dst, p["Key"])
        if p.get("IfNoneMatch") == "*" and cur is not None and not cur.delete_marker:
            raise S3Error(412, "PreconditionFailed", PRECONDITION, Condition="If-None-Match")
        self._if_match(dst, p["Key"], p.get("IfMatch"))
        copy_acl = self._acl_for_write(dst, p, "CopyObject", f"{sbucket.name}/{src['Key']}", acl_call=False)
        replace = p.get("MetadataDirective") == "REPLACE"
        changed = replace or p.get("StorageClass") or p.get("WebsiteRedirectLocation") or p.get("ServerSideEncryption")
        if sbucket is dst and src["Key"] == p["Key"] and not src.get("VersionId") and not changed:
            raise S3Error(400, "InvalidRequest", "This copy request is illegal because it is trying to copy an object to "
                          "itself without changing the object's metadata, storage class, website redirect location or "
                          "encryption attributes.")
        attrs = dict(p) if replace else {"ContentType": s.content_type, "Metadata": s.metadata, **s.headers}
        attrs["StorageClass"] = p.get("StorageClass") or "STANDARD"
        attrs["Tagging"] = p.get("Tagging") if p.get("TaggingDirective") == "REPLACE" else s.tags
        # a copy is a new single-part object: a multipart source's "-N" ETag becomes the MD5 of the bytes
        sse = self._sse_kms(p, request, dst)
        v = self._store(dst, self._make(dst, p["Key"], s.data, attrs, request,
                                        etag='"%s"' % secrets.token_hex(16) if sse else
                                        None if "-" in s.etag or s.__dict__.get("_sse") else s.etag,
                                        algorithm=p.get("ChecksumAlgorithm") or s.checksum_algorithm))
        self._happened(dst, "ObjectCreated:Copy", v.key, v)
        v.__dict__["_grants"] = copy_acl
        v.__dict__["_sse"] = sse
        out = {"ServerSideEncryption": "AES256", **(sse or {}),
               "CopyObjectResult": {"ETag": v.etag, "LastModified": v.last_modified, "ChecksumType": "FULL_OBJECT",
                                    f"Checksum{v.checksum_algorithm}": v.checksum_value}}
        if v.version_id != "null":
            out["VersionId"] = v.version_id
        if s.version_id != "null":
            out["CopySourceVersionId"] = s.version_id
        return 200, out

    # -- tagging
    def op_PutObjectTagging(self, p, request):
        b = self._bucket(p)
        v = self._find(b, p["Key"], p.get("VersionId"), tagging=True)
        v.tags = _check_tags(list((p.get("Tagging") or {}).get("TagSet") or []))
        return 200, ({"VersionId": v.version_id} if v.version_id != "null" else {})

    def op_GetObjectTagging(self, p, request):
        v = self._find(self._bucket(p), p["Key"], p.get("VersionId"), tagging=True)
        out = {"TagSet": [dict(t) for t in v.tags]}
        if v.version_id != "null":
            out["VersionId"] = v.version_id
        return 200, out

    def op_DeleteObjectTagging(self, p, request):
        v = self._find(self._bucket(p), p["Key"], p.get("VersionId"), tagging=True)
        v.tags = []
        return 204, ({"VersionId": v.version_id} if v.version_id != "null" else {})

    # -- listing
    @staticmethod
    def _max_keys(p, name="MaxKeys") -> int:
        n = p.get(name, 1000)
        if not 0 <= n <= 2147483647:
            raise S3Error(400, "InvalidArgument", "Argument maxKeys must be an integer between 0 and 2147483647",
                          ArgumentName="maxKeys", ArgumentValue=str(n))
        return min(n, 1000)

    @staticmethod
    def _entry(v: Version, owner: bool) -> dict:
        e = {"Key": v.key, "LastModified": v.last_modified, "ETag": v.etag,
             "ChecksumAlgorithm": [v.checksum_algorithm], "ChecksumType": v.checksum_type, "Size": len(v.data),
             "StorageClass": v.storage_class}
        if owner:
            e["Owner"] = {"ID": OWNER}
        return e

    def _list(self, b: Bucket, prefix: str, delimiter: str, after: str, limit: int) -> tuple:
        """(items, truncated, last): items are Version objects or common-prefix strings, in key order after `after`."""
        items, seen, last, truncated = [], set(), "", False
        live = sorted((k for k, vs in b.keys.items() if vs and not vs[-1].delete_marker), key=lambda k: k.encode())
        for key in live:
            if not key.startswith(prefix):
                continue
            item = b.keys[key][-1]
            group = None
            if delimiter:
                cut = key.find(delimiter, len(prefix))
                if cut >= 0:
                    group = key[:cut + len(delimiter)]
            marker = group or key
            if marker.encode() <= after.encode() and after:
                continue
            if group is not None:
                if group in seen:
                    continue
                item = group
            if len(items) >= limit:
                truncated = True
                break
            if group is not None:
                seen.add(group)
            items.append(item)
            last = marker
        return items, truncated, last

    def op_ListObjectsV2(self, p, request):
        b = self._bucket(p)
        limit = self._max_keys(p)
        if p.get("EncodingType") not in (None, "url"):
            raise S3Error(400, "InvalidArgument", "Invalid Encoding Method specified in Request",
                          ArgumentName="encoding-type", ArgumentValue=p["EncodingType"])
        enc = _url if p.get("EncodingType") == "url" else (lambda s: s)
        prefix, delimiter = p.get("Prefix") or "", p.get("Delimiter") or ""
        after = p.get("StartAfter") or ""
        token = p.get("ContinuationToken")
        if token is not None:
            try:
                raw = base64.b64decode(token.encode(), validate=True)
                if not raw.startswith(b"s3sim:"):
                    raise ValueError
                after = raw[6:].decode().partition(":")[2]
            except (binascii.Error, ValueError, UnicodeDecodeError):
                raise S3Error(400, "InvalidArgument", "The continuation token provided is incorrect",
                              ArgumentName="continuation-token") from None
        items, truncated, last = self._list(b, prefix, delimiter, after, limit) if limit else ([], False, "")
        out = {"IsTruncated": truncated}
        contents = [self._entry(v, bool(p.get("FetchOwner"))) for v in items if isinstance(v, Version)]
        for c in contents:
            c["Key"] = enc(c["Key"])
        if contents:
            out["Contents"] = contents
        out["Name"] = b.name
        out["Prefix"] = enc(prefix)
        if delimiter:
            out["Delimiter"] = enc(delimiter)
        out["MaxKeys"] = p.get("MaxKeys", 1000)
        groups = [{"Prefix": enc(g)} for g in items if isinstance(g, str)]
        if groups:
            out["CommonPrefixes"] = groups
        if p.get("EncodingType"):
            out["EncodingType"] = p["EncodingType"]
        out["KeyCount"] = len(items)
        if token is not None:
            out["ContinuationToken"] = token
        if truncated:
            # a new token for every page, as real S3 gives
            out["NextContinuationToken"] = base64.b64encode(
                b"s3sim:" + secrets.token_hex(4).encode() + b":" + last.encode()).decode()
        if p.get("StartAfter") and token is None:
            out["StartAfter"] = enc(p["StartAfter"])
        return 200, out

    def op_ListObjects(self, p, request):
        b = self._bucket(p)
        limit = self._max_keys(p)
        if p.get("EncodingType") not in (None, "url"):
            raise S3Error(400, "InvalidArgument", "Invalid Encoding Method specified in Request",
                          ArgumentName="encoding-type", ArgumentValue=p["EncodingType"])
        enc = _url if p.get("EncodingType") == "url" else (lambda s: s)
        prefix, delimiter, marker = p.get("Prefix") or "", p.get("Delimiter") or "", p.get("Marker") or ""
        items, truncated, last = self._list(b, prefix, delimiter, marker, limit) if limit else ([], False, "")
        out = {"IsTruncated": truncated, "Marker": enc(marker)}
        if truncated and delimiter:
            out["NextMarker"] = enc(last)
        contents = [self._entry(v, True) for v in items if isinstance(v, Version)]
        for c in contents:
            c["Key"] = enc(c["Key"])
        if contents:
            out["Contents"] = contents
        out["Name"], out["Prefix"] = b.name, enc(prefix)
        if delimiter:
            out["Delimiter"] = enc(delimiter)
        out["MaxKeys"] = p.get("MaxKeys", 1000)
        groups = [{"Prefix": enc(g)} for g in items if isinstance(g, str)]
        if groups:
            out["CommonPrefixes"] = groups
        if p.get("EncodingType"):
            out["EncodingType"] = p["EncodingType"]
        return 200, out

    def op_ListObjectVersions(self, p, request):
        if p.get("VersionIdMarker") and not p.get("KeyMarker"):      # checked before the bucket is looked up
            raise S3Error(400, "InvalidArgument", "A version-id marker cannot be specified without a key marker.",
                          ArgumentName="version-id-marker", ArgumentValue=p["VersionIdMarker"])
        b = self._bucket(p)
        limit = self._max_keys(p)
        vm = p.get("VersionIdMarker")
        if vm and vm != "null" and not re.fullmatch(r"[A-Za-z0-9._]{32}", vm):
            raise S3Error(400, "InvalidArgument", "Invalid version id specified", ArgumentName="version-id-marker",
                          ArgumentValue=vm)
        enc = _url if p.get("EncodingType") == "url" else (lambda s: s)
        prefix, delimiter = p.get("Prefix") or "", p.get("Delimiter") or ""
        key_marker, vid_marker = p.get("KeyMarker") or "", p.get("VersionIdMarker") or ""
        rows, groups, seen = [], [], set()
        truncated, last = False, None
        for key in sorted(b.keys, key=lambda k: k.encode()):
            if not key.startswith(prefix) or (key_marker and key.encode() < key_marker.encode()):
                continue
            if delimiter and len(key_marker) > len(prefix) and key_marker.endswith(delimiter) and not vid_marker and \
                    key.startswith(key_marker):
                continue                               # the marker is a group: the page before ended with it
            versions = list(reversed(b.keys[key]))
            if key == key_marker:
                if vid_marker:            # go on after that version of the key
                    ids = [v.version_id for v in versions]      # a version deleted since: the key's versions again
                    versions = versions[ids.index(vid_marker) + 1:] if vid_marker in ids else versions
                else:
                    continue
            if delimiter:
                cut = key.find(delimiter, len(prefix))
                if cut >= 0:
                    group = key[:cut + len(delimiter)]
                    if group not in seen:
                        if len(rows) + len(groups) >= limit:
                            truncated = True
                            break
                        seen.add(group)
                        groups.append(group)
                        last = group
                    continue
            for v in versions:
                if len(rows) + len(groups) >= limit:
                    truncated = True
                    break
                rows.append((v, v is b.keys[key][-1]))
                last = v
            if truncated:
                break
        truncated = truncated and limit > 0
        out = {"IsTruncated": truncated, "KeyMarker": enc(key_marker), "VersionIdMarker": vid_marker}
        if truncated and isinstance(last, str):
            out["NextKeyMarker"] = enc(last)           # a page that ends with a group names it, without a version (recorded)
        elif truncated and last is not None:
            out["NextKeyMarker"], out["NextVersionIdMarker"] = enc(last.key), last.version_id
        versions = [{"ETag": v.etag, "ChecksumAlgorithm": [v.checksum_algorithm], "ChecksumType": v.checksum_type,
                     "Size": len(v.data), "StorageClass": v.storage_class, "Key": enc(v.key),
                     "VersionId": v.version_id, "IsLatest": latest, "LastModified": v.last_modified,
                     "Owner": {"ID": OWNER}} for v, latest in rows if not v.delete_marker]
        markers = [{"Owner": {"ID": OWNER}, "Key": enc(v.key), "VersionId": v.version_id, "IsLatest": latest,
                    "LastModified": v.last_modified} for v, latest in rows if v.delete_marker]
        if versions:
            out["Versions"] = versions
        if markers:
            out["DeleteMarkers"] = markers
        out["Name"], out["Prefix"] = b.name, enc(prefix)
        if delimiter:
            out["Delimiter"] = enc(delimiter)
        out["MaxKeys"] = p.get("MaxKeys", 1000)
        if groups:
            out["CommonPrefixes"] = [{"Prefix": enc(g)} for g in groups]
        if p.get("EncodingType"):
            out["EncodingType"] = p["EncodingType"]
        return 200, out

    # -- multipart
    def _upload(self, b: Bucket, p) -> Upload:
        up = b.uploads.get(p["UploadId"])
        if up is None or up.key != p["Key"]:
            raise _no_such_upload()
        return up

    def op_CreateMultipartUpload(self, p, request):
        b = self._bucket(p)
        self._make(b, p["Key"], b"", p, request)          # validates the storage class
        alg, kind = p.get("ChecksumAlgorithm"), p.get("ChecksumType")
        if kind and not alg:
            raise S3Error(400, "InvalidRequest", "The x-amz-checksum-type header can only be used with the "
                                                 "x-amz-checksum-algorithm header.")
        if (kind == "COMPOSITE" and alg == "CRC64NVME") or (kind == "FULL_OBJECT" and alg in ("SHA1", "SHA256")):
            raise S3Error(400, "InvalidRequest", f"The {kind} checksum type cannot be used with the {alg.lower()} "
                                                 "checksum algorithm.")
        acl = self._acl_for_write(b, p, "PutObject", f"{b.name}/{p['Key']}", acl_call=False)
        sse = self._sse_kms(p, request, b)               # refused before the upload exists
        up = Upload(secrets.token_urlsafe(96)[:128], p["Key"], self.clock(), dict(p))
        up.attrs["_grants"] = acl                      # the canned ACL of the upload becomes the object's (recorded)
        b.uploads[up.upload_id] = up
        up.attrs["_sse"] = sse
        out = {"ServerSideEncryption": "AES256", **(sse or {}), "Bucket": b.name, "Key": up.key,
               "UploadId": up.upload_id}
        alg = p.get("ChecksumAlgorithm")
        if alg:
            kind = p.get("ChecksumType") or ("FULL_OBJECT" if alg == "CRC64NVME" else "COMPOSITE")
            checksum(alg, b"")                                    # an algorithm that is not simulated says so
            up.attrs.update(_alg=alg, _ctype=kind)
            out.update(ChecksumAlgorithm=alg, ChecksumType=kind)
        self.seq = up.attrs["_seq"] = getattr(self, "seq", 0) + 1
        if b.versioning == "Enabled":     # real S3 names the version the upload will become, from the start
            up.attrs["_version_id"] = out["VersionId"] = self._new_id()
        return 200, out

    def op_UploadPart(self, p, request):
        b = self._bucket(p)
        up = self._upload(b, p)
        n = p["PartNumber"]
        if not 1 <= n <= 10000:
            raise S3Error(400, "InvalidArgument", "Part number must be an integer between 1 and 10000, inclusive",
                          ArgumentName="partNumber", ArgumentValue=str(n))
        data = self._body(p)
        if p.get("ContentMD5") is not None:
            md5 = _b64(p["ContentMD5"], 16)
            if md5 is None:
                raise S3Error(400, "InvalidDigest", "The Content-MD5 you specified was invalid.",
                              **{"Content-MD5": p["ContentMD5"]})
            if md5 != hashlib.md5(data, usedforsecurity=False).digest():
                raise S3Error(400, "BadDigest", "The Content-MD5 you specified did not match what we received.")
        for a in ("CRC32", "CRC32C", "CRC64NVME", "SHA1", "SHA256"):
            if p.get(f"Checksum{a}") is not None and p[f"Checksum{a}"] != checksum(a, data):
                raise S3Error(400, "BadDigest", f"The {a} you specified did not match the calculated checksum.")
        etag = '"%s"' % (secrets.token_hex(16) if up.attrs.get("_sse") else hashlib.md5(data, usedforsecurity=False).hexdigest())
        up.parts[n] = (etag, data, self.clock())
        algorithm = up.attrs.get("_alg") or request.get("checksum_algorithm") or "CRC32"
        up.attrs.setdefault("_sums", {})[n] = checksum(algorithm, data)
        out = {"ServerSideEncryption": "AES256", "ETag": etag, f"Checksum{algorithm}": up.attrs["_sums"][n],
               **(up.attrs.get("_sse") or {})}
        if up.attrs.get("_version_id"):
            out["VersionId"] = up.attrs["_version_id"]
        return 200, out

    def op_ListParts(self, p, request):
        b = self._bucket(p)
        up = self._upload(b, p)
        limit = min(_int_arg(p, "MaxParts", "max-parts", 1000), 1000)
        marker = _int_arg(p, "PartNumberMarker", "part-number-marker", 0)
        numbers = [n for n in sorted(up.parts) if n > marker]
        truncated = len(numbers) > limit > 0
        numbers = numbers[:limit]
        out = {**({"VersionId": up.attrs["_version_id"]} if up.attrs.get("_version_id") else {}),
               "Bucket": b.name, "Key": up.key, "UploadId": up.upload_id, "PartNumberMarker": marker,
               "NextPartNumberMarker": numbers[-1] if numbers else 0, "MaxParts": limit, "IsTruncated": truncated}
        if numbers:
            alg = up.attrs.get("_alg")
            out["Parts"] = [{"PartNumber": n, "LastModified": up.parts[n][2], "ETag": up.parts[n][0],
                             "Size": len(up.parts[n][1]),
                             **({f"Checksum{alg}": up.attrs["_sums"][n]} if alg else {})} for n in numbers]
        out.update(Initiator={"ID": OWNER}, Owner={"ID": OWNER},
                   StorageClass=up.attrs.get("StorageClass") or "STANDARD")
        if up.attrs.get("_alg"):
            out.update(ChecksumAlgorithm=up.attrs["_alg"], ChecksumType=up.attrs["_ctype"])
        return 200, out

    def op_CompleteMultipartUpload(self, p, request):
        b = self._bucket(p)
        if p["UploadId"] in b.completed and b.completed[p["UploadId"]]["Key"] == p["Key"]:
            return 200, dict(b.completed[p["UploadId"]])       # completing again answers again, without checksums
        up = self._upload(b, p)
        cur = self._current(b, up.key)
        exists = cur is not None and not cur.delete_marker
        if p.get("IfNoneMatch") == "*" and exists:
            raise S3Error(412, "PreconditionFailed", PRECONDITION, Condition="If-None-Match")
        self._if_match(b, up.key, p.get("IfMatch"))
        if (p.get("IfMatch") or p.get("IfNoneMatch")) and exists and \
                cur.__dict__.get("_stored", cur.seq) > up.attrs.get("_seq", 0):
            # the object was written after the upload began (one recording)
            raise S3Error(409, "ConditionalRequestConflict", "The conditional request cannot succeed due to a "
                                                             "conflicting operation against this resource.")
        listed = (p.get("MultipartUpload") or {}).get("Parts") or []
        if not listed:
            raise S3Error(400, "MalformedXML", "The XML you provided was not well-formed or did not validate against "
                                               "our published schema")
        if any(x.get("PartNumber") is None or x.get("ETag") is None for x in listed):
            raise S3Error(400, "MalformedXML", "The XML you provided was not well-formed or did not validate against "
                                               "our published schema")
        numbers = [x["PartNumber"] for x in listed]
        if numbers != sorted(set(numbers)):
            raise S3Error(400, "InvalidPartOrder", "The list of parts was not in ascending order. Parts must be ordered "
                                                   "by part number.")
        alg = up.attrs.get("_alg")
        if alg and up.attrs.get("_ctype") == "COMPOSITE":
            for x in listed:
                if not x.get(f"Checksum{alg}"):
                    raise S3Error(400, "InvalidRequest", f"The upload was created using a {alg.lower()} checksum. The "
                                  "complete request must include the checksum for each part. It was missing for part "
                                  f"{x['PartNumber']} in the request.")
        for k, x in enumerate(listed):        # part by part: found, then large enough unless it is the last
            part = up.parts.get(x["PartNumber"])
            sums_differ = alg and x.get(f"Checksum{alg}") and x[f"Checksum{alg}"] != up.attrs.get("_sums", {}).get(x["PartNumber"])
            if part is None or part[0].strip('"') != (x.get("ETag") or "").strip('"') or sums_differ:
                raise S3Error(400, "InvalidPart", "One or more of the specified parts could not be found.  The part may "
                              "not have been uploaded, or the specified entity tag may not match the part's entity tag.")
            if k < len(listed) - 1 and len(part[1]) < MIN_PART:
                raise S3Error(400, "EntityTooSmall", "Your proposed upload is smaller than the minimum allowed size")
        data = b"".join(up.parts[n][1] for n in numbers)
        digests = b"".join(bytes.fromhex(up.parts[n][0].strip('"')) for n in numbers)
        etag = '"%s-%d"' % (hashlib.md5(digests, usedforsecurity=False).hexdigest(), len(numbers))
        alg = up.attrs.get("_alg") or "CRC64NVME"
        if p.get("MpuObjectSize") not in (None, len(data)):
            raise S3Error(400, "InvalidRequest", "The provided 'x-amz-mp-object-size' header does not match what was computed")
        composite = up.attrs.get("_ctype") == "COMPOSITE"
        given = {a: p[f"Checksum{a}"] for a in ("CRC32", "CRC32C", "CRC64NVME", "SHA1", "SHA256") if p.get(f"Checksum{a}")}
        for a, value in given.items():                       # the checksum of the whole object, checked before it exists
            whole = checksum(a, b"".join(base64.b64decode(up.attrs["_sums"][n]) for n in numbers) if composite else data) \
                if a == alg or not composite else None
            if value.split("-")[0] != whole:
                raise S3Error(400, "BadDigest", f"The {a} you specified did not match the calculated checksum.")
        v = self._store_upload(b, self._make(b, up.key, data, up.attrs, request, etag=etag, algorithm=alg), up)
        self._happened(b, "ObjectCreated:CompleteMultipartUpload", v.key, v)
        v.part_sizes = [len(up.parts[n][1]) for n in numbers]
        v.__dict__["_grants"], v.__dict__["_sse"] = up.attrs.get("_grants"), up.attrs.get("_sse")
        if up.attrs.get("_ctype") == "COMPOSITE":         # the checksum of the part checksums, and the part count
            sums = [up.attrs["_sums"][n] for n in numbers]
            v.checksum_type, v.part_sums = "COMPOSITE", sums
            v.checksum_value = checksum(alg, b"".join(base64.b64decode(s) for s in sums)) + f"-{len(numbers)}"
        del b.uploads[up.upload_id]
        b.finished_uploads.add(up.upload_id)
        out = {"ServerSideEncryption": "AES256", "Location": f"https://{b.name}.s3.{b.region}.amazonaws.com/"
               + urllib.parse.quote(up.key, safe=""), "Bucket": b.name, "Key": up.key, "ETag": etag,
               **(up.attrs.get("_sse") or {})}
        out.pop("VersionId", None)
        if up.attrs.get("_version_id"):     # named by the versioning state when the upload began (recordings)
            out["VersionId"] = up.attrs["_version_id"]
        b.completed[up.upload_id] = dict(out)
        out.update({f"Checksum{alg}": v.checksum_value, "ChecksumType": v.checksum_type})
        return 200, out

    def op_AbortMultipartUpload(self, p, request):
        b = self._bucket(p)
        if p["UploadId"] in b.uploads and b.uploads[p["UploadId"]].key != p["Key"]:
            raise _no_such_upload()
        if p["UploadId"] in b.uploads:
            gone = b.uploads.pop(p["UploadId"])
            b.finished_uploads.add(p["UploadId"])
            if gone.attrs.get("_version_id"):
                return 204, {"VersionId": gone.attrs["_version_id"]}
        elif p["UploadId"] not in b.finished_uploads:
            raise _no_such_upload()
        return 204, {}                    # real S3 answers 204 again for an upload that was already aborted

    def op_ListMultipartUploads(self, p, request):
        b = self._bucket(p)
        prefix, delimiter = p.get("Prefix") or "", p.get("Delimiter") or ""
        limit = min(_int_arg(p, "MaxUploads", "max-uploads", 1000), 1000)
        key_marker = p.get("KeyMarker") or ""
        id_marker = (p.get("UploadIdMarker") or "") if key_marker else ""      # ignored without a key marker
        ups = sorted((u for u in b.uploads.values() if u.key.startswith(prefix)),
                     key=lambda u: (u.key.encode(), u.initiated, u.upload_id))
        if key_marker:
            if id_marker and any(u.upload_id == id_marker for u in ups):
                at = next(n for n, u in enumerate(ups) if u.upload_id == id_marker)
                ups = ups[at + 1:]
            else:
                ups = [u for u in ups if u.key.encode() > key_marker.encode()]
        entries = []                      # prefixes and uploads in key order; MaxUploads counts both
        for u in ups:
            cut = u.key.find(delimiter, len(prefix)) if delimiter else -1
            if cut >= 0:
                g = u.key[:cut + len(delimiter)]
                if key_marker and g.encode() <= key_marker.encode():
                    continue
                if not any(e == g for e in entries):
                    entries.append(g)
            else:
                entries.append(u)
        truncated = len(entries) > limit > 0
        entries = entries[:limit]
        groups = [e for e in entries if isinstance(e, str)]
        plain = [e for e in entries if not isinstance(e, str)]
        enc = _url if p.get("EncodingType") == "url" else (lambda s: s)
        out = {"Bucket": b.name, "KeyMarker": enc(key_marker), "UploadIdMarker": id_marker,
               "NextKeyMarker": enc(plain[-1].key) if plain else ""}
        if p.get("Prefix"):
            out["Prefix"] = prefix
        if delimiter:
            out["Delimiter"] = delimiter
        out.update(NextUploadIdMarker=plain[-1].upload_id if plain else "", MaxUploads=limit, IsTruncated=truncated)
        if plain:
            out["Uploads"] = [{"UploadId": u.upload_id, "Key": enc(u.key), "Initiated": u.initiated,
                               "StorageClass": u.attrs.get("StorageClass") or "STANDARD", "Owner": {"ID": OWNER},
                               "Initiator": {"ID": OWNER},
                               **({"ChecksumAlgorithm": u.attrs["_alg"], "ChecksumType": u.attrs["_ctype"]}
                                  if u.attrs.get("_alg") else {}),
                               **({"VersionId": u.attrs["_version_id"]} if u.attrs.get("_version_id") else {})}
                              for u in plain]
        if groups:
            out["CommonPrefixes"] = [{"Prefix": enc(g)} for g in groups]
        if p.get("EncodingType"):
            out["EncodingType"] = p["EncodingType"]
        return 200, out
