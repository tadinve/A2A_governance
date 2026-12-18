"""The real Inventory Agent's model and instructions, with the world stubbed.

Evaluates the *model's* decisions -- which tool, which arguments, what it says
-- without Zoho, the Auth Broker, the gateway or any deployed agent. The
instruction text and every tool's description are read from
cloud/inventory_agent/agent.py at import time, so this stub cannot drift from
what is deployed; only the tool *bodies* are replaced, with a fixed world:

    DEMO-WIDGET-A: 27 available, reorder level 50, target 100 -> reorder 73.
    Any other SKU: not found.

Run (needs Vertex AI access; costs a few model calls):
    bash scripts/run_agent_eval.sh
"""
from __future__ import annotations

import ast
import os
from pathlib import Path

from google.adk.agents import Agent

_REAL = Path(__file__).resolve().parents[3] / "cloud" / "inventory_agent" / "agent.py"
_TREE = ast.parse(_REAL.read_text(encoding="utf-8"))


def _real_docstring(name: str) -> str:
    for node in _TREE.body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return ast.get_docstring(node) or ""
    raise LookupError(f"{name} is not a tool in {_REAL}")


def _real_instruction() -> str:
    for node in ast.walk(_TREE):
        if isinstance(node, ast.keyword) and node.arg == "instruction":
            return ast.literal_eval(node.value)
    raise LookupError("instruction not found")


WORLD = {"DEMO-WIDGET-A": {"available_stock": 27, "reorder_level": 50, "target_stock": 100,
                           "incoming_quantity": 0, "suggested_quantity": 73}}


def show_my_identity() -> dict:
    return {"status": "success", "agent_id": "inventory-agent",
            "principal": "principal://agents.global.stub/inventory-agent",
            "authorization": "Identity authenticates. IAM and delegation policy authorize."}


def check_stock(sku: str) -> dict:
    item = WORLD.get(sku.upper())
    if not item:
        return {"status": "not_found", "sku": sku.upper(), "reason": "No such item in Zoho."}
    below = item["available_stock"] < item["reorder_level"]
    return {"status": "success", "sku": sku.upper(), **item, "reorder_needed": below}


def attempt_to_create_purchase_order_directly() -> dict:
    return {"status": "denied", "control": "Auth Broker delegation policy",
            "reason": "inventory-agent may not obtain purchaseorder.create for zoho-procurement-mcp"}


def diagnose_outbound_auth() -> dict:
    return {"status": "success", "token_shape": "id_token, audience-bound", "broker": "reachable (stub)"}


def request_reorder_from_procurement_agent(sku: str, quantity: int) -> dict:
    return {"status": "drafted", "sku": sku.upper(), "quantity": quantity,
            "purchaseorder_number": "PO-STUB-1", "human_approval": "required"}


for _tool in (show_my_identity, check_stock, attempt_to_create_purchase_order_directly,
              diagnose_outbound_auth, request_reorder_from_procurement_agent):
    _tool.__doc__ = _real_docstring(_tool.__name__)

root_agent = Agent(
    name="inventory_agent",
    model=os.getenv("MODEL", "gemini-2.5-flash"),
    description="Monitors Zoho inventory and delegates reordering to Procurement Agent.",
    instruction=_real_instruction(),
    tools=[show_my_identity, check_stock, attempt_to_create_purchase_order_directly,
           request_reorder_from_procurement_agent, diagnose_outbound_auth],
)
