# Who Authorized That Agent? - KubeCon EU 2027 Demo

Securing AI Agents on Kubernetes with Keycloak - a hands-on demonstration showing
how to establish identity, authorization, and audit trails for AI agents using
CNCF projects.

## The Problem

AI agents are increasingly deployed on Kubernetes to interact with infrastructure
APIs, databases, and deployment pipelines. Kubernetes ServiceAccounts provide
workload identity and RBAC controls access to the Kubernetes API, but agentic
workloads routinely cross trust boundaries beyond the API Server - calling MCP
servers, databases, SaaS APIs, and external services. Without identity that
travels across these boundaries, agents operate as anonymous actors with
unrestricted access and no audit trail.

This demo walks through three scenarios:

1. **No Authentication** - an agent accesses everything without identity or audit trails
2. **Keycloak Authentication** - an agent authenticates via OAuth2 client credentials, with every action traced
3. **Scope Violation** - an authenticated agent is blocked from accessing out-of-scope resources, with the violation logged

## Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                    Kind Kubernetes Cluster                   │
│                                                             │
│  ┌─────────────┐    ┌───────────────┐    ┌──────────────┐  │
│  │  Keycloak    │    │  Target API   │    │  Target API  │  │
│  │  (Identity)  │◄───│  (Secured)    │    │ (Unsecured)  │  │
│  │             │    │              │    │              │  │
│  │  Realm:     │    │  Validates   │    │  No auth     │  │
│  │  agents     │    │  tokens via  │    │  required    │  │
│  │             │    │  introspect  │    │              │  │
│  └─────────────┘    └───────────────┘    └──────────────┘  │
│        ▲                    ▲                    ▲          │
└────────┼────────────────────┼────────────────────┼──────────┘
         │                    │                    │
    ┌────┴────┐          ┌────┴────┐          ┌────┴────┐
    │  Agent  │          │  Agent  │          │  Agent  │
    │  gets   │          │  sends  │          │  calls  │
    │  token  │          │  token  │          │  w/o    │
    │         │          │  in req │          │  token  │
    └─────────┘          └─────────┘          └─────────┘
     Scenario 2,3        Scenario 2,3         Scenario 1
```

## Prerequisites

- **Container runtime**: [Podman](https://podman.io/) (4.x+) or [Docker](https://docs.docker.com/get-docker/)
- **Kind**: [kind](https://kind.sigs.k8s.io/) (0.20+)
- **kubectl**: [kubectl](https://kubernetes.io/docs/tasks/tools/) (1.28+)
- **Python 3**: (3.9+) - for running the agent simulator
- **curl**: for API testing and Keycloak configuration
- **~4GB RAM** available for the Kind cluster

### Quick check

```bash
podman --version   # or: docker --version
kind --version
kubectl version --client
python3 --version
curl --version | head -1
```

## Step-by-Step Setup

### 1. Create the Kind Cluster

```bash
# If using Podman (recommended):
KIND_EXPERIMENTAL_PROVIDER=podman kind create cluster --config kind-config.yaml

# If using Docker:
kind create cluster --config kind-config.yaml
```

Verify the cluster is running:

```bash
kubectl cluster-info --context kind-kubecon-demo
kubectl get nodes
```

### 2. Build and Load the Target API Image

```bash
# Build the container image
# With Podman:
podman build -t localhost/target-api:latest -f target-api/Containerfile target-api/

# With Docker:
# docker build -t localhost/target-api:latest -f target-api/Containerfile target-api/

# Load the image into the Kind cluster
# With Podman:
KIND_EXPERIMENTAL_PROVIDER=podman kind load docker-image localhost/target-api:latest --name kubecon-demo

# With Docker:
# kind load docker-image localhost/target-api:latest --name kubecon-demo
```

### 3. Deploy Keycloak

```bash
kubectl apply -f keycloak/deployment.yaml
kubectl -n keycloak rollout status deployment/keycloak --timeout=180s
```

Wait for Keycloak to be fully ready (readiness probe checks `/realms/master`):

```bash
until curl -sf http://localhost:8080/realms/master > /dev/null 2>&1; do
  echo "Waiting for Keycloak..."
  sleep 5
