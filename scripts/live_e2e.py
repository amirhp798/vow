#!/usr/bin/env python3
"""End-to-end live test of Vow on GenLayer Studionet, with a written report.

    python scripts/live_e2e.py --deploy              # deploy contracts/vow.py, then run everything
    python scripts/live_e2e.py --address 0x...       # run against a contract you already deployed

The judges read a real page: the MIT license of jQuery at a fixed release tag. The run

* refuses a vow on an unreachable page and a vow whose promise is not on the page;
* activates a vow with two promises the license really makes, checking the quoted proof off-chain;
* challenges a promise that is kept (the stake goes to the author);
* rewords promises: a stronger wording and a weaker one get different delays, one is withdrawn;
* once the stronger wording binds, the page does not say it: challenge, cure window, slash
  (half of the bond to the challenger, half burned);
* lets the term end, reclaims the untouched bond and withdraws every balance.

Calls that must be rejected are fired along the way. Everything asserted is read back from the
contract. A run waits for the term to end (30 minutes by default), so plan for 35 to 45 minutes.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import platform
import sys
import traceback
import urllib.request
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import live_chain  # noqa: E402
from scripts.live_chain import (  # noqa: E402
    ChainError, FEE_BUFFER, GenLayerChain, MAX_NET_FEE, log, utc_now,
)
from scripts.live_report import Report, write_report  # noqa: E402

CONTRACT_PATH = ROOT / "contracts" / "vow.py"
REPORT_DIR = ROOT / "reports"
ACCOUNTS = ["author", "watcher", "stranger"]

PAGE_URL = "https://raw.githubusercontent.com/jquery/jquery/3.7.1/LICENSE.txt"
GONE_URL = "https://vow-e2e-no-such-host.example/terms"
BOND = 2 * 10**15
STAKE = 2 * 10**14
CURE_SECONDS = 120
NOTICE_SECONDS = 600
MIN_TERM_SECONDS = 900

PROMISE_USE = ("Anyone may use, copy, modify and sell this software free of charge, provided "
               "the copyright and permission notice is included in copies.")
PROMISE_WARRANTY = "The software is provided without warranty of any kind."
PROMISE_FALSE = "The authors pay one hundred dollars to every person who downloads this software."
STRONGER = (PROMISE_USE[:-1]
            + ", and the authors will also provide free technical support for ten years.")
WEAKER = ("The software is provided without warranty of any kind, and the authors may revoke "
          "this license at any time without notice.")

BALANCE_SETTLE_SECONDS = 60
MODEL = " (model-dependent)"


def fetch_page(url: str) -> str:
    """The evidence page as this machine sees it, for the off-chain proof check."""
    request = urllib.request.Request(url, headers={"user-agent": "vow-live-e2e/1.0"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read().decode("utf-8", errors="replace")


def comparable(text: str) -> str:
    table = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
                           "\u2013": "-", "\u2014": "-"})
    return " ".join(text.translate(table).split()).casefold()


class Run:
    def __init__(self, chain, report: Report, tag: str, term: int):
        self.chain = chain
        self.report = report
        self.term = term
        self.main_id = f"lic-{tag}"
        self.gone_id = f"gone-{tag}"
        self.false_id = f"false-{tag}"

    # ------------------------------------------------------------------ helpers
    def check(self, section, name, passed, expected, observed):
        return self.report.check(section, name, passed, expected, observed)

    def vow(self, vow_id):
        return self.chain.read("get_vow", [vow_id])

    def promise(self, number):
        return self.vow(self.main_id)["promises"][number - 1]

    def credit(self, name):
        return int(self.chain.read("get_available_credit", [self.chain.address(name)]))

    def books(self):
        return self.chain.read("get_accounting", [])

    def _exists(self, vow_id) -> bool:
        try:
            self.vow(vow_id)
            return True
        except Exception:  # noqa: BLE001
            return False

    def act(self, label, account, function, args, done: Callable[[], bool], value=0,
            attempts=3) -> bool:
        """Send a call until the state shows its effect (consensus can end undetermined)."""
        if value:
            attempts = 1             # never send value twice without knowing what happened
        for attempt in range(attempts):
            record = self.chain.write(account, function, args, value=value, label=label)
            self.report.txs.append(record)
            log(f"{label}: {record.result or '?'} {record.status} {record.link}")
            if done():
                return True
            if attempt + 1 < attempts:
                log(f"{label}: no effect yet ({record.note[:200]}); trying again")
                self.chain.sleep_until(self.chain.now() + 20, "the next attempt")
        return False

    def rejected(self, section, label, account, function, args, vow_id):
        before = (self.books(), self.vow(vow_id))
        record = self.chain.write(account, function, args, label=label, expect="revert")
        self.report.txs.append(record)
        unchanged = (self.books(), self.vow(vow_id)) == before
        self.check(section, f"rejected: {label}",
                   unchanged and record.succeeded is False,
                   "a revert that changes nothing",
                   f"{record.result or record.note[:120]}, state "
                   + ("unchanged" if unchanged else "CHANGED"))

    def verdict(self, step, outcome, proof=""):
        self.report.verdicts.append({"step": step, "outcome": outcome, "proof": proof})

    def create(self, vow_id, title, url, promises) -> bool:
        args = [vow_id, title, url, "\n".join(promises), BOND, STAKE, CURE_SECONDS,
                NOTICE_SECONDS, self.term]
        made = self.act(f"draft {vow_id}", "author", "create_vow", args,
                        lambda: self._exists(vow_id))
        return self.check("1. Drafts", f"draft {vow_id} recorded with its bonds",
                          made and self.vow(vow_id)["status"] == "draft", "draft",
                          self.vow(vow_id)["status"] if made else "missing")

    # ------------------------------------------------------------------- phases
    def fund(self):
        needs = {"author": 4 * BOND, "watcher": 2 * STAKE, "stranger": 0}
        for name, deposit in needs.items():
            want = deposit + FEE_BUFFER
            if self.chain.balance(name) < want:
                self.chain.fund(name, want)
            if not self.check("0. Setup", f"{name} is funded", self.chain.balance(name) >= want,
                              f">= {want}", self.chain.balance(name)):
                raise ChainError(f"Fund {self.chain.address(name)} with GEN on Studionet, "
                                 "then run again.")
        for name, deposit in needs.items():
            if not deposit:
                continue
            before = self.credit(name)
            self.act(f"{name} deposits", name, "deposit", [],
                     lambda: self.credit(name) == before + deposit, value=deposit)
            if not self.check("0. Setup", f"{name}'s deposit is credited",
                              self.credit(name) == before + deposit, before + deposit,
                              self.credit(name)):
                raise ChainError("A deposit did not arrive; stopping before anything depends on it")

    def refusals(self):
        section = "2. Refusals"
        for vow_id, title, url, promise, notes in (
            (self.gone_id, "Unreachable page", GONE_URL, PROMISE_WARRANTY,
             ("page_unreadable", "not_on_page:1")),
            (self.false_id, "A promise the page never made", PAGE_URL, PROMISE_FALSE,
             ("not_on_page:1",)),
        ):
            before = self.credit("author")
            if not self.create(vow_id, title, url, [promise]):
                continue
            self.act(f"activate {vow_id}", "author", "activate", [vow_id],
                     lambda: self.vow(vow_id)["note"] != "" or self.vow(vow_id)["status"] == "live")
            vow = self.vow(vow_id)
            self.verdict(f"activation of {title.lower()}", vow["note"] or vow["status"])
            model = MODEL if url == PAGE_URL else ""
            self.check(section, f"{title}: activation refused{model}",
                       vow["status"] == "draft" and vow["note"] in notes, " or ".join(notes),
                       f"{vow['status']} {vow['note']}")
            if vow["status"] == "draft":
                self.act(f"cancel {vow_id}", "author", "cancel_vow", [vow_id],
                         lambda: self.vow(vow_id)["status"] == "closed")
                self.check(section, f"{title}: cancelling returns the bond",
                           self.credit("author") == before, before, self.credit("author"))

    def activation(self) -> bool:
        section = "3. Activation"
        vow_id = self.main_id
        if not self.create(vow_id, "jQuery license terms", PAGE_URL,
                           [PROMISE_USE, PROMISE_WARRANTY]):
            return False
        self.rejected(section, "a stranger activating", "stranger", "activate", [vow_id], vow_id)
        self.act("activate the license vow", "author", "activate", [vow_id],
                 lambda: self.vow(vow_id)["status"] == "live" or self.vow(vow_id)["note"] != "")
        vow = self.vow(vow_id)
        live = self.check(section, "the page is found to state both promises" + MODEL,
                          vow["status"] == "live", "live", f"{vow['status']} {vow['note']}")
        if not live:
            if vow["status"] == "draft":
                self.act("cancel the license vow", "author", "cancel_vow", [vow_id],
                         lambda: self.vow(vow_id)["status"] == "closed")
            return False
        page = comparable(fetch_page(PAGE_URL))
        for promise in vow["promises"]:
            self.verdict(f"activation, promise {promise['number']}", "stated", promise["proof"])
            self.check(section, f"proof {promise['number']} is a passage of the real page",
                       comparable(promise["proof"]).strip(" \"'.") in page, "verbatim",
                       promise["proof"][:60])
        self.check(section, "the term runs from activation",
                   vow["expires_at"] == vow["activated_at"] + self.term,
                   vow["activated_at"] + self.term, vow["expires_at"])
        self.rejected(section, "the author challenging their own vow", "author", "challenge",
                      [vow_id, 1], vow_id)
        self.rejected(section, "reclaiming before the term ends", "author", "reclaim",
                      [vow_id], vow_id)
        self.rejected(section, "settling when nothing is open", "stranger", "settle",
                      [vow_id, 1], vow_id)
        self.rejected(section, "challenging a promise that does not exist", "watcher",
                      "challenge", [vow_id, 3], vow_id)
        return True

    def kept_challenge(self):
        section = "4. Kept"
        author, watcher = self.credit("author"), self.credit("watcher")
        self.act("challenge a kept promise", "watcher", "challenge", [self.main_id, 2],
                 lambda: self.promise(2)["challenges"] >= 1)
        promise = self.promise(2)
        self.verdict("challenge of the warranty promise", promise["finding"] or "kept",
                     promise["proof"])
        if self.check(section, "the judges find the promise kept" + MODEL,
                      promise["challenges"] == 1 and promise["status"] == "standing",
                      "standing", promise["status"]):
            self.check(section, "the challenger's stake goes to the author",
                       (self.credit("author"), self.credit("watcher"))
                       == (author + STAKE, watcher - STAKE),
                       (author + STAKE, watcher - STAKE),
                       (self.credit("author"), self.credit("watcher")))

    def amendments(self):
        section = "5. Amendments"
        vow_id = self.main_id
        sent = self.chain.now()
        self.act("strengthen promise 1", "author", "amend", [vow_id, 1, STRONGER],
                 lambda: self.promise(1)["pending_text"] == STRONGER)
        promise = self.promise(1)
        delay = promise["pending_at"] - sent
        self.check(section, "a stronger wording waits only the cure window" + MODEL,
                   promise["pending_text"] == STRONGER and delay < (CURE_SECONDS + NOTICE_SECONDS) // 2,
                   f"about {CURE_SECONDS}s", f"{delay}s")
        self.check(section, "the old wording still binds meanwhile", promise["text"] == PROMISE_USE,
                   "unchanged", promise["text"][:60])
        if self.promise(2)["status"] != "standing":
            return
        sent = self.chain.now()
        self.act("weaken promise 2", "author", "amend", [vow_id, 2, WEAKER],
                 lambda: self.promise(2)["pending_text"] == WEAKER)
        promise = self.promise(2)
        delay = promise["pending_at"] - sent
        self.check(section, "a weaker wording waits the notice window" + MODEL,
                   promise["pending_text"] == WEAKER and delay > (CURE_SECONDS + NOTICE_SECONDS) // 2,
                   f"about {NOTICE_SECONDS}s", f"{delay}s")
        if promise["pending_text"]:
            self.act("withdraw the weaker wording", "author", "amend",
                     [vow_id, 2, PROMISE_WARRANTY], lambda: self.promise(2)["pending_text"] == "")
            self.check(section, "a pending amendment can be withdrawn",
                       self.promise(2)["pending_text"] == "", "nothing pending",
                       self.promise(2)["pending_text"][:40] or "nothing pending")

    def breach(self):
        section = "6. Breach"
        vow_id = self.main_id
        promise = self.promise(1)
        if promise["pending_text"] != STRONGER:
            self.check(section, "the stronger wording is pending", False, "pending", "absent")
            return
        self.chain.sleep_until(promise["pending_at"] + 5, "the stronger wording to bind")
        if not self.check(section, "there is still time left in the term",
                          self.chain.now() < self.vow(vow_id)["expires_at"], "in term",
                          "expired: run again with a larger --term-seconds"
                          if self.chain.now() >= self.vow(vow_id)["expires_at"] else "in term"):
            return
        watcher, burned = self.credit("watcher"), int(self.books()["total_burned"])
        self.act("challenge the unmet wording", "watcher", "challenge", [vow_id, 1],
                 lambda: self.promise(1)["challenges"] >= 1)
        promise = self.promise(1)
        self.verdict("challenge of the ten-year support wording", promise["finding"] or "kept")
        if not self.check(section, "the judges find the page does not keep it" + MODEL,
                          promise["status"] == "accused" and promise["finding"] == "broken",
                          "accused / broken", f"{promise['status']} {promise['finding']}"):
            return
        self.check(section, "the case is about the wording that bound then",
                   promise["charged_text"] == STRONGER, "the stronger wording",
                   promise["charged_text"][-50:])
        self.rejected(section, "settling inside the cure window", "stranger", "settle",
                      [vow_id, 1], vow_id)
        self.rejected(section, "a second challenge while one is open", "watcher", "challenge",
                      [vow_id, 1], vow_id)
        self.chain.sleep_until(promise["cure_until"] + 5, "the cure window to close")
        self.act("settle the breach", "stranger", "settle", [vow_id, 1],
                 lambda: self.promise(1)["status"] != "accused")
        promise = self.promise(1)
        self.verdict("settlement", promise["status"], promise["proof"] if
                     promise["status"] == "standing" else "")
        if not self.check(section, "still not kept: the promise is broken" + MODEL,
                          promise["status"] == "broken", "broken", promise["status"]):
            return
        bounty = BOND // 2
        self.check(section, "the challenger gets the stake and half the bond",
                   self.credit("watcher") == watcher + bounty, watcher + bounty,
                   self.credit("watcher"))
        self.check(section, "the other half is burned",
                   int(self.books()["total_burned"]) - burned == BOND - bounty, BOND - bounty,
                   int(self.books()["total_burned"]) - burned)
        self.rejected(section, "challenging a broken promise", "watcher", "challenge",
                      [vow_id, 1], vow_id)

    def reclaim(self):
        section = "7. Term"
        vow_id = self.main_id
        vow = self.vow(vow_id)
        self.chain.sleep_until(vow["expires_at"] + 5, "the term to end")
        for promise in vow["promises"]:
            if promise["status"] == "accused":
                self.chain.sleep_until(promise["cure_until"] + 5, "an open case")
                self.act("close the open case", "stranger", "settle",
                         [vow_id, promise["number"]],
                         lambda: self.promise(promise["number"])["status"] != "accused")
        left = sum(p["bond_wei"] for p in self.vow(vow_id)["promises"])
        before = self.credit("author")
        self.act("reclaim the remaining bonds", "author", "reclaim", [vow_id],
                 lambda: self.vow(vow_id)["status"] == "closed")
        self.check(section, "the author gets back exactly the unslashed bonds",
                   self.vow(vow_id)["status"] == "closed" and self.credit("author") == before + left,
                   before + left, self.credit("author"))

    def withdrawals(self):
        section = "8. Withdrawals"
        for name in ("author", "watcher"):
            owed = self.credit(name)
            if not owed:
                continue
            native = self.chain.balance(name)
            self.act(f"{name} withdraws", name, "withdraw", [], lambda: self.credit(name) == 0,
                     attempts=2)
            deadline = self.chain.now() + BALANCE_SETTLE_SECONDS
            gained = self.chain.balance(name) - native
            while gained < owed - MAX_NET_FEE and self.chain.now() < deadline:
                self.chain.sleep_until(self.chain.now() + 10, "the transfer")
                gained = self.chain.balance(name) - native
            self.check(section, f"{name} receives the credit, less at most the fee",
                       owed - MAX_NET_FEE <= gained <= owed and self.credit(name) == 0,
                       owed, gained)
        books = self.books()
        self.check(section, "the contract is solvent", bool(books["solvent"]), True,
                   f"accounted {books['accounted']} <= balance {books['contract_balance']}")

    def run(self):
        self.fund()
        self.refusals()
        if self.activation():
            self.kept_challenge()
            self.amendments()
            self.breach()
            self.reclaim()
        self.withdrawals()


def environment_info() -> dict:
    info = {"python": platform.python_version(), "platform": platform.platform(),
            "contract_sha256": hashlib.sha256(CONTRACT_PATH.read_bytes()).hexdigest(),
            "evidence_page": PAGE_URL}
    for package in ("genlayer-py", "genlayer-test"):
        try:
            from importlib.metadata import version
            info[package] = version(package)
        except Exception:  # noqa: BLE001
            info[package] = "not installed"
    return info


def main(argv: list[str] | None = None, chain_factory: Callable | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("--address", default=os.environ.get("VOW_ADDRESS"),
                        help="deployed Vow contract (or env VOW_ADDRESS)")
    parser.add_argument("--deploy", action="store_true", help="deploy contracts/vow.py first")
    parser.add_argument("--term-seconds", type=int, default=1800,
                        help=f"term of the vow (min {MIN_TERM_SECONDS}); raise it on a slow network")
    parser.add_argument("--wait-seconds", type=int, default=900, help="per-transaction wait budget")
    parser.add_argument("--wait-until", choices=["finalized", "decided"], default="finalized")
    parser.add_argument("--rpc-url", default=os.environ.get("GENLAYER_RPC_URL"))
    parser.add_argument("--check-only", action="store_true",
                        help="only verify tooling and the deployed contract's read API")
    args = parser.parse_args(argv)

    report = Report()
    report.environment = environment_info()
    contract = args.address or ""
    exit_code = 2
    try:
        if args.term_seconds < MIN_TERM_SECONDS:
            raise ChainError(f"--term-seconds must be at least {MIN_TERM_SECONDS}")
        if bool(contract) == args.deploy and not chain_factory:
            raise ChainError("Pass exactly one of --address 0x... or --deploy")
        if args.check_only and args.deploy:
            raise ChainError("--check-only needs --address, not --deploy")
        tag = dt.datetime.now(dt.timezone.utc).strftime("%m%d%H%M%S")
        keys_file = live_chain.STATE_DIR / "accounts.json"
        state = {"keys": json.loads(keys_file.read_text()) if keys_file.exists() else {}}
        chain = (chain_factory(state) if chain_factory
                 else GenLayerChain(contract or "0x" + "0" * 40, state, args.rpc_url,
                                    args.wait_seconds, ACCOUNTS, args.wait_until))
        live_chain.STATE_DIR.mkdir(parents=True, exist_ok=True)
        keys_file.write_text(json.dumps(state["keys"], indent=2))
        if args.deploy:
            if chain.balance("author") < FEE_BUFFER:
                chain.fund("author", 2 * FEE_BUFFER)
            log("deploying contracts/vow.py")
            contract = chain.deploy(CONTRACT_PATH.read_text(encoding="utf-8"), "author")
            chain.contract = contract
            log(f"deployed at {contract}")
        info = chain.read("get_info", [])
        if not report.check("0. Setup", "the contract answers get_info as Vow",
                            info.get("name") == "Vow", "Vow", info.get("name")):
            raise ChainError("That address is not a Vow contract")
        report.environment["contract_version"] = info.get("version")
        if args.check_only:
            page = chain.read("list_vows", [0, 1])
            report.check("0. Setup", "the listing view answers", "entries" in page, "entries",
                         sorted(page))
        else:
            Run(chain, report, tag, args.term_seconds).run()
        exit_code = 0 if report.all_passed else 1
    except ChainError as error:
        report.fatal = str(error)
    except KeyboardInterrupt:
        report.fatal = "Interrupted"
        exit_code = 130
    except Exception:  # noqa: BLE001
        report.fatal = traceback.format_exc()
    finally:
        report.finished = utc_now()
        md_path, json_path = write_report(report, REPORT_DIR, contract or "(none)")
        log(f"report written: {os.path.relpath(md_path)} and {json_path.name}")
        if report.fatal:
            log("ABORTED: " + report.fatal.strip().splitlines()[-1])
        passed = sum(1 for c in report.checks if c.passed)
        log(f"{passed}/{len(report.checks)} checks passed")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
