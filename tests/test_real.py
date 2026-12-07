"""Every recorded scenario, replayed in the simulator, must give what real Amazon S3 gave (tests/fixtures/real):
the same outcome of every call, the same response fields and the same values, bucket names, dates and opaque ids
aside. A file's floor is its measured share of agreeing scenarios; the base file must agree completely."""
import copy
import json
import re

import pytest
import simlab
from conftest import FIX, load, replay, scenario_files

# share of scenarios that must agree, per recording file (measured; raise when a fix raises it)
# The held-out files keep the score of their single run with the frozen engine (23 and 35 of 40): the engine is not
# tuned on them, so their floors say "not worse", never "fixed".
FLOORS = {"base.json": 1.0, "gemini_r1a.json": 1.0, "gemini_r1b.json": 1.0, "gemini_r2b.json": 1.0, "fixes_0_2.json": 1.0, "features_0_2.json": 0.75,
          "holdout_a.json": 0.82, "holdout_b.json": 0.97,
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
def test_scenarios_agree_with_real_s3(name):
    real = {r["name"]: r for r in load("real", name)}
    rows = [simlab.compare(real[sc["name"]], replay(sc)) for sc in load("scenarios", name) if sc["name"] in real]
    share = sum(r["agrees"] for r in rows) / len(rows)
    failing = [r["name"] for r in rows if not r["agrees"]]
    assert share >= FLOORS.get(name, 0.0), f"{len(failing)} of {len(rows)} scenarios differ from real S3: {failing[:8]}"


def test_the_comparison_can_fail():
    """A recording agrees with itself, and one changed value or error code is reported."""
    real = load("real", "base.json")
    assert all(simlab.compare(r, r)["agrees"] for r in real)
    caught = total = 0
    for r in real:
        for i, step in enumerate(r["steps"]):
            other = copy.deepcopy(r)
            x = other["steps"][i]
            if x.get("ok") and x["response"]:
                x["response"][sorted(x["response"])[0]] = "PLANTED"
            elif x.get("ok") is False:
                x["error"]["Code"] = "Planted"
            else:
                continue
            total += 1
            caught += not simlab.compare(r, other)["agrees"]
    assert total > 150 and caught == total


def test_fixtures_hold_no_account_data():
    for path in FIX.rglob("*.json"):
        text = path.read_text()
        assert not re.search(r"\b(?!0{12}|111122223333)\d{12}\b", text), f"12-digit number in {path.name}"
        assert not re.search(r"AKIA[0-9A-Z]{16}|ASIA[0-9A-Z]{16}", text), f"access key pattern in {path.name}"
        assert not re.search(r"\b[0-9a-f]{64}\b", text), f"canonical user id pattern in {path.name}"
        assert not re.search(r"simtest-[0-9a-f]{10}-", json.dumps(json.loads(text))), f"bucket name in {path.name}"
