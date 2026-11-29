"""
Loads the four JSON data files into lookup dictionaries (notebook Section 4).

The data is read-only, so it is loaded once at start-up and kept in memory.
"""

import json
from pathlib import Path

from backend.settings import ProjectSettings, resolve_project_path


def read_json_file(file_path: Path) -> list[dict]:
    with open(file_path, "r", encoding="utf-8") as json_file:
        return json.load(json_file)


def build_customer_orders_index(orders_list: list[dict]) -> dict[str, list[dict]]:
    """Reverse index: customer_id -> list of that customer's orders."""
    customer_orders: dict[str, list[dict]] = {}
    for order in orders_list:
        customer_orders.setdefault(order["customer_id"], []).append(order)
    return customer_orders


def load_data_store(settings: ProjectSettings) -> dict:
    """Load customers, orders, products and tickets into one dictionary.

    Keys of the returned dictionary:
        customers        customer_id -> customer record
        orders           order_id    -> order record
        products         product_id  -> product record
        customer_orders  customer_id -> list of orders
        tickets          list of sample tickets (used by the evaluation script)
    """
    customers_list = read_json_file(resolve_project_path(settings.data_files.customers))
    orders_list = read_json_file(resolve_project_path(settings.data_files.orders))
    products_list = read_json_file(resolve_project_path(settings.data_files.products))
    tickets_list = read_json_file(resolve_project_path(settings.data_files.tickets))

    return {
        "customers": {customer["customer_id"]: customer for customer in customers_list},
        "orders": {order["order_id"]: order for order in orders_list},
        "products": {product["product_id"]: product for product in products_list},
        "customer_orders": build_customer_orders_index(orders_list),
        "tickets": tickets_list,
    }
