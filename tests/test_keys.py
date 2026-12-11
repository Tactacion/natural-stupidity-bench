"""API keys come from the key file at call time, never from the shell environment."""

import os

import pytest

from nsb import keys

SECRET = "sk-or-from-the-key-file-123"


@pytest.fixture
def key_file(tmp_path, monkeypatch):
    path = tmp_path / "keys.toml"
    path.write_text(f'OPENROUTER_API_KEY = "{SECRET}"\nANTHROPIC_API_KEY = "sk-ant-file"\n')
    path.chmod(0o600)
    monkeypatch.setenv("NSB_KEYS_FILE", str(path))
    return path


def test_reads_the_key_from_the_file_without_touching_the_environment(key_file, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    before = dict(os.environ)
    assert keys.api_key("OPENROUTER_API_KEY") == SECRET
    assert dict(os.environ) == before  # nothing exported for child processes to inherit


def test_never_falls_back_to_the_shell_environment(tmp_path, monkeypatch):
    path = tmp_path / "keys.toml"
    path.write_text('ANTHROPIC_API_KEY = "sk-ant-file"\n')
    path.chmod(0o600)
    monkeypatch.setenv("NSB_KEYS_FILE", str(path))
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-from-the-shell")
    with pytest.raises(keys.KeyFileError) as e:
        keys.api_key("OPENROUTER_API_KEY")
    assert "sk-from-the-shell" not in str(e.value)


def test_refuses_a_key_file_others_can_read(key_file):
    key_file.chmod(0o644)
    with pytest.raises(keys.KeyFileError, match="chmod 600"):
        keys.api_key("OPENROUTER_API_KEY")


def test_errors_never_echo_a_secret(tmp_path, monkeypatch):
    path = tmp_path / "keys.toml"
    path.write_text(f'OPENROUTER_API_KEY = "{SECRET}\n')  # unterminated string
    path.chmod(0o600)
    monkeypatch.setenv("NSB_KEYS_FILE", str(path))
    with pytest.raises(keys.KeyFileError) as e:
        keys.api_key("OPENROUTER_API_KEY")
    assert SECRET not in str(e.value) and e.value.__cause__ is None
    monkeypatch.setenv("NSB_KEYS_FILE", str(tmp_path / "missing.toml"))
    with pytest.raises(keys.KeyFileError, match="no key file"):
        keys.api_key("OPENROUTER_API_KEY")


def test_openrouter_adapter_reads_the_key_file_at_call_time(key_file, monkeypatch):
    pytest.importorskip("openai")
    from nsb.models import openai_api

    seen = []

    class FakeOpenAI:
        def __init__(self, *, base_url, api_key):
            seen.append(api_key)

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-from-the-shell")
    model = openai_api.OpenRouterChatModel("x/y", allow_paid=True)
    monkeypatch.setattr(model, "_openai", FakeOpenAI)
    assert seen == []  # constructing the adapter reads no key
    model.new_client()
    assert seen == [SECRET]  # the file's key, not the shell's
    key_file.write_text('OPENROUTER_API_KEY = "sk-rotated"\n')
    model.new_client()
    assert seen[-1] == "sk-rotated"  # read again on every call


def test_anthropic_adapter_reads_the_key_file_at_call_time(key_file, monkeypatch):
    pytest.importorskip("anthropic")
    from nsb.models import anthropic_api

    seen = []

    class FakeModule:
        @staticmethod
        def Anthropic(*, api_key):
            seen.append(api_key)

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-from-the-shell")
    model = anthropic_api.AnthropicModel("claude-sonnet-5-5", allow_paid=True)
    monkeypatch.setattr(model, "_anthropic", FakeModule)
    model.new_client()
    assert seen == ["sk-ant-file"]
