"""Requests the simulator must not wave through: options it does not simulate, unknown values, malformed requests.

Written as stories (mockkit): Given / When / Then."""
import base64
import datetime
import hashlib

import boto3
import botocore.exceptions
import pytest
from mockkit.story import feature

from s3_simulator import NotSimulated, Simulator

pytestmark = feature("Nothing is ignored silently")

UNTIL = datetime.datetime(2030, 1, 1, tzinfo=datetime.timezone.utc)
CUSTOMER_KEY = {"SSECustomerAlgorithm": "AES256", "SSECustomerKey": "k" * 32}


@pytest.fixture()
def s3():
    """A bucket `bkt` with the object `k`."""
    with Simulator():
        client = boto3.client("s3", region_name="us-east-1", aws_access_key_id="t", aws_secret_access_key="t")
        client.create_bucket(Bucket="bkt")
        client.put_object(Bucket="bkt", Key="k", Body=b"abc", Tagging="team=blue")
        yield client


@pytest.mark.parametrize("operation, options", [
    ("put_object", CUSTOMER_KEY),
    ("get_object", CUSTOMER_KEY),
    ("put_object", {"ObjectLockMode": "COMPLIANCE", "ObjectLockRetainUntilDate": UNTIL}),
    ("put_object", {"ObjectLockLegalHoldStatus": "ON"}),
    ("put_object", {"WriteOffsetBytes": 3}),
    ("put_object", {"ChecksumSHA512": "x"}),
    ("delete_object", {"IfMatchSize": 5}),
    ("delete_objects", {"Delete": {"Objects": [{"Key": "k", "Size": 5}]}}),
    ("create_bucket", {"Bucket": "locked", "ObjectLockEnabledForBucket": True}),
], ids=lambda v: v if isinstance(v, str) else "-".join(v)[:40])
def test_an_option_that_is_not_simulated_is_refused(story, s3, operation, options):
    """An option with an effect on S3 raises NotSimulated: ignored, it would let a test pass that fails on AWS."""
    story.given("a bucket with one object")
    where = {"Bucket": "bkt", **({} if operation in ("create_bucket", "delete_objects") else {"Key": "k"})}
    with story.when(f"{operation} is called with {', '.join(options)}") as call:
        getattr(s3, operation)(**{**where, **options})
    with story.then("NotSimulated is raised and the object is unchanged"):
        assert call.raised(NotSimulated)
        assert s3.get_object(Bucket="bkt", Key="k")["Body"].read() == b"abc"


def test_a_bucket_asked_for_without_a_lock_is_an_ordinary_bucket(story, s3):
    """ObjectLockEnabledForBucket=False asks for nothing special."""
    story.given("the option ObjectLockEnabledForBucket set to False")
    with story.when("a bucket is created with it") as call:
        s3.create_bucket(Bucket="plain", ObjectLockEnabledForBucket=False)
    with story.then("the bucket exists"):
        assert not call.raised(Exception)
        assert s3.head_bucket(Bucket="plain")["ResponseMetadata"]["HTTPStatusCode"] == 200


RULE = {"ID": "r", "Status": "Enabled", "Filter": {"Prefix": ""}, "Expiration": {"Days": 1}}


@pytest.mark.parametrize("operation, options, code", [
    ("put_object", {"Key": "n", "ServerSideEncryption": "aes256"}, "InvalidArgument"),
    ("create_bucket", {"Bucket": "new", "ObjectOwnership": "Owner"}, "InvalidArgument"),
    ("create_bucket", {"Bucket": "new", "ACL": "secret"}, "InvalidArgument"),
    ("create_multipart_upload", {"Key": "n", "ChecksumAlgorithm": "SHA256", "ChecksumType": "WHOLE"}, "InvalidArgument"),
    ("list_object_versions", {"EncodingType": "base64"}, "InvalidArgument"),
    ("list_multipart_uploads", {"EncodingType": "base64"}, "InvalidArgument"),
    ("put_bucket_lifecycle_configuration", {"LifecycleConfiguration": {"Rules": [{**RULE, "Status": "On"}]}}, "MalformedXML"),
    ("put_bucket_lifecycle_configuration", {"LifecycleConfiguration": {"Rules": [RULE]},
                                            "TransitionDefaultMinimumObjectSize": "none"}, "InvalidArgument"),
], ids=["encryption", "ownership", "acl", "checksum-type", "versions-encoding", "uploads-encoding", "lifecycle-status",
        "lifecycle-size"])