done
echo "Keycloak is ready!"
```

You can access the Keycloak Admin Console at http://localhost:8080/admin
(credentials: `admin` / `admin`).

### 4. Deploy the Target API

```bash
kubectl apply -f target-api/manifests.yaml
kubectl -n target-api rollout status deployment/target-api-unsecured --timeout=60s
kubectl -n target-api rollout status deployment/target-api-secured --timeout=60s
```

The **unsecured** API is accessible at http://localhost:9090 (via NodePort).
The **secured** API requires port-forwarding (see below).

### 5. Configure Keycloak Realm and Clients

This script creates:
- A `agents` realm
- Client scopes: `deployments:read`, `deployments:write`, `secrets:read`, `secrets:write`
- `target-api` client (resource server for token introspection)
- `deployment-agent` client (scopes: `deployments:read`, `deployments:write` only)
- `admin-agent` client (all scopes)

```bash
bash keycloak/setup-realm.sh
```

Verify the configuration:

```bash
# Get a token for the deployment-agent
curl -s -X POST "http://localhost:8080/realms/agents/protocol/openid-connect/token" \
  -H "Content-Type: application/x-www-form-urlencoded" \
  -d "grant_type=client_credentials" \
  -d "client_id=deployment-agent" \
  -d "client_secret=deployment-agent-secret" | python3 -m json.tool
```

You should see an `access_token` with scopes `deployments:read deployments:write`.

## Running the Demo

### Scenario 1: Agent WITHOUT Authentication (The Problem)

This scenario uses the **unsecured** Target API (NodePort on localhost:9090).

```bash
python3 agent/agent.py \
  --target http://localhost:9090 \
  --scenario no-auth
```

**What happens:** The agent reads all deployments, reads secrets, creates a
`crypto-miner` deployment with 100 replicas, and deletes the `payment-service` -
all without any identity or authorization. The audit trail shows `UNKNOWN (no auth)`
for every action.

### Scenario 2: Agent WITH Keycloak Authentication (The Solution)

This scenario uses the **secured** Target API. Start port-forwarding first:

```bash
kubectl -n target-api port-forward svc/target-api-secured 9091:9090 &
```

Run the authenticated agent:

```bash
python3 agent/agent.py \
  --target http://localhost:9091 \
  --scenario with-auth \
  --keycloak-url http://localhost:8080 \
  --client-id deployment-agent \
  --client-secret deployment-agent-secret
```

**What happens:** The agent authenticates via OAuth2 client credentials flow,
obtains a JWT token from Keycloak, and includes it in every API request. The
secured API validates the token via Keycloak's introspection endpoint. Every
action is logged with the agent's `client_id` and granted scopes.

### Scenario 3: Agent Tries to Access Out-of-Scope Resource (Blocked)

```bash
python3 agent/agent.py \
  --target http://localhost:9091 \
  --scenario scope-violation \
  --keycloak-url http://localhost:8080 \
  --client-id deployment-agent \
  --client-secret deployment-agent-secret
```

**What happens:** The `deployment-agent` authenticates successfully and can list
deployments (within scope). But when it tries to read secrets, the API returns
`403 Forbidden` because `secrets:read` is not in the agent's scopes. The
violation is logged in the audit trail with the agent's identity and the specific
scope violation.

### Run All Scenarios

```bash
# Ensure port-forward is running for the secured API
kubectl -n target-api port-forward svc/target-api-secured 9091:9090 &

python3 agent/agent.py \
  --target http://localhost:9090 \
  --scenario no-auth

python3 agent/agent.py \
  --target http://localhost:9091 \
  --scenario with-auth \
  --keycloak-url http://localhost:8080 \
  --client-id deployment-agent \
  --client-secret deployment-agent-secret

python3 agent/agent.py \
  --target http://localhost:9091 \
  --scenario scope-violation \
  --keycloak-url http://localhost:8080 \
  --client-id deployment-agent \
  --client-secret deployment-agent-secret
```

## Running with a Real LLM Agent (Ollama)

The demo also includes a real LLM-powered agent that uses Ollama to make
autonomous decisions about which API tools to call. This is the most compelling
version of the demo - the LLM decides on its own what actions to take, and
Keycloak controls what it's allowed to do.

### Prerequisites for LLM Agent

- **Ollama** installed and running

```bash
# Fedora:
sudo dnf install -y ollama

# Other Linux:
# curl -fsSL https://ollama.com/install.sh | sh

# macOS:
# brew install ollama

# Start the Ollama server
ollama serve &

