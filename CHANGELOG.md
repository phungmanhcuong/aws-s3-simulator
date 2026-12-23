# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses [Semantic Versioning](https://semver.org/).

## [0.5.0] - 2026-12-23

### Added
- Event notifications: `PutBucketNotificationConfiguration` and `GetBucketNotificationConfiguration`, with prefix and suffix
  filters, for objects created and removed. `Simulator(sqs=, sns=, lambda_=)` names who receives them: the simulators of this
  family, boto3 clients, or plain functions. Every notification is also kept in `sim.notifications`.

## [0.4.1] - 2026-12-23

### Fixed
- `UploadPartCopy` checks its `CopySourceIf*` conditions; it ignored them and copied.
- `UploadPartCopy` into an upload with a checksum algorithm returns the part's checksum. Before, completing such an upload
  ended in a Python error.
- `CompleteMultipartUpload` refuses a wrong checksum of a part or of the whole object; both were ignored.
- The checksums `ChecksumMD5`, `ChecksumSHA512` and `ChecksumXXHASH*` raise `NotSimulated`; a wrong one was accepted.
- The message for a malformed `CopySourceRange` (recorded).

## [0.4.0] - 2026-12-23

### Changed
- An option with an effect that is not simulated raises `NotSimulated`. Before, customer-provided encryption keys and Object
  Lock were ignored although the docs said they were refused: an object written with a customer key could be read without it,
  and a locked object could be deleted. The full list is in [limits](docs/limits.md).
- A value S3 does not know is refused: `ServerSideEncryption="aes256"`, unknown `ObjectOwnership`, `ChecksumType`, `ACL` on
  `CreateBucket`, `EncodingType` on every listing, lifecycle `Status`.
- The tests are stories: [docs/stories.md](docs/stories.md) lists what the simulator is checked to do.
- [docs/limits.md](docs/limits.md) is rewritten from a new check of its entries.

### Fixed
- A multipart upload takes its version id and its place in the history from the moment it was started, so an object written in
  between stays the latest version (3 recordings).
- `ListObjectVersions` with a `Delimiter` lost versions between pages when a page ended with a group (recorded).
- `GetObject` with `PartNumber` returns the checksum of that part (2 recordings); `~` is encoded in listings with
  `EncodingType="url"`; `DeleteBucket` of a versioned bucket has S3's message (recorded).
- The `Expiration` header follows tags, sizes and `And` in a lifecycle filter; it looked at the prefix only.
- A date given as text such as `"2026-01-31"` and a completed part without `PartNumber` ended in a Python error. Altering
  the recorded requests at random, 90,388 times, finds no Python error now.

## [0.3.0] - 2026-12-07

### Added
- Presigned URLs: `Simulator.http()` and `Simulator.requests_adapter()` answer GET, PUT, HEAD and DELETE of an
  object for a URL from `generate_presigned_url`, with the expiry checked on the clock (recorded on real S3).
- `ListBuckets` with `Prefix`, `MaxBuckets`, `ContinuationToken`, `BucketRegion` (recorded).
- ACLs: `GetBucketAcl`, `PutBucketAcl`, `GetObjectAcl`, `PutObjectAcl`, `ACL` on `PutObject` and `CreateBucket`,
  `ObjectOwnership` on `CreateBucket`, refused as today's defaults refuse them (recorded).
- Bucket naming rules (`InvalidBucketName`, reserved suffixes) and `ExpectedBucketOwner` (recorded).
- `Clock` with `advance()`; `Simulator.reset()`, `Simulator.fail_next(...)` (default `SlowDown`); pytest fixtures
  `s3_simulator` and `s3_client`; `NotSimulated` exported from the package.
- Docs: [recipes](docs/recipes.md), [migrating](docs/migrating.md), [errors](docs/errors.md), [FAQ](docs/faq.md);
  every Python block in the guides runs in the tests.

- From the Gemini review of the plan, each recorded on real S3 (`gemini_r5.json`, `location_0_3.json`): SSE-KMS,
  `ExpectedSourceBucketOwner`, ACLs on `CopyObject` and `CreateMultipartUpload`, invalid canned ACLs, switching to
  `BucketOwnerEnforced` with a granting bucket ACL, unsigned and header-mismatched presigned requests,
  `DeleteObjects` limits and ETag rules, multipart checksum-type pairs and part checksums.

- Held-out file of 0.3.0 (30 scenarios by Gemini, recorded on real S3): 6 of 30 on the frozen engine, 28 of 30 after
  the fixes listed in [limits](docs/limits.md); presigned SigV4 signatures are checked again, conditional and range
  headers on presigned requests, bucket-default and multipart SSE-KMS, DSSE-KMS.

