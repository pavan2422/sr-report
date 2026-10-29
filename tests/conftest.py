import datetime as dt
import pathlib
import sys

import polars as pl
import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from srlab.demo import gen  # noqa: E402
from srlab.data import load  # noqa: E402

INCIDENT_DAY = dt.date(2026, 10, 27)
PREV_DAY = dt.date(2026, 10, 26)


@pytest.fixture(scope="session")
def fixture_path(tmp_path_factory):
    p = tmp_path_factory.mktemp("data") / "fixture.csv"
    gen(str(p))
    return str(p)


@pytest.fixture(scope="session")
def clean_small_path(tmp_path_factory):
    p = tmp_path_factory.mktemp("data") / "clean_small.csv"
    gen(str(p), base_per_day=3000, dirty=False)
    return str(p)


@pytest.fixture(scope="session")
def loaded(fixture_path):
    return load(fixture_path)


@pytest.fixture(scope="session")
def df(loaded):
    return loaded[0]


@pytest.fixture(scope="session")
def incident_pair(df):
    return df.filter(pl.col("Day") == INCIDENT_DAY), df.filter(pl.col("Day") == PREV_DAY)
