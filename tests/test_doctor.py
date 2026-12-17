from sqlalchemy.engine import make_url

from scripts.doctor import check_host_url


def test_check_host_url_accepts_5433_without_leaking_password():
    ok, message = check_host_url(
        make_url("postgresql+asyncpg://wrang:secret@localhost:5433/wrang")
    )
    assert ok
    assert "5433" in message
    assert "secret" not in message


def test_check_host_url_flags_5432_edb_conflict_without_leaking_password():
    ok, message = check_host_url(
        make_url("postgresql+asyncpg://wrang:secret@localhost:5432/wrang")
    )
    assert not ok
    assert "5432" in message
    assert "/Library/PostgreSQL/18/bin/postgres" in message
    assert "secret" not in message
