# Contributing

Thanks for helping. The most useful report is a scenario that real S3 answers differently from the simulator.

## Set up

```bash
git clone https://github.com/phungmanhcuong/aws-s3-simulator && cd aws-s3-simulator
python -m venv .venv && . .venv/bin/activate
pip install -e ".[test]" ruff
```

## Check your change

```bash
ruff check .
pytest              # replays every recorded scenario; no AWS account needed
```

CI runs the same on Python 3.10, 3.13 and 3.14.

## Rules for changes

- **Real S3 decides.** A behaviour goes in with a scenario and its recording from real S3. Do not write a response
  from the documentation alone.
- **Scenarios are data.** A scenario file lists operations and parameters; it holds no code. Bucket names are the
  placeholders `${b1}`, `${b2}`.
- **Recordings hold no account data.** Bucket names, account ids, owner ids and request ids are masked by
  `tests/simlab.py`; `tests/test_real.py` fails on a 12-digit number or an access-key pattern in a fixture.
- **Nothing gets worse.** `tests/test_real.py` holds a floor per scenario file; a change that lowers one fails.
- **Tests are stories.** Each test tells what a user can rely on, with mockkit's `story` fixture: a one-line docstring, then
  Given, When and Then. After a change write the document again: `pytest --mockkit-stories=docs/stories.md`.
- **Outside the scope, refuse.** An unsupported operation or option raises `NotSimulated`; it never returns a guess.

## Recording a scenario

Recording needs an AWS account and costs a few requests. With credentials in the environment:

```python
import boto3, json, simlab          # tests/simlab.py
client = boto3.client("s3", region_name=simlab.REGION)
record = simlab.mask(simlab.run(scenario, client, real=True))    # then delete the buckets it created
```

Add the scenario to a file in `tests/fixtures/scenarios` and the record to the file of the same name in
`tests/fixtures/real`.

## Docs

`docs/comparison.md` and the score table in the README are generated from `docs/data/scores.json`:

```bash
python tools/gen_docs.py
```

`tests/test_docs.py` fails when a generated part is out of date, a link is broken, or the README example no longer
prints what the README shows.
