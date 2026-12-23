"""What the simulator offers besides the operations: presigned URLs through http(), reset, fail_next, the clock.

Written as stories (mockkit): Given / When / Then."""
import boto3
import pytest
from botocore.config import Config
from mockkit.story import feature

from s3_simulator import NotSimulated, Simulator

pytestmark = feature("Presigned URLs and test helpers")


def client(**kw):
    return boto3.client("s3", region_name="us-east-1", aws_access_key_id="t", aws_secret_access_key="t", **kw)


@pytest.fixture()
def sim():
    with Simulator() as simulator:
        yield simulator


@pytest.mark.parametrize("config", [Config(signature_version="s3v4", s3={"addressing_style": "virtual"}),
                                    Config(signature_version="s3v4", s3={"addressing_style": "path"}),
                                    Config(signature_version="s3")], ids=["v4-virtual", "v4-path", "v2"])
def test_presigned_urls_of_every_style(story, sim, config):
    """A presigned URL gives the object until it expires, whatever its signature version and address style."""
    story.given("an object and a presigned URL that is valid for 10 seconds")
    s3 = client(config=config)
    s3.create_bucket(Bucket="bkt")
    s3.put_object(Bucket="bkt", Key="dir/a b.txt", Body=b"hi", ContentType="text/plain")
    url = s3.generate_presigned_url("get_object", Params={"Bucket": "bkt", "Key": "dir/a b.txt"}, ExpiresIn=10)
    with story.when("it is fetched at once") as r:
        r.value = sim.http("GET", url)
    with story.then("the object comes back with its content type"):
        assert (r.value.status, r.value.body, r.value.headers["Content-Type"]) == (200, b"hi", "text/plain")
    with story.when("it is fetched 11 seconds later") as late:
        sim.clock.advance(11)
        late.value = sim.http("GET", url)
    with story.then("it is refused with 403"):
        assert late.value.status == 403


def test_presigned_head_delete_and_missing(story, sim):
    """HEAD and DELETE URLs work, and a missing key is S3's XML error."""
    story.given("a bucket with one object of 3 bytes")
    s3 = client()
    s3.create_bucket(Bucket="bkt")
    s3.put_object(Bucket="bkt", Key="k", Body=b"abc")

    def url(operation, key):
        return s3.generate_presigned_url(operation, Params={"Bucket": "bkt", "Key": key})

    with story.when("a HEAD URL is fetched") as head:
        head.value = sim.http("HEAD", url("head_object", "k"))
    with story.then("it has the length and no body"):
        assert (head.value.status, head.value.headers["Content-Length"], head.value.body) == (200, "3", b"")
    with story.when("a URL of a missing key is fetched") as gone:
        gone.value = sim.http("GET", url("get_object", "nope"))
    with story.then("it is 404 with NoSuchKey in the XML body"):
        assert gone.value.status == 404 and b"<Code>NoSuchKey</Code>" in gone.value.body
    with story.when("a DELETE URL is fetched") as deleted:
        deleted.value = sim.http("DELETE", url("delete_object", "k"))
    with story.then("it is 204"):
        assert deleted.value.status == 204
    with story.when("a URL is used with POST") as post:
        sim.http("POST", url("get_object", "k"))
    with story.then("NotSimulated is raised"):
        assert post.raised(NotSimulated)


def test_presigned_urls_with_unusual_names_and_queries(story, sim):
    """A bucket named s3-..., a space in a query value, a damaged expiry and an injected failure are all handled."""
    story.given("a bucket named s3-logs and a URL that overrides Content-Disposition with a text holding spaces")
    s3 = client(config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}))
    s3.create_bucket(Bucket="s3-logs")
    s3.put_object(Bucket="s3-logs", Key="dir/a.txt", Body=b"hi")
    url = s3.generate_presigned_url("get_object", Params={"Bucket": "s3-logs", "Key": "dir/a.txt",
                                                          "ResponseContentDisposition": "attachment; filename=a b.txt"})
    with story.when("it is fetched") as got:
        got.value = sim.http("GET", url)
    with story.then("the object comes back with that header"):
        assert got.value.status == 200 and got.value.body == b"hi"
        assert got.value.headers["Content-Disposition"].startswith("attachment")
    with story.when("its expiry is not a number") as damaged:
        damaged.value = sim.http("GET", url.replace("X-Amz-Expires=3600", "X-Amz-Expires=abc"))
    with story.then("it is refused with 400"):
        assert damaged.value.status == 400
    with story.when("the next GetObject is told to fail with 503") as failed:
        sim.fail_next("GetObject", code="SlowDown", status=503)
        failed.value = sim.http("GET", url)
    with story.then("the URL fails with 503 too"):
        assert failed.value.status == 503


def test_fail_next_fails_one_call(story, sim):
    """A test can check what its code does when S3 fails."""
    story.given("a bucket and an InternalError planned for the next PutObject")
    s3 = client()
    s3.create_bucket(Bucket="bkt")
    sim.fail_next("PutObject", code="InternalError", message="We encountered an internal error.", status=500)
    with story.when("an object is written") as first:
        s3.put_object(Bucket="bkt", Key="k", Body=b"x")
    with story.then("the call fails with that error"):
        assert first.raised(s3.exceptions.ClientError, match="InternalError")
    with story.when("it is written again") as second:
        s3.put_object(Bucket="bkt", Key="k", Body=b"x")
    with story.then("it works"):
        assert not second.raised(Exception)


def test_reset_empties_the_simulator(story, sim):
    """reset() gives the next test a clean start."""
    story.given("a simulator with one bucket")
    s3 = client()
    s3.create_bucket(Bucket="bkt")
    with story.when("it is reset"):
        sim.reset()
    with story.then("it has no recorded call and no bucket"):
        assert sim.calls == [] and s3.list_buckets()["Buckets"] == []


def test_fixtures(story, s3_client, s3_simulator):
    """The pytest fixtures give a client, and credentials for clients the code under test makes itself."""
    story.given("the fixtures s3_client and s3_simulator")
    with story.when("the client creates a bucket and a client without credentials writes to it"):
        s3_client.create_bucket(Bucket="bkt")
        boto3.client("s3").put_object(Bucket="bkt", Key="k", Body=b"x")
    with story.then("the simulator served both calls"):
        assert [n for n, _ in s3_simulator.calls] == ["CreateBucket", "PutObject"]


def test_failed_multipart_start_leaves_no_upload(story, sim):
    """A refused CreateMultipartUpload leaves nothing behind."""
    story.given("a bucket")
    s3 = client()
    s3.create_bucket(Bucket="bkt")
    with story.when("an upload is started with a KMS key but without aws:kms") as start:
        s3.create_multipart_upload(Bucket="bkt", Key="k", SSEKMSKeyId="key-1")
    with story.then("it is refused and no upload is listed"):
        assert start.raised(s3.exceptions.ClientError)
        assert "Uploads" not in s3.list_multipart_uploads(Bucket="bkt")
