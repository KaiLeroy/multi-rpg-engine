from starforged.persistence import initialize_smoke_database, reload_smoke_record


def test_smoke_record_survives_reopening(tmp_path):
    path = tmp_path / "smoke #1.sqlite3"

    initialize_smoke_database(path)
    assert path.is_file()
    assert reload_smoke_record(path) == "bootstrap"


def test_smoke_initialization_is_repeatable(tmp_path):
    path = tmp_path / "smoke.sqlite3"

    initialize_smoke_database(path)
    initialize_smoke_database(path)

    assert reload_smoke_record(path) == "bootstrap"
