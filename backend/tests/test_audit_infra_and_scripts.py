"""Static checks and offline unit tests for deployment configs, scripts, and update-deps.py."""
from __future__ import annotations

import importlib.util
import os
import re
import stat
import tempfile
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _read_text(rel_path: str) -> str:
    return (ROOT / rel_path).read_text(encoding="utf-8")


def _extract_shell_function(script: str, name: str) -> str:
    match = re.search(rf"^{re.escape(name)}\(\)\s*\{{(.*?)^\}}", script, re.MULTILINE | re.DOTALL)
    assert match is not None, f"Shell function {name}() not found"
    return match.group(1)


def _extract_compose_service_block(compose: str, service: str) -> str:
    services_match = re.search(r"^services:\n(.*?)(?=^\S|\Z)", compose, re.MULTILINE | re.DOTALL)
    assert services_match is not None, "services: section missing in docker-compose.yml"
    services_body = services_match.group(1)
    svc_match = re.search(
        rf"^  {re.escape(service)}:\n(.*?)(?=^  [A-Za-z0-9_-]+:|\Z)",
        services_body,
        re.MULTILINE | re.DOTALL,
    )
    assert svc_match is not None, f"Service {service!r} missing in docker-compose.yml"
    return svc_match.group(1)


def _extract_brace_blocks(text: str, header_pattern: str) -> list[str]:
    blocks: list[str] = []
    pos = 0
    while True:
        match = re.search(header_pattern, text[pos:], re.MULTILINE)
        if not match:
            break
        start = pos + match.end() - 1
        assert text[start] == "{", f"Expected '{{' at end of {header_pattern}"
        depth = 0
        end = start
        for idx in range(start, len(text)):
            ch = text[idx]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    end = idx + 1
                    break
        assert depth == 0, f"Unbalanced braces matching {header_pattern}"
        blocks.append(text[start:end])
        pos = end
    return blocks


def _extract_nginx_server_blocks(conf: str) -> list[str]:
    return _extract_brace_blocks(conf, r"^server\s*\{")


def _extract_location_block(server_block: str, pattern: str) -> str:
    match = re.search(rf"location\s+{re.escape(pattern)}\s*\{{([^}}]*)\}}", server_block, re.DOTALL)
    assert match is not None, f"Missing location {pattern}"
    return match.group(1)


