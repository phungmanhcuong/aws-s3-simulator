# Limits

## Not simulated

Any operation outside the [reference](reference.md) raises `NotSimulated`. In particular: explicit ACL grants
(canned ACLs are simulated), replication, website configuration, Select, inventory, analytics, access points,
presigned POST (`generate_presigned_post`), `RestoreObject`, and `GetObjectAttributes` (real S3 refused it for the account the
recordings were made with, so its answers could not be recorded).

So does an option with an effect the simulator does not have:

- customer-provided encryption keys (`SSECustomer*`, `CopySourceSSECustomer*`);
- Object Lock, legal holds and event holds (`ObjectLock*`);
- appending with `WriteOffsetBytes`, and directory buckets (`CreateBucketConfiguration` with `Bucket` or `Location`,
  `BucketNamespace`);
- conditions on size or time for a delete (`IfMatchSize`, `IfMatchLastModifiedTime`, `IfMatchInitiatedTime`, and `Size` or
  `LastModifiedTime` in `DeleteObjects`);
- `AnnotationDirective` of `CopyObject`, and the checksums MD5 (`ChecksumMD5`), SHA-512 and XXHash.

Bucket notifications are sent for objects created and removed. Other event types (tagging, ACL, lifecycle, restore,
replication) and `EventBridgeConfiguration` raise `NotSimulated`.

aiobotocore / aioboto3 / s3fs clients are not answered ([FAQ](faq.md)).

## Simulated with a difference

| Topic | Difference |
|---|---|
| Permissions | There are no IAM or bucket policies: every call is allowed, except what today's ACL defaults, Block Public Access and `ExpectedBucketOwner` refuse (recorded) |
| Presigned URLs | answered through `sim.http()` or `sim.requests_adapter()` only; the expiry is checked; a SigV4 signature is checked when the simulator has seen the access key (a client it answered, or the default credentials), otherwise accepted; SigV2 signatures are not checked |
| `PutBucketVersioning` with `MFA` | Always `NotDeviceOwnerError`: no MFA device belongs to the simulated account |
| Regions | A bucket remembers its region, but any client reaches any bucket; there are no redirects |
| `CreateBucket` response | Recorded in ap-southeast-1 only; the `Location` of a us-east-1 bucket was not recorded |
| Consistency and time | Every call takes effect at once. `LastModified` comes from the clock you pass |
| Opaque values | Version ids, upload ids and continuation tokens have another form than real ones |
| Size | Objects live in memory. Multipart checksums (CRC64NVME) are computed in pure Python: about 2 s per 5 MB |
| Bucket policy, CORS, public access block | Stored and returned as on S3; not enforced: every call is allowed and no CORS headers are added |
| Lifecycle | Rules are stored and the `Expiration` header is computed; objects are never expired or moved |
| Default encryption | Stored and returned; objects are kept as given |
| `RequestPayer`, `OptionalObjectAttributes`, `SSEKMSEncryptionContext`, `BypassGovernanceRetention`, `ConfirmRemoveSelfBucketAccess` | Accepted without effect: no requester-pays buckets, archive restores, KMS or locks exist here |
| Notifications | Sent before the request that caused them returns, in order and once; real S3 needs seconds, and may repeat or reorder them. Queue, topic and function policies are not checked. Names, ids and addresses in the event are placeholders |
| Error fields beyond code and message | `ArgumentName` and similar fields are set for some errors; they were not compared |

## Not checked against AWS yet

0.4.0 to 0.5.0 were written without access to an AWS account. These answers follow neighbouring recordings or the S3 documentation; no
recording shows them:

| Topic | What the simulator does |
|---|---|
| An unknown value of `ServerSideEncryption`, `ObjectOwnership`, `ChecksumType` or `TransitionDefaultMinimumObjectSize` | `InvalidArgument`, own wording |
| An unknown `ACL` on `CreateBucket`, an unknown `EncodingType` on `ListObjectVersions` and `ListMultipartUploads` | As recorded for `PutBucketAcl` and `ListObjects` |
| A lifecycle rule whose `Status` is neither `Enabled` nor `Disabled`, a completed part without `PartNumber` or `ETag` | `MalformedXML`, as recorded for other invalid XML |
| `CopySourceIf*` of `UploadPartCopy` | As recorded for `CopyObject` |
| The checksum of a part in `CopyPartResult`, when the upload names an algorithm | As for `UploadPart` |
| A wrong part checksum in `CompleteMultipartUpload`, and a wrong checksum of the whole object | `InvalidPart`, and `BadDigest` as for `PutObject` |
| Event notifications: the event document, `s3:TestEvent`, the errors of a wrong configuration | As the S3 user guide describes them |
| `DeleteObject` of a key that does not exist, in a bucket without versioning | No notification |
| `MpuObjectSize` that is not the size of the parts | `InvalidRequest`, own wording |
| A lifecycle rule with tags, sizes or `And` in its filter | The `Expiration` header appears only on objects the whole filter covers |
| `HeadObject` with `PartNumber` on an object with part checksums | No checksum of the part (recorded for `GetObject` only) |

## Where real S3 gives no fixed answer

The recordings that still differ from the simulator are of these kinds:

| Topic | Real S3 | The simulator |
|---|---|---|
| The order of `Deleted` in the answer of `DeleteObjects` | not fixed | the order of the request |
| The ETag of an SSE-KMS object or part | random | random, so never equal |
| `GetObjectAttributes` (one scenario) | `AccessDenied` for the recording account | `NotSimulated` |

Real S3 itself skips entries in one case, and so does the simulator: a page of `ListMultipartUploads` with a `Delimiter` that
holds only groups has an empty `NextKeyMarker` (recorded), so a boto3 paginator stops there.

## What files written after the code found

These numbers are what to expect on requests that nobody has recorded yet. Each file was scored once on code that had not
seen it. What they found was fixed later, so their scores today say less.

| File | Agreed on the first run | Today |
|---|---|---|
| Held-out files of 0.1.0 (`holdout_a.json`, `holdout_b.json`) | 58 of 80 scenarios | 78 |
| Held-out file of 0.2.0 (`holdout_c.json`) | 36 of 40 | 40 |
| Held-out file of 0.3.0 (`holdout_0_3.json`, Gemini) | 6 of 30 | 28 |

A scenario counts only when every request in it agrees.

## What "checked against real S3" covers

The recordings are the scenarios in `tests/fixtures/scenarios`: what is in them is checked; what is not is the
author's reading of S3. If you find a difference, the most useful report is a scenario file that shows it.
