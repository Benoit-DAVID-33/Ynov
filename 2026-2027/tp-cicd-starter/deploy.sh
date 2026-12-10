#!/usr/bin/env bash
# Déploie l'image Docker de l'API, puis vérifie qu'elle répond.
# Si elle ne répond pas, on remet l'image précédente.
#
# Usage : ./deploy.sh <image> [environnement]
# Variables : DEPLOY_HOST (serveur, ou "local"), DEPLOY_USER, DEPLOY_PORT (8000 par défaut)
set -euo pipefail

IMAGE="${1:?Usage: deploy.sh <image> [environnement]}"
ENVIRONMENT="${2:-staging}"
CONTAINER="churn-api-${ENVIRONMENT}"
PORT="${DEPLOY_PORT:-8000}"
: "${DEPLOY_HOST:?DEPLOY_HOST manquant}"

# Lance une commande sur le serveur (ou en local si DEPLOY_HOST=local)
remote() {
  if [ "$DEPLOY_HOST" = "local" ]; then
    "$@"
  else
    ssh "${DEPLOY_USER:?DEPLOY_USER manquant}@${DEPLOY_HOST}" "$@"
  fi
}

echo "Déploiement de $IMAGE sur $DEPLOY_HOST ($ENVIRONMENT, port $PORT)"

# Connexion au registry GitLab depuis le serveur (seulement dans la CI)
if [ -n "${CI_REGISTRY:-}" ]; then
  echo "$CI_REGISTRY_PASSWORD" | remote docker login -u "$CI_REGISTRY_USER" --password-stdin "$CI_REGISTRY"
fi

remote bash -s -- "$IMAGE" "$CONTAINER" "$PORT" <<'EOF'
set -euo pipefail
IMAGE="$1"; CONTAINER="$2"; PORT="$3"

docker pull "$IMAGE"

# On note l'image en place pour pouvoir revenir en arrière
PREVIOUS=$(docker inspect --format '{{.Config.Image}}' "$CONTAINER" 2>/dev/null || true)

docker rm -f "$CONTAINER" >/dev/null 2>&1 || true
docker run -d --name "$CONTAINER" --restart unless-stopped -p "$PORT:8000" "$IMAGE"

for i in $(seq 1 15); do
  if curl -fs "http://localhost:$PORT/health" >/dev/null; then
    echo "OK : $IMAGE répond sur le port $PORT"
    exit 0
  fi
  sleep 2
done

echo "ÉCHEC : l'API ne répond pas, retour à l'image précédente" >&2
docker logs --tail 50 "$CONTAINER" >&2 || true
docker rm -f "$CONTAINER" >/dev/null 2>&1 || true
if [ -n "$PREVIOUS" ]; then
  docker run -d --name "$CONTAINER" --restart unless-stopped -p "$PORT:8000" "$PREVIOUS"
fi
exit 1
EOF