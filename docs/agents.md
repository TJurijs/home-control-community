# Give an assistant limited access

Open **Agents → Create token** as the owner. Choose a name and select just the devices and fields the assistant needs. Current readings, history and alerts are separate choices. History grants access to the device’s stored history. A state grant for the pump or either heating circuit also allows reading installation references. Keep private details out of those files.

Copy the token once into a private file outside the repository. On Unix make that file readable only by the owner (mode 0600). Use a different token per client. You can edit permissions or revoke a token from **Agents**. New devices require new grants.

## Example read-only request

Use a private HTTPS origin. Set `HOME_API_ORIGIN` and `HOME_API_TOKEN_FILE` in your environment to the same values as in the MCP example below. Run the following in a trusted terminal. It prints the permitted capabilities, which may contain personal device names.

```python
from pathlib import Path
import os
import requests

origin = os.environ["HOME_API_ORIGIN"]
if not origin.startswith("https://"):
    raise ValueError("Use the HTTPS dashboard origin")
token = Path(os.environ["HOME_API_TOKEN_FILE"]).read_text().strip()
response = requests.get(origin + "/api/v1/capabilities",
                        headers={"Authorization": "Bearer " + token},
                        allow_redirects=False, timeout=15)
response.raise_for_status()
print(response.json())
```

Open **Agents → API documentation** for available routes. The API reports the latest collection. Check timestamps before interpreting a value.

## Optional MCP client

Install the adapter in a dedicated Python environment with `python -m pip install ./home_mcp` from the repository root. It runs over standard input and output on the client machine. Configure your client with its actual executable and private paths.

```json
{
  "mcpServers": {
    "home": {
      "command": "/absolute/path/to/venv/bin/home-operations-mcp",
      "env": {
        "HOME_API_ORIGIN": "https://home.example.test",
        "HOME_API_TOKEN_FILE": "/absolute/private/path/home.token"
      }
    }
  }
}
```

The origin is fixed when the adapter starts. The client must be able to reach it over HTTPS. No vendor credentials belong in the adapter. Start with a prompt such as

> Check home_connection and home_capabilities. Summarize the latest permitted room temperatures and active pump alarms. Show the collection time and flag unavailable readings. Do not change settings.

The adapter does not schedule monitoring. For optional reference search, the owner can place `references/installation.json` with `title`, `confirmed`, `unresolved` and `sources` in the data directory. The optional `references/hm-split-manual.json` format is `{"pages":[{"pdf_page":1,"text":"Owner-provided text"}]}`. Include only content you may share with the selected clients.

## Write access

Controls require live mode with `HOME_ALLOW_CONTROLS=true` plus an explicit grant for the token and device. Start with owner approval for every change. Some numeric controls allow automatic changes within a configured range and owner review outside it. Device limits and expected-value checks still apply.

Each new command uses a unique idempotency key and a reason. If the response is `awaiting_approval`, open **Agents → Review changes** to see the exact request. An accepted request can still be queued. Inspect the final status before reporting success. For an uncertain result, read the device and investigate before making another request. Alarm monitoring is read-only.
