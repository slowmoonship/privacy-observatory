#!/usr/bin/env python3
"""Capture Coin Metrics history and build locally validated V1.1 research files."""
import argparse
import datetime as dt
import json
import re
import tempfile
from collections import Counter, defaultdict
from decimal import Decimal, ROUND_HALF_EVEN, localcontext
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import pyarrow as pa
import pyarrow.csv as csv
import pyarrow.parquet as pq

import network_economics as web
from prepare_public_site import ROOT, digest, read, write
from refresh_datasets import START
from update_data import fetch

ECONOMICS = "privacy_network_economics_daily"
TECHNOLOGY = "privacy_technology_registry"
FACTS = ROOT / "scripts/technology_facts.tsv"
VERSION = "1.1.0"
KEYS = {ECONOMICS: ("asset", "date_utc"), TECHNOLOGY: ("asset", "fact_id", "revision")}
CATALOG = "https://community-api.coinmetrics.io/v4/catalog-v2/asset-metrics"
LICENSES = {
    ECONOMICS: {"id": "CC-BY-NC-4.0", "url": "https://creativecommons.org/licenses/by-nc/4.0/",
                "attribution": "Coin Metrics Community Data",
                "changes": "UTC day alignment, column selection and renaming, six derived metrics"},
    TECHNOLOGY: {"id": "CC-BY-4.0", "url": "https://creativecommons.org/licenses/by/4.0/",
                 "attribution": "SlowMoonShip Privacy Observatory (original summaries and compilation)",
                 "third_party": "Linked documents and code retain their individual terms."},
}
LIMITS = {
    ECONOMICS: ["Early reference prices are missing.", "Hash rates are for within-asset use.",
                "ZEC NU7 transition day is estimator-sensitive.", "Published history can be revised upstream.",
                "SplyCur is the Coin Metrics series and does not represent Zcash node pool accounting."],
    TECHNOLOGY: ["Selected facts as of verification, not a complete protocol history.",
                 "Wallet disclosure varies by implementation.", "Mechanisms carry no anonymity guarantee."],
}
SOURCE_FIELDS = {
    "transaction_count": ("TxCnt", "transactions/day", "非 coinbase 链上交易笔数"),
    "block_count": ("BlkCnt", "blocks/day", "主链区块数"),
    "fee_total_native": ("FeeTotNtv", "native/day", "支付手续费，包括按协议移出流通的部分"),
    "issuance_native": ("IssTotNtv", "native/day", "来源定义的总发行，涵盖协议分配"),
    "current_supply_native": ("SplyCur", "native", "Coin Metrics 当前供应"),
    "hash_rate": ("HashRate", {"xmr": "H/s", "zec": "GSol/s"}, "来源估计的日均算力，适用于各链自身"),
    "reference_price_usd": ("PriceUSD", "USD/native", "该 UTC 日末参考价"),
}
DISPLAY_FIELDS = dict(zip(web.FIELDS, (
    "transaction_count_ma7", "transaction_count_ma30", "block_count", "fee_total_native",
    "fee_mean_native", "fee_total_usd", "fee_mean_usd", "issuance_native",
    "supply_growth_365d_pct", "hash_rate",
), strict=True))
DERIVED = {
    "transaction_count_ma7": ("transactions/day", "连续 7 个 UTC 日均值", ("TxCnt",)),
    "transaction_count_ma30": ("transactions/day", "连续 30 个 UTC 日均值", ("TxCnt",)),
    "fee_mean_native": ("native/transaction", "同日原生币手续费除以交易数", ("FeeTotNtv", "TxCnt")),
    "fee_total_usd": ("USD/day", "同日手续费乘以日末参考价", ("FeeTotNtv", "PriceUSD")),
    "fee_mean_usd": ("USD/transaction", "同日原生币手续费乘以日末参考价，再除以交易数",
                     ("FeeTotNtv", "PriceUSD", "TxCnt")),
    "supply_growth_365d_pct": ("percent", "准确相隔 365 个 UTC 日的供应量变动百分比", ("SplyCur",)),
}
CATEGORIES = ("privacy_mode", "transaction_protection", "anonymity_set", "selective_disclosure",
              "consensus", "issuance", "pool", "upgrade")
STATUSES = ("mainnet", "development", "testing", "roadmap", "deprecated", "unverified")
SOURCE_TYPES = ("protocol_spec", "proposal", "client_release", "official_repo", "upgrade_notice", "project_docs")
OFFICIAL_HOSTS = {"docs.getmonero.org", "www.getmonero.org", "github.com", "zips.z.cash", "zfnd.org", "qed-it.com"}

