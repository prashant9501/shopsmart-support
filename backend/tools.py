"""
The 10 tools used by the specialist agents (notebook Section 9).

Tools are built inside build_support_tools() so they read from the data store
and the policy retriever passed in, instead of from global variables.
Each tool does one thing, returns JSON text, and never calls an LLM.
"""

import json
import uuid
from datetime import datetime

from langchain_core.tools import tool

DEFECT_WORDS = ["defective", "damaged", "broken", "wrong item", "incorrect", "buzzing", "faulty"]


def build_support_tools(data_store: dict, policy_retriever) -> dict:
    """Return a dictionary: tool name -> tool."""
    customers_by_id = data_store["customers"]
    orders_by_id = data_store["orders"]
    products_by_id = data_store["products"]
    customer_orders = data_store["customer_orders"]

    @tool
    def lookup_customer(customer_id: str) -> str:
        """Look up customer information by customer ID.
        Returns customer tier, join date, and ticket history.
        """
        if customer_id not in customers_by_id:
            return f"Error: Customer {customer_id} not found in database."
        customer = customers_by_id[customer_id]
        return json.dumps({
            "customer_id": customer["customer_id"],
            "name": "[REDACTED]",  # never expose the name through a tool
            "tier": customer["tier"],
            "join_date": customer["join_date"],
            "past_tickets_count": customer["past_tickets_count"],
            "last_contact_date": customer["last_contact_date"],
        }, indent=2)

    @tool
    def lookup_order(order_id: str) -> str:
        """Look up a specific order by order ID.
        Returns order status, items, total, tracking number, and estimated delivery.
        """
        if order_id not in orders_by_id:
            return f"Error: Order {order_id} not found in database."
        order = orders_by_id[order_id]
        return json.dumps({
            "order_id": order["order_id"],
            "customer_id": order["customer_id"],
            "order_date": order["order_date"],
            "items": [
                {"name": item["name"], "quantity": item["quantity"], "price": item["price"]}
                for item in order["items"]
            ],
            "total": order["total"],
            "status": order["status"],
            "tracking_number": order["tracking_number"],
            "estimated_delivery": order["estimated_delivery"],
        }, indent=2)

    @tool
    def search_orders_by_customer(customer_id: str) -> str:
        """Find all orders for a given customer.
        Returns a summary list of all their orders with status.
        """
        if customer_id not in customer_orders:
            return f"No orders found for customer {customer_id}."
        order_summaries = [
            {
                "order_id": order["order_id"],
                "order_date": order["order_date"][:10],
                "total": order["total"],
                "status": order["status"],
                "items_count": len(order["items"]),
            }
            for order in customer_orders[customer_id]
        ]
        return json.dumps(
            {"customer_id": customer_id, "order_count": len(order_summaries), "orders": order_summaries},
            indent=2,
        )

    @tool
    def check_return_eligibility(order_id: str) -> str:
        """Check if an order is eligible for return based on ShopSmart's return policy.
        Standard items: 30 days from delivery. Electronics: 15 days.
        """
        if order_id not in orders_by_id:
            return f"Error: Order {order_id} not found."
        order = orders_by_id[order_id]

        if order["status"] != "delivered":
            return json.dumps({
                "order_id": order_id,
                "eligible": False,
                "reason": f"Order status is '{order['status']}'. Must be 'delivered' to process a return.",
            })

        # estimated_delivery is used as a stand-in for the real delivery date
        delivery_date = datetime.fromisoformat(order["estimated_delivery"])
        days_since_delivery = (datetime.now() - delivery_date).days

        contains_electronics = any(
            products_by_id.get(item.get("product_id", ""), {}).get("category") == "Electronics"
            for item in order["items"]
        )
        return_window_days = 15 if contains_electronics else 30
        is_eligible = days_since_delivery <= return_window_days

        return json.dumps({
            "order_id": order_id,
            "eligible": is_eligible,
            "days_since_delivery": days_since_delivery,
            "return_window_days": return_window_days,
            "contains_electronics": contains_electronics,
            "reason": (
                "Within return window"
                if is_eligible
                else f"Return window of {return_window_days} days has expired "
                     f"({days_since_delivery} days since delivery)"
            ),
        }, indent=2)

    @tool
    def lookup_product(product_id: str) -> str:
        """Look up detailed product information by product ID.
        Returns name, category, price, stock status, specs, and FAQ.
        """
        if product_id not in products_by_id:
            return f"Error: Product {product_id} not found."
        return json.dumps(products_by_id[product_id], indent=2)

    @tool
    def search_products(query: str) -> str:
        """Search products by name or category. Case-insensitive partial matching.
        Use this when the customer asks about a product by name.
        """
        query_lower = query.lower()
        matching_products = [
            {
                "product_id": product["product_id"],
                "name": product["name"],
                "category": product["category"],
                "price": product["price"],
                "stock_status": product["stock_status"],
            }
            for product in products_by_id.values()
            if query_lower in product["name"].lower() or query_lower in product["category"].lower()
        ]
        if not matching_products:
            return f"No products found matching '{query}'."
        return json.dumps(
            {"query": query, "results_count": len(matching_products), "results": matching_products},
            indent=2,
        )

    @tool
    def policy_lookup(query: str) -> str:
        """Search ShopSmart's official policies using semantic search.
        Use this to get accurate policy information about returns, shipping, billing, etc.
        """
        policy_documents = policy_retriever.invoke(query)
        if not policy_documents:
            return "No relevant policy information found."
        policy_text = "\n\n---\n\n".join(document.page_content for document in policy_documents)
        return f"Relevant ShopSmart Policies:\n\n{policy_text}"

    @tool
    def calculate_refund(order_id: str, reason: str) -> str:
        """Calculate the refund amount for an order based on the return reason.
        Defective items get full refund including shipping. Other returns exclude shipping.
        """
        if order_id not in orders_by_id:
            return f"Error: Order {order_id} not found."
        order_total = orders_by_id[order_id]["total"]
        is_defective = any(word in reason.lower() for word in DEFECT_WORDS)

        if is_defective:
            refund_amount = order_total
            refund_type = "full (defective/damaged item)"
        else:
            shipping_cost = 0.0 if order_total > 50 else 5.99
            refund_amount = order_total - shipping_cost
            refund_type = "partial (shipping costs excluded)"

        return json.dumps({
            "order_id": order_id,
            "order_total": order_total,
            "refund_amount": round(refund_amount, 2),
            "refund_type": refund_type,
            "reason": reason,
            "processing_time": "5-7 business days",
        }, indent=2)

    @tool
    def check_billing_status(customer_id: str) -> str:
        """Check recent billing and payment information for a customer.
        Returns summary of recent orders and their payment status.
        """
        if customer_id not in customer_orders:
            return f"No billing records found for customer {customer_id}."
        recent_orders = sorted(
            customer_orders[customer_id], key=lambda order: order["order_date"], reverse=True
        )[:5]
        billing_records = [
            {
                "order_id": order["order_id"],
                "order_date": order["order_date"][:10],
                "total": order["total"],
                "status": order["status"],
                "payment_status": "charged" if order["status"] != "cancelled" else "refunded",
            }
            for order in recent_orders
        ]
        return json.dumps({
            "customer_id": customer_id,
            "recent_billing": billing_records,
            "total_recent_charges": sum(
                record["total"] for record in billing_records if record["payment_status"] == "charged"
            ),
        }, indent=2)

    @tool
    def escalate_to_manager(reason: str) -> str:
        """Flag a ticket for escalation to a human support manager.
        Use when the issue is beyond automated handling capabilities.
        """
        return json.dumps({
            "escalation_id": f"ESC-{uuid.uuid4().hex[:8].upper()}",
            "status": "escalated",
            "reason": reason,
            "message": "Ticket has been flagged for human manager review. Expected response within 2 hours.",
        }, indent=2)

    all_tools = [
        lookup_customer, lookup_order, search_orders_by_customer, check_return_eligibility,
        lookup_product, search_products, policy_lookup, calculate_refund,
        check_billing_status, escalate_to_manager,
    ]
    return {support_tool.name: support_tool for support_tool in all_tools}
