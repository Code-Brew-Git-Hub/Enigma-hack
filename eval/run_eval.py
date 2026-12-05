"""Score recorded dialogue predictions against a reference JSON file without network calls."""

import argparse
from collections import Counter
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re


ROUTES = {"self", "clarify", "handoff"}


@dataclass(frozen=True)
class Reference:
    intents: tuple[str, ...]
    route: str


@dataclass(frozen=True)
class Prediction:
    intents: tuple[str, ...]
    route: str | None


def _read_references(dataset: dict) -> tuple[dict[str, Reference], dict[str, Reference]]:
    singles: dict[str, Reference] = {}
    mixed: dict[str, Reference] = {}

    def add(target: dict[str, Reference], row: dict, intents: tuple[str, ...]) -> None:
        case_id = row["id"]
        route = row["expected_route"]
        if not isinstance(case_id, str) or not case_id.strip() or case_id in singles or case_id in mixed:
            raise ValueError(f"Invalid or duplicate reference ID: {case_id!r}")
        if not isinstance(route, str) or route not in ROUTES:
            raise ValueError(f"Invalid reference route for {case_id}")
        if not all(isinstance(intent, str) and intent.strip() for intent in intents):
            raise ValueError(f"Invalid reference intent for {case_id}")
        if len(set(intents)) != len(intents):
            raise ValueError(f"Duplicate reference intent for {case_id}")
        target[case_id] = Reference(intents, route)

    for group in dataset["single_intent"]:
        for row in group["cases"]:
            add(singles, row, (group["expected_intent"],))
    for row in dataset.get("mixed_intents", []):
        intents = row["expected_intents"]
        if not isinstance(intents, list) or len(intents) < 2:
            raise ValueError(f"Mixed reference requires two or more intents: {row['id']}")
        add(mixed, row, tuple(intents))

    if not singles:
        raise ValueError("The reference file must include at least one single-intent case")
    return singles, mixed


def _read_predictions(rows: list[dict], expected_ids: set[str]) -> dict[str, Prediction]:
    if not isinstance(rows, list):
        raise ValueError("Predictions must be a JSON array")
    predictions: dict[str, Prediction] = {}
    for row in rows:
        case_id, intents, route = row["id"], row["intents"], row["decision"]
        if not isinstance(case_id, str) or case_id not in expected_ids:
            raise ValueError(f"Unknown prediction ID: {case_id!r}")
        if case_id in predictions:
            raise ValueError(f"Duplicate prediction ID: {case_id}")
        if not isinstance(intents, list) or not all(isinstance(intent, str) and intent.strip() for intent in intents):
            raise ValueError(f"Prediction intents must be a list of labels for {case_id}")
        if route is not None and (not isinstance(route, str) or route not in ROUTES):
            raise ValueError(f"Invalid prediction decision for {case_id}")
        predictions[case_id] = Prediction(tuple(intents), route)

    missing = expected_ids - predictions.keys()
    if missing:
        raise ValueError(f"Missing predictions: {', '.join(sorted(missing))}")
    return predictions


def score(dataset: dict, prediction_rows: list[dict]) -> dict:
    singles, mixed = _read_references(dataset)
    predictions = _read_predictions(prediction_rows, set(singles) | set(mixed))
    support = Counter(ref.intents[0] for ref in singles.values())
    predicted = Counter()
    true_positives = Counter()
    errors = []
    single_route_matches = 0
    mixed_route_matches = 0
    mixed_intent_matches = 0
    mixed_outcomes = {
        (True, True): "both_match",
        (True, False): "only_route_differs",
        (False, True): "only_intents_differ",
        (False, False): "both_differ",
    }
    mixed_case_ids: dict[str, list[str]] = {outcome: [] for outcome in mixed_outcomes.values()}
    unclassified = 0

    for case_id, expected in (singles | mixed).items():
        actual = predictions[case_id]
        route_matches = actual.route == expected.route
        if case_id in singles:
            intent_matches = actual.intents == expected.intents
            single_route_matches += route_matches
            if len(actual.intents) == 1:
                predicted[actual.intents[0]] += 1
            else:
                unclassified += 1
            if intent_matches:
                true_positives[expected.intents[0]] += 1
        else:
            intent_matches = set(actual.intents) == set(expected.intents)
            mixed_intent_matches += intent_matches
            mixed_route_matches += route_matches
            mixed_case_ids[mixed_outcomes[intent_matches, route_matches]].append(case_id)

        if not intent_matches or not route_matches:
            errors.append({
                "id": case_id,
                "expected_intents": list(expected.intents),
                "actual_intents": list(actual.intents),
                "expected_route": expected.route,
                "actual_route": actual.route,
            })

    by_intent = {}
    for intent, total in support.items():
        correct = true_positives[intent]
        by_intent[intent] = {
            "support": total,
            "true_positives": correct,
            "false_positives": predicted[intent] - correct,
            "false_negatives": total - correct,
            "f1": 2 * correct / (total + predicted[intent]),
        }

    return {
        "dataset_version": dataset.get("version"),
        "dataset_status": dataset.get("status"),
        "single_intent": {
            "count": len(singles),
            "macro_f1": sum(row["f1"] for row in by_intent.values()) / len(by_intent),
            "routing_accuracy": single_route_matches / len(singles),
            "unclassified_count": unclassified,
            "by_intent": by_intent,
        },
        "mixed_intents": {
            "count": len(mixed),
            "exact_intent_set_accuracy": mixed_intent_matches / len(mixed) if mixed else None,
            "routing_accuracy": mixed_route_matches / len(mixed) if mixed else None,
        },
        "mixed_case_ids": mixed_case_ids,
        "errors": errors,
    }


