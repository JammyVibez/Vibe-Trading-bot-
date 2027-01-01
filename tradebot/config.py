"""Config loading with profiles.

A profile bundles a timeframe pair with the strategy parameters and the setup list
that are allowed to fire on it. `swing` runs 4h/1d, `scalp` runs 15m/1h. The same
engine and the same risk code serve both.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent


@dataclass
class Instrument:
    symbol: str
    name: str
    provider: str
    group: str = "context"
    tick: float = 0.00001
    digits: int = 5
    mt5_symbol: str = ""

    @property
    def cache_key(self) -> str:
        return self.symbol.replace("=", "_").replace("^", "_").replace("/", "_")


@dataclass
class Config:
    raw: dict[str, Any]
    instruments: list[Instrument] = field(default_factory=list)
    context: list[Instrument] = field(default_factory=list)
    active_profile: str = "swing"

    def __getitem__(self, key: str) -> Any:
        return self.raw[key]

    def profile_names(self) -> list[str]:
        return list(self.raw["profiles"].keys())

    def profile(self, name: str | None = None) -> dict[str, Any]:
        name = name or self.active_profile
        try:
            return self.raw["profiles"][name]
        except KeyError:
            raise KeyError(f"unknown profile {name!r}; have {self.profile_names()}")

    def with_profile(self, name: str) -> "Config":
        return Config(self.raw, self.instruments, self.context, name)

    @property
    def account(self) -> dict[str, Any]:
        return self.raw["account"]

    @property
    def strategy(self) -> dict[str, Any]:
        return self.profile()["strategy"]

    @property
    def timeframes(self) -> dict[str, Any]:
        return self.profile()["timeframes"]

    def cost_bps(self, group: str) -> float:
        return float(self.raw["costs_bps_per_side"].get(group, 5.0))

    def instrument(self, symbol: str) -> Instrument:
        for ins in self.instruments + self.context:
            if ins.symbol == symbol or ins.name == symbol:
                return ins
        raise KeyError(symbol)

    def tradeable(self, profile: str | None = None) -> list[Instrument]:
        """Instruments excluding context-only series."""
        return list(self.instruments)


def _parse(items: list[dict]) -> list[Instrument]:
    return [Instrument(**item) for item in items]


def load_config(path: str | os.PathLike = ROOT / "config.yaml",
                profile: str | None = None) -> Config:
    with open(path) as fh:
        raw = yaml.safe_load(fh)
    return Config(
        raw=raw,
        instruments=_parse(raw["instruments"]),
        context=_parse(raw.get("context", [])),
        active_profile=profile or raw.get("default_profile", "swing"),
    )
