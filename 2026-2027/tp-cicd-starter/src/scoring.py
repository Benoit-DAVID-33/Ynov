"""Calcul d'un score de churn à partir de règles métier simples.

Le score est une régression logistique dont les coefficients ont été fixés
à la main : c'est volontairement simple, l'objet du TP est le pipeline.
"""

import math

CONTRACT_EFFECT = {
    "monthly": 0.9,
    "yearly": -0.4,
    "two_years": -1.1,
}


def churn_score(
    tenure_months: int,
    monthly_charges: float,
    nb_complaints: int,
    contract: str,
) -> float:
    """Retourne la probabilité de résiliation, entre 0 et 1."""
    if contract not in CONTRACT_EFFECT:
        raise ValueError(f"Type de contrat inconnu : {contract}")
    if tenure_months < 0 or monthly_charges < 0 or nb_complaints < 0:
        raise ValueError("Les valeurs doivent être positives ou nulles")

    z = (
        -1.0
        - 0.035 * tenure_months
        + 0.018 * monthly_charges
        + 0.55 * nb_complaints
        + CONTRACT_EFFECT[contract]
    )
    return 1.0 / (1.0 + math.exp(-z))


def risk_level(probability: float) -> str:
    """Classe une probabilité en niveau de risque : low, medium ou high."""
    if not 0.0 <= probability <= 1.0:
        raise ValueError("La probabilité doit être comprise entre 0 et 1")
    # Règle métier : high au-delà de 0.7, medium au-delà de 0.4, low sinon.
    if probability > 0.4:
        return "medium"
    if probability > 0.7:
        return "high"
    return "low"
