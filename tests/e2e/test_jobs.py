"""Submit with the CLI, run in worker processes, read back with the CLI."""

import json
from collections import Counter
from pathlib import Path
from typing import Any

import httpx
import pytest
from taskq import ApiError, Client, TaskqError, TransportError

from conftest import new_type, wait_until

MAX_BODY = 1048576


def known(job: dict[str, Any]) -> dict[str, Any]:
    """Drop fields the contract does not list: later versions may add some."""
    names = ("id", "type", "state", "payload", "result", "error")
    return {name: job[name] for name in names if name in job}


def test_submitted_job_runs_and_succeeds(cli, start_worker) -> None:
    echo = new_type("echo")
    payload = {"to": "ada@example.com"}

    submitted = cli.submit(echo, payload)
    base = {"id": submitted["id"], "type": echo, "payload": payload}
    assert known(submitted) == {**base, "state": "queued"}
    assert known(cli.get(submitted["id"])) == {**base, "state": "queued"}

    start_worker({echo: "echo"})
    finished = cli.wait_finished(submitted["id"])
    assert known(finished) == {**base, "state": "succeeded", "result": payload}


def test_failing_handler_fails_the_job_and_worker_carries_on(cli, start_worker) -> None:
    fail, echo = new_type("fail"), new_type("echo")
    message = '邮箱 "ada" 不存在\nnaïve 😀'
    worker = start_worker({fail: "fail", echo: "echo"})

    failed = cli.submit(fail, message)
    following = cli.submit(echo, 1)

    assert known(cli.wait_finished(failed["id"])) == {
        "id": failed["id"],
        "type": fail,
        "state": "failed",
        "payload": message,
        "error": f"ValueError: {message}",
    }
    assert cli.wait_finished(following["id"])["state"] == "succeeded"
    assert worker.started() == [failed["id"], following["id"]]


def test_json_values_survive_the_round_trip(cli, start_worker) -> None:
    deepest: Any = "bottom"
    for _ in range(99):  # The request object around the payload is level 1 of 100.
        deepest = [deepest]
    values = [
        None,
        False,
        "",
        [],
        {},
        {"nested": [{"a": None, "b": [True, {"c": []}]}], "": "empty key"},
        '中文 naïve 😀 \u0000 \u2028 \\ " / \t\r\n',
        {"键": "值"},
        [-(2**63), 2**63, 2**64 - 1, 2**53 + 1],
        [0.9288204353620411, 0.1, -1.5, 5e-324, 2.2250738585072014e-308, 123456789.12345679],
        deepest,
    ]
    echo = new_type("echo")
    start_worker({echo: "echo"})

    ids = [cli.submit(echo, value)["id"] for value in values]

    for value, job_id in zip(values, ids, strict=True):
        job = cli.wait_finished(job_id)
        assert job["state"] == "succeeded", job
        # Compare text, because False == 0 and True == 1 in Python.
        expected = json.dumps(value, sort_keys=True)
        assert json.dumps(job["payload"], sort_keys=True) == expected
        assert json.dumps(job["result"], sort_keys=True) == expected


def test_large_payload_and_result_reach_the_cli(cli, client: Client, start_worker) -> None:
    # Each request fits the limit, but the finished job is about twice as large.
    # Submitted with the SDK: Linux limits one command-line argument to 128 KiB.
    echo = new_type("echo")
    payload = "x" * (MAX_BODY - 1000)
    start_worker({echo: "echo"})

    job = cli.wait_finished(client.submit(echo, payload).id)

    assert job["state"] == "succeeded"
    assert job["payload"] == payload
    assert job["result"] == payload


def test_oversized_result_fails_the_job_and_worker_carries_on(cli, start_worker) -> None:
    repeat = new_type("repeat")
    start_worker({repeat: "repeat"})

    oversized = cli.submit(repeat, MAX_BODY)
    following = cli.submit(repeat, 3)

    job = cli.wait_finished(oversized["id"])
    assert job["state"] == "failed"
    assert job["error"].startswith("result could not be reported: ")
    assert "result" not in job
    job = cli.wait_finished(following["id"])
    assert (job["state"], job.get("result")) == ("succeeded", "xxx"), job


def test_oversized_submission_creates_nothing(client: Client) -> None:
    job_type = new_type("echo")

    with pytest.raises(TaskqError) as caught:
        client.submit(job_type, "x" * MAX_BODY)

    # The contract lets the server close the connection instead of answering.
    if not isinstance(caught.value, TransportError):
        assert isinstance(caught.value, ApiError)
        assert (caught.value.status, caught.value.code) == (413, "payload_too_large")
    assert client.claim([job_type]) is None


