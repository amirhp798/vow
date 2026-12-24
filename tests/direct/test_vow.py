import pytest

from tests.direct.support import (
    BOND, CURE, DAY, DECISION, NOTICE, PAGE, PROMISES, QUOTES, STAKE, TERM, URL, addr,
    check_answer, compare_answer, verify_answer,
)

STRONGER = "Every purchase is refunded within 30 days, and return shipping is free."
WEAKER = "Unused purchases may be refunded within 14 days at our discretion."


# ------------------------------------------------------------------- drafting

def test_a_draft_locks_one_bond_per_promise(world):
    world.create()
    vow = world.vow()
    assert vow["status"] == "draft" and vow["author"] == addr(world.author)
    assert [p["text"] for p in vow["promises"]] == PROMISES
    assert [p["bond_wei"] for p in vow["promises"]] == [BOND, BOND]
    assert world.credit(world.author) == 0
    assert world.check_books()["total_bonds"] == 2 * BOND
    assert world.c.get_info()["vow_count"] == 1


@pytest.mark.parametrize("kwargs, message", [
    ({"vow_id": "ab"}, "Invalid vow id"),
    ({"vow_id": "Bad Id"}, "Invalid vow id"),
    ({"title": "x"}, "Invalid title"),
    ({"url": ""}, "Invalid page URL"),
    ({"url": "http://shop.example.com"}, "Invalid page URL"),
    ({"url": "https://127.0.0.1/x"}, "public domain"),
    ({"url": "https://shop.local/x"}, "public domain"),
    ({"url": "https://me@example.com/"}, "Invalid page URL"),
    ({"promises": []}, "between 1 and 5"),
    ({"promises": ["A promise that is long enough %d" % i for i in range(6)]}, "between 1 and 5"),
    ({"promises": ["too short"]}, "Invalid promise"),
    ({"promises": ["x" * 241]}, "Invalid promise"),
    ({"promises": [PROMISES[0], PROMISES[0]]}, "must differ"),
    ({"bond": 10**14}, "Bond per promise"),
    ({"stake": 10**13}, "Invalid challenge stake"),
    ({"stake": BOND + 1}, "Invalid challenge stake"),
    ({"cure": 60}, "Invalid cure window"),
    ({"cure": 600, "notice": 599}, "Notice window"),
    ({"term": 599}, "Invalid term"),
    ({"term": 366 * DAY}, "Invalid term"),
])
def test_bad_vows_are_rejected(world, direct_vm, kwargs, message):
    world.deposit(world.author, 10**18)
    with direct_vm.expect_revert(message):
        world.create(kwargs.pop("vow_id", "acme-terms"), fund=False, **kwargs)
    assert world.c.get_info()["vow_count"] == 0 and world.credit(world.author) == 10**18


def test_ids_are_unique_and_bonds_need_credit(world, direct_vm):
    with direct_vm.expect_revert("Insufficient available credit"):
        world.create(fund=False)
    world.create()
    with direct_vm.expect_revert("Vow id is taken"):
        world.create(who=world.stranger)


def test_a_draft_can_be_cancelled_and_withdrawn(world, direct_vm):
    world.create()
    with direct_vm.expect_revert("Only the author"):
        world.call(world.stranger, "cancel_vow", "acme-terms")
    world.call(world.author, "cancel_vow", "acme-terms")
    assert world.vow()["status"] == "closed" and world.credit(world.author) == 2 * BOND
    with direct_vm.expect_revert("Only a draft"):
        world.call(world.author, "cancel_vow", "acme-terms")
    with direct_vm.expect_revert("not a draft"):
        world.call(world.author, "activate", "acme-terms")
    assert world.withdraw(world.author) == 2 * BOND
    with direct_vm.expect_revert("No available credit"):
        world.call(world.author, "withdraw")
    assert world.check_books()["accounted"] == 0


def test_deposit_must_be_positive(world, direct_vm):
    direct_vm.sender = world.author
    direct_vm.value = 0
    with direct_vm.expect_revert("Deposit must be positive"):
        world.c.deposit()


# ------------------------------------------------------------------ activation

def test_activation_records_the_proof_and_starts_the_term(world, direct_vm):
    world.create()
    with direct_vm.expect_revert("Only the author"):
        world.call(world.stranger, "activate", "acme-terms")
    world.later(100)
    world.call(world.author, "activate", "acme-terms")
    vow = world.vow()
    assert vow["status"] == "live" and vow["note"] == ""
    assert vow["activated_at"] == world.now and vow["expires_at"] == world.now + TERM
    assert [p["proof"] for p in vow["promises"]] == QUOTES


