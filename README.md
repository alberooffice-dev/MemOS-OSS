# memos-oss

Open-source extensions and plugins for [MemTensor/MemOS](https://github.com/MemTensor/MemOS).

This repository collects our production plugins and server overlays that bridge MemOS with agent runtimes (Hermes, OpenClaw) and extend the core API.

## What's Inside

| Component | Path | Description |
|---|---|---|
| **Hermes Plugin** | [`plugins/hermes/`](plugins/hermes/) | Python memory provider for [Hermes Agent](https://github.com/NousResearch/hermes-agent). Keeps agent memory on a shared MemOS server instead of local SQLite. |
| **OpenClaw Plugin** | [`plugins/openclaw/`](plugins/openclaw/) | Node.js plugin for OpenClaw that integrates MemOS cloud and OSS APIs into the agent workflow. |
| **Server Overlay** | [`server/overlay/`](server/overlay/) | Python patches that extend MemOS core API with scoped agent routers and middleware (`agent_scope`, `agent_router`). |

## Quick Start

### Hermes Plugin

```bash
cd plugins/hermes
HERMES_HOME=~/.hermes ./install.sh
export MEMOS_SERVER_URL=https://memos.internal
export MEMOS_API_KEY=krlk_…
```

### OpenClaw Plugin

```bash
cd plugins/openclaw
npm install        # or copy into OpenClaw plugin directory
```

### Server Overlay

Copy the overlay files into your MemOS source tree:

```bash
cp -r server/overlay/* /path/to/memos/src/
```

## Architecture

```
┌─────────────┐     ┌─────────────┐     ┌─────────────────┐
│   Hermes    │     │   OpenClaw  │────▶│   MemOS Server  │
│   Agent     │────▶│   Plugin    │     │  (MemTensor)    │
└─────────────┘     └─────────────┘     └─────────────────┘
       │                                         ▲
       └─────────────────────────────────────────┘
                  Server Overlay (API extensions)
```

## License

Apache License 2.0 — see [LICENSE](LICENSE).

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md).

## Acknowledgements

Built on top of [MemTensor/MemOS](https://github.com/MemTensor/MemOS).
