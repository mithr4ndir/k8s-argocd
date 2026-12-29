# Runbook: backup freshness alerts

All of these are warnings. Nothing is down, but a restore would lose more than
a day, or would not be possible.

| Alert suffix | Meaning | First question |
|---|---|---|
| `BackupFailed`, `SnapshotFailed` | The last run ended and reported a failure | What does its log say? |
| `BackupStale`, `SnapshotStale` | No successful run for 26 hours, so a whole daily run was missed | Did it run at all? |
| `MetricsMissing` | node_exporter is up but exports no backup metrics | Is the job deployed there? |
| `PostgresqlBackupIncomplete` | A database that has existed for a day has no archive from the last run | Did the run skip it, or can it not be dumped? |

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

### PostgresqlBackupIncomplete

The alert names the database in `datname`. Compare what exists with what the
last run wrote:

```bash
sudo -u postgres psql -XAt -c "SELECT datname, datistemplate, datallowconn FROM pg_database"
grep postgresql_backup_dump_size_bytes /var/lib/node_exporter/textfiles/postgresql_backup.prom
grep -i error /var/log/pg_backup.log | tail
```

The script dumps every database that allows connections and is not a
template. A database outside that set is not backed up by design: drop it if
it is unused, or change its flags if it holds data worth keeping. The script
also refuses names outside `[A-Za-z0-9_-]`, which shows as an error in the log.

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
enabled: it installs nothing until `k8s_etcd_snapshot_recipient_cert` is set.

Retry once the cause is fixed:

```bash
sudo systemctl start etcd-snapshot.service
```
