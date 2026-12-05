"""Collect dialogue predictions by ID from a synthetic evaluation dataset."""

import argparse
import asyncio
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from app.dialogue.intents import MODEL_INSTRUCTIONS
from app.dialogue.routing import route_text
from app.gigachat_client import setting
from app.model_client import model_connection


def read_cases(dataset):
    rows = [row for group in dataset["single_intent"] for row in group["cases"]]
    rows.extend(dataset.get("mixed_intents", []))
    cases = {}
    for row in rows:
        case_id, text = row["id"], row["text"]
        if not isinstance(case_id, str) or not case_id.strip() or case_id in cases:
            raise ValueError("The dataset contains a blank or duplicate ID")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("The dataset contains a blank or invalid utterance")
        cases[case_id] = text
    if not cases:
        raise ValueError("The dataset contains no utterances")
    return cases


async def collect(cases):
    model = model_connection()
    predictions = []
    outcomes = []
    metrics = model.metrics if model.metrics is not None else {}
    async with model.client as client:
        for case_id, text in cases.items():
            before = metrics.get("chat_calls", 0)
            route = await route_text(text, client=client, model=model.name)
            intents = [request.intent for request in route.requests]
            contacted = metrics.get("chat_calls", 0) > before
            predictions.append({"id": case_id, "intents": intents, "decision": route.decision if intents else None})
            outcomes.append({
                "id": case_id,
                "parsed": bool(intents),
                "requests": [{"intent": request.intent, "goal": request.goal} for request in route.requests],
                "http_status": metrics.get("http_status") if contacted else None,
                "returned_model": metrics.get("returned_model") if contacted else None,
                "usage": metrics.get("usage", {}) if contacted else {},
            })
    return predictions, {
        "provider": model.source,
        "model": model.name,
        "structured": getattr(model.client, "structured", None),
        "parsed_count": sum(row["parsed"] for row in outcomes),
        "chat_calls": metrics.get("chat_calls", 0),
        "total_tokens": sum(row["usage"].get("total_tokens", 0) for row in outcomes),
        "cases": outcomes,
    }


def git_output(*args):
    return subprocess.check_output(["git", "-C", str(ROOT), *args], text=True).strip()


def json_bytes(data):
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=("mock", "gigachat"), required=True)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="Prediction JSON consumed by eval/run_eval.py")
    parser.add_argument("--report", type=Path, required=True, help="Run provenance and model diagnostics as JSON")
    args = parser.parse_args()
    if len({path.resolve() for path in (args.dataset, args.output, args.report)}) != 3:
        parser.error("Dataset, output and report must be different files")
    if args.provider == "gigachat" and not setting("GIGACHAT_CREDENTIALS"):
        parser.exit(1, "GigaChat is not configured. Set GIGACHAT_CREDENTIALS locally before running.\n")

    try:
        raw_dataset = args.dataset.read_bytes()
        dataset = json.loads(raw_dataset.decode("utf-8-sig"))
        cases = read_cases(dataset)
        git_sha = git_output("rev-parse", "HEAD")
        git_dirty = bool(git_output("status", "--porcelain"))
        os.environ["MODEL_PROVIDER"] = args.provider
        predictions, report = asyncio.run(collect(cases))
        raw_predictions = json_bytes(predictions)
        report.update(
            checked_at=datetime.now(timezone.utc).isoformat(),
            git_sha=git_sha,
            git_dirty=git_dirty,
            dataset_version=dataset.get("version"),
            dataset_sha256=hashlib.sha256(raw_dataset).hexdigest(),
            predictions_sha256=hashlib.sha256(raw_predictions).hexdigest(),
            prompt_sha256=hashlib.sha256(MODEL_INSTRUCTIONS.encode("utf-8")).hexdigest(),
            total=len(cases),
        )
        args.output.write_bytes(raw_predictions)
        args.report.write_bytes(json_bytes(report))
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError) as error:
        # A provider or input exception can contain details that should stay local.
        parser.exit(1, f"Prediction collection failed: {type(error).__name__}\n")

    print(f"{report['provider']} / {report['model']}: {report['parsed_count']}/{report['total']} parsed")
    if not report["parsed_count"]:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
