# Grafana dashboards

**These ConfigMaps are the single source of truth for Grafana dashboards.**

Grafana is not a standalone app in this repo. It is a subchart of
`kube-prometheus-stack` (`grafana.enabled: true` in
`../kube-prometheus-stack/values.yaml`), deployed by the ArgoCD application of
the same name.

## How a dashboard reaches Grafana

The chart's Grafana sidecar watches for ConfigMaps and loads them:

```yaml
grafana:
  sidecar:
    dashboards:
      enabled: true
      label: grafana_dashboard      # ConfigMap must carry grafana_dashboard: "1"
      folderAnnotation: grafana_folder
      provider:
        allowUiUpdates: true
```

Any ConfigMap in the `monitoring` namespace labelled `grafana_dashboard: "1"`
is picked up and filed under the folder in its `grafana_folder` annotation. No
restart needed.

Folders work because the provider sets `foldersFromFilesStructure: true`. A
ConfigMap with no annotation lands in the root folder.

## Folders and titles

Use one of these folders, and start the title with the folder name so search
results and lists sort sensibly (`Kubernetes / Nodes`).

| Folder | What goes there |
|---|---|
| `Overview` | the landing page for the whole lab |
| `Platform` | Proxmox, VMs, TrueNAS, UPS, switch, pfSense |
| `Kubernetes` | cluster, nodes, workloads, pods, logs |
| `Services` | one dashboard per deployed service |
| `Traffic` | HTTP, ingress, CrowdSec, HAProxy, DNS, MetalLB |
| `Security` | Falco, Trivy, Wazuh, auth |
| `Operations` | Ansible, backups, 1Password quota, certificates |

The four Kubernetes dashboards each answer one question, so do not repeat panels
between them: `Cluster` is capacity per node, `Nodes` is what runs on one node,
`Workloads` is what is not running, `Pods` is one pod in detail.

The dashboards bundled with kube-prometheus-stack are off
(`grafana.defaultDashboardsEnabled: false`). The chart has no switch per dashboard,
so to bring one back, export it and add it here.

## Every panel links to its details

Click a number, a table cell, or a line in a graph to get the links: the exact
Ansible run in ARA, the host or pod behind the value, its log around that moment,
or the query with every series still in it. CI (`scripts/ci/test_dashboard_links.py`)
fails on a panel without a link and on a link whose dashboard or variable does not
exist.

For a new panel, add data links in the panel editor (Data links for values, Panel
links for a logs panel):

| The series has | Link to |
|---|---|
| `playbook` | the run in ARA, from `ansible_playbook_last_run_info` |
| `instance`, `host` or `name` of a machine | `/d/node-exporter-full?var-instance=`, `/d/vm-log-explorer?var-host=` |
| `namespace`, `pod` | `/d/k8s-pod-metrics`, `/d/k8s-log-explorer` |
| only a total | Explore, with the outer `sum` or `count` removed |

Vector leaves `monitoring` and `kube-system` out of Loki, so do not link to logs there.

## UI edits persist until the file here changes

This is the opposite of what you might assume from `persistence.enabled: false`.
That setting only removes the pod's PVC. Grafana stores dashboards in **external
PostgreSQL** (`192.168.1.123:5432`, configured under `grafana.ini.database` in
the chart values), so a dashboard edited in the browser is written to that
database and **survives pod restarts**.

The sidecar provisioner runs with:

```yaml
allowUiUpdates: true
updateIntervalSeconds: 30
```

`allowUiUpdates: true` lets you edit a provisioned dashboard in the UI. The edit
stays live until this repo next changes that dashboard's file, and then the file
replaces it, whatever the `version` numbers say. Tested on Grafana 12.4.1: a
dashboard saved five times in the UI (version 6) was replaced by a changed file at
version 3.

So between changes the live copy can drift from this repo, and the next change here
throws the UI edit away. Export anything worth keeping before you edit the file.

## Committing a change back

```bash
# 1. In Grafana: Dashboard settings -> JSON Model -> copy, or Share -> Export.
# 2. Convert. The version is incremented by default.
scripts/dashboard-to-configmap.py /tmp/jellyfin.json --folder Services --name services-jellyfin --filename services-jellyfin.json
```

Flags:

| Flag | Effect |
|---|---|
| *(default)* | `version` = input version + 1 |
| `--version N` | set an explicit version, if a dashboard was edited repeatedly |
| `--keep-version` | leave `version` untouched |

Then commit the regenerated ConfigMap; ArgoCD syncs it and the sidecar reloads
within `updateIntervalSeconds`.

Do not hand-edit the JSON embedded in these files. The script parses the export
and rejects anything whose `panels` is not a list, so a malformed dashboard fails
locally rather than landing in the cluster as something Grafana will not render.

!!! note
    If you want this repo to be strictly authoritative and UI edits to be
    impossible, set `allowUiUpdates: false` in the chart values. That is a
    deliberate trade: it also stops people iterating on a dashboard in the
    browser, which is how most of these were built.

## History

Dashboards used to live as loose JSON in `observability-quasarlab` under
`grafana/dashboards/`, deployed by the `grafana_config` Ansible role back when
Grafana ran on a VM. Grafana moved to Kubernetes in #111 (2026-04-05) and that
role stopped being reachable: `grafana_config.yml` targets a `grafana` host
group that no longer exists in any inventory, so every hourly run logged
`skipping: no hosts matched`.

Nothing noticed, because the ConfigMaps kept working. The two copies then drifted
for months. The Jellyfin dashboard was the worst case: dead GPU panels were
removed from the JSON on 2026-05-31 when the card left that VM, but the
ConfigMap was never regenerated, so the live dashboard still rendered 20 GPU
panels against metrics nothing produced. Found on 2026-08-24 while investigating
a disk-exhaustion incident on that same host, where the dashboard was no help.

That is why there is now exactly one source of truth.
