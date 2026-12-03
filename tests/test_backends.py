from __future__ import annotations

import base64
import json
import os
import tarfile
from pathlib import Path

import pytest

from conftest import PROJECT_ROOT, run_command, write_executable


LAUNCHER = PROJECT_ROOT / "cmd" / "cloudmake"


def engine_dispatch(target: str) -> list[str]:
    encoded = base64.urlsafe_b64encode(target.encode("utf-8")).decode("ascii")
    return [f"REMOTE_TARGET_B64={encoded}", "dispatch"]


def fake_environment(fake_bin: Path, tmp_path: Path) -> dict[str, str]:
    return {
        "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
        "FAKE_LOG": str(tmp_path / "provider.jsonl"),
        "FAKE_REMOTE": str(tmp_path / "remote"),
        "CLOUDMAKE_COLAB_SESSION_RECHECK_SECONDS": "0.01",
        "CLOUDMAKE_COLAB_ALLOCATION_RECONCILE_SECONDS": "0.1",
        "CLOUDMAKE_COLAB_ALLOCATION_RESUME_SECONDS": "0.1",
        "CLOUDMAKE_COLAB_ALLOCATION_REPLACE_AFTER_SECONDS": "0.2",
        "CLOUDMAKE_COLAB_ALLOCATION_RECOVERY_RETRY_SECONDS": "1",
        "CLOUDMAKE_COLAB_ALLOCATION_REPLACEMENT_COOLDOWN_SECONDS": "1",
        "CLOUDMAKE_COLAB_ALLOCATION_MIN_EMPTY_OBSERVATIONS": "2",
    }


def launcher_environment(fake_bin: Path, tmp_path: Path) -> dict[str, str]:
    environment = fake_environment(fake_bin, tmp_path)
    environment.update(
        {
            "CLOUDMAKE_CONFIG_HOME": str(tmp_path / "config"),
            "CLOUDMAKE_STATE_HOME": str(tmp_path / "state"),
            "CLOUDMAKE_CACHE_HOME": str(tmp_path / "cache"),
        }
    )
    return environment


def external_project(path: Path) -> Path:
    path.mkdir()
    (path / "Makefile").write_text(
        ".PHONY: build test run package benchmark export-release\n"
        "build test run benchmark:\n\t@true\n"
        "release\\ candidate's\\ [gpu]:\n\t@true\n"
        "package:\n\t@mkdir -p $(OUTPUT_DIR)\n\t@printf artifact > $(OUTPUT_DIR)/result\n"
        "export-release:\n\t@mkdir -p dist\n\t@printf artifact > dist/result\n",
        encoding="utf-8",
    )
    (path / "source.txt").write_text("external project\n", encoding="utf-8")
    return path


def test_codespaces_anchor_provides_common_ssh_transport_prerequisites() -> None:
    configuration = json.loads(
        (PROJECT_ROOT / ".devcontainer" / "devcontainer.json").read_text(
            encoding="utf-8"
        )
    )
    dockerfile = (PROJECT_ROOT / ".devcontainer" / "Dockerfile").read_text(
        encoding="utf-8"
    )
    assert "ghcr.io/devcontainers/features/sshd:1" in configuration["features"]
    assert configuration["remoteUser"] == "vscode"
    for command in ("make", "rsync", "tar"):
        assert command in dockerfile


def calls(log: Path, program: str | None = None) -> list[list[str]]:
    if not log.exists():
        return []
    records = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    if program is not None:
        records = [record for record in records if record[0] == program]
    return records


def is_source_archive_upload(call: list[str]) -> bool:
    return (
        len(call) >= 2
        and call[1] == "upload"
        and call[-1].startswith("/content/cloud-build-source-")
        and call[-1].endswith(".tar.gz")
    )


def source_archive(remote: Path) -> Path:
    archives = list(remote.glob("cloud-build-source-*.tar.gz"))
    assert len(archives) == 1
    return archives[0]


def install_fake_colab(fake_bin: Path) -> Path:
    return write_executable(
        fake_bin / "colab",
        r'''#!/usr/bin/env python3
import json
import hashlib
import os
import shutil
import sys
import tarfile
import time
import base64
from pathlib import Path

arguments = sys.argv[1:]
log = Path(os.environ["FAKE_LOG"])
log.parent.mkdir(parents=True, exist_ok=True)
with log.open("a", encoding="utf-8") as stream:
    stream.write(json.dumps(["colab", *arguments]) + "\n")
remote = Path(os.environ["FAKE_REMOTE"])
remote.mkdir(parents=True, exist_ok=True)

def option(name, default="cuda-build"):
    return arguments[arguments.index(name) + 1] if name in arguments else default

command = arguments[0]
session = option("-s")
marker = remote / f"session-{session}"
if command == "version":
    print("fake colab 1.0")
elif command == "sessions":
    if os.environ.get("FAKE_COLAB_AUTH_FAIL"):
        print("ColabRequestError: Failed to issue request GET \nhttps://example.invalid/assignments: Unauthorized", file=sys.stderr)
        raise SystemExit(1)
    failure = os.environ.get("FAKE_COLAB_ACCESS_PROBE_FAILURE")
    if failure:
        counter = remote / "access-probe-attempts"
        attempt = int(counter.read_text()) + 1 if counter.exists() else 1
        counter.write_text(str(attempt))
        if (failure == "prompt-once" and attempt == 1) or failure == "prompt":
            print("To authorize colab-cli, visit this URL in any browser:", file=sys.stderr)
            print("https://example.invalid/oauth?state=private-test-marker", file=sys.stderr)
            assert sys.stdin.read(1) == ""
            raise SystemExit(1)
        if failure == "tls":
            print("SSLEOFError: UNEXPECTED_EOF_WHILE_READING private-test-marker", file=sys.stderr)
            raise SystemExit(1)
        if failure == "forbidden":
            print("ColabRequestError: Failed to issue request GET https://example.invalid/assignments: Forbidden", file=sys.stderr)
            raise SystemExit(1)
        if failure == "adc-false-success":
            print("No valid default credentials found. To authenticate, run:", file=sys.stderr)
            print("[colab] No active sessions found on server.")
            raise SystemExit(0)
    for session_marker in sorted(remote.glob("session-*")):
        print(f"[{session_marker.name.removeprefix('session-')}] running")
elif command == "new":
    attempt_file = remote / "allocation-attempts"
    attempts = int(attempt_file.read_text(encoding="utf-8")) + 1 if attempt_file.exists() else 1
    attempt_file.write_text(str(attempts), encoding="utf-8")
    capacity_failures = int(os.environ.get("FAKE_COLAB_CAPACITY_FAILURES", "0"))
    if os.environ.get("FAKE_COLAB_CAPACITY_UNAVAILABLE") or attempts <= capacity_failures:
        print("colab_cli.client.TooManyAssignmentsError: HTTP 412 Precondition Failed")
        raise SystemExit(1)
    if os.environ.get("FAKE_COLAB_ALLOCATION_ERROR"):
        print(os.environ["FAKE_COLAB_ALLOCATION_ERROR"])
        raise SystemExit(2)
    if os.environ.get("FAKE_COLAB_ALLOCATION_SLEEP"):
        time.sleep(float(os.environ["FAKE_COLAB_ALLOCATION_SLEEP"]))
    marker.write_text("running", encoding="utf-8")
elif command == "status":
    print("running" if marker.exists() else "not found")
elif command == "stop":
    marker.unlink(missing_ok=True)
elif command == "upload":
    local, remote_name = arguments[-2:]
    if os.environ.get("FAKE_COLAB_HANG") == "archive-upload" and remote_name.endswith(".tar.gz"):
        time.sleep(60)
    if (
        os.environ.get("FAKE_COLAB_PREP_RECEIPT_UPLOAD_FAIL")
        and remote_name == "/content/cloud-build-prepared"
    ):
        print("Connection was lost while uploading preparation receipt.")
        raise SystemExit(1)
    if not (
        os.environ.get("FAKE_COLAB_SOURCE_UPLOAD_FALSE_ACK")
        and remote_name.startswith("/content/cloud-build-source-")
        and remote_name.endswith(".tar.gz")
    ):
        shutil.copyfile(local, remote / Path(remote_name).name)
elif command == "download":
    remote_name, local = arguments[-2:]
    source = remote / Path(remote_name).name
    if os.environ.get("FAKE_COLAB_HANG") == "fingerprint-download" and remote_name.endswith("/source.sha256"):
        Path(local).write_text("partial receipt", encoding="utf-8")
        time.sleep(60)
    if (
        os.environ.get("FAKE_COLAB_OWNER_DOWNLOAD_CONNECTION_FAIL")
        and remote_name.endswith("/.cloudmake-owner.json")
        and source.exists()
    ):
        print("Connection was lost while downloading owner record.")
        raise SystemExit(1)
    if (
        os.environ.get("FAKE_COLAB_FINGERPRINT_DOWNLOAD_CONNECTION_FAIL")
        and remote_name.endswith("/source.sha256")
        and source.exists()
    ):
        print("Connection was lost while downloading source fingerprint.")
        raise SystemExit(1)
    if not source.exists():
        raise SystemExit(1)
    Path(local).parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, local)
elif command == "exec":
    script = Path(option("-f", ""))
    if os.environ.get("FAKE_COLAB_HANG") == script.name:
        time.sleep(60)
    if script.name == "remote_prerequisites.py":
        readiness_count = remote / "readiness-count"
        attempt = int(readiness_count.read_text(encoding="utf-8")) + 1 if readiness_count.exists() else 1
        readiness_count.write_text(str(attempt), encoding="utf-8")
        configured_failures = int(os.environ.get("FAKE_COLAB_READINESS_FAILURES", "0"))
    else:
        attempt = 0
        configured_failures = 0
    should_fail_readiness = script.name == "remote_prerequisites.py" and (
        os.environ.get("FAKE_COLAB_READINESS_FAIL_ALWAYS")
        or attempt <= configured_failures
        or (
            os.environ.get("FAKE_COLAB_READINESS_FAIL_ONCE")
            and not (remote / "readiness-failed-once").exists()
        )
    )
    if should_fail_readiness:
        (remote / "readiness-failed-once").write_text("failed", encoding="utf-8")
        print("Connection was lost.")
        raise SystemExit(1)
    if script.name == "control_state.py":
        owner = "present" if (remote / ".cloudmake-owner.json").is_file() else "absent"
        fingerprint = "present" if (remote / "source.sha256").is_file() else "absent"
        print(f"[cloudmake] control-state owner={owner} fingerprint={fingerprint}")
    elif script.name == "sync.py":
        digest = (remote / "cloud-build-source.archive.sha256").read_text(encoding="utf-8").strip()
        archive = remote / f"cloud-build-source-{digest}.tar.gz"
        if not archive.is_file() or hashlib.sha256(archive.read_bytes()).hexdigest() != digest:
            print("incoming source archive digest mismatch")
            raise SystemExit(1)
        shutil.copyfile(remote / "cloud-build-source.sha256", remote / "source.sha256")
        shutil.copyfile(remote / "cloud-build-owner.json", remote / ".cloudmake-owner.json")
    elif script.name == "prepare.py":
        if os.environ.get("FAKE_COLAB_PREP_INSTALL_FAIL"):
            print("Connection was lost while installing preparation receipt.")
            raise SystemExit(1)
        shutil.copyfile(remote / "cloud-build-prepared", remote / ".cloudmake-prepared")
    elif script.suffix == ".ipynb" and (remote / "cloud-build-target").exists():
        control = (remote / "cloud-build-target").read_text(encoding="utf-8").splitlines()
        target_b64 = control[0]
        target = base64.urlsafe_b64decode(target_b64).decode()
        with log.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(["target", target]) + "\n")
        (remote / "target-result.json").unlink(missing_ok=True)
        if os.environ.get("FAKE_COLAB_TARGET_CONNECTION_FAIL"):
            print("Connection was lost after target submission.")
            raise SystemExit(1)
        if os.environ.get("FAKE_COLAB_NOTEBOOK_INTERNAL_FAIL"):
            print("Traceback (most recent call last):")
            print("RuntimeError: unexpected notebook infrastructure failure")
            raise SystemExit(1)
        target_exit = int(os.environ.get("FAKE_COLAB_TARGET_EXIT", "0"))
        if os.environ.get("FAKE_COLAB_TARGET_OUTPUT"):
            print(os.environ["FAKE_COLAB_TARGET_OUTPUT"])
        (remote / "target-result.json").write_text(
            json.dumps({"schema": 1, "target": target, "exit_code": target_exit}) + "\n",
            encoding="utf-8",
        )
        if target_exit == 0 and len(control) == 5 and control[4]:
            payload = remote / "artifact-payload"
            payload.mkdir(exist_ok=True)
            (payload / "hello").write_text("fake artifact\n", encoding="utf-8")
            with tarfile.open(remote / "artifacts.tar.gz", "w:gz") as archive:
                if os.environ.get("FAKE_MALICIOUS_ARTIFACT"):
                    info = tarfile.TarInfo("../escaped")
                    info.size = 3
                    import io
                    archive.addfile(info, io.BytesIO(b"bad"))
                else:
                    archive.add(payload / "hello", arcname="hello")
elif command == "url":
    print("https://colab.example.invalid/session")
elif command == "ssh":
    pass
else:
    raise SystemExit(f"unsupported fake colab command: {command}")
''',
    )


