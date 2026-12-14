<#
.SYNOPSIS
    Create, start, stop, inspect or delete the Docker-based minikube cluster this demo runs on.

.DESCRIPTION
    Defaults reproduce the cluster the demo was tested on: minikube profile "llm-gateway",
    Docker driver and container runtime, 3 nodes with 2 CPUs / 3072 MB / 20 GB each,
    Kubernetes v1.34.0.

      up      create the cluster if it doesn't exist, start it if it's stopped, then point
              kubectl at it and wait until every node is Ready
      down    stop the cluster (keeps everything; "up" starts it again)
      status  show the cluster, its nodes and the demo's namespaces
      delete  delete the cluster and everything in it (asks first unless -Force)

    Node count, CPUs, memory, disk and Kubernetes version only apply when the cluster is
    created. To change them later, delete and create it again.

.EXAMPLE
    .\scripts\cluster.ps1 up

.EXAMPLE
    .\scripts\cluster.ps1 up -Cni calico     # a CNI that enforces NetworkPolicy

.EXAMPLE
    .\scripts\cluster.ps1 up -DryRun         # print the minikube commands without running them
#>
[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [ValidateSet('up', 'down', 'status', 'delete')]
    [string]$Action = 'status',

    [string]$ProfileName = 'llm-gateway',
    [ValidateRange(1, 10)][int]$Nodes = 3,
    [ValidateRange(2, 64)][int]$Cpus = 2,
    [ValidateRange(1800, 65536)][int]$MemoryMb = 3072,
    [ValidateRange(10000, 500000)][int]$DiskMb = 20000,
    [string]$KubernetesVersion = 'v1.34.0',
    # Empty means minikube's default (kindnet on multi-node), which ignores NetworkPolicy.
    [string]$Cni = '',
    [switch]$DryRun,
    [switch]$Force
)

$ErrorActionPreference = 'Stop'

function Write-Step([string]$Message) { Write-Host "==> $Message" -ForegroundColor Cyan }

function Invoke-Tool {
    param([string]$Exe, [string[]]$Arguments, [switch]$Mutating)
    Write-Host "    $Exe $($Arguments -join ' ')" -ForegroundColor DarkGray
    if ($DryRun -and $Mutating) { return }
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Exe exited with code $LASTEXITCODE" }
}

function Assert-Prerequisites {
    foreach ($tool in 'minikube', 'kubectl', 'docker') {
        if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) {
            throw "$tool is not on PATH. Install it first (see README, 'Creating the cluster')."
        }
    }
    docker info --format '{{.ServerVersion}}' *> $null
    if ($LASTEXITCODE -ne 0) { throw 'Docker is not running. Start Docker Desktop, then run this again.' }
}

# minikube status exit code: 0 = everything running, 85 = no such profile, anything else = (partly) stopped.
function Get-ClusterState {
    minikube status -p $ProfileName *> $null
    switch ($LASTEXITCODE) {
        0 { 'Running' }
        85 { 'Missing' }
        default { 'Stopped' }
    }
}

function Wait-ForNodes {
    if ($DryRun) { return }
    Write-Step "Pointing kubectl at $ProfileName"
    Invoke-Tool kubectl @('config', 'use-context', $ProfileName)
    Write-Step 'Waiting for every node to be Ready'
    Invoke-Tool kubectl @('wait', '--for=condition=Ready', 'nodes', '--all', '--timeout=300s')
    Invoke-Tool kubectl @('get', 'nodes', '-o', 'wide')
}

Assert-Prerequisites
$state = Get-ClusterState
Write-Step "Profile $ProfileName is $($state.ToLower())"

switch ($Action) {
    'up' {
        if ($state -eq 'Missing') {
            Write-Step "Creating $ProfileName : $Nodes nodes x $Cpus CPUs / $MemoryMb MB / $DiskMb MB disk, Kubernetes $KubernetesVersion"
            $startArgs = @(
                'start', '-p', $ProfileName,
                '--driver=docker', '--container-runtime=docker',
                "--nodes=$Nodes", "--cpus=$Cpus", "--memory=$MemoryMb", "--disk-size=${DiskMb}mb",
                "--kubernetes-version=$KubernetesVersion"
            )
            if ($Cni) { $startArgs += "--cni=$Cni" }
            Invoke-Tool minikube $startArgs -Mutating
        }
        elseif ($state -eq 'Stopped') {
            Write-Step "Starting $ProfileName with the settings it was created with"
            Invoke-Tool minikube @('start', '-p', $ProfileName) -Mutating
        }
        else {
            Write-Step 'Already running; nothing to start'
        }
        Wait-ForNodes
        Write-Host ''
        Write-Host "Cluster $ProfileName is ready. Next: install agentgateway and the components (README, 'Quick start')." -ForegroundColor Green
    }
    'down' {
        if ($state -eq 'Missing') { Write-Step 'Nothing to stop'; break }
        Write-Step "Stopping $ProfileName (workloads and images are kept)"
        Invoke-Tool minikube @('stop', '-p', $ProfileName) -Mutating
    }
    'status' {
        if ($state -eq 'Missing') { Write-Host "Create it with: .\scripts\cluster.ps1 up"; break }
        minikube status -p $ProfileName
        if ($state -eq 'Running') {
            Write-Step 'Nodes'
            kubectl --context $ProfileName get nodes -o wide
            Write-Step "Demo namespaces"
            kubectl --context $ProfileName get ns agentgateway-system mcp-tool agent agent-ui travel-agent --ignore-not-found
        }
    }
    'delete' {
        if ($state -eq 'Missing') { Write-Step 'Nothing to delete'; break }
        if (-not $Force -and -not $DryRun) {
            $answer = Read-Host "This deletes cluster '$ProfileName', its workloads, Secrets and built images. Type the profile name to confirm"
            if ($answer -ne $ProfileName) { Write-Step 'Not confirmed; nothing deleted'; break }
        }
        Write-Step "Deleting $ProfileName"
        Invoke-Tool minikube @('delete', '-p', $ProfileName) -Mutating
    }
}

# Failures throw above; don't let a probe's exit code (e.g. 85 from minikube status) leak out.
exit 0
