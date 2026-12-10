"""Génère models/churn/1/model.onnx pour le bonus Triton.

Entraîne une régression logistique sur des clients synthétiques dont le label
est tiré du score métier de src/scoring.py, puis l'exporte au format ONNX.

Usage (depuis la racine du dépôt) :
    pip install scikit-learn skl2onnx onnxruntime numpy
    python tools/make_onnx_model.py

Entrée du modèle : tenseur FP32 "input" de forme [N, 4], colonnes dans l'ordre
tenure_months, monthly_charges, nb_complaints, contract_code
(monthly = 0, yearly = 1, two_years = 2).
Sorties : "label" (INT64, [N]) et "probabilities" (FP32, [N, 2]).
"""

import sys
from pathlib import Path

import numpy as np
from skl2onnx import convert_sklearn
from skl2onnx.common.data_types import FloatTensorType
from sklearn.linear_model import LogisticRegression

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.scoring import churn_score  # noqa: E402

CONTRACTS = ["monthly", "yearly", "two_years"]


def make_dataset(n: int = 5000, seed: int = 42) -> tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(seed)
    tenure = rng.integers(0, 73, n)
    charges = rng.uniform(20, 120, n).round(2)
    complaints = rng.poisson(0.8, n)
    contract = rng.integers(0, 3, n)
    p = np.array(
        [
            churn_score(int(t), float(c), int(k), CONTRACTS[int(ct)])
            for t, c, k, ct in zip(tenure, charges, complaints, contract, strict=True)
        ]
    )
    y = (rng.uniform(size=n) < p).astype(np.int64)
    X = np.column_stack([tenure, charges, complaints, contract]).astype(np.float32)
    return X, y


def main() -> None:
    X, y = make_dataset()
    model = LogisticRegression(max_iter=1000).fit(X, y)

    onnx_model = convert_sklearn(
        model,
        initial_types=[("input", FloatTensorType([None, 4]))],
        options={id(model): {"zipmap": False}},
        target_opset=17,
    )

    # Contrôle : ONNX et scikit-learn doivent donner les mêmes probabilités.
    import onnxruntime as ort

    session = ort.InferenceSession(onnx_model.SerializeToString())
    onnx_proba = session.run(["probabilities"], {"input": X[:200]})[0]
    if not np.allclose(onnx_proba, model.predict_proba(X[:200]), atol=1e-5):
        raise SystemExit("Écart entre scikit-learn et ONNX : export refusé")

    out = ROOT / "models" / "churn" / "1" / "model.onnx"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(onnx_model.SerializeToString())
    print(f"Modèle écrit dans {out.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
