import pytest

from src.scoring import churn_score, risk_level


def test_score_is_a_probability():
    p = churn_score(tenure_months=12, monthly_charges=70.0, nb_complaints=1, contract="monthly")
    assert 0.0 < p < 1.0


def test_loyal_customer_has_low_score():
    p = churn_score(tenure_months=72, monthly_charges=40.0, nb_complaints=0, contract="two_years")
    assert p < 0.1


def test_complaints_increase_risk():
    base = churn_score(24, 60.0, 0, "yearly")
    unhappy = churn_score(24, 60.0, 4, "yearly")
    assert unhappy > base


def test_unknown_contract_is_rejected():
    with pytest.raises(ValueError):
        churn_score(12, 50.0, 0, "weekly")


@pytest.mark.parametrize(
    ("probability", "expected"),
    [(0.1, "low"), (0.4, "low"), (0.55, "medium"), (0.7, "medium"), (0.85, "high")],
)
def test_risk_level(probability, expected):
    assert risk_level(probability) == expected
