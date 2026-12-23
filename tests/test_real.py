"""Every recorded scenario, replayed in the simulator, must give what real Amazon S3 gave (tests/fixtures/real):
the same outcome of every call, the same response fields and the same values, bucket names, dates and opaque ids
aside. A file's floor is its measured share of agreeing scenarios; the base file must agree completely.

Written as stories (mockkit): Given / When / Then."""
import copy
import re

import pytest
import simlab
from conftest import FIX, load, replay, scenario_files
from mockkit.story import feature

pytestmark = feature("Agreement with real S3")

# share of scenarios that must agree, per recording file (measured; raise when a fix raises it)
# First runs of the held-out files, before the engine was corrected on them: docs/limits.md.
FLOORS = {"base.json": 1.0, "gemini_r1a.json": 1.0, "gemini_r1b.json": 1.0, "gemini_r2b.json": 1.0, "fixes_0_2.json": 1.0, "features_0_2.json": 0.75,
          "holdout_a.json": 0.95, "holdout_b.json": 1.0,
          # the 0.2.0 held-out file: 36 of 40 with the engine frozen (docs/limits.md lists the misses)
          "holdout_c.json": 1.0,
          # 0.3.0: ACLs, ListBuckets, bucket names, ExpectedBucketOwner, presigned URLs (recorded 2026-12-07)
          "features_0_3.json": 1.0,
          # 0.3.0: leads of the Gemini review of the 0.3.0 plan, each recorded on real S3
          "gemini_r5.json": 1.0,
          "location_0_3.json": 1.0,
          # the 0.3.0 held-out file: 6 of 30 with the engine frozen at 12c2a37; docs/limits.md lists the misses
          "holdout_0_3.json": 0.9}


@pytest.mark.parametrize("name", scenario_files())
def test_scenarios_agree_with_real_s3(story, name):
    """The simulator answers the recorded scenarios as real S3 did."""
    story.given(f"the scenarios of {name}, as real S3 answered them")
    real = {r["name"]: r for r in load("real", name)}
    floor = FLOORS[name]
    with story.when("each scenario is replayed on a fresh simulator") as rows:
        rows.value = [simlab.compare(real[sc["name"]], replay(sc)) for sc in load("scenarios", name) if sc["name"] in real]
    with story.then(f"at least {floor:.0%} of the scenarios agree, in every outcome, field and value"):
        failing = [r["name"] for r in rows.value if not r["agrees"]]
        assert 1 - len(failing) / len(rows.value) >= floor, \
            f"{len(failing)} of {len(rows.value)} scenarios differ from real S3: {failing[:8]}"


def changed(recording):
    """Copies of a recording, each with one answer or error code changed."""
    for i in range(len(recording["steps"])):
        other = copy.deepcopy(recording)
        step = other["steps"][i]
        if step.get("ok") and step["response"]:
            step["response"][sorted(step["response"])[0]] = "PLANTED"
        elif step.get("ok") is False:
            step["error"]["Code"] = "Planted"
        else:
            continue
        yield other


def test_the_comparison_can_fail(story):
    """The comparison is no rubber stamp: one changed value or error code is reported."""
    story.given("the base recordings")
    real = load("real", "base.json")
    with story.when("each is compared with itself, and with copies that have one answer changed"):
        same = [simlab.compare(r, r)["agrees"] for r in real]
        noticed = [not simlab.compare(r, other)["agrees"] for r in real for other in changed(r)]
    with story.then("each agrees with itself"):
        assert all(same)
    with story.then("every one of more than 150 changes is noticed"):
        assert len(noticed) > 150 and all(noticed)


ACCOUNT_DATA = {"a 12-digit account number": r"\b(?!0{12}|111122223333)\d{12}\b",
                "an access key": r"AKIA[0-9A-Z]{16}|ASIA[0-9A-Z]{16}",
                "a canonical user id": r"\b[0-9a-f]{64}\b",
                "a bucket name of the recording account": r"simtest-[0-9a-f]{10}-"}


def test_fixtures_hold_no_account_data(story):
    """The recordings can be public: nothing in them belongs to the recording account."""
    story.given("every recording and scenario file")
    texts = {path.name: path.read_text() for path in FIX.rglob("*.json")}
    with story.when("they are searched for account data") as found:
        found.value = [(name, what) for name, text in texts.items() for what, pattern in ACCOUNT_DATA.items()
                       if re.search(pattern, text)]
    with story.then("there is none"):
        assert found.value == []
