import boto3

from s3_simulator import Simulator

with Simulator():                                  # every boto3 S3 client in the process now talks to memory
    s3 = boto3.client("s3", region_name="ap-southeast-1", aws_access_key_id="test", aws_secret_access_key="test")
    s3.create_bucket(Bucket="reports", CreateBucketConfiguration={"LocationConstraint": "ap-southeast-1"})
    s3.put_bucket_versioning(Bucket="reports", VersioningConfiguration={"Status": "Enabled"})
    s3.put_object(Bucket="reports", Key="2026/q1.csv", Body=b"a,b\n1,2\n", ContentType="text/csv")
    s3.put_object(Bucket="reports", Key="2026/q1.csv", Body=b"a,b\n3,4\n", ContentType="text/csv")
    s3.delete_object(Bucket="reports", Key="2026/q1.csv")

    listing = s3.list_objects_v2(Bucket="reports")
    versions = s3.list_object_versions(Bucket="reports")
    print("visible objects:", listing["KeyCount"])
    print("versions:", len(versions["Versions"]), "delete markers:", len(versions["DeleteMarkers"]))
    try:
        s3.get_object(Bucket="reports", Key="2026/q1.csv")
    except s3.exceptions.NoSuchKey as e:
        print("get:", e.response["Error"]["Code"], e.response["ResponseMetadata"]["HTTPStatusCode"])
    first = versions["Versions"][-1]["VersionId"]
    print("first version:", s3.get_object(Bucket="reports", Key="2026/q1.csv", VersionId=first)["Body"].read())
