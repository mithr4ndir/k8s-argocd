# k8s-argocd: QuasarLab GitOps Platform

GitOps-driven Kubernetes configuration for a Proxmox-hosted homelab. ArgoCD auto-syncs everything from this repo.

## How It Works

1. Edit `values.yaml` in the app/component directory
2. If the directory has a `makefile`, run `make all` to render the Helm chart into flat YAML manifests
3. Open a pull request. The checks `validate` and `secrets` must pass before it can merge
4. Merge to `main`. ArgoCD syncs it to the cluster

> **Never edit rendered manifests directly.** `make all` overwrites them.

Directories with a `Chart.yaml` (monitoring, security, External Secrets, the Dask operator)
are not rendered here: ArgoCD renders the chart itself. A few apps are plain manifests with
neither. Rules and pitfalls for making changes are in [AGENTS.md](AGENTS.md).

## What's Deployed

### Media Apps (namespace: `media`)

All share a LoadBalancer IP (`192.168.1.226`) via MetalLB and an NFS PV from TrueNAS.

| App | Chart | Purpose |
|-----|-------|---------|
| Sonarr | bjw-s/app-template v3.5.1 | TV show management |
| Radarr | bjw-s/app-template v3.5.1 | Movie management |
| Prowlarr | bjw-s/app-template v3.5.1 | Indexer manager |
| Bazarr | bjw-s/app-template v3.5.1 | Subtitle management |
| Seerr (still named `jellyseerr`) | bjw-s/app-template v3.5.1 | Content requests |
| NZBGet | k8s-at-home v12.4.2 | Usenet downloader |
| qBittorrent | Manual manifests | Torrent client |
| Exporters | Manual manifests | Metrics for Seerr, Sonarr, Radarr, Prowlarr and Bazarr |

