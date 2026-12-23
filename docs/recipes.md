# Recipes

Short, complete examples. Each block runs in the test suite (`tests/test_docs.py`). They start the same way:

```python
import boto3
from s3_simulator import Simulator

def client():
    return boto3.client("s3", region_name="us-east-1", aws_access_key_id="test", aws_secret_access_key="test")
```

The blocks below assume that one.

## Presigned URLs

A URL from `generate_presigned_url` is fetched over HTTP, outside boto3, so the simulator cannot see it by itself.
Hand the request to `sim.http(method, url, body, headers)`, or mount `sim.requests_adapter()` on the `requests`
session your code uses:

```python
import requests

with Simulator() as sim:
    s3 = client()
    s3.create_bucket(Bucket="uploads")
    put_url = s3.generate_presigned_url("put_object", Params={"Bucket": "uploads", "Key": "photo.jpg"}, ExpiresIn=60)
    get_url = s3.generate_presigned_url("get_object", Params={"Bucket": "uploads", "Key": "photo.jpg"}, ExpiresIn=60)

    session = requests.Session()
    session.mount("https://", sim.requests_adapter())          # what your code's session would do in the test
    assert session.put(put_url, data=b"jpeg bytes", headers={"Content-Type": "image/jpeg"}).status_code == 200
    got = session.get(get_url)
    assert got.status_code == 200 and got.content == b"jpeg bytes" and got.headers["Content-Type"] == "image/jpeg"

    sim.clock.advance(61)                                      # the URL expires on the simulator's clock
    expired = sim.http("GET", get_url)
    assert expired.status == 403 and b"<Code>AccessDenied</Code>" in expired.body   # "Request has expired"
```

GET, PUT, HEAD and DELETE of an object are answered as recorded on real S3: a missing key is a 404 `NoSuchKey`
body, `response-content-type` overrides apply, and a body uploaded without a checksum gets S3's default CRC64NVME.
The signature is not checked. `generate_presigned_post` (browser form uploads) is not simulated.

## Optimistic locking with conditional writes

```python
with Simulator():
    s3 = client()
    s3.create_bucket(Bucket="state")
    first = s3.put_object(Bucket="state", Key="lock", Body=b"v1", IfNoneMatch="*")     # create only if absent
    try:
        s3.put_object(Bucket="state", Key="lock", Body=b"other", IfNoneMatch="*")
    except s3.exceptions.ClientError as e:
        assert e.response["Error"]["Code"] == "PreconditionFailed"
    s3.put_object(Bucket="state", Key="lock", Body=b"v2", IfMatch=first["ETag"])      # replace only if unchanged
    try:
        s3.put_object(Bucket="state", Key="lock", Body=b"v3", IfMatch=first["ETag"])  # stale ETag
    except s3.exceptions.ClientError as e:
        assert e.response["Error"]["Code"] == "PreconditionFailed"
```

## ACLs on buckets made today

New buckets have `ObjectOwnership=BucketOwnerEnforced` and Block Public Access on, so most ACLs are refused.
Code that still sends `ACL="public-read"` (an old `django-storages` default, for example) fails the same way here:

```python
with Simulator():
    s3 = client()
    s3.create_bucket(Bucket="media")
    s3.put_object(Bucket="media", Key="ok.txt", Body=b"x", ACL="bucket-owner-full-control")   # allowed
    try:
        s3.put_object(Bucket="media", Key="pub.txt", Body=b"x", ACL="public-read")
    except s3.exceptions.ClientError as e:
        assert e.response["Error"]["Code"] == "AccessControlListNotSupported"
    grants = s3.get_object_acl(Bucket="media", Key="ok.txt")["Grants"]
    assert [g["Permission"] for g in grants] == ["FULL_CONTROL"]

    s3.create_bucket(Bucket="legacy", ObjectOwnership="ObjectWriter")    # ACLs on, public ones still blocked
    s3.put_bucket_acl(Bucket="legacy", ACL="log-delivery-write")
    try:
        s3.put_object(Bucket="legacy", Key="pub.txt", Body=b"x", ACL="public-read")
    except s3.exceptions.ClientError as e:
        assert e.response["Error"]["Code"] == "AccessDenied"           # "public ACLs are prevented ..."
```

## Versions and rollback