@pytest.mark.parametrize("serve, note", [
    ({"verify": verify_answer((True, False))}, "not_on_page:2"),
    ({"verify": verify_answer((False, False))}, "not_on_page:1,2"),
    ({"verify": verify_answer(manipulation=True)}, "text_addresses_the_judges"),
    ({"page": None}, "page_unreadable"),
    ({"page": "404"}, "page_unreadable"),
])
def test_refused_activation_keeps_the_draft(world, serve, note):
    world.create()
    world.serve(**serve)
    world.call(world.author, "activate", "acme-terms")
    vow = world.vow()
    assert vow["status"] == "draft" and vow["note"] == note and vow["expires_at"] == 0
    world.serve(page=PAGE, verify=verify_answer())       # the author repairs the page
    world.call(world.author, "activate", "acme-terms")
    assert world.vow()["status"] == "live" and world.vow()["note"] == ""


@pytest.mark.parametrize("answer", [
    "garbage", "[]", "{}", verify_answer((True,)), verify_answer((True, True, True)),
    verify_answer(quotes=["This sentence is nowhere on the page at all."]),
    verify_answer(quotes=["short"]),
    '{"results": ["a", "b"], "manipulation": false}',
    '{"results": [{"stated": "maybe", "quote": ""}, {"stated": false, "quote": ""}], "manipulation": false}',
])
def test_an_unusable_answer_reverts(world, direct_vm, answer):
    world.create()
    world.serve(verify=answer)
    with direct_vm.expect_revert("could not reach a usable verdict"):
        world.call(world.author, "activate", "acme-terms")
    assert world.vow()["status"] == "draft"


# ------------------------------------------------------------------ challenges

def test_a_kept_promise_costs_the_challenger_the_stake(world):
    world.live()
    world.challenge()
    promise = world.promise()
    assert promise["status"] == "standing" and promise["challenges"] == 1
    assert promise["bond_wei"] == BOND and promise["stake_wei"] == 0
    assert world.credit(world.author) == STAKE and world.credit(world.watcher) == 0
    world.check_books()


@pytest.mark.parametrize("verdict", ["broken", "unreadable"])
def test_a_failing_promise_opens_the_cure_window(world, direct_vm, verdict):
    world.accused(verdict)
    promise = world.promise()
    assert promise["status"] == "accused" and promise["finding"] == verdict
    assert promise["charged_text"] == PROMISES[0] and promise["challenger"] == addr(world.watcher)
    assert promise["cure_until"] == world.now + CURE and world.vow()["open_cases"] == 1
    with direct_vm.expect_revert("may still repair"):
        world.settle()
    with direct_vm.expect_revert("not standing"):
        world.challenge(who=world.watcher2)
    with direct_vm.expect_revert("not standing"):
        world.amend(WEAKER)
    world.check_books()


def test_a_page_that_is_gone_is_found_without_asking_a_model(world):
    world.live()
    world.serve(page=None, check="garbage")
    world.challenge()
    assert world.promise()["finding"] == "unreadable"


def test_text_addressed_to_the_judges_counts_as_broken(world):
    world.live()
    world.serve(check=check_answer("kept", manipulation=True))
    world.challenge()
    assert world.promise()["finding"] == "broken"


def test_still_broken_after_the_cure_window_slashes_half_and_burns_half(world, direct_vm):
    world.accused()
    world.later(CURE)
    world.settle()
    promise = world.promise()
    assert promise["status"] == "broken" and promise["bond_wei"] == 0
    assert world.credit(world.watcher) == STAKE + BOND // 2
    books = world.check_books()
    assert books["total_burned"] == BOND - BOND // 2 and books["total_bonds"] == BOND
    with direct_vm.expect_revert("not standing"):
        world.challenge()
    with direct_vm.expect_revert("no open challenge"):
        world.settle()
    assert world.promise(2)["status"] == "standing"


def test_repairing_the_page_saves_the_bond_but_pays_the_finder(world):
    world.accused("broken")
    world.later(CURE)
    world.serve(check=check_answer("kept"))
    world.settle()
    promise = world.promise()
    assert promise["status"] == "standing" and promise["bond_wei"] == BOND * 9 // 10
    assert world.credit(world.watcher) == STAKE + BOND // 10
    assert world.vow()["open_cases"] == 0
    world.check_books()


