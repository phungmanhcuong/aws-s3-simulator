import json
import sys
from pathlib import Path

import boto3
import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import simlab  # noqa: E402

from s3_simulator import Simulator  # noqa: E402

FIX = HERE / "fixtures"


def scenario_files() -> list:
    return sorted(p.name for p in (FIX / "real").glob("*.json"))


def replay(scenario: dict) -> dict:
    """Run one scenario in a fresh simulator and return its masked recording."""
    with Simulator() as sim:
        client = boto3.client("s3", region_name=simlab.REGION, aws_access_key_id="testing",
                              aws_secret_access_key="testing")
        client.__dict__["_http"] = sim.http           # presigned URLs are fetched from the simulator, never the network
        return simlab.mask(simlab.run(scenario, client, clock=sim.clock))      # waits move the clock


@pytest.fixture()
def s3():
    with Simulator() as sim:
        client = boto3.client("s3", region_name="ap-southeast-1", aws_access_key_id="testing",
                              aws_secret_access_key="testing")
        client.simulator = sim
        yield client


def load(kind: str, name: str) -> list:
    return json.loads((FIX / kind / name).read_text())


# pyproject addopts switch the pytest11 entry point off here (so coverage sees the package imported), so the
# fixtures are loaded below; PLUGIN_INSTALLED tells test_docs whether a plain pytest run gets them
import importlib.metadata as _md  # noqa: E402

PLUGIN_INSTALLED = any(ep.value == "s3_simulator.pytest_plugin" for ep in _md.entry_points(group="pytest11"))
pytest_plugins = ["s3_simulator.pytest_plugin"]
