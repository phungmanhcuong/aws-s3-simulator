"""Presigned URLs: answer an HTTP request for a URL made by `generate_presigned_url`, as real S3 does (recorded
2026-12-07: GET, PUT, HEAD, DELETE, a missing key, an expired URL, a response-content-type override).

The signature is not checked (the simulator has no secret to check it with); the expiry is, on the simulator's clock.
"""
from __future__ import annotations

import datetime
import urllib.parse
from typing import NamedTuple, Optional
from xml.sax.saxutils import escape


class HttpResponse(NamedTuple):
    status: int
    headers: dict
    body: bytes


RESPONSE_PARAMS = {"response-content-type": "ResponseContentType", "response-content-disposition": "ResponseContentDisposition",
                   "response-content-encoding": "ResponseContentEncoding", "response-content-language": "ResponseContentLanguage",
                   "response-cache-control": "ResponseCacheControl", "response-expires": "ResponseExpires",
                   "versionId": "VersionId"}
OPERATIONS = {"GET": "GetObject", "PUT": "PutObject", "HEAD": "HeadObject", "DELETE": "DeleteObject"}
HEADER_PARAMS = {"if-match": "IfMatch", "if-none-match": "IfNoneMatch", "if-modified-since": "IfModifiedSince",
                 "if-unmodified-since": "IfUnmodifiedSince", "range": "Range",
                 "x-amz-expected-bucket-owner": "ExpectedBucketOwner", "x-amz-server-side-encryption": "ServerSideEncryption",
                 "x-amz-server-side-encryption-aws-kms-key-id": "SSEKMSKeyId", "x-amz-storage-class": "StorageClass",
                 "x-amz-tagging": "Tagging", "cache-control": "CacheControl", "content-disposition": "ContentDisposition"}


def _virtual_bucket(host: str):
    """The bucket of a virtual-hosted S3 host (<bucket>.s3[.-<region>...].amazonaws.com), or None. The bucket ends
    at the first ".s3" that the endpoint's labels follow; written without a regular expression whose repeated
    "[.-][a-z0-9-]+" group could match a run of hyphens in exponentially many ways."""
    import re
    suffix = ".amazonaws.com"
    if not host.endswith(suffix):
        return None
    head = host[:-len(suffix)]
    start = 1                                              # the bucket part is at least one character
    while (i := head.find(".s3", start)) != -1:
        rest = head[i + 3:]
        if rest == "" or (rest[0] in ".-" and all(re.fullmatch(r"[a-z0-9-]+", part) for part in rest[1:].split("."))):
            return head[:i]
        start = i + 1
    return None


def parse(url: str) -> tuple:
    """(bucket, key, query) from a virtual-hosted or path-style S3 URL (a bucket name may hold ".s3.")."""
    import re
    u = urllib.parse.urlsplit(url)
    query = dict(urllib.parse.parse_qsl(u.query, keep_blank_values=True))
    host, path = u.hostname or "", urllib.parse.unquote(u.path)
    if not re.fullmatch(r"s3(?:[.-][a-z0-9-]+)?(?:\.dualstack\.[a-z0-9-]+)?\.amazonaws\.com", host):
        bucket = _virtual_bucket(host)
        if bucket:                                         # virtual-hosted: the bucket is the host's first part(s)
            return bucket, path.lstrip("/"), query
    bucket, _, key = path.lstrip("/").partition("/")
    return bucket, key, query


def expired(query: dict, now: datetime.datetime) -> bool:
    if "X-Amz-Date" in query:
        signed = datetime.datetime.strptime(query["X-Amz-Date"], "%Y%m%dT%H%M%SZ").replace(tzinfo=datetime.timezone.utc)
        return now > signed + datetime.timedelta(seconds=int(query.get("X-Amz-Expires", "3600")))
    if "Expires" in query:                                     # SigV2
        return now.timestamp() > int(query["Expires"])
    return False


def error(status: int, code: str, message: str, head: bool) -> HttpResponse:
    if head:                                                   # a HEAD answer has no body
        return HttpResponse(status, {}, b"")
    xml = (f'<?xml version="1.0" encoding="UTF-8"?>\n<Error><Code>{escape(code)}</Code><Message>{escape(message)}'
           "</Message></Error>").encode()
    return HttpResponse(status, {"Content-Type": "application/xml"}, xml)    # sent chunked: no Content-Length