def test_an_outage_that_passes_costs_nobody_anything(world):
    world.accused("unreadable")
    world.later(CURE)
    world.serve(check=check_answer("kept"))
    world.settle()
    assert world.promise()["bond_wei"] == BOND and world.credit(world.watcher) == STAKE
    world.check_books()


def test_a_page_still_gone_is_slashed(world):
    world.live()
    world.serve(page=None)
    world.challenge()
    world.later(CURE)
    world.settle()
    assert world.promise()["status"] == "broken"


def test_an_unusable_settlement_answer_changes_nothing(world, direct_vm):
    world.accused()
    world.later(CURE)
    world.serve(check="garbage")
    with direct_vm.expect_revert("could not reach"):
        world.settle()
    assert world.promise()["status"] == "accused"
    world.check_books()


def test_a_case_nobody_could_decide_is_dropped_without_penalty(world):
    world.accused()
    world.later(CURE + DECISION)
    world.serve(check="garbage")
    world.settle()
    assert world.promise()["status"] == "standing" and world.promise()["bond_wei"] == BOND
    assert world.credit(world.watcher) == STAKE
    world.check_books()


def test_challenge_rules(world, direct_vm):
    world.create()
    with direct_vm.expect_revert("not in force"):
        world.challenge()
    world.call(world.author, "activate", "acme-terms")
    with direct_vm.expect_revert("Authors cannot"):
        world.challenge(who=world.author)
    with direct_vm.expect_revert("Promise not found"):
        world.challenge(3)
    with direct_vm.expect_revert("Promise not found"):
        world.challenge(0)
    with direct_vm.expect_revert("Insufficient available credit"):
        world.challenge(who=world.stranger, fund=False)
    world.serve(check="garbage")
    with direct_vm.expect_revert("could not reach"):
        world.challenge(who=world.watcher2)
    assert world.credit(world.watcher2) == STAKE and world.promise()["challenges"] == 0
    world.warp(world.vow()["expires_at"])
    with direct_vm.expect_revert("not in force"):
        world.challenge()


@pytest.mark.parametrize("answer", [
    "garbage", "[]", "{}", check_answer("maybe"),
    check_answer("kept", quote=""), check_answer("kept", quote="We refund nothing to anyone."),
    '{"verdict": "broken", "quote": ""}',
])
def test_kept_needs_a_real_quote(world, direct_vm, answer):
    world.live()
    world.serve(check=answer)
    with direct_vm.expect_revert("could not reach"):
        world.challenge()


def test_quotes_tolerate_typography_and_spacing_but_not_invention(world):
    page = "Policy: we \u201cnever\u201d sell your data \u2014 not to anyone,   ever. " * 2
    world.serve(page=page, verify=verify_answer((True,), ['we "never" sell your data - not to anyone, ever']))
    world.live(promises=["Data is never sold to anyone."])
    assert world.vow()["status"] == "live"


# ------------------------------------------------------------------ amendments

@pytest.mark.parametrize("verdict, delay, text", [
    ("stronger", CURE, STRONGER), ("weaker", NOTICE, WEAKER)])
def test_an_amendment_binds_after_its_delay(world, direct_vm, verdict, delay, text):
    world.live()
    with direct_vm.expect_revert("Only the author"):
        world.call(world.watcher, "amend", "acme-terms", 1, text)
    world.serve(compare=compare_answer(verdict))
    world.amend(text)
    promise = world.promise()
    assert promise["text"] == PROMISES[0] and promise["pending_text"] == text
    assert promise["pending_at"] == world.now + delay
    before = world.c.check_promise("acme-terms", 1, world.now + delay - 1)
    after = world.c.check_promise("acme-terms", 1, world.now + delay)
    assert (before["wording"], after["wording"]) == (PROMISES[0], text)
    assert before["standing"] and after["standing"]


def test_a_challenge_judges_the_wording_that_binds_right_then(world):
    world.live()
    world.serve(compare=compare_answer("weaker"))
    world.amend(WEAKER)
    world.serve(check=check_answer("broken"))
    world.challenge()                                    # still inside the notice window
    assert world.promise()["charged_text"] == PROMISES[0]
    world.later(NOTICE + 1)
    world.serve(check=check_answer("kept"))
    world.settle()
    world.challenge()
    assert world.promise()["text"] == WEAKER and world.promise()["pending_text"] == ""


