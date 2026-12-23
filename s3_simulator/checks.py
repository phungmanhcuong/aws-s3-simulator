"""Checked before a request runs: options that are not simulated, and options with a fixed list of values."""
from __future__ import annotations

# An option here changes what S3 stores, returns or allows. Ignoring one would make a test pass that fails on S3.
NOT_SIMULATED = (
    "SSECustomerAlgorithm", "SSECustomerKey", "SSECustomerKeyMD5", "CopySourceSSECustomerAlgorithm", "CopySourceSSECustomerKey",
    "CopySourceSSECustomerKeyMD5", "ObjectLockMode", "ObjectLockRetainUntilDate", "ObjectLockLegalHoldStatus",
    "ObjectLockEventHold", "ObjectLockEventHoldDurationDays", "ObjectLockEventHoldDurationYears", "ObjectLockEnabledForBucket",
    "WriteOffsetBytes", "IfMatchInitiatedTime", "IfMatchLastModifiedTime", "IfMatchSize", "BucketNamespace",
    "AnnotationDirective", "ChecksumMD5", "ChecksumSHA512", "ChecksumXXHASH64", "ChecksumXXHASH3", "ChecksumXXHASH128")

# the event types a bucket sends here
NOTIFIED = ("s3:ObjectCreated:*", "s3:ObjectCreated:Put", "s3:ObjectCreated:Post", "s3:ObjectCreated:Copy",
            "s3:ObjectCreated:CompleteMultipartUpload", "s3:ObjectRemoved:*", "s3:ObjectRemoved:Delete",
            "s3:ObjectRemoved:DeleteMarkerCreated")

ENUMS = {
    "ServerSideEncryption": ("AES256", "aws:kms", "aws:kms:dsse"),
    "ObjectOwnership": ("BucketOwnerPreferred", "ObjectWriter", "BucketOwnerEnforced"),
    "ChecksumType": ("COMPOSITE", "FULL_OBJECT"),
}


def not_simulated(params: dict) -> list:
    """The options of a request that are not simulated. A bucket asked for without a lock is an ordinary bucket."""
    found = [name for name in NOT_SIMULATED if params.get(name) not in (None, False)]
    found += [f"CreateBucketConfiguration.{name}" for name in ("Bucket", "Location")          # a directory bucket
              if (params.get("CreateBucketConfiguration") or {}).get(name)]
    for entry in (params.get("Delete") or {}).get("Objects") or []:
        found += [f"Delete.Objects.{name}" for name in ("LastModifiedTime", "Size") if entry.get(name) is not None]
    return list(dict.fromkeys(found))


def bad_value(params: dict):
    """(option, value, allowed values) of the first option with a value S3 does not know, or None."""
    return next(((name, params[name], allowed) for name, allowed in ENUMS.items()
                 if params.get(name) is not None and params[name] not in allowed), None)
