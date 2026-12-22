import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from semantic_judgments.client import evaluate_state
from typesafe_sdk import Choice, Noul, NoulCriteria, Score


DATASET_PATH = Path(__file__).resolve().parents[2] / "evaluation_sets" / "v1.json"


class Command(BaseCommand):
    help = "Evaluate synthetic bilingual Jev fixtures; calls the provider only with --live."

    def add_arguments(self, parser):
        parser.add_argument("--live", action="store_true", help="Send fixture state to TypeSafe.")
        parser.add_argument("--output", help="Write complete inputs and typed outputs to a JSON report path.")

    def handle(self, *args, **options):
        fixtures = json.loads(DATASET_PATH.read_text())
        if options["live"] and not settings.TYPESAFE_API_KEY:
            raise CommandError("TYPESAFE_API_KEY is not configured; no provider request was made.")
        report = {
            "dataset_version": fixtures["version"],
            "model_requested": settings.TYPESAFE_MODEL,
            "labeling_note": fixtures["labeling_note"],
            "live": bool(options["live"]),
            "results": [],
        }
        for dataset_name, dataset in fixtures["datasets"].items():
            for sample in dataset["samples"]:
                result = {"dataset": dataset_name, **sample, "model": None, "answer": None}
                if options["live"]:
                    question = self._question(dataset_name, dataset)
                    try:
                        response = evaluate_state(sample["state"], {"judgment": question})
                        result["model"] = response.model
                        result["usage"] = response.usage.model_dump() if response.usage else None
                        answer = response.answers["judgment"]
                        if answer.type == "noul":
                            result["answer"] = {"type": "noul", "probability": answer.noul}
                        elif answer.type == "choice":
                            result["answer"] = {
                                "type": "choice", "choice": answer.choice,
                                "confidence": answer.confidence,
                                "probabilities": dict(answer.probabilities),
                            }
                        else:
                            result["answer"] = {
                                "type": "score", "score": answer.score,
                                "confidence": answer.confidence,
                                "probabilities": dict(answer.probabilities),
                            }
                    except Exception as exc:
                        status = getattr(exc, "status_code", None)
                        result["error_code"] = "rate_limited" if status == 429 else "provider_timeout" if "timeout" in type(exc).__name__.lower() else "provider_error"
                        result["exception_type"] = type(exc).__name__
                report["results"].append(result)
        report["metrics"] = self._metrics(report["results"], fixtures["datasets"], live=options["live"])
        encoded = json.dumps(report, ensure_ascii=False, indent=2, default=str)
        if options["output"]:
            Path(options["output"]).write_text(encoded + "\n")
        self.stdout.write(encoded)

    @staticmethod
    def _question(dataset_name, dataset):
        if dataset["type"] == "noul":
            return Noul(
                instructions="Does the task meaningfully support the key result? Judge only the supplied relationship.",
                criteria=NoulCriteria(true="Clear direct or enabling support.", false="Unrelated or unsupported by the given context."),
            )
        if dataset["type"] == "score":
            return Score(instructions="How ready is this task title to be executed as one next step?", criteria=dataset["criteria"])
        if dataset_name == "initiative_fit":
            return Choice(
                instructions="Which listed existing initiative best fits this action? Choose none if omitted or no listed candidate fits.",
                criteria={**dataset["options"], "none": "No listed option fits or the candidate set is incomplete."},
            )
        return Choice(
            instructions="Which reflection explanation is best supported? Use unclear when evidence is mixed or insufficient.",
            criteria=dataset["options"],
        )

    @staticmethod
    def _metrics(results, datasets, *, live):
        if not live:
            return {"status": "fixture_review_required", "sample_count": len(results)}
        out = {}
        for dataset_name, dataset in datasets.items():
            rows = [row for row in results if row["dataset"] == dataset_name]
            rows_with_answer = [row for row in rows if row["answer"] is not None]
            if dataset["type"] == "noul":
                scored = [(row["answer"]["probability"], row["expected"]) for row in rows_with_answer]
                out[dataset_name] = {
                    "successful_samples": len(scored),
                    "thresholds": {
                        str(threshold): {
                            "accuracy": sum((score >= threshold) == expected for score, expected in scored) / len(scored),
                            "false_positive_rate": sum(score >= threshold and not expected for score, expected in scored) / max(1, sum(not expected for _, expected in scored)),
                            "false_negative_rate": sum(score < threshold and expected for score, expected in scored) / max(1, sum(expected for _, expected in scored)),
                        }
                        for threshold in (0.5, 0.6, 0.7, 0.8, 0.9)
                    } if scored else {},
                    "by_language": {
                        language: {
                            str(threshold): sum((row["answer"]["probability"] >= threshold) == row["expected"] for row in language_rows) / len(language_rows)
                            for threshold in (0.5, 0.6, 0.7, 0.8, 0.9)
                        }
                        for language in ("fa", "en")
                        if (language_rows := [row for row in rows_with_answer if row["language"] == language])
                    },
                }
            elif dataset["type"] == "score":
                values = [max(row["expected_min"] - row["answer"]["score"], 0, row["answer"]["score"] - row["expected_max"]) for row in rows_with_answer]
                out[dataset_name] = {"successful_samples": len(values), "mean_distance_outside_expected_range": sum(values) / len(values) if values else None}
            else:
                out[dataset_name] = {
                    "successful_samples": len(rows_with_answer),
                    "exact_accuracy": sum(row["answer"]["choice"] == row["expected"] for row in rows_with_answer) / len(rows_with_answer) if rows_with_answer else None,
                    "by_language": {
                        language: sum(row["answer"]["choice"] == row["expected"] for row in language_rows) / len(language_rows)
                        for language in ("fa", "en")
                        if (language_rows := [row for row in rows_with_answer if row["language"] == language])
                    },
                }
        return out
