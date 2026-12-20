import psycopg.conninfo

from trbot_core.settings import Settings


def test_dsn_from_parts_survives_special_characters():
    pw = "S3nh@:/#?% 'x\\y"
    s = Settings(_env_file=None, database_url="", postgres_host="timescaledb", postgres_password=pw)
    parsed = psycopg.conninfo.conninfo_to_dict(s.db_dsn)
    assert parsed["host"] == "timescaledb"
    assert parsed["password"] == pw
    assert parsed["dbname"] == "trbot"


def test_explicit_database_url_wins():
    s = Settings(_env_file=None, database_url="postgresql://a:b@h:1/d", postgres_password="x")
    assert s.db_dsn == "postgresql://a:b@h:1/d"
