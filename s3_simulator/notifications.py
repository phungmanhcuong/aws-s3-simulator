"""Event notifications: a bucket tells an SQS queue, an SNS topic or a Lambda function about objects written and removed.

The event document follows the Amazon S3 user guide (version 2.1). Each message is kept in `sim.notifications`, and goes to the
simulators given as `Simulator(sqs=, sns=, lambda_=)`."""
from __future__ import annotations

import copy
import datetime
import json
import re
import secrets
import urllib.parse
from dataclasses import dataclass
from typing import Optional

from .checks import NOTIFIED

KINDS = {"QueueConfigurations": ("QueueArn", "sqs"), "TopicConfigurations": ("TopicArn", "sns"),
         "LambdaFunctionConfigurations": ("LambdaFunctionArn", "lambda")}
OVERLAP = ("Configuration is ambiguously defined. Cannot have overlapping suffixes in two rules if the prefixes are overlapping "
           "for the same event type.")
UNREACHABLE = "Unable to validate the following destination configurations"


@dataclass
class Notification:
    """One message a bucket sent. `event` is its event name ("ObjectCreated:Put", or "TestEvent"); `body` its JSON text."""
    destination: str
    event: str
    key: Optional[str]
    body: str

    @property
    def json(self) -> dict:
        return json.loads(self.body)


def _err(*a, **k):
    from .engine import S3Error
    return S3Error(*a, **k)


def _client(target, service: str, region: str):
    """The client given as a target, or one with dummy credentials when the target is a simulator (it answers every client
    of its service while it is started)."""
    import boto3
    if hasattr(target, "meta") and getattr(target.meta, "service_model", None) is not None and target.meta.region_name == region:
        return target
    return boto3.session.Session().client(service, region_name=region, aws_access_key_id="testing", aws_secret_access_key="testing")


def _rules(config: dict) -> tuple:
    """(prefix, suffix) of a configuration."""
    rules = {r["Name"].lower(): r["Value"] for r in ((config.get("Filter") or {}).get("Key") or {}).get("FilterRules") or []}
    return rules.get("prefix", ""), rules.get("suffix", "")


def _selects(selected: str, event: str) -> bool:
    """Whether an event type of a configuration ("s3:ObjectCreated:*") selects an event ("ObjectCreated:Put")."""
    selected = selected.removeprefix("s3:")
    return selected == event or (selected.endswith("*") and event.startswith(selected[:-1]))


