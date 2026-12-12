# Runbook: backup freshness alerts

All of these are warnings. Nothing is down, but a restore would lose more than
a day, or would not be possible.

| Alert suffix | Meaning | First question |
|---|---|---|
| `BackupFailed`, `SnapshotFailed` | The last run ended and reported a failure | What does its log say? |
| `BackupStale`, `SnapshotStale` | No successful run for 26 hours, so a whole daily run was missed | Did it run at all? |
| `MetricsMissing` | node_exporter is up but exports no backup metrics | Is the job deployed there? |

Both jobs prune old copies only after a fully successful run, so a failing job
does not delete the last good copy.

## PostgreSQL

Script, schedule and restore steps: `roles/postgresql/README.md` in
ansible-quasarlab. On vm119 (192.168.1.123):

```bash
tail -50 /var/log/pg_backup.log
sudo crontab -u postgres -l
findmnt /mnt/pg_backup
cat /var/lib/node_exporter/textfiles/postgresql_backup.prom
```

Retry once the cause is fixed. Run it as `postgres`, never as root, because a
root-owned metrics file cannot be replaced by the cron job:

```bash
sudo -u postgres /usr/local/bin/pg_backup.sh
```

## etcd

Script, schedule and restore steps: `roles/k8s/etcd_snapshot/README.md` in
ansible-quasarlab. On the node named in the alert:

```bash
systemctl list-timers etcd-snapshot.timer
journalctl -u etcd-snapshot.service -n 50
cat /var/lib/node_exporter/textfiles/etcd_snapshot.prom
```

Each control-plane node takes its own snapshot of the same data. One node
alerting is lost redundancy. All of them alerting means there is no recent
etcd backup.

`EtcdSnapshotMetricsMissing` on every node usually means the role is not
enabled: it installs nothing until `etcd_snapshot_recipient_cert` is set.

Retry once the cause is fixed:

```bash
sudo systemctl start etcd-snapshot.service
```
