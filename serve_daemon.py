"""kmemo panel daemon launcher.

Runs the local web review panel DETACHED from any agent session, so the panel
is always reachable at http://127.0.0.1:8765/ regardless of whether an agent
is running. Intended to be launched at login (e.g. a Startup shortcut on
Windows, a systemd user service / launchd agent on Linux/macOS).

Why a launcher file (not `python -c ...`):
  - serve.py has no __main__ entry and resolves paths via `hermes_constants`,
    which must be importable -> we add the agent root to sys.path here.
  - HERMES_HOME must be resolvable: when unset, get_hermes_home() falls back
    to ~/.hermes, so the panel may open the wrong (empty) db. Set HERMES_HOME
    in the environment to point at your Hermes home if it is not the default.

Configuration via environment variables:
  HERMES_HOME        Hermes home directory (where kmemo.db lives).
  HERMES_AGENT_ROOT  Path to the hermes-agent source tree (so hermes_constants
                     is importable). If unset, we assume it is already on
                     PYTHONPATH / installed as a package.
  KMEMO_PANEL_PORT   Port for the panel (default 8765).
"""
import os
import sys
import traceback

# Directory of this plugin (kmemo lives here).
KMEMO_DIR = os.path.dirname(os.path.abspath(__file__))

# Make the agent code (hermes_constants, etc.) importable. If HERMES_AGENT_ROOT
# is set, prepend it; otherwise rely on it already being importable.
_agent_root = os.environ.get("HERMES_AGENT_ROOT", "")
for _p in (_agent_root, KMEMO_DIR):
    if _p and _p not in sys.path:
        sys.path.insert(0, _p)

_LOG = os.path.join(KMEMO_DIR, "serve_daemon.log")
_PORT = int(os.environ.get("KMEMO_PANEL_PORT", "8765"))


def _log(msg):
    try:
        import datetime
        with open(_LOG, "a", encoding="utf-8") as f:
            f.write(f"{datetime.datetime.now().isoformat()}  {msg}\n")
    except Exception:
        pass


def main():
    import importlib.util
    serve_file = os.path.join(KMEMO_DIR, "serve.py")
    spec = importlib.util.spec_from_file_location("kmemo_serve_daemon", serve_file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    _log(f"starting kmemo panel on :{_PORT} (HERMES_HOME={os.environ.get('HERMES_HOME')})")
    mod.run_server(port=_PORT, open_browser=False)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        _log("CRASHED:\n" + traceback.format_exc())
        raise
