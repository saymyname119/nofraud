import pytest
from unittest.mock import AsyncMock, patch
from app.decision.circuit_breaker import CircuitBreakerStatus
from app.decision.engine import decide


def create_payload(email: str = "normal@example.com", amount: int = 1000):
    return {
        "id": "pay_test",
        "amount": amount,
        "currency": "INR",
        "email": email,
        "contact": "9999999999",
        "method": "card",
    }


@pytest.mark.asyncio
async def test_compliance_gate():
    with patch("app.decision.engine.get_compliance_lists") as mock_get_lists:
        mock_get_lists.return_value = {"sanctioned_keywords": ["evil.org"]}
        # Email matching sanction list
        payload = create_payload(email="sanctioned@evil.org")
        decision = await decide(payload, velocity={})
        assert decision.action == "HOLD"
        assert decision.escalate is True
        assert decision.p_fraud is None
        assert decision.reasons == []
        assert decision.layer_verdicts["compliance"] == "HOLD_ESCALATE"


@pytest.mark.asyncio
async def test_blocklist():
    with patch("app.decision.engine.get_compliance_lists") as mock_get_lists:
        mock_get_lists.return_value = {"blocklisted_emails": ["fraudster@scam.com"]}
        # Email on blocklist
        payload = create_payload(email="fraudster@scam.com")
        decision = await decide(payload, velocity={})
        assert decision.action == "HOLD"
        assert decision.escalate is False
        assert decision.p_fraud is None
        assert decision.reasons == []
        assert decision.layer_verdicts["blocklist"] == "HOLD"


@pytest.mark.asyncio
async def test_allowlist():
    with patch("app.decision.engine.get_compliance_lists") as mock_get_lists:
        mock_get_lists.return_value = {"allowlisted_emails": ["ceo@company.com"]}
        # Email on allowlist
        payload = create_payload(email="ceo@company.com")
        decision = await decide(payload, velocity={})
        assert decision.action == "CAPTURE"
        assert decision.p_fraud is None
        assert decision.layer_verdicts["allowlist"] == "CAPTURE"


@pytest.mark.asyncio
async def test_ml_scoring():
    payload = create_payload(amount=50000000)
    with patch("app.decision.engine.get_breaker") as get_breaker:
        breaker = AsyncMock()
        breaker.status.return_value.state = "CLOSED"
        get_breaker.return_value = breaker
        decision = await decide(payload, velocity={})
    assert decision.action in ["CAPTURE", "VERIFY", "HOLD"]
    assert decision.scoring_result is not None
    assert decision.p_fraud == decision.scoring_result.p
    breaker.record.assert_not_awaited()


@pytest.mark.asyncio
async def test_circuit_breaker_override():
    # Open breaker leaves the payment for manual review.
    open_status = CircuitBreakerStatus(
        state="OPEN",
        hold_rate=0.15,
        window_size=50,
        opened_at=100.0,
        reason="Hold rate 15% > threshold 5%",
    )
    with patch("app.decision.engine.get_breaker") as mock_get_breaker:
        mock_breaker = AsyncMock()
        mock_breaker.status.return_value = open_status
        mock_get_breaker.return_value = mock_breaker

        payload = create_payload(amount=50000000)
        decision = await decide(payload, velocity={})
        assert decision.action == "VERIFY"
        assert decision.p_fraud is None
        assert decision.scoring_result is None
        assert decision.resolving_layer == "circuit_breaker"
        assert decision.layer_verdicts.get("breaker") == "OPEN"
        assert decision.layer_verdicts.get("ml") == "BYPASSED"


async def test_authoritative_email_beats_a_conflicting_note():
    payload = create_payload("  BAD@EXAMPLE.COM  ")
    payload["notes"] = {"email": "safe@example.com"}
    rules = {"allowlisted_emails": ["safe@example.com"], "blocklisted_emails": ["bad@example.com"]}
    with patch("app.decision.engine.get_compliance_lists", return_value=rules):
        decision = await decide(payload, {})
    assert decision.action == "HOLD"
    assert decision.resolving_layer == "blocklist"


async def test_email_from_notes_alone_cannot_allowlist_a_payment():
    payload = create_payload("")
    payload["notes"] = {"email": "safe@example.com"}
    with patch("app.decision.engine.get_compliance_lists", return_value={"allowlisted_emails": ["safe@example.com"]}):
        decision = await decide(payload, {})
    assert decision.layer_verdicts["allowlist"] == "NO_MATCH"


@pytest.mark.parametrize("blocked", ["card_SameCase", "0123"])
async def test_blocklisted_instrument_precedes_email_allowlist(blocked):
    payload = create_payload("safe@example.com")
    payload["card"] = {"id": "card_SameCase", "last4": "0123"}
    rules = {"allowlisted_emails": ["safe@example.com"], "blocklisted_cards": [blocked]}
    with patch("app.decision.engine.get_compliance_lists", return_value=rules):
        result = await decide(payload, {})
    assert result.action == "HOLD"
    assert result.resolving_layer == "blocklist"
