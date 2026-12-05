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

## Parts, limits and validation order (round 2)

| Request | Real S3 |
|---|---|
| `GetObject` / `HeadObject` with `PartNumber=1` on an object that was not uploaded in parts | 206 with the whole object and `ContentRange`; 200 for an empty object; no `PartsCount` |
| `PartNumber` beyond the last part | 416 `InvalidPartNumber` |
| `PartNumber` together with `Range` | 400 `InvalidRequest` |
| `PartNumber` of 0 on a key that does not exist | 400 `InvalidArgument`: the argument is checked before the key |
| `ListObjectVersions` with `VersionIdMarker` alone on a bucket that does not exist | 400 `InvalidArgument`, not `NoSuchBucket` |
| `MaxParts` / `MaxUploads` of 0 | an empty page with `IsTruncated` false |
| `MaxParts` / `MaxUploads` above 1000 | answered as 1000 |
| `MaxParts` / `MaxUploads` negative, or above 2147483647 | 400 `InvalidArgument`, with two different messages |
| `ListMultipartUploads` with `UploadIdMarker` and no `KeyMarker` | the marker is ignored and echoed as empty |
| `CompleteMultipartUpload` naming a small part followed by a part that was never uploaded | 400 `EntityTooSmall`: parts are checked in order |
| `AbortMultipartUpload` with a valid upload id and another key | 404 `NoSuchUpload` |
| `CopySource` of `bucket` or `bucket/` / of `//bucket/key` | 400 `InvalidArgument`: "Invalid copy source object key" / "Invalid copy source bucket name" |
| `MetadataDirective` or `TaggingDirective` with an unknown value | 400 `InvalidArgument` |
| `CopyObject` from a malformed source version id | 400 `InvalidRequest` "Invalid Request" (`GetObject` says `InvalidArgument`) |
| `PutBucketVersioning` without `Status` / with `MFADelete=Enabled` and no device | 400 `IllegalVersioningConfigurationException` / 403 `AccessDenied` |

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
