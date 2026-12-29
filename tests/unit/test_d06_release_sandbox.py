"""D0-06 发布与回滚脚本加固 bash 沙箱测试（使用 mock ssh/docker/curl/tar，绝不触达真实主机）"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
DEPLOY_SCRIPT = REPO_ROOT / "ops/deploy/deploy_prod.sh"
ROLLBACK_SCRIPT = REPO_ROOT / "ops/deploy/rollback_prod.sh"


def _find_bash() -> str | None:
    if os.name == "nt":
        git_bash = r"C:\Program Files\Git\bin\bash.exe"
        if Path(git_bash).exists():
            return git_bash
        for cand in (r"C:\Program Files\Git\usr\bin\bash.exe",):
            if Path(cand).exists():
                return cand
        found = shutil.which("bash")
        if found and "System32" not in found:  # 避开 WSL bash
            return found
        return None
    return shutil.which("bash")


BASH = _find_bash()


def _write_exec(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8", newline="\n")
    path.chmod(0o755)


@pytest.fixture()
def sandbox(tmp_path):
    mockbin = tmp_path / "mockbin"
    logdir = tmp_path / "logs"
    mockbin.mkdir()
    logdir.mkdir()

    _write_exec(
        mockbin / "ssh",
        """#!/usr/bin/env bash
