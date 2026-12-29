import pytest

from phones import REMOVED, remove_phone_numbers


@pytest.mark.parametrize(
    "number",
    [
        "9876543210",
        "98765 43210",
        "98765-43210",
        "987-654-3210",
        "9876 543 210",
        "+91 9876543210",
        "+91-98765-43210",
        "+91 (98765) 43210",
        "(+91) 98765 43210",
        "919876543210",
        "09876543210",
        "080-41234567",
        "040 2345 6789",
        "0120-4567890",
        "1800 123 4567",
        "1800-200-1234",
        "+1 (415) 555-0132",
        "+44 20 7946 0958",
    ],
)
def test_phone_numbers_are_removed(number):
    text = f"Call {number}, or write to hr@acme.example"
    assert remove_phone_numbers(text) == f"Call {REMOVED}, or write to hr@acme.example"


def test_labelled_and_linked_numbers():
    assert "2345678" not in remove_phone_numbers("Phone: 234 5678")
    assert "9876543210" not in remove_phone_numbers("https://wa.me/919876543210")
    text = remove_phone_numbers("Ravi 9876543210/9123456789")
    assert not any(c.isdigit() for c in text)


@pytest.mark.parametrize(
    "text",
    [
        "Apply by 20-01-2027 or 2027-01-20 or 20/01/2027",
        "Call before 20-01-2027",
        "Contact: 20 01 2027",
        "Need 7.5 CGPA 2027 2028 batch, 60% in 10th",
        "Batches 2026 2027 2028",
        "Rs 25,000 - 30,000 per month",
        "Stipend 60000-80000 per month",
        "CTC 12,00,000 to 15,00,000",
        "CTC 600000-800000",
        "Package: 1200000",
        "14 January 2027, 10.30 AM - 11.30 AM",
        "hr9876543210@acme.example",
        "9876543210@acme.example",
    ],
)
def test_everything_else_is_kept(text):
    assert remove_phone_numbers(text) == text
