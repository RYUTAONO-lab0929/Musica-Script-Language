from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def hello_src() -> str:
    return (ROOT / "examples" / "hello.msc").read_text()
