# Reference

## `Simulator`

```python
Simulator(clock=None, sqs=None, sns=None, lambda_=None)
```

| Member | Meaning |
|---|---|
| `clock` | A `Clock` (call it for the time; `advance(seconds)` moves it), or the function returning an aware `datetime` you passed. Gives `LastModified`, `Initiated`, bucket creation dates, and presigned-URL expiry |
| `sqs`, `sns`, `lambda_` | Who receives the buckets' event notifications: a started simulator of that service, a boto3 client, or for `lambda_` a dict `{function name or ARN: callable(event, context)}` |
| `notifications` | Every notification sent so far, also without a receiver: `destination`, `event`, `key`, `body`, `json` |
| `start()` / `stop()` | Begin and end serving S3 calls; also `with Simulator():` |
| `calls` | The calls served so far: `[(operation name, parameters), ...]`, presigned requests included |
| `http(method, url, body=None, headers=None)` | Answer an HTTP request for a presigned URL: `HttpResponse(status, headers, body)`. See below |
| `requests_adapter()` | A `requests` transport adapter that sends every request to `http()` |
| `reset()` | Drop every bucket, object, upload, notification, pending `fail_next` and recorded call; keep the clock and the receivers |
| `fail_next(operation="*", code="SlowDown", message=..., status=503, times=1)` | Make the next call of that operation (any, with `"*"`) fail with this error, before it reaches a bucket |
| `engine` | The in-memory state (`engine.buckets`); internal, may change between versions |

Only the `s3` service is served. Other services' clients are not touched. The account is `123456789012`.

Public names: `from s3_simulator import Simulator, Clock, HttpResponse, NotSimulated, S3Error`.

### Presigned URLs

`http()` takes a URL made by `generate_presigned_url` for `get_object`, `put_object`, `head_object` or
`delete_object`, virtual-hosted or path-style, SigV4 or SigV2. It checks the expiry (`X-Amz-Date` +
`X-Amz-Expires`, or `Expires`) on the simulator's clock, then answers as the operation would: status, `ETag`,
`Content-Type`, `Content-Length`, the body, and S3's XML error body (`<Code>`, `<Message>`) on failure (none on
HEAD). `response-*` query parameters apply; `If-Match`, `If-None-Match`, `If-(Un)Modified-Since`, `Range` (206, 416),
`x-amz-expected-bucket-owner` and encryption headers are read as the operation's parameters; a PUT reads
`Content-Type` and `x-amz-meta-*`. A SigV4 signature is computed again with the secret of the URL's access key when
the simulator knows it (from a client it answered, or the default credential chain), so another HTTP method or a
changed signed header is `SignatureDoesNotMatch`, as on S3; an unknown key is accepted. `X-Amz-Expires` must be 0 to
604800. A URL without a signature is anonymous: `AccessDenied`. Other methods, and URLs without a key, raise
`NotSimulated`.

botocore dates a presigned URL with the wall clock, and `http()` checks it against the simulator's clock: after
`sim.clock.advance(7200)`, a URL made afterwards with `ExpiresIn=3600` reads as expired. Make URLs before moving the
clock, or move it less than their lifetime. `fail_next` applies to presigned requests too.

### pytest fixtures

Registered by the `pytest11` entry point: `s3_simulator` (a started `Simulator`, with dummy AWS credentials and
region us-east-1 in the environment for the test) and `s3_client` (a boto3 client answered by it).

## Operations

