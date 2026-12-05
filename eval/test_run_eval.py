import pytest

from eval.run_eval import score


DATASET = {
    "version": "test",
    "status": "synthetic_test",
    "single_intent": [
        {
            "expected_intent": "check_balance",
            "cases": [
                {"id": "A", "expected_route": "self"},
                {"id": "B", "expected_route": "self"},
            ],
        },
        {"expected_intent": "unknown", "cases": [{"id": "C", "expected_route": "clarify"}]},
    ],
    "mixed_intents": [
        {"id": "D", "expected_intents": ["check_balance", "unknown"], "expected_route": "clarify"},
    ],
}
PREDICTIONS = [
    {"id": "D", "intents": ["unknown", "check_balance"], "decision": "handoff"},
    {"id": "B", "intents": ["unknown"], "decision": "self"},
    {"id": "A", "intents": ["check_balance"], "decision": "clarify"},
    {"id": "C", "intents": [], "decision": "clarify"},
]


def test_macro_f1_routes_and_mixed_metrics_are_independent():
    report = score(DATASET, PREDICTIONS)

    singles = report["single_intent"]
    assert singles["count"] == 3
    assert singles["macro_f1"] == pytest.approx(1 / 3)
    assert singles["routing_accuracy"] == pytest.approx(2 / 3)
    assert singles["unclassified_count"] == 1
    assert singles["by_intent"]["unknown"]["false_positives"] == 1
    assert singles["by_intent"]["unknown"]["false_negatives"] == 1
    assert report["mixed_intents"] == {"count": 1, "exact_intent_set_accuracy": 1, "routing_accuracy": 0}
    assert [error["id"] for error in report["errors"]] == ["A", "B", "C", "D"]
    assert report["dataset_status"] == "synthetic_test"


def test_explicit_unknown_is_a_label_and_missing_route_is_a_miss():
    predictions = [dict(row) for row in PREDICTIONS]
    predictions[3].update(intents=["unknown"], decision=None)

    singles = score(DATASET, predictions)["single_intent"]

    assert singles["unclassified_count"] == 0
    assert singles["by_intent"]["unknown"]["true_positives"] == 1
    assert singles["routing_accuracy"] == pytest.approx(1 / 3)


def test_multiple_labels_on_single_case_are_not_credited_as_its_first_label():
    predictions = [dict(row) for row in PREDICTIONS]
    predictions[2]["intents"] = ["check_balance", "unknown"]

    singles = score(DATASET, predictions)["single_intent"]

    assert singles["by_intent"]["check_balance"]["true_positives"] == 0
    assert singles["unclassified_count"] == 2


@pytest.mark.parametrize(
    ("rows", "message"),
    [
        (PREDICTIONS[:-1], "Missing predictions: C"),
        (PREDICTIONS + [PREDICTIONS[0]], "Duplicate prediction ID: D"),
        (PREDICTIONS + [{"id": "X", "intents": [], "decision": None}], "Unknown prediction ID"),
        ([dict(PREDICTIONS[0], decision="matched"), *PREDICTIONS[1:]], "Invalid prediction decision"),
    ],
)
def test_invalid_predictions_fail_before_scoring(rows, message):
    with pytest.raises(ValueError, match=message):
        score(DATASET, rows)


def test_no_mixed_rows_has_no_mixed_score():
    dataset = {"single_intent": DATASET["single_intent"]}

    report = score(dataset, PREDICTIONS[1:])

    assert report["mixed_intents"] == {"count": 0, "exact_intent_set_accuracy": None, "routing_accuracy": None}
