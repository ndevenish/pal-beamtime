"""The server file's auth section, the files it names, and their commands."""

import stat

import pytest
import yaml
from click.testing import CliRunner

from pal.auth import (
    Access,
    AuthConfig,
    Identity,
    hash_password,
    read_tokens,
    read_users,
    secret_key,
    sign,
    token_hash,
    unsign,
    verify_password,
)
from pal.cli import main
from pal.visits import VisitsFile, load_visits


def test_password_hash_round_trips():
    stored = hash_password("correct horse")
    kind, n, r, p, salt, digest = stored.split("$")
    assert (kind, n, r, p) == ("scrypt", str(2**15), "8", "1")
    assert verify_password("correct horse", stored)
    assert not verify_password("correct hors", stored)
    assert not verify_password("x", "nonsense")
    # Each hash has its own salt
    assert hash_password("correct horse") != stored


def test_signed_values_reject_tampering_and_expiry():
    key = b"k" * 32
    value = sign(key, {"u": "abc", "exp": 2000})
    assert unsign(key, value, now=1000) == {"u": "abc", "exp": 2000}
    assert unsign(key, value, now=3000) is None
    body, mac = value.split(".")
    forged = sign(key, {"u": "root", "exp": 2000}).split(".")[0]
    assert unsign(key, f"{forged}.{mac}", now=1000) is None
    assert unsign(b"other" * 8, value, now=1000) is None
    assert unsign(key, "garbage", now=1000) is None


def test_secret_key_is_made_private(tmp_path):
    path = tmp_path / "auth" / "secret"
    key = secret_key(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert secret_key(path) == key


def write_server(tmp_path, **data):
    path = tmp_path / "visits.yaml"
    path.write_text(yaml.safe_dump({"visits": ["a/pal.yaml"], **data}))
    return path


def test_visit_entries_may_carry_lists(tmp_path):
    path = write_server(
        tmp_path,
        visits=[
            {"config": "a/pal.yaml", "viewers": ["@sfx"], "editors": ["abc"]},
            "b/pal.yaml",
        ],
        auth={"mode": "users", "admins": ["root"]},
    )
    spec = load_visits(path)
    # Only the paths in `visits`, as before
    assert spec.visits == [tmp_path / "a" / "pal.yaml", tmp_path / "b" / "pal.yaml"]
    lists = spec.access_for(tmp_path / "a" / "pal.yaml")
    assert lists is not None and lists.viewers == ["@sfx"] and lists.editors == ["abc"]
    assert spec.access_for(tmp_path / "b" / "pal.yaml") is None
    # The auth files are relative to the server file
    assert spec.auth.users_file == tmp_path / "auth" / "users.yaml"


def test_password_mode_takes_no_lists(tmp_path):
    with pytest.raises(ValueError, match="password"):
        VisitsFile.model_validate(
            {"visits": ["a"], "auth": {"mode": "password", "admins": ["x"]}}
        )
    with pytest.raises(ValueError, match="password"):
        VisitsFile.model_validate(
            {
                "visits": [{"config": "a", "editors": ["x"]}],
                "auth": {"mode": "password"},
            }
        )
    with pytest.raises(ValueError, match="oidc"):
        VisitsFile.model_validate({"visits": ["a"], "auth": {"mode": "oidc"}})


def test_roles():
    spec = VisitsFile.model_validate(
        {
            "visits": [
                {"config": "a", "viewers": ["@sfx", "viewer"], "editors": ["editor"]},
                "b",
            ],
            "auth": {"mode": "users", "admins": ["root"]},
        }
    )
    access = Access(
        spec.auth, {"a": spec.visit_access[0], "b": None}, spec.default_access
    )

    def user(name, *groups):
        return Identity("session", name, groups=frozenset(groups))

    assert access.role(user("root"), "b") == "edit"
    assert access.role(user("editor"), "a") == "edit"
    assert access.role(user("viewer"), "a") == "view"
    assert access.role(user("someone", "sfx"), "a") == "view"
    assert access.role(user("someone"), "a") is None
    # No lists, no default_access: admins only
    assert access.role(user("editor"), "b") is None
    access.default_access = "view"
    assert access.role(user("editor"), "b") == "view"
    assert access.role(user("root"), "nonexistent") is None

    token = Identity("token", "live", token_visits=frozenset({"a"}), token_role="view")
    assert access.role(token, "a") == "view" and access.role(token, "b") is None

    password = Access(AuthConfig(mode="password"), {"a": None})
    assert password.role(Identity("password"), "a") == "edit"
    password.default_access = "view"
    assert password.role(Identity("password"), "a") == "view"


def test_user_and_token_commands(tmp_path):
    path = write_server(tmp_path, auth={"mode": "users"})
    runner = CliRunner()
    env = {"PAL_VISITS": str(path)}

    result = runner.invoke(
        main,
        ["user", "add", "abc", "--display", "Ann", "--group", "sfx"],
        input="hunter2hunter2\nhunter2hunter2\n",
        env=env,
    )
    assert result.exit_code == 0, result.output
    users = read_users(tmp_path / "auth" / "users.yaml")
    assert users["abc"].name == "Ann" and users["abc"].groups == ["sfx"]
    assert verify_password("hunter2hunter2", users["abc"].hash)
    assert stat.S_IMODE((tmp_path / "auth" / "users.yaml").stat().st_mode) == 0o600

    result = runner.invoke(
        main, ["user", "passwd", "abc"], input="newpassword\nnewpassword\n", env=env
    )
    assert result.exit_code == 0, result.output
    users = read_users(tmp_path / "auth" / "users.yaml")
    assert verify_password("newpassword", users["abc"].hash)
    # Too short
    result = runner.invoke(main, ["user", "add", "x"], input="a\na\n", env=env)
    assert result.exit_code != 0
    assert runner.invoke(main, ["user", "remove", "abc"], env=env).exit_code == 0
    assert read_users(tmp_path / "auth" / "users.yaml") == {}

    result = runner.invoke(
        main,
        ["token", "create", "live", "--visit", "a", "--role", "edit"],
        env=env,
    )
    assert result.exit_code == 0, result.output
    token = result.stdout.strip()
    tokens = read_tokens(tmp_path / "auth" / "tokens.yaml")
    assert tokens["live"].sha256 == token_hash(token)
    assert tokens["live"].visits == ["a"] and tokens["live"].role == "edit"
    assert "live: edit on a" in runner.invoke(main, ["token", "list"], env=env).output
    assert runner.invoke(main, ["token", "revoke", "live"], env=env).exit_code == 0
    assert read_tokens(tmp_path / "auth" / "tokens.yaml") == {}

    result = runner.invoke(
        main, ["auth", "set-password"], input="sharedpass\nsharedpass\n", env=env
    )
    assert result.exit_code == 0, result.output
    assert verify_password(
        "sharedpass", (tmp_path / "auth" / "password").read_text().strip()
    )
