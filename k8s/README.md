# Kubernetes (bonus): Minikube

`nvda.yaml` deploys the service on Minikube.

| Object | Role |
|---|---|
| `nvda-agent` Deployment (1 replica, `Recreate`) | The single writer. It polls the instructor API, decides, submits and retrains. |
| `nvda-api` Deployment (`AGENT_ROLE=reader`) | Read-only API replicas. They serve the writer's state from the shared volume and never poll or submit, so they can be scaled freely. |
| `nvda-state` PVC | SQLite state, model registry and evidence. It survives pod restarts and scale-to-zero. |
| `nvda-config` ConfigMap, optional `nvda-secrets` Secret | Environment variables. The Secret is created from `.env` and is never committed. |

Probes:
- `startupProbe` on `/health`. The first boot trains the initial model.
- `livenessProbe` on `/health`.
- `readinessProbe` on `/ready`. For the writer this means model loaded, config valid and agent heartbeat fresh. For a reader it means a promoted model exists.

Why the writer is never scaled above 1: the README contract is one decision per `(session_id, event_id)`. A second writer would be a second submitter. Scaling therefore happens on the read-only API, and the writer only goes 1 → 0 → 1 (maintenance stop, then resume from the volume with the same model).

```sh
minikube start --driver=docker
kubectl apply -f k8s/nvda.yaml
kubectl -n nvda rollout status deploy/nvda-agent
kubectl -n nvda scale deploy/nvda-api --replicas=3
# replay: kubectl -n nvda create secret generic nvda-secrets --from-env-file=.env  (then switch DATA_MODE in the ConfigMap)
```

Verification: `.github/workflows/k8s.yml` runs exactly this on a Minikube cluster in GitHub Actions, using an image built from the same commit. It checks the probes, scales `nvda-api` from 1 to 3 to 1, and scales the writer from 1 to 0 to 1 with the same model version afterwards. The output is in `evidence/k8s/`.

Minikube was not run on the development laptop: its network pulled the 500 MB Minikube base image at about 20 KB/s.
