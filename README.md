# Vow: a bond behind the words on your web page

A GenLayer Intelligent Contract. Projects make promises in public text (license terms, refund
policy, data policy, token supply) and can rewrite that text whenever they like. With Vow an
author lists promises their page makes and **locks GEN behind each one**. If a promise quietly
disappears or gets weaker, anyone can challenge it, GenLayer validators read the page, and the
bond is slashed unless the page is repaired in time.

Target: **GenLayer Studionet**, GenVM runner `v0.6.0-rc16` (`# v0.4.0` contract header).

## Where GenLayer's AI does the work

| Judgment | What validators do | Guard |
| --- | --- | --- |
| **Activation**: does the page state every promise? | Each node renders the page and judges it | A "yes" must come with a passage that code finds verbatim on the page |
| **Challenge / settlement**: is the promise still kept? | `kept`, `broken` or `unreadable` | Same quote check for `kept`; each validator checks the leader's quote on its own copy |
| **Amendment**: is the new wording at least as strong? | `stronger` or `weaker` | Decides only the delay before the new wording binds |
| **Manipulation**: is any text talking to the judges? | A flag on every judgment | Such text breaks the promise, blocks activation or rejects the amendment |

The model never writes a number and never moves money. It returns a closed verdict, and
deterministic code does the rest. Validators re-run the judgment themselves and agree on the
verdict; they do not rubber-stamp the leader's answer.

If the judges cannot produce a usable verdict, the transaction reverts: nothing is charged and
nothing changes.

## Lifecycle

```mermaid
stateDiagram-v2
    [*] --> draft: create_vow (bonds locked)
    draft --> closed: cancel_vow (bonds back)
    draft --> live: activate (page states every promise)
    live --> live: challenge / kept (stake to author)
    live --> accused: challenge / broken or unreadable
    accused --> live: settle / kept (page repaired)
    accused --> broken: settle / still not kept (slash)
    live --> closed: reclaim (after the term)
```

`accused` and `broken` are states of a single promise; the vow and its other promises stay live.

## Money rules

| Event | Result |
| --- | --- |
| Challenge, promise kept | Challenger's stake goes to the author |
| Challenge upheld at settlement | Challenger: stake + **50%** of that promise's bond. The other 50% is burned (locked forever) |
| Found `broken`, repaired inside the cure window | Challenger: stake + **10%** of the bond. Promise stands with 90% |
| Found `unreadable`, readable again later | Stake returned, bond untouched |
| No verdict obtained within 3 days of the cure window | Stake returned, no penalty |
| Term over, no open case | Author reclaims every unslashed bond |

The burn is deliberate: an author who challenges their own broken promise from a second wallet
still loses half.

All money moves through an internal ledger. `deposit()` is the only payable method;
`withdraw()` pays out. `get_accounting()` shows that the balance covers
credits + bonds + stakes + burned.

## Amendments

`amend(vow_id, number, new_text)` never takes effect immediately:

- **stronger** wording binds after the *cure window* (time to update the page);
- **weaker** wording binds after the longer *notice window* (time for readers to react);
- until then the old wording binds, and a challenge is judged against whatever binds at that moment;
- restating the current wording withdraws a pending amendment.

## Interface

Write methods:

| Method | Caller |
| --- | --- |
| `deposit()` (payable), `withdraw()` | anyone |
| `create_vow(vow_id, title, url, promises, bond_per_promise_wei, challenge_stake_wei, cure_seconds, notice_seconds, term_seconds)` | author |
| `activate(vow_id)`, `cancel_vow(vow_id)`, `amend(vow_id, number, new_text)`, `reclaim(vow_id)` | author |
| `challenge(vow_id, number)` | anyone but the author |
| `settle(vow_id, number)` | anyone |

`promises` is one string with one promise per line (1 to 5). Promise numbers start at 1.

Views: `get_info`, `get_vow`, `list_vows`, `get_available_credit`, `get_accounting`, and
`check_promise(vow_id, number, at)` which returns the binding wording and whether the promise
stands at unix time `at` (for front ends and other contracts).

`get_vow` returns stored values: from `pending_at` on, `pending_text` is the binding wording even
though `text` has not been rewritten yet.

Limits: bond per promise >= 0.001 GEN, stake >= 0.0001 GEN and <= bond, windows 2 minutes to
30 days (notice >= cure), term 10 minutes to 365 days, page text read up to 8,000 characters.

## Deploy on Studionet

**Studio UI:** open GenLayer Studio, add `contracts/vow.py`, deploy it (no constructor
arguments) and copy the address.

**Script:**

```bash
python -m pip install -r requirements.txt
python scripts/live_e2e.py --deploy        # deploys, then runs the live test
```

## Live end-to-end test

```bash
scripts/run_live_e2e.sh --deploy            # offline gate + deploy + live run
scripts/run_live_e2e.sh --address 0xYourContract
python scripts/live_e2e.py --address 0xYourContract --check-only   # read-only smoke check
```

On Windows PowerShell run `python scripts/preflight.py` and then `python scripts/live_e2e.py ...`.

The run creates three throwaway accounts (keys in `.live/`, git-ignored), funds them with the
Studionet faucet call and reads a real page: the MIT license of jQuery at tag 3.7.1. It refuses
two bad vows, activates a good one, survives a challenge on a kept promise, amends wordings, then
challenges a wording the page does not satisfy and slashes it, fires eight calls that must revert,
waits for the term to end, reclaims and withdraws. Expect 35 to 45 minutes with the default
30-minute term (`--term-seconds` changes it).

A Markdown and a JSON report are written to `reports/`, with explorer links. Pass/fail comes from
contract state, not from receipts. Checks marked *(model-dependent)* depend on what the real
validators answered; the others must pass regardless.

## Offline tests

```bash
python scripts/preflight.py
```

Runs lint, checks the ABI against `artifacts/vow.abi.json` and runs every Direct Mode test against
the real GenVM SDK with a mocked page and model: lifecycle and payouts, forged leader results and
validator disagreement, delimiter and hidden-text injection, a randomised state-machine test of
every ledger invariant, and a rehearsal of the live script on a simulated chain. The first run
downloads the pinned GenVM runner.

## Security notes and limitations

- **Cloaking.** A page owner who serves validators something other than what readers see can
  defeat any web-reading contract. Prefer a host the author cannot script per request (for
  example a raw file on a repository's main branch). A URL that can never change (a git tag, a
  content hash) cannot break either, so bond the page people actually read. The live test uses a
  tagged URL only to keep the test repeatable.
- **A quote proves presence, not meaning.** Code verifies the passage exists; what it means is
  decided by validator consensus, which can be wrong on ambiguous wording. Write short, concrete
  promises.
- **Judges can disagree with themselves.** A borderline promise found `broken` and later `kept`
  costs the author the 10% finder share even without an edit.
- **Prompt injection** is mitigated (fenced data, invisible characters stripped, manipulation flag,
  closed verdicts, quote check), not eliminated.
- **Long pages:** only the first 8,000 characters are read; point the vow at the specific document.
- A case must be settled within 3 days after its cure window, or it lapses without penalty.
- Vow is an economic commitment device, not a legal contract.

## Layout

```
contracts/vow.py          the Intelligent Contract
artifacts/vow.abi.json    ABI produced by the pinned SDK
scripts/live_e2e.py       live run (live_chain.py: network, live_report.py: report)
scripts/preflight.py      offline release gate
tests/direct/             Direct Mode tests
```
