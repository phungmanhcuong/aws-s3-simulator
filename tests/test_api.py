"""The simulator as code uses it: plain boto3 clients, the resource layer, paginators, exceptions, isolation."""
import io

import boto3
import botocore.exceptions
import pytest

from s3_simulator import Simulator
from s3_simulator.engine import NotSimulated

REGION = {"LocationConstraint": "ap-southeast-1"}


def test_client_created_before_the_simulator_is_served():
    client = boto3.client("s3", region_name="ap-southeast-1", aws_access_key_id="x", aws_secret_access_key="x")
    with Simulator():
        client.create_bucket(Bucket="early", CreateBucketConfiguration=REGION)
        assert client.head_bucket(Bucket="early")["BucketRegion"] == "ap-southeast-1"


def test_modeled_exceptions_and_error_fields(s3):
    with pytest.raises(s3.exceptions.NoSuchBucket):
        s3.get_object(Bucket="nowhere", Key="k")
    s3.create_bucket(Bucket="bkt", CreateBucketConfiguration=REGION)
    with pytest.raises(s3.exceptions.NoSuchKey):
        s3.get_object(Bucket="bkt", Key="k")
    with pytest.raises(botocore.exceptions.ClientError) as e:
        s3.head_object(Bucket="bkt", Key="k")
    assert e.value.response["Error"]["Code"] == "404" and e.value.response["ResponseMetadata"]["HTTPStatusCode"] == 404


def test_resource_layer_upload_download_and_paginator(s3):
    s3.create_bucket(Bucket="bkt", CreateBucketConfiguration=REGION)
    s3.upload_fileobj(io.BytesIO(b"x" * 1000), "bkt", "up.bin")
    out = io.BytesIO()
    s3.download_fileobj("bkt", "up.bin", out)
    assert out.getvalue() == b"x" * 1000
    for i in range(25):
        s3.put_object(Bucket="bkt", Key=f"k/{i:02d}", Body=b"")
    pages = list(s3.get_paginator("list_objects_v2").paginate(Bucket="bkt", Prefix="k/", PaginationConfig={"PageSize": 10}))
    assert [len(p["Contents"]) for p in pages] == [10, 10, 5]
    bucket = boto3.resource("s3", region_name="ap-southeast-1", aws_access_key_id="x", aws_secret_access_key="x").Bucket("bkt")
    assert sum(1 for _ in bucket.objects.filter(Prefix="k/")) == 25


def test_two_simulators_do_not_share_state():
    client = boto3.client("s3", region_name="ap-southeast-1", aws_access_key_id="x", aws_secret_access_key="x")
    with Simulator():
        client.create_bucket(Bucket="one", CreateBucketConfiguration=REGION)
    with Simulator():
        with pytest.raises(botocore.exceptions.ClientError):
            client.head_bucket(Bucket="one")


def test_an_operation_outside_the_simulator_says_so(s3):
    with pytest.raises(NotSimulated, match="GetBucketWebsite"):
        s3.get_bucket_website(Bucket="bkt")


def test_after_stop_calls_go_to_the_network_path_again():
    sim = Simulator().start()
    sim.stop()
    client = boto3.client("s3", region_name="ap-southeast-1", aws_access_key_id="x", aws_secret_access_key="x",
                          endpoint_url="http://127.0.0.1:9")
    with pytest.raises(botocore.exceptions.BotoCoreError):
        client.head_bucket(Bucket="bkt")