### Fixed (from the Gemini review of the 0.3.0 diff, each checked in the code)
- Presigned requests: malformed queries answer 400 instead of crashing; buckets named `s3-...` parse; query values
  with spaces verify; `Content-Range`, `Last-Modified`, `x-amz-version-id`, `x-amz-meta-*` and overridden headers are
  returned; `fail_next` applies to them.
- A failed `CreateMultipartUpload` leaves no upload; DSSE-KMS key ids and bucket defaults; copy ACLs no longer pass
  through bucket state; a lock per call; token validation does not rely on `assert`.

### Changed
- A bucket name real S3 refuses is now refused (it used to be accepted), including the newer reserved suffixes.
- `CreateBucket` follows S3's location-constraint rules per endpoint region (it used to accept any).
- README: the stale 0.1.0 note is gone; `docs/limits.md` says the 0.2.0 held-out misses were fixed in 0.2.1.

## [0.2.1] - 2026-12-05

### Fixed
- Found by the 0.2.0 held-out file, each recorded on real S3: `UploadPartCopy` from a named version;
  `CompleteMultipartUpload` of a composite-checksum upload needs each part's checksum; `ListMultipartUploads` with
  `EncodingType="url"`; `UploadPart` checks `ContentMD5`.
- A copy of a multipart object gets the MD5 ETag of its bytes; a completed upload keeps the version id announced
  when it began, also when versioning was suspended in between.

## [0.2.0] - 2026-12-05

### Added
- Bucket configurations, stored and returned as recorded: policy, CORS, lifecycle (with the `Expiration` header of
  objects a rule will expire), default encryption, public access block, ownership controls.
- `UploadPartCopy`; `If-Modified-Since` and `If-Unmodified-Since` on reads and copies; response header overrides on
  `HeadObject`; CRC32C and composite multipart checksums.
- [docs/related.md](docs/related.md): the closest projects and what their issue trackers showed.

### Changed
- Conditional deletes (`IfMatch` on `DeleteObject`, `ETag` in `DeleteObjects`), destination conditions on
  `CopyObject` and `CompleteMultipartUpload` (409 when the object changed after the upload began).
- Multipart answers carry the checksum algorithm and type and, on versioned buckets, the version id;
  `ListMultipartUploads` pages count prefixes and uploads together; `Location` encodes slashes.
- An empty tag set reads as `NoSuchTagSet`; `PutBucketVersioning` with `MFA` answers `NotDeviceOwnerError`.

### Measured
- New held-out file (40 scenarios, engine frozen first): 36 agree with real S3, 98.1% of calls with the same
  outcome; moto 5.2 0 of 40 (93.7%), LocalStack 3.8.1 0 of 40 (85.5%). Its misses are in
  [docs/limits.md](docs/limits.md).
- The 0.1.0 held-out files: 58 of 80 at 0.1.0, 69 of 80 now (they were used for fixes, so they are no longer held
  out).

## [0.1.0] - 2026-12-05

First version.

### Added
- `Simulator`: Amazon S3 in memory behind boto3's own clients, through botocore's `before-call` event.
- 27 operations: buckets, objects, listing (v1, v2, versions), multipart uploads, versioning, object and bucket
  tagging ([reference](docs/reference.md)).
- Recordings of real Amazon S3 as the test suite: a hand-written base set and scenario files written by Google
  Gemini. Each Gemini file was scored once before the engine was changed for it; the first-run numbers are in the
  [comparison](docs/comparison.md).
- Held-out scenarios (80 scenarios, 1,024 calls, engine frozen at `3a182d0` before they were written, scored once):
  58 of 80 scenarios agree with real S3; 97.6% of calls have the same outcome and 92.3% the same values (moto: 0 of
  80, 94.9%, 26.2%; LocalStack 3.8.1: 0 of 80, 88.1%, 33.9%).
- [docs/real-s3-findings.md](docs/real-s3-findings.md): the behaviours of real S3 the first engine got wrong.
- Comparison with moto and LocalStack on the same recordings.

[0.3.0]: https://github.com/phungmanhcuong/aws-s3-simulator/compare/v0.2.1...v0.3.0
[0.2.1]: https://github.com/phungmanhcuong/aws-s3-simulator/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/phungmanhcuong/aws-s3-simulator/tree/v0.2.0
[0.1.0]: https://github.com/phungmanhcuong/aws-s3-simulator/commits/main
