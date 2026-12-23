"""The simulator as code uses it: plain boto3 clients, the resource layer, paginators, exceptions, isolation.

Written as stories (mockkit): Given / When / Then."""
import io

import boto3
import botocore.exceptions
import pytest
from mockkit.story import feature

from s3_simulator import NotSimulated, Simulator

pytestmark = feature("Using boto3 with the simulator")

REGION = {"LocationConstraint": "ap-southeast-1"}
KEYS = dict(region_name="ap-southeast-1", aws_access_key_id="x", aws_secret_access_key="x")


def test_client_created_before_the_simulator_is_served(story):
    """Code that builds its client at import time needs no change."""
    story.given("a client created before the simulator starts")
    client = boto3.client("s3", **KEYS)
    with Simulator():
        with story.when("the simulator starts and the client creates a bucket") as head:
            client.create_bucket(Bucket="early", CreateBucketConfiguration=REGION)
            head.value = client.head_bucket(Bucket="early")
        with story.then("the simulator answers it"):
            assert head.value["BucketRegion"] == "ap-southeast-1"


def test_missing_things_raise_the_exceptions_of_boto3(story, s3):
    """`except s3.exceptions.NoSuchKey` works as with the real service."""
    story.given("one empty bucket")
    s3.create_bucket(Bucket="bkt", CreateBucketConfiguration=REGION)
    with story.when("a missing bucket is read") as no_bucket:
        s3.get_object(Bucket="nowhere", Key="k")
    with story.then("NoSuchBucket is raised"):
        assert no_bucket.raised(s3.exceptions.NoSuchBucket)
    with story.when("a missing key is read") as no_key:
        s3.get_object(Bucket="bkt", Key="k")
    with story.then("NoSuchKey is raised"):
        assert no_key.raised(s3.exceptions.NoSuchKey)
    with story.when("a missing key is asked for with HEAD"):
        with pytest.raises(botocore.exceptions.ClientError) as e:
            s3.head_object(Bucket="bkt", Key="k")
    with story.then("the code is only the status, because a HEAD answer has no body"):
        assert e.value.response["Error"]["Code"] == "404"
        assert e.value.response["ResponseMetadata"]["HTTPStatusCode"] == 404


def test_file_transfers(story, s3):
    """The managed transfers of boto3 work."""
    story.given("a bucket and 1000 bytes uploaded with upload_fileobj")
    s3.create_bucket(Bucket="bkt", CreateBucketConfiguration=REGION)
    s3.upload_fileobj(io.BytesIO(b"x" * 1000), "bkt", "up.bin")
    out = io.BytesIO()
    with story.when("they are downloaded with download_fileobj"):
        s3.download_fileobj("bkt", "up.bin", out)
    with story.then("the bytes are the same"):
        assert out.getvalue() == b"x" * 1000


def test_paginators_and_the_resource_layer(story, s3):
    """Paginators and boto3.resource read the same objects as the client."""
    story.given("a bucket with 25 objects under one prefix")
    s3.create_bucket(Bucket="bkt", CreateBucketConfiguration=REGION)
    for i in range(25):
        s3.put_object(Bucket="bkt", Key=f"k/{i:02d}", Body=b"")
    with story.when("a paginator lists them, 10 a page") as pages:
        pages.value = list(s3.get_paginator("list_objects_v2").paginate(Bucket="bkt", Prefix="k/",
                                                                        PaginationConfig={"PageSize": 10}))
    with story.then("there are pages of 10, 10 and 5"):
        assert [len(p["Contents"]) for p in pages.value] == [10, 10, 5]
    with story.when("the resource layer lists the prefix") as listed:
        listed.value = list(boto3.resource("s3", **KEYS).Bucket("bkt").objects.filter(Prefix="k/"))
    with story.then("it finds all 25"):
        assert len(listed.value) == 25


def test_two_simulators_do_not_share_state(story):
    """A test does not see the buckets of the test before it."""
    story.given("a bucket created in one simulator")
    client = boto3.client("s3", **KEYS)
    with Simulator():
        client.create_bucket(Bucket="one", CreateBucketConfiguration=REGION)
    with Simulator():
        with story.when("the same client asks for it in the next simulator") as head:
            client.head_bucket(Bucket="one")
        with story.then("it is not there"):
            assert head.raised(botocore.exceptions.ClientError, match="404")


def test_an_operation_outside_the_simulator_says_so(story, s3):
    """A gap of the simulator never looks like an answer of S3."""
    story.given("an operation the simulator does not have")
    with story.when("it is called") as call:
        s3.get_bucket_website(Bucket="bkt")
    with story.then("NotSimulated names it"):
        assert call.raised(NotSimulated, match="GetBucketWebsite")


def test_after_stop_calls_go_to_the_network_path_again(story):
    """A stopped simulator leaves boto3 as it was."""
    story.given("a simulator that was started and stopped")
    Simulator().start().stop()
    client = boto3.client("s3", endpoint_url="http://127.0.0.1:9", **KEYS)
    with story.when("a client calls an address where nothing listens") as call:
        client.head_bucket(Bucket="bkt")
    with story.then("the call goes to the network and fails there"):
        assert call.raised(botocore.exceptions.BotoCoreError)
