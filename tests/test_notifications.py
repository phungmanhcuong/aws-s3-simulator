"""Event notifications: a bucket tells a queue, a topic or a function what happened to its objects.

Written as stories (mockkit): Given / When / Then."""
import json

import boto3
import pytest
from botocore.exceptions import ClientError
from botocore.stub import ANY, Stubber
from mockkit.story import feature
from sqs_simulator import Simulator as Queues

from s3_simulator import NotSimulated, Simulator

pytestmark = feature("Event notifications")

KW = {"region_name": "us-east-1", "aws_access_key_id": "t", "aws_secret_access_key": "t"}
QUEUE = "arn:aws:sqs:us-east-1:123456789012:uploads"
TOPIC = "arn:aws:sns:us-east-1:123456789012:uploads"
FUNCTION = "arn:aws:lambda:us-east-1:123456789012:function:resize"


def bucket(name="photos", **versioning):
    s3 = boto3.client("s3", **KW)
    s3.create_bucket(Bucket=name)
    if versioning:
        s3.put_bucket_versioning(Bucket=name, VersioningConfiguration=versioning)
    return s3


def rule(prefix="", suffix="") -> dict:
    return {"Key": {"FilterRules": [{"Name": "prefix", "Value": prefix}, {"Name": "suffix", "Value": suffix}]}}


def configure(s3, name="photos", **config):
    s3.put_bucket_notification_configuration(Bucket=name, NotificationConfiguration=config)


def events(sim) -> list:
    return [(n.event, n.key) for n in sim.notifications if n.event != "TestEvent"]


def test_an_upload_puts_a_message_in_the_queue(story):
    """The usual start of a processing pipeline: a file arrives, a worker finds a message about it."""
    with Queues() as queues, Simulator(sqs=queues):
        sqs = boto3.client("sqs", **KW)
        url = sqs.create_queue(QueueName="uploads")["QueueUrl"]
        s3 = bucket()
        story.given("a bucket that reports new .jpg objects under in/ to a queue")
        configure(s3, QueueConfigurations=[{"QueueArn": QUEUE, "Events": ["s3:ObjectCreated:*"], "Filter": rule("in/", ".jpg")}])
        with story.then("the queue has S3's test message"):
            test = json.loads(sqs.receive_message(QueueUrl=url)["Messages"][0]["Body"])
            assert (test["Event"], test["Bucket"]) == ("s3:TestEvent", "photos")
        sqs.purge_queue(QueueUrl=url)
        with story.when("one object that fits and two that do not are uploaded"):
            for key in ("in/my cat.jpg", "in/notes.txt", "out/cat.jpg"):
                s3.put_object(Bucket="photos", Key=key, Body=b"abc")
            messages = sqs.receive_message(QueueUrl=url, MaxNumberOfMessages=10)["Messages"]
    with story.then("there is one message, about the first; its key is URL-encoded, as S3 sends it"):
        (record,) = json.loads(messages[0]["Body"])["Records"]
        assert len(messages) == 1 and record["eventName"] == "ObjectCreated:Put"
        assert record["s3"]["bucket"]["name"] == "photos" and record["s3"]["object"]["key"] == "in/my+cat.jpg"
        assert record["s3"]["object"]["size"] == 3


def test_a_function_gets_the_event(story):
    """A plain Python function can stand in for the Lambda function."""
    got = []
    with Simulator(lambda_={"resize": lambda event, context: got.append(event)}):
        s3 = bucket()
        story.given("a bucket that invokes a function for each new object")
        configure(s3, LambdaFunctionConfigurations=[{"Id": "new", "LambdaFunctionArn": FUNCTION, "Events": ["s3:ObjectCreated:*"]}])
        with story.when("an object is uploaded"):
            s3.put_object(Bucket="photos", Key="a", Body=b"abc")
    with story.then("the function was called once, with the event of that object, and without a test message"):
        assert [r["Records"][0]["s3"]["configurationId"] for r in got] == ["new"]


def test_a_topic_gets_the_event(story):
    """Through a topic one upload can reach many subscribers."""
    sns = boto3.client("sns", **KW)
    with Stubber(sns) as stub, Simulator(sns=sns):
        s3 = bucket()
        stub.add_response("get_topic_attributes", {"Attributes": {}}, {"TopicArn": TOPIC})
        for _ in ("the test message", "the upload"):
            stub.add_response("publish", {}, {"TopicArn": TOPIC, "Subject": "Amazon S3 Notification", "Message": ANY})
        story.given("a bucket that reports to a topic")
        configure(s3, TopicConfigurations=[{"TopicArn": TOPIC, "Events": ["s3:ObjectCreated:Put"]}])
        with story.when("an object is uploaded"):
            s3.put_object(Bucket="photos", Key="a", Body=b"abc")
        with story.then("two messages were published: S3's test message and the event"):
            stub.assert_no_pending_responses()


