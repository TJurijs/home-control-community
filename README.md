# Home Control Community

A self-hosted dashboard for heating, room temperatures and solar production. Compare a room with outdoor conditions, pin a point on a heating curve, or give an assistant access to selected readings.

![Sample dashboard with two heating circuits, three rooms and solar generation](docs/dashboard.png)

## Try it in a minute

With Git and Docker Compose installed, run

```sh
git clone https://github.com/TJurijs/home-control-community.git
cd home-control-community
docker compose up --build
```

Open [http://127.0.0.1:8080](http://127.0.0.1:8080) and sign in with **`sample-home-only`**. Use that exact address. The demo runs on loopback with a disposable database, synthetic measurements and device writes disabled. Stop with Ctrl+C. Keep the demo private since everyone has its password.

Try these three things.

1. Open a room’s **History**, turn on the outdoor overlay and zoom with the mouse wheel.
2. Select an axis on a heating graph to pin a reference. Change the slope or offset to preview how the curve moves. Select the pin’s × to clear it.
3. Open **Agents** and create a read-only token for one room. Explore the API documentation in the dashboard. Demo tokens disappear with the demo.

Prefer Python? With Python 3.12 in a fresh virtual environment, run `python -m pip install .` followed by `python -m network_dashboard demo`.

## Connect your own equipment

Follow the [installation and connection guide](docs/setup.md) to create a private home with your own password. Live mode starts with controls disabled. All three vendor connections are optional and use their respective cloud services.

| Integration | What it provides | Compatibility |
| --- | --- | --- |
| myUplink | Supply, return, heating curves, electrical readings and alarm checks | Exactly one SHK200S in the account with matching point IDs |
| Tuya Smart Life | Room readings, battery status and selected thermostat targets | Sharing SDK, approved application and supported EU endpoint |
| SOLARMAN Smart | Power, energy today and generation history collected over time | Approved API application and a uniquely identifiable plant |
| REST and MCP | Scoped access for assistant clients and review of proposed changes | [Agent setup and examples](docs/agents.md) |

This is an early community release. Verify sensor assignments and parameter units against your installation. Curves are estimates. The original controller mapping assumes radiators on circuit 1 and floors on circuit 2. Router administration, alarm resets and external alert delivery are outside this edition. The app is designed for a trusted private network.

## Development

From a clean checkout in a virtual environment with Python 3.12 and Node.js 22 or newer, run

```sh
python -m pip install ".[test]"
python -m unittest discover -s tests
node --test tests/*.cjs
python -m playwright install chromium
python tests/browser_smoke.py
```

The FastAPI application is in `network_dashboard/web.py`. Device mapping lives in `myuplink.py`, `smartlife.py` and `solarman.py`. SQLite history lives in `telemetry.py`. The dashboard uses browser JavaScript and SVG, with no frontend build step. The [MCP adapter](home_mcp/) installs separately.

Contributions are welcome, especially additional parameter mappings with anonymized fixtures. Use simulated measurements and fictitious identifiers in reports. See [security and data handling](SECURITY.md).

Released under the [MIT License](LICENSE). Independent community project. Names of third-party services identify their integrations.
