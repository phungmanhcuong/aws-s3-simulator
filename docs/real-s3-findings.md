# What real Amazon S3 does

Behaviours found in the recordings (region ap-southeast-1, December 2026, boto3 1.44) that the first version of the
engine, written from general knowledge of S3, got wrong. Each is now a recorded scenario.

## Ranges

| Request | Real S3 |
|---|---|
| `Range: bytes=5-2` (end before start) | the range is ignored: 200 and the whole object |
| `bytes=-1` on an empty object | ignored: 200 and the empty object |
| `bytes=-0` | 416 `InvalidRange`, also on an empty object |
| a range that covers the whole object (`bytes=0-9999999`) | 206, and the full-object checksum is still returned |

## Conditional requests

| Request | Real S3 |
|---|---|
| `GetObject` / `HeadObject` with `IfMatch="*"` | succeeds |
| `PutObject` with `IfNoneMatch` other than `*`, with `IfMatch="*"`, or with both headers | 501 `NotImplemented` |
| `CopyObject` with a failing `CopySourceIfMatch` / `CopySourceIfNoneMatch`, or `IfNoneMatch="*"` on an existing key | 412 `PreconditionFailed` |

## Writing objects

| Request | Real S3 |
|---|---|
| metadata values with leading or trailing spaces | stored trimmed |
| two metadata keys that differ only in case | 403 `SignatureDoesNotMatch` (they become one header twice) |
| metadata over 2 KB | 400 `MetadataTooLarge` |
| a key of more than 1024 bytes in UTF-8 | 400 `KeyTooLongError` |
| the key `..` | a bare 400 without an error code |
| `ContentMD5` that is not 16 bytes of base64 / that does not match | 400 `InvalidDigest` / `BadDigest` |
| a checksum value that does not match / is malformed / is for another algorithm than `ChecksumAlgorithm` | 400 `BadDigest` / `InvalidRequest` / `InvalidRequest` |
| reading or copying a `GLACIER` or `DEEP_ARCHIVE` object | 403 `InvalidObjectState` |

## Versioning

| Request | Real S3 |
|---|---|
| `GetObject` in a bucket whose versioning was ever set | `VersionId` is returned, `"null"` for the null version |
| `GetObjectTagging` on a key whose current version is a delete marker | 405 `MethodNotAllowed`, not `NoSuchKey` |
| `CopyObject` from a delete marker named by version id | 400 `InvalidRequest` |
| `DeleteObject` with a malformed version id | 400 `InvalidArgument`; inside `DeleteObjects` it is an `Errors` entry with `NoSuchVersion` |
| `ListObjectVersions` with `VersionIdMarker` and no `KeyMarker` | 400 `InvalidArgument` |
| `CreateMultipartUpload` in a versioned bucket | already returns the `VersionId` the finished object will have; `UploadPart` returns it too |

## Multipart

| Request | Real S3 |
|---|---|
| `CompleteMultipartUpload` a second time with the same upload id | 200 again, without the checksum fields |
| `AbortMultipartUpload` on an upload that was aborted or completed | 204 again |
| a multipart object's checksum | `ChecksumCRC64NVME`, type `FULL_OBJECT`; in listings `ChecksumAlgorithm` is `["CRC64NVME"]` |

## Deleting and tagging

| Request | Real S3 |
|---|---|
| `DeleteObjects` with the same key twice | deleted and reported once |
| `DeleteObjects` with an empty list | 400 `MalformedXML` |
| the order of `Deleted`, `Errors` and of a `TagSet` | not the order of the request; the tests compare them without order |
| more than 10 object tags / a repeated tag key / a key over 128 or a value over 256 characters | 400 `BadRequest` / `InvalidTag` / `InvalidTag` |
| a tag key starting with `aws:` | 400 `InvalidTag`, with three different messages for objects, buckets, and `AWS:` in another case |
| `Tagging="k=1&k=2"` on `PutObject` | 400 `InvalidArgument` about the `x-amz-tagging` header |

## Listing

| Request | Real S3 |
|---|---|
| `ListObjectsV2` with both `ContinuationToken` and `StartAfter` | `StartAfter` is not echoed |
| each page | a new continuation token, even for the same position |
| `EncodingType` other than `url` | 400 `InvalidArgument` |
