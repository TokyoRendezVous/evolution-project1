from taskq import Client


def test_sdk_health(server_url: str) -> None:
    with Client(server_url) as client:
        assert client.health()


def test_cli_health(cli) -> None:
    result = cli("health")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"
