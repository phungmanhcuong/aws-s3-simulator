# Migrating from moto or LocalStack

The simulator answers the same boto3 calls, so the code under test does not change: only the test setup does.
Each block below runs in the test suite.

## From moto

| moto | aws-s3-simulator |
|---|---|
| `@mock_aws` / `with mock_aws():` | `with Simulator() as sim:` or the `s3_simulator` fixture |
| `freezegun` to move `LastModified` or expire a presigned URL | `sim.clock.advance(seconds)`, or `Simulator(clock=...)` |
| `requests.get(presigned_url)` answered by moto's HTTP mock | `sim.http("GET", url)` or `session.mount("https://", sim.requests_adapter())` |
| `s3_backends[account]["global"].buckets[name]` | `sim.engine.buckets[name]` (internal), or plain boto3 calls |
| other AWS services in the same test | keep `mock_aws` for them; see below |

```python
import boto3
from s3_simulator import Simulator

# before: with mock_aws(): ...
with Simulator():
    s3 = boto3.client("s3", region_name="us-east-1", aws_access_key_id="test", aws_secret_access_key="test")
    s3.create_bucket(Bucket="reports")
    s3.put_object(Bucket="reports", Key="a.csv", Body=b"x")
    assert s3.list_objects_v2(Bucket="reports")["KeyCount"] == 1
```

Differences you may notice: errors carry the code, message and status of real S3 (moto's differ on many error
paths, see the [comparison](comparison.md)); a bucket name real S3 refuses is refused; ACLs follow today's defaults
(`BucketOwnerEnforced`), so `ACL="public-read"` fails as it does on AWS; an operation outside the simulator raises
`NotSimulated`.

### moto for the other services

The simulator answers only clients of the `s3` service, before any HTTP layer, so it can sit inside `mock_aws`:

```python
import boto3
from moto import mock_aws
from s3_simulator import Simulator

with mock_aws(), Simulator():
    kw = dict(region_name="us-east-1", aws_access_key_id="test", aws_secret_access_key="test")
    sqs, s3 = boto3.client("sqs", **kw), boto3.client("s3", **kw)
    url = sqs.create_queue(QueueName="uploads")["QueueUrl"]        # moto
    s3.create_bucket(Bucket="uploads")                             # the simulator
    s3.put_object(Bucket="uploads", Key="a.txt", Body=b"x")
    sqs.send_message(QueueUrl=url, MessageBody="s3://uploads/a.txt")
```

## From LocalStack

| LocalStack | aws-s3-simulator |
|---|---|
| `endpoint_url="http://localhost:4566"` on every client | nothing: drop it, start a `Simulator` (a client that keeps it is answered too) |
| path-style addressing settings | not needed |
| a container started before the tests | nothing to start |

## What you lose

The simulator covers S3 only, in one process. A browser, a worker in another process or a non-Python service
cannot reach it: keep LocalStack or MinIO for those tests ([related projects](related.md)).
