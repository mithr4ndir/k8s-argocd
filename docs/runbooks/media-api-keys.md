# Replacing the media app logins and API keys

`scripts/rotate-media-keys.py` sets one login for Sonarr, Radarr, Prowlarr and
Bazarr, gives all four a new API key, and hands the keys to everything that uses
them. Use it when a key may have leaked.

## Run it

On command-center1, in a terminal, because it asks for a username and password:

```bash
scripts/rotate-media-keys.py --check   # read only
scripts/rotate-media-keys.py
scripts/rotate-media-keys.py --save-login   # only save the login the apps have now
```

- Avoid running it during imports: Sonarr, Radarr, Prowlarr and Bazarr can restart.
- Use a password you use nowhere else. Bazarr stores it as MD5.
- It saves the current keys everywhere first. If 1Password or an app refuses that,
  it stops before changing a login or key.
- If it stops after replacing keys, fix what it names and run it with `--sync`.
- The login is saved in 1Password (Infrastructure, "Media apps login") once all four
  apps accept it. `--save-login` does only that, for a login that is already set. It
  changes nothing in the apps and does not save a login that one of them refuses.
- Phone apps need the new keys by hand, from 1Password.

## Who holds which key

| Holder | Keys |
|---|---|
| Bazarr | Sonarr, Radarr |
| Prowlarr (Settings, Apps) | Sonarr, Radarr |
| Sonarr and Radarr indexers | Prowlarr |
| Jellyseerr | Sonarr, Radarr |
| 1Password, then `media/media-exporters` and `dashboard/homepage-api-keys` | All four |

A new consumer of one of these keys has to be added to the script.

## Things to know

- **Require the login for everyone.** With "Disabled for Local Addresses", Sonarr,
  Radarr and Prowlarr give their key to any LAN client at `/initialize.json`.
  Bazarr without a login puts it in its page (#273).
- **Restarts happen inside the pod.** The apps restart their own process, so the
  database is never open twice. Do not use `kubectl scale` for this: Argo CD
  self-heal can start the new pod on its own schedule.
- **Bazarr can keep an old connection to Sonarr** that retries with the old key.
  Bazarr logs `connection as been lost` every few seconds and Sonarr logs
  `SignalR was challenged` every second, while Bazarr's page says LIVE. The script
  restarts Bazarr for this.
- Prowlarr logs a few 401 errors between the new keys and its own update.
