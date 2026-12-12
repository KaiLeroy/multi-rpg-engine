import pytest


@pytest.fixture(autouse=True)
def isolated_user_data(monkeypatch, tmp_path):
    monkeypatch.setenv("STARFORGED_DATA_ROOT", str(tmp_path / "user-data"))
