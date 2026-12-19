# Uptime probe on the naip-agents VM

GitHub runs `.github/workflows/uptime.yml`'s 15-minute cron only a few times a day (4 runs in 45 hours,
#14), which is too few probes for H14's 99.5% judgement (24+ probes a week per workload). These units run
the same checks from the always-on naip-agents VM every 5 minutes, about 2,000 probes a week per workload.
The workflow stays as a backstop.

- `scripts/uptime.py`: the probe (Python standard library only). It sends one `uptime` event per check,
  with `source = "vm"`, to the same Grafana Cloud OTLP endpoint as the workflow. After a successful push it
  pings a dead-man heartbeat check (`NAIP_HEARTBEAT_URL_UPTIME`, naip-alerts' `HeartbeatClient`).
- `naip-uptime.service`: one run, as `agent`, with `NAIP_EVENTS_TOKEN` (and the heartbeat URL, if set)
  resolved by `op run`. `uv run --with naip-alerts` supplies the heartbeat client.
- `naip-uptime.timer`: every 5 minutes, starting 2 minutes after boot.

## Dead-man heartbeat

Grafana only hears from the probe while the VM is up, so a stopped VM, timer or probe would look like
silence, not an outage. With `NAIP_HEARTBEAT_URL_UPTIME` set, every run whose events reached Grafana pings a
heartbeat check hosted outside the VM (Healthchecks.io: 5-minute period, 15-minute grace). The check alerts
through the heartbeat service's own email and push if the pings stop. A failed push sends no ping, so a probe
that can't reach Grafana goes quiet too. Unset is a no-op, and the URL is never printed (anyone holding it can
ping the check). To turn it on, install this version of the script and service (step 3, then
`sudo systemctl daemon-reload`), then add the reference to the env file (step 2). The timer's next run reads it.

## Install (Bryan)

The token is the Grafana Cloud OTLP token the workflow uses as the `NAIP_EVENTS_TOKEN` repo secret. These
steps need root and the token, so they're Bryan's, not an agent's.

1. Put the token in the `naip-agents` 1Password vault (for example as item `naip-events`, field
   `credential`), so the VM's service account can read it.
2. Write the reference file, which holds no secret:

   ```bash
   echo 'NAIP_EVENTS_TOKEN=op://naip-agents/naip-events/credential' | sudo tee /etc/naip/uptime.env.op
   ```

   For the heartbeat, once its URL is in the vault (for example item `heartbeats`, field
   `NAIP_HEARTBEAT_URL_UPTIME`), add a second line. `op run` fails on a reference it can't resolve, so add
   it only after the item exists:

   ```bash
   echo 'NAIP_HEARTBEAT_URL_UPTIME=op://naip-agents/heartbeats/NAIP_HEARTBEAT_URL_UPTIME' | sudo tee -a /etc/naip/uptime.env.op
   ```

3. Install the script and the units from `main` (not from a branch the shared checkout happens to be on):

   ```bash
   git -C /srv/naip/repos/naip-platform fetch origin
   git -C /srv/naip/repos/naip-platform show origin/main:scripts/uptime.py | sudo install -D -m 0644 /dev/stdin /usr/local/lib/naip/uptime.py
   git -C /srv/naip/repos/naip-platform show origin/main:deploy/vm/naip-uptime.service | sudo tee /etc/systemd/system/naip-uptime.service
   git -C /srv/naip/repos/naip-platform show origin/main:deploy/vm/naip-uptime.timer | sudo tee /etc/systemd/system/naip-uptime.timer
   ```

4. Check it, then start the timer:

   ```bash
   python3 -I /usr/local/lib/naip/uptime.py --dry-run   # probes and prints, sends nothing
   sudo systemctl daemon-reload
   sudo systemctl start naip-uptime.service             # one run; expect "Grafana push: 204" or 200,
                                                        # then "Heartbeat: ok" (or "unset" without the URL)
   journalctl -u naip-uptime.service -n 10
   sudo systemctl enable --now naip-uptime.timer
   ```

When a check changes (a new workload or URL), change it in both `scripts/uptime.py` and `uptime.yml`
(`tests/test_uptime.py` fails if they differ) and repeat step 3 for the script.

## What it costs

No new service: the VM is already on. 3 events every 5 minutes is about 26,000 log lines (roughly 10 MB)
a month in Grafana Cloud Loki, next to what the apps already send.
