import contextlib

import pytest

from checkout_app.domain.money import MAX_PERCENT_VALUE, MIN_PERCENT_VALUE, Money, Percent

INVALID_PERCENT_ERROR_MESSAGE = f"Percent must be within {MIN_PERCENT_VALUE}..{MAX_PERCENT_VALUE}"


@pytest.mark.parametrize("negative_value", [-1, -50, -100, -10_000])
def test_money__negative_value(negative_value: int):
    with pytest.raises(ValueError, match=f"Money cannot be negative: {negative_value}"):
        Money(negative_value)


@pytest.mark.parametrize(
    ("money_value", "percent_value", "expected_money_value"),
    [
        (999, 15, 149),
        (55, 100, 55),
        (73, 1, 0),
        (150, 33, 49),
    ],
)
def test_money__percent_calculation(money_value: int, percent_value: int, expected_money_value: int):
    assert Money(money_value).percent(percent_value) == Money(expected_money_value)


def test_money__negative_subtract_result():
    with pytest.raises(ValueError, match="Money cannot be negative:"):
        Money(5) - Money(6)


def test_money__hash_checks():
    money_1, money_2 = Money(5), Money(5)
    assert money_1 == money_2
    assert hash(money_1) == hash(money_2)
    assert len({money_1, money_2}) == 1


def test_money__switch_arguments_not_change_result():
    m = Money(5)
    assert 3 * m == m * 3 == Money(15)


def test_money__add_and_sort():
    assert Money(5) + Money(7) == Money(12)
    assert sorted([Money(3), Money.zero(), Money(2)]) == [Money.zero(), Money(2), Money(3)]
    assert min(Money(3), Money(2)) == Money(2)


@pytest.mark.parametrize(
    ("percent_value", "expected_exception"),
    [
        (-5, pytest.raises(ValueError, match=INVALID_PERCENT_ERROR_MESSAGE)),
        (0, pytest.raises(ValueError, match=INVALID_PERCENT_ERROR_MESSAGE)),
        (1, contextlib.nullcontext()),
        (15, contextlib.nullcontext()),
        (73, contextlib.nullcontext()),
        (100, contextlib.nullcontext()),
        (101, pytest.raises(ValueError, match=INVALID_PERCENT_ERROR_MESSAGE)),
        (123, pytest.raises(ValueError, match=INVALID_PERCENT_ERROR_MESSAGE)),
    ],
)
def test_percent__values_checks(percent_value: int, expected_exception):
    with expected_exception:
        Percent(percent_value)


@pytest.mark.parametrize(
    ("money_value", "percent_value", "expected_money_value"),
    [
        (999, 15, 149),
        (55, 100, 55),
        (73, 1, 0),
        (150, 33, 49),
    ],
)
def test_percent__money_calculation(money_value: int, percent_value: int, expected_money_value: int):
    assert Percent(percent_value).of(Money(money_value)) == Money(expected_money_value)
