# FAQ

## Does it work with aioboto3 / aiobotocore, s3fs or fsspec?

No. The simulator hooks the synchronous botocore client; aiobotocore (which s3fs uses) sends requests through its
own async code path, which the hook does not reach. Use LocalStack or MinIO for those until this is supported.

## Can my code fetch presigned URLs with requests or urllib?

Not by itself: those requests leave boto3. Route them to `sim.http()`, or mount `sim.requests_adapter()` on your
`requests.Session` in the test ([recipes](recipes.md#presigned-urls)).

## Is it thread-safe?

Calls are answered in the calling thread with no locking. The transfer manager's worker threads work in practice
(the tests upload and download through it), but concurrent writes to the same key from your own threads are not
guaranteed to be ordered like S3's.

## Does it work with freezegun or time-machine?

The default clock is `datetime.now()` plus what you added with `advance()`, so a frozen `datetime.now` freezes it.
Prefer `sim.clock.advance()` or `Simulator(clock=...)`.

## Can I run tests in parallel with pytest-xdist?

Yes. Each worker is a separate process with its own simulators.

## Are bucket policies, CORS rules and lifecycle rules applied?

Stored and returned as S3 returns them; not enforced. Lifecycle rules do give the `Expiration` header S3 computes,
but objects do not expire. ACLs are the exception: what today's defaults refuse is refused ([limits](limits.md)).

## Which account and owner does it use?

Account `123456789012`; one canonical owner id for every bucket and object. All calls come from that account.

## Why does `create_bucket` fail with `IllegalLocationConstraintException`?

Real S3 does the same: a client in any region but us-east-1 must pass
`CreateBucketConfiguration={"LocationConstraint": "<its region>"}`. Older versions of this simulator accepted the call.

## Why does my test fail with `InvalidBucketName`?

Real S3 refuses that name too: 3 to 63 lowercase letters, digits, dots and hyphens, starting and ending with a letter
or digit, no `..`, no `.-` or `-.`, not an IP address. Older versions of this simulator accepted any name.

## I found a difference from real S3. What is the most useful report?

A scenario in the JSON form of `tests/fixtures/scenarios` with what real S3 returned; see
[how it works](how-it-works.md) and [CONTRIBUTING](../CONTRIBUTING.md).
