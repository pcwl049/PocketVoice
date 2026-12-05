"""Run a configured local Windows experiment with frozen input identities."""
import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from datetime import datetime, timezone

RETRYABLE = {"failed", "cancelled", "timed_out", "launch_failed"}


def local(path):
    path = Path(path).resolve()
    if os.name == "nt" and (len(path.drive) != 2 or
            ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(path.anchor)) not in (2, 3, 6)):
        raise ValueError(f"expected a local drive path: {path}")
    return path


def frozen(base, spec):
    path = local(base / spec["path"])
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if digest != spec["sha256"]:
        raise ValueError(f"SHA-256 mismatch: {path}")
    return {"path": str(path), "sha256": digest}


def prepare(task, config):
    config = local(config)
    raw = config.read_bytes()
    data = json.loads(raw)
    if data["schema"] != 1 or not task or data["task"] != task:
        raise ValueError("config schema/task mismatch")
    exe = frozen(config.parent, data["executable"])
    cwd = local(config.parent / data["cwd"])
    if Path(exe["path"]).suffix.lower() != ".exe" or not cwd.is_dir():
        raise ValueError("expected an explicit .exe and an existing cwd")
    assets = {name: frozen(config.parent, spec) for name, spec in data["assets"].items()}
    if not isinstance(data["argv"], list):
        raise ValueError("argv must be an array")
    argv = [assets[arg["asset"]]["path"] if isinstance(arg, dict) else arg for arg in data["argv"]]
    timeout = data["timeout_seconds"]
    if any(not isinstance(arg, str) or chr(0) in arg for arg in argv) or type(timeout) is not int or timeout <= 0:
        raise ValueError("expected string argv and a positive integer timeout_seconds")
    return dict(task=task, config=str(config), config_sha256=hashlib.sha256(raw).hexdigest(),
                executable=exe, cwd=str(cwd), assets=assets, argv=argv, timeout_seconds=timeout)


def receipt(path, data):
    temporary = path.with_suffix(".tmp")
    with temporary.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def launch(identity, attempt):
    exe = identity["executable"]["path"]
    env = {k: v for k, v in os.environ.items() if k.upper() in {"SYSTEMROOT", "WINDIR"}}
    with (attempt / "stdout.log").open("xb") as out, (attempt / "stderr.log").open("xb") as err:
        try:
            proc = subprocess.Popen([exe, *identity["argv"]], executable=exe, cwd=identity["cwd"],
                                    env=dict(env, TEMP=str(attempt), TMP=str(attempt)), shell=False,
                                    stdin=subprocess.DEVNULL, stdout=out, stderr=err, close_fds=True)
        except KeyboardInterrupt:
            return dict(state="unconfirmed_stop")
        except OSError as exc:
            return dict(state="launch_failed", error=str(exc))
        try:
            code = proc.wait(timeout=identity["timeout_seconds"])
            return dict(state="succeeded" if code == 0 else "failed", returncode=code)
        except (KeyboardInterrupt, subprocess.TimeoutExpired) as exc:
            state = "cancelled" if isinstance(exc, KeyboardInterrupt) else "timed_out"
            try:
                proc.kill()
                return dict(state=state, returncode=proc.wait(timeout=5))
            except (OSError, KeyboardInterrupt, subprocess.TimeoutExpired):
                return dict(state="unconfirmed_stop", reason=state, pid=proc.pid)


def execute(task, config, out, *, dry_run=False, resume=False):
    if dry_run and resume:
        raise ValueError("choose dry-run or resume")
    identity, out = prepare(task, config), local(out)
    if dry_run:
        return dict(state="dry_run", out=str(out), identity=identity)
    if os.name != "nt":
        raise ValueError("live execution requires Windows")
    identity_sha = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    number = 1
    if resume:
        if json.loads((out / "identity.json").read_bytes()) != identity:
            raise ValueError("resume identity differs; use a new output directory")
        attempts = sorted(out.glob("attempt-*"), key=lambda p: int(p.name[8:]))
        for number, attempt in enumerate(attempts, 1):
            path = attempt / "result.json"
            if attempt.name != f"attempt-{number}" or not path.is_file():
                raise ValueError("unresolved attempt; not launching")
            result = json.loads(path.read_bytes())
            if result.get("attempt") != number or result.get("identity_sha256") != identity_sha:
                raise ValueError("unverified receipt; not launching")
            if result.get("state") == "succeeded" and attempt == attempts[-1] and result.get("returncode") == 0:
                return result
            if result.get("state") not in RETRYABLE or (result["state"] != "launch_failed"
                    and (type(result.get("returncode")) is not int or
                         result["state"] == "failed" and result["returncode"] == 0)):
                raise ValueError("unresolved attempt; not launching")
        number = len(attempts) + 1
    else:
        out.mkdir()
        receipt(out / "identity.json", identity)
    attempt = out / f"attempt-{number}"
    attempt.mkdir()  # Exclusive claim; a concurrent caller must not advance past it.
    started = datetime.now(timezone.utc).isoformat()
    result = dict(launch(identity, attempt), attempt=number, identity_sha256=identity_sha,
                  started_utc=started, ended_utc=datetime.now(timezone.utc).isoformat())
    receipt(attempt / "result.json", result)
    return result


def add_arguments(parser):
    parser.add_argument("--task", required=True)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--resume", action="store_true")


def run_from_args(args):
    try:
        result = execute(args.task, args.config, args.out, dry_run=args.dry_run, resume=args.resume)
    except (ValueError, OSError, TypeError, KeyError, AttributeError, OverflowError) as exc:
        print(f"pv_next run: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=True, sort_keys=True))
    return {"dry_run": 0, "succeeded": 0, "cancelled": 130, "timed_out": 124}.get(result["state"], 1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    add_arguments(parser)
    sys.exit(run_from_args(parser.parse_args()))