def _verify_run(run: dict, dataset_bytes: bytes, prediction_bytes: bytes, predictions: list[dict]) -> dict:
    if hashlib.sha256(dataset_bytes).hexdigest() != run["dataset_sha256"]:
        raise ValueError("Dataset SHA-256 does not match the run report")
    if hashlib.sha256(prediction_bytes).hexdigest() != run["predictions_sha256"]:
        raise ValueError("Predictions SHA-256 does not match the run report")
    if run["provider"] not in ("mock", "gigachat") or not isinstance(run["model"], str) or not run["model"].strip():
        raise ValueError("Run report requires a supported provider and model name")
    if not re.fullmatch(r"[a-f0-9]{40}", run["git_sha"]) or type(run["git_dirty"]) is not bool:
        raise ValueError("Run report requires a Git commit SHA and working tree status")

    cases = {case["id"]: case for case in run["cases"]}
    if run["total"] != len(predictions) or len(run["cases"]) != len(predictions):
        raise ValueError("Run report case count does not match predictions")
    if cases.keys() != {row["id"] for row in predictions}:
        raise ValueError("Run report IDs do not match prediction IDs")
    for prediction in predictions:
        case = cases[prediction["id"]]
        if case["parsed"] is not bool(prediction["intents"]):
            raise ValueError(f"Run report parsed flag does not match {prediction['id']}")
        if "requests" in case and [request["intent"] for request in case["requests"]] != prediction["intents"]:
            raise ValueError(f"Run report intents do not match {prediction['id']}")
    return cases


def _check_goals(dataset: dict, cases: dict) -> list[dict]:
    checks = []
    for row in dataset.get("mixed_intents", []):
        case = cases[row["id"]]
        for intent, expected in row.get("expected_goals", {}).items():
            observed = [request["goal"] for request in case.get("requests", []) if request["intent"] == intent]
            checks.append({
                "id": row["id"],
                "intent": intent,
                "expected_goal": expected,
                "observed_goals": observed,
                "matches": observed == [expected] if "requests" in case else None,
            })
    return checks


def score_files(dataset_path: Path, predictions_path: Path, run_path: Path | None = None) -> dict:
    dataset_bytes = dataset_path.read_bytes()
    prediction_bytes = predictions_path.read_bytes()
    dataset = json.loads(dataset_bytes)
    predictions = json.loads(prediction_bytes)
    report = score(dataset, predictions)
    if run_path is not None:
        run = json.loads(run_path.read_bytes())
        cases = _verify_run(run, dataset_bytes, prediction_bytes, predictions)
        if run["dataset_version"] != report["dataset_version"]:
            raise ValueError("Dataset version does not match the run report")
        report["run"] = {key: run[key] for key in (
            "provider", "model", "git_sha", "git_dirty", "dataset_sha256", "predictions_sha256",
        )}
        report["goal_checks"] = _check_goals(dataset, cases)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True, help="Reference JSON with single_intent and mixed_intents")
    parser.add_argument(
        "--predictions", type=Path, required=True,
        help='JSON array of {"id":"BAL-01","intents":["check_balance"],"decision":"self"}',
    )
    parser.add_argument("--run", type=Path, help="Verify the collector's run.json and include model and goal checks")
    parser.add_argument("--output", type=Path, help="Optional path for the JSON report")
    args = parser.parse_args()
    try:
        report = score_files(args.dataset, args.predictions, args.run)
        output = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        if args.output:
            args.output.write_text(output, encoding="utf-8")
        else:
            print(output, end="")
    except (OSError, KeyError, TypeError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
