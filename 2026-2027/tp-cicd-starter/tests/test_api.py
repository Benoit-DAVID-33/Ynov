import json
from pathlib import Path

from fastapi.testclient import TestClient

from src.app import app

client = TestClient(app)
SAMPLE = json.loads((Path(__file__).parent / "sample.json").read_text())


def test_health():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_predict_returns_probability_and_risk():
    response = client.post("/predict", json=SAMPLE)
    assert response.status_code == 200
    body = response.json()
    assert 0.0 <= body["churn_probability"] <= 1.0
    assert body["risk"] in {"low", "medium", "high"}


def test_predict_rejects_negative_values():
    response = client.post("/predict", json={**SAMPLE, "monthly_charges": -5})
    assert response.status_code == 422
