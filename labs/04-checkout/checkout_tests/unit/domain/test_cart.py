"""
Порядок первого появления (A, B, A → A, B).
Ровно 10 после объединения проходит, 11 → QuantityLimitExceededError с данными sku и quantity.
"""

import pytest

from checkout_app.domain.errors import QuantityLimitExceededError
from checkout_app.domain.order import MAX_CART_ITEM_QUANTITY, CartItem, merge_cart


def test_cart_merge():
    items = [
        CartItem(sku="SKU01", quantity=5),
        CartItem(sku="SKU03", quantity=1),
        CartItem(sku="SKU02", quantity=7),
        CartItem(sku="SKU03", quantity=2),
        CartItem(sku="SKU01", quantity=5),
    ]
    merged_cart = merge_cart(items)
    assert len(merged_cart) == 3
    assert merged_cart[0].sku == "SKU01"
    assert merged_cart[0].quantity == 10
    assert merged_cart[1].sku == "SKU03"
    assert merged_cart[1].quantity == 3
    assert merged_cart[2].sku == "SKU02"
    assert merged_cart[2].quantity == 7


def test_cart_merge__limit_exceeded():
    items = [
        CartItem(sku="SKU01", quantity=5),
        CartItem(sku="SKU02", quantity=7),
        CartItem(sku="SKU03", quantity=4),
        CartItem(sku="SKU01", quantity=10),
        CartItem(sku="SKU05", quantity=3),
    ]
    with pytest.raises(QuantityLimitExceededError) as err:
        merge_cart(items)

    assert err.value.sku == "SKU01"
    assert err.value.quantity == 15
    assert err.value.limit == MAX_CART_ITEM_QUANTITY
