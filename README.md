# agentgateway demo: UI → agent → agentgateway → MCP tool

A small test bed for [agentgateway](https://agentgateway.dev) on minikube. A web UI talks to an agent, and the agent reaches its MCP tools **only** through agentgateway. Each component lives in its own folder, with its own Dockerfile, manifests and namespace, so you can install, update or remove it on its own.

![Architecture: browser, agent-ui, agent, agentgateway and mcp-tool namespaces inside minikube, with the OpenAI API outside](docs/architecture.svg)

## What happens when you click Ask

![Sequence: the UI calls the agent, the agent lists tools and calls them through agentgateway, and loops with the OpenAI model until it has an answer](docs/request-flow.svg)

The agent never knows where the tool runs: it only knows the gateway's address (`MCP_URL`). agentgateway decides where `/mcp` traffic goes, using the `HTTPRoute` and `AgentgatewayBackend` that ship with the tool.

## Repository layout

| Folder | What it is | Image | Namespace |
|---|---|---|---|
| [mcp-tool/](mcp-tool/) | MCP server with `get_weather` (demo data), `calculate`, `get_current_time`. Its [k8s/](mcp-tool/k8s/) folder also registers it with the gateway. | `mcp-tool:0.1.0` | `mcp-tool` |
| [agent/](agent/) | FastAPI agent: `/ask` (OpenAI `gpt-6-luna` + tools), `/tools` and `/call` (no LLM) | `agent:0.2.0` | `agent` |
| [ui/](ui/) | Web page plus a small proxy to the agent | `agent-ui:0.1.0` | `agent-ui` |
| [agentgateway/](agentgateway/) | The shared `Gateway`, only needed if your cluster doesn't have one | n/a | `agentgateway-system` |
| [docs/](docs/) | The diagrams above | n/a | n/a |

## Quick start

All commands run from the repository root. The kubectl context and minikube profile are both `llm-gateway`.

**Tested environment:** minikube v1.37.0, profile **`llm-gateway`**: 3 nodes (`llm-gateway`, `llm-gateway-m02`, `llm-gateway-m03`), Docker driver, Kubernetes v1.34.0, on a Windows host. The UI deployment in [Deploying the UI](#deploying-the-ui-step-by-step) was run and verified on this cluster.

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

> **Always build with `--all`.** The `llm-gateway` cluster has three nodes (`llm-gateway`, `llm-gateway-m02`, `llm-gateway-m03`). Without `--all`, `minikube image build` puts the image on only one node, and a pod scheduled on another node can't start. The manifests use `imagePullPolicy: Never`, so a missing image shows up as `ErrImageNeverPull` instead of a failed pull from Docker Hub. Check which nodes have an image with `kubectl get nodes` and `minikube -p llm-gateway ssh -n <node> -- docker images <image>`.

```powershell
minikube -p llm-gateway image build --all -t mcp-tool:0.1.0 ./mcp-tool
```

```powershell
kubectl apply -f mcp-tool/k8s/
```

For the agent (including the OpenAI API key) and the UI, follow the step-by-step sections below:

- [Deploying the agent](#deploying-the-agent-step-by-step)
- [Deploying the UI](#deploying-the-ui-step-by-step)

## Deploying the agent (step by step)

The agent is a separate component (folder [agent/](agent/), namespace `agent`, image `agent:0.2.0`). It can be installed before or after the other components. It sends all MCP traffic to agentgateway (`MCP_URL` in [agent/k8s/10-agent.yaml](agent/k8s/10-agent.yaml)) and calls the OpenAI Responses API for `/ask`, with model `gpt-6-luna` by default (`OPENAI_MODEL`).

> **Environment:** written for minikube profile **`llm-gateway`** (minikube v1.37.0, 3 nodes, Docker driver, Kubernetes v1.34.0). Pods in this cluster can reach `api.openai.com`, which `/ask` needs.

### Before you start

The cluster must be running, and kubectl must point at it:

```powershell
minikube -p llm-gateway status
```

```powershell
kubectl config use-context llm-gateway
```

Run everything from the repository root:

```powershell
cd C:\SourceCodes\llm_gateway
```

You also need an OpenAI API key for "Ask the agent", from an account with access to `gpt-6-luna`. Create one at [platform.openai.com/api-keys](https://platform.openai.com/api-keys). Everything else (`/healthz`, `/tools`, `/call`) works without a key.

### Step 1: Build the image on every node

```powershell
minikube -p llm-gateway image build --all -t agent:0.2.0 ./agent
```

### Step 2: Check every node has the image

Each of the three lines should end with `agent:0.2.0`:

```powershell
foreach ($n in "llm-gateway","llm-gateway-m02","llm-gateway-m03") { "$n : " + (minikube -p llm-gateway ssh -n $n -- docker images agent --format '{{.Repository}}:{{.Tag}}') }
```

### Step 3: Deploy

This creates the `agent` namespace, Deployment and ClusterIP Service from [agent/k8s/](agent/k8s/):

```powershell
kubectl apply -f agent/k8s/
```

### Step 4: Add your OpenAI API key

The key goes in a Secret named `openai-api-key` in the `agent` namespace. The Deployment reads it as `OPENAI_API_KEY`. First load the key into your terminal session. `Read-Host` keeps it out of your command history; paste the key when prompted:

```powershell
$env:OPENAI_API_KEY = Read-Host "OpenAI API key"
```

Create the Secret. The same command also replaces an existing key:

```powershell
kubectl -n agent create secret generic openai-api-key --from-literal=OPENAI_API_KEY=$env:OPENAI_API_KEY --dry-run=client -o yaml | kubectl apply -f -
```

Restart the agent so it picks the key up (a running pod only reads Secrets when it starts):

```powershell
kubectl -n agent rollout restart deploy/agent
```

Skip this step if you only want to test tools through the gateway. The agent runs without a key, and `/ask` explains that the key is missing.

### Step 5: Wait for the rollout

```powershell
kubectl -n agent rollout status deploy/agent
```

It should end with `deployment "agent" successfully rolled out`.

### Step 6: Check the pod and Service

```powershell
kubectl -n agent get pods,svc -o wide
```

Expect the pod to be `1/1 Running` (on any of the three nodes), and the `agent` Service to be `ClusterIP` on port `8080`.

### Step 7: Check the agent from inside its pod

```powershell
kubectl -n agent exec deploy/agent -- python -c "import urllib.request as u; print(u.urlopen('http://127.0.0.1:8080/healthz').read())"
```

This prints the agent's settings, for example:

```json
{"status":"ok","mcp_url":"http://agentgateway-proxy.agentgateway-system.svc.cluster.local/mcp","provider":"openai","model":"gpt-6-luna","llm_configured":true}
```

`llm_configured` is `true` once step 4 is done. It only checks that a key is present, not that it's valid.

### Step 8: Check the UI can reach the agent

If the UI is installed, this calls the agent through the UI's proxy:

```powershell
kubectl -n agent-ui exec deploy/agent-ui -- python -c "import urllib.request as u; print(u.urlopen('http://127.0.0.1:8080/api/healthz').read())"
```

It prints the same JSON as step 7. In the browser, the **agent** pill turns green and the **LLM** pill shows the model.

### What works at this stage

| Endpoint | Agent only | + agentgateway and mcp-tool |
|---|---|---|
| `/healthz` | works | works |
| `/tools`, `/call` (UI's "Tools via agentgateway") | 502: `agentgateway-proxy` doesn't exist yet | works |
| `/ask` (UI's "Ask the agent") | 502: it lists tools through the gateway before calling the model | works, with a valid key |

### Agent troubleshooting

| Symptom | Fix |
|---|---|
| `ErrImageNeverPull` | The image isn't on the pod's node. Repeat steps 1–2, then `kubectl -n agent rollout restart deploy/agent`. |
| `CrashLoopBackOff` | Read the error: `kubectl -n agent logs deploy/agent` |
| `llm_configured` is still `false` after step 4 | The pod started before the Secret existed. Run the `rollout restart` in step 4 again. |
| `/ask` returns 401 "OpenAI auth failed" | The key is wrong or revoked. Redo step 4 with a valid key. |
| `/ask` returns 502 "OpenAI model 'gpt-6-luna' not found or not available to this key" | The model name is wrong, or your OpenAI account has no access to it. Check `OPENAI_MODEL` in [agent/k8s/10-agent.yaml](agent/k8s/10-agent.yaml). |
| `/ask` returns 502 "Could not reach OpenAI API" | The cluster has no outbound internet access (or needs a proxy) |
| `/tools` returns 502 "Name or service not known" | agentgateway isn't installed: [Quick start step 1](#1-install-agentgateway-once) |
| `/tools` returns 502, but agentgateway is installed | The gateway has no route to the tool. See the gateway rows in [Troubleshooting](#troubleshooting). |

### Updating or removing the agent

After changing agent code, build a new tag on every node and point the Deployment at it:

```powershell
minikube -p llm-gateway image build --all -t agent:0.2.1 ./agent
```

```powershell
kubectl -n agent set image deploy/agent agent=agent:0.2.1
```

Also update the tag in [agent/k8s/10-agent.yaml](agent/k8s/10-agent.yaml). Removing the agent also deletes its namespace, **including the API key Secret** (redo step 4 after reinstalling):

```powershell
kubectl delete -f agent/k8s/
```

## Deploying the UI (step by step)

The UI is a separate component (folder [ui/](ui/), namespace `agent-ui`, image `agent-ui:0.1.0`), so it can be installed on its own, before or after the agent.

> **Tested on minikube, profile `llm-gateway`** (minikube v1.37.0, 3 nodes, Docker driver, Kubernetes v1.34.0). With these steps the `agent-ui` pod reached `1/1 Running`, and `/` and `/healthz` returned 200. `/api/healthz` returned 502 until the agent was deployed, which is expected.

### Before you start

The cluster must be running, and kubectl must point at it:

```powershell
minikube -p llm-gateway status
```

```powershell
kubectl config use-context llm-gateway
```

Run everything from the repository root:

```powershell
cd C:\SourceCodes\llm_gateway
```

### Step 1: Build the image on every node

`--all` matters: `llm-gateway` has three nodes, and the pod can be scheduled on any of them. The build skips `ui/.venv` and `ui/k8s/` (see [ui/.dockerignore](ui/.dockerignore)).

```powershell
minikube -p llm-gateway image build --all -t agent-ui:0.1.0 ./ui
```

### Step 2: Check every node has the image

Each of the three lines should end with `agent-ui:0.1.0`:

```powershell
foreach ($n in "llm-gateway","llm-gateway-m02","llm-gateway-m03") { "$n : " + (minikube -p llm-gateway ssh -n $n -- docker images agent-ui --format '{{.Repository}}:{{.Tag}}') }
```

### Step 3: Deploy

This creates the `agent-ui` namespace, Deployment and NodePort Service from [ui/k8s/](ui/k8s/):

```powershell
kubectl apply -f ui/k8s/
```

### Step 4: Wait for the rollout

```powershell
kubectl -n agent-ui rollout status deploy/agent-ui
```

It should end with `deployment "agent-ui" successfully rolled out`.

### Step 5: Check the pod and Service

```powershell
kubectl -n agent-ui get pods,svc -o wide
```

Expect the pod to be `1/1 Running` (on any of the three nodes), and the `agent-ui` Service to be `NodePort` with port `80:<nodePort>/TCP`.

### Step 6 (optional): Check the app from inside the pod

```powershell
kubectl -n agent-ui exec deploy/agent-ui -- python -c "import urllib.request as u; print(u.urlopen('http://127.0.0.1:8080/healthz').read())"
```

This prints `{"status":"ok","agent_url":"http://agent.agent.svc.cluster.local:8080"}`.

### Step 7: Open the UI

```powershell
minikube -p llm-gateway service agent-ui -n agent-ui
```

With the Docker driver on Windows this opens a tunnel and your browser; keep that terminal open while you use the page. Alternatively, port-forward and browse to http://localhost:8081:

```powershell
kubectl -n agent-ui port-forward svc/agent-ui 8081:80
```

### What you should see

| Installed so far | Status pills |
|---|---|
| UI only | **agent: unreachable**, **tools: gateway error**. Expected, because there's nothing behind the UI yet. |
| UI + agent | agent up. Tools stay in error until agentgateway and `mcp-tool` are installed. |
| Everything + API key | agent up, LLM shows the model, tools: 3 via gateway |

### UI troubleshooting

| Symptom | Fix |
|---|---|
| `ErrImageNeverPull` | The image isn't on the pod's node. Repeat steps 1–2, then `kubectl -n agent-ui rollout restart deploy/agent-ui`. |
| `ImagePullBackOff`, "pull access denied for agent-ui" | The Deployment was created from an older manifest (`imagePullPolicy: IfNotPresent`), and the image was missing on that node. Run steps 1–3 again. |
| `CrashLoopBackOff` | Read the error: `kubectl -n agent-ui logs deploy/agent-ui` |
| Pod stays `Pending` | `kubectl -n agent-ui describe pod -l app=agent-ui` and read the Events at the bottom. |
| Page loads, but every call fails with 502 | The UI can't reach `http://agent.agent.svc.cluster.local:8080`. Install the agent (`agent/k8s/`), or fix `AGENT_URL` in [ui/k8s/10-ui.yaml](ui/k8s/10-ui.yaml). |

### Updating or removing the UI

After changing UI code, build a new tag on every node and point the Deployment at it:

```powershell
minikube -p llm-gateway image build --all -t agent-ui:0.1.1 ./ui
```

```powershell
kubectl -n agent-ui set image deploy/agent-ui agent-ui=agent-ui:0.1.1
```

Also update the tag in [ui/k8s/10-ui.yaml](ui/k8s/10-ui.yaml), so the next `kubectl apply` doesn't switch back to the old one. To remove the UI and its namespace:

```powershell
kubectl delete -f ui/k8s/
```

## Using the UI

- **Status pills** (top right): whether the agent is up, whether it has an API key, and how many tools it sees **through the gateway**.
- **Ask the agent:** the OpenAI model answers, and the page lists every tool call it made through agentgateway.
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

- **Update:** after a code change, bump the image tag (for example `0.1.1`) in both the build command (still with `--all`) and that component's `k8s/10-*.yaml`, then build and apply again. Reusing the same tag keeps the old image on nodes that already have it.
- **Remove:** deleting a folder's manifests removes only that component and its namespace:

```powershell
kubectl delete -f ui/k8s/
```

## Configuration

| Component | Variable | Default | Purpose |
|---|---|---|---|
| agent | `MCP_URL` | `http://agentgateway-proxy.agentgateway-system.svc.cluster.local/mcp` | Where MCP traffic goes. Keep it pointed at the gateway. |
| agent | `OPENAI_API_KEY` | Secret `openai-api-key` | Needed only for `/ask` |
| agent | `OPENAI_MODEL` | `gpt-6-luna` | Model used by `/ask` |
| agent | `AGENT_REASONING_EFFORT` | unset | Optional, reasoning models only: `low` / `medium` / `high` |
| agent | `AGENT_MAX_STEPS` | `10` | Cap on model ↔ tool rounds per question |
| agent | `OPENAI_BASE_URL` | unset | Optional: route LLM traffic through agentgateway too, once you add an OpenAI route |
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
| Pods stuck in `ErrImageNeverPull` | The image isn't on the node the pod was scheduled to (`kubectl get pods -o wide` shows the node). Rebuild with `minikube -p llm-gateway image build --all ...`, then `kubectl -n <namespace> rollout restart deploy/<name>`. |
| Pods stuck in `ImagePullBackOff` with "pull access denied" | The Deployment is still on the old `imagePullPolicy: IfNotPresent`. Re-apply that component's `k8s/` folder, then rebuild with `--all` as above. |
