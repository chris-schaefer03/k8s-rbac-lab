.PHONY: setup up test agent audit down llm-up llm-agent llm-down

VENV := .venv
PYTHON := $(VENV)/bin/python
OLLAMA_IMAGE := ollama/ollama:0.40.19
MODEL := qwen3:4b

setup:
	python3 -m venv $(VENV)
	$(VENV)/bin/pip install --quiet -r scripts/requirements.txt

up:
	kind create cluster --config kind-config.yaml
	kubectl wait --for=condition=Ready node --all --timeout=120s
	docker build -t rbac-agent:0.1 agent/
	kind load docker-image rbac-agent:0.1 --name rbac-lab
	kubectl apply -f manifests/
	kubectl rollout status deployment/nginx -n team-a --timeout=120s

test:
	$(PYTHON) scripts/test_rbac.py

agent:
	kubectl delete pod agent -n team-a --ignore-not-found
	kubectl apply -f manifests/05-agent-pod.yaml
	kubectl wait --for=jsonpath='{.status.phase}'=Succeeded pod/agent -n team-a --timeout=120s
	kubectl logs agent -n team-a

audit:
	./scripts/show-audit.sh

llm-up:
	docker start ollama 2>/dev/null || docker run -d --name ollama --network kind -v ollama:/root/.ollama $(OLLAMA_IMAGE)
	until docker exec ollama ollama list >/dev/null 2>&1; do sleep 1; done
	docker exec ollama ollama pull $(MODEL)

llm-agent:
	docker exec ollama ollama list >/dev/null
	docker build -t rbac-llm-agent:0.1 llm-agent/
	kind load docker-image rbac-llm-agent:0.1 --name rbac-lab
	kubectl delete pod llm-agent -n team-a --ignore-not-found
	kubectl apply -f llm-agent/pod.yaml
	while [ "$$(kubectl get pod llm-agent -n team-a -o jsonpath='{.status.phase}')" = Pending ]; do sleep 1; done
	kubectl logs -f llm-agent -n team-a

llm-down:
	docker rm -f ollama

down:
	kind delete cluster --name rbac-lab