ECON_SCHEMA = pa.schema([
    pa.field("date_utc", pa.date32(), nullable=False),
    pa.field("asset", pa.string(), nullable=False),
    pa.field("transaction_count", pa.int64()),
    pa.field("transaction_count_ma7", pa.decimal128(38, 18)),
    pa.field("transaction_count_ma30", pa.decimal128(38, 18)),
    pa.field("block_count", pa.int64()),
    *(pa.field(name, pa.decimal128(38, 19 if name == "hash_rate" else 18)) for name in (
        "fee_total_native", "fee_mean_native", "fee_total_usd", "fee_mean_usd", "issuance_native",
        "current_supply_native", "supply_growth_365d_pct", "hash_rate", "reference_price_usd")),
])
TECH_SCHEMA = pa.schema([
    *(pa.field(name, pa.string(), nullable=False) for name in ("asset", "fact_id")),
    pa.field("revision", pa.int32(), nullable=False),
    *(pa.field(name, pa.string(), nullable=False) for name in ("category", "feature", "value", "feature_status")),
    pa.field("protocol_version", pa.string()),
    pa.field("effective_date", pa.date32()),
    pa.field("effective_height", pa.int64()),
    pa.field("effective_to", pa.date32()),
    pa.field("verified_at", pa.timestamp("ms", tz="UTC"), nullable=False),
    pa.field("source_url", pa.string(), nullable=False),
    pa.field("source_type", pa.string(), nullable=False),
    pa.field("limitations", pa.string()),
])
SCHEMAS = {ECONOMICS: ECON_SCHEMA, TECHNOLOGY: TECH_SCHEMA}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def capture(through):
    require(through < dt.datetime.now(dt.timezone.utc).date(), "Expected a completed UTC day")
    url = CATALOG + "?" + urlencode(dict(assets=",".join(web.ASSETS), metrics=",".join(web.INPUTS)))
    catalog = json.loads(fetch(url))
    require(not catalog.get("next_page_url"), "Unexpected catalogue pagination")
    bounds = {
        asset["asset"]: {
            metric["metric"]: [entry["min_time"][:10], entry["max_time"][:10]]
            for metric in asset["metrics"] for entry in metric["frequencies"] if entry["frequency"] == "1d"
        } for asset in catalog["data"]
    }
    observations = {}
    for asset in web.ASSETS:
        require(set(bounds[asset]) == set(web.INPUTS), f"Unexpected daily catalogue: {asset}")
        require(min(v[0] for v in bounds[asset].values()) == str(START[asset])
                and min(v[1] for v in bounds[asset].values()) >= str(through),
                f"Unexpected chain boundary or lagging catalogue: {asset}")
        observations[asset] = {
            str(day): {key: None if value is None else str(value) for key, value in row.items()}
            for day, row in sorted(web.fetch_days(asset, START[asset], through, max_pages=32).items())
        }
    return dict(through=str(through), fetched_at=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                catalogue_bounds=bounds, observations=observations)


def decimal(value):
    return Decimal(value) if value is not None else None


def build_economics(raw, through):
    result, coverage = [], {}
    for asset in web.ASSETS:
        dates = web.days(START[asset], through)
        rows = {dt.date.fromisoformat(day): {key: decimal(value) for key, value in row.items()}
                for day, row in raw[asset].items()}
        require(bool(dates) and {dates[0], dates[-1]} <= rows.keys() <= set(dates),
                f"Invalid source boundaries: {asset}")
        require(all(row.keys() == set(web.INPUTS) for row in rows.values()), f"Unexpected source fields: {asset}")
        for day, row in rows.items():
            for name, value in row.items():
                require(value is None or (value.is_finite() and value >= 0), f"Invalid source: {asset}/{day}/{name}")
        start = len(result)
        for day in dates:
            record = dict(date_utc=day, asset=asset)
            record.update(zip(DISPLAY_FIELDS.values(), web.metrics(rows, day), strict=True))
            record.update({name: rows.get(day, {}).get(source) for name, (source, _, _) in SOURCE_FIELDS.items()})
            result.append({field.name: typed_value(record[field.name], field) for field in ECON_SCHEMA})
        coverage[asset] = column_coverage(result[start:], rows, dates)
    return result, coverage


def typed_value(value, field):
    if value is None or field.name in KEYS[ECONOMICS]:
        return value
    if pa.types.is_integer(field.type):
        require(value == int(value), f"Fractional count: {field.name}")
        return int(value)
    with localcontext() as ctx:
        ctx.prec = field.type.precision
        rounded = value.quantize(Decimal(1).scaleb(-field.type.scale), rounding=ROUND_HALF_EVEN)
    require(field.name in DERIVED or value == rounded, f"Loss of source precision: {field.name}={value}")
    return rounded


