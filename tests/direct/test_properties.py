"""Randomised play: any caller, any method, any time, any model answer, any page.

After every step the ledger balances, state moves only along allowed edges, a rejected call has
changed nothing, and nothing fails except with the contract's own ``[EXPECTED]`` revert.
"""

import collections
import os
import random

import pytest

from tests.direct.support import (
    BOND, DAY, DECISION, PAGE, PROMISES, STAKE, check_answer, compare_answer, verify_answer,
)

SEEDS = int(os.environ.get("VOW_FUZZ_SEEDS", "8"))
STEPS = int(os.environ.get("VOW_FUZZ_STEPS", "250"))
FIRST = int(os.environ.get("VOW_FUZZ_FIRST", "0"))
REACHED = collections.Counter()

VOW_MOVES = {None: {"draft"}, "draft": {"draft", "live", "closed"}, "live": {"live", "closed"},
             "closed": {"closed"}}
PROMISE_MOVES = {None: {"standing"}, "standing": {"standing", "accused"},
                 "accused": {"accused", "standing", "broken"}, "broken": {"broken"}}
WORDINGS = [
    "Every purchase is refunded within 60 days.",
    "Unused purchases may be refunded at our discretion.",
    "Personal data is never sold, shared or rented.",
    PROMISES[0], PROMISES[1],
]


def randomise_outside(rng, world):
    page = rng.choice([PAGE] * 12 + [None, "404"])
    verify = rng.choice([verify_answer()] * 8 + [verify_answer((True, False)), "garbage",
                                                 verify_answer(manipulation=True)])
    check = rng.choice(
        [check_answer("kept")] * 4 + [check_answer("broken")] * 4
        + [check_answer("unreadable"), check_answer("kept", manipulation=True), "garbage",
           check_answer("kept", quote="Invented passage, not on the page.")])
    compare = rng.choice([compare_answer("stronger")] * 3 + [compare_answer("weaker")] * 3
                         + [compare_answer("weaker", manipulation=True), "garbage"])
    world.serve(page=page, verify=verify, check=check, compare=compare)


def observe(world):
    return {
        "books": world.c.get_accounting(),
        "credits": [world.credit(who) for who in world.actors[:4]],
        "vows": {name: world.vow(name) for name in world.vows},
    }


def check_state(world, before, after):
    books = after["books"]
    promises = [p for v in after["vows"].values() for p in v["promises"]]
    assert books["total_credits"] == sum(after["credits"])
    assert books["total_bonds"] == sum(p["bond_wei"] for p in promises)
    assert books["total_stakes"] == sum(p["stake_wei"] for p in promises)
    assert books["contract_balance"] == books["accounted"] and books["solvent"]
    assert books["total_burned"] >= before["books"]["total_burned"]
    for name, vow in after["vows"].items():
        old = before["vows"].get(name)
        assert vow["status"] in VOW_MOVES[old["status"] if old else None]
        assert vow["open_cases"] == sum(p["status"] == "accused" for p in vow["promises"])
        assert (vow["expires_at"] > 0) == (vow["activated_at"] > 0)
        for index, promise in enumerate(vow["promises"]):
            was = old["promises"][index] if old else None
            assert promise["status"] in PROMISE_MOVES[was["status"] if was else None]
            accused = promise["status"] == "accused"
            assert bool(promise["challenger"]) == accused == (promise["stake_wei"] > 0)
            assert bool(promise["pending_text"]) == (promise["pending_at"] > 0)
            assert 0 <= promise["bond_wei"] <= BOND
            if promise["status"] == "broken" or vow["status"] == "closed":
                assert promise["bond_wei"] == 0
            if was:
                assert promise["bond_wei"] <= was["bond_wei"]     # a bond never grows back
                if accused and was["status"] == "accused":
                    assert promise["charged_text"] == was["charged_text"]


