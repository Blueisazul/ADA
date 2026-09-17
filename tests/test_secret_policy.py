import pytest
from pathlib import Path

from ada.security.secret_policy import (
    SecretClassification,
    classify_path,
    is_secret_file,
    assert_not_secret,
)
from ada.tools.filesystem.read import read_files
from ada.tools.filesystem.list import list_files
from ada.tools.filesystem.write import write_file
from ada.tools.filesystem.patch import apply_patch
from ada.tools.search.text import search


def test_classify_secret_files():
    secrets = [
        ".env",
        ".env.local",
        ".env.production",
        ".env.staging",
        ".env.test",
        ".env.development",
        "id_rsa",
        "id_ed25519",
        "id_ecdsa",
        "id_dsa",
        "server.pem",
        "app.key",
        "cert.pfx",
        "cert.p12",
        "credentials.json",
        "service-account-prod.json",
        "service-account.json",
        # Windows case variants
        ".ENV",
        "ID_RSA",
        "CERT.PEM",
        "APP.KEY",
        "CREDENTIALS.JSON",
    ]
    for sec in secrets:
        assert classify_path(sec) == SecretClassification.SECRET, f"Failed for {sec}"
        assert is_secret_file(sec) is True


def test_classify_safe_examples():
    safe_examples = [
        ".env.example",
        ".env.sample",
        ".env.template",
        "credentials.json.example",
        "credentials.json.sample",
        "credentials.json.template",
        ".ENV.EXAMPLE",
        "app.key.example",
    ]
    for safe in safe_examples:
        assert classify_path(safe) == SecretClassification.SAFE_EXAMPLE, f"Failed for {safe}"
        assert is_secret_file(safe) is False


def test_classify_public_keys():
    pub_keys = [
        "id_rsa.pub",
        "id_ed25519.pub",
        "id_ecdsa.pub",
        "id_dsa.pub",
        "id_rsa.PUB",
    ]
    for pub in pub_keys:
        assert classify_path(pub) == SecretClassification.PUBLIC_KEY, f"Failed for {pub}"
        assert is_secret_file(pub) is False


def test_classify_normal_files():
    normal_files = [
        "main.py",
        "README.md",
        "config.json",
        "package.json",
        "environment.py",
        "dotenv_loader.py",
    ]
    for norm in normal_files:
        assert classify_path(norm) == SecretClassification.NORMAL, f"Failed for {norm}"
        assert is_secret_file(norm) is False


def test_read_files_secret_denied(tmp_path: Path):
    env_file = tmp_path / ".env"
    env_file.write_text("SECRET_KEY=12345", encoding="utf-8")

    with pytest.raises(PermissionError) as exc_info:
        read_files(tmp_path, [".env"])
    assert "Access denied to sensitive file" in str(exc_info.value)

    # Windows case insensitivity check
    with pytest.raises(PermissionError):
        read_files(tmp_path, [".ENV"])


def test_read_files_safe_example_allowed(tmp_path: Path):
    example_file = tmp_path / ".env.example"
    example_file.write_text("SECRET_KEY=placeholder", encoding="utf-8")

    content = read_files(tmp_path, [".env.example"])
    assert "SECRET_KEY=placeholder" in content


def test_read_files_public_key_allowed(tmp_path: Path):
    pub_file = tmp_path / "id_rsa.pub"
    pub_file.write_text("ssh-rsa AAAAB3NzaC1yc2E...", encoding="utf-8")

    content = read_files(tmp_path, ["id_rsa.pub"])
    assert "ssh-rsa AAAAB3NzaC1yc2E..." in content


def test_write_file_secret_denied(tmp_path: Path):
    with pytest.raises(PermissionError) as exc_info:
        write_file(tmp_path, ".env", "SECRET=1")
    assert "Access denied to sensitive file" in str(exc_info.value)


def test_apply_patch_secret_denied(tmp_path: Path):
    with pytest.raises(PermissionError) as exc_info:
        apply_patch(tmp_path, "id_rsa", "patch_content")
    assert "Access denied to sensitive file" in str(exc_info.value)


def test_list_files_filters_secrets(tmp_path: Path):
    (tmp_path / "main.py").write_text("print(1)", encoding="utf-8")
    (tmp_path / ".env").write_text("KEY=1", encoding="utf-8")
    (tmp_path / "id_rsa").write_text("PRIV", encoding="utf-8")
    (tmp_path / "server.pem").write_text("CERT", encoding="utf-8")
    (tmp_path / ".env.example").write_text("KEY=mock", encoding="utf-8")
    (tmp_path / "id_rsa.pub").write_text("PUB", encoding="utf-8")

    files = list_files(tmp_path)
    assert "main.py" in files
    assert ".env.example" in files
    assert "id_rsa.pub" in files
    assert ".env" not in files
    assert "id_rsa" not in files
    assert "server.pem" not in files


def test_search_filters_secrets(tmp_path: Path):
    (tmp_path / "app.py").write_text("SECRET_KEY = 42", encoding="utf-8")
    (tmp_path / ".env").write_text("SECRET_KEY = 100", encoding="utf-8")

    matches = search(tmp_path, "SECRET_KEY")
    assert len(matches) == 1
    assert "app.py" in matches[0]
    assert ".env" not in str(matches)


def test_command_spec_rejects_secret_arguments(tmp_path: Path):
    from ada.tools.execution.command import CommandSpec, CommandPolicyError, validate_command_spec

    spec_env = CommandSpec.create(
        executable="python",
        arguments=["test.py", ".env"],
        workspace=tmp_path,
    )
    with pytest.raises(CommandPolicyError) as exc_info:
        validate_command_spec(spec_env)
    assert "Access denied to sensitive file" in str(exc_info.value)

    spec_abs_env = CommandSpec.create(
        executable="python",
        arguments=["test.py", str(tmp_path / ".env")],
        workspace=tmp_path,
    )
    with pytest.raises(CommandPolicyError):
        validate_command_spec(spec_abs_env)
