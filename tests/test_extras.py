"""0.3.0 helpers: presigned URLs through http(), reset, fail_next, the clock."""
import boto3
import pytest
from botocore.config import Config

from s3_simulator import NotSimulated, Simulator


def client(**kw):
    return boto3.client("s3", region_name="us-east-1", aws_access_key_id="t", aws_secret_access_key="t", **kw)


@pytest.mark.parametrize("config", [Config(signature_version="s3v4", s3={"addressing_style": "virtual"}),
                                    Config(signature_version="s3v4", s3={"addressing_style": "path"}),
                                    Config(signature_version="s3")], ids=["v4-virtual", "v4-path", "v2"])
def test_presigned_urls_of_every_style(config):
    with Simulator() as sim:
        s3 = client(config=config)
        s3.create_bucket(Bucket="bkt")
        s3.put_object(Bucket="bkt", Key="dir/a b.txt", Body=b"hi", ContentType="text/plain")
        url = s3.generate_presigned_url("get_object", Params={"Bucket": "bkt", "Key": "dir/a b.txt"}, ExpiresIn=10)
        r = sim.http("GET", url)
        assert (r.status, r.body, r.headers["Content-Type"]) == (200, b"hi", "text/plain")
        sim.clock.advance(11)
        assert sim.http("GET", url).status == 403


def test_presigned_head_delete_and_missing():
    with Simulator() as sim:
        s3 = client()
        s3.create_bucket(Bucket="bkt")
        s3.put_object(Bucket="bkt", Key="k", Body=b"abc")
        head = sim.http("HEAD", s3.generate_presigned_url("head_object", Params={"Bucket": "bkt", "Key": "k"}))
        assert head.status == 200 and head.headers["Content-Length"] == "3" and head.body == b""
        gone = sim.http("GET", s3.generate_presigned_url("get_object", Params={"Bucket": "bkt", "Key": "nope"}))
        assert gone.status == 404 and b"<Code>NoSuchKey</Code>" in gone.body
        assert sim.http("DELETE", s3.generate_presigned_url("delete_object", Params={"Bucket": "bkt", "Key": "k"})).status == 204
        with pytest.raises(NotSimulated):
            sim.http("POST", s3.generate_presigned_url("get_object", Params={"Bucket": "bkt", "Key": "k"}))


def test_reset_and_fail_next():
    with Simulator() as sim:
        s3 = client()
        s3.create_bucket(Bucket="bkt")
        sim.fail_next("PutObject", code="InternalError", message="We encountered an internal error.", status=500)
        with pytest.raises(s3.exceptions.ClientError) as e:
            s3.put_object(Bucket="bkt", Key="k", Body=b"x")
        assert e.value.response["Error"]["Code"] == "InternalError"
        s3.put_object(Bucket="bkt", Key="k", Body=b"x")
        sim.reset()
        assert sim.calls == [] and s3.list_buckets()["Buckets"] == []


def test_fixtures(s3_client, s3_simulator):
    s3_client.create_bucket(Bucket="bkt")
    boto3.client("s3").put_object(Bucket="bkt", Key="k", Body=b"x")      # env credentials from the fixture
    assert [n for n, _ in s3_simulator.calls] == ["CreateBucket", "PutObject"]


def test_presigned_edges_from_the_review():
    with Simulator() as sim:
        s3 = client(config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}))
        s3.create_bucket(Bucket="s3-logs")
        s3.put_object(Bucket="s3-logs", Key="dir/a.txt", Body=b"hi")
        url = s3.generate_presigned_url("get_object", Params={"Bucket": "s3-logs", "Key": "dir/a.txt",
                                                              "ResponseContentDisposition": "attachment; filename=a b.txt"})
        got = sim.http("GET", url)                                   # a bucket named s3-..., a space in the query
        assert got.status == 200 and got.body == b"hi" and got.headers["Content-Disposition"].startswith("attachment")
        assert sim.http("GET", url.replace("X-Amz-Expires=3600", "X-Amz-Expires=abc")).status == 400
        sim.fail_next("GetObject", code="SlowDown", status=503)
        assert sim.http("GET", url).status == 503


def test_failed_multipart_start_leaves_no_upload():
    with Simulator():
        s3 = client()
        s3.create_bucket(Bucket="bkt")
        with pytest.raises(s3.exceptions.ClientError):
            s3.create_multipart_upload(Bucket="bkt", Key="k", SSEKMSKeyId="key-1")      # no aws:kms: refused
        assert "Uploads" not in s3.list_multipart_uploads(Bucket="bkt")