def install_fake_kaggle(fake_bin: Path) -> Path:
    return write_executable(
        fake_bin / "kaggle",
        r'''#!/usr/bin/env python3
import json
import os
import sys
import tarfile
from pathlib import Path

arguments = sys.argv[1:]
log = Path(os.environ["FAKE_LOG"])
log.parent.mkdir(parents=True, exist_ok=True)
with log.open("a", encoding="utf-8") as stream:
    stream.write(json.dumps(["kaggle", *arguments]) + "\n")

if arguments == ["--version"]:
    print("fake kaggle 1.0")
elif arguments[:2] == ["kernels", "list"]:
    if os.environ.get("FAKE_KAGGLE_AUTH_FAIL"):
        print("Kaggle authentication expired")
        raise SystemExit(1)
    print("ref,title")
elif arguments[:2] == ["kernels", "push"]:
    print("Kernel version submitted")
elif arguments[:2] == ["kernels", "status"]:
    print(os.environ.get("FAKE_KAGGLE_STATUS", "complete"))
elif arguments[:2] == ["kernels", "output"]:
    output = Path(arguments[arguments.index("-p") + 1])
    output.mkdir(parents=True, exist_ok=True)
    pattern = arguments[arguments.index("--file-pattern") + 1]
    if "cloud-build" in pattern:
        (output / "cloud-build.log").write_text("fake kaggle log\n", encoding="utf-8")
    elif "artifacts" in pattern:
        payload = output / "hello"
        payload.write_text("fake artifact\n", encoding="utf-8")
        with tarfile.open(output / "artifacts.tar.gz", "w:gz") as archive:
            archive.add(payload, arcname="hello")
        payload.unlink()
else:
    raise SystemExit(f"unsupported fake kaggle command: {arguments}")
''',
    )


def install_fake_lightning(fake_bin: Path) -> Path:
    return write_executable(
        fake_bin / "lightning",
        r'''#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

arguments = sys.argv[1:]
log = Path(os.environ["FAKE_LOG"])
log.parent.mkdir(parents=True, exist_ok=True)
with log.open("a", encoding="utf-8") as stream:
    stream.write(json.dumps(["lightning", *arguments]) + "\n")
remote = Path(os.environ["FAKE_REMOTE"])
remote.mkdir(parents=True, exist_ok=True)
marker = remote / "lightning-studio"

def option(name, default=""):
    return arguments[arguments.index(name) + 1] if name in arguments else default

if arguments == ["--version"]:
    print("Lightning CLI version 2026.8.18")
elif arguments[:2] == ["auth", "whoami"]:
    if os.environ.get("FAKE_LIGHTNING_AUTH_FAIL"):
        print("No Lightning credentials are available")
        raise SystemExit(1)
    print(json.dumps({"auth_type": "user", "username": "tester"}))
elif arguments[:2] == ["studio", "list"]:
    if os.environ.get("FAKE_LIGHTNING_ACCESS_FAIL"):
        print("Lightning Studio access denied")
        raise SystemExit(1)
    if marker.exists():
        print(json.dumps([json.loads(marker.read_text(encoding="utf-8"))]))
    else:
        print("[]")
elif arguments[:2] == ["studio", "start"]:
    if os.environ.get("FAKE_LIGHTNING_START_FAIL"):
        print("unauthorized")
        raise SystemExit(1)
    marker.write_text(
        json.dumps(
            {"name": option("--name"), "status": "Running", "machine": option("--machine")}
        ),
        encoding="utf-8",
    )
    print(f"Started {option('--name')}")
elif arguments[:2] == ["studio", "switch"]:
    current = json.loads(marker.read_text(encoding="utf-8"))
    current["machine"] = option("--machine")
    marker.write_text(json.dumps(current), encoding="utf-8")
    print(f"Switched {option('--name')} to {option('--machine')}")
elif arguments[:2] == ["studio", "stop"]:
    current = json.loads(marker.read_text(encoding="utf-8"))
    current["status"] = "Stopped"
    marker.write_text(json.dumps(current), encoding="utf-8")
    print(f"Stopped {option('--name')}")
elif arguments[:2] == ["ssh", "generate"]:
    print(f"# ssh s_fake@ssh.lightning.ai")
    print(f"Host {option('--name')}")
    print("  User s_fake")
    print("  Hostname ssh.lightning.ai")
    print("  IdentityFile ~/.ssh/lightning_rsa")
    print("  IdentitiesOnly yes")
else:
    raise SystemExit(f"unsupported fake lightning command: {arguments}")
''',
    )


def install_fake_ssh_tools(fake_bin: Path) -> None:
    write_executable(
        fake_bin / "gh",
        r'''#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path
arguments = sys.argv[1:]
remote = Path(os.environ["FAKE_REMOTE"])
remote.mkdir(parents=True, exist_ok=True)
with Path(os.environ["FAKE_LOG"]).open("a", encoding="utf-8") as stream:
    stream.write(json.dumps(["gh", *arguments]) + "\n")
if arguments[:2] == ["auth", "status"]:
    if os.environ.get("FAKE_GH_AUTH_FAIL"):
        print("GitHub authentication expired")
        raise SystemExit(1)
    print("Logged in")
elif arguments == ["--version"]:
    print("gh version 2.55.0")
elif arguments[:3] == ["codespace", "ssh", "--config"]:
    identity = remote / "codespaces.auto"
    identity.write_text("fake private key", encoding="utf-8")
    Path(f"{identity}.pub").write_text("fake public key", encoding="utf-8")
    print("Host fake-codespace")
    print("    HostName localhost")
    print("    User codespace")
    print(f"    IdentityFile {identity}")
elif arguments[:2] == ["codespace", "view"]:
    print("Available")
elif arguments[:2] == ["codespace", "stop"]:
    print("Stopped")
else:
    raise SystemExit(f"unsupported fake gh command: {arguments}")
''',
    )
    write_executable(
        fake_bin / "ssh",
        r'''#!/usr/bin/env python3
import io
import json
import os
import sys
import tarfile
from pathlib import Path
with Path(os.environ["FAKE_LOG"]).open("a", encoding="utf-8") as stream:
    stream.write(json.dumps(["ssh", *sys.argv[1:]]) + "\n")
joined = " ".join(sys.argv[1:])
if sys.argv[1:] == ["-V"]:
    print("OpenSSH_9.9 test")
if os.environ.get("FAKE_SSH_AUTH_FAIL") and "BatchMode=yes" in joined:
    print("Permission denied")
    raise SystemExit(1)
if os.environ.get("FAKE_REMOTE_MISSING"):
    if "command -v" in joined and os.environ["FAKE_REMOTE_MISSING"] in joined:
        raise SystemExit(1)
if "tar -C" in joined and ".cloudmake-artifacts.tar.gz" in joined:
    remote = Path(os.environ["FAKE_REMOTE"])
    remote.mkdir(parents=True, exist_ok=True)
    with tarfile.open(remote / "ssh-artifacts.tar.gz", "w:gz") as archive:
        if os.environ.get("FAKE_MALICIOUS_ARTIFACT"):
            member = tarfile.TarInfo("../escaped")
            member.size = 3
            archive.addfile(member, io.BytesIO(b"bad"))
        else:
            payload = b"fake ssh artifact\n"
            member = tarfile.TarInfo("hello")
            member.size = len(payload)
            archive.addfile(member, io.BytesIO(payload))
if "printf 'running" in joined:
    print("running")
''',
    )
    write_executable(
        fake_bin / "rsync",
        r'''#!/usr/bin/env python3
import json
import os
import shutil
import sys
from pathlib import Path
with Path(os.environ["FAKE_LOG"]).open("a", encoding="utf-8") as stream:
    stream.write(json.dumps(["rsync", *sys.argv[1:]]) + "\n")
if any(".cloudmake-artifacts.tar.gz" in argument for argument in sys.argv[1:]):
    source = Path(os.environ["FAKE_REMOTE"]) / "ssh-artifacts.tar.gz"
    destination = Path(sys.argv[-1])
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)
''',
    )