def column_coverage(records, observations, dates):
    fields = {}
    for name in (*SOURCE_FIELDS, *DERIVED):
        valid = [str(row["date_utc"]) for row in records if row[name] is not None]
        fields[name] = dict(first=valid[0] if valid else None, last=valid[-1] if valid else None,
                            valid=len(valid), missing=len(records) - len(valid),
                            zero=sum(row[name] == 0 for row in records))
        if name in SOURCE_FIELDS:
            source, unit, _ = SOURCE_FIELDS[name]
            values = [row[source] for row in observations.values() if row[source] is not None]
            fields[name].update(source=source, unit=unit[records[0]["asset"]] if isinstance(unit, dict) else unit,
                                max_source_scale=max((-v.as_tuple().exponent for v in values), default=None),
                                max_source_integer_digits=max((max(1, v.adjusted() + 1) for v in values), default=None))
    return dict(start=str(dates[0]), end=str(dates[-1]), rows=len(records),
                missing_source_days=[str(day) for day in dates if day not in observations], fields=fields)


def build_facts(path):
    table = csv.read_csv(path, parse_options=csv.ParseOptions(delimiter="\t"),
                         convert_options=csv_options(TECH_SCHEMA)).cast(TECH_SCHEMA)
    return sorted(table.to_pylist(), key=lambda r: tuple(r[key] for key in KEYS[TECHNOLOGY]))


def fact_coverage(rows, cutoff):
    revisions = defaultdict(list)
    identifiers = {}
    today = dt.datetime.now(dt.timezone.utc)
    for row in rows:
        fact_id, asset, verified = row["fact_id"], row["asset"], row["verified_at"]
        require(re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)+", fact_id) and fact_id.startswith(asset + "-"),
                f"Invalid fact ID: {fact_id}")
        require(identifiers.setdefault(fact_id, asset) == asset, f"Reused fact ID: {fact_id}")
        state = row["feature_status"]
        require(asset in web.ASSETS and row["category"] in CATEGORIES and state in STATUSES, f"Unknown taxonomy: {row}")
        require(row["source_type"] in SOURCE_TYPES and all(row[k].strip() for k in ("value", "feature")),
                f"Missing fact content: {fact_id}")
        url = urlsplit(row["source_url"])
        require(url.scheme == "https" and url.netloc in OFFICIAL_HOSTS and url.path.startswith("/") and
                not any(char.isspace() for char in row["source_url"]), f"Invalid official URL: {fact_id}")
        start, end, height = (row[k] for k in ("effective_date", "effective_to", "effective_height"))
        require(verified <= today and verified.date() <= cutoff and 2014 <= verified.year,
                f"Invalid verification timestamp: {fact_id}")
        require((start is None or start <= verified.date()) and (end is None or end <= cutoff) and
                (start is None or end is None or start < end) and (height is None or height > 0),
                f"Invalid effective bounds: {fact_id}")
        require(state in ("mainnet", "deprecated") or (start is None and height is None),
                f"Pre-mainnet fact has a mainnet activation: {fact_id}")
        revisions[fact_id].append(row)
    for fact_id, versions in revisions.items():
        require([r["revision"] for r in versions] == list(range(1, len(versions) + 1)),
                f"Nonsequential revisions: {fact_id}")
        for earlier, later in zip(versions, versions[1:]):
            require(earlier["effective_to"] is not None and later["effective_date"] is not None and
                    earlier["effective_to"] <= later["effective_date"] and
                    earlier["verified_at"] <= later["verified_at"], f"Overlapping revisions: {fact_id}")
    return {
        asset: dict(
            rows=len(selected),
            verified_from=min(r["verified_at"] for r in selected).isoformat(),
            verified_through=max(r["verified_at"] for r in selected).isoformat(),
            by_category=dict(Counter(r["category"] for r in selected)),
            by_status=dict(Counter(r["feature_status"] for r in selected)),
            missing_effective_date=sum(r["effective_date"] is None for r in selected),
        )
        for asset in web.ASSETS if (selected := [r for r in rows if r["asset"] == asset])
    }


