# Getting started

## 1. Install

```bash
pip install "aws-s3-simulator @ git+https://github.com/phungmanhcuong/aws-s3-simulator"
```

## 2. Turn it on around your code

```python
import boto3
from s3_simulator import Simulator

with Simulator() as sim:
    s3 = boto3.client("s3", region_name="us-east-1", aws_access_key_id="test", aws_secret_access_key="test")
    s3.create_bucket(Bucket="demo")
    s3.put_object(Bucket="demo", Key="a.txt", Body=b"hello")
```

Inside the block every boto3 and botocore S3 client in the process is answered from memory, including clients that
were created before the block. Outside it, clients talk to AWS again. `Simulator().start()` and `.stop()` do the same
without a `with` block. Fake credentials are enough; nothing is signed or sent.

## 3. A pytest fixture

```python
import boto3
import pytest
from s3_simulator import Simulator

@pytest.fixture()
def s3():
    with Simulator():
        yield boto3.client("s3", region_name="us-east-1", aws_access_key_id="test", aws_secret_access_key="test")

def test_report_is_stored(s3):
    s3.create_bucket(Bucket="reports")
    my_code.store_report(s3, "reports")
    assert s3.head_object(Bucket="reports", Key="latest.csv")["ContentType"] == "text/csv"
```

Each `Simulator()` starts empty, so tests do not see each other's buckets.

## 4. Everything boto3 offers on top works

```python
s3.upload_fileobj(fileobj, "demo", "big.bin")                 # the transfer manager
for page in s3.get_paginator("list_objects_v2").paginate(Bucket="demo", Prefix="2026/"):
    ...
bucket = boto3.resource("s3").Bucket("demo")                  # the resource layer
with pytest.raises(s3.exceptions.NoSuchKey):                  # modeled exceptions
    s3.get_object(Bucket="demo", Key="missing")
```

## 5. Time and inspection

```python
import datetime
frozen = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
with Simulator(clock=lambda: frozen) as sim:                  # LastModified values come from your clock
    ...
    sim.calls                                                 # [(operation name, parameters), ...] in order
    sim.engine.buckets["demo"].keys                           # the stored versions, for assertions
```

## 6. What is outside

A call the simulator does not cover raises `s3_simulator.engine.NotSimulated` naming the operation, so a test never
passes on an invented answer. The list is in [limits](limits.md).

## Next

- The operations and their options: [reference](reference.md).
- How close it is to real S3: [comparison](comparison.md).
