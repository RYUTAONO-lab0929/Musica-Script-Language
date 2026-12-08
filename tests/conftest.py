import os
from pathlib import Path

import pytest
from hypothesis import HealthCheck, settings

ROOT = Path(__file__).resolve().parents[1]

# Hypothesis (property tests, tests/test_properties*.py). The default "ci" profile is
# deterministic: the same examples every run and no example database, so CI is reproducible
# and a failure prints a reproducible blob. `HYPOTHESIS_PROFILE=dev` explores fresh random
# examples locally with a larger budget.
settings.register_profile(
    "ci",
    derandomize=True,
    database=None,
    max_examples=60,
    deadline=None,
    print_blob=True,
    suppress_health_check=[HealthCheck.too_slow],
)
settings.register_profile("dev", max_examples=400, deadline=None)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "ci"))


@pytest.fixture
def hello_src() -> str:
    return (ROOT / "examples" / "hello.msc").read_text()
