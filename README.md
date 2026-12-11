# multi-rpg-engine

An engine to play multiple RPGs with AI as a game master. The current Starforged development skeleton serves a local health page and exercises SQLite in tests. Setup requires Python 3.12 with `venv` and `pip`. The initial dependency install uses PyPI. Running the app and tests requires no API credentials or external services.

## Unix shell

From the repository root:

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -c constraints.txt '.[test]'
.venv/bin/python -m pytest
.venv/bin/python -m uvicorn starforged.web:app --host 127.0.0.1 --port 8765
```

## Windows PowerShell

From the repository root. Virtual environment activation is optional.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -c constraints.txt ".[test]"
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m uvicorn starforged.web:app --host 127.0.0.1 --port 8765
```

## Verify and stop

Open <http://127.0.0.1:8765/>. The page says **Starforged development skeleton** and should report **Backend is healthy.** <http://127.0.0.1:8765/health> returns HTTP 200 with `{"status":"ok"}`. This checks the HTTP service. The SQLite check runs separately in pytest using temporary files.

Press **Ctrl+C** in the server terminal to stop it. If the port is occupied, stop the process you started or choose another port and update the browser URL. If a module is missing, rerun installation with the same virtual environment interpreter you use for launch. If the page reports a failed health check, confirm the server is running and open `/health` directly to diagnose the response.

## Stack and boundaries

Python 3.12 is the supported minor release. FastAPI 0.128.0 and Pydantic 2.12.5 keep the HTTP boundary typed. Uvicorn 0.40.0 runs the ASGI app on loopback. SQLite comes from Python’s standard library. pytest 9.0.2 and HTTPX 0.28.1 cover the SQLite check and in-process HTTP tests. `pyproject.toml` pins the direct dependencies and build backend, and `constraints.txt` pins transitive versions for the documented install. After editing source, rerun the install command and restart the server to pick up changes.

The `web` module serves the API and a bundled vanilla HTML page. The `persistence` module only exercises SQLite initialization and reload with a caller-supplied scratch file. Future rules will resolve mechanics independently, world code will manage domain facts, the controller will orchestrate actions, persistence will own atomic commits, and the AI adapter will return validated proposals. See [Design](docs/DESIGN.md) for the approved boundaries.
