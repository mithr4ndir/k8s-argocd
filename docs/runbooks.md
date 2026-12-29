# Operational Runbooks

| Runbook | Use when |
|---|---|
| [SQLite app shutdown](runbooks/sqlite-app-shutdown.md) | Before a NAS reboot, a lab shutdown or a drain by hand |
| [1Password quota](runbooks/onepassword-quota.md) | `OnePassword*` and `ExternalSecret*` alerts |
| [Backup freshness](runbooks/backup-freshness.md) | `PostgresqlBackup*` and `EtcdSnapshot*` alerts |
| [Watchdog](runbooks/watchdog-dead-mans-switch.md) | healthchecks.io says the lab stopped pinging |
| [Media API keys](runbooks/media-api-keys.md) | A Sonarr, Radarr, Prowlarr or Bazarr key may have leaked |

## K8s Node Lifecycle

### Draining a Node

Use when: VM restart, driver update, GPU recovery, host maintenance.

**Stop the SQLite apps first.** A plain drain evicts them and two pods can open one
database. For a reboot use `playbooks/k8s_rolling_reboot.yml` in ansible-quasarlab;
to drain by hand, follow [SQLite app shutdown](runbooks/sqlite-app-shutdown.md).

```bash
# 1. Prevent new pods from scheduling
kubectl cordon <node>

# 2. Evict existing pods (reschedule to other nodes)
kubectl drain <node> --ignore-daemonsets --delete-emptydir-data --timeout=60s

# 3. If a pod hangs during drain (e.g. StatefulSet with PDB)
#    Never do this to a SQLite app.
kubectl delete pod -n <namespace> <pod> --grace-period=10

# 4. Perform maintenance...

# 5. Re-enable scheduling
kubectl uncordon <node>

# 6. Verify pods redistributed
kubectl get pods -A -o wide
```

### Node Considerations

- All 3 nodes are control-plane nodes with general workloads. The cluster stays healthy with 2 of 3 up (etcd quorum), so drain one at a time.
- k8cluster2 and k8cluster3 both run on the Proxmox host pve2. Rebooting pve2 with both on it loses etcd quorum. Check placement in Proxmox first.
- DaemonSets (calico, kube-proxy, metallb-speaker, vector, falco) are skipped by `--ignore-daemonsets` and auto-restart when the node comes back.
- No node has a GPU. The old GPU recovery steps are in the git history of this file.

---

## Jellyfin

Jellyfin runs on its own VM (192.168.1.170), not in the cluster. Install, upgrade and
transcoding notes are in `roles/jellyfin/README.md` in ansible-quasarlab. In this repo only
the Service `jellyfin` in namespace `media` is left, which points Seerr at the VM.

### Database Corruption Prevention
- **Never stop or restart Jellyfin while someone is actively streaming.** Its SQLite DB can corrupt if writes are interrupted mid-transaction.
- If you must restart, ask users to stop playback first, or wait for streams to end.

### Direct Play vs Transcoding
| Scenario | What Happens |
|----------|-------------|
| Client supports codec natively | Direct play, almost no CPU needed |
| Client needs different codec/resolution | Transcoded in software on the VM's CPU |

### Client Buffering (Remote Streaming)
The server cannot push buffer settings to clients. Each client must be configured individually.

**Jellyfin Desktop (Windows/Mac/Linux):**
Add to MPV config (`%LOCALAPPDATA%\JellyfinMediaPlayer\mpv.conf` on Windows):
```
cache=yes
demuxer-max-bytes=500M
demuxer-readahead-secs=300
```
This buffers up to 5 minutes ahead, absorbing connection hiccups.

**LG webOS TV:**
No buffer control possible (platform limitation). The app hands playback to the TV's native player. Alternatives:
- [Moonfin](https://github.com/Moonfin-Client/Smart-TV): actively maintained alternative Jellyfin client for webOS
- External streaming device (Fire Stick 4K Max, Apple TV) with better app support

**General remote streaming:**
- 1080p direct play needs ~10-15 Mbps
- 4K compressed needs ~25-40 Mbps
- 4K remux peaks at ~80-100 Mbps
- Most hotel WiFi is 20-50 Mbps: 1080p fine, 4K may need server-side bitrate cap

---

## Alertmanager / Discord Alerts

### Config Location
Routes, receivers and inhibit rules are in `infrastructure/monitoring/alertmanager-config.yaml`,
a Secret named `alertmanager-custom-config`. ArgoCD syncs it, so change it through git. A
change made with `kubectl` is reverted.

It holds no credentials. Alertmanager posts to `discord-alert-proxy` in the cluster, which
reads the Discord webhook URL from a Secret that External Secrets fills from 1Password. The
Watchdog ping URL is a mounted file: see [the Watchdog runbook](runbooks/watchdog-dead-mans-switch.md).

### Alert Rules Location
- Metric alerts: `infrastructure/monitoring/kube-prometheus-stack/values.yaml`, under `additionalPrometheusRulesMap`. Unit tests are in `infrastructure/monitoring/tests/`.
- Log alerts: `infrastructure/monitoring/loki/templates/`. A new or retired host also needs a change to `logSources` in the Loki `values.yaml`.
- Dask alerts: `apps/science/prometheus-rules.yaml`.

Changes go through a pull request, and ArgoCD syncs them after the merge.

### Testing Alerts
```bash
# Send a test alert to Alertmanager
kubectl exec -n monitoring alertmanager-kube-prometheus-stack-alertmanager-0 -- \
  amtool alert add test-alert severity=warning instance=test --alertmanager.url=http://localhost:9093
```
