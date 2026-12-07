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


def parse(url: str) -> tuple:
    """(bucket, key, query) from a virtual-hosted or path-style S3 URL (a bucket name may hold ".s3.")."""
    import re
    u = urllib.parse.urlsplit(url)
    query = dict(urllib.parse.parse_qsl(u.query, keep_blank_values=True))
    host, path = u.hostname or "", urllib.parse.unquote(u.path)
    m = re.fullmatch(r"(.+)\.s3(?:[.-][a-z0-9-]+)*\.amazonaws\.com", host)
    if m and not re.fullmatch(r"s3(?:[.-][a-z0-9-]+)*", m.group(1)):
        return m.group(1), path.lstrip("/"), query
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
    from .engine import S3Error
    method, headers = method.upper(), {k.lower(): v for k, v in (headers or {}).items()}
    head = method == "HEAD"
    bucket, key, query = parse(url)
    if "X-Amz-Signature" not in query and "Signature" not in query:       # not presigned: anonymous (recorded)
        return error(403, "AccessDenied", "Access Denied", head)
    if expired(query, sim.engine.clock()):
        return error(403, "AccessDenied", "Request has expired", head)
    signed = [h for h in query.get("X-Amz-SignedHeaders", "host").split(";") if h != "host"]
    if any(h not in headers for h in signed):            # a header the URL was signed with is missing (recorded)
        return error(403, "SignatureDoesNotMatch", "The request signature we calculated does not match the signature "
                                                   "you provided. Check your key and signing method.", head)
    op = OPERATIONS.get(method)
    if op is None or not key:
        from .engine import NotSimulated
        raise NotSimulated(f"presigned {method} {'without a key' if not key else ''} is not simulated")
    params = {"Bucket": bucket, "Key": key, **{p: query[q] for q, p in RESPONSE_PARAMS.items() if q in query}}
    if op == "PutObject":
        params["Body"] = body or b""
        if headers.get("content-type"):
            params["ContentType"] = headers["content-type"]
        params["Metadata"] = {k[len("x-amz-meta-"):]: v for k, v in headers.items() if k.startswith("x-amz-meta-")}
    sim.calls.append((op, dict(params)))
    try:
        # a body sent without a checksum header gets S3's default CRC64NVME (recorded)
        status, parsed = sim.engine.call(op, params, {"region": "us-east-1", "checksum_algorithm": "CRC64NVME"})
    except S3Error as e:
        return error(e.status, e.code, e.message, head)
    out = {}
    if parsed.get("ETag"):
        out["ETag"] = parsed["ETag"]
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
