import pytest

from shared.retainiq_data.generate import generate


@pytest.fixture(scope="session")
def db_path(tmp_path_factory):
    return generate(tmp_path_factory.mktemp("data") / "retainiq.db")
