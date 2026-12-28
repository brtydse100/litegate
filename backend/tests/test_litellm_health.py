import asyncio

import pytest

from app.services import litellm_client

OK, FAILED = {"ok": True, "detail": "Connected"}, {"ok": False, "detail": "LiteLLM returned 500"}


@pytest.fixture
def gateway(monkeypatch):
    class Gateway:
        now, checks, result = 1000.0, 0, OK
        release = None

    async def check():
        Gateway.checks += 1
        result = Gateway.result
        if Gateway.release is not None:
            await Gateway.release.wait()
        return result

    monkeypatch.setattr(litellm_client, "monotonic", lambda: Gateway.now)
    monkeypatch.setattr(litellm_client, "_check_health", check)
    return Gateway


async def settle():
    await asyncio.wait_for(litellm_client._health_check, 1)


@pytest.mark.asyncio
async def test_concurrent_first_checks_share_one_request(gateway):
    assert await asyncio.gather(*(litellm_client.healthcheck() for _ in range(5))) == [OK] * 5
    gateway.now += 59
    assert await litellm_client.healthcheck() == OK
    assert gateway.checks == 1


@pytest.mark.asyncio
async def test_an_expired_result_is_answered_at_once_while_it_refreshes(gateway):
    await litellm_client.healthcheck()
    gateway.now, gateway.result, gateway.release = gateway.now + 60, FAILED, asyncio.Event()
    assert await asyncio.wait_for(litellm_client.healthcheck(), 1) == OK
    assert await asyncio.wait_for(litellm_client.healthcheck(), 1) == OK
    gateway.release.set()
    await settle()
    assert await litellm_client.healthcheck() == FAILED
    assert gateway.checks == 2


@pytest.mark.asyncio
async def test_a_failure_is_checked_again_sooner(gateway):
    gateway.result = FAILED
    assert await litellm_client.healthcheck() == FAILED
    gateway.now += 9
    await litellm_client.healthcheck()
    assert gateway.checks == 1
    gateway.now, gateway.result = gateway.now + 1, OK
    await litellm_client.healthcheck()
    await settle()
    assert await litellm_client.healthcheck() == OK


@pytest.mark.asyncio
async def test_a_long_unused_result_is_not_trusted(gateway):
    await litellm_client.healthcheck()
    gateway.now, gateway.result = gateway.now + 120, FAILED
    assert await litellm_client.healthcheck() == FAILED


@pytest.mark.asyncio
async def test_a_probe_that_gives_up_does_not_cancel_the_check(gateway):
    gateway.release = asyncio.Event()
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(litellm_client.healthcheck(), 0.01)
    gateway.release.set()
    await settle()
    assert await litellm_client.healthcheck() == OK
    assert gateway.checks == 1
