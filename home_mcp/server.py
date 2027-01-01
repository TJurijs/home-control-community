"""Official MCP SDK 2.3 stdio adapter; dashboard API remains the authority."""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Annotated, Literal

from mcp.server import MCPServer
from mcp_types import CallToolResult, TextContent, ToolAnnotations
from pydantic import Field

from . import __version__
from .client import APPROVED_ORIGIN, COMMAND_SEMANTICS, READ_SEMANTICS, HomeAPIError, HomeClient, tool_result

DeviceID = Annotated[str, Field(strict=True, min_length=1, max_length=128, pattern=r'^[A-Za-z0-9][A-Za-z0-9_.-]*$')]
Reason = Annotated[str, Field(strict=True, min_length=1, max_length=500)]
IdempotencyKey = Annotated[str, Field(strict=True, min_length=8, max_length=128, pattern=r'^[A-Za-z0-9_-]+$')]
Number = Annotated[float, Field(strict=True, allow_inf_nan=False)]
Boolean = Annotated[bool, Field(strict=True)]
Count = Annotated[int, Field(strict=True, ge=1, le=200)]
READ = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
CONTROL = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=False)


def _response(value):
    return CallToolResult(content=[TextContent(type='text', text=json.dumps(value, ensure_ascii=False, allow_nan=False))],
                          structured_content=value, is_error=not value.get('ok', False))


def create_server(client):
    server = MCPServer('home-operations', title='Home operations', version=__version__, log_level='ERROR',
        description='Scoped home monitoring and explicitly granted device controls through the dashboard API.',
        instructions=('Start with home_connection and home_capabilities. Only use device IDs and capabilities '
                      'returned for this token; never assume owner access. ' + READ_SEMANTICS + ' ' + COMMAND_SEMANTICS +
                      ' For heating advice use home_reference for installation notes, then search the optional manual and verify applicability.'
                      ' There are no router shell, credentials, native-management or arbitrary HTTP tools. '
                      'No token is supplied in tool arguments. A tool may be listed while the token denies its '
                      'specific device/control; API policy is checked on every call. No background actions or '
                      'monitoring are started by this adapter.'))

    def respond(function, *args, command=False, **kwargs):
        try:
            return _response(tool_result(function, *args, command=command, **kwargs))
        except Exception:
            # Avoid SDK traceback logging of transport/configuration objects or arbitrary upstream text.
            return _response(HomeAPIError('adapter_error', 'The adapter could not complete this call. No automatic retry was made.',
                                          uncertain=command).result())

    @server.tool(title='Check home API setup', annotations=READ, structured_output=False)
    def home_connection() -> CallToolResult:
        """Check whether a private token file is ready, without sending a network request or showing secrets."""
        try:return _response(client.connection())
        except Exception:return _response(HomeAPIError('configuration', 'Home API setup is not ready.').result())

    @server.tool(title='Discover home permissions', annotations=READ, structured_output=False)
    def home_capabilities() -> CallToolResult:
        """Verify the token and discover its exact permitted devices, read parameters and control limits. Call first."""
        return respond(client.capabilities)

    @server.tool(title='List permitted devices', annotations=READ, structured_output=False)
    def home_devices() -> CallToolResult:
        """List only devices/parameters this token can access, including effective available control limits."""
        return respond(client.devices)

    @server.tool(title='Read home state', annotations=READ, structured_output=False)
    def home_state(device_id: DeviceID | None = None) -> CallToolResult:
        """Read the latest stored permitted state, optionally for one device. Check collection timestamps; this is not a live probe."""
        return respond(client.state, device_id)

    @server.tool(title='Read device history', annotations=READ, structured_output=False)
    def home_history(device_id: DeviceID, metric: Annotated[str, Field(strict=True, max_length=64)] | None = None,
                     limit: Count = 100) -> CallToolResult:
        """Read up to 200 stored history samples for one device. History needs its own grant and may be empty."""
        return respond(client.history, device_id, metric, limit)

    @server.tool(title='Read home alerts', annotations=READ, structured_output=False)
    def home_alerts() -> CallToolResult:
        """Read permitted source-health and actual pump alarms. Unknown alarm collection is not an empty alarm list."""
        return respond(client.alerts)

    @server.tool(title='Read heating installation and manual', annotations=READ, structured_output=False)
    def home_reference(document:Literal['installation','hm-split-manual']='installation',
                       page:Annotated[int,Field(strict=True,ge=1,le=500)]|None=None,
                       query:Annotated[str,Field(strict=True,min_length=2,max_length=120)]|None=None) -> CallToolResult:
        """Read installation facts or search the owner's manual. Cite PDF pages and check applicability. References do not grant control authority."""
        return respond(client.reference,document,page,query)

    @server.tool(title='Read pump alarm details', annotations=READ, structured_output=False)
    def home_pump_alarms() -> CallToolResult:
        """Read the latest pump alarm collection and reset availability. Check collection status and timestamp before diagnosing."""
        return respond(client.pump_alarms)

    @server.tool(title='Check device command result', annotations=READ, structured_output=False)
    def home_command_status(command_id: IdempotencyKey) -> CallToolResult:
        """Read this token's submitted command result. queued/running are pending; uncertain requires readback, never an automatic retry."""
        return respond(client.command_status, command_id, command=True)

    @server.tool(title='Set thermostat target', annotations=CONTROL, structured_output=False)
    def home_set_thermostat_target(device_id: DeviceID, target_c: Number, expected_target_c: Number,
                                   reason: Reason, idempotency_key: IdempotencyKey) -> CallToolResult:
        """Submit one granted numeric Tuya thermostat target in °C, with its expected current target and a unique stable key. Returns a job, not physical confirmation."""
        return respond(client.set_thermostat_target, device_id, target_c, expected_target_c, reason, idempotency_key, command=True)

    @server.tool(title='Adjust heating curve', annotations=CONTROL, structured_output=False)
    def home_set_heating_curve(circuit: Literal['radiators', 'floors'], setting: Literal['offset', 'slope'],
                              value: Number, expected_value: Number, reason: Reason,
                              idempotency_key: IdempotencyKey) -> CallToolResult:
        """Submit one granted circuit change. Approval-required grants return awaiting_approval and an owner approval URL; no write occurs until the owner approves. Radiators=circuit1, floors=circuit2."""
        return respond(client.set_heating_curve, circuit, setting, value, expected_value, reason, idempotency_key, command=True)

    return server


def main():
    parser=argparse.ArgumentParser(description='Scoped Home Operations MCP adapter (stdio only).')
    parser.add_argument('--token-file', default=os.environ.get('HOME_API_TOKEN_FILE', os.path.expanduser('~/.config/home-control/api.token')),
                        help='Absolute path to a private token file; never pass the token itself.')
    args=parser.parse_args()
    try:
        client=HomeClient(args.token_file, origin=os.environ.get('HOME_API_ORIGIN', APPROVED_ORIGIN))
        create_server(client).run(transport='stdio')
    except HomeAPIError:
        print('Home MCP configuration invalid; check the approved origin and private token-file path.', file=sys.stderr)
        return 1
    return 0
