"""Answer boto3 S3 calls from the in-memory engine.

botocore emits `before-call` after it has validated and serialized a request; a handler that returns
(http response, parsed response) is used instead of sending the request. Everything else in botocore still runs:
parameter validation, the handlers that add and decode `EncodingType=url`, the S3 resource layer, modeled exceptions.
"""
from __future__ import annotations

import io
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
    """

    def __init__(self, clock=None):
        self.engine = Engine(clock=clock)
        self.calls: list = []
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
            status, parsed = self.engine.call(model.name, api, request)
        except S3Error as e:
            status, parsed = e.status, {"Error": {"Code": e.code, "Message": e.message, **e.extra}}
        body = parsed.get("Body")
        if isinstance(body, (bytes, bytearray)):
            parsed["Body"] = botocore.response.StreamingBody(io.BytesIO(bytes(body)), len(body))
        parsed["ResponseMetadata"] = {**meta, "HTTPStatusCode": status}
        http = botocore.awsrequest.AWSResponse(params.get("url", ""), status, {"x-amz-request-id": request_id}, None)
        return http, parsed