def test_a_misspelled_value_is_refused(story, s3, operation, options, code):
    """A value S3 does not know is an error at once, not on the first run against AWS."""
    story.given("a bucket")
    with story.when(f"{operation} is called with a value that does not exist") as call:
        getattr(s3, operation)(**{"Bucket": "bkt", **options})
    with story.then(f"it fails with {code}"):
        assert call.raised(botocore.exceptions.ClientError, match=code)


def test_a_date_as_text_and_a_part_without_a_number(story, s3):
    """Malformed or unusual requests never end in a Python error."""
    story.given("an upload with one part")
    upload = s3.create_multipart_upload(Bucket="bkt", Key="big")["UploadId"]
    etag = s3.upload_part(Bucket="bkt", Key="big", UploadId=upload, PartNumber=1, Body=b"xyz")["ETag"]
    where = {"Bucket": "bkt", "Key": "big", "UploadId": upload}
    with story.when("it is completed with a part that has no number") as call:
        s3.complete_multipart_upload(**where, MultipartUpload={"Parts": [{"ETag": etag}]})
    with story.then("it is MalformedXML"):
        assert call.raised(botocore.exceptions.ClientError, match="MalformedXML")
    with story.when("it is completed with the size of another object") as call:
        s3.complete_multipart_upload(**where, MultipartUpload={"Parts": [{"ETag": etag, "PartNumber": 1}]}, MpuObjectSize=4)
    with story.then("it is InvalidRequest"):
        assert call.raised(botocore.exceptions.ClientError, match="InvalidRequest")
    with story.when("an object is read if it changed since the text '2020-01-31'") as got:
        got.value = s3.get_object(Bucket="bkt", Key="k", IfModifiedSince="2020-01-31")
    with story.then("the text is taken as a date"):
        assert got.value["ResponseMetadata"]["HTTPStatusCode"] == 200


@pytest.mark.parametrize("scope, covered", [
    ({"Filter": {"Tag": {"Key": "team", "Value": "blue"}}}, True),
    ({"Filter": {"Tag": {"Key": "team", "Value": "red"}}}, False),
    ({"Filter": {"ObjectSizeGreaterThan": 3}}, False),
    ({"Filter": {"And": {"Prefix": "k", "Tags": [{"Key": "team", "Value": "blue"}], "ObjectSizeLessThan": 4}}}, True),
    ({"Filter": {"And": {"Prefix": "z", "ObjectSizeLessThan": 4}}}, False),
    ({"Prefix": "k"}, True),
], ids=["its-tag", "another-tag", "too-small", "all-of-and", "one-of-and", "old-prefix"])
def test_a_lifecycle_rule_covers_only_its_objects(story, s3, scope, covered):
    """The Expiration header follows the whole filter of a rule: prefix, tags and sizes."""
    story.given("an object of 3 bytes with the tag team=blue, and a rule that expires objects after one day")
    s3.put_bucket_lifecycle_configuration(Bucket="bkt", LifecycleConfiguration={"Rules": [
        {"ID": "r", "Status": "Enabled", "Expiration": {"Days": 1}, **scope}]})
    with story.when(f"the object is read while the rule's scope is {scope}") as head:
        head.value = s3.head_object(Bucket="bkt", Key="k")
    with story.then("it shows an expiry" if covered else "it shows no expiry"):
        assert ("Expiration" in head.value) is covered


@pytest.mark.parametrize("size", [1, 2, 3])
def test_versions_in_pages_lose_nothing(story, s3, size):
    """Paging through versions with a delimiter gives every version and every group once."""
    story.given("a versioned bucket with single keys and groups between them")
    s3.put_bucket_versioning(Bucket="bkt", VersioningConfiguration={"Status": "Enabled"})
    for key in ("a", "b/1", "b/2", "c", "c", "d/1", "e"):
        s3.put_object(Bucket="bkt", Key=key, Body=b"")
    with story.when(f"its versions are listed in pages of {size}") as pages:
        pages.value = list(s3.get_paginator("list_object_versions").paginate(
            Bucket="bkt", Delimiter="/", PaginationConfig={"PageSize": size}))
    with story.then("all 5 versions and both groups are there, once each"):
        assert [v["Key"] for p in pages.value for v in p.get("Versions", [])] == ["a", "c", "c", "e", "k"]
        assert [g["Prefix"] for p in pages.value for g in p.get("CommonPrefixes", [])] == ["b/", "d/"]


