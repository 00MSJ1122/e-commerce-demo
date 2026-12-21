"""Initialize or verify the private, loopback-only Compose instance. Never print credentials."""

import argparse
import hashlib
import os
import re
import secrets
import tempfile
from pathlib import Path

from dotenv import dotenv_values, set_key
from redis import Redis, RedisError
from redis.exceptions import NoPermissionError

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
URL_PATTERN = re.compile(r"redis://rag:([A-Za-z0-9_-]{32,})@127\.0\.0\.1:16379/0")
DEFAULT_URLS = {"", "redis://127.0.0.1:6379/0", "redis://127.0.0.1:16379/0"}


def config_text(password):
    hashed = hashlib.sha256(password.encode()).hexdigest()
    return (HERE / "redis.conf.template").read_text(encoding="utf-8").replace("{{PASSWORD_SHA256}}", hashed)


def prepare(root, *, check=False):
    env = root / ".env"
    if not env.is_file() or env.is_symlink():
        raise ValueError("A local .env is required. Configure the application before enabling its cache.")
    original = env.read_bytes()
    values = dotenv_values(env, interpolate=False)
    url = values.get("REDIS_URL") or ""
    match = URL_PATTERN.fullmatch(url)
    if not match and (check or url not in DEFAULT_URLS):
        raise ValueError("Expected a dedicated local Redis URL. Existing custom endpoint left unchanged.")
    password = match[1] if match else secrets.token_urlsafe(48)
    directory = root / "var/private/redis"
    files = {
        directory / "redis.conf": config_text(password),
        directory / "compose.yaml": (HERE / "compose.yaml").read_text(encoding="utf-8"),
    }
    for file, expected in files.items():
        if file.is_symlink() or (file.exists() and file.read_text(encoding="utf-8") != expected):
            raise ValueError(f"{file.name} differs from the expected configuration. No changes made.")
        if check and not file.is_file():
            raise ValueError(f"Missing private {file.name}.")
    if check:
        enabled = ("REDIS_ENABLED", "RETRIEVAL_CACHE_ENABLED")
        if (
            any((values.get(k) or "").lower() != "true" for k in enabled)
            or values.get("KNOWLEDGE_RETRIEVAL_MODE") != "HYBRID"
            or values.get("KNOWLEDGE_COMPANY_ENGINE") == "shadow"
            or len(values.get("REDIS_CACHE_SIGNING_KEY") or "") < 32
        ):
            raise ValueError("Check cache switches, HYBRID mode, engine and shared signing key.")
        return url

    if values.get("KNOWLEDGE_COMPANY_ENGINE") == "shadow":
        raise ValueError("Shadow mode bypasses Redis. Choose legacy or llama first.")
    if values.get("REDIS_CACHE_SIGNING_KEY") and len(values["REDIS_CACHE_SIGNING_KEY"]) < 32:
        raise ValueError("Existing signing key is too short. No changes made.")
    updates = {
        "REDIS_URL": f"redis://rag:{password}@127.0.0.1:16379/0",
        "KNOWLEDGE_RETRIEVAL_MODE": "HYBRID",
        "REDIS_ENABLED": "true",
        "RETRIEVAL_CACHE_ENABLED": "true",
        "REDIS_SOFT_LOCK_ENABLED": "true",
    }
    if not values.get("REDIS_CACHE_SIGNING_KEY"):
        updates["REDIS_CACHE_SIGNING_KEY"] = secrets.token_urlsafe(48)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    created = []
    with tempfile.NamedTemporaryFile(dir=root, prefix=".env.rag-", delete=False) as tmp:
        temp = Path(tmp.name)
        tmp.write(original)
    try:
        for key, value in updates.items():
            if values.get(key) != value:
                set_key(str(temp), key, value, quote_mode="never")
        if dotenv_values(temp, interpolate=False) != {**values, **updates} or env.read_bytes() != original:
            raise ValueError("Configuration changed during setup. Retry after reviewing .env.")
        for file, expected in files.items():
            if not file.exists():
                with file.open("x", encoding="utf-8") as out:
                    created.append(file)
                    out.write(expected)
        if temp.read_bytes() != original:
            os.replace(temp, env)
    except BaseException:
        for file in created:
            file.unlink(missing_ok=True)
        raise
    finally:
        temp.unlink(missing_ok=True)
    return updates["REDIS_URL"]


def probe(url):
    with Redis.from_url(url, socket_timeout=2, socket_connect_timeout=2) as client:
        if not client.ping():
            raise ValueError("Redis did not respond.")
        try:
            client.get("outside-rag-namespace:" + secrets.token_hex(16))
        except NoPermissionError:
            pass
        else:
            raise ValueError("Redis ACL is too broad.")
        key = "commerce:sandbox:probe:" + secrets.token_hex(16)
        token = secrets.token_hex(16)
        if not client.set(key, token, nx=True, ex=5) or client.getrange(key, 0, -1) != token.encode():
            raise ValueError("Redis read/write probe failed.")
        release = "if redis.call('get',KEYS[1])==ARGV[1] then return redis.call('del',KEYS[1]) end return 0"
        if client.eval(release, 1, key, token) != 1:
            raise ValueError("Redis lock release probe failed.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["init", "check"])
    args = parser.parse_args()
    try:
        endpoint = prepare(ROOT, check=args.action == "check")
        if args.action == "check":
            probe(endpoint)
            print("Redis authentication, ACL, reads, writes and token-checked release passed.")
        else:
            print("Private config ready. Run docker compose -f var/private/redis/compose.yaml up -d")
    except RedisError as exc:
        raise SystemExit("Redis check failed: " + type(exc).__name__) from None
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