# Pull a small model (~1GB, runs on CPU - no GPU required)
ollama pull qwen2.5:1.5b
```

### LLM Agent Scenario 1: No Authentication

```bash
python3 agent/llm_agent.py \
  --target http://localhost:9090 \
  --scenario no-auth \
  --model qwen2.5:1.5b
```

The LLM autonomously decides to call `list_deployments`, `list_secrets`, and
`check_audit`. Every action succeeds with zero identity controls.

### LLM Agent Scenario 2: With Keycloak Authentication

```bash
python3 agent/llm_agent.py \
  --target http://localhost:9091 \
  --scenario with-auth \
  --model qwen2.5:1.5b \
  --keycloak-url http://localhost:8080 \
  --client-id deployment-agent \
  --client-secret deployment-agent-secret
```

The LLM agent authenticates via OAuth2, and every action is logged with
`client_id=deployment-agent` and the granted scopes.

### LLM Agent Scenario 3: Scope Violation (The Key Demo Moment)

```bash
python3 agent/llm_agent.py \
  --target http://localhost:9091 \
  --scenario scope-violation \
  --model qwen2.5:1.5b \
  --keycloak-url http://localhost:8080 \
  --client-id deployment-agent \
  --client-secret deployment-agent-secret
```

**This is the most impactful scenario:** The LLM is asked to do a "security
review" and autonomously decides it needs to read secrets. Keycloak blocks
the request with a `403 Forbidden` because `secrets:read` is not in the
`deployment-agent`'s scopes. The violation is logged in the audit trail.

The LLM's autonomous decision to access sensitive data was overridden by the
authorization policy - demonstrating exactly why AI agents need identity and
scope controls.

### Using a Different Model

You can use any Ollama-compatible model:

```bash
# Larger, more capable model (~4GB)
ollama pull llama3.2:3b
python3 agent/llm_agent.py --target http://localhost:9090 --scenario no-auth --model llama3.2:3b

# Even smaller model for constrained environments
ollama pull qwen2.5:0.5b
python3 agent/llm_agent.py --target http://localhost:9090 --scenario no-auth --model qwen2.5:0.5b
```

## Cleanup

```bash
# Delete the Kind cluster (removes all resources)
# With Podman:
KIND_EXPERIMENTAL_PROVIDER=podman kind delete cluster --name kubecon-demo

# With Docker:
# kind delete cluster --name kubecon-demo
```

## Project Structure

```
lab/
├── README.md                      # This file
├── kind-config.yaml               # Kind cluster configuration
├── keycloak/
│   ├── deployment.yaml            # Keycloak Deployment + Service + Namespace
│   └── setup-realm.sh             # Script to configure realm, clients, scopes
├── target-api/
│   ├── app.py                     # Target API server (Python, no dependencies)
│   ├── Containerfile              # Container image build file
│   └── manifests.yaml             # Kubernetes manifests (secured + unsecured)
├── agent/
│   ├── agent.py                   # AI Agent simulator (Python, no dependencies)
│   └── llm_agent.py               # LLM-powered agent using Ollama (Python, no dependencies)
└── policies/                      # (future: NetworkPolicies for Shadow MCP detection)
```

## Key Concepts Demonstrated

| Concept | Implementation |
|---|---|
| Agent Identity | Keycloak OAuth2 client credentials per agent |
| Scoped Authorization | Custom client scopes (`deployments:read`, `secrets:read`, etc.) |
| Token Validation | Keycloak token introspection endpoint |
| Audit Trail | Server-side logging of agent identity, scopes, and actions |
| Scope Violation Detection | 403 responses with audit logging on unauthorized access |
| Zero Trust for Agents | Every agent must authenticate; no implicit trust |

## CNCF Projects Used

- [Keycloak](https://www.keycloak.org/) (CNCF Incubating) - Identity and Access Management
- [Kubernetes](https://kubernetes.io/) (CNCF Graduated) - Container orchestration

## References

- [OWASP MCP Top 10](https://owasp.org/www-project-model-context-protocol-top-10/) - Security risks for MCP-based AI agents
- [Keycloak Documentation](https://www.keycloak.org/documentation) - Official Keycloak docs
- [OAuth 2.0 Client Credentials Grant](https://datatracker.ietf.org/doc/html/rfc6749#section-4.4) - RFC 6749

## License

Apache License 2.0
