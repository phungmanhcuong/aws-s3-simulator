"""pytest fixtures, registered through the `pytest11` entry point when aws-s3-simulator is installed.

    def test_upload(s3_client, s3_simulator):
        s3_client.create_bucket(Bucket="uploads")
        s3_client.put_object(Bucket="uploads", Key="a.txt", Body=b"x")
        assert [name for name, _ in s3_simulator.calls] == ["CreateBucket", "PutObject"]

`s3_simulator` is a started Simulator, stopped after the test. `s3_client` is a boto3 S3 client in us-east-1 with
dummy credentials, answered by that simulator. AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY, AWS_DEFAULT_REGION and AWS_REGION are set to
dummy values for the test (AWS_PROFILE, AWS_DEFAULT_PROFILE, AWS_SESSION_TOKEN, AWS_ENDPOINT_URL removed), so code that
makes its own client does not look for real credentials.
"""
import pytest


@pytest.fixture()
def s3_simulator(monkeypatch):
    from .hook import Simulator
    for name, value in (("AWS_ACCESS_KEY_ID", "testing"), ("AWS_SECRET_ACCESS_KEY", "testing"),
                        ("AWS_DEFAULT_REGION", "us-east-1"), ("AWS_REGION", "us-east-1")):   # AWS_REGION wins if set
        monkeypatch.setenv(name, value)
    for name in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE", "AWS_SESSION_TOKEN", "AWS_ENDPOINT_URL"):
        monkeypatch.delenv(name, raising=False)
    with Simulator() as sim:
        yield sim


@pytest.fixture()
def s3_client(s3_simulator):
    import boto3
    return boto3.client("s3", region_name="us-east-1", aws_access_key_id="testing", aws_secret_access_key="testing")