def schema_document(name):
    fields = []
    for field in SCHEMAS[name]:
        entry = dict(name=field.name, type=str(field.type), nullable=field.nullable)
        if field.name in SOURCE_FIELDS and name == ECONOMICS:
            source, unit, detail = SOURCE_FIELDS[field.name]
            entry.update(source=source, unit=unit, description=detail, null_rule="缺源行或源字段")
        elif field.name in DERIVED and name == ECONOMICS:
            unit, detail, inputs = DERIVED[field.name]
            entry.update(unit=unit, description=detail, inputs=inputs, null_rule="见 methodology.md")
        fields.append(entry)
    document = dict(dataset_id=name, version=VERSION, primary_key=KEYS[name],
                    csv={"encoding": "UTF-8", "null": "", "dates": "ISO 8601"}, fields=fields)
    document["enum_values"] = {"asset": web.ASSETS}
    if name == TECHNOLOGY:
        document["enum_values"].update(category=CATEGORIES, feature_status=STATUSES, source_type=SOURCE_TYPES)
    return document


def csv_options(schema):
    return csv.ConvertOptions(column_types=schema, strings_can_be_null=True, null_values=[""],
                              quoted_strings_can_be_null=True, check_utf8=True)


def read_table(folder, name, count):
    schema = SCHEMAS[name]
    binary = pq.read_table(folder / f"{name}.parquet")
    binary.validate(full=True)
    textual = csv.read_csv(folder / f"{name}.csv", convert_options=csv_options(schema))
    require(binary.schema == schema and textual.column_names == schema.names and
            binary.equals(textual.cast(schema)) and count == binary.num_rows,
            f"CSV/Parquet mismatch: {name}")
    rows = binary.to_pylist()
    keys = [tuple(row[k] for k in KEYS[name]) for row in rows]
    require(bool(rows) and all(None not in key for key in keys) and len(set(keys)) == count and
            all(not binary[f.name].null_count for f in schema if not f.nullable),
            f"Null or duplicate key/required field: {name}")
    return rows


def data_files(folder, name, rows):
    schema = SCHEMAS[name]
    table = pa.Table.from_pylist(rows, schema=schema)
    require(table.to_pylist() == rows, f"Arrow conversion lost precision: {name}")
    csv.write_csv(table, folder / f"{name}.csv", write_options=csv.WriteOptions(quoting_style="needed"))
    pq.write_table(table, folder / f"{name}.parquet", compression="zstd", compression_level=3, version="2.6")
    require(read_table(folder, name, len(rows)) == rows, f"Readback mismatch: {name}")


def verify(folder, name):
    manifest = read(folder / "manifest.json")
    expected = {f"{name}.csv", f"{name}.parquet", "schema.json", "README.md", "methodology.md", "quality_report.json"}
    schema = read(folder / "schema.json")
    require(manifest["dataset_id"] == name and manifest["version"] == VERSION and
            manifest["primary_key"] == list(KEYS[name]) and set(manifest["files"]) == expected and
            schema == json.loads(json.dumps(schema_document(name))), f"Invalid manifest or schema: {name}")
    for filename, expected_digest in manifest["files"].items():
        require(digest(folder / filename) == expected_digest, f"Digest mismatch: {name}/{filename}")
    return read_table(folder, name, manifest["rows"])


def verify_replay(name, rows, checked_at):
    if name == ECONOMICS:
        observations = {asset: {} for asset in web.ASSETS}
        for row in rows:
            source = {key: row[column] for column, (key, _, _) in SOURCE_FIELDS.items()}
            observations[row["asset"]][str(row["date_utc"])] = source
        regenerated, _ = build_economics(observations, max(row["date_utc"] for row in rows))
        require(regenerated == rows, "Source columns cannot reproduce the full economics table")
    else:
        require(set(fact_coverage(rows, checked_at)) == set(web.ASSETS), "Incomplete registry asset scope")
    with tempfile.TemporaryDirectory() as scratch:
        scratch = Path(scratch)
        data_files(scratch, name, rows)
        return {f"{name}.{ext}": digest(scratch / f"{name}.{ext}") for ext in ("csv", "parquet")}