def _iso(when: datetime.datetime) -> str:
    return when.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{when.microsecond // 1000:03d}Z"


class Notifications:
    # ------------------------------------------------------------------------------- configuration
    def op_PutBucketNotificationConfiguration(self, p, request):
        b = self._bucket(p)
        given = p.get("NotificationConfiguration") or {}
        config = {kind: [{"Id": c.get("Id") or secrets.token_urlsafe(36)[:48], **copy.deepcopy(c)} for c in given[kind]]
                  for kind in KINDS if given.get(kind)}
        self._check_notifications(b, config, validate=not p.get("SkipDestinationValidation"))
        self._set(b, "notifications", config or None)
        for kind in ("QueueConfigurations", "TopicConfigurations"):         # a function gets no test message
            for c in config.get(kind, ()):
                self._send(kind, c, "TestEvent", None, json.dumps({
                    "Service": "Amazon S3", "Event": "s3:TestEvent", "Time": _iso(self.clock()), "Bucket": b.name,
                    "RequestId": secrets.token_hex(8).upper(), "HostId": secrets.token_urlsafe(48)}))
        return 200, {}

    def op_GetBucketNotificationConfiguration(self, p, request):
        return 200, self._conf(self._bucket(p), "notifications", {}) or {}

    def _check_notifications(self, b, config: dict, validate: bool):
        seen = []
        for kind, entries in config.items():
            for c in entries:
                arn, service = c[KINDS[kind][0]], KINDS[kind][1]
                if not re.fullmatch(rf"arn:aws[a-z-]*:{service}:[a-z0-9-]+:\d{{12}}:.+", arn):
                    raise _err(400, "InvalidArgument", "The ARN is not well formed", ArgumentName=KINDS[kind][0][:-3], ArgumentValue=arn)
                if service != "lambda" and arn.endswith(".fifo"):
                    raise _err(400, "InvalidArgument", "FIFO destinations are not supported for event notifications",
                               ArgumentName=KINDS[kind][0], ArgumentValue=arn)
                prefix, suffix = _rules(c)
                for event in c["Events"]:
                    for other, other_prefix, other_suffix in seen:
                        if (_selects(event, other.removeprefix("s3:")) or _selects(other, event.removeprefix("s3:"))) \
                                and (prefix.startswith(other_prefix) or other_prefix.startswith(prefix)) \
                                and (suffix.endswith(other_suffix) or other_suffix.endswith(suffix)):
                            raise _err(400, "InvalidArgument", OVERLAP)
                seen += [(event, prefix, suffix) for event in c["Events"]]
                if validate and not self._reachable(service, arn):
                    raise _err(400, "InvalidArgument", UNREACHABLE, ArgumentName=arn, ArgumentValue="The destination does not exist")

    def _reachable(self, service: str, arn: str) -> bool:
        """Whether the queue, topic or function exists. Without a simulator for it, it is taken as given."""
        from botocore.exceptions import ClientError
        target = self.targets.get(service)
        if target is None:
            return True
        if isinstance(target, dict):
            return arn in target or arn.split(":")[6] in target
        client = _client(target, service, arn.split(":")[3])
        try:
            if service == "sqs":
                client.get_queue_url(QueueName=arn.split(":")[5])
            elif service == "sns":
                client.get_topic_attributes(TopicArn=arn)
            else:
                client.get_function_configuration(FunctionName=arn)
        except ClientError:
            return False
        return True

    # ------------------------------------------------------------------------------- events
    def _happened(self, b, event: str, key: str, version=None):
        """Remember an event of the running request; it is sent when the request has succeeded."""
        if self._conf(b, "notifications"):
            self.sequencer += 1
            thing = {"key": urllib.parse.quote_plus(key, safe="/")}
            if version is not None and not event.endswith(":Delete"):
                thing.update({} if version.delete_marker else {"size": len(version.data)},
                             eTag="d41d8cd98f00b204e9800998ecf8427e" if version.delete_marker else version.etag.strip('"'))
            if version is not None and version.version_id not in (None, "null"):
                thing["versionId"] = version.version_id
            self.events.append((b, event, key, {**thing, "sequencer": f"{self.sequencer:018X}"}))

    def _announce(self):
        """Send the events of a request to the destinations whose event types, prefix and suffix fit."""
        events, self.events = self.events, []
        for b, event, key, thing in events:
            for kind, entries in (self._conf(b, "notifications") or {}).items():
                for c in entries:
                    prefix, suffix = _rules(c)
                    if any(_selects(e, event) for e in c["Events"]) and key.startswith(prefix) and key.endswith(suffix):
                        self._send(kind, c, event, key, json.dumps({"Records": [self._record(b, event, thing, c["Id"])]}))

    def _record(self, b, event: str, thing: dict, configuration: str) -> dict:
        owner = {"principalId": "A3EXAMPLE"}
        return {"eventVersion": "2.1", "eventSource": "aws:s3", "awsRegion": b.region, "eventTime": _iso(self.clock()),
                "eventName": event, "userIdentity": {"principalId": "AWS:AIDAEXAMPLE"},
                "requestParameters": {"sourceIPAddress": "127.0.0.1"},
                "responseElements": {"x-amz-request-id": secrets.token_hex(8).upper(), "x-amz-id-2": secrets.token_urlsafe(48)},
                "s3": {"s3SchemaVersion": "1.0", "configurationId": configuration,
                       "bucket": {"name": b.name, "ownerIdentity": owner, "arn": f"arn:aws:s3:::{b.name}"}, "object": thing}}

    def _send(self, kind: str, c: dict, event: str, key: Optional[str], body: str):
        """Keep the message, and hand it to the target of its service. A destination that is gone loses it, as on S3."""
        from botocore.exceptions import ClientError
        arn, service = c[KINDS[kind][0]], KINDS[kind][1]
        self.sent.append(Notification(arn, event, key, body))
        target = self.targets.get(service)
        if target is None:
            return
        if isinstance(target, dict):                    # {function name or ARN: callable(event, context)}
            function = target.get(arn) or target.get(arn.split(":")[6])
            if function is not None:
                function(json.loads(body), None)
            return
        client = _client(target, service, arn.split(":")[3])
        try:
            if service == "sqs":
                client.send_message(QueueUrl=client.get_queue_url(QueueName=arn.split(":")[5])["QueueUrl"], MessageBody=body)
            elif service == "sns":
                client.publish(TopicArn=arn, Subject="Amazon S3 Notification", Message=body)
            else:
                client.invoke(FunctionName=arn, InvocationType="Event", Payload=body.encode())
        except ClientError:
            pass


def not_simulated(params: dict) -> list:
    """What a notification configuration asks for that no event here would ever answer."""
    config = params.get("NotificationConfiguration") or {}
    found = ["EventBridgeConfiguration"] if config.get("EventBridgeConfiguration") is not None else []
    return found + sorted({e for kind in KINDS for c in config.get(kind) or [] for e in c["Events"] if e not in NOTIFIED})
