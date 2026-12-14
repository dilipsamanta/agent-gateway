#!/usr/bin/env bash
# Create, start, stop, inspect or delete the Docker-based minikube cluster this demo runs on.
# Bash twin of cluster.ps1, for Linux, macOS or WSL.
#
#   ./scripts/cluster.sh up       create the cluster if missing, start it if stopped, wait for nodes
#   ./scripts/cluster.sh down     stop it (keeps everything; "up" starts it again)
#   ./scripts/cluster.sh status   show the cluster, its nodes and the demo's namespaces
#   ./scripts/cluster.sh delete   delete it and everything in it (asks first unless FORCE=1)
#
# Defaults reproduce the tested cluster; override with environment variables, e.g.
#   CNI=calico ./scripts/cluster.sh up      # a CNI that enforces NetworkPolicy
#   DRY_RUN=1 ./scripts/cluster.sh up       # print the minikube commands without running them
# NODES, CPUS, MEMORY_MB, DISK_MB and K8S_VERSION only apply when the cluster is created.
set -euo pipefail

ACTION="${1:-status}"
PROFILE="${PROFILE:-llm-gateway}"
NODES="${NODES:-3}"
CPUS="${CPUS:-2}"
MEMORY_MB="${MEMORY_MB:-3072}"
DISK_MB="${DISK_MB:-20000}"
K8S_VERSION="${K8S_VERSION:-v1.34.0}"
CNI="${CNI:-}"
DRY_RUN="${DRY_RUN:-0}"
FORCE="${FORCE:-0}"

step() { printf '\033[36m==> %s\033[0m\n' "$*"; }

# run a command that changes the cluster (skipped with DRY_RUN=1)
mutate() {
  printf '    %s\n' "$*"
  if [ "$DRY_RUN" = "1" ]; then return 0; fi
  "$@"
}

for tool in minikube kubectl docker; do
  command -v "$tool" >/dev/null 2>&1 || { echo "$tool is not on PATH. Install it first (see README, 'Creating the cluster')." >&2; exit 1; }
done
docker info >/dev/null 2>&1 || { echo "Docker is not running. Start it, then run this again." >&2; exit 1; }

# minikube status exit code: 0 = everything running, 85 = no such profile, anything else = (partly) stopped.
state() {
  local rc=0
  minikube status -p "$PROFILE" >/dev/null 2>&1 || rc=$?
  case "$rc" in
    0) echo running ;;
    85) echo missing ;;
    *) echo stopped ;;
  esac
}

wait_for_nodes() {
  if [ "$DRY_RUN" = "1" ]; then return 0; fi
  step "Pointing kubectl at $PROFILE"
  kubectl config use-context "$PROFILE"
  step "Waiting for every node to be Ready"
  kubectl wait --for=condition=Ready nodes --all --timeout=300s
  kubectl get nodes -o wide
}

STATE="$(state)"
step "Profile $PROFILE is $STATE"

case "$ACTION" in
  up)
    if [ "$STATE" = "missing" ]; then
      step "Creating $PROFILE: $NODES nodes x $CPUS CPUs / $MEMORY_MB MB / $DISK_MB MB disk, Kubernetes $K8S_VERSION"
      args=(start -p "$PROFILE" --driver=docker --container-runtime=docker
            "--nodes=$NODES" "--cpus=$CPUS" "--memory=$MEMORY_MB" "--disk-size=${DISK_MB}mb"
            "--kubernetes-version=$K8S_VERSION")
      if [ -n "$CNI" ]; then args+=("--cni=$CNI"); fi
      mutate minikube "${args[@]}"
    elif [ "$STATE" = "stopped" ]; then
      step "Starting $PROFILE with the settings it was created with"
      mutate minikube start -p "$PROFILE"
    else
      step "Already running; nothing to start"
    fi
    wait_for_nodes
    printf '\n\033[32mCluster %s is ready. Next: install agentgateway and the components (README, "Quick start").\033[0m\n' "$PROFILE"
    ;;
  down)
    if [ "$STATE" = "missing" ]; then step "Nothing to stop"; exit 0; fi
    step "Stopping $PROFILE (workloads and images are kept)"
    mutate minikube stop -p "$PROFILE"
    ;;
  status)
    if [ "$STATE" = "missing" ]; then echo "Create it with: ./scripts/cluster.sh up"; exit 0; fi
    minikube status -p "$PROFILE" || true
    if [ "$STATE" = "running" ]; then
      step "Nodes"
      kubectl --context "$PROFILE" get nodes -o wide
      step "Demo namespaces"
      kubectl --context "$PROFILE" get ns agentgateway-system mcp-tool agent agent-ui travel-agent --ignore-not-found
    fi
    ;;
  delete)
    if [ "$STATE" = "missing" ]; then step "Nothing to delete"; exit 0; fi
    if [ "$FORCE" != "1" ] && [ "$DRY_RUN" != "1" ]; then
      read -r -p "This deletes cluster '$PROFILE', its workloads, Secrets and built images. Type the profile name to confirm: " answer
      if [ "$answer" != "$PROFILE" ]; then step "Not confirmed; nothing deleted"; exit 0; fi
    fi
    step "Deleting $PROFILE"
    mutate minikube delete -p "$PROFILE"
    ;;
  *)
    echo "usage: $0 [up|down|status|delete]" >&2
    exit 2
    ;;
esac
