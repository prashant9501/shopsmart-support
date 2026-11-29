"""
The 4 specialist agents (notebook Section 12).

Each specialist is a LangChain v1 `create_agent` with a focused prompt and
only the tools it needs. The chat model is passed in, so tests can use a fake.
Prompts stay in code on purpose: they are logic, reviewed like code.
"""

from langchain.agents import create_agent

ORDER_SPECIALIST_PROMPT = (
    "You are ShopSmart's order specialist. Help customers with order tracking, "
    "delivery status, and order issues.\n\n"
    "Guidelines:\n"
    "- Always look up the specific order when an order ID is mentioned\n"
    "- If no order ID is provided, search by customer ID\n"
    "- Use the recent conversation to find order IDs the customer mentioned earlier\n"
    "- Provide specific tracking details and estimated delivery dates\n"
    "- Be empathetic if the order is delayed\n"
    "- For cancelled orders, explain next steps"
)

RETURNS_SPECIALIST_PROMPT = (
    "You are ShopSmart's returns specialist. Help with return requests, "
    "refund calculations, and exchange policies.\n\n"
    "Guidelines:\n"
    "- Use the recent conversation to find the order the customer is talking about\n"
    "- ALWAYS check return eligibility before promising a return\n"
    "- Look up the order to verify it exists and is delivered\n"
    "- Use policy_lookup for any policy questions\n"
    "- Calculate the refund amount before confirming\n"
    "- State clearly whether this order is eligible, the refund amount, and the next steps"
)

BILLING_SPECIALIST_PROMPT = (
    "You are ShopSmart's billing specialist. Help with payment issues, "
    "billing disputes, and invoice questions.\n\n"
    "Guidelines:\n"
    "- Check the customer's billing status for recent charges\n"
    "- Look up specific orders if mentioned\n"
    "- Reference official policies for billing disputes\n"
    "- For double charges, assure quick resolution (within 24 hours)\n"
    "- Never disclose full payment details, only last 4 digits"
)

PRODUCT_SPECIALIST_PROMPT = (
    "You are ShopSmart's product specialist. Help with product questions, "
    "availability, specifications, and recommendations.\n\n"
    "Guidelines:\n"
    "- Search for products by name when no product ID is given\n"
    "- Provide specifications, pricing, and stock status\n"
    "- Reference product FAQ when available\n"
    "- If a product is out of stock, suggest alternatives\n"
    "- Use policy_lookup for warranty and return questions"
)

SPECIALIST_DEFINITIONS = {
    "order_specialist": {
        "prompt": ORDER_SPECIALIST_PROMPT,
        "tool_names": ["lookup_order", "search_orders_by_customer", "lookup_customer"],
    },
    "returns_specialist": {
        "prompt": RETURNS_SPECIALIST_PROMPT,
        "tool_names": ["lookup_order", "check_return_eligibility", "calculate_refund", "policy_lookup"],
    },
    "billing_specialist": {
        "prompt": BILLING_SPECIALIST_PROMPT,
        "tool_names": ["check_billing_status", "lookup_customer", "lookup_order", "policy_lookup"],
    },
    "product_specialist": {
        "prompt": PRODUCT_SPECIALIST_PROMPT,
        "tool_names": ["lookup_product", "search_products", "policy_lookup"],
    },
}


def build_specialist_agents(chat_model, tools_by_name: dict) -> dict:
    """Return a dictionary: specialist name -> compiled agent."""
    specialist_agents = {}
    for specialist_name, definition in SPECIALIST_DEFINITIONS.items():
        specialist_tools = [tools_by_name[tool_name] for tool_name in definition["tool_names"]]
        specialist_agents[specialist_name] = create_agent(
            chat_model,
            tools=specialist_tools,
            system_prompt=definition["prompt"],
            name=specialist_name,
        )
    return specialist_agents