> **Jellyfin** runs on its own VM, not in the cluster, and transcodes on the CPU. See [ansible-quasarlab](https://github.com/mithr4ndir/ansible-quasarlab) for its configuration. `apps/media/jellyfin/` is left over from before the move and is not deployed. Only the `jellyfin` Service, which points at the VM, still is.

### Other Apps

| App | Namespace | Purpose |
|-----|-----------|---------|
| Homepage | `dashboard` | Start page for the lab (`192.168.1.228:3000`) |
| GoatCounter | `dashboard` | Web analytics (`192.168.1.227:8080`) |
| lab-scout, outings | `automation` | Weekly digests to Discord |
| hobby-bot | `automation` | Discord bot |
| dream-team, donchian-signal | `automation` | Scheduled jobs, rendered by another repo's CI |
| LSDB on Dask | `science` | Dask cluster for astronomy catalogs, run by the Dask operator |

### Infrastructure (namespace: various)

| Component | Version | Purpose |
|-----------|---------|---------|
| MetalLB | 0.16.1 | L2 LoadBalancer (IP pool: `192.168.1.225-240`) |
| NFS Provisioner | 4.0.18 | Dynamic PVCs via TrueNAS (`192.168.1.15:/mnt/flash/k8s`), StorageClass `k8s-nfs`, currently `nfsvers=4.1` |
| External Secrets Operator | 2.13.0 | Fetches secrets from 1Password |
| Stakater Reloader | 1.4.14 | Auto-restarts pods on ConfigMap/Secret changes |
| Falco | 9.2.2 (chart) | Runtime threat detection |
| Trivy Operator | 0.39.0 (chart) | Image vulnerability scans |

> **Storage note (2026-09-19).** An NFSv4 callback deadlock on the NAS wedged
> all NFS file I/O for about 11 hours, taking Prometheus and Loki down with it.
> Because both are stored on these PVCs, nothing alerted. Moving `k8s-nfs` to
> NFSv3 (stateless: no delegations, callbacks or sessions) is tracked in #213.
> Full write-up: [NFSv4 callback deadlock](https://docs.herro.me/incidents/2026-09-19-nfsv4-callback-deadlock/?utm_campaign=github-k8s-argocd)

### Monitoring (namespace: `monitoring`)

The charts are deployed by separate ArgoCD Applications (not pre-rendered). Versions are
chart versions, pinned in each `Chart.yaml`.

| Component | Version | Purpose |
|-----------|---------|---------|
| kube-prometheus-stack | 96.2.1 | Prometheus + Alertmanager + Grafana |
| Loki | 22.0.1 | Log aggregation, log-based alerts |
| Vector (DaemonSet) | 0.63.0 | K8s container log shipping to Loki |
| Vector Aggregator | 0.63.0 | External syslog/agent ingestion (`192.168.1.232`) |
| SNMP exporter | 9.21.1 | Network switch metrics |
| Grafana MCP server | Manual manifests | Read-only Grafana access for AI tools |
| Discord Alert Proxy | Custom | LOTR/Star Wars themed alert embeds |

Start with `Overview / QuasarLab`, or `Platform / Hardware health` for temperatures and drives. How
dashboards are stored and changed: [grafana-dashboards/README.md](infrastructure/monitoring/grafana-dashboards/README.md).

### Alert Rules

A selection. All metric alerts are in `additionalPrometheusRulesMap` in
`infrastructure/monitoring/kube-prometheus-stack/values.yaml`, log alerts in
`infrastructure/monitoring/loki/templates/`. Runbooks are in [docs/runbooks.md](docs/runbooks.md).

| Alert | Severity | Trigger |
|-------|----------|---------|
| PveQuorumDegraded | warning | Cluster votes < expected |
| PveQuorumLost | critical | Cluster lost quorum |
| PveGuestDown | warning | VM with autostart is down |
| PveHighCpu / PveHighMemory | warning | Node resource > 90% |
| NodeDown | critical | Host unreachable that answered before |
| NodeExporterNeverAnswered | warning | Host has a target, but no answer in 14 days |
| ServiceDown | critical | Monitored systemd unit has failed |
| ServiceInactive | warning | Monitored systemd unit is not running |
| RouterExporterDown | warning | A router stopped answering Prometheus |
| RouterSettingsSyncStale | warning | Settings not copied to the standby router for 3 hours |
| RouterSettingsDrift | warning | Settings differ between the two routers |
| LinodeApiDown | warning | Linode's API answers with server errors |
| DriveFailing | critical | A drive in a Proxmox host reports that it is failing |
| DriveNewBadSectors / DriveNewCableErrors | warning | New bad sectors or cable errors on such a drive |
| LogSourceSilent | warning | A host or service stopped sending logs |
| RebootRequired | warning | Reboot still pending after a full maintenance cycle |
| AnsiblePlaybookFailed | warning | Playbook returned failure |

The two OPNsense routers share `192.168.1.1` (CARP) and are scraped by the job
`opnsense-node`. The first target listens on the shared address, so it is down while the
standby is in charge.

## Repository Structure

```
k8s-argocd/
├── apps/
│   ├── media/               # Sonarr, Radarr, etc.
│   ├── dashboard/           # Homepage, GoatCounter
│   ├── automation/          # Scheduled jobs and bots
│   └── science/             # Dask cluster
├── environments/
│   ├── dev/                 # Active environment (references infra + apps)
│   └── prod/                # Empty, deploys nothing
├── infrastructure/
│   ├── metallb/             # L2 LoadBalancer
│   ├── nfs/                 # NFS storage provisioner
│   ├── nvidia/              # Not deployed (no GPU in the cluster)
│   ├── reloader/            # ConfigMap/Secret change watcher
│   ├── external-secrets/    # ESO + 1Password ClusterSecretStore
│   ├── security/            # Falco, Trivy Operator
│   └── monitoring/          # Prometheus stack, Loki, Vector, dashboards, alert proxy
├── scripts/                 # CI checks and helper scripts
├── docs/                    # Runbooks and old plans
└── bootstrap/               # Initial cluster bootstrap manifests
```

## Prerequisites

| Tool | Purpose |
|------|---------|
| `helm` | Template rendering |
| `yq` v4+ | YAML processing |
| `kubectl` | Cluster interaction |
| `make` | Render workflows (`make all`, `make render`) |

## Related Repos

| Repository | Purpose |
|------------|---------|
| [ansible-quasarlab](https://github.com/mithr4ndir/ansible-quasarlab) | VM provisioning, Jellyfin, monitoring agents, Wazuh |
| [terraform-quasarlab](https://github.com/mithr4ndir/terraform-quasarlab) | Proxmox VM infrastructure |
| [observability-quasarlab](https://github.com/mithr4ndir/observability-quasarlab) | Older observability files. Grafana dashboards now live in this repo |