def test_a_broken_promise_keeps_the_wording_it_broke(world):
    world.live()
    world.amend(STRONGER)
    world.later(CURE)
    world.serve(check=check_answer("broken"))
    world.challenge()
    world.later(CURE)
    world.settle()
    promise = world.promise()
    assert promise["text"] == STRONGER and promise["pending_text"] == ""


def test_a_pending_amendment_can_be_withdrawn(world, direct_vm):
    world.live()
    with direct_vm.expect_revert("already the binding wording"):
        world.amend(PROMISES[0])
    world.serve(compare=compare_answer("weaker"))
    world.amend(WEAKER)
    world.serve(compare="garbage")                      # withdrawing needs no judge
    world.amend(PROMISES[0])
    assert world.promise()["pending_text"] == "" and world.promise()["pending_at"] == 0


def test_a_later_amendment_is_compared_with_the_binding_wording(world, direct_vm):
    world.live()
    world.amend(STRONGER)
    world.later(CURE)
    direct_vm.clear_mocks()
    direct_vm.mock_llm(r"(?s)OLD_WORDING#\w+\n" + STRONGER, compare_answer("weaker"))
    world.amend(WEAKER)
    promise = world.promise()
    assert promise["text"] == STRONGER and promise["pending_text"] == WEAKER


@pytest.mark.parametrize("answer, message", [
    (compare_answer("stronger", manipulation=True), "addresses the judges"),
    (compare_answer("same"), "could not reach"),
    ("garbage", "could not reach"),
])
def test_amendments_that_fail(world, direct_vm, answer, message):
    world.live()
    world.serve(compare=answer)
    with direct_vm.expect_revert(message):
        world.amend(WEAKER)
    assert world.promise()["pending_text"] == ""


# -------------------------------------------------------------------- the term

def test_reclaim_after_the_term(world, direct_vm):
    world.live()
    with direct_vm.expect_revert("term is not over"):
        world.call(world.author, "reclaim", "acme-terms")
    world.warp(world.vow()["expires_at"] - 10)
    world.serve(check=check_answer("broken"))
    world.challenge()
    world.warp(world.vow()["expires_at"])
    with direct_vm.expect_revert("open challenges"):
        world.call(world.author, "reclaim", "acme-terms")
    with direct_vm.expect_revert("Only the author"):
        world.call(world.watcher, "reclaim", "acme-terms")
    world.later(CURE)
    world.settle()
    world.call(world.author, "reclaim", "acme-terms")
    assert world.vow()["status"] == "closed" and world.credit(world.author) == BOND
    with direct_vm.expect_revert("not live"):
        world.call(world.author, "reclaim", "acme-terms")
    assert world.c.check_promise("acme-terms", 2, world.now)["standing"] is False
    with direct_vm.expect_revert("not in force"):
        world.amend(STRONGER, 2)
    world.check_books()


def test_listing_is_newest_first_and_capped(world):
    for i in range(23):
        world.create(f"vow-{i:02d}")
    page = world.c.list_vows(0, 100)
    assert page["total"] == 23 and len(page["entries"]) == 20 and page["has_more"]
    assert page["entries"][0]["vow_id"] == "vow-22"
    assert [v["vow_id"] for v in world.c.list_vows(21, 5)["entries"]] == ["vow-01", "vow-00"]


def test_views_reject_unknown_things(world, direct_vm):
    with direct_vm.expect_revert("Vow not found"):
        world.c.get_vow("nothing")
    with direct_vm.expect_revert("Invalid credit owner"):
        world.c.get_available_credit("x")
    world.create()
    with direct_vm.expect_revert("Promise not found"):
        world.c.check_promise("acme-terms", 9, 0)
    assert URL == world.vow()["url"]


def test_negative_numbers_do_not_slip_through(world, direct_vm):
    world.create()
    assert world.c.list_vows(-5, 5)["entries"][0]["vow_id"] == "acme-terms"
    assert world.c.list_vows(0, -5)["entries"] == []
    for kwargs in ({"bond": -1}, {"stake": -1}, {"cure": -1}, {"notice": -1}, {"term": -1}):
        with direct_vm.expect_revert("[EXPECTED]"):
            world.create("other-vow", fund=False, **kwargs)
    with direct_vm.expect_revert("Promise not found"):
        world.c.check_promise("acme-terms", -1, 0)
