# Runbook: Watchdog dead man's switch (healthchecks.io)

The lab alerts through Prometheus, then Alertmanager, then Discord. If any of
those is down, nothing alerts at all. The Watchdog closes that gap from the
outside: the lab pings healthchecks.io every few minutes, and healthchecks.io
raises the alarm when the pings stop.

## The chain

| Hop | Where it is defined | What it does |
|---|---|---|
| 1. `Watchdog` alert | kube-prometheus-stack stock rule, group `general.rules` (`expr: vector(1)`) | Always firing while Prometheus evaluates rules |
| 2. Route | `infrastructure/monitoring/alertmanager-config.yaml`, route `alertname = "Watchdog"` | Sends it to receiver `healthchecks`: `group_wait: 0s`, `group_interval: 1m`, `repeat_interval: 2m` |
| 3. Receiver | same file, receiver `healthchecks` | `webhook_configs` POST to the URL in `url_file: /etc/alertmanager/secrets/healthchecks-watchdog/url`, `send_resolved: false` |
| 4. URL file | `kube-prometheus-stack/values.yaml`, `alertmanager.alertmanagerSpec.secrets: [healthchecks-watchdog]` | The operator mounts Secret `healthchecks-watchdog` at `/etc/alertmanager/secrets/healthchecks-watchdog/` |
| 5. Secret | `infrastructure/monitoring/healthchecks-watchdog-externalsecret.yaml` | ESO copies the ping URL from 1Password (vault Infrastructure, store `onepassword-infrastructure`) into key `url`, refreshed every 24h |
| 6. healthchecks.io | the check's own settings, outside git | Any request to the ping URL counts as a ping. When none arrives within period plus grace, it notifies its integrations |

Alertmanager checks repeats only on a `group_interval` tick, so pings arrive
about every 3 minutes, not every 2. With two replicas, only one sends: the
cluster's notification log deduplicates.

## Read-only checks

None of these print the ping URL. Do not print it.

```bash
# 1. Watchdog firing (1 series, alertstate=firing)
#    PromQL: ALERTS{alertname="Watchdog"}

# 5. ESO synced and the key present (prints key names and sizes only)
kubectl -n monitoring get externalsecret healthchecks-watchdog
kubectl -n monitoring describe secret healthchecks-watchdog | sed -n '/^Data/,$p'

# 3. Sends and failures. The metrics carry no receiver label, so Discord
#    and healthchecks are summed: subtract what discord-alert-proxy logs.
#    PromQL: sum(increase(alertmanager_notifications_total{integration="webhook"}[1h]))
#    PromQL: sum by (reason) (increase(alertmanager_notifications_failed_total{integration="webhook"}[1h])) > 0
kubectl -n monitoring logs deploy/discord-alert-proxy --since=1h | grep -c 'POST /webhook'
```

The Alertmanager image is distroless, so `kubectl exec` has no shell to look
at the mounted file. A missing or unreadable file shows up as
`reason="fileReadError"` in the failed counter instead.

`AlertmanagerFailedToSendAlerts` (stock `alertmanager.rules`) fires on a
sustained failure rate for any integration, webhook included, and goes to
Discord.

## Evidence, 2026-12-14

- `ALERTS{alertname="Watchdog"}` firing. ExternalSecret `Ready=True`
  (`SecretSynced`), last refresh 03:39Z. Secret key `url` is 56 bytes, the
  length of `https://hc-ping.com/` plus a UUID.
- Webhook sends in the last hour: 22, of which discord-alert-proxy received 3,
  so about 19 went to healthchecks.io, one every ~3 minutes. Steady at 3.2 per
  10 minutes with no Discord traffic. Zero failures of any reason in 24h.
- 7 days: 133 failed webhook sends, all on 12-09 to 12-13, concentrated on
  12-11 01:39 to 02:39Z and 12:39 to 13:09Z (`other` and `serverError`). The
  metrics cannot say which receiver; those windows match the
  discord-alert-proxy changes that day.
- Prometheus itself had no data from 01:05 to 02:50Z on 12-14 (node reboots),
  so the Watchdog stopped for about 1h45m. That is exactly the outage the
  switch exists for.

## Not verifiable from the lab

These need the healthchecks.io dashboard or its API key, which lives in
1Password and is not read by automation here:

- The check's last ping time as healthchecks.io recorded it.
- Its period and grace. They must be longer than the ~3 minute ping interval
  and shorter than you are willing to be blind.
- Which integrations it notifies, and whether it did notify during the
  2026-12-14 01:05 to 02:50Z gap. If it did not, the switch is not working,
  whatever the lab side shows.
