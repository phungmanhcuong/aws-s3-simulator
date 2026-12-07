# Getting started

Every Python block on this page runs in the test suite (`tests/test_docs.py`), so it works as copied.

## 1. Install

```bash
pip install "aws-s3-simulator @ git+https://github.com/phungmanhcuong/aws-s3-simulator@v0.3.0"
```

Pin a tag so CI runs the same version every time. The package is not on PyPI yet. Python 3.10+; the only
dependency is `boto3`.

## 2. Turn it on around your code

```python
import boto3
from s3_simulator import Simulator

with Simulator() as sim:
    s3 = boto3.client("s3", region_name="us-east-1", aws_access_key_id="test", aws_secret_access_key="test")
    s3.create_bucket(Bucket="demo")
    s3.put_object(Bucket="demo", Key="a.txt", Body=b"hello")
    print(s3.get_object(Bucket="demo", Key="a.txt")["Body"].read())
```

Inside the block every boto3 and botocore S3 client in the process is answered from memory, including clients that
were created before the block. Outside it, clients talk to AWS again. `Simulator().start()` and `.stop()` do the same
without a `with` block.

Why the dummy credentials and region: botocore looks for both before it builds a request, and the simulator answers
only after that. Any values work; nothing is sent.

## 3. pytest

Installing the package registers two fixtures (a `pytest11` entry point; nothing to import):

| Fixture | What it is |
|---|---|
| `s3_simulator` | a started `Simulator`, stopped after the test; `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` and `AWS_DEFAULT_REGION` (us-east-1) are set to dummy values for the test |
| `s3_client` | a boto3 S3 client in us-east-1, answered by `s3_simulator` |

```python
import csv
import io

import boto3


def store_report(bucket, rows):
    """The code under test: it makes its own client."""
    out = io.StringIO()
    csv.writer(out).writerows(rows)
    boto3.client("s3").put_object(Bucket=bucket, Key="latest.csv", Body=out.getvalue().encode(),
                                  ContentType="text/csv")


def test_report_is_stored(s3_client, s3_simulator):
    s3_client.create_bucket(Bucket="reports")
    store_report("reports", [["day", "total"], ["mon", "3"]])
    head = s3_client.head_object(Bucket="reports", Key="latest.csv")
    assert head["ContentType"] == "text/csv"
    assert [name for name, _ in s3_simulator.calls] == ["CreateBucket", "PutObject", "HeadObject"]
```

Each `Simulator()` starts empty, so tests do not see each other's buckets. Within one test, `s3_simulator.reset()`
starts over.

## 4. Everything boto3 offers on top works

```python
import io

import boto3
import pytest
from s3_simulator import Simulator

with Simulator():
    s3 = boto3.client("s3", region_name="us-east-1", aws_access_key_id="test", aws_secret_access_key="test")
    s3.create_bucket(Bucket="demo")
    s3.upload_fileobj(io.BytesIO(b"x" * 1024), "demo", "2026/big.bin")          # the transfer manager
    pages = s3.get_paginator("list_objects_v2").paginate(Bucket="demo", Prefix="2026/")
    assert [o["Key"] for page in pages for o in page["Contents"]] == ["2026/big.bin"]
    bucket = boto3.resource("s3", region_name="us-east-1", aws_access_key_id="test",
                            aws_secret_access_key="test").Bucket("demo")           # the resource layer
    assert [o.key for o in bucket.objects.all()] == ["2026/big.bin"]
    with pytest.raises(s3.exceptions.NoSuchKey):                                   # modeled exceptions
        s3.get_object(Bucket="demo", Key="missing")
```

## 5. Time

`sim.clock` is a `Clock`: the current time plus what you add with `advance(seconds)`. It gives `LastModified`,
upload times, and decides when a presigned URL has expired. `Simulator(clock=...)` also takes any function that
returns an aware `datetime`, for a fixed time.

```python
import datetime

import boto3
from s3_simulator import Simulator

frozen = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
with Simulator(clock=lambda: frozen):
    s3 = boto3.client("s3", region_name="us-east-1", aws_access_key_id="test", aws_secret_access_key="test")
    s3.create_bucket(Bucket="demo")
    s3.put_object(Bucket="demo", Key="a", Body=b"")
    assert s3.head_object(Bucket="demo", Key="a")["LastModified"] == frozen
```

## 6. What is outside

A call the simulator does not cover raises `s3_simulator.NotSimulated` naming the operation, so a test never passes
on an invented answer. The list is in [limits](limits.md).

## Next

- Presigned URLs, ACLs, conditional writes, multipart, versions: [recipes](recipes.md).
- Coming from moto or LocalStack: [migrating](migrating.md).
- The operations and their options: [reference](reference.md). Errors: [errors](errors.md). Questions: [FAQ](faq.md).
- How close it is to real S3: [comparison](comparison.md).