def _load_update_deps():
    path = ROOT / "scripts" / "update-deps.py"
    spec = importlib.util.spec_from_file_location("update_deps", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_docker_compose_binding_redis_network_and_logging():
    compose = _read_text("docker-compose.yml")

    assert '"${SNOOMP_BIND_IP:-127.0.0.1}:${SNOOMP_PORT:-8008}:8000"' in compose

    for key in ("REDIS_URL", "CELERY_BROKER_URL", "CELERY_RESULT_BACKEND"):
        assert re.search(
            rf'{key}:\s*"redis://:\$\{{REDIS_PASSWORD:\?[^}}]+\}}@redis:6379/0"',
            compose,
        ), f"{key} must require REDIS_PASSWORD"

    redis_block = _extract_compose_service_block(compose, "redis")
    assert 'REDIS_PASSWORD: "${REDIS_PASSWORD:?' in redis_block
    assert 'REDISCLI_AUTH: "${REDIS_PASSWORD:?' in redis_block
    assert "--requirepass" in redis_block
    assert "$$REDIS_PASSWORD" in redis_block
    assert "redis-cli ping | grep -q PONG" in redis_block
    assert "logging: *logging" in redis_block

    db_block = _extract_compose_service_block(compose, "db")
    assert "logging: *logging" in db_block

    networks_match = re.search(r"^networks:\n(.*)$", compose, re.MULTILINE | re.DOTALL)
    assert networks_match is not None
    networks_block = networks_match.group(1)
    assert "snoomp_net:" in networks_block
    assert re.search(r"subnet:\s*\"\$\{SNOOMP_SUBNET:-172\.28\.0\.0/24\}\"", networks_block)
    assert re.search(r"gateway:\s*\"\$\{SNOOMP_GATEWAY:-172\.28\.0\.1\}\"", networks_block)


def test_env_example_defaults_and_hints():
    env_example = _read_text(".env.example")

    assert re.search(r"^REDIS_PASSWORD=$", env_example, re.MULTILINE)
    assert re.search(r"^SNOOMP_BIND_IP=127\.0\.0\.1$", env_example, re.MULTILINE)
    assert "172.28.0.1/32" in env_example
    assert len(re.findall(r"openssl rand -hex \d+", env_example)) >= 3


def test_backup_sh_permissions_and_umask():
    script = _read_text("scripts/backup.sh")

    assert re.search(r"^umask 077$", script, re.MULTILINE)
    assert 'chmod 700 "$OUTPUT_DIR"' in script
    assert 'chmod 600 "${TMP_ARCHIVE}"' in script
    assert 'chmod 600 "${ARCHIVE_PATH}"' in script


@pytest.mark.parametrize("rel_path", ["deploy/nginx/snoomp.conf", "deploy/nginx/snoomp-vt.conf"])
def test_nginx_configs_body_limits_hsts_logging_and_xff(rel_path: str):
    conf = _read_text(rel_path)
    assert "$proxy_add_x_forwarded_for" not in conf

    snoomp_tls_blocks = [
        block for block in _extract_nginx_server_blocks(conf)
        if re.search(r"\blisten\s+443\s+ssl\b", block)
    ]
    assert len(snoomp_tls_blocks) == 1
    tls_block = snoomp_tls_blocks[0]

    assert "client_max_body_size 2M;" in tls_block
    assert "add_header Strict-Transport-Security" in tls_block
    assert re.search(r"^\s*error_log\s+\S+\s+crit;", tls_block, re.MULTILINE)

    import_loc = _extract_location_block(tls_block, "= /api/backup/import")
    assert "client_max_body_size 120M;" in import_loc
    assert "proxy_set_header X-Forwarded-For $remote_addr;" in import_loc

    push_loc = _extract_location_block(tls_block, "^~ /api/dashboard/push/")
    assert "client_max_body_size 64k;" in push_loc
    assert "proxy_set_header X-Forwarded-For $remote_addr;" in push_loc

    ws_loc = _extract_location_block(tls_block, "= /api/ws")
    assert re.search(r"error_log\s+\S+\s+crit;", ws_loc)
    assert "proxy_set_header X-Forwarded-For $remote_addr;" in ws_loc

    root_loc = _extract_location_block(tls_block, "/")
    assert "proxy_set_header X-Forwarded-For $remote_addr;" in root_loc


def test_caddyfile_body_limits_hsts_and_xff():
    caddy = _read_text("deploy/caddy/Caddyfile")

    assert "Strict-Transport-Security" in caddy
    assert re.search(r"handle\s+/api/backup/import\s*\{[^}]*max_size\s+120MB", caddy, re.DOTALL)
    assert re.search(r"handle\s+/api/dashboard/push/\*\s*\{[^}]*max_size\s+64KB", caddy, re.DOTALL)
    assert re.search(r"handle\s*\{[^}]*max_size\s+2MB", caddy, re.DOTALL)

    proxy_blocks = _extract_brace_blocks(caddy, r"reverse_proxy\s+\S+\s*\{")
    assert len(proxy_blocks) == 3
    for block in proxy_blocks:
        assert "header_up X-Forwarded-For {remote_host}" in block


def test_install_sh_bootstrap_env_secrets_proxy_and_systemd():
    script = _read_text("install.sh")

    assert 'ORIG_ARGS=("$@")' in script
    assert "IS_PIPED=false" in script
    assert 'if [ -z "${BASH_SOURCE[0]:-}" ] || [ ! -f "${BASH_SOURCE[0]}" ]; then' in script
    assert "IS_PIPED=true" in script
    assert 'if [ "$IS_PIPED" = true ]' in script
    assert 'exec ./install.sh "${ORIG_ARGS[@]}"' in script

    assert "install -m 600 .env.example .env" in script
    assert "chmod 600 .env" in script

    set_env_body = _extract_shell_function(script, "set_env_var")
    assert "sed -i" not in set_env_body
    assert "sed " not in set_env_body
    assert "umask 077" in set_env_body
    assert 'chmod 600 "$tmp_file"' in set_env_body

    assert "--admin-password-file)" in script
    assert "ARG_ADMIN_PASS_FILE" in script
    assert 'NEW_REDIS_PASS="$(openssl rand -hex 32)"' in script
    assert 'set_env_var "REDIS_PASSWORD" "$NEW_REDIS_PASS"' in script

    assert '[ -z "$CURRENT_BIND" ] && CURRENT_BIND="127.0.0.1"' in script
    assert 'elif [ "$CHOSEN_BIND" = "127.0.0.1" ]; then' in script
    assert 'set_env_var "TRUSTED_PROXIES" "172.28.0.1/32"' in script

    unit_match = re.search(r'tee "\$SERVICE_FILE" >/dev/null <<EOF\n(.*?)\nEOF', script, re.DOTALL)
    assert unit_match is not None
    unit_text = unit_match.group(1)
    assert "ExecStart=" in unit_text
    assert "ExecStop=" in unit_text
    assert "bash -c" not in unit_text


def test_package_sh_ownership_exclusions_and_env_example():
    script = _read_text("scripts/package.sh")

    assert "--owner=0 --group=0 --numeric-owner" in script
    for pattern in ("*.key", "*.pem", "*.enc", "backups", "data", ".env", ".env.*", "snoomp-kek*"):
        assert f'--exclude="{pattern}"' in script

    tar_source_match = re.search(
        r"tar -cf - \\(.*?)\|\s*\(cd \"\$PKG_DIR\" && tar -xf -\)",
        script,
        re.DOTALL,
    )
    assert tar_source_match is not None
    tar_sources = tar_source_match.group(1).splitlines()[-1].split()
    assert "docs" not in tar_sources
    assert 'cp -a .env.example "$PKG_DIR/.env.example"' in script


def test_deploy_remote_sh_streaming_quoting_and_target_validation():
    script = _read_text("scripts/deploy-remote.sh")

    assert "/tmp/snoomp-deploy.tar.gz" not in script
    assert 'tar -xzf - -C ${Q_REMOTE_DIR} --strip-components=1 --no-same-owner --no-same-permissions' in script
    assert '< "$TMP_PKG"' in script
    assert "printf -v Q_REMOTE_DIR '%q' \"$REMOTE_DIR\"" in script
    assert 'if [[ "$SSH_TARGET" == -* ]]; then' in script
    assert 'ssh -o BatchMode=yes -o ConnectTimeout=8 -- "${SSH_TARGET}"' in script
    assert 'ssh -- "${SSH_TARGET}"' in script


def test_restore_sh_hardening_and_post_restore_hygiene():
    script = _read_text("scripts/restore.sh")

    assert re.search(r"^umask 077$", script, re.MULTILINE)
    assert 'ARCHIVE_LIST="$(tar -tzf "$FILE")"' in script
    assert "/*|..|../*|*/..|*/../*)" in script
    assert '[[ "$PG_USER" =~ ^[A-Za-z0-9_]+$ ]]' in script
    assert '[[ "$PG_DB" =~ ^[A-Za-z0-9_]+$ ]]' in script
    assert "token_version =" in script
    assert "reset_token = NULL" in script
    assert "reset_token_expires = NULL" in script
    assert "ACTIVE_USERS=" in script
    assert "Active accounts in restored database" in script

    # The EXIT trap recreates services with up -d so a restored .env is picked up.
    finish_body = _extract_shell_function(script, "finish")
    assert "$COMPOSE up -d api worker backup" in finish_body
    assert "$COMPOSE start" not in script


def test_gitignore_sensitive_and_backup_entries():
    lines = {line.strip() for line in _read_text(".gitignore").splitlines()}
    expected = {
        ".env.*",
        "!.env.example",
        "backups/",
        "*.tar.gz",
        "*.key",
        "*.pem",
        "*.enc",
        "snoomp-kek*",
    }
    missing = expected - lines
    assert not missing, f"Missing .gitignore entries: {sorted(missing)}"


def test_update_deps_uses_private_cache_outside_tempdir(monkeypatch, tmp_path):
    assert "gettempdir" not in _read_text("scripts/update-deps.py")

    mod = _load_update_deps()
    cache_root = tmp_path / "cache"
    sys_tmp = tmp_path / "sys_tmp"
    sys_tmp.mkdir()
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache_root))
    monkeypatch.setenv("LOCALAPPDATA", str(cache_root))
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(sys_tmp))

    home = cache_root / "snoomp" / f"uv-{mod.UV_VERSION}"
    bin_dir = home / ("Scripts" if os.name == "nt" else "bin")
    uv_bin = bin_dir / ("uv.exe" if os.name == "nt" else "uv")
    bin_dir.mkdir(parents=True)
    uv_bin.write_text("", encoding="utf-8")

    resolved = Path(mod.find_uv()).resolve()
    assert resolved == uv_bin.resolve()
    assert cache_root.resolve() in resolved.parents
    assert sys_tmp.resolve() not in resolved.parents


