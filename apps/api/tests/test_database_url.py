from app.config import Settings


def test_pasted_neon_string_gets_the_psycopg_driver():
    raw = "postgresql://u:p@ep-x-pooler.us-west-2.aws.neon.tech/neondb?sslmode=require&channel_binding=require"
    url = Settings(database_url=raw).database_url
    assert url == "postgresql+psycopg://u:p@ep-x-pooler.us-west-2.aws.neon.tech/neondb?sslmode=require&channel_binding=require"


def test_short_scheme_and_explicit_driver():
    assert Settings(database_url="postgres://u:p@h/db").database_url == "postgresql+psycopg://u:p@h/db"
    explicit = "postgresql+psycopg://u:p@h/db"
    assert Settings(database_url=explicit).database_url == explicit
