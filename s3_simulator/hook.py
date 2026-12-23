"""Answer boto3 S3 calls from the in-memory engine.

botocore emits `before-call` after it has validated and serialized a request; a handler that returns
(http response, parsed response) is used instead of sending the request. Everything else in botocore still runs:
parameter validation, the handlers that add and decode `EncodingType=url`, the S3 resource layer, modeled exceptions.
"""
from __future__ import annotations

import io
import threading
import uuid
import weakref

import botocore.awsrequest
import botocore.client
import botocore.response

from .engine import Engine, S3Error

_ID = "aws-s3-simulator"


class Simulator:
    """In-memory S3 for every boto3 / botocore S3 client in the process.

        with Simulator() as s3sim:
            boto3.client("s3").create_bucket(Bucket="demo")

    sqs, sns, lambda_: who gets the event notifications of the buckets: a started simulator of that service, a boto3
    client, or for lambda_ a dict {function name: callable(event, context)}. Without them the notifications are only kept.
    """

    def __init__(self, clock=None, sqs=None, sns=None, lambda_=None):
        self.engine = Engine(clock=clock)
        self.engine.targets = {"sqs": sqs, "sns": sns, "lambda": lambda_}      # where event notifications go
        self.clock = self.engine.clock       # a Clock (advance(seconds)), or the function you gave
        self.calls: list = []
        self._failures: list = []          # (operation or "*", S3Error) for fail_next
        self._lock = threading.RLock()     # one call at a time
        self._clients: list = []
        self._original = None

    # -- life cycle
    def start(self) -> "Simulator":
        if self._original is not None:
            return self
        original = botocore.client.BaseClient._make_api_call
        sim = self

        def make_api_call(client, operation_name, api_params):
            if client.meta.service_model.service_name == "s3":
                sim._attach(client)
            return original(client, operation_name, api_params)

        self._original = original
        botocore.client.BaseClient._make_api_call = make_api_call
        return self

    def stop(self):
        if self._original is None:
            return
        botocore.client.BaseClient._make_api_call = self._original
        self._original = None
        for ref in self._clients:
            client = ref()
            if client is not None:
                client.meta.events.unregister("before-parameter-build.s3", unique_id=_ID + "-params")
                client.meta.events.unregister("before-call.s3", unique_id=_ID + "-call")
                client.__dict__.pop("_s3_simulator", None)
        self._clients = []

    __enter__ = start

    # -- for tests
    def http(self, method: str, url: str, body: "bytes | None" = None, headers: "dict | None" = None):
        """Answer an HTTP request for a presigned URL (GET, PUT, HEAD, DELETE of an object) as real S3 would:
        `HttpResponse(status, headers, body)`. The expiry is checked on the simulator's clock, the signature is not."""
        from .presigned import answer
        return answer(self, method, url, body, headers)

    handle_http = http

    def requests_adapter(self):
        """A `requests` transport adapter that sends every request to `http()`: `session.mount("https://", adapter)`."""
        from .presigned import requests_adapter
        return requests_adapter(self)

    def fail_next(self, operation: str = "*", code: str = "SlowDown", message: str = "Please reduce your request rate.",
                  status: int = 503, times: int = 1):
        """Make the next call (of this operation, or any with "*") fail with this error, before it reaches a bucket."""
        self._failures += [(operation, S3Error(status, code, message))] * times

    def reset(self):
        """Drop every bucket, object, upload, notification and recorded call; keep the clock and the targets."""
        targets = self.engine.targets
        self.engine = Engine(clock=self.engine.clock)
        self.engine.targets = targets
        self.calls.clear()
        self._failures.clear()

    @property
    def notifications(self) -> list:
        """Every event notification the buckets sent, oldest first, also those whose service has no simulator here."""
        return self.engine.sent

    def __exit__(self, *exc):
        self.stop()

    def _attach(self, client):
        if client.__dict__.get("_s3_simulator") is self:
            return
        client.__dict__["_s3_simulator"] = self
        client.meta.events.register_last("before-parameter-build.s3", self._keep_params, unique_id=_ID + "-params")
        client.meta.events.register_first("before-call.s3", self._answer, unique_id=_ID + "-call")
        self._clients.append(weakref.ref(client))

    # -- handlers
    @staticmethod
    def _keep_params(params, context, **kwargs):
        context["s3_simulator_params"] = params

    def _answer(self, model, params, context, **kwargs):
        with self._lock:
            return self._answer_locked(model, params, context)

    def _answer_locked(self, model, params, context):
        api = dict(context.get("s3_simulator_params") or {})
        headers = {k.lower(): v for k, v in (params.get("headers") or {}).items()}
        checksum = ((params.get("context") or {}).get("checksum") or {}).get("request_algorithm") or {}
        request = {"region": context.get("client_region") or "us-east-1",
                   "checksum_mode": api.get("ChecksumMode") or headers.get("x-amz-checksum-mode"),
                   "checksum_algorithm": api.get("ChecksumAlgorithm") or (checksum.get("algorithm") or "").upper() or None}
        self.calls.append((model.name, api))
        request_id = uuid.uuid4().hex[:16].upper()
        meta = {"RequestId": request_id, "HostId": uuid.uuid4().hex, "HTTPHeaders": {}, "RetryAttempts": 0}
        try:
            failure = next((f for f in self._failures if f[0] in ("*", model.name)), None)
            if failure is not None:
                self._failures.remove(failure)
                raise failure[1]
            status, parsed = self.engine.call(model.name, api, request)
        except S3Error as e:
            status, parsed = e.status, {"Error": {"Code": e.code, "Message": e.message, **e.extra}}
        body = parsed.get("Body")
        if isinstance(body, (bytes, bytearray)):
            parsed["Body"] = botocore.response.StreamingBody(io.BytesIO(bytes(body)), len(body))
        parsed["ResponseMetadata"] = {**meta, "HTTPStatusCode": status}
        http = botocore.awsrequest.AWSResponse(params.get("url", ""), status, {"x-amz-request-id": request_id}, None)
        return http, parsed
