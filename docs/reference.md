# Reference

## `Simulator`

```python
Simulator(clock=None)
```

| Member | Meaning |
|---|---|
| `clock` | A function returning a timezone-aware `datetime`; used for `LastModified` and `Initiated`. Default: the current time |
| `start()` / `stop()` | Begin and end serving S3 calls; also `with Simulator():` |
| `calls` | The calls served so far: `[(operation name, parameters), ...]` |
| `engine` | The in-memory state (`engine.buckets`), for assertions in tests |

Only the `s3` service is served. Other services' clients are not touched.

## Operations

| Area | Operations |
|---|---|
| Buckets | `CreateBucket`, `DeleteBucket`, `HeadBucket`, `GetBucketLocation` |
| Objects | `PutObject`, `GetObject`, `HeadObject`, `DeleteObject`, `DeleteObjects`, `CopyObject` |
| Listing | `ListObjectsV2`, `ListObjects`, `ListObjectVersions` |
| Multipart | `CreateMultipartUpload`, `UploadPart`, `UploadPartCopy`, `CompleteMultipartUpload`, `AbortMultipartUpload`, `ListParts`, `ListMultipartUploads` |
| Versioning | `PutBucketVersioning`, `GetBucketVersioning` |
| Tagging | `PutObjectTagging`, `GetObjectTagging`, `DeleteObjectTagging`, `PutBucketTagging`, `GetBucketTagging`, `DeleteBucketTagging` |
| Bucket configuration | `PutBucketPolicy`, `GetBucketPolicy`, `DeleteBucketPolicy`, `PutBucketCors`, `GetBucketCors`, `DeleteBucketCors`, `PutBucketLifecycleConfiguration`, `GetBucketLifecycleConfiguration`, `DeleteBucketLifecycle`, `PutBucketEncryption`, `GetBucketEncryption`, `DeleteBucketEncryption`, `PutPublicAccessBlock`, `GetPublicAccessBlock`, `DeletePublicAccessBlock`, `PutBucketOwnershipControls`, `GetBucketOwnershipControls`, `DeleteBucketOwnershipControls` (stored and returned as recorded; policies and CORS rules are not enforced) |

Any other operation raises `NotSimulated`.

## Behaviour covered inside those operations

| Behaviour | Notes |
|---|---|
| Versioning | never enabled, Enabled, Suspended; the `null` version; delete markers; deleting versions and markers |
| Conditional requests | `IfMatch`, `IfNoneMatch` on get and head; `IfNoneMatch="*"` on put; `CopySourceIfMatch`, `CopySourceIfNoneMatch` |
| Ranges and parts | `bytes=a-b`, `bytes=a-`, `bytes=-n`, with real S3's rules for ranges it ignores; `PartNumber` on get and head, for multipart and ordinary objects |
| Checksums | CRC32 (the SDK default), SHA1, SHA256, CRC64NVME for multipart objects; wrong and malformed values rejected |
| Content-MD5 | wrong and malformed values rejected |
| Metadata and headers | keys lower-cased, values trimmed, the 2 KB limit, `Cache-Control` and the other content headers, `Response*` overrides |
| Listing | prefix, delimiter, common prefixes, paging tokens, `StartAfter`, `EncodingType=url`, key and version markers |
| Multipart | part numbers, the 5 MB rule, part order, ETags of the form `md5-N`, listing with markers, completing twice |
| Tagging | the 10-tag limit, key and value rules, the `aws:` prefix, tags given as a header string |
| Storage classes | stored and returned; `GLACIER` and `DEEP_ARCHIVE` objects cannot be read or copied |

## Errors

Errors are raised by botocore as `ClientError` (or the modeled subclass such as `NoSuchKey`), with the error code,
message and HTTP status real S3 returned for the same call. A `HEAD` call has no error body on real S3, so its code
is the status (`"404"`), as with real S3.
