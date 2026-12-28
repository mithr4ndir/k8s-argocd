# Trivy Operator

Automated container image vulnerability scanning for all workloads in the K8s cluster.

## What It Does
- Scans all container images for CRITICAL and HIGH CVEs
- Ignores unfixed vulnerabilities to reduce noise
- Creates `VulnerabilityReport` CRDs per workload
- Exposes metrics via ServiceMonitor for Prometheus scraping

## Verify
```bash
kubectl get vulnerabilityreports -A
```

## Mode

ClientServer with the built-in `trivy-server` StatefulSet (DB in an emptyDir),
not Standalone: Standalone scan pods share one trivy cache per pod and fail for
every workload with two or more containers (aquasecurity/trivy-operator#2967,
k8s-argocd#304). `templates/networkpolicy-trivy-server.yaml` limits the server
to pods in this namespace.
