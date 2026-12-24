"""Shared helpers for the Vow Direct Mode tests."""

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

CONTRACT = "contracts/vow.py"
RUNNER = "v0.6.0-rc16"
NOW_TS = int(datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc).timestamp())
DAY = 24 * 60 * 60

BOND = 4 * 10**15
STAKE = 5 * 10**14
CURE = 600
NOTICE = 1800
TERM = 30 * DAY
DECISION = 3 * DAY

URL = "https://shop.example.com/terms"
QUOTES = [
    "We refund every purchase within 30 days, no questions asked.",
    "We never sell or share your personal data with anyone.",
]
PAGE = "Terms of service. " + " ".join(QUOTES) + " Questions go to our support desk."
PROMISES = [
    "Every purchase is refunded within 30 days.",
    "Personal data is never sold or shared.",
]

VERIFY = r"TASK: VERIFY PROMISES"
CHECK = r"TASK: CHECK ONE PROMISE"
COMPARE = r"TASK: COMPARE TWO WORDINGS"


def at(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")


def addr(value):
    return "0x" + bytes(value).hex().lower() if not isinstance(value, str) else value.lower()


def verify_answer(stated=(True, True), quotes=None, manipulation=False):
    quotes = quotes or QUOTES
    return json.dumps({"results": [{"stated": ok, "quote": quotes[i % len(quotes)] if ok else ""}
                                   for i, ok in enumerate(stated)],
                       "manipulation": manipulation})


def check_answer(verdict="kept", quote=None, manipulation=False):
    if quote is None:
        quote = QUOTES[0] if verdict == "kept" else ""
    return json.dumps({"verdict": verdict, "quote": quote, "manipulation": manipulation})


def compare_answer(verdict="stronger", manipulation=False):
    return json.dumps({"verdict": verdict, "manipulation": manipulation})


class World:
    def __init__(self, contract, vm, actors):
        self.c = contract
        self.vm = vm
        self.actors = actors
        self.author, self.watcher, self.stranger = actors[0], actors[1], actors[2]
        self.watcher2 = actors[3]
        self.now = NOW_TS
        self.vows = []
        self.page = PAGE
        self.answers = {VERIFY: verify_answer(), CHECK: check_answer(), COMPARE: compare_answer()}
        self.serve()

    # -------------------------------------------------------------- the outside
    def serve(self, page=..., verify=None, check=None, compare=None):
        """(Re)install the page and model answers. ``page=None`` makes the fetch fail."""
        if page is not ...:
            self.page = page
        for pattern, value in ((VERIFY, verify), (CHECK, check), (COMPARE, compare)):
            if value is not None:
                self.answers[pattern] = value
        self.vm.clear_mocks()
        if self.page is not None:
            self.vm.mock_web(r"example\.com", {"method": "GET", "status": 200, "body": self.page})
        for pattern, value in self.answers.items():
            self.vm.mock_llm(pattern, value)

    def warp(self, ts):
        self.now = ts
        self.vm.warp(at(ts))

    def later(self, seconds):
        self.warp(self.now + seconds)

    # balances: Direct Mode does not move native value, so it is mirrored here
    def _key(self):
        address = self.vm._contract_address
        return bytes(address) if hasattr(address, "__bytes__") else address

    def balance(self):
        return self.vm._balances.get(self._key(), 0)

    def call(self, who, method, *args):
        self.vm.sender = who
        return getattr(self.c, method)(*args)

    def deposit(self, who, amount):
        self.vm.sender = who
        self.vm.value = amount
        assert self.c.deposit() == amount
        self.vm.value = 0
        self.vm._balances[self._key()] = self.balance() + amount

    def withdraw(self, who):
        owed = self.credit(who)
        self.call(who, "withdraw")
        self.vm._balances[self._key()] = self.balance() - owed
        return owed

    def credit(self, who):
        return self.c.get_available_credit(addr(who))

    # ------------------------------------------------------------------ actions
    def create(self, vow_id="acme-terms", *, url=URL, promises=None, bond=BOND, stake=STAKE,
               cure=CURE, notice=NOTICE, term=TERM, title="Acme shop terms", who=None,
               fund=True):
        who = who or self.author
        promises = PROMISES if promises is None else promises
        if fund:
            self.deposit(who, bond * max(1, len(promises)))
        self.call(who, "create_vow", vow_id, title, url, "\n".join(promises), bond, stake, cure,
                  notice, term)
        self.vows.append(vow_id)

    def live(self, vow_id="acme-terms", **kwargs):
        self.create(vow_id, **kwargs)
        self.call(kwargs.get("who") or self.author, "activate", vow_id)
        assert self.vow(vow_id)["status"] == "live", self.vow(vow_id)["note"]

    def vow(self, vow_id="acme-terms"):
        return self.c.get_vow(vow_id)

    def promise(self, number=1, vow_id="acme-terms"):
        return self.vow(vow_id)["promises"][number - 1]

    def challenge(self, number=1, *, vow_id="acme-terms", who=None, fund=True):
        who = who or self.watcher
        if fund:
            self.deposit(who, self.vow(vow_id)["challenge_stake_wei"])
        self.call(who, "challenge", vow_id, number)

    def settle(self, number=1, *, vow_id="acme-terms", who=None):
        self.call(who or self.stranger, "settle", vow_id, number)

    def amend(self, text, number=1, *, vow_id="acme-terms"):
        self.call(self.author, "amend", vow_id, number, text)

    def accused(self, verdict="broken"):
        """A live vow whose first promise is under challenge."""
        self.live()
        self.serve(check=check_answer(verdict))
        self.challenge()

    # --------------------------------------------------------------- invariants
    def check_books(self):
        books = self.c.get_accounting()
        held = sum(self.credit(who) for who in self.actors)
        vows = [self.vow(v) for v in self.vows]
        bonds = sum(p["bond_wei"] for v in vows for p in v["promises"])
        stakes = sum(p["stake_wei"] for v in vows for p in v["promises"])
        assert books["total_credits"] == held
        assert books["total_bonds"] == bonds
        assert books["total_stakes"] == stakes
        assert books["contract_balance"] == books["accounted"] == (
            held + bonds + stakes + books["total_burned"])
        assert books["solvent"] is True
        return books
