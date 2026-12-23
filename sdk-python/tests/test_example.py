import importlib.util
from pathlib import Path

import httpx
from fake_server import JOB_ID, FakeServer, ok

EXAMPLE = Path(__file__).parents[1] / "examples" / "worker.py"


def test_example_worker_handles_its_types() -> None:
    spec = importlib.util.spec_from_file_location("example_worker", EXAMPLE)
    assert spec and spec.loader
    example = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(example)

    server = FakeServer(
        ok(type="text.upper", payload="abc"),
        ok("succeeded", result="ABC"),
        ok(type="math.sum", payload=[1, 2, 3]),
        ok("succeeded", result=6),
        ok(type="text.upper", payload=1),
        ok("failed", error=""),
        lambda: worker.stop() or httpx.Response(204),
    )
    worker = example.build_worker(server.client(), 1.0)
    worker.run()

    reports = [(path, body) for _, path, body in server.sent() if path != "/v1/jobs/claim"]
    assert reports == [
        (f"/v1/jobs/{JOB_ID}/complete", {"result": "ABC"}),
        (f"/v1/jobs/{JOB_ID}/complete", {"result": 6}),
        (f"/v1/jobs/{JOB_ID}/fail", {"error": "ValueError: payload must be a string"}),
    ]
