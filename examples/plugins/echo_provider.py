"""Sample PROVIDER plugin. Adds a provider named "echo" that writes the task's first line into echo.txt.
Enable it in config:  providers: { echo: { executable: echo, roles: [worker] } }"""
from hybriddev.providers.base import Capabilities, EventKind, ExecutionRequest, Provider, ProviderEvent

PLUGIN_NAME = "echo-provider"
PLUGIN_API = 1
PLUGIN_DESCRIPTION = "Sample provider that writes echo.txt (for plugin developers)"


class EchoProvider(Provider):
    async def discover(self) -> Capabilities:
        return Capabilities(installed=True, version="1", authenticated=True, execution="automated", status="experimental",
                            notes=["sample plugin provider"])

    async def execute(self, req: ExecutionRequest):
        yield ProviderEvent(kind=EventKind.STARTED)
        (req.workspace / "echo.txt").write_text(req.instructions.splitlines()[0], encoding="utf-8")
        yield ProviderEvent(kind=EventKind.FILE_CHANGE, text="echo.txt")
        yield ProviderEvent(kind=EventKind.COMPLETED)


def register(api):
    api.register_provider("echo", EchoProvider)