def build_bundle(output, name, rows, coverage, observed_at, through, sources, calculation, *, refresh=None):
    folder = output / name
    require(folder.is_dir(), f"Missing bundle location: {folder}")
    checked_at = dt.datetime.fromisoformat(observed_at).date()
    with tempfile.TemporaryDirectory(dir=folder) as scratch:
        staged = Path(scratch)
        for filename in ("README.md", "methodology.md"):
            (staged / filename).write_bytes((folder / filename).read_bytes())
        data_files(staged, name, rows)
        replay = verify_replay(name, rows, checked_at)
        require(all(digest(staged / path) == value for path, value in replay.items()),
                f"Non-deterministic data files: {name}")
        write(staged / "schema.json", schema_document(name))
        report = dict(
            dataset_id=name, version=VERSION, source_observed_at=observed_at, coverage=coverage,
            checks={"primary_key": "passed", "typed_full_readback": "passed", "utf8_and_nulls": "passed",
                    "fixed_input_sha256": "passed",
                    **({"continuous_utc_grid": "passed", "exact_source_decimals_and_counts": "passed",
                        "full_source_column_recalculation": "passed"} if name == ECONOMICS else
                       {"fact_taxonomy_and_dates": "passed", "official_url_shape": "passed",
                        "revision_and_mainnet_boundaries": "passed"})})
        if refresh is not None:
            report["refresh"] = refresh
        write(staged / "quality_report.json", report)
        manifest = dict(dataset_id=name, version=VERSION, rows=len(rows), primary_key=KEYS[name], coverage=coverage,
                        sources=sources, license=LICENSES[name], calculation=calculation, observed_at=observed_at,
                        observed_through_utc=through, release_status="public" if refresh is not None else "local_public_candidate",
                        known_limits=LIMITS[name], files={p.name: digest(p) for p in sorted(staged.iterdir())})
        if refresh is not None:
            manifest["refresh"] = refresh
        write(staged / "manifest.json", manifest)
        verify(staged, name)
        for path in sorted(staged.iterdir(), key=lambda p: p.name == "manifest.json"):
            if path.name not in ("README.md", "methodology.md"):
                path.replace(folder / path.name)
    print(f"{name}: {len(rows)} rows, all digests and full typed readback verified")


def build(snapshot, output):
    fetched_at = dt.datetime.fromisoformat(snapshot["fetched_at"])
    through = dt.date.fromisoformat(snapshot["through"])
    require(fetched_at.utcoffset() == dt.timedelta(0) and through < fetched_at.date()
            and fetched_at <= dt.datetime.now(dt.timezone.utc), "Invalid observation timestamp")
    network, coverage = build_economics(snapshot["observations"], through)
    facts = build_facts(FACTS)
    verified_at = max(r["verified_at"] for r in facts)
    fact_stats = fact_coverage(facts, verified_at.date())
    require(set(fact_stats) == set(web.ASSETS), "Incomplete registry")
    code = digest(Path(__file__))
    build_bundle(output, ECONOMICS, network, coverage, snapshot["fetched_at"], str(through),
                 [{"publisher": LICENSES[ECONOMICS]["attribution"], "url": web.CM, "catalogue": CATALOG,
                   "license_url": "https://github.com/coinmetrics/data#license",
                   "requests": [web.source_url(asset, START[asset], through) for asset in web.ASSETS]}],
                 {"version": web.METADATA["calculation_version"],
                  "producer_sha256": code["sha256"], "shared_formula_module_sha256": digest(Path(web.__file__))["sha256"],
                  "pyarrow": pa.__version__})
    by_url = {row["source_url"]: row["source_type"] for row in facts}
    build_bundle(output, TECHNOLOGY, facts, fact_stats, verified_at.isoformat(), str(verified_at.date()),
                 [{"url": url, "source_type": by_url[url]} for url in sorted(by_url)],
                 {"version": "1", "producer_sha256": code["sha256"], "registry_input_sha256": digest(FACTS)["sha256"],
                  "pyarrow": pa.__version__})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    fetch_command = commands.add_parser("capture")
    fetch_command.add_argument("snapshot", type=Path)
    fetch_command.add_argument("--through", type=dt.date.fromisoformat,
                               default=dt.datetime.now(dt.timezone.utc).date() - dt.timedelta(days=1))
    build_command = commands.add_parser("build")
    build_command.add_argument("snapshot", type=Path)
    build_command.add_argument("--output", type=Path, default=ROOT / "datasets")
    verify_command = commands.add_parser("verify")
    verify_command.add_argument("--output", type=Path, default=ROOT / "datasets")
    args = parser.parse_args()
    if args.command == "capture":
        require(not args.snapshot.exists(), f"Use a fresh capture file: {args.snapshot}")
        write(args.snapshot, capture(args.through))
    elif args.command == "build":
        build(read(args.snapshot), args.output)
    else:
        for name in SCHEMAS:
            folder = args.output / name
            rows = verify(folder, name)
            checked_at = dt.date.fromisoformat(read(folder / "manifest.json")["observed_through_utc"])
            require(all(digest(folder / path) == expected for path, expected in
                        verify_replay(name, rows, checked_at).items()), f"Replay digests differ: {name}")
            print(f"{name}: verified {len(rows)} rows and replay digests")


if __name__ == "__main__":
    main()
