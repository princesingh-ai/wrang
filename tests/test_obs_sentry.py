import httpx

from app.llm.sarvam import SarvamError
from app.obs.sentry import before_send


def _event(message="") -> dict:
    return {"message": message, "tags": {}}


def test_before_send_drops_expected_noise():
    assert before_send(_event("Razorpay payment.failed event"), {}) is None
    assert before_send({"message": "", "tags": {"event_type": "payment.failed"}}, {}) is None

    sarvam_4xx = SarvamError("sarvam failed after 3 attempts: sarvam error 400: bad body")
    assert before_send(_event(), {"exc_info": (SarvamError, sarvam_4xx, None)}) is None

    request = httpx.Request("POST", "https://api.razorpay.com/v1/payment_links")
    response = httpx.Response(
        400, request=request, text='{"error":{"code":"BAD_REQUEST_ERROR","description":"expired"}}'
    )
    http_err = httpx.HTTPStatusError("bad request", request=request, response=response)
    assert before_send(_event(), {"exc_info": (httpx.HTTPStatusError, http_err, None)}) is None


def test_before_send_passes_errors_that_matter():
    generic = RuntimeError("boom")
    event = _event("boom")
    assert before_send(event, {"exc_info": (RuntimeError, generic, None)}) is event

    sarvam_5xx = SarvamError("sarvam transient 500")
    assert before_send(_event(), {"exc_info": (SarvamError, sarvam_5xx, None)}) is not None

    network = SarvamError("sarvam failed after 3 attempts: ConnectError")
    assert before_send(_event(), {"exc_info": (SarvamError, network, None)}) is not None


def test_payment_failed_dropped_but_sarvam_5xx_and_network_kept():
    assert before_send(_event("Razorpay payment.failed event"), {}) is None
    messages = (
        "sarvam error 503: upstream unavailable",
        "sarvam failed after 3 attempts: ConnectError",
    )
    for message in messages:
        exc = SarvamError(message)
        assert before_send(_event(), {"exc_info": (SarvamError, exc, None)}) is not None
