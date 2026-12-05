"""Verify the unmodified HOPE synthetic preview build in actual Chrome."""

import argparse
import functools
import hashlib
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from threading import Thread


def browser_executable(explicit):
    candidates = [explicit] if explicit else [
        "google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
    ]
    if not explicit and os.name == "nt":
        for variable in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            directory = os.environ.get(variable)
            if directory:
                candidates.append(str(Path(directory) / "Google" / "Chrome" / "Application" / "chrome.exe"))
    for candidate in candidates:
        executable = shutil.which(candidate)
        if executable:
            return executable
    raise ValueError("Chrome or Chromium is required. Set --chrome to the browser executable.")


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def main():
    if not __debug__:
        raise SystemExit("Run this verifier without Python optimization.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("preview", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--source", required=True)
    parser.add_argument("--tested")
    parser.add_argument("--chrome", help="Path to Chrome or Chromium. Defaults to browser discovery.")
    parser.add_argument("--postgres-major", type=int, choices=(16, 17), default=16)
    parser.add_argument("--require-holdouts", action="store_true")
    parser.add_argument("--require-rankings", action="store_true")
    args = parser.parse_args()
    try:
        browser = browser_executable(args.chrome)
    except ValueError as exc:
        parser.error(str(exc))
    tested = args.tested or args.source
    assets = args.preview.resolve(strict=True)
    output = args.output.resolve(strict=True)
    hashes = json.loads((assets / "FILES.sha256.json").read_bytes())
    assert set(hashes) == {"evidence.json", "index.html", "synthetic.js"}
    assert all(digest((assets / name).read_bytes()) == sha for name, sha in hashes.items())
    evidence = json.loads((assets / "evidence.json").read_bytes())
    manifest = json.loads(evidence["manifest"])
    assert manifest["source_commit"] == args.source
    assert manifest["tested_commit"] == tested
    assert len(evidence["receipts"]) == 6 and all(
        digest(raw.encode()) == manifest["receipts"][name] for name, raw in evidence["receipts"].items()
    )
    for market, bound in evidence["regime_evidence"].items():
        receipt = json.loads(bound["receipt"])
        assert digest(bound["receipt"].encode()) == bound["sha256"]
        assert receipt["market"] == market and receipt["postgres_major"] == args.postgres_major
        assert receipt["source_commit"] == args.source and receipt["tested_commit"] == tested

    screenshot = output / "standard-regime-portfolio.png"
    handler = functools.partial(SimpleHTTPRequestHandler, directory=assets)
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server, tempfile.TemporaryDirectory() as profile:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        command = [browser, "--headless=new", "--disable-background-networking", "--no-first-run",
                   "--no-default-browser-check", f"--user-data-dir={profile}", "--virtual-time-budget=7000",
                   "--window-size=1600,1550", "--dump-dom", f"--screenshot={screenshot}",
                   f"http://127.0.0.1:{server.server_port}/"]
        try:
            result = subprocess.run(command, check=True, capture_output=True, timeout=40)
        finally:
            server.shutdown()
            worker.join(timeout=3)
    dom = result.stdout.decode("utf-8")
    assert f"Source {args.source}" in dom and f"Tested {tested}" in dom
    for marker in ("Verified static evidence loaded", "INDIA · STALE · BULL_TREND", "USA · STALE · BEAR_TREND",
                   "EARNINGS_DRIFT (FAMILY_MARKET_INELIGIBLE)", "EARNINGS_DRIFT (FAMILY_REGIME_INELIGIBLE)"):
        assert marker in dom, marker
    for currency, long, short in (("INR", 236, 118), ("USD", 200, 100)):
        assert re.search(fr"Portfolio at decision \({currency}\): long {long}(?:\.0+)? · short {short}(?:\.0+)? · net {short}(?:\.0+)? ·", dom)
    assert "Gross P&amp;L" in dom and "net P&amp;L" in dom
    if args.require_holdouts:
        assert set(evidence["holdout_evidence"]) == {"INDIA", "USA"}
        expected_hypotheses = {
            "BREAKOUT": "BULL_TREND", "DEFENSIVE_RELATIVE_STRENGTH": "BEAR_TREND",
            "RSI2_REVERSAL": "SIDEWAYS", "RELATIVE_STRENGTH_RECOVERY": "RECOVERY",
        }
        for market, currency in (("INDIA", "INR"), ("USA", "USD")):
            receipts = evidence["holdout_evidence"][market]
            if "evidence" in receipts:
                receipts = {"BREAKOUT": receipts}
            else:
                assert set(receipts) == set(expected_hypotheses)
            for name, receipt in receipts.items():
                assert receipt["source_commit"] == args.source and receipt["tested_commit"] == tested
                assert digest(receipt["evidence"].encode()) == receipt["sha256"]
                assert f"{market} · {name} · {expected_hypotheses[name]} · INSUFFICIENT SAMPLE" in dom
            assert re.search(fr"net -[^\s]+ {currency} · commissions", dom)
        assert "gross profit factor UNAVAILABLE" in dom
    if args.require_rankings:
        assert set(evidence["ranking_evidence"]) == {"INDIA", "USA"}
        expected_regimes = {"BULL_TREND", "BEAR_TREND", "SIDEWAYS", "RECOVERY"}
        for market, currency in (("INDIA", "INR"), ("USA", "USD")):
            receipts = evidence["ranking_evidence"][market]
            assert set(receipts) == expected_regimes
            for regime, bound in receipts.items():
                assert digest(bound["receipt"].encode()) == bound["sha256"]
                receipt = json.loads(bound["receipt"])
                assert receipt["source_commit"] == args.source and receipt["tested_commit"] == tested
                assert receipt["research_only"] is True
                result = json.loads(receipt["result"])
                assert result["market"] == market and result["regime"] == regime
                assert result["currency"] == currency and result["research_only"] is True
                assert len(result["candidates"]) >= 2
                assert f"{market} · {regime} · {currency} · RESEARCH_ONLY" in dom
        assert "RESEARCH_ONLY · VERIFIED_COMPARABLE_CANDIDATES" in dom
        assert "Digest-verified ranking publications 8" in dom
        assert "No execution authority, PAPER authority or LIVE authority is published." in dom
    proof = {
        "scope": "STANDARD_SYNTHETIC_STATIC_PREVIEW_IN_LOCAL_CHROME",
        "source": args.source, "tested": tested, "postgres_major": args.postgres_major,
        "preview_file_sha256": hashes, "screenshot_sha256": digest(screenshot.read_bytes()),
        "regime_receipt_sha256": {market: bound["sha256"] for market, bound in evidence["regime_evidence"].items()},
        "verified": ["SIX_SCENARIO_RECEIPT_HASHES", "SEALED_REGIME_RECEIPTS", "INDEPENDENT_MARKET_ELIGIBILITY",
                     "INR_AND_USD_RECONCILED_EXPOSURE", "GROSS_AND_NET_PNL_RENDERED", "STALE_HISTORICAL_LABELS"],
    }
    if args.require_holdouts:
        proof["verified"].append("SEPARATE_MARKET_HOLDOUTS_WITH_SAMPLE_AND_COST_LABELS")
    if args.require_rankings:
        proof["verified"].append("EIGHT_RESEARCH_ONLY_RANKING_RECEIPTS_WITHOUT_EXECUTION_AUTHORITY")
    text = json.dumps(proof, sort_keys=True, separators=(",", ":")) + "\n"
    (output / "standard-chrome-verification.json").write_text(text, encoding="utf-8")
    print(text, end="")


if __name__ == "__main__":
    main()
