# Errors

The simulator raises what botocore raises for real S3: a `botocore.exceptions.ClientError`, or the modeled subclass
when S3 names one (`NoSuchKey`, `NoSuchBucket`, `NoSuchUpload`, `BucketAlreadyOwnedByYou`, ...).

## Catching them

```python
import boto3
from botocore.exceptions import ClientError
from s3_simulator import Simulator

with Simulator():
    s3 = boto3.client("s3", region_name="us-east-1", aws_access_key_id="test", aws_secret_access_key="test")
    s3.create_bucket(Bucket="demo")
    try:
        s3.get_object(Bucket="demo", Key="missing")
    except s3.exceptions.NoSuchKey as e:                       # modeled
        assert e.response["ResponseMetadata"]["HTTPStatusCode"] == 404
    try:
        s3.head_object(Bucket="demo", Key="missing")
    except ClientError as e:                                   # HEAD has no body: the code is the status
        assert e.response["Error"]["Code"] == "404"
```

## The ones tests meet most

| Situation | Code | Status |
|---|---|---|
| key or bucket missing (GET, PUT, LIST) | `NoSuchKey`, `NoSuchBucket` | 404 |
| key or bucket missing (HEAD) | `404` | 404 |
| a condition did not hold (`IfMatch`, `IfNoneMatch="*"` on put, ...) | `PreconditionFailed` | 412 |
| create a bucket you already have | `BucketAlreadyOwnedByYou` | 409 |
| delete a bucket that still has objects | `BucketNotEmpty` | 409 |
| a bucket name S3 does not accept | `InvalidBucketName` (reserved suffixes: `AccessDenied`) | 400 (403) |
| an ACL on a `BucketOwnerEnforced` bucket | `AccessControlListNotSupported` | 400 |
| a public ACL with Block Public Access on | `AccessDenied` | 403 |
| `ExpectedBucketOwner` is another account | `AccessDenied` (`403` on HEAD) | 403 |
| read a `GLACIER` / `DEEP_ARCHIVE` object | `InvalidObjectState` | 403 |
| a wrong `ContentMD5` or checksum | `BadDigest` | 400 |
| a part under 5 MB that is not the last | `EntityTooSmall` (at completion) | 400 |
| `create_bucket` without `CreateBucketConfiguration` from a client outside us-east-1 | `IllegalLocationConstraintException` | 400 |
| more than 1000 keys in one `DeleteObjects` | `MalformedXML` | 400 |
| a presigned URL used without a header it was signed with | `SignatureDoesNotMatch` (HTTP) | 403 |

`DeleteObjects` does not raise for a key it could not delete: check its `Errors` list.

## Errors the simulator cannot produce by itself

Throttling (`SlowDown`), internal errors and timeouts never happen in memory. `sim.fail_next(...)` makes the next
call fail with any code: see [recipes](recipes.md#throttling-and-other-failures-your-code-must-handle).

## `NotSimulated`

An operation outside the [reference](reference.md), or an option listed in the [limits](limits.md#not-simulated),
raises `s3_simulator.NotSimulated` (a `NotImplementedError`), naming it. It is not a `ClientError`: a test that hits it shows a gap of the simulator, not of your code.
