"""python3 image/test_cluster.py"""
import copy
import os
import pathlib
import shutil
import subprocess
import tempfile

from cluster import DAY, backup_is_fresh, due, problems

OK = {"members": [
    {"name": "node1", "role": "leader", "state": "running"},
    {"name": "node2", "role": "sync_standby", "state": "streaming", "lag": 0},
    {"name": "node3", "role": "replica", "state": "streaming", "lag": 0},
]}


def broken(index, **change):
    cluster = copy.deepcopy(OK)
    cluster["members"][index].update(change)
    return problems(cluster)


def backup(kind, age_days, error=False):
    return {"type": kind, "timestamp": {"stop": NOW - age_days * DAY}, "error": error}


NOW = 100 * DAY
assert problems(OK) == []
assert problems({"members": OK["members"][:2]})
assert problems({**OK, "pause": True})
assert broken(0, role="replica")
assert broken(1, role="replica")
assert broken(2, state="stopped")
assert broken(2, lag="unknown")
assert broken(2, lag=10**9)

assert due([], NOW) == "full"
assert due([{"status": {"code": 1}}], NOW) == "full"
assert due([{"backup": [backup("full", 0.5)]}], NOW) is None
assert due([{"backup": [backup("full", 2)]}], NOW) == "diff"
assert due([{"backup": [backup("full", 2), backup("diff", 0.5)]}], NOW) is None
assert due([{"backup": [backup("full", 8), backup("diff", 0.5)]}], NOW) == "full"

assert not backup_is_fresh([], NOW)
assert backup_is_fresh([{"backup": [backup("full", 1)]}], NOW)
assert not backup_is_fresh([{"backup": [backup("full", 2)]}], NOW)
assert not backup_is_fresh([{"backup": [backup("full", 1, error=True)]}], NOW)


def check_init_secrets():
    source = pathlib.Path(__file__).resolve().parent.parent
    with tempfile.TemporaryDirectory() as temp:
        root = pathlib.Path(temp)
        (root / "scripts").mkdir()
        (root / "bin").mkdir()
        shutil.copy(source / "scripts/init-secrets.sh", root / "scripts")
        env_file = root / ".env"
        shutil.copyfile(source / ".env.example", env_file)
        env_file.chmod(0o644)
        # Only the chown to uid 999 goes through docker.
        fake_docker = root / "bin/docker"
        fake_docker.write_text("#!/bin/sh\n")
        fake_docker.chmod(0o755)

        def init():
            path = f"{root / 'bin'}:{os.environ['PATH']}"
            return subprocess.run([root / "scripts/init-secrets.sh"], env={**os.environ, "PATH": path},
                                  capture_output=True, timeout=30).returncode

        certs = root / "certs"
        assert init() == 0
        assert env_file.stat().st_mode & 0o777 == 0o600, ".env is readable by others"

        ca = (certs / "ca.crt").read_bytes()
        shutil.rmtree(certs / "node3")
        settings = env_file.read_text()
        env_file.write_text(settings.replace("CERT_EXTRA_SAN=", "CERT_EXTRA_SAN=missing-DNS-prefix"))
        assert init() != 0
        env_file.write_text(settings)
        assert init() == 0
        assert (certs / "node3/node.crt").exists(), "failed certificate was not issued again"

        key = (certs / "ca.key").read_bytes()
        (certs / "ca.crt").unlink()
        assert init() != 0, "ca.key without ca.crt must stop the script"
        assert (certs / "ca.key").read_bytes() == key, "existing ca.key overwritten"
        (certs / "ca.crt").write_bytes(ca)

        (certs / "ca.key").unlink()
        assert init() == 0
        assert (certs / "ca.crt").read_bytes() == ca, "CA replaced after ca.key was moved away"

        shutil.rmtree(certs / "node3")
        assert init() != 0, "a node certificate cannot be issued without ca.key"
        assert not (certs / "node3").exists(), "empty certificate directory left behind"


def enabled_services(**env):
    source = pathlib.Path(__file__).resolve().parent.parent
    inherited = {k: v for k, v in os.environ.items() if not k.startswith("COMPOSE_")}
    # Compose stops on the empty secrets of .env.example, and with --no-interpolate it ignores the profiles.
    secrets = dict.fromkeys(("POSTGRES_PASSWORD", "REPLICATION_PASSWORD", "REWIND_PASSWORD",
                             "PATRONI_API_PASSWORD", "BACKUP_CIPHER_PASS"), "unused")
    command = ["docker", "compose", "--env-file", ".env.example", "config", "--services"]
    return set(subprocess.run(command, cwd=source, env={**inherited, **secrets, **env}, check=True,
                              capture_output=True, text=True, timeout=30).stdout.split())


def check_profiles():
    always = {"etcd", "db", "backup"}
    assert enabled_services() == always | {"haproxy"}, "HAProxy must be on with .env.example"
    off = enabled_services(COMPOSE_PROFILES="")
    assert off == always, f"without the haproxy profile: {sorted(off)}"


check_init_secrets()
check_profiles()
print("ok")
