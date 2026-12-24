# Shutting down the SQLite apps before a reboot

These apps keep a SQLite database on NFS. SQLite does not support WAL mode on a
network filesystem, and two of these databases have already been damaged (#209).
Two copies of an app must never have the same file open, and the NAS must not
reboot while a file is open.

| App | Git directory | Database on the NAS, under `/mnt/flash/k8s` |
|---|---|---|
| sonarr | `apps/media/sonarr` | `media/sonarr-config/sonarr.db`, `logs.db` |
| radarr | `apps/media/radarr` | `media/radarr-config/radarr.db`, `logs.db` |
| prowlarr | `apps/media/prowlarr` | `media/prowlarr-config/prowlarr.db`, `logs.db` |
| bazarr | `apps/media/bazarr` | `media/bazarr-config/db/bazarr.db` |
| jellyseerr | `apps/media/jellyseer` | `media/jellyseerr-config/db/db.sqlite3` |
| goatcounter | `apps/dashboard/goatcounter` | `dashboard/goatcounter-data/db/goatcounter.sqlite3` |
| qbittorrent | `apps/media/qbittorrent` | none found, but it is stopped with the others |

## Which procedure

| What you are doing | Use |
|---|---|
| Reboot or patch Kubernetes nodes | `playbooks/k8s_rolling_reboot.yml` in ansible-quasarlab. It stops and restarts the media apps itself. It does not cover goatcounter. |
| Reboot the NAS, shut the lab down, or drain a node by hand | The steps below |
| Update an image or chart through git | Nothing extra. The Deployments use `Recreate`, so Kubernetes waits for the old pod to go before it starts the new one. |

`Recreate` does not help when a pod is evicted or deleted: the replacement starts
at once, while the old pod is still closing its files (ansible-quasarlab#293).

## Stop

Run on command-center1.

### 1. Let work finish

Wait for running imports in Sonarr and Radarr (Activity, Queue). Avoid the
10:00 UTC backup.

### 2. Scale to 0 through git

`kubectl scale` alone does not hold: Argo CD self-heal puts the app back within
seconds. In a k8s-argocd worktree at `origin/main`:

```bash
APPS="apps/media/sonarr apps/media/radarr apps/media/prowlarr apps/media/bazarr apps/media/jellyseer apps/media/qbittorrent apps/dashboard/goatcounter"
for a in $APPS; do sed -i -E 's/^( *replicas:) 1$/\1 0/' $a/values.yaml $a/common.yaml; done
git diff --stat
for a in $APPS; do echo "$a $(kubectl kustomize $a | grep -E '^ *replicas:')"; done
```

Every line must say `replicas: 0`. Open a PR and merge it.

### 3. Wait until the pods are gone

```bash
kubectl get pods -A | grep -E 'sonarr|radarr|prowlarr|bazarr|jellyseerr|qbittorrent|goatcounter'
```

Repeat until it prints nothing. `Terminating` is not gone. Never use
`--force` or `--grace-period=0`: the pod disappears from the list while the app
may still be writing.

### 4. Check that every database is closed

Linux refuses to unmount a volume while a file on it is open, and the unmount
writes out everything still in memory. So the databases are closed once no node
has these volumes mounted:

```bash
for ip in 192.168.1.89 192.168.1.90 192.168.1.91; do
  m=$(ssh -n "$ip" 'cat /proc/mounts && echo READ_OK')
  if ! grep -q READ_OK <<<"$m"; then echo "$ip UNKNOWN: could not read the node"
  elif grep -oE '/mnt/flash/k8s/(media/(sonarr|radarr|prowlarr|bazarr|jellyseerr|qbittorrent)-config|dashboard/goatcounter-data) ' <<<"$m" | sort -u | grep .; then echo "$ip STILL OPEN"
  else echo "$ip CLOSED"; fi
done
```

Go on only when all three nodes say `CLOSED`. For `STILL OPEN`, wait a minute
and repeat steps 3 and 4. If it stays open, find the pod that is still running;
do not reboot. A node that is already off shows `UNKNOWN`.

Do not use the NAS's own list (`/proc/fs/nfsd/clients/*/states`) for this. It
keeps showing a file as a delegation after a clean close (measured 2026-12-24).

A `-wal` file left on disk is fine once nothing has it open. Jellyseerr leaves
one, and SQLite replays it at the next start. Never delete a `-wal` file, and
never copy a database without it.

### 5. Reboot

Now drain the node, reboot the NAS or shut down. A NAS reboot also stops every
VM disk on iSCSI, so follow `docs/maintenance-windows.md` in ansible-quasarlab
for the rest.

## Start

1. Check that the nodes are Ready and that the NAS serves
   `/mnt/flash/k8s` again.
2. Revert the scale-to-0 PR and merge the revert.
3. Check that each app answers:

```bash
for a in sonarr:8989/ping radarr:7878/ping prowlarr:9696/ping bazarr:6767/api/system/ping; do
  n=${a%%:*}; r=${a#*:}
  echo "$n $(kubectl get --raw "/api/v1/namespaces/media/services/$n:${r%%/*}/proxy/${r#*/}")"
done
kubectl get deploy -A | grep -E 'jellyseerr|qbittorrent|goatcounter'
```

The first four must report `OK` and the last three `1/1`.

4. Look for database errors since the start:

```bash
for a in sonarr radarr prowlarr bazarr jellyseerr; do echo "== $a"
  kubectl logs -n media deploy/$a | grep -iE 'malformed|locking protocol|disk I/O error|database is locked'; done
```

Nothing under a name means no errors.

## If the NAS drops without warning

The NFS mounts are hard mounts, so the apps hang until the NAS returns. Leave the
pods alone: do not delete them and do not force anything. Once the NAS is back,
run the start checks 3 and 4. An app can stay `1/1` with a broken scheduler, as
Sonarr did on 2026-09-18, so if its log shows errors, stop it with the steps above
and start it again.

## What this does not fix

A clean shutdown prevents damage from reboots and overlapping pods. It does not
make WAL on NFS safe while the apps run: a stalled NAS write can still break one.
Moving these databases to block storage is #209.