@pytest.mark.integration
def test_launcher_runs_external_project_through_colab_native(
    fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_colab(fake_bin)
    project = external_project(tmp_path / "external-colab")
    env = launcher_environment(fake_bin, tmp_path)

    run_command(
        [LAUNCHER, "-b", "colab", "release candidate's [gpu]", "SIZE=large"],
        cwd=project,
        env=env,
    )

    remote = Path(env["FAKE_REMOTE"])
    with tarfile.open(source_archive(remote), "r:gz") as archive:
        names = {name.removeprefix("./") for name in archive.getnames()}
    assert "Makefile" in names
    assert "source.txt" in names
    assert "Makefile.build" not in names
    target_b64, jobs, makefile, encoded, collect = (remote / "cloud-build-target").read_text(
        encoding="utf-8"
    ).splitlines()
    assert (base64.urlsafe_b64decode(target_b64).decode(), makefile) == (
        "release candidate's [gpu]",
        "Makefile",
    )
    assert int(jobs) > 0
    assert json.loads(base64.urlsafe_b64decode(encoded)) == ["SIZE=large"]
    assert collect == ""
    assert not (project / ".cloud-state").exists()
    assert list((tmp_path / "state").rglob("source.tar.gz"))


@pytest.mark.integration
def test_launcher_prepares_external_project_for_kaggle_batch(
    fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_kaggle(fake_bin)
    project = external_project(tmp_path / "external-kaggle")
    env = launcher_environment(fake_bin, tmp_path)
    env["KAGGLE_USERNAME"] = "tester"

    run_command(
        [
            LAUNCHER,
            "-b",
            "kaggle",
            "benchmark",
            "SIZE=large",
        ],
        cwd=project,
        env=env,
    )

    runners = list((tmp_path / "state").rglob("runner.ipynb"))
    assert len(runners) == 1
    serialized = runners[0].read_text(encoding="utf-8")
    assert base64.urlsafe_b64encode(b"benchmark").decode() in serialized
    assert base64.urlsafe_b64encode(b"Makefile").decode() in serialized
    assert base64.urlsafe_b64encode(
        json.dumps(
            ["SIZE=large"], separators=(",", ":")
        ).encode()
    ).decode() in serialized
    assert not (project / ".cloud-state").exists()


@pytest.mark.integration
def test_kaggle_failure_still_downloads_and_prints_the_run_log(
    fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_kaggle(fake_bin)
    project = external_project(tmp_path / "external-kaggle-failure")
    env = launcher_environment(fake_bin, tmp_path)
    env.update(
        {
            "KAGGLE_USERNAME": "tester",
            "KAGGLE_POLL_SECONDS": "0.01",
            "FAKE_KAGGLE_STATUS": "error: compiler unavailable",
        }
    )

    result = run_command(
        [LAUNCHER, "-b", "kaggle", "benchmark"],
        cwd=project,
        env=env,
        check=False,
    )

    assert result.returncode != 0
    assert "fake kaggle log" in result.stdout
    assert any(
        call[1:3] == ["kernels", "output"]
        for call in calls(Path(env["FAKE_LOG"]), "kaggle")
    )


@pytest.mark.integration
def test_launcher_runs_external_project_through_codespaces_ssh(
    fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_ssh_tools(fake_bin)
    project = external_project(tmp_path / "external-ssh")
    env = launcher_environment(fake_bin, tmp_path)
    env["CODESPACE"] = "test-space"

    run_command(
        [
            LAUNCHER,
            "-b",
            "codespaces",
            "benchmark",
            "MESSAGE=hello world",
        ],
        cwd=project,
        env=env,
    )

    all_calls = calls(Path(env["FAKE_LOG"]))
    assert any(
        call[0] == "ssh" and "fake-codespace" in call and call[-1] == "true"
        for call in all_calls
    )
    assert any(call[0] == "rsync" and f"{project}/" in call for call in all_calls)
    rsync_arguments = {
        argument for call in all_calls if call[0] == "rsync" for argument in call[1:]
    }
    assert {"--exclude=/.git/", "--exclude=/.cloud-state/", "--exclude=/.cloudmake/"} <= rsync_arguments
    assert "--exclude=/artifacts/" not in rsync_arguments
    assert not any(
        argument in rsync_arguments
        for argument in ("--exclude=/build/", "--exclude=/.venv/", "--exclude=/__pycache__/")
    )
    remote_commands = "\n".join(
        argument
        for call in all_calls
        if call[0] == "ssh"
        for argument in call[1:]
        if "make -C" in argument
    )
    assert "-f Makefile" in remote_commands
    assert "benchmark" in remote_commands
    assert "'MESSAGE=hello world'" in remote_commands
    assert "git clone" not in json.dumps(all_calls)
    assert not (project / ".cloud-state").exists()


@pytest.mark.integration
def test_launcher_runs_external_project_through_user_managed_host_ssh(
    fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_ssh_tools(fake_bin)
    project = external_project(tmp_path / "external-ssh-host")
    env = launcher_environment(fake_bin, tmp_path)

    run_command(
        [
            LAUNCHER,
            "-b",
            "ssh",
            "--host",
            "lab-gpu",
            "benchmark",
            "MESSAGE=hello world",
        ],
        cwd=project,
        env=env,
    )

    all_calls = calls(Path(env["FAKE_LOG"]))
    assert any(
        call[0] == "ssh"
        and "-o" in call
        and "BatchMode=yes" in call
        and "lab-gpu" in call
        and call[-1] == "true"
        for call in all_calls
    )
    assert any(call[0] == "rsync" and f"{project}/" in call for call in all_calls)
    assert any(
        call[0] == "rsync"
        and any(
            argument.startswith("lab-gpu:.cloudmake/")
            and argument.endswith("/src/")
            for argument in call[1:]
        )
        for call in all_calls
    )
    assert not any(call[0] in {"colab", "gh", "kaggle", "lightning"} for call in all_calls)
    assert "git clone" not in json.dumps(all_calls)
    assert not list((tmp_path / "state").rglob("ssh_config"))
    assert not (project / ".cloud-state").exists()


@pytest.mark.integration
def test_host_ssh_status_and_stop_preserve_user_managed_lifecycle(
    prototype: Path, fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_ssh_tools(fake_bin)
    env = fake_environment(fake_bin, tmp_path)

    status = run_command(
        ["make", "BACKEND=host-ssh", "SSH_HOST=lab-gpu", "status"],
        cwd=prototype,
        env=env,
    )
    assert "[cloudmake] status=ready" in status.stdout

    Path(env["FAKE_LOG"]).write_text("", encoding="utf-8")
    stopped = run_command(
        ["make", "BACKEND=host-ssh", "SSH_HOST=lab-gpu", "stop"],
        cwd=prototype,
        env=env,
    )
    assert "user-managed" in stopped.stdout
    assert calls(Path(env["FAKE_LOG"]), "ssh") == []


@pytest.mark.integration
def test_ssh_collect_fetches_artifacts_transactionally(
    fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_ssh_tools(fake_bin)
    project = external_project(tmp_path / "external-package")
    legacy_artifacts = project / "artifacts"
    legacy_artifacts.mkdir()
    (legacy_artifacts / "project-source").write_text("untouched", encoding="utf-8")
    env = launcher_environment(fake_bin, tmp_path)
    env["CODESPACE"] = "test-space"

    run_command(
        [LAUNCHER, "-b", "codespaces", "--collect", "dist", "export-release"],
        cwd=project,
        env=env,
    )

    assert (project / ".cloudmake" / "artifacts" / "hello").read_text(encoding="utf-8") == (
        "fake ssh artifact\n"
    )
    assert (legacy_artifacts / "project-source").read_text(encoding="utf-8") == "untouched"
    assert any(
        call[0] == "ssh"
        and any("tar -C" in argument and "/src/dist" in argument for argument in call[1:])
        for call in calls(Path(env["FAKE_LOG"]))
    )
    assert any(
        call[0] == "ssh"
        and any("rm -f" in argument and ".cloudmake-artifacts.tar.gz" in argument for argument in call[1:])
        for call in calls(Path(env["FAKE_LOG"]))
    )
    latest = next((tmp_path / "state" / "projects").glob("*/runs/latest.json"))
    provenance = json.loads(latest.read_text(encoding="utf-8"))
    assert provenance["status"] == "succeeded"
    assert provenance["resource_id"] == "test-space"
    assert len(provenance["source"]["fingerprint"]) == 64
    assert provenance["artifacts"]["files"] == 1
    assert provenance["artifacts"]["total_bytes"] > 0
    assert len(provenance["artifacts"]["fingerprint"]) == 64
    assert provenance["artifacts"]["path"] == str(
        project / ".cloudmake" / "artifacts"
    )


@pytest.mark.integration
def test_ssh_collect_rejects_unsafe_artifact_and_preserves_previous_output(
    fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_ssh_tools(fake_bin)
    project = external_project(tmp_path / "external-malicious-package")
    artifacts = project / ".cloudmake" / "artifacts"
    artifacts.mkdir(parents=True)
    (artifacts / "keep").write_text("keep", encoding="utf-8")
    env = launcher_environment(fake_bin, tmp_path)
    env["CODESPACE"] = "test-space"
    env["FAKE_MALICIOUS_ARTIFACT"] = "1"

    result = run_command(
        [LAUNCHER, "-b", "codespaces", "--collect", "dist", "export-release"],
        cwd=project,
        env=env,
        check=False,
    )

    assert result.returncode != 0
    assert (artifacts / "keep").read_text(encoding="utf-8") == "keep"
    assert not (project.parent / "escaped").exists()


@pytest.mark.integration
def test_colab_native_uploads_changed_source_and_skips_unchanged_archive(
    prototype: Path, fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_colab(fake_bin)
    env = fake_environment(fake_bin, tmp_path)
    log = Path(env["FAKE_LOG"])

    first = run_command(["make", *engine_dispatch("build")], cwd=prototype, env=env)
    assert "Source unchanged" not in first.stdout
    first_calls = calls(log, "colab")
    assert any(call[1] == "new" for call in first_calls)
    assert any(
        call[1:3] == ["exec", "-s"]
        and call[-1].endswith("backend/colab-notebook/sync.py")
        for call in first_calls
    )
    notebook_exec = next(
        call
        for call in first_calls
        if call[1] == "exec" and call[-1].endswith("runner.ipynb")
    )
    assert ".cloud-state/colab-notebook/cloud-build-prototype/runner.ipynb" in notebook_exec[-1]
    assert not (
        prototype / "backend" / "colab-notebook" / "colab_output.ipynb"
    ).exists()
    assert all(
        call[call.index("--timeout") + 1] == "3600"
        for call in first_calls
        if call[1] == "exec"
        and not call[-1].endswith(("remote_prerequisites.py", "control_state.py"))
    )
    readiness_call = next(
        call
        for call in first_calls
        if call[1] == "exec" and call[-1].endswith("remote_prerequisites.py")
    )
    assert readiness_call[readiness_call.index("--timeout") + 1] == "15"
    assert any(is_source_archive_upload(call) for call in first_calls)
    assert not any(call[1] == "ssh" for call in first_calls)

    log.write_text("", encoding="utf-8")
    second = run_command(["make", *engine_dispatch("run")], cwd=prototype, env=env)
    second_calls = calls(log, "colab")
    assert "Source unchanged; skipping archive upload" in second.stdout
    assert not any(call[1] == "new" for call in second_calls)
    assert not any(is_source_archive_upload(call) for call in second_calls)
    assert any(call[1] == "upload" and call[-1] == "/content/cloud-build-target" for call in second_calls)


@pytest.mark.integration
def test_colab_false_upload_ack_is_caught_before_target_submission(
    fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_colab(fake_bin)
    project = external_project(tmp_path / "false-upload-ack")
    env = launcher_environment(fake_bin, tmp_path)
    env["FAKE_COLAB_SOURCE_UPLOAD_FALSE_ACK"] = "1"

    result = run_command(
        [LAUNCHER, "-b", "colab", "build"],
        cwd=project,
        env=env,
        check=False,
    )

    assert result.returncode != 0
    assert "Uploaded source could not be verified" in result.stdout
    assert not any(call[0] == "target" for call in calls(Path(env["FAKE_LOG"])))
    latest = next((tmp_path / "state" / "projects").glob("*/runs/latest.json"))
    provenance = json.loads(latest.read_text(encoding="utf-8"))
    assert provenance["phase"] == "synchronization"
    assert provenance["target_submission"] == "not_submitted"
    assert provenance["retry_safe"] is True
    assert provenance["failure_code"] == "source_upload_unverified"


@pytest.mark.integration
def test_colab_launcher_reports_context_reuse_and_expected_target_failure_cleanly(
    fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_colab(fake_bin)
    project = external_project(tmp_path / "external-context-project")
    env = launcher_environment(fake_bin, tmp_path)
    env["COLAB_SESSION"] = "tilelang-lab"

    selected = run_command([LAUNCHER, "--use", "colab"], cwd=project, env=env)
    first = run_command(
        [LAUNCHER, "--gpu=T4", "build"], cwd=project, env=env
    )
    second = run_command([LAUNCHER, "test"], cwd=project, env=env)

    assert "subsequent targets reuse this selection" in selected.stdout
    assert "selected accelerator=T4" in first.stdout
    assert (
        "[cloudmake] backend=colab-notebook accelerator=T4 "
        "session=tilelang-lab resource=started"
    ) in first.stdout
    assert (
        "[cloudmake] backend=colab-notebook accelerator=T4 "
        "session=tilelang-lab resource=reused"
    ) in second.stdout

    env["FAKE_COLAB_TARGET_EXIT"] = "2"
    env["FAKE_COLAB_TARGET_OUTPUT"] = "make: deliberate project failure"
    failed = run_command(
        [LAUNCHER, "gemm"], cwd=project, env=env, check=False
    )

    assert failed.returncode == 2
    assert "make: deliberate project failure" in failed.stdout
    assert "[cloudmake] target 'gemm' failed with exit status 2" in failed.stdout
    assert "CalledProcessError" not in failed.stdout
    assert "Traceback" not in failed.stdout
    assert "resource=reused" in failed.stdout
    assert "[cloudmake] notebook=" in failed.stdout
    assert "provenance=" in failed.stdout
    runner = next((tmp_path / "state").rglob("runner.ipynb"))
    assert runner.is_file()
    latest = next((tmp_path / "state" / "projects").glob("*/runs/latest.json"))
    provenance = json.loads(latest.read_text(encoding="utf-8"))
    assert provenance["target"] == "gemm"
    assert provenance["status"] == "failed"
    assert provenance["exit_code"] == 2


@pytest.mark.integration
def test_colab_launcher_retains_unexpected_notebook_traceback(
    fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_colab(fake_bin)
    project = external_project(tmp_path / "external-infrastructure-failure")
    env = launcher_environment(fake_bin, tmp_path)
    env["COLAB_SESSION"] = "diagnostic-session"
    env["FAKE_COLAB_NOTEBOOK_INTERNAL_FAIL"] = "1"

    result = run_command(
        [LAUNCHER, "-b", "colab", "build"],
        cwd=project,
        env=env,
        check=False,
    )

    assert result.returncode != 0
    assert "Traceback (most recent call last):" in result.stdout
    assert "unexpected notebook infrastructure failure" in result.stdout
    assert "[cloudmake] infrastructure failure: notebook execution" in result.stdout
    assert "target 'build' failed with exit status" not in result.stdout
    assert "[cloudmake] notebook=" in result.stdout
    assert "provenance=" in result.stdout


@pytest.mark.integration
def test_colab_capacity_retry_allocates_after_two_failures_and_runs_target_once(
    fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_colab(fake_bin)
    project = external_project(tmp_path / "capacity-eventual-success")
    env = launcher_environment(fake_bin, tmp_path)
    env.update(
        {
            "FAKE_COLAB_CAPACITY_FAILURES": "2",
            "CLOUDMAKE_RETRY_BASE_SECONDS": "0.01",
            "CLOUDMAKE_RETRY_MAX_SECONDS": "0.01",
            "CLOUDMAKE_RETRY_JITTER": "0",
        }
    )

    result = run_command(
        [LAUNCHER, "-b", "colab", "--gpu=T4", "--retry-for=2s", "build"],
        cwd=project,
        env=env,
    )

    colab_calls = calls(Path(env["FAKE_LOG"]), "colab")
    assert sum(call[1] == "new" for call in colab_calls) == 3
    assert sum(
        call[1] == "exec" and call[-1].endswith("runner.ipynb")
        for call in colab_calls
    ) == 1
    assert "capacity unavailable: colab TooManyAssignmentsError" in result.stdout
    assert "attempt=1" in result.stdout
    assert "attempt=2" in result.stdout
    assert "elapsed=" in result.stdout
    assert "remaining=" in result.stdout
    assert "next=" in result.stdout
    latest = next((tmp_path / "state" / "projects").glob("*/runs/latest.json"))
    provenance = json.loads(latest.read_text(encoding="utf-8"))
    assert provenance["allocation"] == {"attempts": 3, "outcome": "allocated"}
    assert provenance["status"] == "succeeded"
    run_records = [
        path
        for path in latest.parent.glob("*.json")
        if path.name != "latest.json"
    ]
    assert len(run_records) == 1


@pytest.mark.integration
def test_colab_capacity_retry_deadline_returns_tempfail_without_running_target(
    fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_colab(fake_bin)
    project = external_project(tmp_path / "capacity-timeout")
    env = launcher_environment(fake_bin, tmp_path)
    env.update(
        {
            "FAKE_COLAB_CAPACITY_UNAVAILABLE": "1",
            "CLOUDMAKE_RETRY_BASE_SECONDS": "0.2",
            "CLOUDMAKE_RETRY_MAX_SECONDS": "0.2",
            "CLOUDMAKE_RETRY_JITTER": "0",
        }
    )

    result = run_command(
        [LAUNCHER, "-b", "colab", "--retry-for=1s", "build"],
        cwd=project,
        env=env,
        check=False,
        timeout=10,
    )

    colab_calls = calls(Path(env["FAKE_LOG"]), "colab")
    assert result.returncode == 75
    assert "retry deadline expired" in result.stdout
    assert "remaining=0s" in result.stdout
    assert not any(
        call[1] == "exec" and call[-1].endswith("runner.ipynb")
        for call in colab_calls
    )
    latest = next((tmp_path / "state" / "projects").glob("*/runs/latest.json"))
    provenance = json.loads(latest.read_text(encoding="utf-8"))
    assert provenance["exit_code"] == 75
    assert provenance["allocation"]["outcome"] == "capacity-timeout"
    assert provenance["allocation"]["attempts"] >= 1
    assert provenance["phase"] == "allocation"
    assert provenance["provider_state"] == "absent"
    assert provenance["runtime_state"] == "absent"
    assert provenance["target_submission"] == "not_submitted"
    assert provenance["retry_safe"] is True
    assert provenance["failure_code"] == "capacity_retry_deadline_exceeded"


@pytest.mark.integration
def test_colab_start_capacity_deadline_also_returns_tempfail(
    fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_colab(fake_bin)
    project = external_project(tmp_path / "start-capacity-timeout")
    env = launcher_environment(fake_bin, tmp_path)
    env.update(
        {
            "FAKE_COLAB_CAPACITY_UNAVAILABLE": "1",
            "CLOUDMAKE_RETRY_BASE_SECONDS": "2",
            "CLOUDMAKE_RETRY_MAX_SECONDS": "2",
            "CLOUDMAKE_RETRY_JITTER": "0",
        }
    )

    result = run_command(
        [LAUNCHER, "-b", "colab", "--retry-for=1s", "--start"],
        cwd=project,
        env=env,
        check=False,
        timeout=10,
    )

    assert result.returncode == 75
    assert "retry deadline expired" in result.stdout
    assert not any(
        call[1] == "exec" for call in calls(Path(env["FAKE_LOG"]), "colab")
    )


@pytest.mark.integration
@pytest.mark.parametrize(
    ("allocation_error", "diagnostic"),
    [
        pytest.param(
            "Invalid accelerator request", "Invalid accelerator request", id="invalid-request"
        ),
        pytest.param(
            "╭─ Traceback (most recent call last) ─╮\n"
            "│   if get_status_code(e) == 412:   │\n"
            "│       raise TooManyAssignmentsError(str(e))\n"
            "╰───────────────────────────────────╯\n"
            "\x1b[1mColabRequestError:\x1b[0m Failed to issue request POST "
            "https://example.invalid/tun/m/assign: Service Unavailable",
            "Service Unavailable",
            id="http-503-rich-traceback",
        ),
    ],
)
def test_colab_retry_does_not_repeat_non_capacity_allocation_error(
    fake_bin: Path, tmp_path: Path, allocation_error: str, diagnostic: str
) -> None:
    install_fake_colab(fake_bin)
    project = external_project(tmp_path / "non-retryable-allocation")
    env = launcher_environment(fake_bin, tmp_path)
    env.update(
        {
            "FAKE_COLAB_ALLOCATION_ERROR": allocation_error,
            "CLOUDMAKE_RETRY_BASE_SECONDS": "0.01",
            "CLOUDMAKE_RETRY_MAX_SECONDS": "0.01",
            "CLOUDMAKE_RETRY_JITTER": "0",
        }
    )

    result = run_command(
        [LAUNCHER, "-b", "colab", "--retry-for=1s", "build"],
        cwd=project,
        env=env,
        check=False,
        timeout=10,
    )

    colab_calls = calls(Path(env["FAKE_LOG"]), "colab")
    assert result.returncode != 0
    assert diagnostic in result.stdout
    assert "capacity unavailable" not in result.stdout
    assert sum(call[1] == "new" for call in colab_calls) == 1
    assert not any(call[1] in {"exec", "stop"} for call in colab_calls)


@pytest.mark.integration
def test_colab_timed_out_allocation_is_not_resubmitted(
    fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_colab(fake_bin)
    project = external_project(tmp_path / "ambiguous-allocation")
    env = launcher_environment(fake_bin, tmp_path)
    env.update(
        {
            "FAKE_COLAB_ALLOCATION_SLEEP": "1",
            "COLAB_ALLOCATION_COMMAND_TIMEOUT": "0.1",
        }
    )

    result = run_command(
        [LAUNCHER, "-b", "colab", "build"],
        cwd=project,
        env=env,
        check=False,
    )

    colab_calls = calls(Path(env["FAKE_LOG"]), "colab")
    assert result.returncode == 75
    assert "Try later" in result.stdout
    assert "--retry-for=1s --start" in result.stdout
    assert sum(call[1] == "new" for call in colab_calls) == 1
    assert not any(call[1] == "exec" for call in colab_calls)
    latest = next((tmp_path / "state" / "projects").glob("*/runs/latest.json"))
    provenance = json.loads(latest.read_text(encoding="utf-8"))
    assert provenance["allocation"]["outcome"] == "allocation-deferred"
    assert provenance["allocation"]["classification"] == "submission-timeout"
    assert provenance["phase"] == "allocation"
    assert provenance["target_submission"] == "not_submitted"
    assert provenance["retry_safe"] is True
    assert provenance["failure_code"] == "allocation_reconciliation_deferred"


@pytest.mark.integration
def test_colab_retry_never_recreates_existing_session_after_readiness_ambiguity(
    fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_colab(fake_bin)
    project = external_project(tmp_path / "existing-ambiguous-session")
    env = launcher_environment(fake_bin, tmp_path)
    remote = Path(env["FAKE_REMOTE"])
    remote.mkdir(parents=True)
    (remote / "session-cuda-build").write_text("running", encoding="utf-8")
    env.update(
        {
            "COLAB_SESSION": "cuda-build",
            "FAKE_COLAB_READINESS_FAIL_ALWAYS": "1",
            "COLAB_READY_TIMEOUT": "0.7",
            "COLAB_READY_POLL_SECONDS": "0.01",
            "COLAB_READY_PROBE_TIMEOUT": "0.2",
        }
    )

    result = run_command(
        [LAUNCHER, "-b", "colab", "--retry-for=2h", "build"],
        cwd=project,
        env=env,
        check=False,
    )

    colab_calls = calls(Path(env["FAKE_LOG"]), "colab")
    assert result.returncode != 0
    assert "pre-existing unreachable session was not stopped, recreated, or adopted" in result.stdout
    assert not any(call[1] == "new" for call in colab_calls)
    assert not any(call[1] == "stop" for call in colab_calls)
    assert sum(
        call[1] == "exec" and call[-1].endswith("remote_prerequisites.py")
        for call in colab_calls
    ) >= 2
    latest = next((tmp_path / "state" / "projects").glob("*/runs/latest.json"))
    provenance = json.loads(latest.read_text(encoding="utf-8"))
    assert provenance["allocation"] == {"attempts": 0, "outcome": "reused"}


@pytest.mark.integration
def test_colab_capacity_without_retry_for_remains_fail_fast(
    fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_colab(fake_bin)
    project = external_project(tmp_path / "capacity-fail-fast")
    env = launcher_environment(fake_bin, tmp_path)
    env["FAKE_COLAB_CAPACITY_UNAVAILABLE"] = "1"

    result = run_command(
        [LAUNCHER, "-b", "colab", "build"],
        cwd=project,
        env=env,
        check=False,
    )

    colab_calls = calls(Path(env["FAKE_LOG"]), "colab")
    assert result.returncode != 0
    assert "TooManyAssignmentsError" in result.stdout
    assert "retry disabled" in result.stdout
    assert sum(call[1] == "new" for call in colab_calls) == 1
    assert "next=" not in result.stdout


@pytest.mark.integration
@pytest.mark.parametrize("duration", ["eventually", "0s", "25h"])
def test_invalid_retry_duration_is_rejected_before_contacting_colab(
    fake_bin: Path, tmp_path: Path, duration: str
) -> None:
    install_fake_colab(fake_bin)
    project = external_project(tmp_path / "invalid-retry-duration")
    env = launcher_environment(fake_bin, tmp_path)

    result = run_command(
        [LAUNCHER, "-b", "colab", f"--retry-for={duration}", "build"],
        cwd=project,
        env=env,
        check=False,
    )

    assert result.returncode == 2
    assert "--retry-for" in result.stdout
    assert calls(Path(env["FAKE_LOG"]), "colab") == []


@pytest.mark.integration
def test_colab_native_archive_excludes_only_cloudmake_owned_root_paths(
    prototype: Path, fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_colab(fake_bin)
    env = fake_environment(fake_bin, tmp_path)
    for name in (".git", ".cloud-state", ".cloudmake"):
        directory = prototype / name
        directory.mkdir(exist_ok=True)
        (directory / "excluded.txt").write_text("excluded", encoding="utf-8")
    for name in ("artifacts", ".artifacts"):
        directory = prototype / name
        directory.mkdir(exist_ok=True)
        (directory / "included.txt").write_text("included", encoding="utf-8")
    for name in ("build", ".venv", "__pycache__", ".pytest_cache"):
        directory = prototype / "any-layout" / name
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "included.txt").write_text("included", encoding="utf-8")
    (prototype / "kept.txt").write_text("kept", encoding="utf-8")
    (prototype / "generated_output.ipynb").write_text("included", encoding="utf-8")

    run_command(["make", "sync"], cwd=prototype, env=env)

    archive_path = source_archive(Path(env["FAKE_REMOTE"]))
    with tarfile.open(archive_path, "r:gz") as archive:
        names = {name.removeprefix("./") for name in archive.getnames()}
    assert "kept.txt" in names
    assert "generated_output.ipynb" in names
    for name in ("build", ".venv", "__pycache__", ".pytest_cache"):
        assert f"any-layout/{name}/included.txt" in names
    assert "artifacts/included.txt" in names
    assert ".artifacts/included.txt" in names
    assert not any(
        name.split("/", 1)[0] in {".git", ".cloud-state", ".cloudmake"}
        for name in names
    )


@pytest.mark.integration
def test_colab_native_collect_fetch_open_and_stop(
    prototype: Path, fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_colab(fake_bin)
    env = fake_environment(fake_bin, tmp_path)

    run_command(
        [
            "make",
            "REMOTE_TARGET=package",
            "REMOTE_COLLECT_DIR_B64=b3V0cHV0",
            "collect",
        ],
        cwd=prototype,
        env=env,
    )
    run_command(["make", "fetch"], cwd=prototype, env=env)
    run_command(["make", "open"], cwd=prototype, env=env)
    run_command(["make", "stop"], cwd=prototype, env=env)

    assert (prototype / ".cloudmake" / "artifacts" / "hello").read_text(
        encoding="utf-8"
    ) == "fake artifact\n"
    colab_calls = calls(Path(env["FAKE_LOG"]), "colab")
    assert sum(
        call[1] == "exec" and call[-1].endswith("remote_prerequisites.py")
        for call in colab_calls
    ) == 3
    assert any(call[1] == "url" and "--open" in call for call in colab_calls)
    assert any(call[1] == "stop" for call in colab_calls)


@pytest.mark.integration
def test_colab_native_reconciles_a_disappeared_session(
    prototype: Path, fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_colab(fake_bin)
    env = fake_environment(fake_bin, tmp_path)
    run_command(["make", *engine_dispatch("build")], cwd=prototype, env=env)
    remote = Path(env["FAKE_REMOTE"])
    (remote / "session-cloud-build-prototype").unlink()
    (remote / "source.sha256").unlink()
    (remote / ".cloudmake-owner.json").unlink()
    Path(env["FAKE_LOG"]).write_text("", encoding="utf-8")

    run_command(["make", *engine_dispatch("test")], cwd=prototype, env=env)

    colab_calls = calls(Path(env["FAKE_LOG"]), "colab")
    assert any(call[1] == "new" for call in colab_calls)
    assert any(is_source_archive_upload(call) for call in colab_calls)


@pytest.mark.integration
def test_colab_native_retries_only_the_non_mutating_readiness_probe(
    prototype: Path, fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_colab(fake_bin)
    env = fake_environment(fake_bin, tmp_path)
    env["FAKE_COLAB_READINESS_FAIL_ONCE"] = "1"

    result = run_command(["make", *engine_dispatch("build")], cwd=prototype, env=env)

    assert "Session is not ready" in result.stdout
    colab_calls = calls(Path(env["FAKE_LOG"]), "colab")
    readiness = [
        call
        for call in colab_calls
        if call[1] == "exec" and call[-1].endswith("remote_prerequisites.py")
    ]
    target_runs = [
        call
        for call in colab_calls
        if call[1] == "exec" and call[-1].endswith("runner.ipynb")
    ]
    assert len(readiness) == 2
    assert len(target_runs) == 1


@pytest.mark.integration
def test_colab_native_releases_only_a_newly_created_never_ready_session(
    prototype: Path, fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_colab(fake_bin)
    env = fake_environment(fake_bin, tmp_path)
    env["FAKE_COLAB_READINESS_FAIL_ALWAYS"] = "1"
    env.update(
        {
            "COLAB_READY_TIMEOUT": "0.08",
            "COLAB_READY_POLL_SECONDS": "0.01",
            "COLAB_READY_PROBE_TIMEOUT": "0.02",
        }
    )

    result = run_command(
        ["make", *engine_dispatch("build")], cwd=prototype, env=env, check=False
    )

    assert result.returncode != 0
    assert "retrying the command is safe" in result.stdout
    colab_calls = calls(Path(env["FAKE_LOG"]), "colab")
    assert sum(call[1] == "new" for call in colab_calls) == 1
    assert sum(call[1] == "stop" for call in colab_calls) == 1
    assert not any(
        call[1] == "exec" and call[-1].endswith("runner.ipynb")
        for call in colab_calls
    )


@pytest.mark.integration
def test_colab_readiness_waits_through_multiple_failures_without_replaying_target(
    fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_colab(fake_bin)
    project = external_project(tmp_path / "delayed-colab")
    env = launcher_environment(fake_bin, tmp_path)
    env.update(
        {
            "FAKE_COLAB_READINESS_FAILURES": "3",
            "COLAB_READY_TIMEOUT": "3",
            "COLAB_READY_POLL_SECONDS": "0.01",
            "COLAB_READY_PROBE_TIMEOUT": "1",
        }
    )

    result = run_command([LAUNCHER, "-b", "colab", "build"], cwd=project, env=env)

    assert "became ready after 4 probes" in result.stdout
    all_calls = calls(Path(env["FAKE_LOG"]))
    assert sum(
        call[0] == "colab"
        and call[1] == "exec"
        and call[-1].endswith("remote_prerequisites.py")
        for call in all_calls
    ) == 4
    assert [call for call in all_calls if call[0] == "target"] == [["target", "build"]]


@pytest.mark.integration
def test_colab_new_never_ready_session_is_bounded_and_safe_in_provenance(
    fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_colab(fake_bin)
    project = external_project(tmp_path / "never-ready-new")
    env = launcher_environment(fake_bin, tmp_path)
    env.update(
        {
            "FAKE_COLAB_READINESS_FAIL_ALWAYS": "1",
            "COLAB_READY_TIMEOUT": "0.12",
            "COLAB_READY_POLL_SECONDS": "0.01",
            "COLAB_READY_PROBE_TIMEOUT": "0.03",
        }
    )

    result = run_command(
        [LAUNCHER, "-b", "colab", "build"], cwd=project, env=env, check=False
    )

    assert result.returncode == 75
    assert "target was not submitted" in result.stdout
    assert "retrying the command is safe" in result.stdout
    all_calls = calls(Path(env["FAKE_LOG"]))
    assert sum(call[0] == "colab" and call[1] == "new" for call in all_calls) == 1
    assert sum(call[0] == "colab" and call[1] == "stop" for call in all_calls) == 1
    assert not any(call[0] == "target" for call in all_calls)
    latest = next((tmp_path / "state" / "projects").glob("*/runs/latest.json"))
    provenance = json.loads(latest.read_text(encoding="utf-8"))
    assert provenance["phase"] == "readiness"
    assert provenance["provider_state"] == "stopped"
    assert provenance["session_created"] is True
    assert provenance["target_submission"] == "not_submitted"
    assert provenance["retry_safe"] is True
    assert provenance["failure_code"] == "readiness_deadline_exceeded"


@pytest.mark.integration
def test_colab_preexisting_unreachable_session_is_left_untouched(
    fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_colab(fake_bin)
    project = external_project(tmp_path / "unreachable-existing")
    env = launcher_environment(fake_bin, tmp_path)
    run_command([LAUNCHER, "-b", "colab", "--start"], cwd=project, env=env)
    Path(env["FAKE_LOG"]).write_text("", encoding="utf-8")
    env.update(
        {
            "FAKE_COLAB_READINESS_FAIL_ALWAYS": "1",
            "COLAB_READY_TIMEOUT": "0.12",
            "COLAB_READY_POLL_SECONDS": "0.01",
            "COLAB_READY_PROBE_TIMEOUT": "0.03",
        }
    )

    result = run_command(
        [LAUNCHER, "-b", "colab", "build"], cwd=project, env=env, check=False
    )

    assert result.returncode == 75
    assert "pre-existing unreachable session was not stopped, recreated, or adopted" in result.stdout
    all_calls = calls(Path(env["FAKE_LOG"]))
    assert not any(call[0] == "colab" and call[1] in {"new", "stop"} for call in all_calls)
    assert not any(call[0] == "target" for call in all_calls)
    latest = next((tmp_path / "state" / "projects").glob("*/runs/latest.json"))
    provenance = json.loads(latest.read_text(encoding="utf-8"))
    assert provenance["provider_state"] == "unknown"
    assert provenance["runtime_state"] == "unreachable"
    assert provenance["session_created"] is False
    assert provenance["target_submission"] == "not_submitted"


@pytest.mark.integration
def test_colab_detects_reset_control_state_and_forces_full_stateless_sync(
    prototype: Path, fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_colab(fake_bin)
    env = fake_environment(fake_bin, tmp_path)
    run_command(["make", *engine_dispatch("build")], cwd=prototype, env=env)
    remote = Path(env["FAKE_REMOTE"])
    (remote / ".cloudmake-owner.json").unlink()
    (remote / "source.sha256").unlink()
    Path(env["FAKE_LOG"]).write_text("", encoding="utf-8")

    result = run_command(["make", *engine_dispatch("test")], cwd=prototype, env=env)

    assert "Detected reset runtime" in result.stdout
    assert "runtime-local generated state may be gone" in result.stdout
    all_calls = calls(Path(env["FAKE_LOG"]), "colab")
    assert not any(call[1] == "new" for call in all_calls)
    assert any(
        is_source_archive_upload(call)
        for call in all_calls
    )


@pytest.mark.integration
def test_colab_idempotent_preparation_runs_on_fresh_and_reset_only(
    prototype: Path, fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_colab(fake_bin)
    env = fake_environment(fake_bin, tmp_path)
    command = ["make", "COLAB_SESSION_PREPARE_TARGET=bootstrap", *engine_dispatch("build")]

    run_command(command, cwd=prototype, env=env)
    run_command(command, cwd=prototype, env=env)
    (prototype / "preparation-input.txt").write_text("changed\n", encoding="utf-8")
    run_command(command, cwd=prototype, env=env)
    remote = Path(env["FAKE_REMOTE"])
    (remote / ".cloudmake-owner.json").unlink()
    (remote / "source.sha256").unlink()
    run_command(command, cwd=prototype, env=env)

    targets = [call[1] for call in calls(Path(env["FAKE_LOG"])) if call[0] == "target"]
    assert targets == [
        "bootstrap",
        "build",
        "build",
        "bootstrap",
        "build",
        "bootstrap",
        "build",
    ]


@pytest.mark.integration
@pytest.mark.parametrize(
    ("failure_variable", "failure_code", "preparation_state"),
    [
        (
            "FAKE_COLAB_PREP_RECEIPT_UPLOAD_FAIL",
            "preparation_receipt_upload_failed",
            "succeeded",
        ),
        (
            "FAKE_COLAB_PREP_INSTALL_FAIL",
            "preparation_receipt_install_ambiguous",
            "ambiguous",
        ),
    ],
)
def test_colab_preparation_receipt_failures_keep_requested_target_unsubmitted(
    fake_bin: Path,
    tmp_path: Path,
    failure_variable: str,
    failure_code: str,
    preparation_state: str,
) -> None:
    install_fake_colab(fake_bin)
    project = external_project(tmp_path / failure_code)
    env = launcher_environment(fake_bin, tmp_path)
    env["COLAB_SESSION_PREPARE_TARGET"] = "bootstrap"
    env[failure_variable] = "1"

    result = run_command(
        [LAUNCHER, "-b", "colab", "build"], cwd=project, env=env, check=False
    )

    assert result.returncode != 0
    assert "requested target was not submitted" in result.stdout
    assert [call for call in calls(Path(env["FAKE_LOG"])) if call[0] == "target"] == [
        ["target", "bootstrap"]
    ]
    latest = next((tmp_path / "state" / "projects").glob("*/runs/latest.json"))
    provenance = json.loads(latest.read_text(encoding="utf-8"))
    assert provenance["phase"] == "preparation"
    assert provenance["provider_state"] == "unknown"
    assert provenance["preparation_state"] == preparation_state
    assert provenance["target_submission"] == "not_submitted"
    assert provenance["retry_safe"] is True
    assert provenance["failure_code"] == failure_code


@pytest.mark.integration
def test_colab_connection_loss_after_submission_is_ambiguous_and_never_replayed(
    fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_colab(fake_bin)
    project = external_project(tmp_path / "ambiguous-target")
    env = launcher_environment(fake_bin, tmp_path)
    env["FAKE_COLAB_TARGET_CONNECTION_FAIL"] = "1"

    result = run_command(
        [LAUNCHER, "-b", "colab", "build"], cwd=project, env=env, check=False
    )

    assert result.returncode != 0
    assert "Automatic replay is unsafe" in result.stdout
    assert [call for call in calls(Path(env["FAKE_LOG"])) if call[0] == "target"] == [
        ["target", "build"]
    ]
    latest = next((tmp_path / "state" / "projects").glob("*/runs/latest.json"))
    provenance = json.loads(latest.read_text(encoding="utf-8"))
    assert provenance["phase"] == "target_execution"
    assert provenance["provider_state"] == "unknown"
    assert provenance["target_submission"] == "ambiguous"
    assert provenance["retry_safe"] is False
    assert provenance["failure_code"] == "ambiguous_execution"


@pytest.mark.integration
def test_colab_native_refuses_foreign_workspace_without_explicit_adoption(
    prototype: Path, fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_colab(fake_bin)
    env = fake_environment(fake_bin, tmp_path)
    env["COLAB_SESSION"] = "shared-workspace"
    remote = Path(env["FAKE_REMOTE"])
    remote.mkdir(parents=True, exist_ok=True)
    (remote / ".cloudmake-owner.json").write_text(
        json.dumps(
            {
                "schema": 1,
                "project_id": "foreign",
                "project_name": "other-project",
                "source_path": "/other/project",
                "hostname": "other-host",
            }
        ),
        encoding="utf-8",
    )

    refused = run_command(
        ["make", *engine_dispatch("build")], cwd=prototype, env=env, check=False
    )
    assert refused.returncode != 0
    assert "refusing to replace Colab session" in refused.stdout
    assert any(
        call[1] == "new" and "shared-workspace" in call
        for call in calls(Path(env["FAKE_LOG"]), "colab")
    )
    assert not any(
        is_source_archive_upload(call)
        for call in calls(Path(env["FAKE_LOG"]), "colab")
    )

    adopted = run_command(
        ["make", "CLOUDMAKE_ADOPT=1", *engine_dispatch("build")],
        cwd=prototype,
        env=env,
    )
    assert "Adopting Colab session" in adopted.stdout


@pytest.mark.integration
def test_colab_owner_download_failure_never_overwrites_foreign_workspace(
    fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_colab(fake_bin)
    project = external_project(tmp_path / "owner-download-ambiguity")
    env = launcher_environment(fake_bin, tmp_path)
    env["COLAB_SESSION"] = "shared-foreign"
    env["FAKE_COLAB_OWNER_DOWNLOAD_CONNECTION_FAIL"] = "1"
    remote = Path(env["FAKE_REMOTE"])
    remote.mkdir(parents=True)
    (remote / "session-shared-foreign").write_text("running", encoding="utf-8")
    foreign_owner = {
        "schema": 1,
        "project_id": "foreign",
        "project_name": "other-project",
        "source_path": "/other/project",
        "hostname": "other-host",
    }
    (remote / ".cloudmake-owner.json").write_text(
        json.dumps(foreign_owner), encoding="utf-8"
    )
    (remote / "source.sha256").write_text("f" * 64 + "\n", encoding="utf-8")

    result = run_command(
        [LAUNCHER, "-b", "colab", "build"], cwd=project, env=env, check=False
    )

    assert result.returncode != 0
    assert "owner exists but could not be read" in result.stdout
    assert "synchronization was refused" in result.stdout
    assert json.loads(
        (remote / ".cloudmake-owner.json").read_text(encoding="utf-8")
    ) == foreign_owner
    all_calls = calls(Path(env["FAKE_LOG"]))
    assert not any(
        call[0] == "colab" and call[1] in {"new", "stop"} for call in all_calls
    )
    assert not any(
        call[0] == "colab" and is_source_archive_upload(call)
        for call in all_calls
    )
    assert not any(call[0] == "target" for call in all_calls)
    latest = next((tmp_path / "state" / "projects").glob("*/runs/latest.json"))
    provenance = json.loads(latest.read_text(encoding="utf-8"))
    assert provenance["phase"] == "ownership"
    assert provenance["provider_state"] == "unknown"
    assert provenance["runtime_state"] == "unreachable"
    assert provenance["session_created"] is False
    assert provenance["target_submission"] == "not_submitted"
    assert provenance["retry_safe"] is True
    assert provenance["failure_code"] == "owner_record_unreadable"


@pytest.mark.integration
def test_colab_fingerprint_download_failure_is_not_treated_as_reset(
    fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_colab(fake_bin)
    project = external_project(tmp_path / "fingerprint-download-ambiguity")
    env = launcher_environment(fake_bin, tmp_path)
    run_command([LAUNCHER, "-b", "colab", "build"], cwd=project, env=env)
    Path(env["FAKE_LOG"]).write_text("", encoding="utf-8")
    env["FAKE_COLAB_FINGERPRINT_DOWNLOAD_CONNECTION_FAIL"] = "1"

    result = run_command(
        [LAUNCHER, "-b", "colab", "test"], cwd=project, env=env, check=False
    )

    assert result.returncode != 0
    assert "fingerprint exists but could not be read" in result.stdout
    all_calls = calls(Path(env["FAKE_LOG"]))
    assert not any(
        call[0] == "colab" and is_source_archive_upload(call)
        for call in all_calls
    )
    assert not any(call[0] == "target" for call in all_calls)
    latest = next((tmp_path / "state" / "projects").glob("*/runs/latest.json"))
    provenance = json.loads(latest.read_text(encoding="utf-8"))
    assert provenance["phase"] == "synchronization"
    assert provenance["provider_state"] == "unknown"
    assert provenance["runtime_state"] == "unreachable"
    assert provenance["target_submission"] == "not_submitted"
    assert provenance["retry_safe"] is True
    assert provenance["failure_code"] == "fingerprint_unreadable"


@pytest.mark.integration
@pytest.mark.parametrize(
    ("hang", "phase", "failure", "retry_safe"),
    [
        ("control_state.py", "ownership", "control_state_timeout", True),
        ("fingerprint-download", "synchronization", "fingerprint_timeout", True),
        ("archive-upload", "synchronization", "source_upload_timeout", False),
        ("sync.py", "synchronization", "source_sync_timeout", False),
    ],
)
def test_colab_setup_deadline_stops_before_submission_and_releases_lock(
    fake_bin: Path, tmp_path: Path, hang: str, phase: str, failure: str, retry_safe: bool,
) -> None:
    install_fake_colab(fake_bin)
    project = external_project(tmp_path / "stalled-colab")
    env = launcher_environment(fake_bin, tmp_path)
    env.update(
        COLAB_SESSION="deadline-test",
        COLAB_CONTROL_COMMAND_TIMEOUT="1",
        COLAB_SETUP_COMMAND_TIMEOUT="1",
    )
    log = Path(env["FAKE_LOG"])
    if hang == "fingerprint-download":
        run_command([LAUNCHER, "-b", "colab", "build"], cwd=project, env=env)
        log.unlink()
    env["FAKE_COLAB_HANG"] = hang

    result = run_command(
        [LAUNCHER, "-b", "colab", "test"],
        cwd=project, env=env, check=False, timeout=10,
    )

    assert result.returncode != 0
    assert "timed out" in result.stdout or "exceeded its 1s deadline" in result.stdout
    latest = next((tmp_path / "state" / "projects").glob("*/runs/latest.json"))
    record = json.loads(latest.read_text(encoding="utf-8"))
    assert record["phase"] == phase
    assert record["failure_code"] == failure
    assert record["target_submission"] == "not_submitted"
    assert record["retry_safe"] is retry_safe
    assert record["attempts"][0]["outcome"] == "not_submitted"
    assert record["replay_safe"] is False
    assert not any(call[0] == "target" for call in calls(log))
    assert not list((tmp_path / "state").rglob("remote-source.sha256.tmp"))
    run_command([LAUNCHER, "-b", "colab", "--stop"], cwd=project, env=env, timeout=5)
    assert not (Path(env["FAKE_REMOTE"]) / "session-deadline-test").exists()


@pytest.mark.integration
def test_colab_fetch_rejects_malicious_artifact_and_preserves_existing_output(
    prototype: Path, fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_colab(fake_bin)
    env = fake_environment(fake_bin, tmp_path)
    env["FAKE_MALICIOUS_ARTIFACT"] = "1"
    artifacts = prototype / "artifacts"
    artifacts.mkdir()
    (artifacts / "keep").write_text("keep", encoding="utf-8")

    result = run_command(
        [
            "make",
            "REMOTE_TARGET=package",
            "REMOTE_COLLECT_DIR_B64=b3V0cHV0",
            "collect",
        ],
        cwd=prototype,
        env=env,
        check=False,
    )

    assert result.returncode != 0
    assert (artifacts / "keep").read_text(encoding="utf-8") == "keep"
    assert not (prototype.parent / "escaped").exists()


@pytest.mark.integration
def test_kaggle_submits_every_target_but_reuses_local_snapshot(
    prototype: Path, fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_kaggle(fake_bin)
    env = fake_environment(fake_bin, tmp_path)
    common = ["make", "BACKEND=kaggle-notebook", "KAGGLE_USERNAME=tester", "KAGGLE_POLL_SECONDS=0.01"]

    first = run_command([*common, *engine_dispatch("build")], cwd=prototype, env=env)
    assert "Refreshed cached source archive" in first.stdout
    second = run_command([*common, *engine_dispatch("test")], cwd=prototype, env=env)
    assert "Source unchanged; reusing cached source archive" in second.stdout

    kaggle_calls = calls(Path(env["FAKE_LOG"]), "kaggle")
    assert sum(call[1:3] == ["kernels", "push"] for call in kaggle_calls) == 2
    metadata = json.loads(
        (prototype / ".cloud-state" / "kaggle-notebook" / "cloud-build-prototype" / "kernel" / "kernel-metadata.json").read_text(encoding="utf-8")
    )
    assert metadata["is_private"] is True
    assert metadata["enable_internet"] is False


@pytest.mark.integration
def test_kaggle_collect_and_fetch_return_artifact(
    prototype: Path, fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_kaggle(fake_bin)
    env = fake_environment(fake_bin, tmp_path)
    common = ["make", "BACKEND=kaggle-notebook", "KAGGLE_USERNAME=tester", "KAGGLE_POLL_SECONDS=0.01"]
    run_command(
        [
            *common,
            "REMOTE_TARGET=package",
            "REMOTE_COLLECT_DIR_B64=b3V0cHV0",
            "collect",
        ],
        cwd=prototype,
        env=env,
    )
    run_command([*common, "fetch"], cwd=prototype, env=env)
    assert (prototype / ".cloudmake" / "artifacts" / "hello").read_text(
        encoding="utf-8"
    ) == "fake artifact\n"


@pytest.mark.integration
def test_codespaces_uses_anchor_only_for_ssh_and_never_clones_project(
    prototype: Path, fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_ssh_tools(fake_bin)
    env = fake_environment(fake_bin, tmp_path)

    run_command(
        [
            "make",
            "BACKEND=codespaces-ssh",
            "CODESPACE=test-space",
            *engine_dispatch("build"),
        ],
        cwd=prototype,
        env=env,
    )
    run_command(
        ["make", "BACKEND=codespaces-ssh", "CODESPACE=test-space", "stop"],
        cwd=prototype,
        env=env,
    )

    all_calls = calls(Path(env["FAKE_LOG"]))
    serialized = json.dumps(all_calls)
    assert ["gh", "codespace", "ssh", "--config", "-c", "test-space"] in all_calls
    assert "git clone" not in serialized
    assert "git push" not in serialized
    assert "/workspaces/.cloudmake/cloud-build-prototype/src" in serialized
    assert any(call[0] == "rsync" and f"{prototype}/" in call for call in all_calls)
    assert ["gh", "codespace", "stop", "-c", "test-space"] in all_calls


@pytest.mark.integration
def test_colab_ssh_builds_proxy_configuration_and_uses_common_transport(
    prototype: Path, fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_colab(fake_bin)
    install_fake_ssh_tools(fake_bin)
    env = fake_environment(fake_bin, tmp_path)
    identity = tmp_path / "id_ed25519"
    identity.write_text("fake private key used only as a path", encoding="utf-8")

    run_command(
        [
            "make",
            "BACKEND=colab-ssh",
            f"COLAB_IDENTITY={identity}",
            *engine_dispatch("build"),
        ],
        cwd=prototype,
        env=env,
    )
    config = prototype / ".cloud-state" / "colab-ssh" / "cuda-build" / "ssh_config"
    content = config.read_text(encoding="utf-8")
    assert "Host colab.cuda-build" in content
    assert "ssh --proxy-mode" in content
    assert str(identity) in content

    all_calls = calls(Path(env["FAKE_LOG"]))
    serialized = json.dumps(all_calls)
    assert "/content/.cloudmake/cloud-build-prototype/src" in serialized
    assert any(call[0] == "rsync" for call in all_calls)


@pytest.mark.integration
def test_lightning_studio_uses_persistent_ssh_transport_without_git(
    prototype: Path, fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_lightning(fake_bin)
    install_fake_ssh_tools(fake_bin)
    env = fake_environment(fake_bin, tmp_path)
    identity = tmp_path / "lightning_rsa"
    identity.write_text("fake provider-owned private key", encoding="utf-8")
    Path(f"{identity}.pub").write_text("fake public key", encoding="utf-8")
    common = [
        "make",
        "BACKEND=lightning-studio-ssh",
        "LIGHTNING_STUDIO=test-studio",
        "LIGHTNING_TEAMSPACE=tester/general",
        "LIGHTNING_MACHINE=T4",
        f"LIGHTNING_IDENTITY={identity}",
    ]

    run_command([*common, *engine_dispatch("build")], cwd=prototype, env=env)
    switched = [
        value if value != "LIGHTNING_MACHINE=T4" else "LIGHTNING_MACHINE=L4"
        for value in common
    ]
    run_command([*switched, *engine_dispatch("build")], cwd=prototype, env=env)
    run_command([*common, "stop"], cwd=prototype, env=env)

    config = (
        prototype
        / ".cloud-state"
        / "lightning-studio-ssh"
        / "tester--general--test-studio"
        / "ssh_config"
    )
    contents = config.read_text(encoding="utf-8")
    assert "Host test-studio" in contents
    assert "Hostname ssh.lightning.ai" in contents
    assert str(identity) in contents
    assert "~/.ssh/lightning_rsa" not in contents
    generated_state = config.parent
    assert "fake provider-owned private key" not in "\n".join(
        path.read_text(encoding="utf-8", errors="ignore")
        for path in generated_state.rglob("*")
        if path.is_file()
    )

    all_calls = calls(Path(env["FAKE_LOG"]))
    serialized = json.dumps(all_calls)
    assert [
        "lightning",
        "studio",
        "start",
        "--name",
        "test-studio",
        "--teamspace",
        "tester/general",
        "--machine",
        "T4",
        "--create",
    ] in all_calls
    assert [
        "lightning",
        "studio",
        "switch",
        "--name",
        "test-studio",
        "--teamspace",
        "tester/general",
        "--machine",
        "L4",
    ] in all_calls
    assert [
        "lightning",
        "studio",
        "stop",
        "--name",
        "test-studio",
        "--teamspace",
        "tester/general",
    ] in all_calls
    assert (
        "/teamspace/studios/this_studio/.cloudmake/cloud-build-prototype/src"
        in serialized
    )
    assert "git clone" not in serialized
    assert "git push" not in serialized


def test_unknown_backend_fails_before_provider_execution(prototype: Path) -> None:
    result = run_command(
        ["make", "BACKEND=does-not-exist", *engine_dispatch("build")],
        cwd=prototype,
        check=False,
    )
    assert result.returncode != 0
    assert 'Unknown backend "does-not-exist"' in result.stdout


def test_help_keeps_notebook_and_ssh_names_distinct(prototype: Path) -> None:
    result = run_command(["make", "help"], cwd=prototype)
    assert "local" in result.stdout
    assert "colab-notebook" in result.stdout
    assert "kaggle-notebook" in result.stdout
    assert "colab-ssh" in result.stdout
    assert "codespaces-ssh" in result.stdout
    assert "host-ssh" in result.stdout
    assert "lightning-studio-ssh" in result.stdout


@pytest.mark.parametrize(
    "backend",
    [
        "local",
        "colab-notebook",
        "kaggle-notebook",
        "codespaces-ssh",
        "colab-ssh",
        "host-ssh",
        "lightning-studio-ssh",
    ],
)
@pytest.mark.parametrize("project_target", ["build", "test", "run"])
def test_engine_defines_no_project_target_shortcuts(
    prototype: Path, backend: str, project_target: str
) -> None:
    result = run_command(
        ["make", f"BACKEND={backend}", project_target],
        cwd=prototype,
        check=False,
    )

    assert result.returncode == 2
    assert "No rule to make target" in result.stdout
    assert project_target in result.stdout


@pytest.mark.parametrize(
    ("backend", "lifecycle", "capability"),
    [
        ("local", "local", "execute"),
        ("colab-notebook", "session", "incremental-sync"),
        ("kaggle-notebook", "batch", "batch"),
        ("codespaces-ssh", "session", "shell"),
        ("colab-ssh", "session", "gpu"),
        ("host-ssh", "session", "incremental-sync"),
        ("lightning-studio-ssh", "session", "persistent-storage"),
    ],
)
def test_backend_contract_declares_lifecycle_and_capabilities(
    prototype: Path, backend: str, lifecycle: str, capability: str
) -> None:
    result = run_command(["make", f"BACKEND={backend}", "backend-info"], cwd=prototype)
    assert "api=1" in result.stdout
    assert f"lifecycle={lifecycle}" in result.stdout
    assert capability in result.stdout
    assert "target_replay=none" in result.stdout


def test_api_1_backend_without_replay_declaration_defaults_to_none(
    prototype: Path,
) -> None:
    descriptor = prototype / "backend" / "legacy-api1" / "backend.mk"
    descriptor.parent.mkdir()
    descriptor.write_text(
        "BACKEND_TRANSPORT := local\n"
        "BACKEND_API_VERSION := 1\n"
        "BACKEND_LIFECYCLE := local\n"
        "BACKEND_CAPABILITIES := sync execute status artifacts\n",
        encoding="utf-8",
    )

    result = run_command(
        ["make", "BACKEND=legacy-api1", "backend-info"], cwd=prototype
    )

    assert "api=1" in result.stdout
    assert "target_replay=none" in result.stdout


def test_api_1_backend_rejects_unknown_replay_declaration(prototype: Path) -> None:
    descriptor = prototype / "backend" / "unsafe-api1" / "backend.mk"
    descriptor.parent.mkdir()
    descriptor.write_text(
        "BACKEND_TRANSPORT := local\n"
        "BACKEND_API_VERSION := 1\n"
        "BACKEND_LIFECYCLE := local\n"
        "BACKEND_CAPABILITIES := sync execute status artifacts\n"
        "BACKEND_TARGET_REPLAY := overlapping\n",
        encoding="utf-8",
    )

    result = run_command(
        ["make", "BACKEND=unsafe-api1", "backend-info"],
        cwd=prototype,
        check=False,
    )

    assert result.returncode == 2
    assert 'invalid BACKEND_TARGET_REPLAY "overlapping"' in result.stdout


@pytest.mark.integration
def test_ssh_remote_prerequisite_failure_blocks_sync(
    prototype: Path, fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_ssh_tools(fake_bin)
    env = fake_environment(fake_bin, tmp_path)
    env["FAKE_REMOTE_MISSING"] = "make"

    result = run_command(
        [
            "make",
            "BACKEND=codespaces-ssh",
            "CODESPACE=test-space",
            *engine_dispatch("build"),
        ],
        cwd=prototype,
        env=env,
        check=False,
    )
    assert result.returncode != 0
    assert "Missing required remote command: make" in result.stdout
    assert calls(Path(env["FAKE_LOG"]), "rsync") == []


@pytest.mark.parametrize(
    ("backend", "override", "missing"),
    [
        ("local", "MAKE_BIN=missing-make-for-test", "missing-make-for-test"),
        ("colab-notebook", "COLAB_BIN=missing-colab-for-test", "missing-colab-for-test"),
        ("kaggle-notebook", "KAGGLE_BIN=missing-kaggle-for-test", "missing-kaggle-for-test"),
        ("codespaces-ssh", "GH_BIN=missing-gh-for-test", "missing-gh-for-test"),
        ("colab-ssh", "COLAB_BIN=missing-colab-for-test", "missing-colab-for-test"),
        ("host-ssh", "SSH_BIN=missing-ssh-for-test", "missing-ssh-for-test"),
        ("lightning-studio-ssh", "LIGHTNING_BIN=missing-lightning-for-test", "missing-lightning-for-test"),
    ],
)
def test_prerequisites_reports_missing_backend_command(
    prototype: Path, backend: str, override: str, missing: str
) -> None:
    result = run_command(
        ["make", f"BACKEND={backend}", override, "prerequisites"],
        cwd=prototype,
        check=False,
    )

    assert result.returncode == 2
    assert f"Missing required command: {missing}" in result.stdout
    assert "README" in result.stdout


@pytest.mark.parametrize(
    ("backend", "arguments", "expected"),
    [
        ("kaggle-notebook", [], "KAGGLE_USERNAME"),
        ("codespaces-ssh", [], "CODESPACE"),
        ("colab-ssh", ["COLAB_IDENTITY=/does/not/exist"], "COLAB_IDENTITY"),
        ("host-ssh", [], "SSH_HOST"),
        (
            "lightning-studio-ssh",
            [
                "LIGHTNING_STUDIO=test-studio",
                "LIGHTNING_TEAMSPACE=tester/general",
                "LIGHTNING_IDENTITY=/does/not/exist",
            ],
            "LIGHTNING_IDENTITY",
        ),
    ],
)
def test_prerequisites_reports_missing_backend_setting(
    prototype: Path,
    fake_bin: Path,
    tmp_path: Path,
    backend: str,
    arguments: list[str],
    expected: str,
) -> None:
    install_fake_colab(fake_bin)
    install_fake_kaggle(fake_bin)
    install_fake_lightning(fake_bin)
    install_fake_ssh_tools(fake_bin)
    env = fake_environment(fake_bin, tmp_path)

    result = run_command(
        ["make", f"BACKEND={backend}", *arguments, "prerequisites"],
        cwd=prototype,
        env=env,
        check=False,
    )

    assert result.returncode == 2
    assert expected in result.stdout


@pytest.mark.parametrize("host", ["researcher@lab.example --bad-option", "-V"])
def test_host_ssh_prerequisites_requires_a_simple_openssh_alias(
    prototype: Path, fake_bin: Path, tmp_path: Path, host: str
) -> None:
    install_fake_ssh_tools(fake_bin)
    env = fake_environment(fake_bin, tmp_path)

    result = run_command(
        [
            "make",
            "BACKEND=host-ssh",
            f"SSH_HOST={host}",
            "prerequisites",
        ],
        cwd=prototype,
        env=env,
        check=False,
    )

    assert result.returncode == 2
    assert "SSH_HOST must be a simple OpenSSH Host alias beginning with" in result.stdout
    assert calls(Path(env["FAKE_LOG"]), "ssh") == []


@pytest.mark.parametrize(
    ("setting", "expected"),
    [
        ("KAGGLE_TIMEOUT=0", "KAGGLE_TIMEOUT must be a positive number"),
        ("KAGGLE_POLL_SECONDS=soon", "KAGGLE_POLL_SECONDS must be a positive number"),
    ],
)
def test_kaggle_prerequisites_reject_invalid_timing_settings(
    prototype: Path,
    fake_bin: Path,
    tmp_path: Path,
    setting: str,
    expected: str,
) -> None:
    install_fake_kaggle(fake_bin)
    env = fake_environment(fake_bin, tmp_path)

    result = run_command(
        [
            "make",
            "BACKEND=kaggle-notebook",
            "KAGGLE_USERNAME=tester",
            setting,
            "prerequisites",
        ],
        cwd=prototype,
        env=env,
        check=False,
    )

    assert result.returncode == 2
    assert expected in result.stdout


@pytest.mark.integration
@pytest.mark.parametrize(
    ("backend", "arguments", "expected_program"),
    [
        ("colab-notebook", [], "colab"),
        ("kaggle-notebook", ["KAGGLE_USERNAME=tester"], "kaggle"),
        ("codespaces-ssh", ["CODESPACE=test-space"], "gh"),
        ("host-ssh", ["SSH_HOST=lab-gpu"], "ssh"),
    ],
)
def test_doctor_performs_read_only_provider_probe(
    prototype: Path,
    fake_bin: Path,
    tmp_path: Path,
    backend: str,
    arguments: list[str],
    expected_program: str,
) -> None:
    install_fake_colab(fake_bin)
    install_fake_kaggle(fake_bin)
    install_fake_ssh_tools(fake_bin)
    env = fake_environment(fake_bin, tmp_path)

    result = run_command(
        ["make", f"BACKEND={backend}", *arguments, "doctor"],
        cwd=prototype,
        env=env,
    )

    assert f"Backend {backend} is ready" in result.stdout
    provider_calls = calls(Path(env["FAKE_LOG"]), expected_program)
    assert provider_calls
    serialized = json.dumps(provider_calls)
    assert '"new"' not in serialized
    assert '"push"' not in serialized
    assert '"stop"' not in serialized
    assert '"ssh", "--config"' not in serialized


@pytest.mark.integration
def test_colab_doctor_rejects_incompatible_kernel_client_before_access_probe(
    prototype: Path, fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_colab(fake_bin)
    package_root = tmp_path / "broken-colab-package"
    (package_root / "colab_cli").mkdir(parents=True)
    (package_root / "colab_cli" / "__init__.py").write_text("", encoding="utf-8")
    (package_root / "colab_cli" / "runtime.py").write_text(
        "import jupyter_kernel_client\n"
        "class ColabRuntime:\n"
        "    def __init__(self, *_args):\n"
        "        pass\n"
        "    @property\n"
        "    def kernel_client(self):\n"
        "        return jupyter_kernel_client.KernelClient()\n",
        encoding="utf-8",
    )
    (package_root / "jupyter_kernel_client.py").write_text("", encoding="utf-8")
    env = fake_environment(fake_bin, tmp_path)
    env["PYTHONPATH"] = str(package_root)

    result = run_command(
        ["make", "BACKEND=colab-notebook", "doctor"],
        cwd=prototype,
        env=env,
        check=False,
    )

    assert result.returncode == 2
    assert "Incompatible Colab CLI execution environment" in result.stdout
    assert "does not provide the API required by colab" in result.stdout
    provider_calls = calls(Path(env["FAKE_LOG"]), "colab")
    assert provider_calls == [["colab", "version"]]


@pytest.mark.integration
@pytest.mark.parametrize(
    ("failure", "expected", "attempts", "exit_code"),
    [
        ("prompt-once", "Backend colab-notebook is ready", 2, 0),
        ("tls", "Colab is temporarily unavailable", 3, 2),
        ("prompt", "Colab authorization could not be verified", 3, 2),
        ("forbidden", "Colab denied access", 1, 2),
        ("adc-false-success", "Colab authorization could not be verified", 3, 2),
    ],
)
def test_colab_doctor_retries_read_only_and_redacts_cli_output(
    fake_bin: Path,
    tmp_path: Path,
    failure: str,
    expected: str,
    attempts: int,
    exit_code: int,
) -> None:
    install_fake_colab(fake_bin)
    project = external_project(tmp_path / "colab-doctor")
    env = launcher_environment(fake_bin, tmp_path)
    env["FAKE_COLAB_ACCESS_PROBE_FAILURE"] = failure

    result = run_command(
        [LAUNCHER, "-b", "colab", "--doctor"], cwd=project, env=env, check=False
    )

    assert result.returncode == exit_code
    assert expected in result.stdout
    assert "private-test-marker" not in result.stdout
    assert "uv tool install" not in result.stdout
    assert calls(Path(env["FAKE_LOG"])) == [
        ["colab", "version"], *([["colab", "sessions"]] * attempts)
    ]


@pytest.mark.integration
@pytest.mark.parametrize("collect", [False, True])
def test_colab_target_preflight_failure_records_not_submitted(
    fake_bin: Path, tmp_path: Path, collect: bool
) -> None:
    install_fake_colab(fake_bin)
    project = external_project(tmp_path / "preflight-failure")
    env = launcher_environment(fake_bin, tmp_path)
    env["FAKE_COLAB_ACCESS_PROBE_FAILURE"] = "tls"
    command = [LAUNCHER, "-b", "colab"]
    if collect:
        command.extend(["--collect", "dist"])
    result = run_command([*command, "build"], cwd=project, env=env, check=False)

    assert result.returncode == 2
    assert "Colab is temporarily unavailable" in result.stdout
    assert calls(Path(env["FAKE_LOG"])) == [
        ["colab", "version"], *([["colab", "sessions"]] * 3)
    ]
    latest = next((tmp_path / "state" / "projects").glob("*/runs/latest.json"))
    record = json.loads(latest.read_text(encoding="utf-8"))
    assert record["phase"] == "preflight"
    assert record["failure_code"] == "preflight_failed"
    assert record["session_created"] is False
    assert record["target_submission"] == "not_submitted"
    assert record["retry_safe"] is True
    assert record["replay_safe"] is False
    assert len(record["attempts"]) == 1
    attempt = record["attempts"][0]
    assert attempt["target_submission"] == "not_submitted"
    assert attempt["outcome"] == "not_submitted"
    assert "exit_code" not in attempt


@pytest.mark.integration
def test_colab_stop_runs_directly_when_discovery_would_fail(
    fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_colab(fake_bin)
    project = external_project(tmp_path / "colab-cleanup")
    env = launcher_environment(fake_bin, tmp_path)
    env.update({"FAKE_COLAB_ACCESS_PROBE_FAILURE": "tls", "COLAB_SESSION": "cleanup"})
    remote = Path(env["FAKE_REMOTE"])
    remote.mkdir()
    marker = remote / "session-cleanup"
    marker.touch()

    run_command([LAUNCHER, "-b", "colab", "--stop"], cwd=project, env=env)

    assert not marker.exists()
    assert calls(Path(env["FAKE_LOG"])) == [["colab", "stop", "-s", "cleanup"]]


@pytest.mark.integration
def test_colab_ssh_doctor_checks_client_and_key_without_opening_ssh(
    prototype: Path, fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_colab(fake_bin)
    install_fake_ssh_tools(fake_bin)
    env = fake_environment(fake_bin, tmp_path)
    identity = tmp_path / "id_ed25519"
    identity.write_text("test-only key path", encoding="utf-8")

    result = run_command(
        [
            "make",
            "BACKEND=colab-ssh",
            f"COLAB_IDENTITY={identity}",
            "doctor",
        ],
        cwd=prototype,
        env=env,
    )

    assert "Backend colab-ssh is ready" in result.stdout
    assert calls(Path(env["FAKE_LOG"]), "colab")
    assert calls(Path(env["FAKE_LOG"]), "ssh") == []
    assert not (prototype / ".cloud-state" / "colab-ssh").exists()


@pytest.mark.integration
def test_lightning_doctor_is_read_only_and_keeps_credentials_provider_owned(
    prototype: Path, fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_lightning(fake_bin)
    install_fake_ssh_tools(fake_bin)
    env = fake_environment(fake_bin, tmp_path)
    identity = tmp_path / "lightning_rsa"
    identity.write_text("test-only provider key path", encoding="utf-8")

    result = run_command(
        [
            "make",
            "BACKEND=lightning-studio-ssh",
            "LIGHTNING_STUDIO=test-studio",
            "LIGHTNING_TEAMSPACE=tester/general",
            f"LIGHTNING_IDENTITY={identity}",
            "doctor",
        ],
        cwd=prototype,
        env=env,
    )

    assert "Backend lightning-studio-ssh is ready" in result.stdout
    provider_calls = calls(Path(env["FAKE_LOG"]), "lightning")
    assert ["lightning", "auth", "whoami", "--json"] in provider_calls
    assert [
        "lightning",
        "studio",
        "list",
        "--teamspace",
        "tester/general",
        "--json",
    ] in provider_calls
    serialized = json.dumps(provider_calls)
    assert '"start"' not in serialized
    assert '"ssh", "generate"' not in serialized
    assert not (prototype / ".cloud-state" / "lightning-studio-ssh").exists()


@pytest.mark.integration
def test_lightning_allocation_failure_stops_before_ssh_or_sync(
    prototype: Path, fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_lightning(fake_bin)
    install_fake_ssh_tools(fake_bin)
    env = fake_environment(fake_bin, tmp_path)
    env["FAKE_LIGHTNING_START_FAIL"] = "1"
    identity = tmp_path / "lightning_rsa"
    identity.write_text("test-only provider key path", encoding="utf-8")

    result = run_command(
        [
            "make",
            "BACKEND=lightning-studio-ssh",
            "LIGHTNING_STUDIO=test-studio",
            "LIGHTNING_TEAMSPACE=tester/general",
            f"LIGHTNING_IDENTITY={identity}",
            *engine_dispatch("build"),
        ],
        cwd=prototype,
        env=env,
        check=False,
    )

    assert result.returncode != 0
    assert "unauthorized" in result.stdout
    all_calls = calls(Path(env["FAKE_LOG"]))
    assert not any(call[:3] == ["lightning", "ssh", "generate"] for call in all_calls)
    assert calls(Path(env["FAKE_LOG"]), "rsync") == []


def test_help_is_available_when_backend_dependency_is_missing(prototype: Path) -> None:
    result = run_command(
        ["make", "BACKEND=colab-notebook", "COLAB_BIN=missing-colab-for-test", "help"],
        cwd=prototype,
    )
    assert "Targets:" in result.stdout
    assert "doctor" in result.stdout


def test_operational_target_is_gated_before_missing_provider_is_executed(
    prototype: Path,
) -> None:
    result = run_command(
        [
            "make",
            "BACKEND=colab-notebook",
            "COLAB_BIN=missing-colab-for-test",
            *engine_dispatch("build"),
        ],
        cwd=prototype,
        check=False,
    )
    assert result.returncode == 2
    assert "Missing required command: missing-colab-for-test" in result.stdout
    assert "missing-colab-for-test: command not found" not in result.stdout


@pytest.mark.integration
@pytest.mark.parametrize(
    ("backend", "arguments", "failure_variable", "forbidden_fragment"),
    [
        ("colab-notebook", [], "FAKE_COLAB_AUTH_FAIL", '"new"'),
        ("kaggle-notebook", ["KAGGLE_USERNAME=tester"], "FAKE_KAGGLE_AUTH_FAIL", '"push"'),
        ("codespaces-ssh", ["CODESPACE=test-space"], "FAKE_GH_AUTH_FAIL", '"ssh", "--config"'),
        ("host-ssh", ["SSH_HOST=lab-gpu"], "FAKE_SSH_AUTH_FAIL", '"rsync"'),
    ],
)
def test_authentication_failure_blocks_provider_operation(
    prototype: Path,
    fake_bin: Path,
    tmp_path: Path,
    backend: str,
    arguments: list[str],
    failure_variable: str,
    forbidden_fragment: str,
) -> None:
    install_fake_colab(fake_bin)
    install_fake_kaggle(fake_bin)
    install_fake_ssh_tools(fake_bin)
    env = fake_environment(fake_bin, tmp_path)
    env[failure_variable] = "1"

    result = run_command(
        ["make", f"BACKEND={backend}", *arguments, *engine_dispatch("build")],
        cwd=prototype,
        env=env,
        check=False,
    )

    assert result.returncode == 2
    assert "authentication or access probe failed" in result.stdout
    assert forbidden_fragment not in json.dumps(calls(Path(env["FAKE_LOG"])))
    if backend == "colab-notebook":
        assert "Colab authentication is required" in result.stdout
        assert "Retrying" not in result.stdout
        assert calls(Path(env["FAKE_LOG"])) == [
            ["colab", "version"], ["colab", "sessions"]
        ]


def test_prerequisites_enforces_minimum_python_version(
    prototype: Path, fake_bin: Path, tmp_path: Path
) -> None:
    install_fake_colab(fake_bin)
    old_python = write_executable(
        fake_bin / "old-python",
        "#!/bin/sh\nexit 1\n",
    )
    env = fake_environment(fake_bin, tmp_path)

    result = run_command(
        [
            "make",
            "BACKEND=colab-notebook",
            f"PYTHON_BIN={old_python.name}",
            "prerequisites",
        ],
        cwd=prototype,
        env=env,
        check=False,
    )

    assert result.returncode == 2
    assert "Python 3.9 or newer is required" in result.stdout
