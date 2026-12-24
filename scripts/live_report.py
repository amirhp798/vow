"""Checks, the run report, and its Markdown / JSON rendering for the live end-to-end run."""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from scripts.live_chain import EXPLORER_ADDRESS, log, utc_now


@dataclass
class Check:
    section: str
    name: str
    passed: bool
    expected: str
    observed: str


@dataclass
class Report:
    started: str = field(default_factory=utc_now)
    finished: str = ""
    environment: dict = field(default_factory=dict)
    checks: list = field(default_factory=list)
    txs: list = field(default_factory=list)
    verdicts: list = field(default_factory=list)
    fatal: str = ""

    def check(self, section: str, name: str, passed: bool, expected: Any, observed: Any) -> bool:
        self.checks.append(Check(section, name, bool(passed), str(expected), str(observed)))
        log(("PASS " if passed else "FAIL ")
            + f"{section}: {name} (expected {expected}, saw {observed})")
        return bool(passed)

    @property
    def all_passed(self) -> bool:
        return not self.fatal and bool(self.checks) and all(c.passed for c in self.checks)


def _row(values: list) -> str:
    cells = [str(value).replace("|", "\\|").replace("\n", " ") for value in values]
    return "| " + " | ".join(cells) + " |"


def write_report(report: Report, directory: Path, contract: str) -> tuple[Path, Path]:
    directory.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    json_path = directory / f"live-e2e-{stamp}.json"
    md_path = directory / f"live-e2e-{stamp}.md"
    passed = sum(1 for c in report.checks if c.passed)
    failed = len(report.checks) - passed
    payload = {
        "started": report.started, "finished": report.finished, "contract": contract,
        "environment": report.environment, "passed": passed, "failed": failed,
        "fatal": report.fatal, "checks": [c.__dict__ for c in report.checks],
        "transactions": [dict(t.__dict__, link=t.link) for t in report.txs],
        "verdicts": report.verdicts,
    }
    json_path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")

    lines = [
        f"# Vow live end-to-end report - {'PASS' if report.all_passed else 'FAIL'}", "",
        "- Network: GenLayer Studionet",
        f"- Contract: [{contract}]({EXPLORER_ADDRESS}{contract})",
        f"- Started / finished (UTC): {report.started} / {report.finished}",
        f"- Checks: **{passed} passed, {failed} failed**",
    ]
    lines += [f"- {key}: `{value}`" for key, value in report.environment.items()]
    if report.fatal:
        lines += ["", "## Run aborted", "", "```", report.fatal, "```"]
    if report.verdicts:
        lines += ["", "## What the judges decided", "",
                  _row(["Step", "Outcome", "Passage quoted from the page"]),
                  _row(["---"] * 3)]
        lines += [_row([v["step"], v["outcome"], v["proof"] or "-"]) for v in report.verdicts]
    lines += ["", "## Checks", "", _row(["Result", "Section", "Check", "Expected", "Observed"]),
              _row(["---"] * 5)]
    lines += [_row(["PASS" if c.passed else "**FAIL**", c.section, c.name, c.expected,
                    c.observed]) for c in report.checks]
    lines += ["", "## Transactions", "",
              _row(["#", "Step", "Function", "Result", "Status", "Seconds", "Tx"]),
              _row(["---"] * 7)]
    for number, tx in enumerate(report.txs, 1):
        link = f"[{tx.tx_hash[:12]}...]({tx.link})" if tx.tx_hash else (tx.note or "-")
        expected = " (expected revert)" if tx.expected == "revert" else ""
        lines.append(_row([number, tx.label + expected, f"`{tx.function}`", tx.result or "-",
                           tx.status or "-", tx.seconds, link]))
    lines += ["", "## Notes", "",
              "- Pass/fail is decided from state read back from the contract, not from receipts.",
              "- `FINISHED_WITH_ERROR` on a step marked *expected revert* is the desired outcome.",
              "- Checks named *(model-dependent)* depend on what the real LLM answered. The rules "
              "around the model are covered by the checks without that label."]
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return md_path, json_path
