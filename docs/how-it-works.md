# How it works

## The hook

botocore emits a `before-call` event after it has validated the parameters and built the request. A handler that
returns a response is used instead of sending the request. The simulator registers such a handler on every S3
client the first time the client makes a call.

```mermaid
sequenceDiagram
    autonumber
    participant Code as your code
    participant Boto as botocore client
    participant Sim as simulator
    Code->>Boto: s3.get_object(Bucket=..., Key=...)
    Boto->>Boto: validate parameters against the S3 model
    Boto->>Sim: before-parameter-build (the simulator keeps the parameters)
    Boto->>Boto: serialize the request (headers, checksum settings)
    Boto->>Sim: before-call
    Sim->>Sim: engine.call("GetObject", parameters)
    Sim-->>Boto: (HTTP status, parsed response)
    Boto->>Boto: after-call handlers (decode url-encoded keys, resource layer)
    Boto-->>Code: response, or ClientError / NoSuchKey
```

What botocore still does, so code behaves as against AWS:

| Step | Effect |
|---|---|
| Parameter validation | A wrong type or a missing required parameter raises `ParamValidationError` |
| Its own S3 handlers | `EncodingType=url` is added to list calls and the keys decoded again; `ChecksumMode` is set on `GetObject` |
| Error handling | A status of 300 or more becomes `ClientError`, or the modeled exception for the code |
| Higher layers | Paginators, waiters, the transfer manager and `boto3.resource` sit on top of the client calls |

## The engine

`s3_simulator/engine.py` holds buckets, each with its versioning state, tags, keys and multipart uploads. A key is a
list of versions, oldest first; the last one is the current version, which may be a delete marker. Every operation is
one method, `op_<OperationName>`, that returns the HTTP status and the parsed response or raises `S3Error`.

## Presigned URLs

A presigned URL is made by botocore without a call, and fetched by an HTTP client the simulator does not hook.
`Simulator.http()` parses the URL (bucket, key, query), checks the expiry on the clock, and runs the operation the
method names through the same engine, then shapes the answer as S3's HTTP response. Recorded on real S3 with the
same scenario steps (`presign`, then `http`), so the HTTP answers are checked like any other call.

## From real S3 to tests

1. A **scenario** is data: a list of operations with their parameters (`tests/fixtures/scenarios`). Later steps can
   use values from earlier responses (`"${2.ETag}"`).
2. The scenario is run once against **real Amazon S3** and the responses are recorded (`tests/fixtures/real`), with
   bucket names replaced by placeholders, dates by `<date>`, version ids, upload ids and continuation tokens by
   numbered symbols, and owner and account ids removed.
3. `tests/test_real.py` runs every scenario in a fresh simulator, masks the result the same way and compares it with
   the recording, call by call.

Scenario files named `gemini_*` were written by Google Gemini, asked for cases an emulator is likely to get wrong.
Each such file was scored once before the engine was changed for it; those first-run numbers are in the
[comparison](comparison.md).

## Layout of the code

```text
s3_simulator/
  hook.py           the botocore hook and the Simulator class (http, reset, fail_next)
  engine.py         the S3 engine: buckets, objects, versions, multipart, listing, checksums, the Clock
  config.py         bucket configurations: policy, CORS, lifecycle, encryption, public access block, ownership
  acl.py            ACLs, ListBuckets, bucket names, ExpectedBucketOwner
  presigned.py      presigned URLs: Simulator.http() and the requests adapter
  pytest_plugin.py  the s3_simulator and s3_client fixtures (pytest11 entry point)
tests/
  fixtures/scenarios/   the scenarios
  fixtures/real/        what real S3 answered
  simlab.py             scenario runner, masking, comparison
  test_real.py          replay against the recordings
  test_api.py           boto3 layers, isolation, refusals
tools/           generate the docs, compare moto with the recordings
```
