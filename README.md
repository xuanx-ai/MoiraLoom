# MoiraLoom

English · [简体中文](README.zh-CN.md)

MoiraLoom is an open-source framework for multi-agent simulations. Its goal is to let humans and AI act in a shared, evolving world where each participant has limited information and authority.

**Status: offline prototype.** The package supports world state, role-specific observations, controller requests and in-memory world management.

[Framework architecture](docs/target-architecture.md) · [Market scenario (Chinese)](docs/real-estate-market.zh-CN.md)

## One House

A broker claims another buyer has offered 930,000. Your lease ends in 60 days. Compare six homes across three neighborhoods, submit an offer or play a seller and adjust asking prices. Each player has an independent market. The sample supports pause and resume within a process. Eight deterministic mock agents act after each player turn. An optional [DeepSeek Harness scenario](examples/one_house/LIVE.zh-CN.md) supports live negotiation. Time progression and settlement are still planned.

[Run the example](examples/one_house/) from the checkout with `python -m examples.one_house --chat-demo`. The standalone game 众生局 remains a separate project.

[Communication acceptance and demos (Chinese)](docs/communication-acceptance.zh-CN.md)

## Local development

The example and agent tests require access to AgentEval or its agent-runtime 0.1.0 wheel. [Integration notes](docs/agent-runtime.zh-CN.md).

Use Python 3.10 or later. Run these commands from the repository root in Windows PowerShell.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install "git+https://github.com/sunpcn/netlive-cowork-eval.git@137baebb00931c262fa1af670e2232388ea7978d#subdirectory=packages/agent-runtime"
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m moiraloom --help
.\.venv\Scripts\python.exe -m moiraloom --version
.\.venv\Scripts\python.exe -m pytest -q
```

On macOS or Linux, use `python3` for the first command and `.venv/bin/python` thereafter. Initial setup needs access to build and test dependencies. No model credentials are required.

## Repository layout

- [`src/moiraloom/core`](src/moiraloom/core) — World state, scheduling, role views and event commits
- [`src/moiraloom/controllers`](src/moiraloom/controllers) — Human input, scripts, rules and future model adapters
- [`src/moiraloom/cli`](src/moiraloom/cli) — Command-line entry point
- [`scenarios/real_estate`](scenarios/real_estate) — Real estate configuration and rules
- [`examples/one_house`](examples/one_house) — Example scripts and notes
- [`tests`](tests) — Automated tests
- [`evals`](evals) — Role behavior evaluations
- [`docs/architecture.md`](docs/architecture.md) — Architecture and extension policy

## Roadmap

- **M1** Offline transaction. Script the participants and verify private views, messages, formal offers, acceptance, settlement and event logging in memory.
- **M2** Interactive play. Choose a role and make decisions against a deadline in a Chinese-language CLI.
- **M3** AI participants. Replace rule controllers incrementally and test unauthorized actions, timeouts and invalid proposals.
- **M4** Save and replay. Reproduce recorded decisions before branching from a past state to compare outcomes.

## License

[Apache License 2.0](LICENSE)
