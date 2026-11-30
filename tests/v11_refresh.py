"""Unified publication and network interruption checks."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, localcontext
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from build_v11_datasets import ECONOMICS, SOURCE_FIELDS, verify
import network_economics as web
from prepare_public_site import digest, validate_source, read
import refresh_v11 as unified


def baseline():
    source = ROOT / "datasets"
    stored = verify(source / ECONOMICS, ECONOMICS)
    capital, _, _ = validate_source(source / "privacy_market_daily", "privacy_market_daily",
                                    read(source / "privacy_market_daily" / "manifest.json"))
    cap = {(row["asset_id"], row["date_utc"]): row["market_cap_usd"] for row in capital}
    raw = {asset: {} for asset in web.ASSETS}
    for row in stored:
        asset, day = row["asset"], row["date_utc"]
        raw[asset][str(day)] = {key: row[column] for column, (key, _, _) in SOURCE_FIELDS.items()}
        raw[asset][str(day)]["CapMrktCurUSD"] = cap[asset, day]
    # Replay exact amounts with insignificant Parquet padding removed for the incoming legacy schemas.
    for records in raw.values():
        for row in records.values():
            for key, value in row.items():
                if isinstance(value, Decimal):
                    with localcontext() as ctx:
                        ctx.prec = 76
                        row[key] = value.normalize()
    return source, raw, max(row["date_utc"] for row in stored)


def interrupted(*, real):
    source = ROOT / "datasets"
    manifest = read(source / ECONOMICS / "manifest.json")
    end = date.fromisoformat(manifest["observed_through_utc"])
    before = {p: digest(p) for p in source.rglob("*") if p.is_file()}
    start = unified.START["xmr"]
    first = {"data": [{"asset": "xmr", "time": f"{start}T00:00:00Z",
                       **dict.fromkeys(unified.FIELDS, "1")}],
             "next_page_url": web.CM + "?next_page_token=mock"}
    fetch = web.fetch
    calls = []

    def broken(url):
        calls.append(url)
        if len(calls) > 1:
            raise TimeoutError("injected second-page interruption")
        return fetch(url) if real else json.dumps(first)

    with tempfile.TemporaryDirectory() as work, patch.object(web, "fetch", broken):
        out = Path(work) / "verified"
        try:
            unified.refresh(source, out, end)
        except TimeoutError as exc:
            assert str(exc) == "injected second-page interruption"
        else:
            raise AssertionError("Partial acquisition was accepted")
        assert len(calls) == 2 and not out.exists()
        assert all(digest(p) == proof for p, proof in before.items())
        print("Negative gate passed: second-page interruption, no output and original snapshot hashes unchanged.")


class UnifiedTests(unittest.TestCase):
    def test_interrupted_pagination(self):
        interrupted(real=False)

    def test_field_types_duplicates_and_missing(self):
        start = date(2014, 4, 18)
        row = {"asset": "xmr", "time": f"{start}T00:00:00Z", **dict.fromkeys(unified.FIELDS, "1")}
        for bad, match in (
            ([{k: v for k, v in row.items() if k != "PriceUSD"}], "Missing source field"),
            ([row | {"TxCnt": "1.5"}], "Non-integer"),
            ([row | {"PriceUSD": 1.0}], "Invalid PriceUSD"),
            ([row, row], "duplicate day"),
        ):
            with self.subTest(match=match), patch.object(web, "fetch", return_value=json.dumps({"data": bad})):
                with self.assertRaisesRegex(ValueError, match):
                    web.collect_days("xmr", start, start, fields=unified.FIELDS)

    def test_cutoff_precision_and_atomic_gate(self):
        source, raw, end = baseline()
        with tempfile.TemporaryDirectory() as work:
            out = Path(work) / "verified"
            with self.assertRaisesRegex(ValueError, "Coverage regressed"):
                unified.refresh(source, out, end - timedelta(days=1))
            key = next(iter(raw["xmr"]))
            with patch.object(unified, "collect", return_value=(raw, {"xmr": 5, "zec": 4})):
                value = raw["xmr"][key]["HashRate"]
                raw["xmr"][key]["HashRate"] = Decimal("0.00000000000000000001")
                with self.assertRaisesRegex(ValueError, "Loss of source precision"):
                    unified.refresh(source, out, end)
                raw["xmr"][key]["HashRate"] = value
                with patch.object(unified, "build_economics", side_effect=ArithmeticError("derived calculation")):
                    with self.assertRaisesRegex(ArithmeticError, "derived calculation"):
                        unified.refresh(source, out, end)
                with patch.object(unified, "emit", side_effect=ValueError("publisher gate")):
                    with self.assertRaisesRegex(ValueError, "publisher gate"):
                        unified.refresh(source, out, end)
            self.assertFalse(out.exists())

    def test_large_source_revision_rejects(self):
        source = ROOT / "datasets"
        rows = verify(source / ECONOMICS, ECONOMICS)
        incoming = [row | {"transaction_count": row["transaction_count"] + 1} for row in rows]
        with self.assertRaisesRegex(ValueError, "Large historical source revision"):
            unified.compare(rows, incoming)

    def test_history_revision_propagates_and_timestamp_only_is_noop(self):
        source, raw, end = baseline()
        changed_day = end - timedelta(days=366)
        raw["zec"][str(changed_day)]["TxCnt"] += 1
        raw["zec"][str(changed_day)]["SplyCur"] += Decimal("0.00000001")
        with localcontext() as ctx:
            ctx.prec = 76
            day = raw["zec"][str(changed_day)]
            day["CapMrktCurUSD"] = day["SplyCur"] * day["PriceUSD"]
        with tempfile.TemporaryDirectory() as work, patch.object(
                unified, "collect", return_value=(raw, {"xmr": 5, "zec": 4})):
            first, second = (Path(work) / name for name in ("first", "second"))
            clock = datetime.combine(end + timedelta(days=1), datetime.min.time(), timezone.utc)
            unified.refresh(source, first, end, now=clock)
            unified.refresh(first, second, end, now=clock + timedelta(minutes=1))
            report = read(first / ECONOMICS / "manifest.json")["refresh"]["revisions"]["zec"]
            self.assertEqual(report["revised_source_rows"], 1)
            self.assertIn(str(changed_day + timedelta(days=29)), report["fields"]["transaction_count_ma30"])
            self.assertIn(str(changed_day + timedelta(days=365)), report["fields"]["supply_growth_365d_pct"])
            for file in first.rglob("*"):
                if file.is_file():
                    self.assertEqual(digest(file), digest(second / file.relative_to(first)))


if __name__ == "__main__":
    if sys.argv[1:] == ["--real-interruption"]:
        interrupted(real=True)
    else:
        unittest.main(verbosity=2)
