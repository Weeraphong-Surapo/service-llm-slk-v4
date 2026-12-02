"""Runnable benchmark harness for the existing bank-statement API pipeline."""

from __future__ import annotations

import argparse
import json
import mimetypes
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from app.benchmark import BenchmarkSample, build_statement_benchmark_report

SubmitStatement = Callable[[Path], tuple[Mapping[str, Any], float]]


def run_statement_benchmark(
    input_paths: Sequence[Path],
    submit: SubmitStatement,
    *,
    ground_truth: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run every input through a caller-provided statement pipeline submitter."""
    names = [path.name for path in input_paths]
    if len(names) != len(set(names)):
        raise ValueError("benchmark input filenames must be unique")
    samples = []
    for path in input_paths:
        response, latency_seconds = submit(path)
        samples.append(BenchmarkSample(path.name, response, latency_seconds))
    return build_statement_benchmark_report(samples, ground_truth=ground_truth)


def submit_to_statement_api(endpoint: str, timeout_seconds: float) -> SubmitStatement:
    """Return a submitter that uses the service's bank_statement_v1 response pipeline."""
    def submit(path: Path) -> tuple[Mapping[str, Any], float]:
        body, content_type = _multipart_body(path)
        query = urlencode({"schema": "bank_statement_v1", "response_type": "json"})
        request = Request(
            f"{endpoint.rstrip('/')}?{query}",
            data=body,
            headers={"Content-Type": content_type, "Accept": "application/json"},
            method="POST",
        )
        started = time.perf_counter()
        with urlopen(request, timeout=timeout_seconds) as response:
            payload = json.loads(response.read().decode("utf-8"))
        return payload, time.perf_counter() - started

    return submit


def _multipart_body(path: Path) -> tuple[bytes, str]:
    boundary = f"----ocr-benchmark-{uuid.uuid4().hex}"
    content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    parts = [
        f"--{boundary}\r\n"
        "Content-Disposition: form-data; name=\"document_type\"\r\n\r\n"
        "bank_statement\r\n".encode(),
        (
            f"--{boundary}\r\n"
            f"Content-Disposition: form-data; name=\"file\"; filename=\"{path.name}\"\r\n"
            f"Content-Type: {content_type}\r\n\r\n"
        ).encode(),
        path.read_bytes(),
        f"\r\n--{boundary}--\r\n".encode(),
    ]
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _load_ground_truth(path: Path | None) -> Mapping[str, Mapping[str, Any]] | None:
    if path is None:
        return None
    parsed = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(parsed, Mapping):
        raise ValueError("ground truth JSON must be an object keyed by input filename")
    samples = parsed.get("samples", parsed)
    if not isinstance(samples, Mapping):
        raise ValueError("ground truth samples must be an object keyed by input filename")
    return samples


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Benchmark the existing bank_statement_v1 response pipeline.",
        epilog=(
            "Ground truth is optional. When supplied it must be JSON keyed by input filename, "
            "with statement data values (for example {'statement.pdf': {'transactions': [...]}})."
        ),
    )
    parser.add_argument("inputs", type=Path, nargs="+", help="PDF, PNG, or JPEG statement files")
    parser.add_argument("--endpoint", default="http://localhost:8000/api/v1/ocr")
    parser.add_argument("--timeout-seconds", type=float, default=120.0)
    parser.add_argument("--ground-truth", type=Path)
    parser.add_argument("--output", type=Path, help="Write JSON report to this file instead of stdout")
    args = parser.parse_args(argv)
    if args.timeout_seconds <= 0:
        parser.error("--timeout-seconds must be positive")
    missing = [str(path) for path in args.inputs if not path.is_file()]
    if missing:
        parser.error(f"input files not found: {', '.join(missing)}")
    report = run_statement_benchmark(
        args.inputs,
        submit_to_statement_api(args.endpoint, args.timeout_seconds),
        ground_truth=_load_ground_truth(args.ground_truth),
    )
    rendered = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.output:
        args.output.write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
