#!/usr/bin/env python3
"""Produce an atomic V1.1 site-input snapshot from one eight-field API acquisition."""
import argparse
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import shutil
import tempfile

import pyarrow as pa

import network_economics as web
from build_v11_datasets import (
    CATALOG, ECONOMICS, LICENSES, SOURCE_FIELDS, START, build_bundle, build_economics, require, verify,
)
from prepare_public_site import ROOT, digest, emit, read, write
from refresh_datasets import DAILY, refresh_table, validate_source
from v11_site import economics_window, reconcile

FIELDS = (*web.INPUTS, "CapMrktCurUSD")
PAGE_SIZE = 1000
AUDIT_CUTOFF = date(2026, 11, 25)
MAX_REVISED_FRACTION = 0.05


def request_url(asset, end):
    return web.source_url(asset, START[asset], end, fields=FIELDS, page_size=PAGE_SIZE)


def collect(end):
    raw, pages = {}, {}
    for asset, start in START.items():
        by_day, pages[asset] = web.collect_days(asset, start, end, fields=FIELDS, page_size=PAGE_SIZE)
        require(set(by_day) == set(web.days(start, end)), f"Missing UTC dates: {asset}")
        raw[asset] = {str(day): row for day, row in sorted(by_day.items())}
    return raw, pages


def compare(previous, rows):
    current = {(r["asset"], r["date_utc"]): r for r in rows}
    prior = {(r["asset"], r["date_utc"]): r for r in previous}
    changes = {}
    for asset in web.ASSETS:
        old = {day: row for (coin, day), row in prior.items() if coin == asset}
        new = {day: row for (coin, day), row in current.items() if coin == asset}
        missing = sorted(old.keys() - new.keys())
        require(not missing, f"Coverage regressed: {asset} missing {len(missing)} dates ({missing[:3]})")
        revised = defaultdict(list)
        source_changed = set()
        for day, before in sorted(old.items()):
            after = new[day]
            for field in (f for f in before if f not in {"asset", "date_utc"}):
                if before[field] == after[field]:
                    continue
                require(before[field] is None or after[field] is not None, f"Coverage regressed: {asset}/{day}/{field}")
                revised[field].append(str(day))
                if field in SOURCE_FIELDS:
                    source_changed.add(day)
        require(len(source_changed) <= MAX_REVISED_FRACTION * len(old),
                f"Large historical source revision: {asset}/{len(source_changed)} of {len(old)} rows")
        affected = sorted({day for dates in revised.values() for day in dates})
        changes[asset] = {
            "new_dates": list(map(str, sorted(new.keys() - old.keys()))),
            "missing_dates": [], "revised_source_rows": len(source_changed), "revised_rows": len(affected),
            "first": affected[0] if affected else None, "last": affected[-1] if affected else None,
            "fields": dict(revised),
        }
    return changes


def refresh(source, destination, end, *, now=None):
    started = now or datetime.now(timezone.utc)
    require(started.utcoffset() == timedelta(0) and end < started.date(), "Expected a completed UTC day")
    require(not destination.exists(), "Output must be a new directory")
    prior = verify(source / ECONOMICS, ECONOMICS)
    require(end >= max(r["date_utc"] for r in prior), "Coverage regressed: requested cutoff")
    raw, page_counts = collect(end)
    captured = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    economics_input = {asset: {day: {k: row[k] for k in web.INPUTS} for day, row in records.items()}
                       for asset, records in raw.items()}
    rows, coverage = build_economics(economics_input, end)
    changes = compare(prior, rows)
    incoming = [dict(asset_id=row["asset"], date_utc=row["date_utc"], is_complete_utc_day=True,
                     market_cap_usd=raw[row["asset"]][str(row["date_utc"])]["CapMrktCurUSD"],
                     transaction_count=row["transaction_count"],
                     current_supply_native=raw[row["asset"]][str(row["date_utc"])]["SplyCur"])
                for row in rows]
    reconcile(rows, {name: incoming for name in DAILY})
    collection = {asset: {"start": str(START[asset]), "end": str(end), "pages": page_counts[asset],
                          "rows": len(raw[asset])} for asset in web.ASSETS}
    report = {"observed_through_utc": str(end), "assets": collection, "revisions": changes}
    previous = read(source / ECONOMICS / "manifest.json")
    affected = {day for change in changes.values() for dates in change["fields"].values()
                for day in dates if day <= str(AUDIT_CUTOFF)}
    affected.update(v for v in previous.get("refresh", {}).get("audit_impact", {}).values() if v)
    report["audit_impact"] = {"first": min(affected, default=None), "last": max(affected, default=None)}
    with tempfile.TemporaryDirectory(dir=destination.parent) as scratch:
        stage = Path(scratch) / "inputs"
        shutil.copytree(source, stage)
        for name in DAILY:
            refresh_table(stage / name, name, incoming, end)
        if rows != prior or "refresh" not in previous:
            build_bundle(stage, ECONOMICS, rows, coverage, captured, str(end),
                         [{"publisher": LICENSES[ECONOMICS]["attribution"], "url": web.CM, "catalogue": CATALOG,
                           "license_url": "https://github.com/coinmetrics/data#license",
                           "requests": [request_url(asset, end) for asset in web.ASSETS]}],
                         {"version": web.METADATA["calculation_version"],
                          "producer_sha256": digest(Path(__file__))["sha256"],
                          "shared_formula_module_sha256": digest(Path(web.__file__))["sha256"],
                          "pyarrow": pa.__version__}, refresh=report)
        economics = economics_window(rows, read(stage / ECONOMICS / "manifest.json"))
        write(stage / web.FILENAME, economics)
        # Build and verify all public views before making the staged input snapshot available.
        emit(stage, Path(scratch) / "verify")
        stage.rename(destination)
    print(f"collection={collection} fetched_at={captured} dataset_rows={len(rows)} "
          f"new_rows={sum(len(c['new_dates']) for c in changes.values())} "
          f"revised_rows={sum(c['revised_rows'] for c in changes.values())} "
          f"revised_source_rows={sum(c['revised_source_rows'] for c in changes.values())} "
          f"revised_fields={sorted({f for c in changes.values() for f in c['fields']})}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=ROOT / "datasets")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--through", type=date.fromisoformat)
    args = parser.parse_args()
    end = args.through or datetime.now(timezone.utc).date() - timedelta(days=1)
    try:
        refresh(args.source, args.output, end)
    except Exception as exc:
        raise SystemExit(f"Unified snapshot rejected for {end}; previous snapshot retained: {exc}") from exc


if __name__ == "__main__":
    main()
