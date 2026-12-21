import runpy
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from dotenv import dotenv_values

SCRIPT = Path(__file__).resolve().parents[2] / "deploy/rag-redis/setup_cache.py"
prepare = runpy.run_path(str(SCRIPT))["prepare"]


def test_init_and_check_preserve_existing_settings(tmp_path):
    env = tmp_path / ".env"
    env.write_text("OTHER=value\nKNOWLEDGE_COMPANY_ENGINE=llama\nREDIS_URL=redis://127.0.0.1:6379/0\n")
    url = prepare(tmp_path)
    values = dotenv_values(env)
    assert values["OTHER"] == "value"
    assert values["KNOWLEDGE_COMPANY_ENGINE"] == "llama"
    assert values["KNOWLEDGE_RETRIEVAL_MODE"] == "HYBRID"
    assert values["REDIS_ENABLED"] == values["RETRIEVAL_CACHE_ENABLED"] == "true"
    assert values["REDIS_SOFT_LOCK_ENABLED"] == "true"
    password = urlsplit(url).password
    assert password and len(password) >= 32
    assert len(values["REDIS_CACHE_SIGNING_KEY"]) >= 32
    assert password != values["REDIS_CACHE_SIGNING_KEY"]
    private = tmp_path / "var/private/redis"
    files = (env, private / "redis.conf", private / "compose.yaml")
    original = [file.read_bytes() for file in files]
    assert all(password.encode() not in data for data in original[1:])
    assert prepare(tmp_path, check=True) == prepare(tmp_path) == url
    assert original == [file.read_bytes() for file in files]


@pytest.mark.parametrize(
    "setting",
    [
        "REDIS_URL=rediss://example.invalid:6380/0",
        "KNOWLEDGE_COMPANY_ENGINE=shadow",
        "REDIS_CACHE_SIGNING_KEY=short",
    ],
)
def test_unsafe_init_does_not_write(tmp_path, setting):
    env = tmp_path / ".env"
    env.write_text(setting)
    with pytest.raises(ValueError):
        prepare(tmp_path)
    assert env.read_text() == setting
    assert not (tmp_path / "var").exists()


def test_check_does_not_initialize_and_init_keeps_custom_acl(tmp_path):
    env = tmp_path / ".env"
    env.touch()
    with pytest.raises(ValueError):
        prepare(tmp_path, check=True)
    assert not env.read_bytes()
    prepare(tmp_path)
    original = env.read_bytes()
    config = tmp_path / "var/private/redis/redis.conf"
    config.write_text("custom")
    for check in (False, True):
        with pytest.raises(ValueError, match="redis.conf differs"):
            prepare(tmp_path, check=check)
    assert config.read_text() == "custom"
    assert env.read_bytes() == original
