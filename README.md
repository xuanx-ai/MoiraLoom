# MoiraLoom

English · [简体中文](README.zh-CN.md)

MoiraLoom is an open-source framework for multi-agent simulations. Its goal is to let humans and AI act in a shared, evolving world where each participant has limited information and authority.

**Status: project scaffold.** You can install the Python package, inspect CLI help and version information, and run smoke tests. The simulation runtime and playable example are still planned.

[Framework architecture](docs/target-architecture.md)

## First example · One House

A broker reports an offer of 930,000. Who heard the claim? Was a formal offer submitted? Which offers can the seller accept now? With one listing, five roles and seven days, this example will explore the difference between messages, beliefs and world facts.

[One House](examples/one_house/) is a teaching example. The planned standalone game 众生局 will have its own gameplay code and release cycle.

## Local development

Use Python 3.10 or later. Run these commands from the repository root in Windows PowerShell.

```powershell
python -m venv .venv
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