def test_workers_of_different_types_share_the_queue(cli, start_worker) -> None:
    a, b, unhandled = new_type("a"), new_type("b"), new_type("unhandled")
    submitted = [(t, cli.submit(t, i)["id"]) for i, t in enumerate([unhandled, a, b, b, a, b, a])]
    ids = {t: [job_id for u, job_id in submitted if u == t] for t in (a, b, unhandled)}

    workers = {t: start_worker({t: "echo"}) for t in (a, b)}

    for job_id in ids[a] + ids[b]:
        assert cli.wait_finished(job_id)["state"] == "succeeded"
    # Each worker got only its own type, oldest first.
    assert workers[a].started() == ids[a]
    assert workers[b].started() == ids[b]
    assert cli.get(ids[unhandled][0])["state"] == "queued"


def test_worker_takes_jobs_of_all_its_types_in_submission_order(cli, start_worker) -> None:
    a, b = new_type("a"), new_type("b")
    ids = [cli.submit(t, None)["id"] for t in (b, a, a, b, a)]

    worker = start_worker({a: "echo", b: "echo"})

    cli.wait_finished(ids[-1])
    assert worker.started() == ids


def test_concurrent_workers_run_each_job_exactly_once(
    cli, server_url: str, start_worker, tmp_path: Path
) -> None:
    hold, echo = new_type("hold"), new_type("echo")
    release = tmp_path / "release"
    workers = [start_worker({hold: "hold", echo: "echo"}) for _ in range(4)]

    # Four jobs that cannot finish yet prove that all four workers run at the same time. Releasing
    # them together makes the workers compete for the batch.
    held = [cli.submit(hold, str(release))["id"] for _ in workers]
    wait_until(lambda: all(worker.started() for worker in workers), "every worker to be busy")
    with Client(server_url) as client:
        batch = {client.submit(echo, i).id: i for i in range(500)}
        release.touch()
        batch |= {client.submit(echo, i).id: i for i in range(500, 1000)}

        unfinished = dict.fromkeys(batch, "queued")
        results = {}

        def finished() -> bool:
            for job_id in list(unfinished):
                job = client.get(job_id)
                assert job.state != "failed", job
                unfinished[job_id] = job.state
                if job.state == "succeeded":
                    results[job_id] = job.result
                    del unfinished[job_id]
            return not unfinished

        def progress() -> str:
            sample = dict(list(unfinished.items())[:10])
            return f"{len(unfinished)} of {len(batch)} jobs to finish, including {sample}"

        wait_until(finished, progress, timeout=30)
        assert results == batch

    for job_id in held:
        job = cli.wait_finished(job_id)
        assert (job["state"], job.get("result")) == ("succeeded", "released"), job
    starts = Counter(job_id for worker in workers for job_id in worker.started())
    assert starts == Counter([*held, *batch])


@pytest.mark.parametrize("job_id", ["0" * 32, "claim", "é %2F?x=1#y"])
def test_unknown_id_is_reported_as_not_found(cli, client: Client, server_url: str, job_id) -> None:
    error = httpx.get(f"{server_url}/v1/jobs/{'0' * 32}").json()
    assert error["code"] == "job_not_found"

    result = cli("get", job_id)
    assert result.returncode != 0
    assert error["code"] in result.stderr
    assert error["message"] in result.stderr

    for call in (
        lambda: client.get(job_id),
        lambda: client.complete(job_id, None),
        lambda: client.fail(job_id, "boom"),
    ):
        with pytest.raises(ApiError) as caught:
            call()
        assert (caught.value.status, caught.value.code) == (404, "job_not_found")


def test_server_rejection_reaches_the_cli_user(cli) -> None:
    result = cli("submit", "not a type", "--payload", "1")
    assert result.returncode != 0
    assert "invalid_request" in result.stderr


def test_reports_in_the_wrong_state_conflict_and_change_nothing(cli, client: Client) -> None:
    job_type = new_type("manual")

    def assert_conflict(job_id: str) -> None:
        before = cli.get(job_id)
        for call in (
            lambda: client.complete(job_id, "late"),
            lambda: client.fail(job_id, "late"),
        ):
            with pytest.raises(ApiError) as caught:
                call()
            assert (caught.value.status, caught.value.code) == (409, "invalid_state")
        assert cli.get(job_id) == before

    succeeds = cli.submit(job_type, 1)["id"]
    assert_conflict(succeeds)  # Still queued.
    assert client.claim([job_type]).id == succeeds
    client.complete(succeeds, None)
    assert_conflict(succeeds)

    fails = cli.submit(job_type, 2)["id"]
    assert client.claim([job_type]).id == fails
    client.fail(fails, "")
    assert_conflict(fails)

    assert known(cli.get(succeeds)) == {
        "id": succeeds,
        "type": job_type,
        "state": "succeeded",
        "payload": 1,
        "result": None,
    }
    assert known(cli.get(fails)) == {
        "id": fails,
        "type": job_type,
        "state": "failed",
        "payload": 2,
        "error": "",
    }
