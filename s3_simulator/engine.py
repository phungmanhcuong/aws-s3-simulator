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
import zlib
from dataclasses import dataclass, field
from typing import Optional

STORAGE_CLASSES = {"STANDARD", "REDUCED_REDUNDANCY", "STANDARD_IA", "ONEZONE_IA", "INTELLIGENT_TIERING", "GLACIER",
                   "DEEP_ARCHIVE", "GLACIER_IR", "EXPRESS_ONEZONE"}
MIN_PART = 5 * 1024 * 1024
OWNER = "75aa57f09aa0c8caeab4f8c24e99d10f8e7faeebf76c078efc7c6caea54ba06a"


class S3Error(Exception):
    def __init__(self, status: int, code: str, message: str, **extra):
        super().__init__(f"{code}: {message}")
        self.status, self.code, self.message, self.extra = status, code, message, extra


class NotSimulated(NotImplementedError):
    """The operation or option is outside what this simulator covers (see docs/limits.md)."""


def _no_such_bucket():
    return S3Error(404, "NoSuchBucket", "The specified bucket does not exist")


def _no_such_key():
    return S3Error(404, "NoSuchKey", "The specified key does not exist.")


def _no_such_upload():
    return S3Error(404, "NoSuchUpload", "The specified upload does not exist. The upload ID may be invalid, or the "
                                         "upload may have been aborted or completed.")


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


def checksum(algorithm: str, data: bytes) -> str:
    if algorithm == "CRC32":
        raw = zlib.crc32(data).to_bytes(4, "big")
    elif algorithm == "CRC64NVME":
        raw = crc64nvme(data).to_bytes(8, "big")
    elif algorithm == "SHA1":
        raw = hashlib.sha1(data).digest()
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
    tags: Optional[list] = None
    keys: dict = field(default_factory=dict)          # key -> [Version, ...] oldest first
    uploads: dict = field(default_factory=dict)
    finished_uploads: set = field(default_factory=set)


HEADER_PARAMS = ("CacheControl", "ContentDisposition", "ContentEncoding", "ContentLanguage", "WebsiteRedirectLocation",
                 "Expires")