def answer(sim, method: str, url: str, body: Optional[bytes] = None, headers: Optional[dict] = None) -> HttpResponse:
    with sim._lock:
        try:
            return _answer(sim, method, url, body, headers)
        except (ValueError, KeyError):                   # a malformed presigned query
            return error(400, "AuthorizationQueryParametersError", "Query-string authentication version 4 requires the "
                         "X-Amz-Algorithm, X-Amz-Credential, X-Amz-Signature, X-Amz-Date, X-Amz-SignedHeaders, and "
                         "X-Amz-Expires parameters.", (method or "").upper() == "HEAD")


def _answer(sim, method: str, url: str, body: Optional[bytes] = None, headers: Optional[dict] = None) -> HttpResponse:
    from .engine import S3Error
    method, headers = method.upper(), {k.lower(): v for k, v in (headers or {}).items()}
    head = method == "HEAD"
    bucket, key, query = parse(url)
    if "X-Amz-Signature" not in query and "Signature" not in query:       # not presigned: anonymous (recorded)
        return error(403, "AccessDenied", "Access Denied", head)
    if "X-Amz-Expires" in query:                           # checked before the expiry (recorded)
        seconds = int(query["X-Amz-Expires"])
        if seconds < 0:
            return error(400, "AuthorizationQueryParametersError", "X-Amz-Expires must be non-negative", head)
        if seconds > 604800:
            return error(400, "AuthorizationQueryParametersError", "X-Amz-Expires must be less than a week (in seconds); "
                         "that is, the given X-Amz-Expires must be less than 604800 seconds", head)
    if expired(query, sim.engine.clock()):
        return error(403, "AccessDenied", "Request has expired", head)
    signed = [h for h in query.get("X-Amz-SignedHeaders", "host").split(";") if h != "host"]
    if any(h not in headers for h in signed) or not signature_matches(sim, method, url, headers, query):
        # another method, a missing or changed signed header (recorded): S3 recomputes the signature
        return error(403, "SignatureDoesNotMatch", "The request signature we calculated does not match the signature "
                                                   "you provided. Check your key and signing method.", head)
    op = OPERATIONS.get(method)
    if op is None or not key:
        from .engine import NotSimulated
        raise NotSimulated(f"presigned {method} {'without a key' if not key else ''} is not simulated")
    params = {"Bucket": bucket, "Key": key, **{p: query[q] for q, p in RESPONSE_PARAMS.items() if q in query}}
    for h, name in HEADER_PARAMS.items():                     # conditions, ranges, owner, encryption sent as headers
        if headers.get(h) is not None and (op in ("GetObject", "HeadObject") or name not in ("Range",)):
            params[name] = headers[h]
    if op == "PutObject":
        params["Body"] = body or b""
        if headers.get("content-type"):
            params["ContentType"] = headers["content-type"]
        params["Metadata"] = {k[len("x-amz-meta-"):]: v for k, v in headers.items() if k.startswith("x-amz-meta-")}
    sim.calls.append((op, dict(params)))
    failure = next((f for f in sim._failures if f[0] in ("*", op)), None)
    if failure is not None:                                  # fail_next applies to presigned requests too
        sim._failures.remove(failure)
        return error(failure[1].status, failure[1].code, failure[1].message, head)
    try:
        # a body sent without a checksum header gets S3's default CRC64NVME (recorded)
        scope = query.get("X-Amz-Credential", "").split("/")
        region = scope[2] if len(scope) > 2 else "us-east-1"
        status, parsed = sim.engine.call(op, params, {"region": region, "checksum_algorithm": "CRC64NVME"})
    except S3Error as e:
        if e.status == 304:                                   # not modified: no body, the ETag (recorded)
            b = sim.engine.buckets[bucket]
            cur = next((v for v in b.keys.get(key, []) if v.version_id == params["VersionId"]), None) \
                if params.get("VersionId") else sim.engine._current(b, key)
            return HttpResponse(304, {"ETag": cur.etag} if cur is not None else {}, b"")
        return error(e.status, e.code, e.message, head)
    out = {}
    if status == 206 or (op == "GetObject" and params.get("Range") and "ContentRange" in parsed):
        status = 206
    if parsed.get("ETag"):
        out["ETag"] = parsed["ETag"]
    for key, header in (("ContentRange", "Content-Range"), ("VersionId", "x-amz-version-id"),
                        ("CacheControl", "Cache-Control"), ("ContentDisposition", "Content-Disposition"),
                        ("ContentEncoding", "Content-Encoding"), ("ContentLanguage", "Content-Language"),
                        ("ServerSideEncryption", "x-amz-server-side-encryption")):
        if parsed.get(key) is not None:
            out[header] = str(parsed[key])
    if parsed.get("LastModified") is not None:
        import email.utils
        out["Last-Modified"] = email.utils.format_datetime(parsed["LastModified"], usegmt=True)
    for k, v in (parsed.get("Metadata") or {}).items():
        out[f"x-amz-meta-{k}"] = v
    if op in ("GetObject", "HeadObject"):
        out["Content-Type"] = parsed.get("ContentType") or "binary/octet-stream"
        out["Content-Length"] = str(parsed.get("ContentLength", 0))
        data = parsed.get("Body", b"") if op == "GetObject" else b""
        return HttpResponse(status, out, bytes(data) if not hasattr(data, "read") else data.read())
    if op == "PutObject":
        out["Content-Length"] = "0"
    return HttpResponse(status, out, b"")


