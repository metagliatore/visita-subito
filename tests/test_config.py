import os
from pathlib import Path
import pytest
from core.config import Config, _load_dotenv, configs_for_users, env_token, section


def test_load_dotenv(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("TEST_KEY_123=VALORE_PROVA\n# Commento\nTEST_EMPTY=\n", encoding="utf-8")

    _load_dotenv(env_file)
    assert os.environ.get("TEST_KEY_123") == "VALORE_PROVA"


def test_config_active_monitors():
    cfg = Config(
        settings={"browser": {"headless": True}},
        monitors=[
            {"id": "m1", "enabled": True},
            {"id": "m2", "enabled": False},
            {"id": "m3"},  # Default enabled True
        ]
    )
    active = cfg.active_monitors
    assert len(active) == 2
    assert [m["id"] for m in active] == ["m1", "m3"]


def test_section():
    cfg = Config(settings={"session": {"keep_alive": 300}})
    assert section(cfg, "session") == {"keep_alive": 300}
    assert section(cfg, "missing") == {}


def test_env_token(monkeypatch):
    monkeypatch.setenv("MY_TEST_VAR", "env_value")
    assert env_token("MY_TEST_VAR", "yaml_value") == "env_value"

    monkeypatch.delenv("MY_TEST_VAR", raising=False)
    assert env_token("MY_TEST_VAR", "yaml_value") == "yaml_value"
    assert env_token("MY_NONEXISTENT_VAR", "") == ""


def test_load_empty_or_missing_yaml(tmp_path):
    from core.config import _load
    # File inesistente
    assert _load(tmp_path / "non_esiste.yaml") == {}

    # File vuoto
    empty_yaml = tmp_path / "empty.yaml"
    empty_yaml.write_text("# solo commenti\n", encoding="utf-8")
    assert _load(empty_yaml) == {}

    # File with list instead of dict
    list_yaml = tmp_path / "list.yaml"
    list_yaml.write_text("- item1\n- item2\n", encoding="utf-8")
    assert _load(list_yaml) == {}


def test_config_loads_user_profiles(tmp_path):
    (tmp_path / "users.yaml").write_text(
        "users:\n  - id: person\n    auth:\n      method: cie\n    telegram:\n      token: token\n      chat_id: '123'\n",
        encoding="utf-8",
    )

    cfg = Config.load(tmp_path)

    assert len(cfg.users) == 1
    assert cfg.users[0]["id"] == "person"
    assert cfg.users[0]["auth"]["method"] == "cie"


def test_configs_for_users_isolates_auth_telegram_and_data(tmp_path, monkeypatch):
    cfg = Config(
        settings={"session": {"keep_alive_seconds": 600}, "debug": {"dump_dir": "data/debug"}},
        users=[
            {
                "id": "mario",
                "auth": {"method": "spid", "spid": {"provider": "sielte"}},
                "telegram": {"token": "token-mario", "chat_id": "100"},
                "monitors": [{"id": "mario-visit", "enabled": False}],
            },
            {
                "id": "laura",
                "auth": {"method": "cie", "cie": {"mode": "app"}},
                "telegram": {"token": "token-laura", "chat_id": "200"},
                "monitors": [{"id": "laura-visit", "enabled": False}],
            },
        ],
    )
    monkeypatch.setenv("SPID_USERNAME", "legacy-user")
    monkeypatch.setenv("USER_MARIO_SPID_USERNAME", "mario-user")
    monkeypatch.setenv("USER_LAURA_CIE_USERNAME", "laura-user")

    profiles = configs_for_users(cfg)

    assert [item[0] for item in profiles] == ["mario", "laura"]
    mario = profiles[0][1]
    laura = profiles[1][1]
    assert mario.settings["session"]["keep_alive_seconds"] == 600
    assert mario.settings["session"]["cookie_files"] == str(Path("data") / "users" / "mario" / "cookies")
    assert laura.settings["session"]["cookie_files"] == str(Path("data") / "users" / "laura" / "cookies")
    assert mario.settings["telegram"]["chat_id"] == "100"
    assert laura.settings["telegram"]["chat_id"] == "200"
    assert mario.monitors[0]["id"] == "mario-visit"
    assert laura.monitors[0]["id"] == "laura-visit"

    from core.auth import AuthConfig

    mario_auth = AuthConfig.from_settings_and_env(
        mario.settings, env_prefix=mario.settings["_env_prefix"]
    )
    laura_auth = AuthConfig.from_settings_and_env(
        laura.settings, env_prefix=laura.settings["_env_prefix"]
    )
    assert mario_auth.spid_user == "mario-user"
    assert laura_auth.cie_user == "laura-user"
    assert laura_auth.spid_user == ""


@pytest.mark.parametrize(
    ("second_profile", "message"),
    [
        ({"id": "mario", "auth": {"method": "cie"}, "telegram": {"token": "t2", "chat_id": "200"}}, "duplicato"),
        ({"id": "laura", "auth": {"method": "cie"}, "telegram": {"token": "t2", "chat_id": "100"}}, "chat Telegram"),
    ],
)
def test_configs_for_users_rejects_identity_collisions(second_profile, message):
    cfg = Config(users=[
        {"id": "mario", "auth": {"method": "spid"}, "telegram": {"token": "t1", "chat_id": "100"}},
        second_profile,
    ])

    with pytest.raises(ValueError, match=message):
        configs_for_users(cfg)


def test_configs_for_users_allows_shared_telegram_bot():
    cfg = Config(users=[
        {"id": "mario", "auth": {"method": "spid"}, "telegram": {"token": "shared", "chat_id": "100"}},
        {"id": "laura", "auth": {"method": "cie"}, "telegram": {"token": "shared", "chat_id": "200"}},
    ])

    profiles = configs_for_users(cfg)

    assert len(profiles) == 2
    assert profiles[0][1].settings["telegram"]["token"] == profiles[1][1].settings["telegram"]["token"]