echo "$*" >> "$MOCK_LOG_DIR/ssh.log"
args=("$@")
for ((i=0; i<${#args[@]}; i++)); do
  if [ "${args[$i]}" = "bash" ] && [ "${args[$((i+1))]:-}" = "-s" ]; then
    exec bash "${args[@]:$((i+1))}"
  fi
done
cat >/dev/null
exit 0
""",
    )
    _write_exec(
        mockbin / "docker",
        """#!/usr/bin/env bash
echo "$*" >> "$MOCK_LOG_DIR/docker.log"
if [ "${1:-}" = "inspect" ]; then
  echo "healthy"
fi
exit 0
""",
    )
    _write_exec(mockbin / "curl", "#!/usr/bin/env bash\nexit 0\n")
    _write_exec(mockbin / "tar", "#!/usr/bin/env bash\ncat >/dev/null 2>/dev/null || true\nexit 0\n")

    remote = tmp_path / "remote"
    snap = remote / "releases/20261229_120000"
    snap.mkdir(parents=True)
    (remote / "releases/.latest").write_text("20261229_120000", encoding="utf-8")
    (remote / "releases/.current_sha").write_text("cafebabe456", encoding="utf-8")
    (snap / "image_tag").write_text("zjl-api:snap-20261229_120000", encoding="utf-8")
    (snap / "previous_sha").write_text("deadbeef123\n", encoding="utf-8")
    (snap / "code.tar.gz").write_bytes(b"dummy-tar-for-sandbox")

    def _msys_posix(p: Path) -> str:
        s = str(p).replace("\\", "/")
        m = re.match(r"^([A-Za-z]):/(.*)$", s)
        return f"/{m.group(1).lower()}/{m.group(2)}" if m and os.name == "nt" else s

    mockbin_posix = _msys_posix(mockbin)
    base_env = dict(os.environ)
    base_env["MOCK_LOG_DIR"] = _msys_posix(logdir)

    def _run(script: Path, extra_env: dict[str, str], args: list[str] | None = None) -> subprocess.CompletedProcess:
        env = dict(base_env)
        env.update(extra_env)
        wrapper = 'export PATH="$1:$PATH"; shift; s="$1"; shift; exec bash "$s" "$@"'
        cmd = [
            BASH,
            "-c",
            wrapper,
            "sandbox-wrapper",
            mockbin_posix,
            _msys_posix(script),
            *(args or []),
        ]
        return subprocess.run(cmd, cwd=REPO_ROOT.as_posix(), env=env, capture_output=True, text=True, timeout=90)

    return {
        "env": base_env,
        "remote": remote,
        "remote_posix": _msys_posix(remote),
        "snap": snap,
        "logdir": logdir,
        "ssh_log": logdir / "ssh.log",
        "run": _run,
    }


@pytest.fixture()
def run_env(sandbox):
    return sandbox


def _ssh_calls(log_file: Path) -> list[str]:
    if not log_file.exists():
        return []
    return [line for line in log_file.read_text(encoding="utf-8").splitlines() if line.strip()]


@pytest.mark.skipif(BASH is None, reason="本机未找到 Git Bash / Linux bash")
class TestReleaseRollbackSandbox:
    def test_missing_confirm_env_exits_nonzero_with_zero_ssh(self, run_env):
        for script in (DEPLOY_SCRIPT, ROLLBACK_SCRIPT):
            r = run_env["run"](script, {"CONFIRM_TARGET_ENV": "", "ZJL_TARGET_ENV": ""})
            assert r.returncode != 0, f"{script.name} 未确认环境竟返回 0"
            assert _ssh_calls(run_env["ssh_log"]) == []
            (run_env["ssh_log"]).unlink(missing_ok=True)

    def test_prod_default_host_rejects_staging_confirm_with_zero_ssh(self, run_env):
        r = run_env["run"](ROLLBACK_SCRIPT, {"CONFIRM_TARGET_ENV": "staging", "ZJL_TARGET_ENV": ""})
        assert r.returncode != 0
        assert _ssh_calls(run_env["ssh_log"]) == []

    def test_skip_tests_or_backup_requires_emergency_change_id(self, run_env):
        base = {
            "ZJL_PROD_HOST": "staging.example.internal",
            "CONFIRM_TARGET_ENV": "staging",
            "SKIP_PREFLIGHT": "1",
            "BUILD_FRONTEND": "0",
            "SKIP_TESTS": "1",
        }
        r1 = run_env["run"](DEPLOY_SCRIPT, base)
        assert r1.returncode != 0
        assert "EMERGENCY_CHANGE_ID" in (r1.stderr + r1.stdout)
        assert _ssh_calls(run_env["ssh_log"]) == []

        # 设置紧急工单号后允许执行（mock ssh 沙箱全过），且输出醒目告警
        r2 = run_env["run"](DEPLOY_SCRIPT, {**base, "EMERGENCY_CHANGE_ID": "EMG-2026-1234", "SKIP_BACKUP": "1"})
        assert r2.returncode == 0, f"stdout={r2.stdout}\nstderr={r2.stderr}"
        assert "EMG-2026-1234" in r2.stdout and "紧急变更模式" in r2.stdout
        assert len(_ssh_calls(run_env["ssh_log"])) > 0

    def test_rollback_restores_api_worker_beat_and_keeps_snapshot_by_default(self, run_env):
        r = run_env["run"](
            ROLLBACK_SCRIPT,
            {
                "ZJL_PROD_HOST": "staging.example.internal",
                "ZJL_PROD_DIR": run_env["remote_posix"],
                "CONFIRM_TARGET_ENV": "staging",
            },
        )
        assert r.returncode == 0, f"stdout={r.stdout}\nstderr={r.stderr}"
        docker_log = (run_env["logdir"] / "docker.log").read_text(encoding="utf-8")
        assert "up -d --no-deps api worker beat" in docker_log
        assert "beat" in docker_log
        assert run_env["snap"].exists(), "默认回滚不得删除快照目录"
        assert (run_env["remote"] / "releases/.current_sha").read_text(encoding="utf-8").strip() == "deadbeef123"
        assert "快照目录已默认保留" in r.stdout

    def test_rollback_prune_snapshot_only_when_explicit_flag(self, run_env):
        r = run_env["run"](
            ROLLBACK_SCRIPT,
            {
                "ZJL_PROD_HOST": "staging.example.internal",
                "ZJL_PROD_DIR": run_env["remote_posix"],
                "CONFIRM_TARGET_ENV": "staging",
            },
            args=["--prune-snapshot"],
        )
        assert r.returncode == 0, f"stdout={r.stdout}\nstderr={r.stderr}"
        assert not run_env["snap"].exists()

    def test_scripts_have_no_db_alembic_downgrade_in_logic(self):
        for script in (DEPLOY_SCRIPT, ROLLBACK_SCRIPT):
            lines = script.read_text(encoding="utf-8").splitlines()
            code_lines = [ln for ln in lines if ln.strip() and not ln.lstrip().startswith("#")]
            joined = "\n".join(code_lines)
            assert not re.search(r"\balembic\s+downgrade\b", joined)
