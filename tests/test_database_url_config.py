"""
Unit tests for database URL normalization (Neon PostgreSQL 18 + Render compatibility).
"""

from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import Settings
from app.core.database import get_async_connect_args


def test_neon_url_maps_sslmode_and_strips_channel_binding_for_asyncpg():
    s = Settings(
        DATABASE_URL=(
            "postgresql://user%40org:p%23ss%3A123@ep-test.aws.neon.tech/neondb"
            "?sslmode=require&channel_binding=require&application_name=nammaclean"
        )
    )

    async_url = s.async_database_url
    sync_url = s.sync_database_url

    assert async_url == (
        "postgresql+asyncpg://user%40org:p%23ss%3A123@ep-test.aws.neon.tech/neondb"
        "?application_name=nammaclean&ssl=require"
    )
    assert sync_url == (
        "postgresql+psycopg2://user%40org:p%23ss%3A123@ep-test.aws.neon.tech/neondb"
        "?application_name=nammaclean&channel_binding=require&sslmode=require"
    )

    parsed_async = make_url(async_url)
    engine = create_async_engine(parsed_async)
    _, connect_kwargs = engine.dialect.create_connect_args(parsed_async)
    assert connect_kwargs.get("ssl") == "require"
    assert "sslmode" not in connect_kwargs
    assert "channel_binding" not in connect_kwargs


def test_render_postgres_prefix_without_ssl_params_preserved():
    s = Settings(DATABASE_URL="postgres://admin:secret@dpg-xyz.singapore-postgres.render.com/nammaclean_db")

    assert s.async_database_url == (
        "postgresql+asyncpg://admin:secret@dpg-xyz.singapore-postgres.render.com/nammaclean_db"
    )
    assert s.sync_database_url == (
        "postgresql+psycopg2://admin:secret@dpg-xyz.singapore-postgres.render.com/nammaclean_db"
    )


def test_already_prefixed_async_url_preserves_explicit_ssl_param():
    s = Settings(
        DATABASE_URL="postgresql+asyncpg://u:p@ep-test.aws.neon.tech/neondb?ssl=verify-full&sslmode=require"
    )

    assert s.async_database_url == (
        "postgresql+asyncpg://u:p@ep-test.aws.neon.tech/neondb?ssl=verify-full"
    )


def test_fallback_postgres_fields_used_when_database_url_unset():
    s = Settings(
        DATABASE_URL=None,
        POSTGRES_USER="nammaclean_admin",
        POSTGRES_PASSWORD="pw",
        POSTGRES_HOST="localhost",
        POSTGRES_PORT=5433,
        POSTGRES_DB="nammaclean_test_db",
    )

    assert s.async_database_url == "postgresql+asyncpg://nammaclean_admin:pw@localhost:5433/nammaclean_test_db"
    assert s.sync_database_url == "postgresql+psycopg2://nammaclean_admin:pw@localhost:5433/nammaclean_test_db"


def test_get_async_connect_args_disables_statement_cache_only_for_pooler():
    assert get_async_connect_args(
        "postgresql+asyncpg://u:p@ep-shy-sky-bddf022d-pooler.c-8.us-east-2.aws.neon.tech/neondb?ssl=require"
    ) == {"statement_cache_size": 0}
    assert get_async_connect_args(
        "postgresql+asyncpg://user%40org:p%23ss%3A123@ep-test-pooler.aws.neon.tech/neondb?application_name=nammaclean&ssl=require"
    ) == {"statement_cache_size": 0}
    assert get_async_connect_args(
        "postgresql+asyncpg://u:p@ep-shy-sky-bddf022d.c-8.us-east-2.aws.neon.tech/neondb?ssl=require"
    ) == {}
    assert get_async_connect_args(
        "postgresql+asyncpg://admin:secret@dpg-xyz.singapore-postgres.render.com/nammaclean_db"
    ) == {}
    assert get_async_connect_args(
        "postgresql+asyncpg://nammaclean_admin:pw@localhost:5433/nammaclean_test_db"
    ) == {}
