"""
PII redaction before any LLM call (notebook Section 5).

- Emails and phone numbers: found with regular expressions.
- Names: matched against the known customer names in customers.json.
The mapping (placeholder -> original value) is kept so the original values
can be restored in a customer-facing reply. It is never sent to an LLM.
"""

import re

EMAIL_PATTERN = r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}"
PHONE_PATTERN = r"\b\d{3}[-.]?\d{3}[-.]?\d{4}\b"


def redact_pii(text: str, customers_by_id: dict[str, dict], customer_id: str | None = None) -> tuple[str, dict]:
    """Return (redacted_text, pii_mapping) for one customer message."""
    redacted_text = text
    pii_mapping: dict[str, str] = {}

    # 1. Email addresses
    for email_address in re.findall(EMAIL_PATTERN, redacted_text):
        pii_mapping["[EMAIL_REDACTED]"] = email_address
        redacted_text = redacted_text.replace(email_address, "[EMAIL_REDACTED]")

    # 2. Phone numbers
    for phone_number in re.findall(PHONE_PATTERN, redacted_text):
        pii_mapping["[PHONE_REDACTED]"] = phone_number
        redacted_text = redacted_text.replace(phone_number, "[PHONE_REDACTED]")

    # 3. Known full names, longest first so "Mary Thomas" wins over "Mary"
    known_full_names = {customer["name"] for customer in customers_by_id.values()}
    for full_name in sorted(known_full_names, key=len, reverse=True):
        if full_name in redacted_text:
            pii_mapping["[NAME_REDACTED]"] = full_name
            redacted_text = redacted_text.replace(full_name, "[NAME_REDACTED]")

    # 4. The current customer's first name on its own
    if customer_id and customer_id in customers_by_id:
        customer_full_name = customers_by_id[customer_id]["name"]
        first_name = customer_full_name.split()[0]
        if first_name in redacted_text and "[NAME_REDACTED]" not in pii_mapping:
            pii_mapping["[NAME_REDACTED]"] = customer_full_name
            redacted_text = re.sub(rf"\b{re.escape(first_name)}\b", "[NAME_REDACTED]", redacted_text)

    return redacted_text, pii_mapping


def restore_pii(text: str, pii_mapping: dict[str, str]) -> str:
    """Put the original values back in place of the placeholders."""
    restored_text = text
    for placeholder, original_value in pii_mapping.items():
        restored_text = restored_text.replace(placeholder, original_value)
    return restored_text
