# GoatCounter

Self-hosted, privacy-friendly analytics for static sites. Currently fronts
[docs.herro.me](https://docs.herro.me); designed to host additional sites
behind the same instance later.

## Topology

```
visitor browser ──beacon──> NPM (192.168.1.150)
                            └─https─> gc.herro.me
                                       └─http─> 192.168.1.227:8080 (Service: goatcounter)
                                                 └─ Pod: goatcounter (namespace: dashboard)
                                                     └─ PVC: goatcounter-data (k8s-nfs, 1Gi)
                                                         └─ SQLite at
                                                            /home/user/.local/share/goatcounter/db/goatcounter.sqlite3
```

NPM terminates TLS. The pod runs plain HTTP inside the cluster.

## Operational hazards

- **Never `kubectl rollout restart`** this deployment. SQLite + NFS does not
  tolerate overlapping writers. `kubectl scale` does not hold either: ArgoCD
  self-heal reverts it. To restart safely, scale to 0 and back to 1 through
  git, as in [SQLite app shutdown](../../../docs/runbooks/sqlite-app-shutdown.md).

- Strategy is `Recreate` for the same reason. Same hazard pattern as the
  *arr apps.
- Data persistence relies on TrueNAS ZFS snapshots of the
  `flash/k8s` dataset (directory `dashboard/goatcounter-data`). Verify snapshot
  retention if you start treating the analytics as load-bearing.

## First-run bootstrap

After the manifests sync via ArgoCD and the pod is `Running`, do this once:

1. **Pick an admin password and write it to 1Password.**

   ```bash
   # Generate
   PW=$(openssl rand -base64 24)

   # Store in 1Password Infrastructure vault as item:
   #   Title: GoatCounter Admin
   #   Username: the email address the account will use
   #   Password: $PW
   #   URL: https://gc.herro.me
   op item create --vault Infrastructure --category login \
       --title "GoatCounter Admin" \
       --url "https://gc.herro.me" \
       --generate-password='letters,digits,symbols,32'
   ```

2. **Create the docs.herro.me site row inside GoatCounter.**

   ```bash
   POD=$(kubectl -n dashboard get pod -l app.kubernetes.io/name=goatcounter -o name | head -n1)
   kubectl -n dashboard exec -it "$POD" -- goatcounter db create site \
       -vhost docs.herro.me \
       -user.email "$ADMIN_EMAIL" \
       -user.password "$PW" \
       -db sqlite+/home/user/.local/share/goatcounter/db/goatcounter.sqlite3
   ```

3. **Configure NPM proxy host** at `https://192.168.1.150:81/`:

   - Domain Names: `gc.herro.me`
   - Scheme: `http`
   - Forward Hostname / IP: `192.168.1.227`
   - Forward Port: `8080`
   - Block Common Exploits: on
   - Websockets Support: on (used by the live-update dashboard)
   - SSL: Request a new Let's Encrypt certificate, Force SSL, HTTP/2,
     HSTS enabled.

   Make sure the DNS record for `gc.herro.me` resolves to the
   WAN address that NPM is published behind (same as
   `docs.herro.me` if you proxy that through NPM, or your usual
   ingress IP).

4. **Generate an API key** at `https://gc.herro.me/user/api`
   with only the `Read statistics` permission. Save it as the field
   `GoatCounter API Key` on the 1Password item that
   `apps/dashboard/homepage/externalsecret.yaml` reads. The Homepage tile uses
   it. Save it before that change is merged: one missing field stops the whole
   `homepage-api-keys` secret from syncing.

5. **The beacon** is `docs/javascripts/goatcounter.js` in the `quasarlab-docs`
   repo. It reports to `https://gc.herro.me/count`, so views appear on the
   `gc.herro.me` site, not on the `docs.herro.me` one.

## Access

- The statistics are at `https://gc.herro.me`, from the LAN and VPN only.
  Everyone else reaches only `/count` and `/count.js`. The rule is
  `npm_access_log_lan_only_hosts` in the `ansible-quasarlab` repo.
- From inside, `gc.herro.me` must resolve to NPM (a host override on the
  router). The public address does not answer from the LAN.

## Campaigns and clicks

- Links we share carry `?utm_campaign=<place>` (`resume`, `github-profile`,
  `github-portfolio`, `github-docs`, `github-k8s-argocd`). They show up under
  Campaigns.
- Clicks on links to other sites are events named `click: <host>/<path>`.
- To leave your own visits out, open `https://docs.herro.me/#toggle-goatcounter`
  once in each browser. Opening it again turns counting back on.

## Sign-in problems

GoatCounter has its own account, separate from the other lab logins. "Forgot
password?" does not work: no mail server is set, so the message only goes to the
pod log. To set a new password, run this on the command center. It shows no
prompt: type the password (8 to 50 characters) and press Enter.

```bash
kubectl exec -it -n dashboard deploy/goatcounter -- sh -c 'read -rs P; goatcounter db update user -find=1 -password="$P" -db=sqlite+/home/user/.local/share/goatcounter/db/goatcounter.sqlite3'
```

It prints nothing, even when no account matches, so check by signing in.

If "Top referrers" shows an error about converting NULL, the built-in empty row
is missing from `refs`. Put it back with `goatcounter db query`:
`insert into refs (ref_id, ref, ref_scheme) values (1, '', 'o')`.

## Upgrades

```bash
# Bump tag in values.yaml, then:
make all
git add -A
git commit -m "feat(goatcounter): bump to vX.Y.Z"
# then open a pull request
```

Verify the upstream release notes for breaking schema changes before
applying. GoatCounter runs auto-migrations on start (`-automigrate` flag),
so most bumps are safe, but always check.
