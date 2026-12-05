"""Score recorded dialogue predictions against a reference JSON file without network calls."""

import argparse
from collections import Counter
from dataclasses import dataclass
import json
from pathlib import Path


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
        "errors": errors,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True, help="Reference JSON with single_intent and mixed_intents")
    parser.add_argument(
        "--predictions", type=Path, required=True,
        help='JSON array of {"id":"BAL-01","intents":["check_balance"],"decision":"self"}',
    )
    parser.add_argument("--output", type=Path, help="Optional path for the JSON report")
    args = parser.parse_args()
    try:
        report = score(
            json.loads(args.dataset.read_text(encoding="utf-8-sig")),
            json.loads(args.predictions.read_text(encoding="utf-8-sig")),
        )
        output = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        if args.output:
            args.output.write_text(output, encoding="utf-8")
        else:
            print(output, end="")
    except (OSError, KeyError, TypeError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
