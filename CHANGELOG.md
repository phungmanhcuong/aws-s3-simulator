# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses [Semantic Versioning](https://semver.org/).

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

[0.1.0]: https://github.com/phungmanhcuong/aws-s3-simulator/commits/main
