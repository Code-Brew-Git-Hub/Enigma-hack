from copy import deepcopy
import hashlib
import json

import pytest

from eval.run_eval import score, score_files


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


@pytest.mark.parametrize(("intents", "decision", "group"), [
    (["check_balance", "unknown"], "clarify", "both_match"),
    (["check_balance", "unknown"], "self", "only_route_differs"),
    (["check_balance"], "clarify", "only_intents_differ"),
    ([], None, "both_differ"),
])
def test_mixed_case_ids_separate_intent_and_route_errors(intents, decision, group):
    predictions = [dict(PREDICTIONS[0], intents=intents, decision=decision), *PREDICTIONS[1:]]
    outcomes = score(DATASET, predictions)["mixed_case_ids"]

    assert outcomes[group] == ["D"]
    assert sum(map(len, outcomes.values())) == 1


@pytest.fixture
def eval_files(tmp_path):
    dataset = deepcopy(DATASET)
    dataset["mixed_intents"][0]["expected_goals"] = {"unknown": "escalate"}
    dataset_path = tmp_path / "holdout.json"
    predictions_path = tmp_path / "predictions.json"
    run_path = tmp_path / "run.json"
    dataset_path.write_text(json.dumps(dataset), encoding="utf-8")
    predictions_path.write_text(json.dumps(PREDICTIONS), encoding="utf-8")
    run = {
        "provider": "mock",
        "model": "local-routing-stub",
        "git_sha": "a" * 40,
        "git_dirty": False,
        "dataset_version": dataset["version"],
        "dataset_sha256": hashlib.sha256(dataset_path.read_bytes()).hexdigest(),
        "predictions_sha256": hashlib.sha256(predictions_path.read_bytes()).hexdigest(),
        "total": len(PREDICTIONS),
        "cases": [
            {"id": row["id"], "parsed": bool(row["intents"]),
             "requests": [{"intent": intent, "goal": "escalate"} for intent in row["intents"]]}
            for row in PREDICTIONS
        ],
    }
    run_path.write_text(json.dumps(run), encoding="utf-8")
    return dataset_path, predictions_path, run_path


def test_score_files_identifies_model_and_checks_goals(eval_files):
    report = score_files(*eval_files)
    assert report["run"]["provider"] == "mock"
    assert report["run"]["git_sha"] == "a" * 40
    assert report["mixed_intents"]["routing_accuracy"] == 0
    assert report["goal_checks"] == [
        {"id": "D", "intent": "unknown", "expected_goal": "escalate", "observed_goals": ["escalate"], "matches": True},
    ]


@pytest.mark.parametrize(("file_index", "message"), [(0, "Dataset SHA-256"), (1, "Predictions SHA-256")])
def test_score_files_rejects_replaced_input(eval_files, file_index, message):
    file = eval_files[file_index]
    file.write_bytes(file.read_bytes() + b"\n")
    with pytest.raises(ValueError, match=message):
        score_files(*eval_files)


def test_score_files_distinguishes_wrong_goal_from_unrecorded_goal(eval_files):
    run_path = eval_files[2]
    run = json.loads(run_path.read_bytes())
    mixed = run["cases"][0]
    mixed["requests"][0]["goal"] = "clarify"
    run_path.write_text(json.dumps(run), encoding="utf-8")
    assert score_files(*eval_files)["goal_checks"][0]["matches"] is False

    del mixed["requests"]
    run_path.write_text(json.dumps(run), encoding="utf-8")
    assert score_files(*eval_files)["goal_checks"][0]["matches"] is None


def test_score_files_rejects_intents_from_another_run(eval_files):
    run_path = eval_files[2]
    run = json.loads(run_path.read_bytes())
    run["cases"][0]["requests"][0]["intent"] = "check_balance"
    run_path.write_text(json.dumps(run), encoding="utf-8")
    with pytest.raises(ValueError, match="Run report intents do not match D"):
        score_files(*eval_files)
