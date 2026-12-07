# Limits

## Not simulated

Any operation outside the [reference](reference.md) raises `NotSimulated`. In particular: explicit ACL grants
(canned ACLs are simulated), customer-provided encryption keys, replication, notifications, website configuration,
Object Lock and legal holds, Select, inventory, analytics, access points, presigned POST (`generate_presigned_post`),
`RestoreObject`, and `GetObjectAttributes` (real S3 refused it for the account the recordings were made with, so its
answers could not be recorded). aiobotocore / aioboto3 / s3fs clients are not answered ([FAQ](faq.md)).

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
| Error fields beyond code and message | `ArgumentName` and similar fields are set for some errors; they were not compared |

## Differences the held-out scenarios found

Each release is scored once on a held-out file written after the engine was frozen; its misses are listed here and
not fitted.

**0.3.0** (`holdout_0_3.json`, 30 scenarios written by Gemini for the 0.3.0 features, recorded on real S3 on
2026-12-07; scored once with the engine frozen at 12c2a37: 6 agreed, call outcomes 86.4%, values 73.4%). Most misses
came from four causes, fixed after scoring from the recordings: Block Public Access after
`DeletePublicAccessBlock` (no block at all), presigned requests (conditional and `Range` headers, the signature
checked again so another method or a changed signed header is `SignatureDoesNotMatch`, `X-Amz-Expires` bounds,
`x-amz-expected-bucket-owner`), bucket-default and multipart SSE-KMS, and ACL views (`BucketOwnerEnforced` shows the
owner only, `IgnorePublicAcls` hides public grants, `aws-exec-read`, canned ACLs of multipart uploads). Also: versioned
conditional deletes are `NotImplemented`, `ListBuckets` token rules, `ExpectedBucketOwner` format checks on HEAD and
on listings, `InvalidBucketAclWithBlockPublicAccessError`. Now 28 of 30 agree; the 2 left:

| Topic | Real S3 | The simulator |
|---|---|---|
| The ETag of an SSE-KMS object or part where the recording cannot mask it (an HTTP answer, `ListParts`) | random | random, so never equal |

**0.2.0** (`holdout_c.json`, 40 scenarios; 4 differed when scored; all fixed in 0.2.1):

| Topic | Real S3 | 0.2.0 |
|---|---|---|
| `UploadPartCopy` from a source named with its `VersionId` | the part is copied | `NoSuchKey` |
| `CompleteMultipartUpload` of an upload created with a SHA-256 checksum, without part checksums | `InvalidRequest`: "The complete request must include the checksum for each part" | completed |
| `ListMultipartUploads` with `EncodingType="url"` | keys and markers URL-encoded | not encoded |
| `UploadPart` with a wrong `ContentMD5` | `BadDigest` | accepted |

**0.1.0** (`holdout_a.json` and `holdout_b.json`, 80 scenarios). 0.1.0 agreed on 58; after the 0.2.0 fixes 69 agree.

## What "checked against real S3" covers

The recordings are the scenarios in `tests/fixtures/scenarios`: what is in them is checked; what is not is the
author's reading of S3. If you find a difference, the most useful report is a scenario file that shows it.