| Area | Operations |
|---|---|
| Buckets | `CreateBucket`, `DeleteBucket`, `HeadBucket`, `GetBucketLocation`, `ListBuckets` |
| Objects | `PutObject`, `GetObject`, `HeadObject`, `DeleteObject`, `DeleteObjects`, `CopyObject` |
| Listing | `ListObjectsV2`, `ListObjects`, `ListObjectVersions` |
| Multipart | `CreateMultipartUpload`, `UploadPart`, `UploadPartCopy`, `CompleteMultipartUpload`, `AbortMultipartUpload`, `ListParts`, `ListMultipartUploads` |
| Versioning | `PutBucketVersioning`, `GetBucketVersioning` |
| ACLs | `GetBucketAcl`, `PutBucketAcl`, `GetObjectAcl`, `PutObjectAcl` (canned ACLs; explicit grants raise `NotSimulated`) |
| Tagging | `PutObjectTagging`, `GetObjectTagging`, `DeleteObjectTagging`, `PutBucketTagging`, `GetBucketTagging`, `DeleteBucketTagging` |
| Event notifications | `PutBucketNotificationConfiguration`, `GetBucketNotificationConfiguration` (objects created and removed; see [notifications](recipes.md#react-to-an-upload)) |
| Bucket configuration | `PutBucketPolicy`, `GetBucketPolicy`, `DeleteBucketPolicy`, `PutBucketCors`, `GetBucketCors`, `DeleteBucketCors`, `PutBucketLifecycleConfiguration`, `GetBucketLifecycleConfiguration`, `DeleteBucketLifecycle`, `PutBucketEncryption`, `GetBucketEncryption`, `DeleteBucketEncryption`, `PutPublicAccessBlock`, `GetPublicAccessBlock`, `DeletePublicAccessBlock`, `PutBucketOwnershipControls`, `GetBucketOwnershipControls`, `DeleteBucketOwnershipControls` (stored and returned as recorded; policies and CORS rules are not enforced) |

Any other operation raises `NotSimulated`.

## Behaviour covered inside those operations

| Behaviour | Notes |
|---|---|
| Versioning | never enabled, Enabled, Suspended; the `null` version; delete markers; deleting versions and markers |
| Conditional requests | `IfMatch`, `IfNoneMatch`, `IfModifiedSince`, `IfUnmodifiedSince` on get and head; `IfNoneMatch="*"` and `IfMatch` on put, copy and multipart completion; `IfMatch` on delete; `CopySourceIfMatch`, `CopySourceIfNoneMatch` |
| Ranges and parts | `bytes=a-b`, `bytes=a-`, `bytes=-n`, with real S3's rules for ranges it ignores; `PartNumber` on get and head, for multipart and ordinary objects |
| Checksums | CRC32 (the SDK default), CRC32C, SHA1, SHA256, CRC64NVME (S3's default when none is sent), full-object and composite multipart checksums; wrong and malformed values rejected |
| Content-MD5 | wrong and malformed values rejected |
| Metadata and headers | keys lower-cased, values trimmed, the 2 KB limit, `Cache-Control` and the other content headers, `Response*` overrides |
| Listing | prefix, delimiter, common prefixes, paging tokens, `StartAfter`, `EncodingType=url`, key and version markers |
| Multipart | part numbers, the 5 MB rule, part order, ETags of the form `md5-N`, listing with markers, completing twice |
| Tagging | the 10-tag limit, key and value rules, the `aws:` prefix, tags given as a header string |
| Storage classes | stored and returned; `GLACIER` and `DEEP_ARCHIVE` objects cannot be read or copied |
| Bucket names | S3's rules for general purpose buckets: `InvalidBucketName`; the reserved suffixes `-s3alias`, `--ol-s3`, `.mrap`, `--table-s3` are `AccessDenied`; `--x-s3` (directory buckets) is `MalformedXML`; `-an` (account-regional namespace) is `MissingNamespaceHeader` |
| ACLs | `ObjectOwnership` (`BucketOwnerEnforced` by default, also on `CreateBucket`) and Block Public Access decide: `AccessControlListNotSupported`, `AccessDenied` for public ACLs, `InvalidBucketAclWithObjectOwnership`; the order of the two checks differs by operation, as recorded |
| `ExpectedBucketOwner` | also `ExpectedSourceBucketOwner` on `CopyObject`; on every operation: another account is `AccessDenied` (`403` on HEAD); a value that is not 12 digits is `InvalidBucketOwnerAWSAccountID` |
| Bucket location | a regional endpoint takes only its own region as `LocationConstraint` (none means us-east-1): otherwise `IllegalLocationConstraintException`; the us-east-1 endpoint takes any other region, refuses `us-east-1` itself (`InvalidLocationConstraint`), and answers 200 to re-creating a bucket you own in us-east-1 |
| SSE-KMS | `ServerSideEncryption="aws:kms"` with the account's `aws/s3` key or `SSEKMSKeyId`, and `BucketKeyEnabled`, returned on put, get and head; the ETag of such an object is not the MD5 of its bytes, as on S3; `SSEKMSKeyId` without `aws:kms` is refused |
| `DeleteObjects` | 1 to 1000 keys (`MalformedXML` otherwise); `ETag` conditions per key, `"*"` included; a condition on a missing key is `NoSuchKey` |
| Multipart checksums | `ChecksumType` needs `ChecksumAlgorithm`; `COMPOSITE` with CRC64NVME and `FULL_OBJECT` with SHA1/SHA256 are refused; part checksums are checked against the bytes |
| `ListBuckets` | `Prefix`, `MaxBuckets` (1 to 10000), `ContinuationToken`, `BucketRegion` (only the client's own region; another is `InvalidArgument`) |

## Errors

Errors are raised by botocore as `ClientError` (or the modeled subclass such as `NoSuchKey`), with the error code,
message and HTTP status real S3 returned for the same call. A `HEAD` call has no error body on real S3, so its code
is the status (`"404"`), as with real S3.

More in [errors](errors.md).
