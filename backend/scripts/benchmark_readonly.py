"""Measure local HTTP streaming in simulator or read-only stand mode."""

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import socket
import statistics
import subprocess
import sys
import tempfile
from time import perf_counter, sleep

import httpx

from verify_stand_readonly import ROOT, settings


def summary(values):
    ordered = sorted(values)
    return {"n": len(values), "median_ms": round(statistics.median(values), 3),
            "p95_nearest_rank_ms": round(ordered[math.ceil(.95 * len(values)) - 1], 3),
            "min_ms": round(ordered[0], 3), "max_ms": round(ordered[-1], 3)}


def stand_access():
    config = settings()
    started = perf_counter()
    with httpx.Client(base_url="https://hackathon.motivtelecom.ru", timeout=20, follow_redirects=False) as auth:
        response = auth.post("/oauth/token", auth=(config["MOTIV_CLIENT_ID"], config["MOTIV_CLIENT_SECRET"]),
                             data={"grant_type": "password", "username": "9000000003", "password": "motiv2026"})
    if response.status_code != 200:
        raise RuntimeError("Authentication failed")
    return response.json()["access_token"], round((perf_counter() - started) * 1000, 3)


def benchmark(samples, mode="stand"):
    if mode == "stand":
        token, oauth_ms = stand_access()
        transport = "Real loopback HTTP to temporary Uvicorn; live stand GET /profile"
        external_calls = ["POST /oauth/token", "GET /profile"]
    else:
        token, oauth_ms = "demo-diag-status-3", None
        transport = "Real loopback HTTP to temporary Uvicorn; synthetic billing snapshot"
        external_calls = []
    env = dict(os.environ, BILLING_MODE=mode, MODEL_PROVIDER="mock", PYTHONDONTWRITEBYTECODE="1",
               MODEL_BASE_URL="", MODEL_NAME="", MODEL_API_KEY="")
    git_env = {key: value for key, value in env.items() if not key.startswith("GIT_CONFIG_")}
    revision = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], env=git_env, text=True).strip()
    dirty = bool(subprocess.check_output(["git", "-C", str(ROOT), "status", "--porcelain"], env=git_env, text=True).strip())
    fingerprint = hashlib.sha256()
    for path in sorted((ROOT / "backend/app").rglob("*.py")):
        fingerprint.update(path.relative_to(ROOT).as_posix().encode())
        fingerprint.update(path.read_bytes())
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    rows = []
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as log:
        process = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--app-dir", "backend",
                                    "--host", "127.0.0.1", "--port", str(port)],
                                   cwd=ROOT, env=env, stdout=log, stderr=log)
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=20) as client:
                for _ in range(80):
                    if process.poll() is not None:
                        raise RuntimeError("Server startup failed")
                    try:
                        if client.get("/openapi.json").status_code == 200:
                            break
                    except httpx.HTTPError:
                        pass
                    sleep(.1)
                else:
                    raise RuntimeError("Server startup timeout")
                for index in range(samples):
                    start = perf_counter()
                    first = None
                    progress = None
                    result = None
                    with client.stream("POST", "/api/chat", json={"text": "Не работает интернет"},
                                       headers={"Authorization": "Bearer " + token}) as answer:
                        if answer.status_code != 200:
                            raise RuntimeError("Chat failed")
                        headers_ms = (perf_counter() - start) * 1000
                        for line in answer.iter_lines():
                            if not line:
                                continue
                            first = first if first is not None else (perf_counter() - start) * 1000
                            event = json.loads(line)
                            if event["type"] == "progress" and progress is None:
                                progress = (perf_counter() - start) * 1000
                            if event["type"] == "result":
                                result = event
                    total = (perf_counter() - start) * 1000
                    if result is None or result["diagnosis"]["reason"] != 3:
                        raise RuntimeError("Unexpected result")
                    rows.append({"sample": index + 1, "headers_ms": round(headers_ms, 3),
                                 "first_event_ms": round(first, 3),
                                 "first_progress_ms": round(progress, 3) if progress is not None else None,
                                 "complete_ms": round(total, 3),
                                 "turn_id": result["turn_id"]})
                    print(f"sample {index + 1}/{samples}: {total:.1f} ms", file=sys.stderr, flush=True)
        finally:
            process.terminate()
            process.wait(timeout=10)
        log.seek(0)
        for line in log:
            match = re.search(r"event=(profile_resolved|routing_finished|rules_finished) turn_id=([\w-]+) duration_ms=([\d.]+)", line)
            if match:
                for row in rows:
                    if row["turn_id"] == match[2]:
                        row[match[1] + "_ms"] = float(match[3])
    stages = {}
    for name in ("headers_ms", "first_event_ms", "first_progress_ms", "complete_ms",
                 "profile_resolved_ms", "routing_finished_ms", "rules_finished_ms"):
        values = [row[name] for row in rows if row.get(name) is not None]
        if values:
            stages[name] = summary(values)
    return {"revision": revision, "dirty": dirty, "backend_source_sha256": fingerprint.hexdigest(),
            "mode": mode, "routing": "mock", "oauth_once_ms": oauth_ms, "transport": transport,
            "sample_policy": "Sequential requests on one HTTP client after readiness; small descriptive sample",
            "allowed_external_calls": external_calls, "stages": stages, "samples": rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("stand", "simulator"), default="stand")
    parser.add_argument("--samples", type=int, default=10)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not 1 <= args.samples <= 30:
        parser.error("samples must be between 1 and 30")
    try:
        report = benchmark(args.samples, args.mode)
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report["stages"], indent=2))
    except Exception as error:
        print("Benchmark failed: " + type(error).__name__, file=sys.stderr)
        raise SystemExit(1)
