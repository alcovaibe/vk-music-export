"""Separate verified upstream coverage from monitor execution correctness."""
from collections import Counter
import os
from pathlib import Path
import re
import store_metadata

# Explicit external-response categories, not a blanket exception suppression.
EXTERNAL = frozenset({
    "network", "response-too-large", "unsafe-redirect", "insecure-redirect",
    "unexpected-response", "page-unverifiable", "github-rate-limited",
    "legal-document-unverifiable", "legal-document-redirect",
    "legal-browser-document-redirect", "legal-browser-document-unverifiable",
    "legal-browser-document-redirect-timeout", "legal-browser-document-redirect-return-timeout",
    "legal-browser-challenge", "legal-browser-access-denied",
    "legal-browser-network", "legal-browser-navigation-timeout",
    "store-invalid-json", "store-version-unavailable", "store-listing-unverifiable",
    "store-listing-unavailable", "rustore-metadata-package-missing",
    "store-package-mismatch", "rustore-page-identity-missing",
    "store-session-unavailable", "store-region-unverified",
    "store-negative-control-unverified",
})


def classify(source, snapshot=None, failure=None, deferred=False):
    if deferred:
        return "deferred", "server-cooldown"
    if failure:
        if source.get("store") == "galaxy-store" and store_metadata.unresolved_failure_code(failure):
            return "unresolved", store_metadata.catalog_reason(failure) or "catalog-not-verified"
        if (failure in EXTERNAL or re.fullmatch(r"http-[345]\d\d", failure)
                or re.fullmatch(r"unexpected-api-error-\d+", failure)):
            return "unverified", failure
        # Unknown errors, invalid snapshots and browser/driver infrastructure
        # failures remain red, even on experimental sources.
        return "internal-error", failure
    if not snapshot:
        return "internal-error", "missing-snapshot"
    if snapshot.get("listing") == "unresolved":
        return "unresolved", snapshot.get("catalog_reason","catalog-not-verified")
    if source.get("store") == "appgallery" and source.get("scope") == "experimental-zone":
        if snapshot.get("listing") != "listed" or not snapshot.get("version"):
            return "unverified", "store-listing-unverifiable"
        echo = snapshot.get("appgallery", {}).get("country_echo")
        if echo and echo != source.get("region"):
            return "unverified", "store-region-unverified"
        if echo:
            return "experimental", "card-observed-country-match"
        return "experimental", "card-observed-region-unverified"
    if source.get("scope", "").startswith("experimental-"):
        return "experimental", "region-not-verified"
    return "verified", ""


def publish(selected, outcomes):
    ids = [s["id"] for s in selected]
    if not ids or len(ids) != len(set(ids)) or set(outcomes) != set(ids):
        raise RuntimeError("Incomplete or inconsistent CI probe execution")
    counts = Counter(status for status, _ in outcomes.values())
    if set(counts) - {"verified","unverified","experimental","unresolved","deferred","internal-error"}:
        raise RuntimeError("Unexpected CI probe status")
    verified = counts["verified"]
    lines = ["## Upstream probe report", "",
             f"Verified: **{verified}/{len(ids)}**. This measures observations, not availability or installation guarantees.",
             "", "| Status | Count |", "|---|---:|"]
    for status in ("verified","unverified","experimental","unresolved","deferred","internal-error"):
        lines.append(f"| {status} | {counts[status]} |")
    lines += ["", "| Source | Status | Reason |", "|---|---|---|"]
    for name in ids:
        status, reason = outcomes[name]
        # Unknown reasons are intentionally not emitted verbatim.
        safe = reason if re.fullmatch(r"[a-z0-9-]{0,100}",reason) else "invalid-error-category"
        lines.append(f"| {name} | {status} | {safe or '-'} |")
        if status != "verified":
            annotation = "error" if status == "internal-error" else "warning"
            if status == "experimental" and reason.startswith("card-observed-"):
                annotation = "notice"
            print(f"::{annotation}::{name}: {status}; {safe}")
    lines += ["", "A successful CI probe means its execution completed without an internal error. "
              "Unverified sources are NOT successful observations. Use strict audit for complete coverage.", ""]
    print(f"CI probe coverage: {verified}/{len(ids)} verified; "
          + "; ".join(f"{k}={v}" for k,v in sorted(counts.items())))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with Path(summary).open("a", encoding="utf-8") as handle:
            handle.write("\n".join(lines))
    if counts["internal-error"]:
        raise RuntimeError("Internal monitor probe failure; inspect source diagnostics")
