"""Safe application configuration: test payments only, app credentials only."""

import os

from .pipeline import App
from .store import Store
from .world import WorldClient


class ConfigurationError(ValueError):
    pass


def load_config(environ=None):
    env = dict(os.environ if environ is None else environ)
    if env.get("FACTORY_TOKEN"):
        raise ConfigurationError("factory credentials are not application credentials")
    if env.get("REGISTRATION_SECRET"):
        raise ConfigurationError("registration secrets are not accepted by the runtime")
    mode = (env.get("PAYMENT_MODE") or env.get("PAYMENTS_MODE") or "TEST").upper()
    if mode != "TEST":
        raise ConfigurationError("only TEST payment mode is permitted")
    token = env.get("APP_TOKEN")
    if not token:
        raise ConfigurationError("APP_TOKEN is required")
    return {
        "app_token": token,
        "world_mcp_url": env.get("WORLD_MCP_URL") or "https://world.test.invalid/mcp",
        "policy_version": env.get("POLICY_VERSION", "1"),
        "state_dir": env.get("APP_STATE_DIR"),
        "bind": env.get("BIND", "127.0.0.1"),
        "port": int(env.get("PORT", "8080")),
        "payment_mode": mode,
    }


def build_app(environ=None):
    config = load_config(environ)
    state_dir = config["state_dir"]
    store = Store(os.path.join(state_dir, "state.sqlite")) if state_dir else Store()
    app = App(WorldClient(config["world_mcp_url"], config["app_token"]),
              store=store, policy_version=config["policy_version"])
    app.config = config
    return app
