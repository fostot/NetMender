# NetMender

NetMender is a Windows network diagnostics and repair suite built with `CustomTkinter`.

## Features

- Live dashboard for latency, packet loss, and DNS health
- MTU discovery and fragmentation detection
- 50-packet stability and jitter analysis
- DNS triple-check across system, Google, and Cloudflare resolvers
- TCP 443 handshake validation
- DNS provider management, including automatic provider benchmarking
- Deep repair workflow with elevation and restart prompt
- Runtime logging to `Logs\Active.log` and `Logs\History.log`

## Development

Main entry point:

- `NetMender.py`

Release builder:

- `Release-NetMender.ps1`

Installer script:

- `NetMender.iss`

Version file:

- `VERSION`

## Build And Release

Build the raw onefile executable, the installer, and refresh `C:\Apps\NetMender`:

```powershell
powershell -ExecutionPolicy Bypass -File .\Release-NetMender.ps1
```

Release outputs are written to:

- `build\release\NetMender.exe`
- `build\release\NetMender-Setup-<version>.exe`

## Installed Runtime Logs

When the app is launched from the installed location it writes:

- `Logs\Active.log`
- `Logs\History.log`

`Active.log` is intended for automation and release safety checks. `History.log` is the append-only operational trail.
