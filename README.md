<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-dark.svg">
    <img alt="aws-s3-simulator" src="docs/assets/logo-light.svg" width="380">
  </picture>
</p>

<p align="center"><em>Amazon S3 in memory for boto3, with the responses and errors of real S3: every behaviour is checked against recordings of the real service.</em></p>

<p align="center">
  <a href="https://github.com/phungmanhcuong/aws-s3-simulator/actions/workflows/tests.yml"><img src="https://github.com/phungmanhcuong/aws-s3-simulator/actions/workflows/tests.yml/badge.svg" alt="tests"></a>
  <img src="https://img.shields.io/badge/python-3.10%20%7C%203.13%20%7C%203.14-3776AB?logo=python&logoColor=white" alt="Python 3.10 | 3.13 | 3.14">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-blue" alt="License: Apache-2.0"></a>
  <a href="https://github.com/astral-sh/ruff"><img src="https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json" alt="Ruff"></a>
</p>

---

aws-s3-simulator keeps buckets, objects, versions and multipart uploads in memory and answers the boto3 calls your
code already makes. No server, no Docker, no network. What it returns was not written from the documentation: each
response field, status code, error code and message was copied from what real Amazon S3 returned for the same calls,
and those recordings are the test suite.

## Highlights

| | |
|---|---|
| 🪣 **boto3 unchanged** | Clients, the resource layer, paginators, `upload_fileobj`, modeled exceptions; clients made before the simulator started are served too |
| 🎯 **Recorded from real S3** | Scenarios run on real Amazon S3, kept as fixtures; the tests replay every one |
| 🧪 **Edge cases included** | Versioning with the `null` version and delete markers, multipart rules, conditional requests, ranges, tag and metadata limits, checksums |
| 🔗 **Presigned URLs** | `sim.http()` and a `requests` adapter answer them as S3 does, with expiry on a clock you move |
| 🚫 **No silent guesses** | An operation outside its scope raises `NotSimulated` with the operation's name |
| ⚡ **In process** | A test starts in microseconds: no container to pull, no port to wait for |

## Installation

```bash
pip install "aws-s3-simulator @ git+https://github.com/phungmanhcuong/aws-s3-simulator@v0.5.0"
```

Python 3.10+. The only dependency is `boto3`.

## A 30-second example

<!-- file: examples/quickstart.py -->
```python
import boto3

from s3_simulator import Simulator

with Simulator():                                  # every boto3 S3 client in the process now talks to memory
    s3 = boto3.client("s3", region_name="ap-southeast-1", aws_access_key_id="test", aws_secret_access_key="test")
    s3.create_bucket(Bucket="reports", CreateBucketConfiguration={"LocationConstraint": "ap-southeast-1"})
    s3.put_bucket_versioning(Bucket="reports", VersioningConfiguration={"Status": "Enabled"})
    s3.put_object(Bucket="reports", Key="2026/q1.csv", Body=b"a,b\n1,2\n", ContentType="text/csv")
    s3.put_object(Bucket="reports", Key="2026/q1.csv", Body=b"a,b\n3,4\n", ContentType="text/csv")
    s3.delete_object(Bucket="reports", Key="2026/q1.csv")

    listing = s3.list_objects_v2(Bucket="reports")
    versions = s3.list_object_versions(Bucket="reports")
    print("visible objects:", listing["KeyCount"])
    print("versions:", len(versions["Versions"]), "delete markers:", len(versions["DeleteMarkers"]))
    try:
        s3.get_object(Bucket="reports", Key="2026/q1.csv")
    except s3.exceptions.NoSuchKey as e:
        print("get:", e.response["Error"]["Code"], e.response["ResponseMetadata"]["HTTPStatusCode"])
    first = versions["Versions"][-1]["VersionId"]
    print("first version:", s3.get_object(Bucket="reports", Key="2026/q1.csv", VersionId=first)["Body"].read())
```

