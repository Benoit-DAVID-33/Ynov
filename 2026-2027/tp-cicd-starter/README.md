# Churn API – dépôt de départ du TP CI/CD

Petite API FastAPI qui estime la probabilité qu'un client résilie son abonnement.
Le code est volontairement simple : l'objet du TP est le pipeline GitLab CI.

## Lancer en local

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt

ruff check src tests          # lint
pytest                        # tests (un test échoue au départ : à corriger)
uvicorn src.app:app --reload  # API sur http://127.0.0.1:8000/docs
```

Requête d'exemple :

```bash
curl -X POST http://127.0.0.1:8000/predict \
  -H "Content-Type: application/json" -d @tests/sample.json
```

## Avec Docker

```bash
docker build -t churn-api --build-arg APP_VERSION=local .
docker run --rm -p 8000:8000 churn-api
curl http://127.0.0.1:8000/health
```

## Bonus Triton

`models/churn/` est un dépôt de modèles Triton. Si `models/churn/1/model.onnx`
est absent, générez-le :

```bash
pip install scikit-learn skl2onnx onnxruntime numpy
python tools/make_onnx_model.py
```

Puis servez-le :

```bash
docker run --rm -p 8000:8000 -v $PWD/models:/models \
  nvcr.io/nvidia/tritonserver:<AA.MM>-py3 tritonserver --model-repository=/models
curl -X POST http://127.0.0.1:8000/v2/models/churn/infer -d @tests/triton_request.json
```

## À écrire pendant le TP

- `.gitlab-ci.yml` : le pipeline complet.
- `deploy.sh` (facultatif) : si vous voulez isoler la logique de déploiement.
- Une section « Pipeline » dans ce README qui explique vos choix.

## Pipeline

`lint` → `test` → `build` → `smoke` → `release` → `deploy`

| Étape | Ce qu'elle fait |
|---|---|
| `lint` | `ruff check` avec les règles de `pyproject.toml` |
| `test` | `pytest` avec couverture ; rapports JUnit et Cobertura visibles dans la merge request |
| `build` | Construit l'image Docker (`APP_VERSION` = SHA du commit) et la pousse dans le registry GitLab |
| `smoke` | Démarre l'image construite et appelle `/health`, `/version` et `/predict` |
| `release` | Ajoute à l'image testée le tag `latest` (sur `main`) ou le tag de version (sur un tag git) |
| `deploy` | Lance `deploy.sh` : staging automatique sur `main`, production manuelle sur un tag git |

Choix :

- **Une seule image du build au déploiement.** Elle est identifiée par le SHA du commit, et c'est elle qui est testée, puis taguée, puis déployée, sans être reconstruite.
- **Le smoke test vérifie l'image, pas seulement le code.** Il attrape les erreurs du `Dockerfile` que `pytest` ne voit pas.
- **Les étapes vont du plus rapide au plus lent.** Une erreur de lint arrête le pipeline avant le build Docker.
- **Le cache pip** (`.cache/pip`) dépend des fichiers `requirements*.txt`.
- **`deploy.sh` regroupe la logique de déploiement.** Il récupère l'image sur le serveur en SSH, remplace le conteneur et vérifie `/health`. Si l'API ne répond pas, il remet l'image précédente. On peut le lancer hors CI :
  `DEPLOY_HOST=local bash deploy.sh churn-api local`.
- **Variables CI à définir :** `DEPLOY_HOST`, `DEPLOY_USER`, `SSH_PRIVATE_KEY` (protégée) et `SSH_KNOWN_HOSTS`.
