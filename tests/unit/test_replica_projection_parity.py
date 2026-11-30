"""Every transaction method the outbox consumer calls must exist in both projection sinks.

A missing method is not a connectivity problem: the handler fails with AttributeError and the
dispatcher records it as a permanent error, so the event never reaches that database.
"""

from __future__ import annotations

import ast
import inspect

from medicalbooking.modules.replica.application import projection_consumer
from medicalbooking.modules.replica.infrastructure.mongo_projection import _MongoTransaction
from medicalbooking.modules.replica.infrastructure.supabase_projection import _Transaction


def _consumer_transaction_calls() -> set[str]:
    tree = ast.parse(inspect.getsource(projection_consumer))
    return {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "tx"
    }


def test_the_consumer_uses_some_transaction_methods() -> None:
    assert len(_consumer_transaction_calls()) >= 20


def test_every_method_the_consumer_calls_exists_in_the_mongo_transaction() -> None:
    missing = sorted(
        name for name in _consumer_transaction_calls() if not hasattr(_MongoTransaction, name)
    )
    assert missing == []


def test_every_method_the_consumer_calls_exists_in_the_supabase_transaction() -> None:
    missing = sorted(
        name for name in _consumer_transaction_calls() if not hasattr(_Transaction, name)
    )
    assert missing == []