class Engine:
    def __init__(self, clock=None):
        self.buckets: dict = {}
        self.clock = clock or (lambda: datetime.datetime.now(datetime.timezone.utc))

    # -- helpers
    def call(self, operation: str, params: dict, request: dict) -> tuple:
        method = getattr(self, "op_" + operation, None)
        if method is None:
            raise NotSimulated(f"s3.{operation} is not simulated")
        return method(params, request)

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

    def _find(self, b: Bucket, key: str, version_id: Optional[str]) -> Version:
        """The version a GET/HEAD/copy source addresses, or the S3 error for it."""
        versions = b.keys.get(key) or []
        if version_id is None:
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
        """Add a version as the bucket's versioning state says: a new id when enabled, else replace the null one."""
        versions = b.keys.setdefault(v.key, [])
        if b.versioning == "Enabled":
            v.version_id = self._new_id()
        else:
            v.version_id = "null"
            versions[:] = [x for x in versions if x.version_id != "null"]
        versions.append(v)
        return v

    def _make(self, b: Bucket, key: str, data: bytes, params: dict, request: dict, etag: Optional[str] = None,
              algorithm: Optional[str] = None) -> Version:
        sc = params.get("StorageClass") or "STANDARD"
        if sc not in STORAGE_CLASSES:
            raise S3Error(400, "InvalidStorageClass", "The storage class you specified is not valid",
                          StorageClassRequested=sc)
        algorithm = algorithm or request.get("checksum_algorithm") or "CRC32"
        tags = params.get("Tagging")
        if isinstance(tags, str):
            tags = [{"Key": k, "Value": v} for k, v in urllib.parse.parse_qsl(tags, keep_blank_values=True)]
        return Version(key=key, version_id="null", last_modified=self.clock(), data=data,
                       etag=etag or '"%s"' % hashlib.md5(data).hexdigest(),
                       content_type=params.get("ContentType") or "binary/octet-stream",
                       metadata={k.lower(): v for k, v in (params.get("Metadata") or {}).items()},
                       headers={k: params[k] for k in HEADER_PARAMS if params.get(k) is not None},
                       storage_class=sc, tags=list(tags or []), checksum_algorithm=algorithm,
                       checksum_value=checksum(algorithm, data))

    # -- buckets
    def op_CreateBucket(self, p, request):
        name = p["Bucket"]
        if name in self.buckets:
            raise S3Error(409, "BucketAlreadyOwnedByYou", "Your previous request to create the named bucket succeeded "
                                                          "and you already own it.", BucketName=name)
        region = (p.get("CreateBucketConfiguration") or {}).get("LocationConstraint") or "us-east-1"
        self.buckets[name] = Bucket(name, region)
        return 200, {"Location": f"http://{name}.s3.amazonaws.com/", "BucketArn": f"arn:aws:s3:::{name}"}

    def op_DeleteBucket(self, p, request):
        b = self._bucket(p)
        if any(b.keys.values()):
            raise S3Error(409, "BucketNotEmpty", "The bucket you tried to delete is not empty", BucketName=b.name)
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
        status = (p.get("VersioningConfiguration") or {}).get("Status")
        if status not in ("Enabled", "Suspended"):
            raise S3Error(400, "MalformedXML", "The XML you provided was not well-formed or did not validate against "
                                               "our published schema")
        b.versioning = status
        return 200, {}

    def op_GetBucketVersioning(self, p, request):
        b = self._bucket(p)
        return 200, ({"Status": b.versioning} if b.versioning else {})

    def op_PutBucketTagging(self, p, request):
        self._bucket(p).tags = list((p.get("Tagging") or {}).get("TagSet") or [])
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
        cur = self._current(b, p["Key"])
        exists = cur is not None and not cur.delete_marker
        if p.get("IfNoneMatch") == "*" and exists:
            raise S3Error(412, "PreconditionFailed", "At least one of the pre-conditions you specified did not hold",
                          Condition="If-None-Match")
        if p.get("IfMatch") and (not exists or cur.etag.strip('"') != p["IfMatch"].strip('"')):
            if not exists:
                raise _no_such_key()
            raise S3Error(412, "PreconditionFailed", "At least one of the pre-conditions you specified did not hold",
                          Condition="If-Match")
        v = self._store(b, self._make(b, p["Key"], self._body(p), p, request))
        out = {"ETag": v.etag, f"Checksum{v.checksum_algorithm}": v.checksum_value, "ChecksumType": "FULL_OBJECT",
               "ServerSideEncryption": "AES256"}
        if v.version_id != "null":
            out["VersionId"] = v.version_id
        return 200, out

    def _object_fields(self, v: Version, request: dict, full: bool, head: bool) -> dict:
        out = {"AcceptRanges": "bytes", "LastModified": v.last_modified, "ContentLength": len(v.data), "ETag": v.etag}
        if request.get("checksum_mode") == "ENABLED" and full:
            out[f"Checksum{v.checksum_algorithm}"] = v.checksum_value
            out["ChecksumType"] = "FULL_OBJECT"
        if v.version_id != "null":
            out["VersionId"] = v.version_id
        out.update(v.headers)
        out["ContentType"] = v.content_type
        out["ServerSideEncryption"] = "AES256"
        out["Metadata"] = dict(v.metadata)
        if v.storage_class != "STANDARD":
            out["StorageClass"] = v.storage_class
        if v.tags:
            out["TagCount"] = len(v.tags)
        return out

    def _read(self, p, request, head: bool):
        b = self.buckets.get(p["Bucket"])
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
        if p.get("IfMatch") and p["IfMatch"].strip('"') != etag:
            if head:
                raise S3Error(412, "412", "Precondition Failed")
            raise S3Error(412, "PreconditionFailed", "At least one of the pre-conditions you specified did not hold",
                          Condition="If-Match")
        if p.get("IfNoneMatch") and p["IfNoneMatch"].strip('"') in (etag, "*"):
            raise S3Error(304, "304", "Not Modified")
        if p.get("PartNumber"):
            raise NotSimulated("GetObject/HeadObject with PartNumber")
        data, status, extra = v.data, 200, {}
        rng = p.get("Range")
        m = re.fullmatch(r"bytes=(\d*)-(\d*)", rng or "")
        if rng and m and (m.group(1) or m.group(2)):
            size = len(v.data)
            if m.group(1):
                start, end = int(m.group(1)), min(int(m.group(2)) if m.group(2) else size - 1, size - 1)
            else:
                start, end = max(size - int(m.group(2)), 0), size - 1
                if int(m.group(2)) == 0:
                    start = size
            if start >= size or start > end:
                if head:
                    raise S3Error(416, "416", "Requested Range Not Satisfiable")
                raise S3Error(416, "InvalidRange", "The requested range is not satisfiable", RangeRequested=rng,
                              ActualObjectSize=str(size))
            data, status = v.data[start:end + 1], 206
            extra["ContentRange"] = f"bytes {start}-{end}/{size}"
        out = self._object_fields(v, request, full=status == 200, head=head)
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
        versions = b.keys.get(key) or []
        if version_id is not None:
            for v in versions:
                if v.version_id == version_id:
                    versions.remove(v)
                    if not versions:
                        b.keys.pop(key, None)
                    return {"DeleteMarker": True, "VersionId": version_id} if v.delete_marker else \
                        {"VersionId": version_id}
            return {"VersionId": version_id}
        if b.versioning is None:
            b.keys.pop(key, None)
            return {}
        marker = Version(key=key, version_id="null", last_modified=self.clock(), delete_marker=True)
        self._store(b, marker)
        return {"DeleteMarker": True, "VersionId": marker.version_id}

    def op_DeleteObject(self, p, request):
        return 204, self._delete(self._bucket(p), p["Key"], p.get("VersionId"))

    def op_DeleteObjects(self, p, request):
        b = self._bucket(p)
        spec = p.get("Delete") or {}
        deleted = []
        for o in spec.get("Objects") or []:
            r = self._delete(b, o["Key"], o.get("VersionId"))
            entry = {"Key": o["Key"]}
            if o.get("VersionId"):
                entry["VersionId"] = o["VersionId"]
                if r.get("DeleteMarker"):
                    entry.update(DeleteMarker=True, DeleteMarkerVersionId=o["VersionId"])
            elif r.get("DeleteMarker"):
                entry.update(DeleteMarker=True, DeleteMarkerVersionId=r["VersionId"])
            deleted.append(entry)
        return 200, ({} if spec.get("Quiet") else {"Deleted": deleted})

    def op_CopyObject(self, p, request):
        dst = self._bucket(p)
        src = p["CopySource"]
        if isinstance(src, str):
            path, _, query = src.partition("?")
            sb, _, sk = urllib.parse.unquote(path.lstrip("/")).partition("/")
            src = {"Bucket": sb, "Key": sk}
            if query.startswith("versionId="):
                src["VersionId"] = query[len("versionId="):]
        sbucket = self.buckets.get(src["Bucket"])
        if sbucket is None:
            raise _no_such_bucket()
        s = self._find(sbucket, src["Key"], src.get("VersionId"))
        replace = p.get("MetadataDirective") == "REPLACE"
        changed = replace or p.get("StorageClass") or p.get("WebsiteRedirectLocation") or p.get("ServerSideEncryption") \
            or p.get("TaggingDirective") == "REPLACE"
        if sbucket is dst and src["Key"] == p["Key"] and not src.get("VersionId") and not changed:
            raise S3Error(400, "InvalidRequest", "This copy request is illegal because it is trying to copy an object to "
                          "itself without changing the object's metadata, storage class, website redirect location or "
                          "encryption attributes.")
        attrs = dict(p) if replace else {"ContentType": s.content_type, "Metadata": s.metadata, **s.headers}
        attrs["StorageClass"] = p.get("StorageClass") or "STANDARD"
        attrs["Tagging"] = p.get("Tagging") if p.get("TaggingDirective") == "REPLACE" else s.tags
        v = self._store(dst, self._make(dst, p["Key"], s.data, attrs, request, etag=s.etag,
                                        algorithm=p.get("ChecksumAlgorithm") or s.checksum_algorithm))
        out = {"ServerSideEncryption": "AES256",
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
        v = self._find(b, p["Key"], p.get("VersionId"))
        v.tags = list((p.get("Tagging") or {}).get("TagSet") or [])
        return 200, ({"VersionId": v.version_id} if v.version_id != "null" else {})

    def op_GetObjectTagging(self, p, request):
        v = self._find(self._bucket(p), p["Key"], p.get("VersionId"))
        out = {"TagSet": [dict(t) for t in v.tags]}
        if v.version_id != "null":
            out["VersionId"] = v.version_id
        return 200, out

    def op_DeleteObjectTagging(self, p, request):
        v = self._find(self._bucket(p), p["Key"], p.get("VersionId"))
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
             "ChecksumAlgorithm": [v.checksum_algorithm], "ChecksumType": "FULL_OBJECT", "Size": len(v.data),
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
        enc = (lambda s: urllib.parse.quote_plus(s, safe="/")) if p.get("EncodingType") == "url" else (lambda s: s)
        prefix, delimiter = p.get("Prefix") or "", p.get("Delimiter") or ""
        after = p.get("StartAfter") or ""
        token = p.get("ContinuationToken")
        if token is not None:
            try:
                raw = base64.b64decode(token.encode(), validate=True)
                if not raw.startswith(b"s3sim:"):
                    raise ValueError
                after = raw[6:].decode()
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
            out["NextContinuationToken"] = base64.b64encode(b"s3sim:" + last.encode()).decode()
        if p.get("StartAfter"):
            out["StartAfter"] = enc(p["StartAfter"])
        return 200, out

    def op_ListObjects(self, p, request):
        b = self._bucket(p)
        limit = self._max_keys(p)
        enc = (lambda s: urllib.parse.quote_plus(s, safe="/")) if p.get("EncodingType") == "url" else (lambda s: s)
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
        b = self._bucket(p)
        limit = self._max_keys(p)
        if p.get("Delimiter") or p.get("KeyMarker") or p.get("VersionIdMarker"):
            raise NotSimulated("ListObjectVersions with Delimiter or markers")
        enc = (lambda s: urllib.parse.quote_plus(s, safe="/")) if p.get("EncodingType") == "url" else (lambda s: s)
        prefix = p.get("Prefix") or ""
        rows = []
        for key in sorted(b.keys, key=lambda k: k.encode()):
            if key.startswith(prefix):
                versions = b.keys[key]
                rows += [(v, v is versions[-1]) for v in reversed(versions)]
        truncated = len(rows) > limit
        rows = rows[:limit]
        out = {"IsTruncated": truncated, "KeyMarker": "", "VersionIdMarker": ""}
        if truncated and rows:
            out["NextKeyMarker"], out["NextVersionIdMarker"] = enc(rows[-1][0].key), rows[-1][0].version_id
        versions = [{"ETag": v.etag, "ChecksumAlgorithm": [v.checksum_algorithm], "ChecksumType": "FULL_OBJECT",
                     "Size": len(v.data), "StorageClass": v.storage_class, "Key": enc(v.key),
                     "VersionId": v.version_id, "IsLatest": latest, "LastModified": v.last_modified,
                     "Owner": {"ID": OWNER}} for v, latest in rows if not v.delete_marker]
        markers = [{"Owner": {"ID": OWNER}, "Key": enc(v.key), "VersionId": v.version_id, "IsLatest": latest,
                    "LastModified": v.last_modified} for v, latest in rows if v.delete_marker]
        if versions:
            out["Versions"] = versions
        if markers:
            out["DeleteMarkers"] = markers
        out["Name"], out["Prefix"], out["MaxKeys"] = b.name, enc(prefix), p.get("MaxKeys", 1000)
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
        up = Upload(secrets.token_urlsafe(96)[:128], p["Key"], self.clock(), dict(p))
        b.uploads[up.upload_id] = up
        return 200, {"ServerSideEncryption": "AES256", "Bucket": b.name, "Key": up.key, "UploadId": up.upload_id}

    def op_UploadPart(self, p, request):
        b = self._bucket(p)
        up = self._upload(b, p)
        n = p["PartNumber"]
        if not 1 <= n <= 10000:
            raise S3Error(400, "InvalidArgument", "Part number must be an integer between 1 and 10000, inclusive",
                          ArgumentName="partNumber", ArgumentValue=str(n))
        data = self._body(p)
        etag = '"%s"' % hashlib.md5(data).hexdigest()
        up.parts[n] = (etag, data, self.clock())
        algorithm = request.get("checksum_algorithm") or "CRC32"
        return 200, {"ServerSideEncryption": "AES256", "ETag": etag, f"Checksum{algorithm}": checksum(algorithm, data)}

    def op_ListParts(self, p, request):
        b = self._bucket(p)
        up = self._upload(b, p)
        numbers = sorted(up.parts)
        out = {"Bucket": b.name, "Key": up.key, "UploadId": up.upload_id, "PartNumberMarker": 0,
               "NextPartNumberMarker": numbers[-1] if numbers else 0, "MaxParts": p.get("MaxParts", 1000),
               "IsTruncated": False}
        if numbers:
            out["Parts"] = [{"PartNumber": n, "LastModified": up.parts[n][2], "ETag": up.parts[n][0],
                             "Size": len(up.parts[n][1])} for n in numbers]
        out.update(Initiator={"ID": OWNER}, Owner={"ID": OWNER},
                   StorageClass=up.attrs.get("StorageClass") or "STANDARD")
        return 200, out

    def op_CompleteMultipartUpload(self, p, request):
        b = self._bucket(p)
        up = self._upload(b, p)
        listed = (p.get("MultipartUpload") or {}).get("Parts") or []
        if not listed:
            raise S3Error(400, "MalformedXML", "The XML you provided was not well-formed or did not validate against "
                                               "our published schema")
        numbers = [x["PartNumber"] for x in listed]
        if numbers != sorted(set(numbers)):
            raise S3Error(400, "InvalidPartOrder", "The list of parts was not in ascending order. Parts must be ordered "
                                                   "by part number.")
        for x in listed:
            part = up.parts.get(x["PartNumber"])
            if part is None or part[0].strip('"') != (x.get("ETag") or "").strip('"'):
                raise S3Error(400, "InvalidPart", "One or more of the specified parts could not be found.  The part may "
                              "not have been uploaded, or the specified entity tag may not match the part's entity tag.")
        for n in numbers[:-1]:
            if len(up.parts[n][1]) < MIN_PART:
                raise S3Error(400, "EntityTooSmall", "Your proposed upload is smaller than the minimum allowed size")
        data = b"".join(up.parts[n][1] for n in numbers)
        digests = b"".join(bytes.fromhex(up.parts[n][0].strip('"')) for n in numbers)
        etag = '"%s-%d"' % (hashlib.md5(digests).hexdigest(), len(numbers))
        v = self._store(b, self._make(b, up.key, data, up.attrs, request, etag=etag, algorithm="CRC64NVME"))
        del b.uploads[up.upload_id]
        b.finished_uploads.add(up.upload_id)
        out = {"ServerSideEncryption": "AES256", "Location": f"https://{b.name}.s3.{b.region}.amazonaws.com/"
               + urllib.parse.quote(up.key), "Bucket": b.name, "Key": up.key, "ETag": etag,
               "ChecksumCRC64NVME": v.checksum_value, "ChecksumType": "FULL_OBJECT"}
        if v.version_id != "null":
            out["VersionId"] = v.version_id
        return 200, out

    def op_AbortMultipartUpload(self, p, request):
        b = self._bucket(p)
        if p["UploadId"] in b.uploads:
            del b.uploads[p["UploadId"]]
            b.finished_uploads.add(p["UploadId"])
        elif p["UploadId"] not in b.finished_uploads:
            raise _no_such_upload()
        return 204, {}                    # real S3 answers 204 again for an upload that was already aborted

    def op_ListMultipartUploads(self, p, request):
        b = self._bucket(p)
        ups = sorted(b.uploads.values(), key=lambda u: (u.key.encode(), u.initiated))
        out = {"Bucket": b.name, "KeyMarker": "", "UploadIdMarker": "",
               "NextKeyMarker": ups[-1].key if ups else "", "NextUploadIdMarker": ups[-1].upload_id if ups else "",
               "MaxUploads": p.get("MaxUploads", 1000), "IsTruncated": False}
        if ups:
            out["Uploads"] = [{"UploadId": u.upload_id, "Key": u.key, "Initiated": u.initiated,
                               "StorageClass": u.attrs.get("StorageClass") or "STANDARD", "Owner": {"ID": OWNER},
                               "Initiator": {"ID": OWNER}} for u in ups]
        return 200, out
