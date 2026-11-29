"""
Routing accuracy check on the first 20 sample tickets (notebook Section 25),
plus a check that the platinum ticket TKT-00008 is now sent to a human (bug fix 1).

    python -m scripts.evaluate_routing

Uses the real primary model from config.yaml, so it costs a few cents per run.
"""

from langchain_openai import ChatOpenAI

from backend.data_store import load_data_store
from backend.graph import build_classifier_messages, build_ticket_classifier, decide_escalation
from backend.pii_redaction import redact_pii
from backend.settings import load_project_settings, load_secrets

TICKETS_TO_CHECK = 20
PLATINUM_CHECK_TICKET_ID = "TKT-00008"


def evaluate_routing() -> float:
    load_secrets(("OPENAI_API_KEY",))
    settings = load_project_settings()
    data_store = load_data_store(settings)
    customers_by_id = data_store["customers"]
    ticket_classifier = build_ticket_classifier(ChatOpenAI(model=settings.models.primary))

    print(f"Routing accuracy on {TICKETS_TO_CHECK} tickets (model: {settings.models.primary})")
    print(f"{'Ticket':<11} {'Tier':<9} {'Actual':<16} {'Predicted':<16} {'Prio':<9} {'Conf':>5} {'Human':>6} {'Match':>6}")
    print("-" * 84)

    correct_count = 0
    checked_count = 0
    category_stats: dict[str, dict[str, int]] = {}
    for ticket in data_store["tickets"][:TICKETS_TO_CHECK]:
        customer_tier = customers_by_id.get(ticket["customer_id"], {}).get("tier", "bronze")
        redacted_text, _ = redact_pii(ticket["text"], customers_by_id, ticket["customer_id"])
        checked_count += 1
        try:
            classification = ticket_classifier.invoke(build_classifier_messages(redacted_text, customer_tier))
        except Exception as error:
            print(f"{ticket['ticket_id']:<11} ERROR: {str(error)[:60]}")
            continue

        is_match = classification.category == ticket["category"]
        correct_count += int(is_match)
        goes_to_human = decide_escalation(classification, customer_tier, settings)
        stats = category_stats.setdefault(ticket["category"], {"total": 0, "correct": 0})
        stats["total"] += 1
        stats["correct"] += int(is_match)
        print(f"{ticket['ticket_id']:<11} {customer_tier:<9} {ticket['category']:<16} {classification.category:<16} "
              f"{classification.priority:<9} {classification.confidence:>5.2f} {str(goes_to_human):>6} "
              f"{'YES' if is_match else 'NO':>6}")

        if ticket["ticket_id"] == PLATINUM_CHECK_TICKET_ID:
            verdict = "PASS" if goes_to_human else "FAIL"
            print(f"  -> bug-fix-1 check: platinum ticket {PLATINUM_CHECK_TICKET_ID} goes to a human: {verdict}")

    accuracy = 100 * correct_count / checked_count if checked_count else 0.0
    print("-" * 84)
    print(f"Routing accuracy: {correct_count}/{checked_count} = {accuracy:.1f}%\n")
    print(f"{'Category':<18} {'Total':>6} {'Correct':>8} {'Accuracy':>10}")
    for category_name, stats in sorted(category_stats.items()):
        category_accuracy = 100 * stats["correct"] / stats["total"]
        print(f"{category_name:<18} {stats['total']:>6} {stats['correct']:>8} {category_accuracy:>9.1f}%")
    return accuracy


if __name__ == "__main__":
    evaluate_routing()