def pick(rng, world, state):
    live = [n for n in world.vows if state["vows"][n]["status"] != "closed"]
    if not live or (len(world.vows) < 12 and rng.random() < 0.06):
        name = f"vow-{len(world.vows)}"
        return "create_vow", name, world.author, (
            name, "Terms", "https://shop.example.com/terms", "\n".join(PROMISES), BOND, STAKE,
            rng.choice([120, 600]), rng.choice([600, 1800]), rng.choice([3600, 30 * DAY]))
    name = rng.choice(world.vows if rng.random() < 0.05 else live)
    vow = state["vows"][name]
    number = rng.choice([1, 2])
    accused = [p["number"] for p in vow["promises"] if p["status"] == "accused"]
    if vow["status"] == "draft":
        method = rng.choice(["activate"] * 8 + ["cancel_vow", "challenge", "reclaim"])
    else:
        method = rng.choice(["challenge"] * 8 + ["settle"] * 6 + ["amend"] * 4
                            + ["reclaim", "activate", "cancel_vow", "withdraw"])
    if method == "settle" and accused:
        number = rng.choice(accused)
    who = world.author if method in ("activate", "cancel_vow", "amend", "reclaim") else (
        rng.choice([world.watcher, world.watcher2, world.stranger]))
    if rng.random() < 0.08:
        who = rng.choice(world.actors[:4])
    args = {"challenge": (name, number), "settle": (name, number), "withdraw": (),
            "amend": (name, number, rng.choice(WORDINGS))}.get(method, (name,))
    return method, name, who, args


def advance(rng, world, state, method, name, args):
    vow = state["vows"].get(name)
    if vow and method == "settle" and rng.random() < 0.7:
        due = vow["promises"][args[1] - 1]["cure_until"]
        if rng.random() < 0.15:
            due += DECISION
        if due > world.now:
            world.warp(due + rng.choice([-1, 0, 0, 1]))
    elif vow and method == "reclaim" and vow["expires_at"] > world.now and rng.random() < 0.5:
        world.warp(vow["expires_at"])
    elif rng.random() < 0.3:
        world.later(rng.choice([1, 119, 120, 600, 1800]))


@pytest.mark.parametrize("seed", range(FIRST, FIRST + SEEDS))
def test_random_play_keeps_every_invariant(world, direct_vm, seed):
    rng = random.Random(seed)
    for who in world.actors[:4]:
        world.deposit(who, 10**19)
    state = observe(world)
    for step in range(STEPS):
        randomise_outside(rng, world)
        method, name, who, args = pick(rng, world, state)
        advance(rng, world, state, method, name, args)
        owed = world.credit(who) if method == "withdraw" else 0
        try:
            world.call(who, method, *args)
        except Exception as error:  # noqa: BLE001
            assert "[EXPECTED]" in str(error), f"step {step} {method}: {error!r}"
            assert observe(world) == state, f"step {step}: rejected {method} changed state"
            continue
        if method == "create_vow":
            world.vows.append(name)
        if method == "withdraw":
            direct_vm._balances[world._key()] = world.balance() - owed
        after = observe(world)
        check_state(world, state, after)
        if method == "settle":
            was = state["vows"][name]["promises"][args[1] - 1]
            now = after["vows"][name]["promises"][args[1] - 1]
            REACHED["settled:" + now["status"]] += 1
            REACHED["finder"] += now["bond_wei"] not in (0, was["bond_wei"])
        REACHED[method] += 1
        state = after

    # Liveness: every bond and stake can still reach its owner or the burn.
    world.later(400 * DAY)
    world.serve(page=PAGE, check=check_answer("broken"))
    for name in world.vows:
        for promise in world.vow(name)["promises"]:
            if promise["status"] == "accused":
                world.call(world.stranger, "settle", name, promise["number"])
        status = world.vow(name)["status"]
        if status != "closed":
            world.call(world.author, "cancel_vow" if status == "draft" else "reclaim", name)
    books = world.check_books()
    assert books["total_bonds"] == books["total_stakes"] == 0
    for who in world.actors[:4]:
        if world.credit(who):
            world.withdraw(who)
    assert world.check_books()["accounted"] == books["total_burned"] == world.balance()


def test_the_random_play_reached_every_path():
    if SEEDS < 8 or STEPS < 250 or not REACHED:
        pytest.skip("coverage is asserted on the full default run")
    for mark in ("activate", "cancel_vow", "challenge", "settle", "amend", "reclaim", "withdraw",
                 "settled:standing", "settled:broken", "finder"):
        assert REACHED[mark] > 0, f"{mark} never happened: {dict(REACHED)}"