def test_update_deps_installs_only_binary_and_sets_private_mode(monkeypatch, tmp_path):
    mod = _load_update_deps()
    cache_root = tmp_path / "private_cache"
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache_root))
    monkeypatch.setenv("LOCALAPPDATA", str(cache_root))

    mkdir_modes: list[tuple[Path, int]] = []
    real_mkdir = Path.mkdir

    def tracking_mkdir(self, mode=0o777, parents=False, exist_ok=False):
        mkdir_modes.append((self, mode))
        return real_mkdir(self, mode=mode, parents=parents, exist_ok=exist_ok)

    mkdtemp_dirs: list[Path] = []
    real_mkdtemp = tempfile.mkdtemp

    def tracking_mkdtemp(suffix=None, prefix=None, dir=None):
        assert dir is not None
        mkdtemp_dirs.append(Path(dir))
        return real_mkdtemp(suffix=suffix, prefix=prefix, dir=dir)

    pip_cmds: list[list[str]] = []

    def fake_venv_create(target, with_pip=False):
        assert with_pip is True
        folder = Path(target) / ("Scripts" if os.name == "nt" else "bin")
        folder.mkdir(parents=True, exist_ok=True)
        (folder / ("python.exe" if os.name == "nt" else "python")).write_text("", encoding="utf-8")
        (folder / ("uv.exe" if os.name == "nt" else "uv")).write_text("", encoding="utf-8")

    def fake_run(cmd, check=False):
        pip_cmds.append([str(part) for part in cmd])
        assert check is True

    monkeypatch.setattr(Path, "mkdir", tracking_mkdir)
    monkeypatch.setattr(tempfile, "mkdtemp", tracking_mkdtemp)
    monkeypatch.setattr(mod.venv, "create", fake_venv_create)
    monkeypatch.setattr(mod.subprocess, "run", fake_run)

    uv_path = Path(mod.find_uv())
    expected_parent = cache_root / "snoomp"
    assert (expected_parent, 0o700) in mkdir_modes
    assert mkdtemp_dirs == [expected_parent]
    assert len(pip_cmds) == 1
    assert "--only-binary" in pip_cmds[0]
    idx = pip_cmds[0].index("--only-binary")
    assert pip_cmds[0][idx + 1] == ":all:"
    assert f"uv=={mod.UV_VERSION}" in pip_cmds[0]
    assert uv_path.exists()


