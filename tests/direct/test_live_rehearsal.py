"""The whole live script, driven through its real ``main`` against the real contract.

A simulated chain stands on Direct Mode: each write is a contract call with a sender, value and
block time; a failing call is rolled back; the page and the model are mocked. A check that would
disagree with the contract on Studionet for a deterministic reason fails here first.
"""

import json

import pytest

import scripts.live_chain as live_chain
import scripts.live_e2e as live
from scripts.live_chain import GEN, Chain, ChainError, TxRecord
from tests.direct import support as s

TX_SECONDS = 40

LICENSE = (
    'Copyright OpenJS Foundation and other contributors, https://openjsf.org/\n\n'
    'Permission is hereby granted, free of charge, to any person obtaining\na copy of this '
    'software and associated documentation files (the\n"Software"), to deal in the Software '
    'without restriction, including\nwithout limitation the rights to use, copy, modify, merge, '
    'publish,\ndistribute, sublicense, and/or sell copies of the Software.\n\n'
    'The above copyright notice and this permission notice shall be\nincluded in all copies.\n\n'
    'THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,\nEXPRESS OR IMPLIED.\n'
)
P_USE = "to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies"
P_WARRANTY = 'THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND'


class SimChain(Chain):
    def __init__(self, vm, contract, who, fail_after=None):
        self.vm, self.contract, self.who = vm, contract, who
        self.clock = s.NOW_TS
        self.writes = 0
        self.fail_after = fail_after

    def now(self):
        return self.clock

    def sleep_until(self, timestamp, reason):
        self.clock = max(self.clock, timestamp)
        self.vm.warp(s.at(self.clock))

    def address(self, name):
        return s.addr(self.who[name])

    def balance(self, name_or_address):
        return self.vm._balances.get(self.who[name_or_address], 0)

    def fund(self, name, wei):
        self.vm.deal(self.who[name], wei)
        return True

    def read(self, function, args):
        return getattr(self.contract, function)(*args)

    def write(self, name, function, args, value=0, label="", expect="success"):
        if self.fail_after is not None and self.writes >= self.fail_after:
            raise ChainError("simulated outage")
        self.writes += 1
        record = TxRecord(label or function, self.address(name), function, expected=expect,
                          tx_hash=f"0x{self.writes:064x}", status="FINALIZED")
        self.vm.warp(s.at(self.clock))
        sender = self.who[name]
        owed = self.contract.get_available_credit(s.addr(sender))
        snapshot = self.vm.snapshot()
        key = bytes(self.vm._contract_address)
        try:
            self.vm.sender, self.vm.value = sender, value
            getattr(self.contract, function)(*args)
            moved = value - (owed if function == "withdraw" else 0)
            self.vm._balances[sender] = self.vm._balances.get(sender, 0) - moved
            self.vm._balances[key] = self.vm._balances.get(key, 0) + moved
            record.result = "FINISHED_WITH_RETURN"
        except Exception as error:  # noqa: BLE001
            self.vm.revert(snapshot)
            record.note = f"{type(error).__name__}: {error}"
            record.result = "FINISHED_WITH_ERROR"
        finally:
            self.vm.value = 0
        self.clock += TX_SECONDS
        self.vm.warp(s.at(self.clock))
        return record


def sensible_model(vm):
    vm.clear_mocks()
    vm.mock_web(r"raw\.githubusercontent\.com", {"method": "GET", "status": 200, "body": LICENSE})
    vm.mock_llm(r"(?s)TASK: VERIFY.*one hundred dollars",
                s.verify_answer((False,), [P_USE]))
    vm.mock_llm(r"(?s)TASK: VERIFY.*sell this software",
                s.verify_answer((True, True), [P_USE, P_WARRANTY]))
    vm.mock_llm(r"(?s)TASK: CHECK.*ten years", s.check_answer("broken"))
    vm.mock_llm(r"(?s)TASK: CHECK ONE.*BEGIN_UNTRUSTED_PROMISE#\w+\nThe software is provided",
                s.check_answer("kept", quote=P_WARRANTY))
    vm.mock_llm(r"(?s)TASK: COMPARE.*ten years", s.compare_answer("stronger"))
    vm.mock_llm(r"(?s)TASK: COMPARE.*revoke", s.compare_answer("weaker"))


