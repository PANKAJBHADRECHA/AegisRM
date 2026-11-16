import os

from .engine import Fault


def reject_live_activation(api_key=None):
    key = (api_key or "").strip().lower()
    if not key or any(marker in key for marker in ("placeholder", "replace", "example", "your-key", "your_key", "changeme", "dummy")):
        raise Fault("PLACEHOLDER_KEY", "A missing or placeholder key cannot activate a live provider", 503)
    raise Fault("LIVE_NOT_READY", "Live providers are disabled until pricing, vendor and safety gates are approved", 503)


def offline_enabled():
    mode = os.environ.get("RM_PROVIDER_MODE", "disabled")
    if mode not in ("disabled", "offline"):
        reject_live_activation(os.environ.get("OPENAI_API_KEY"))
    if mode != "offline" or os.environ.get("RM_PROVIDER_KILL_SWITCH", "1") != "0":
        raise Fault("PROVIDER_DISABLED", "Provider jobs are disabled; deterministic workbench remains available", 503)


class DisabledAdapter:
    def generate(self, context, deadline):
        reject_live_activation(os.environ.get("OPENAI_API_KEY"))


class FakeProvider:
    def __init__(self, response=None, actual_units=1):
        self.response, self.actual_units = response, actual_units
        self.calls = 0

    def generate(self, context, deadline):
        self.calls += 1
        result = self.response if self.response is not None else context["expected"]
        return {"result": result, "actual_units": self.actual_units}
