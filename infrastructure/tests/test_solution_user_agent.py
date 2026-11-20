import os
import sys

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "layers", "solution_user_agent", "python"))
sys.path.insert(0, os.path.join(HERE, ".."))

from stacks.solution import SOLUTION_DESCRIPTION, SOLUTION_USER_AGENT  # noqa: E402

os.environ["USER_AGENT_STRING"] = SOLUTION_USER_AGENT
import solution_user_agent  # noqa: E402,F401
import boto3  # noqa: E402


class _Stop(Exception):
    pass


def _captured_ua(client, service, call):
    captured = {}

    def grab(request, **kwargs):
        captured["ua"] = request.headers["User-Agent"].decode()
        raise _Stop()

    client.meta.events.register(f"before-send.{service}.*", grab)
    try:
        call()
    except _Stop:
        pass
    finally:
        client.meta.events.unregister(f"before-send.{service}.*", grab)
    return captured["ua"]


def test_token_format():
    assert SOLUTION_USER_AGENT == "AWSSOLUTION/SO0357/v0.1.0"
    assert SOLUTION_DESCRIPTION == "(SO0357) Knowledge Acquisition Skill, v0.1.0"


def test_clients_carry_token_exactly_once():
    os.environ.setdefault("AWS_ACCESS_KEY_ID", "x")
    os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "x")
    s3 = boto3.client("s3", region_name="us-east-1")
    for _ in range(2):
        ua = _captured_ua(s3, "s3", lambda: s3.list_buckets())
        assert ua.split().count(SOLUTION_USER_AGENT) == 1