def requests_adapter(sim):
    """A requests.adapters.BaseAdapter answering from the simulator (requests is imported only here)."""
    import requests
    from requests.adapters import BaseAdapter

    class SimulatorAdapter(BaseAdapter):
        def send(self, request, **kwargs):
            body = request.body.encode() if isinstance(request.body, str) else request.body
            r = answer(sim, request.method, request.url, body, dict(request.headers))
            resp = requests.Response()
            resp.status_code, resp._content, resp.url, resp.request = r.status, r.body, request.url, request
            resp.headers.update(r.headers)
            return resp

        def close(self):
            pass

    return SimulatorAdapter()


def _secrets(sim) -> dict:
    """Access key id -> secret, from the clients the simulator has answered and the default credential chain."""
    found = {}
    for ref in getattr(sim, "_clients", []):
        client = ref()
        creds = getattr(getattr(client, "_request_signer", None), "_credentials", None) if client is not None else None
        if creds is not None:
            frozen = creds.get_frozen_credentials()
            found[frozen.access_key] = frozen
    try:
        import botocore.session
        creds = botocore.session.get_session().get_credentials()
        if creds is not None:
            frozen = creds.get_frozen_credentials()
            found.setdefault(frozen.access_key, frozen)
    except Exception:  # noqa: BLE001  (no credentials anywhere: nothing to check with)
        pass
    return found


def signature_matches(sim, method: str, url: str, headers: dict, query: dict) -> bool:
    """Recompute a SigV4 query signature with the secret of the access key in the URL. When the simulator has not
    seen that key it cannot check, and accepts (SigV2 URLs are not checked either)."""
    if "X-Amz-Signature" not in query:
        return True
    access_key, _, scope = query.get("X-Amz-Credential", "").partition("/")
    creds = _secrets(sim).get(access_key)
    if creds is None:
        return True
    from botocore.auth import S3SigV4QueryAuth
    from botocore.awsrequest import AWSRequest
    region = scope.split("/")[1] if scope.count("/") >= 3 else "us-east-1"
    u = urllib.parse.urlsplit(url)
    keep = [(k, v) for k, v in urllib.parse.parse_qsl(u.query, keep_blank_values=True) if not k.startswith("X-Amz-")]
    bare = urllib.parse.urlunsplit((u.scheme, u.netloc, u.path,
                                    urllib.parse.urlencode(keep, quote_via=urllib.parse.quote), ""))
    signed = query.get("X-Amz-SignedHeaders", "host").split(";")
    request = AWSRequest(method=method.upper(), url=bare,
                         headers={h: headers[h] for h in signed if h != "host" and h in headers})
    request.context["timestamp"] = query["X-Amz-Date"]
    auth = S3SigV4QueryAuth(creds, "s3", region, expires=int(query.get("X-Amz-Expires", "3600")))
    auth._modify_request_before_signing(request)
    return auth.signature(auth.string_to_sign(request, auth.canonical_request(request)), request) == query["X-Amz-Signature"]