@pytest.mark.parametrize("versioned", [True, False], ids=["versioned", "unversioned"])
def test_an_upload_finished_after_a_later_write(story, s3, versioned):
    """In a versioned bucket a multipart upload takes its place at the time it was started."""
    story.given("an upload that was started before another object was written to the same key")
    if versioned:
        s3.put_bucket_versioning(Bucket="bkt", VersioningConfiguration={"Status": "Enabled"})
    upload = {"Bucket": "bkt", "Key": "k", "UploadId": s3.create_multipart_upload(Bucket="bkt", Key="k")["UploadId"]}
    etag = s3.upload_part(**upload, PartNumber=1, Body=b"upload")["ETag"]
    s3.put_object(Bucket="bkt", Key="k", Body=b"later write")
    with story.when("the upload is completed and the key is read") as got:
        s3.complete_multipart_upload(**upload, MultipartUpload={"Parts": [{"ETag": etag, "PartNumber": 1}]})
        got.value = s3.get_object(Bucket="bkt", Key="k")["Body"].read()
    with story.then("the later write is still the latest version" if versioned else "the upload replaced the object"):
        assert got.value == (b"later write" if versioned else b"upload")


def sha256(data: bytes) -> str:
    return base64.b64encode(hashlib.sha256(data).digest()).decode()


def test_conditions_of_a_part_copy(story, s3):
    """A part is copied only from the source the caller expects."""
    story.given("an upload, and the object `k` as the source of a part")
    where = {"Bucket": "bkt", "Key": "big", "PartNumber": 1, "CopySource": {"Bucket": "bkt", "Key": "k"},
             "UploadId": s3.create_multipart_upload(Bucket="bkt", Key="big")["UploadId"]}
    etag = s3.head_object(Bucket="bkt", Key="k")["ETag"]
    with story.when("the part is copied if the source has another ETag than it has") as other:
        s3.upload_part_copy(**where, CopySourceIfMatch='"0"')
    with story.then("it fails with PreconditionFailed and the upload has no part"):
        assert other.raised(botocore.exceptions.ClientError, match="PreconditionFailed")
        assert "Parts" not in s3.list_parts(**{k: where[k] for k in ("Bucket", "Key", "UploadId")})
    with story.when("it is copied if the source has the ETag it has") as same:
        same.value = s3.upload_part_copy(**where, CopySourceIfMatch=etag)
    with story.then("the part has that ETag"):
        assert same.value["CopyPartResult"]["ETag"] == etag


def test_checksums_of_a_multipart_upload(story, s3):
    """Data that does not match its checksum never becomes an object."""
    story.given("an upload with SHA256 checksums, whose only part is copied from the object `k`")
    upload = {"Bucket": "bkt", "Key": "big",
              "UploadId": s3.create_multipart_upload(Bucket="bkt", Key="big", ChecksumAlgorithm="SHA256")["UploadId"]}
    part = s3.upload_part_copy(**upload, PartNumber=1, CopySource={"Bucket": "bkt", "Key": "k"})["CopyPartResult"]
    parts = {"Parts": [{"PartNumber": 1, "ETag": part["ETag"], "ChecksumSHA256": part["ChecksumSHA256"]}]}
    whole = sha256(hashlib.sha256(b"abc").digest())
    with story.then("the copied part names its checksum"):
        assert part["ChecksumSHA256"] == sha256(b"abc")
    with story.when("it is completed with another checksum for the part") as wrong_part:
        s3.complete_multipart_upload(**upload, MultipartUpload={"Parts": [{**parts["Parts"][0], "ChecksumSHA256": sha256(b"x")}]})
    with story.then("it fails with InvalidPart"):
        assert wrong_part.raised(botocore.exceptions.ClientError, match="InvalidPart")
    with story.when("it is completed with another checksum for the object") as wrong_whole:
        s3.complete_multipart_upload(**upload, MultipartUpload=parts, ChecksumSHA256=sha256(b"x") + "-1")
    with story.then("it fails with BadDigest"):
        assert wrong_whole.raised(botocore.exceptions.ClientError, match="BadDigest")
    with story.when("it is completed with the right ones") as right:
        right.value = s3.complete_multipart_upload(**upload, MultipartUpload=parts, ChecksumSHA256=whole + "-1")
    with story.then("the object exists with that checksum"):
        assert right.value["ChecksumSHA256"] == whole + "-1"
        assert s3.get_object(Bucket="bkt", Key="big")["Body"].read() == b"abc"
