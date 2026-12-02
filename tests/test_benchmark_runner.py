from pathlib import Path

from app.benchmark_runner import run_statement_benchmark


def test_runner_uses_each_input_with_the_statement_schema_and_preserves_pipeline_response(tmp_path):
    first = tmp_path / "first.pdf"
    second = tmp_path / "second.pdf"
    first.write_bytes(b"first")
    second.write_bytes(b"second")
    requests = []

    def submit(path: Path) -> tuple[dict, float]:
        requests.append(path)
        return (
            {"processing_time": 0.12, "structured_data": {"data": {"transactions": []}}},
            0.18,
        )

    report = run_statement_benchmark([first, second], submit)

    assert requests == [first, second]
    assert [sample["name"] for sample in report["samples"]] == ["first.pdf", "second.pdf"]
    assert report["processing_time_seconds"]["mean"] == 0.12
