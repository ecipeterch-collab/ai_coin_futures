"""Dry-run self-reliance: no keys for paper `run`, live public market data.

Regression tests for the Binance futures-testnet migration: paper mode must
not depend on API keys or on the legacy testnet hosts.
"""

import sys

import pytest

import exchange
import main
from config import Settings, keys_required


class FakeRunner:
    instances = []

    def __init__(self, settings):
        self.settings = settings
        FakeRunner.instances.append(self)
        self.started = False

    def run_forever(self):
        self.started = True


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv("BINANCE_API_KEY", raising=False)
    monkeypatch.delenv("BINANCE_API_SECRET", raising=False)
    monkeypatch.delenv("DRY_RUN", raising=False)
    monkeypatch.delenv("TESTNET", raising=False)
    FakeRunner.instances = []
    yield


def test_keys_required_matrix():
    assert keys_required("run", Settings(dry_run=True)) is False
    assert keys_required("run", Settings(dry_run=False)) is True
    assert keys_required("balance", Settings(dry_run=True)) is True
    assert keys_required("close", Settings(dry_run=True)) is True
    assert keys_required("price", Settings()) is False
    assert keys_required("signal", Settings()) is False
    assert keys_required("status", Settings()) is False


def test_run_dry_without_keys_starts(monkeypatch):
    monkeypatch.setenv("DRY_RUN", "true")
    monkeypatch.setattr(sys, "argv", ["main.py", "run"])
    monkeypatch.setattr(main, "FuturesRunner", FakeRunner)
    main.main()
    assert len(FakeRunner.instances) == 1
    assert FakeRunner.instances[0].settings.dry_run is True
    assert FakeRunner.instances[0].started is True


def test_run_live_without_keys_exits(monkeypatch):
    monkeypatch.setenv("DRY_RUN", "false")
    monkeypatch.setattr(sys, "argv", ["main.py", "run"])
    monkeypatch.setattr(main, "FuturesRunner", FakeRunner)
    with pytest.raises(SystemExit) as excinfo:
        main.main()
    assert excinfo.value.code == 1
    assert FakeRunner.instances == []


class FakeEx:
    def __init__(self):
        self.sandbox = None

    def set_sandbox_mode(self, on):
        self.sandbox = on

    def load_markets(self):
        pass


class FakeCcxt:
    def __init__(self):
        self.ex = FakeEx()

    def binanceusdm(self, _cfg):
        return self.ex


def test_dry_run_ignores_sandbox(monkeypatch):
    fake = FakeCcxt()
    monkeypatch.setattr(exchange, "ccxt", fake)
    exchange.FuturesClient(Settings(dry_run=True, testnet=True))
    assert fake.ex.sandbox is None


def test_live_testnet_uses_sandbox(monkeypatch):
    fake = FakeCcxt()
    monkeypatch.setattr(exchange, "ccxt", fake)
    exchange.FuturesClient(Settings(dry_run=False, testnet=True))
    assert fake.ex.sandbox is True


def test_live_prod_uses_no_sandbox(monkeypatch):
    fake = FakeCcxt()
    monkeypatch.setattr(exchange, "ccxt", fake)
    exchange.FuturesClient(Settings(dry_run=False, testnet=False))
    assert fake.ex.sandbox is None
