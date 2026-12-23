import os

from app import config
from app.services import whatsapp_service


def use_env_file(monkeypatch, path):
    monkeypatch.setattr(config, "ENV_FILE", path)
    monkeypatch.setattr(config, "_env_cache", {"mtime": None, "values": {}})


def test_new_token_in_env_file_is_used_without_restart(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("WHATSAPP_ACCESS_TOKEN=old-token\n")
    use_env_file(monkeypatch, env)
    monkeypatch.delenv("WHATSAPP_ACCESS_TOKEN", raising=False)

    assert whatsapp_service.get_access_token() == "old-token"

    env.write_text("WHATSAPP_ACCESS_TOKEN=new-token\n")
    os.utime(env, (env.stat().st_atime, env.stat().st_mtime + 5))

    assert whatsapp_service.get_headers()["Authorization"] == "Bearer new-token"


def test_missing_env_file_falls_back_to_settings(tmp_path, monkeypatch):
    use_env_file(monkeypatch, tmp_path / "missing.env")
    monkeypatch.delenv("WHATSAPP_ACCESS_TOKEN", raising=False)

    expected = whatsapp_service.settings.WHATSAPP_ACCESS_TOKEN.get_secret_value()
    assert whatsapp_service.get_access_token() == expected


def test_real_environment_variable_wins(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("WHATSAPP_ACCESS_TOKEN=file-token\n")
    use_env_file(monkeypatch, env)
    monkeypatch.setenv("WHATSAPP_ACCESS_TOKEN", "render-token")

    assert whatsapp_service.get_access_token() == "render-token"
