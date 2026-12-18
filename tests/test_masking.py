"""Sensitive values are replaced before the model interface is called."""
import pytest

from app.masking import Masker, find_sensitive

from .conftest import TENANT_A

SAMPLES = [
    ("EMAIL", "pat.lee+billing@alder.example"),
    ("PHONE", "415-555-0134"),
    ("PHONE", "+1 (415) 555-0199"),
    ("PHONE", "+44 20 7946 0958"),
    ("CARD", "4111 1111 1111 1111"),
    ("CARD", "5500-0000-0000-0004"),
    ("CARD", "4111111111111111"),
    ("GOVID", "123-45-6789"),
    ("GOVID", "1234 5678 9012"),
]


@pytest.mark.parametrize("kind,raw", SAMPLES)
def test_each_pattern_is_masked_and_restored(kind, raw):
    masker = Masker()
    text = f"Please note {raw} for the record."
    masked = masker.mask(text)
    assert raw not in masked
    assert masked == f"Please note [{kind}_1] for the record."
    assert masker.unmask(masked) == text


def test_same_value_gets_same_placeholder_and_counts():
    masker = Masker()
    masked = masker.mask("a@x.example wrote to b@x.example, then a@x.example replied.")
    assert masked == "[EMAIL_1] wrote to [EMAIL_2], then [EMAIL_1] replied."
    assert masker.counts == {"EMAIL": 2}


@pytest.mark.parametrize("text", ["Invoice 2026-03-14 for 1,250.00 units", "Release 4.2.1 shipped",
                                  "Order 12345 has 37 items", "Room 204, floor 3"])
def test_ordinary_numbers_are_left_alone(text):
    assert Masker().mask(text) == text


def test_unknown_placeholder_is_not_invented():
    masker = Masker()
    masker.mask("mail a@x.example")
    assert masker.unmask("[EMAIL_1] and [EMAIL_9]") == "a@x.example and [EMAIL_9]"


def test_find_sensitive_ignores_placeholders():
    assert find_sensitive("Contact [EMAIL_1] or [PHONE_2], card [CARD_1].") == []
    assert find_sensitive("Contact a@x.example") == ["a@x.example"]


RAW_VALUES = ["pat.lee@alder.example", "415-555-0134", "4111 1111 1111 1111", "123-45-6789"]
NOTE = ("Pat Lee asked for a refund. Email pat.lee@alder.example or phone 415-555-0134. "
        "Refund goes to card 4111 1111 1111 1111. Tax id is 123-45-6789.")


def test_model_receives_no_raw_values_from_documents(ctx):
    ctx.add_doc(TENANT_A, "Refund for pat.lee@alder.example", NOTE)
    for path, body in (("/v1/summarize", {}), ("/v1/ask", {"question": "What is the email for the refund?"})):
        assert ctx.client.post(path, json=body, headers=ctx.auth()).status_code == 200
    assert len(ctx.model.calls) == 2
    for raw in RAW_VALUES:
        assert raw not in ctx.model.received
    for placeholder in ("[EMAIL_1]", "[PHONE_1]", "[CARD_1]", "[GOVID_1]"):
        assert placeholder in ctx.model.received


def test_model_receives_no_raw_values_from_the_question(ctx):
    ctx.add_doc(TENANT_A, "Refund", NOTE)
    r = ctx.client.post("/v1/ask", headers=ctx.auth(),
                        json={"question": "Is 415-555-0134 the phone for sam@birch.example?"})
    assert r.status_code == 200
    assert "415-555-0134" not in ctx.model.received
    assert "sam@birch.example" not in ctx.model.received


def test_response_restores_values_for_the_owning_tenant(ctx):
    ctx.add_doc(TENANT_A, "Refund", NOTE)
    r = ctx.client.post("/v1/ask", json={"question": "What is the email for the refund?"},
                        headers=ctx.auth())
    body = r.json()
    assert "pat.lee@alder.example" in body["text"]
    assert "[EMAIL_1]" not in body["text"]
    assert body["masked_counts"] == {"EMAIL": 1, "CARD": 1, "GOVID": 1, "PHONE": 1}
