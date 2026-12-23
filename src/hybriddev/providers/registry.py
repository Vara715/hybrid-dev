"""Provider registry. New providers register a class under a name - no scheduler/router changes needed."""
from __future__ import annotations

from collections.abc import Callable

from hybriddev.config.settings import Config
from hybriddev.providers.antigravity import AntigravityProvider
from hybriddev.providers.base import Capabilities, Provider
from hybriddev.providers.codex import CodexProvider
from hybriddev.providers.mock import MockProvider
from hybriddev.providers.opencode import OpenCodeProvider

_FACTORIES: dict[str, Callable[..., Provider]] = {
    "codex": CodexProvider, "antigravity": AntigravityProvider, "opencode": OpenCodeProvider, "mock": MockProvider,
}


def register_provider(name: str, factory: Callable[..., Provider]) -> None:
    _FACTORIES[name] = factory


class Registry:
    def __init__(self, cfg: Config):
        from hybriddev.plugins.loader import load_trusted
        load_trusted()  # only explicitly trusted, unmodified plugins
        self.providers: dict[str, Provider] = {}
        for name, pcfg in cfg.providers.items():
            if pcfg.enabled and name in _FACTORIES:
                self.providers[name] = _FACTORIES[name](name, pcfg)
        self.caps: dict[str, Capabilities] = {}

    async def discover_all(self) -> dict[str, Capabilities]:
        for name, p in self.providers.items():
            self.caps[name] = await p.discover()
        return self.caps