def test_update_deps_rejects_symlink_and_unsafe_permissions(monkeypatch, tmp_path):
    mod = _load_update_deps()
    target = tmp_path / "snoomp"
    target.mkdir()

    monkeypatch.setattr(Path, "is_symlink", lambda self: True)
    with pytest.raises(RuntimeError, match="symlink"):
        mod._validate_private_dir(target)

    monkeypatch.setattr(Path, "is_symlink", lambda self: False)
    monkeypatch.setattr(mod.os, "name", "posix")
    monkeypatch.setattr(mod.os, "getuid", lambda: 1000, raising=False)

    monkeypatch.setattr(
        Path,
        "stat",
        lambda self, *args, **kwargs: types.SimpleNamespace(
            st_uid=999, st_mode=stat.S_IFDIR | 0o700
        ),
    )
    with pytest.raises(RuntimeError, match="ownership or permissions"):
        mod._validate_private_dir(target)

    monkeypatch.setattr(
        Path,
        "stat",
        lambda self, *args, **kwargs: types.SimpleNamespace(
            st_uid=1000, st_mode=stat.S_IFDIR | 0o775
        ),
    )
    with pytest.raises(RuntimeError, match="ownership or permissions"):
        mod._validate_private_dir(target)

    monkeypatch.setattr(
        Path,
        "stat",
        lambda self, *args, **kwargs: types.SimpleNamespace(
            st_uid=1000, st_mode=stat.S_IFDIR | 0o700
        ),
    )
    mod._validate_private_dir(target)


def test_infra_and_script_files_use_lf_line_endings():
    targets = [
        "install.sh",
        "docker-compose.yml",
        "deploy/nginx/snoomp.conf",
        "deploy/nginx/snoomp-vt.conf",
        "deploy/caddy/Caddyfile",
        ".env.example",
        ".gitignore",
        "scripts/backup.sh",
        "scripts/package.sh",
        "scripts/deploy-remote.sh",
        "scripts/restore.sh",
        "scripts/discord/test_blueprint.py",
        "scripts/update-deps.py",
    ]
    for rel_path in targets:
        raw = (ROOT / rel_path).read_bytes()
        assert b"\r\n" not in raw, f"CRLF line ending found in {rel_path}"