<!-- output: examples/quickstart.py -->
```text
visible objects: 0
versions: 2 delete markers: 1
get: NoSuchKey 404
first version: b'a,b\n1,2\n'
```

In pytest the fixtures come with the package:

```python
def test_upload(s3_client, s3_simulator):
    s3_client.create_bucket(Bucket="uploads")
    s3_client.put_object(Bucket="uploads", Key="a.txt", Body=b"x")
    assert [name for name, _ in s3_simulator.calls] == ["CreateBucket", "PutObject"]
```

## How it works

```mermaid
flowchart LR
    C["your code"] -->|"boto3 call"| B["botocore<br/>validates and serializes"]
    B -->|"before-call event"| H{{"simulator hook"}}
    H --> E[("engine<br/>buckets · versions · uploads")]
    E -->|"status + parsed response"| B
    B -->|"response or modeled exception"| C
    R[("recordings of real S3<br/>tests/fixtures/real")] -. "replayed by the tests" .-> E
```

botocore still validates parameters, adds and decodes `EncodingType=url`, runs the resource layer and raises modeled
exceptions; the simulator only supplies what S3 would have answered. Details: [how it works](docs/how-it-works.md).

## How close is it to real S3?

The same scenarios, run on real S3 and on each emulator ([method and every number](docs/comparison.md)):

<!-- scores -->
Held-out scenarios (40 scenarios, 415 calls; the engine was frozen before they were written and not changed after):

| | aws-s3-simulator | moto 5.2 | LocalStack 3.8.1 |
|---|---|---|---|
| Scenarios that agree with real S3 | 36 of 40 | 0 of 40 | 0 of 40 |
| Calls with the same outcome (success, or the same error) | 98.1% | 93.7% | 85.5% |
| Calls with the same response fields and values | 96.9% | 26.0% | 36.4% |
<!-- /scores -->

> [!NOTE]
> The held-out numbers are the ones to expect on calls nobody has recorded yet. The numbers on the scenarios the
> engine was developed and corrected on, and every difference, are in the [comparison](docs/comparison.md).

## Documentation

| Guide | What is in it |
|---|---|
| [Getting started](docs/getting-started.md) | Install, pytest fixtures, clients and resources, time |
| [Recipes](docs/recipes.md) | Presigned URLs, conditional writes, ACLs, versions, multipart, listing buckets, throttling |
| [A pipeline with other simulators](https://github.com/phungmanhcuong/aws-lambda-simulator/blob/main/docs/recipes.md#a-pipeline-upload-queue-function-table) | An S3 upload, an SQS queue, a Lambda function and a DynamoDB table in one test |
| [Migrating](docs/migrating.md) | From moto or LocalStack; using it next to moto |
| [Reference](docs/reference.md) | The operations, `Simulator`, presigned URLs, behaviour covered |
| [Errors](docs/errors.md) | Which code and status for which situation; `NotSimulated` |
| [FAQ](docs/faq.md) | aioboto3 and s3fs, presigned URLs with requests, threads, xdist, bucket names |
| [How it works](docs/how-it-works.md) | The botocore hook, the engine, how recordings become tests |
| [Comparison](docs/comparison.md) | Agreement with real S3, next to moto and LocalStack |
| [Real S3 findings](docs/real-s3-findings.md) | Behaviours of real S3 that surprised the first version of the engine |
| [Limits](docs/limits.md) | What is not simulated |
| [Stories](docs/stories.md) | Every test, as Given / When / Then: what the simulator is checked to do |
| [Related projects](docs/related.md) | moto, LocalStack, MinIO and others, and what their issue trackers showed |

## Contributing

Issues and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md) for the setup, the tests and how a new
behaviour gets recorded. Changes are listed in [CHANGELOG.md](CHANGELOG.md).

## License

[Apache-2.0](LICENSE). Not affiliated with Amazon Web Services. "Amazon S3" is a trademark of Amazon.com, Inc. or its
affiliates; see [NOTICE](NOTICE).
