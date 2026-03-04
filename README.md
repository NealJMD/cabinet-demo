# Cloud Cabinet — Local Demo

Multi-agent orchestration system built on the Claude Agent SDK. A deterministic Scheduler drives specialized agents through a structured pipeline with feedback loops, all communicating via a localhost web chat interface.

## Architecture

- **Chat Interface**: FastAPI + WebSocket + HTML/JS frontend on `localhost:8000`
- **Consultant**: User-facing agent (Claude Agent SDK session) — triages, scopes, delivers
- **Scheduler**: Python state machine — deterministic pipeline orchestration
- **Worker Agents**: Analyst, Supervisor, Editor, Fact Checker, Red Team

## Quick Start

### Prerequisites

- Python 3.10+
- Node.js 18+ (required by the Claude Agent SDK's bundled CLI)
- Anthropic API key

### Setup

```bash
# Clone and install
cd cloud-cabinet-demo
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# Configure
cp .env.example .env
# Edit .env and add your ANTHROPIC_API_KEY

# Run
python -m src.main
```

Open `http://localhost:8000` in your browser.

### Configuration

| Variable | Default | Description |
|---|---|---|
| `ANTHROPIC_API_KEY` | (required) | API key for Claude |
| `AGENT_MODEL` | `sonnet` | Model alias: `sonnet`, `opus`, or `haiku` |
| `PORT` | `8000` | Chat interface port |
| `WORKSPACE_DIR` | `./workspace` | Task file storage |
| `LOG_LEVEL` | `INFO` | Logging verbosity |

### Testing

```bash
# Run unit and integration tests
pytest

# Smoke test with cheap model
AGENT_MODEL=haiku python -m src.main
```

## Project Structure

```
├── src/
│   ├── main.py              # FastAPI entry point
│   ├── config.py             # Environment settings
│   ├── models.py             # Pydantic schemas
│   ├── chat/                 # Web interface
│   ├── agents/               # Agent configuration modules
│   ├── scheduler/            # State machine + pipeline
│   └── mcp_tools/            # Custom MCP tools
├── prompts/                  # Agent system prompts
├── workspace/                # Runtime data (gitignored)
└── tests/                    # Test suite
```

## Pipeline Flow

```
User → Chat UI → Consultant (triage)
  → [simple] Consultant responds directly
  → [work product] Consultant → Scheduler → Pipeline:
      Analyst → Committee (Supervisor/Editor/Fact Checker/Red Team)
      → Revision loop (if needed) → Consultant → User
```
