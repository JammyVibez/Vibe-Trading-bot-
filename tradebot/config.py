"""Config loading."""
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

    @property
    def cache_key(self) -> str:
        return self.symbol.replace("=", "_").replace("^", "_").replace("/", "_")


@dataclass
class Config:
    raw: dict[str, Any]
    instruments: list[Instrument] = field(default_factory=list)
    context: list[Instrument] = field(default_factory=list)

    def __getitem__(self, key: str) -> Any:
        return self.raw[key]

    @property
    def account(self) -> dict[str, Any]:
        return self.raw["account"]

    @property
    def strategy(self) -> dict[str, Any]:
        return self.raw["strategy"]

    @property
    def timeframes(self) -> dict[str, Any]:
        return self.raw["timeframes"]

    def cost_bps(self, group: str) -> float:
        return float(self.raw["costs_bps_per_side"].get(group, 5.0))

    def instrument(self, symbol: str) -> Instrument:
        for ins in self.instruments + self.context:
            if ins.symbol == symbol or ins.name == symbol:
                return ins
        raise KeyError(symbol)


def _parse(items: list[dict]) -> list[Instrument]:
    return [Instrument(**item) for item in items]


def load_config(path: str | os.PathLike = ROOT / "config.yaml") -> Config:
    with open(path) as fh:
        raw = yaml.safe_load(fh)
    return Config(
        raw=raw,
        instruments=_parse(raw["instruments"]),
        context=_parse(raw.get("context", [])),
    )