@pytest.fixture
def harness(direct_vm, direct_deploy, actors, monkeypatch, tmp_path):
    monkeypatch.setattr(live, "REPORT_DIR", tmp_path / "reports")
    monkeypatch.setattr(live_chain, "STATE_DIR", tmp_path / ".live")
    monkeypatch.setattr(live, "fetch_page", lambda url: LICENSE)
    monkeypatch.setattr(live, "BALANCE_SETTLE_SECONDS", 0)
    direct_vm.warp(s.at(s.NOW_TS))
    contract = direct_deploy(s.CONTRACT, sdk_version=s.RUNNER)
    who = {"author": actors[0], "watcher": actors[1], "stranger": actors[2]}
    for account in who.values():
        direct_vm.deal(account, 10 * GEN)
    return direct_vm, contract, who, tmp_path


def run_live(harness, *argv, **kwargs):
    vm, contract, who, tmp_path = harness
    chain = SimChain(vm, contract, who, **kwargs)
    code = live.main(list(argv), chain_factory=lambda state: chain)
    (path,) = (tmp_path / "reports").glob("*.json")
    return code, json.loads(path.read_text()), chain


def failed(report):
    return [f"{c['section']}: {c['name']} -> {c['observed']}" for c in report["checks"]
            if not c["passed"]]


def test_the_whole_live_run_passes(harness):
    sensible_model(harness[0])
    code, report, chain = run_live(harness)
    assert failed(report) == [] and report["fatal"] == "", report["fatal"]
    assert code == 0 and report["passed"] >= 40
    assert sum(t["expected"] == "revert" for t in report["transactions"]) == 8
    books = harness[1].get_accounting()
    assert books["total_bonds"] == books["total_stakes"] == books["total_credits"] == 0
    assert books["total_burned"] == live.BOND // 2 == books["contract_balance"]


@pytest.mark.parametrize("answers", ["lenient", "broken"])
def test_a_surprising_model_fails_checks_without_stranding_money(harness, answers):
    vm = harness[0]
    sensible_model(vm)
    if answers == "lenient":     # every challenge is judged "kept"
        vm.clear_mocks()
        vm.mock_llm(r"(?s)TASK: CHECK.*ten years", s.check_answer("kept", quote=P_USE))
        vm.mock_web(r"raw\.githubusercontent", {"method": "GET", "status": 200, "body": LICENSE})
        vm.mock_llm(r"(?s)TASK: VERIFY.*one hundred dollars", s.verify_answer((False,), [P_USE]))
        vm.mock_llm(r"(?s)TASK: VERIFY.*sell this software",
                    s.verify_answer((True, True), [P_USE, P_WARRANTY]))
        vm.mock_llm(r"TASK: CHECK ONE", s.check_answer("kept", quote=P_WARRANTY))
        vm.mock_llm(r"TASK: COMPARE", s.compare_answer("stronger"))
    else:                        # the model never produces usable output
        vm.clear_mocks()
        vm.mock_web(r"raw\.githubusercontent", {"method": "GET", "status": 200, "body": LICENSE})
        vm.mock_llm(r"TASK:", "no json today")
    code, report, _ = run_live(harness)
    assert code == 1 and report["fatal"] == "", report["fatal"]
    assert failed(report)
    books = harness[1].get_accounting()
    assert books["total_stakes"] == books["total_credits"] == 0
    if answers == "lenient":
        assert books["total_bonds"] == 0     # reclaimed at the end of the term


def test_an_outage_still_writes_a_report(harness):
    sensible_model(harness[0])
    code, report, _ = run_live(harness, fail_after=12)
    assert code == 2 and "simulated outage" in report["fatal"]


def test_check_only_reads_and_writes_nothing(harness):
    code, report, chain = run_live(harness, "--check-only")
    assert code == 0 and chain.writes == 0 and failed(report) == []


@pytest.mark.parametrize("argv", [["--term-seconds", "60"]])
def test_bad_arguments_stop_before_the_network(harness, argv):
    code, report, chain = run_live(harness, *argv)
    assert code == 2 and chain.writes == 0 and report["fatal"]
