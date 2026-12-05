# Related projects

Read through the GitHub API on 2026-12-05 before version 0.2.0: what each project is, and what this one took from
its issue tracker. Ideas only; no code was copied.

| Project | Licence | What it is | Fit for a Python unit test |
|---|---|---|---|
| [getmoto/moto](https://github.com/getmoto/moto) | Apache-2.0 | Mocks of many AWS services for boto3, S3 among them | In process, no server; see the [comparison](comparison.md) |
| [adobe/S3Mock](https://github.com/adobe/S3Mock) | Apache-2.0 | An S3 server in Java, as a Docker image or a JUnit extension | A server to start; needs Java or Docker |
| [minio/minio](https://github.com/minio/minio) | AGPL-3.0 | An S3-compatible object store | A server to start; a store of its own, not an emulator of S3's answers |
| [gaul/s3proxy](https://github.com/gaul/s3proxy) | Apache-2.0 | The S3 API in front of other storage backends | A server to start |
| [jamhall/s3rver](https://github.com/jamhall/s3rver) | MIT | A fake S3 server in Node.js | A server to start |
| [localstack/localstack](https://github.com/localstack/localstack) | Apache-2.0 (community image) | A local AWS in a container, S3 among its services | Needs Docker; see the [comparison](comparison.md) |

When a container can run where the tests run, S3Mock, MinIO and LocalStack store real bytes behind a real HTTP
endpoint. This package is for the case where nothing may be installed or started: pure Python inside the test
process, a new empty account per `Simulator()`, and a list of what it does not cover.

## What the issue trackers showed

The issues users discussed most name what an emulator gets wrong first. Each was checked here against real S3:

| Issue (comments) | Here in 0.2.0 |
|---|---|
| S3Mock #2371: conditional writes for `PutObject` (11) | `IfNoneMatch="*"` and `IfMatch` on `PutObject`, `CopyObject` and `CompleteMultipartUpload`, conditional deletes, with the recorded 412 and 409 answers |
| S3Mock #8: a key that looks like a path (12); moto #2054: metadata names not preserved | keys are byte strings with no folder logic; metadata names are lowercased as S3 does |
| S3Mock #2321, #1662: `100-continue` and chunked uploads | not reachable here: requests never leave the process, so there is no HTTP framing to get wrong |
| moto #1513, #7: multipart completion errors | part order, missing parts, the 5 MiB minimum, part checksums, composite and full-object checksums, as recorded |
| moto #5588: errors on versioned buckets | version ids on uploads, copies, deletes and delete markers, as recorded |
| moto #3292: `create_bucket` without a location | the region rules of `CreateBucket` as recorded in ap-southeast-1 |
| moto #2789: ranges on large objects | ranges and part numbers on reads, with the recorded 206 and 416 answers |

## Taken for 0.2.0

From the list above and a Gemini research round, each recorded on real S3 before it was written: bucket policy, CORS,
lifecycle (with the `Expiration` header), default encryption, public access block and ownership controls;
`UploadPartCopy`; date conditions; response header overrides; CRC32C and composite multipart checksums.
