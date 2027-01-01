# Set up a private installation

Use one dashboard process per data directory. Start with an unconnected installation, then add one provider at a time. Stop the demo before starting the real dashboard on the same port.

## Python 3.12

Create and activate a virtual environment in the checkout. On Windows use `.venv\Scripts\Activate.ps1` in place of the second command.

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install .
python -m network_dashboard init
python -m network_dashboard serve
```

The first command after installation prompts twice for an owner password of 14–256 characters. Initialization refuses a nonempty directory. The default storage directory is `~/.home-control`. To change it, set `HOME_DATA_DIR` to an absolute path for every command. On Unix create the directory with mode 0700 or let the app create it. Windows uses the current account’s DPAPI storage. On Unix keep `storage.key` private alongside the other protected files and keep a separate secure backup. See [data handling](../SECURITY.md).

## Docker Compose

The live configuration mounts a named data volume and uses the same local-only port mapping as the demo. From the checkout, run

```sh
docker compose -f compose.yaml -f compose.live.yaml run --build --rm dashboard init
docker compose -f compose.yaml -f compose.live.yaml up -d
```

Use both files for all live commands. For setup commands such as `solar`, stop the live service first with `docker compose -f compose.yaml -f compose.live.yaml stop`. Repeat the first command above with `solar` in place of `init`, then start the service again. Keep the named volume when taking the service down. Plain `docker compose up` starts the disposable demo.

## Access and collection

Open [http://127.0.0.1:8080](http://127.0.0.1:8080) on the host. For other devices use a private HTTPS reverse proxy that preserves the Host header and forwards the full application including the API. Set `HOME_PUBLIC_ORIGIN` to the exact browser origin, such as `https://home.example.test`, without a trailing slash. Restart the dashboard. Keep port 8080 private. Only use HTTP on loopback. The standalone MCP client requires HTTPS.

Open **Connections** after signing in. The collector defaults to 30 minutes. The dashboard saves changes to this interval. `HOME_POLL_SECONDS` sets the initial interval in seconds. A separate worker checks pump alarms every five minutes when configured, subject to provider backoff. An unavailable check leaves alarm status unknown. Review current alerts through the dashboard or scoped API. No push delivery is included.

### myUplink

Enter your own application client identifier and secret under **Connections → myUplink**. The app uses the client credentials flow and requests read access for collection. Verify the SHK200S and compare the readings with the actual controller before enabling any changes.

| Reading | Circuit 1 | Circuit 2 |
| --- | --- | --- |
| Supply | 40071 | 40007 |
| Return | 40152 | 40129 |
| Target | 43009 | 43008 |
| Slope | 47007 | 47006 |
| Offset | 47011 | 47010 |

The displayed supply curve uses controller readouts and interpolated values. Slopes 11–15 are shape estimates. Set `CURVE_1_PREVIEW_MAX` or `CURVE_2_PREVIEW_MAX` in °C to reflect your controller’s ceiling. These change the preview only. The defaults are 55 and 45. A pin keeps the starting estimate for comparison while you adjust the preview. The green dot is the reported target at the recorded outdoor temperature.

### SOLARMAN Smart

Obtain approved app credentials from the provider. Stop the service and run `python -m network_dashboard solar`. Enter the app ID and secret at the prompts. Set `SOLARMAN_TIMEZONE` to your IANA time zone for daily boundaries. It defaults to UTC. If your account has multiple plants, set `SOLARMAN_PLANT` to the unique plant name. Restart the service and enter your account email and password under **Connections → SOLARMAN Smart**.

The connector stores a password digest for provider sign-in. Treat that digest as sensitive. The connector limits reads to at most one every ten minutes. Hourly power is derived from stored samples. Completed daily totals are collected over time. A new installation does not import historical production from before setup.

### Tuya Smart Life

This connector uses Tuya’s device sharing flow and EU API endpoint. You need a compatible sharing application with its own `TUYA_CLIENT_ID` and `TUYA_SCHEMA`. A Smart Life login alone is insufficient. Supply these environment variables during enrollment and when serving. Stop the service, then run

```sh
python -m network_dashboard tuya-begin
```

Open the private QR file indicated by the command on a trusted device. Scan in Smart Life and check the requesting application before approving. Then run `python -m network_dashboard tuya-check` and restart. For Docker, use the same live Compose files for both enrollment commands. To retrieve the temporary QR locally, run `docker compose -f compose.yaml -f compose.live.yaml run --rm -T --entrypoint cat dashboard /home/dashboard/data/smart-life/authorization.png > authorization.png` in a private directory using a binary-safe shell. Remove the local copy after enrollment.

## Optional controls

Leave `HOME_ALLOW_CONTROLS` unset for monitoring. Set it to `true` and restart to enable supported owner controls and make them available for explicit agent grants. Verify model, limits and circuit mappings first. The dashboard compares the expected value before applying a change. If the result is uncertain, read again before taking any further action. A preview is local until you click the corresponding **Apply** button. No automated reset is provided.

## Troubleshooting

- **Unexpected host** usually means the address differs from the configured public origin. Check the hostname, protocol, port and proxy Host header.
- **No history** is normal before the first successful collection. Check the connection status and the latest collection time. Some charts require more than one distinct reading.
- **Startup refuses the data directory** can indicate an existing process, unexpected ownership or overly broad permissions. Keep a single service instance. Avoid creating a second key for existing encrypted data.
- **Health checks** use `/healthz` for the process and `/readyz` for configuration and persistence. Vendor reachability is checked separately.
