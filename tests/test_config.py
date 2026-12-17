from sqlalchemy.engine import make_url

from app.config import Settings


def test_database_url_encodes_raw_at_in_password(monkeypatch):
    monkeypatch.setenv(
        "DATABASE_URL", "postgresql+asyncpg://wrang:pa@ss@localhost:5433/wrang"
    )
    settings = Settings()
    url = make_url(settings.database_url)
    assert url.host == "localhost"
    assert url.port == 5433
    assert url.password == "pa@ss"
    assert url.database == "wrang"


def test_database_url_leaves_encoded_password_unchanged(monkeypatch):
    monkeypatch.setenv(
        "DATABASE_URL", "postgresql+asyncpg://wrang:pa%40ss@localhost:5433/wrang"
    )
    assert Settings().database_url == (
        "postgresql+asyncpg://wrang:pa%40ss@localhost:5433/wrang"
    )
