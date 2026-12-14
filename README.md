# agentgateway demo: UI → agent → agentgateway → MCP tool

A small test bed for [agentgateway](https://agentgateway.dev) on minikube. A web UI talks to an agent, and the agent reaches its MCP tools **only** through agentgateway. Each component lives in its own folder, with its own Dockerfile, manifests and namespace, so you can install, update or remove it on its own.

![Architecture: browser, agent-ui, agent, agentgateway and mcp-tool namespaces inside minikube, with the Anthropic API outside](docs/architecture.svg)

## What happens when you click Ask

![Sequence: the UI calls the agent, the agent lists tools and calls them through agentgateway, and loops with Claude until it has an answer](docs/request-flow.svg)

The agent never knows where the tool runs: it only knows the gateway's address (`MCP_URL`). agentgateway decides where `/mcp` traffic goes, using the `HTTPRoute` and `AgentgatewayBackend` that ship with the tool.

## Repository layout

| Folder | What it is | Image | Namespace |
|---|---|---|---|
| [mcp-tool/](mcp-tool/) | MCP server with `get_weather` (demo data), `calculate`, `get_current_time`. Its [k8s/](mcp-tool/k8s/) folder also registers it with the gateway. | `mcp-tool:0.1.0` | `mcp-tool` |
| [agent/](agent/) | FastAPI agent: `/ask` (Claude + tools), `/tools` and `/call` (no LLM) | `agent:0.1.0` | `agent` |
| [ui/](ui/) | Web page plus a small proxy to the agent | `agent-ui:0.1.0` | `agent-ui` |
| [agentgateway/](agentgateway/) | The shared `Gateway`, only needed if your cluster doesn't have one | n/a | `agentgateway-system` |
| [docs/](docs/) | The diagrams above | n/a | n/a |

## Quick start

All commands run from the repository root. The kubectl context and minikube profile are both `llm-gateway`.

### 1. Install agentgateway (once)

```powershell
kubectl apply --server-side --force-conflicts -f https://github.com/kubernetes-sigs/gateway-api/releases/download/v1.7.0/standard-install.yaml
```

```powershell
helm upgrade -i agentgateway-crds oci://cr.agentgateway.dev/charts/agentgateway-crds --create-namespace --namespace agentgateway-system --version v1.8.1
```

```powershell
helm upgrade -i agentgateway oci://cr.agentgateway.dev/charts/agentgateway --namespace agentgateway-system --version v1.8.1 --wait
```

If `kubectl get gateway -n agentgateway-system` shows no `agentgateway-proxy`, create it:

```powershell
kubectl apply -f agentgateway/gateway.yaml
```

### 2. Install each component

Each component is one image build (straight into minikube, no registry) and one `kubectl apply`. The MCP tool needs step 1 first. Otherwise the order doesn't matter: the UI simply shows a component as unreachable until it's up.

```powershell
minikube -p llm-gateway image build -t mcp-tool:0.1.0 ./mcp-tool
```

```powershell
kubectl apply -f mcp-tool/k8s/
```

```powershell
minikube -p llm-gateway image build -t agent:0.1.0 ./agent
```

```powershell
kubectl apply -f agent/k8s/
```

```powershell
minikube -p llm-gateway image build -t agent-ui:0.1.0 ./ui
```

```powershell
kubectl apply -f ui/k8s/
```

### 3. Add your Anthropic API key (only for "Ask the agent")

```powershell
kubectl -n agent create secret generic anthropic-api-key --from-literal=ANTHROPIC_API_KEY=$env:ANTHROPIC_API_KEY
```

```powershell
kubectl -n agent rollout restart deploy/agent
```

### 4. Open the UI

```powershell
minikube -p llm-gateway service agent-ui -n agent-ui
```

This opens the page through a tunnel; keep the terminal open. Or port-forward and browse to http://localhost:8081:

```powershell
kubectl -n agent-ui port-forward svc/agent-ui 8081:80
```

## Using the UI

- **Status pills** (top right): whether the agent is up, whether it has an API key, and how many tools it sees **through the gateway**.
- **Ask the agent:** Claude answers, and the page lists every tool call it made through agentgateway.
- **Tools via agentgateway:** calls one tool directly through the gateway, with no LLM. It works without an API key, so it's the quickest gateway check.

To watch requests pass through the gateway while you click:

```powershell
kubectl -n agentgateway-system logs deploy/agentgateway-proxy -f
```

```powershell
kubectl -n mcp-tool logs deploy/mcp-tool -f
```

Each tool result includes `served_by`, the name of the pod that answered.

### Proving the gateway is required

[mcp-tool/k8s/optional/networkpolicy.yaml](mcp-tool/k8s/optional/networkpolicy.yaml) lets only the `agentgateway-system` namespace reach `mcp-tool`. With it applied, a direct call from the agent pod to `http://mcp-tool.mcp-tool:8000/mcp` times out, while calls through the gateway still work. minikube's default network plugin ignores NetworkPolicy, so this needs a cluster started with one that enforces it (`minikube start -p <profile> --cni=calico`).

## Updating or removing a component

- **Update:** after a code change, bump the image tag (for example `0.1.1`) in both the build command and that component's `k8s/10-*.yaml`, then build and apply again. Reusing the same tag keeps the old image.
- **Remove:** deleting a folder's manifests removes only that component and its namespace:

```powershell
kubectl delete -f ui/k8s/
```

## Configuration

| Component | Variable | Default | Purpose |
|---|---|---|---|
| agent | `MCP_URL` | `http://agentgateway-proxy.agentgateway-system.svc.cluster.local/mcp` | Where MCP traffic goes. Keep it pointed at the gateway. |
| agent | `ANTHROPIC_API_KEY` | Secret `anthropic-api-key` | Needed only for `/ask` |
| agent | `ANTHROPIC_MODEL` | `claude-opus-5-5` | Model used by `/ask` |
| agent | `AGENT_EFFORT` | `medium` | How hard the model thinks: `low` … `max` |
| agent | `AGENT_MAX_STEPS` | `10` | Cap on model ↔ tool rounds per question |
| agent | `ANTHROPIC_BASE_URL` | unset | Optional: route LLM traffic through agentgateway too, once you add an Anthropic route |
| ui | `AGENT_URL` | `http://agent.agent.svc.cluster.local:8080` | Agent Service the UI calls |
| ui | `AGENT_TIMEOUT_SECONDS` | `300` | How long the UI waits for an answer |

Set these in [agent/k8s/10-agent.yaml](agent/k8s/10-agent.yaml) and [ui/k8s/10-ui.yaml](ui/k8s/10-ui.yaml).

## Testing without the UI

```powershell
kubectl -n agent port-forward svc/agent 8080:8080
```

```powershell
Invoke-RestMethod http://localhost:8080/tools | ConvertTo-Json -Depth 6
```

```powershell
Invoke-RestMethod -Method Post http://localhost:8080/ask -ContentType 'application/json' -Body '{"question":"What is the weather in Paris, and what is 17 times 23?"}' | ConvertTo-Json -Depth 6
```

Use the tool names `/tools` returns: agentgateway may prefix them when one backend has several targets.

## Running locally without Kubernetes

Use three terminals. There is no gateway outside the cluster, so locally the agent points straight at the tool.

```powershell
cd mcp-tool; python -m pip install -r requirements.txt; python server.py
```

```powershell
cd agent; python -m pip install -r requirements.txt; $env:MCP_URL='http://127.0.0.1:8000/mcp'; uvicorn agent:app --port 8080
```

```powershell
cd ui; python -m pip install -r requirements.txt; $env:AGENT_URL='http://127.0.0.1:8080'; uvicorn app:app --port 8081
```

## Troubleshooting

| Symptom | Likely cause and check |
|---|---|
| Tools pill says "gateway error" (or `/tools` returns 502) | The gateway isn't routing. `kubectl -n mcp-tool describe httproute mcp` should show `Accepted` with resolved refs. Also check `kubectl -n mcp-tool describe agentgatewaybackend mcp-tools`. |
| Backend finds no target | The selector only picks up Service ports with `appProtocol: agentgateway.dev/mcp` (or `agentgateway.dev/mcp-sse` for SSE) and the label `mcp-server: "true"`. Both are set in [mcp-tool/k8s/10-mcp-tool.yaml](mcp-tool/k8s/10-mcp-tool.yaml). |
| Agent pill says "unreachable" | The agent isn't installed or ready: `kubectl -n agent get pods` |
| `no matches for kind AgentgatewayBackend` when applying `mcp-tool/k8s/` | Install agentgateway first (step 1). |
| Pods stuck in `ErrImageNeverPull` / `ImagePullBackOff` | The image was built into a different minikube profile. Rebuild with `-p llm-gateway`. |
