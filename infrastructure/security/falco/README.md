# Falco

Runtime syscall-based threat detection for Kubernetes using modern eBPF driver.

## What It Does
- Monitors syscalls on all cluster nodes via eBPF
- Runs only the rules enabled in `values.yaml`: container escapes, privilege escalation, credential theft, shells in containers
- Routes alerts to Alertmanager via Falcosidekick, then to Discord
- Exposes metrics via ServiceMonitor for Prometheus scraping

## Verify
```bash
kubectl logs -n security -l app.kubernetes.io/name=falco | head -20
# Test with a shell in a container (rule "Terminal shell in container"), then type exit:
kubectl run test --image=alpine --rm -it -- sh
```
