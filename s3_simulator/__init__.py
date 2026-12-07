"""aws-s3-simulator: Amazon S3 in memory for boto3, with the responses and errors real S3 gives.

    import boto3
    from s3_simulator import Simulator

    with Simulator():
        s3 = boto3.client("s3", region_name="ap-southeast-1")
        s3.create_bucket(Bucket="demo", CreateBucketConfiguration={"LocationConstraint": "ap-southeast-1"})
        s3.put_object(Bucket="demo", Key="a.txt", Body=b"hello")
"""
from .engine import Clock, Engine, NotSimulated, S3Error
from .hook import Simulator
from .presigned import HttpResponse

__version__ = "0.3.0"
__all__ = ["Simulator", "Clock", "Engine", "S3Error", "NotSimulated", "HttpResponse"]