def test_every_way_to_write_or_remove_an_object(story):
    """The event name tells how the object came or went. No other simulator is needed to test that."""
    with Simulator() as sim:
        s3 = bucket(Status="Enabled")
        story.given("a versioned bucket that reports everything it can, and no simulator of the queue")
        configure(s3, QueueConfigurations=[{"QueueArn": QUEUE, "Events": ["s3:ObjectCreated:*", "s3:ObjectRemoved:*"]}])
        with story.when("objects are put, copied, uploaded in parts and deleted"):
            version = s3.put_object(Bucket="photos", Key="a", Body=b"abc")["VersionId"]
            s3.copy_object(Bucket="photos", Key="b", CopySource="photos/a")
            upload = s3.create_multipart_upload(Bucket="photos", Key="c")["UploadId"]
            etag = s3.upload_part(Bucket="photos", Key="c", UploadId=upload, PartNumber=1, Body=b"abc")["ETag"]
            s3.complete_multipart_upload(Bucket="photos", Key="c", UploadId=upload,
                                         MultipartUpload={"Parts": [{"PartNumber": 1, "ETag": etag}]})
            s3.delete_object(Bucket="photos", Key="a")
            s3.delete_objects(Bucket="photos", Delete={"Objects": [{"Key": "a", "VersionId": version}]})
        with story.then("sim.notifications has one event for each"):
            assert events(sim) == [
                ("ObjectCreated:Put", "a"), ("ObjectCreated:Copy", "b"), ("ObjectCreated:CompleteMultipartUpload", "c"),
                ("ObjectRemoved:DeleteMarkerCreated", "a"), ("ObjectRemoved:Delete", "a")]
            assert sim.notifications[-1].json["Records"][0]["s3"]["object"]["versionId"] == version


def test_what_does_not_happen_is_not_reported(story):
    """A failed request, or a delete that removes nothing, sends no event."""
    with Simulator() as sim:
        s3 = bucket()
        story.given("a bucket with an object, that reports everything it can")
        s3.put_object(Bucket="photos", Key="a", Body=b"abc")
        configure(s3, QueueConfigurations=[{"QueueArn": QUEUE, "Events": ["s3:ObjectCreated:*", "s3:ObjectRemoved:*"]}])
        with story.when("a conditional put fails") as put:
            s3.put_object(Bucket="photos", Key="a", Body=b"new", IfNoneMatch="*")
        s3.delete_object(Bucket="photos", Key="not-there")
        with story.then("nothing was sent"):
            assert put.raised(ClientError, match="PreconditionFailed") and events(sim) == []


def test_the_configuration_can_be_read_and_removed(story):
    """An empty configuration ends the notifications."""
    with Simulator() as sim:
        s3 = bucket()
        story.given("a bucket that reports to a queue")
        configure(s3, QueueConfigurations=[{"QueueArn": QUEUE, "Events": ["s3:ObjectCreated:*"]}])
        with story.then("the configuration is returned, with an id S3 made up"):
            (entry,) = s3.get_bucket_notification_configuration(Bucket="photos")["QueueConfigurations"]
            assert entry["QueueArn"] == QUEUE and entry["Id"]
        with story.when("an empty configuration is put and an object uploaded"):
            configure(s3)
            s3.put_object(Bucket="photos", Key="a", Body=b"abc")
        with story.then("nothing was sent, and there is no configuration"):
            assert events(sim) == [] and "QueueConfigurations" not in s3.get_bucket_notification_configuration(Bucket="photos")


@pytest.mark.parametrize("config, message", [
    ([{"QueueArn": QUEUE, "Events": ["s3:ObjectCreated:*"], "Filter": rule("in/")},
      {"QueueArn": QUEUE, "Events": ["s3:ObjectCreated:Put"], "Filter": rule("in/a")}], "ambiguously defined"),
    ([{"QueueArn": QUEUE + ".fifo", "Events": ["s3:ObjectCreated:*"]}], "FIFO"),
    ([{"QueueArn": TOPIC, "Events": ["s3:ObjectCreated:*"]}], "not well formed"),
    ([{"QueueArn": QUEUE + "-2", "Events": ["s3:ObjectCreated:*"]}], "Unable to validate"),
], ids=["overlapping", "fifo", "arn-of-a-topic", "missing-queue"])
def test_a_configuration_s3_refuses(story, config, message):
    """A mistake shows when the bucket is configured, not when the first message is missing."""
    with Queues() as queues, Simulator(sqs=queues):
        boto3.client("sqs", **KW).create_queue(QueueName="uploads")
        s3 = bucket()
        story.given("a bucket, and a queue named uploads")
        with story.when("the configuration is put") as put:
            configure(s3, QueueConfigurations=config)
        with story.then("it is an InvalidArgument"):
            assert put.raised(ClientError, match=f"InvalidArgument.*{message}")


@pytest.mark.parametrize("config, name", [
    ({"QueueConfigurations": [{"QueueArn": QUEUE, "Events": ["s3:ObjectTagging:*"]}]}, "s3:ObjectTagging"),
    ({"EventBridgeConfiguration": {}}, "EventBridgeConfiguration")], ids=["event-type", "event-bridge"])
def test_an_event_that_is_not_simulated(story, config, name):
    """Nobody waits for an event that never comes."""
    with Simulator():
        s3 = bucket()
        story.given("a bucket")
        with story.when(f"{name} is configured") as put:
            configure(s3, **config)
        with story.then("NotSimulated is raised"):
            assert put.raised(NotSimulated, match=name)


def test_reset_keeps_the_targets(story):
    """One simulator can serve many tests."""
    got = []
    with Simulator(lambda_={"resize": lambda event, context: got.append(event)}) as sim:
        story.given("a simulator with a function as a target, after a notification")
        for _ in range(2):
            s3 = bucket()
            configure(s3, LambdaFunctionConfigurations=[{"LambdaFunctionArn": FUNCTION, "Events": ["s3:ObjectCreated:*"]}])
            s3.put_object(Bucket="photos", Key="a", Body=b"abc")
            with story.when("it is reset"):
                sim.reset()
            with story.then("the notifications are gone"):
                assert sim.notifications == []
    with story.then("the function was still called after the first reset"):
        assert len(got) == 2
