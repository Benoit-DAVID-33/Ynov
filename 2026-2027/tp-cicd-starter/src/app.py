"""API de scoring de churn."""

import os
from typing import Literal

from fastapi import FastAPI
from pydantic import BaseModel, Field

from src.scoring import churn_score, risk_level

APP_VERSION = os.getenv("APP_VERSION", "dev")

app = FastAPI(title="Churn API", version=APP_VERSION)


class Customer(BaseModel):
    tenure_months: int = Field(ge=0, le=600, description="Ancienneté en mois")
    monthly_charges: float = Field(ge=0, description="Facture mensuelle en euros")
    nb_complaints: int = Field(ge=0, description="Réclamations sur 12 mois")
    contract: Literal["monthly", "yearly", "two_years"]


class Prediction(BaseModel):
    churn_probability: float
    risk: Literal["low", "medium", "high"]


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/version")
def version() -> dict:
    return {"version": APP_VERSION}


@app.post("/predict", response_model=Prediction)
def predict(customer: Customer) -> Prediction:
    probability = churn_score(
        customer.tenure_months,
        customer.monthly_charges,
        customer.nb_complaints,
        customer.contract,
    )
    return Prediction(churn_probability=round(probability, 4), risk=risk_level(probability))