```python
with Simulator():
    s3 = client()
    s3.create_bucket(Bucket="docs")
    s3.put_bucket_versioning(Bucket="docs", VersioningConfiguration={"Status": "Enabled"})
    v1 = s3.put_object(Bucket="docs", Key="page", Body=b"one")["VersionId"]
    s3.put_object(Bucket="docs", Key="page", Body=b"two")
    s3.copy_object(Bucket="docs", Key="page", CopySource={"Bucket": "docs", "Key": "page", "VersionId": v1})
    assert s3.get_object(Bucket="docs", Key="page")["Body"].read() == b"one"
    s3.delete_object(Bucket="docs", Key="page")                       # a delete marker
    versions = s3.list_object_versions(Bucket="docs", Prefix="page")
    assert len(versions["Versions"]) == 3 and len(versions["DeleteMarkers"]) == 1
```

## A multipart upload by hand

```python
with Simulator():
    s3 = client()
    s3.create_bucket(Bucket="big")
    up = s3.create_multipart_upload(Bucket="big", Key="video")["UploadId"]
    part1 = s3.upload_part(Bucket="big", Key="video", UploadId=up, PartNumber=1, Body=b"a" * 5 * 1024 * 1024)
    part2 = s3.upload_part(Bucket="big", Key="video", UploadId=up, PartNumber=2, Body=b"b")
    done = s3.complete_multipart_upload(Bucket="big", Key="video", UploadId=up, MultipartUpload={"Parts": [
        {"PartNumber": 1, "ETag": part1["ETag"]}, {"PartNumber": 2, "ETag": part2["ETag"]}]})
    assert done["ETag"].endswith('-2"')                                # the md5-of-md5s form, as on S3
```

A part other than the last under 5 MB fails at completion with `EntityTooSmall`, as on S3.

## Listing buckets by prefix

```python
with Simulator():
    s3 = client()
    for name in ("team-a-logs", "team-a-data", "team-b-logs"):
        s3.create_bucket(Bucket=name)
    page = s3.list_buckets(Prefix="team-a-", MaxBuckets=1)
    assert [b["Name"] for b in page["Buckets"]] == ["team-a-data"]
    rest = s3.list_buckets(Prefix="team-a-", MaxBuckets=1, ContinuationToken=page["ContinuationToken"])
    assert [b["Name"] for b in rest["Buckets"]] == ["team-a-logs"] and "ContinuationToken" not in rest
```

## Throttling and other failures your code must handle

```python
with Simulator() as sim:
    s3 = client()
    s3.create_bucket(Bucket="b-1")
    sim.fail_next("PutObject", times=2)                        # 503 SlowDown, twice
    for attempt in range(3):
        try:
            s3.put_object(Bucket="b-1", Key="k", Body=b"x")
            break
        except s3.exceptions.ClientError as e:
            assert e.response["Error"]["Code"] == "SlowDown"
    assert attempt == 2
```

`fail_next(operation="*", code="SlowDown", message=..., status=503, times=1)` takes any code; modeled codes raise
their modeled exception. botocore does not retry these (they never reach its HTTP layer), so the test sees each one.

## A bucket owned by someone else

```python
with Simulator():
    s3 = client()
    s3.create_bucket(Bucket="shared")
    try:
        s3.get_object(Bucket="shared", Key="k", ExpectedBucketOwner="111122223333")
    except s3.exceptions.ClientError as e:
        assert e.response["Error"]["Code"] == "AccessDenied"     # checked before the key
```

The simulated account is `123456789012`: that value passes, any other 12-digit account is `AccessDenied`, and a
value that is not 12 digits is `InvalidBucketOwnerAWSAccountID`, as recorded.

## React to an upload

A bucket can tell a queue, a topic or a function about its objects. A plain function is enough to test the wiring:

```python
seen = []
with Simulator(lambda_={"resize": lambda event, context: seen.append(event)}):
    s3 = client()
    s3.create_bucket(Bucket="photos")
    s3.put_bucket_notification_configuration(Bucket="photos", NotificationConfiguration={
        "LambdaFunctionConfigurations": [{
            "LambdaFunctionArn": "arn:aws:lambda:us-east-1:123456789012:function:resize",
            "Events": ["s3:ObjectCreated:*"],
            "Filter": {"Key": {"FilterRules": [{"Name": "suffix", "Value": ".jpg"}]}}}]})
    s3.put_object(Bucket="photos", Key="cat.jpg", Body=b"...")
    assert seen[0]["Records"][0]["s3"]["object"]["key"] == "cat.jpg"
```

With `Simulator(sqs=queues)`, where `queues` is a started aws-sqs-simulator `Simulator`, the message arrives in that queue; the
same goes for `sns=` and `lambda_=`. `sim.notifications` holds every message, with or without a receiver.
