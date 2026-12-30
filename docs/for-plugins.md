# For other plugins

The service `command-bridge.client`, version 1.1. Never start the program yourself.

```python
class Contributor:
    id = owner = "planner"
    requires = ("command-bridge",)   # or optional = ("command-bridge",)
    optional = ()

    def register(self, api):
        api.on_ready(self._ready)

    def _ready(self, booted):
        self.bridge = booted.services.require("command-bridge.client", ">=1,<2")
```

In `plugin.toml`: `[requires] command-bridge = ">=0.1"` (or under `[optional]`, with `services.get`, which answers
`None` without this plugin). If you read a verb's own switches from `describe()` or pass `context_source` to
`fetch` or `push`, ask for service `">=1.1,<2"` and `command-bridge = ">=0.2"`.

- The interface is in [section 12 of the contract](contract.md#12-for-plugin-authors-the-service-command-bridgeclient).
- When nothing is configured, hide what depends on the bridge; never show an error banner for `not_configured` or
  `unsupported`.
- Do not hand answers to agents unless a setting of your own, in the config file, allows it (contract 12.1).
- Document the area you own in your README under "Bridge area": its verbs, their params and answers, and the area's
  version (contract 9).

**Testing without a real program** (contract 13): add your `tests/conftest.py`

```python
pytest_plugins = ["orberad.testing.isolation", "orberad_command_bridge.testing.pytest_plugin"]
```

with this repository's `src` on `PYTHONPATH`, then give the fake your area as a module (`VERBS` and
`handle(verb, request, upload)`) or as a directory of JSON files:

```python
def test_agenda(fake_bridge):
    fake_bridge.area("cal", "tests.fake_cal")
    client = fake_bridge.client()
    assert client.call("cal.list", {}, ttl=60)["ok"]
    assert fake_bridge.calls()[-1]["verb"] == "cal.list"
```
