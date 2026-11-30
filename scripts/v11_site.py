"""Public projections and reconciliation for the V1.1 research bundles."""
from datetime import date, datetime, timedelta, timezone
from decimal import localcontext
import re
import shutil

import network_economics as display
from build_v11_datasets import (
    DISPLAY_FIELDS, ECONOMICS, LICENSES, TECHNOLOGY, LIMITS as BUNDLE_LIMITS,
    fact_coverage, verify, verify_replay,
)
from prepare_public_site import digest, html_document, read

BUNDLES = (ECONOMICS, TECHNOLOGY)
STATUS = {"mainnet": "主网", "development": "开发", "testing": "测试",
          "roadmap": "提案", "deprecated": "退役", "unverified": "待核实"}
LIMITS = (
    "XMR 和 ZEC 早期均有缺失价格；缺价时美元手续费估值为空。",
    "零交易日的平均手续费为空。网络交易笔数与实际支付次数口径不同。",
    "美元手续费用同日 UTC 日末参考价估值。图表显示舍入，下载保留定点精度。",
    "XMR（H/s）与 ZEC（GSol/s）算法与单位不同，用于各自链内观察；NU7 切换附近估算受方法影响。",
)

# Ordered selection of canonical fact IDs for each cell of the existing six-row comparison.
TECHNIQUE = (
    ("隐私模式", "default-privacy", "optional-privacy"),
    ("发送者、接收者与金额", "clsag stealth-address ringct",
     "shielded-spends shielded-recipients shielded-amount"),
    ("匿名集", "ring-size", "pool-anonymity"),
    ("选择性披露", "incoming-view outgoing-proof", "incoming-view full-view payment-disclosure"),
    ("PoW 与发行机制", "randomx block-target supply-cap tail-emission", "pow target-spacing supply-cap halving nsm"),
    ("主网与开发状态", "fcmp-stressnet carrot-stressnet", "sapling orchard-restrictions ironwood sprout"),
)


def bundle_filenames(name):
    return (f"{name}.csv", f"{name}.parquet", "schema.json", "README.md", "methodology.md",
            "quality_report.json", "manifest.json")


def market_cap(row):
    supply, price = row["current_supply_native"], row["reference_price_usd"]
    with localcontext() as ctx:
        ctx.prec = 76
        return supply * price if supply is not None and price is not None else None


def reconcile(rows, legacy):
    for name, fields in (
        ("privacy_market_daily", ("market_cap_usd",)),
        ("privacy_network_daily", ("transaction_count", "current_supply_native")),
    ):
        old = {(r["asset_id"], r["date_utc"]): r for r in legacy[name]}
        if len(old) != len(rows):
            raise ValueError(f"Publication requires one complete shared snapshot: {name}")
        for row in rows:
            key = row["asset"], row["date_utc"]
            values = (market_cap(row),) if name == "privacy_market_daily" else tuple(row[f] for f in fields)
            if key not in old or tuple(old[key][f] for f in fields) != values:
                raise ValueError(f"Shared inputs disagree: {name}/{key}")


def economics_window(rows, manifest):
    end = date.fromisoformat(manifest["observed_through_utc"])
    start = end - timedelta(days=display.DISPLAY_DAYS - 1)
    series = {asset: [] for asset in display.ASSETS}
    for row in sorted(rows, key=lambda r: r["date_utc"]):
        if start <= row["date_utc"] <= end:
            values = (row[col] for col in DISPLAY_FIELDS.values())
            series[row["asset"]].append([str(row["date_utc"]), *(
                str(v) if v is not None else None for v in values)])
    return display.validate({
        **display.METADATA, "data_as_of": str(end), "coverage_start": str(start), "coverage_end": str(end),
        "fetched_at": manifest["observed_at"], "data_status": "available", "columns": list(DISPLAY_FIELDS),
        "series": series,
    })


def technology_rows(rows, as_of):
    chosen = {}
    for row in rows:
        if (row["effective_date"] is None or row["effective_date"] <= as_of) and (
                row["effective_to"] is None or as_of < row["effective_to"]):
            if row["fact_id"] in chosen:
                raise ValueError(f"Multiple current fact revisions: {row['fact_id']}")
            chosen[row["fact_id"]] = row
    projection = []
    for label, xmr, zec in TECHNIQUE:
        item = {"label": label}
        for asset, ids in (("xmr", xmr), ("zec", zec)):
            item[asset] = []
            for suffix in ids.split():
                row = chosen[f"{asset}-{suffix}"]
                item[asset].append({
                    "id": row["fact_id"], "feature": row["feature"], "value": row["value"],
                    "status": row["feature_status"], "status_label": STATUS[row["feature_status"]],
                    "source_url": row["source_url"], "limitations": row["limitations"],
                })
        projection.append(item)
    return projection


def check_refresh(report, cutoff, coverage):
    from build_v11_datasets import DERIVED, SOURCE_FIELDS
    from refresh_v11 import AUDIT_CUTOFF

    def utc_day(text):
        return date.fromisoformat(text).isoformat() == text
    assets = set(display.ASSETS)
    if (set(report) != {"observed_through_utc", "assets", "revisions", "audit_impact"}
            or report["observed_through_utc"] != str(cutoff)
            or set(report["assets"]) != assets or set(report["revisions"]) != assets):
        raise ValueError("Invalid unified refresh metadata")
    for asset in display.ASSETS:
        span = coverage[asset]
        actual = report["assets"][asset]
        if (set(actual) != {"start", "end", "pages", "rows"} or
                any(actual[k] != span[k] for k in ("start", "end", "rows")) or
                type(actual["pages"]) is not int or not 0 < actual["pages"] <= actual["rows"]):
            raise ValueError(f"Invalid collection metadata: {asset}")
        revision = report["revisions"][asset]
        if (set(revision) != {"new_dates", "missing_dates", "revised_source_rows", "revised_rows",
                              "first", "last", "fields"} or revision["missing_dates"] or
                not set(revision["fields"]) <= set(SOURCE_FIELDS) | set(DERIVED)):
            raise ValueError(f"Invalid revision metadata: {asset}")
        for dates in (revision["new_dates"], *revision["fields"].values()):
            if dates != sorted(set(dates)) or not all(
                    utc_day(day) and span["start"] <= day <= span["end"] for day in dates):
                raise ValueError(f"Invalid revision dates: {asset}")
        changed = {day for dates in revision["fields"].values() for day in dates}
        source = {day for f, dates in revision["fields"].items() if f in SOURCE_FIELDS for day in dates}
        if (revision["revised_rows"] != len(changed) or revision["revised_source_rows"] != len(source) or
                revision["first"] != min(changed, default=None) or revision["last"] != max(changed, default=None)):
            raise ValueError(f"Inconsistent revision counts: {asset}")
    impact = report["audit_impact"]
    if set(impact) != {"first", "last"} or not (
            impact["first"] is None and impact["last"] is None or
            all(utc_day(impact[k]) for k in ("first", "last")) and
            impact["first"] <= impact["last"] <= str(AUDIT_CUTOFF)):
        raise ValueError("Invalid fixed-audit impact")


def checked_bundle(folder, name):
    manifest = read(folder / "manifest.json")
    allowed = {"dataset_id", "version", "rows", "primary_key", "coverage", "sources", "license",
               "calculation", "observed_at", "observed_through_utc", "release_status", "known_limits", "files"}
    refresh = manifest.get("refresh")
    if refresh is not None and name == ECONOMICS:
        allowed.add("refresh")
    if (set(manifest) != allowed or manifest["license"] != LICENSES[name]
            or manifest["known_limits"] != BUNDLE_LIMITS[name]
            or manifest["release_status"] not in {"local_public_candidate", "public"}):
        raise ValueError(f"Unexpected public bundle metadata: {name}")
    for filename in bundle_filenames(name):
        if (folder / filename).is_symlink():
            raise ValueError(f"Symlink in public bundle: {filename}")
    rows = verify(folder, name)
    formula = "registry_input_sha256" if name == TECHNOLOGY else "shared_formula_module_sha256"
    calculation = manifest["calculation"]
    if (set(calculation) != {formula, "version", "producer_sha256", "pyarrow"}
            or not all(re.fullmatch(r"[0-9a-f]{64}", calculation[key]) for key in (formula, "producer_sha256"))
            or not all(re.fullmatch(r"[0-9]+(?:\.[0-9]+)*", calculation[key]) for key in ("version", "pyarrow"))):
        raise ValueError(f"Unexpected calculation provenance: {name}")
    observed = datetime.fromisoformat(manifest["observed_at"])
    cutoff = date.fromisoformat(manifest["observed_through_utc"])
    if observed.utcoffset() != timedelta(0) or observed > datetime.now(timezone.utc):
        raise ValueError("Invalid observation timestamp")
    if name == TECHNOLOGY:
        expected_sources = [{"url": url, "source_type": kind} for url, kind in
                            sorted({(r["source_url"], r["source_type"]) for r in rows})]
        if (manifest["coverage"] != fact_coverage(rows, cutoff) or manifest["sources"] != expected_sources
                or observed != max(r["verified_at"] for r in rows) or cutoff != observed.date()):
            raise ValueError("Technology metadata disagrees with facts")
    else:
        from build_v11_datasets import CATALOG, ECON_SCHEMA, SOURCE_FIELDS, START, build_economics
        raw = {asset: {} for asset in display.ASSETS}
        for row in rows:
            raw[row["asset"]][str(row["date_utc"])] = {key: row[col] for col, (key, _, _) in SOURCE_FIELDS.items()}
        regenerated, profile = build_economics(raw, cutoff)
        expected_source = {"publisher": manifest["license"]["attribution"], "url": display.CM,
                           "catalogue": CATALOG, "license_url": "https://github.com/coinmetrics/data#license",
                           "requests": [display.source_url(asset, START[asset], cutoff) for asset in display.ASSETS]}
        # Stored decimals are padded to storage scale; compare measured coverage independently of source scale.
        for asset in profile:
            recorded = manifest["coverage"][asset]["fields"]
            for field, stat in profile[asset]["fields"].items():
                if "max_source_scale" in stat:
                    scale = recorded[field]["max_source_scale"]
                    maximum = getattr(ECON_SCHEMA.field(field).type, "scale", 0)
                    if type(scale) is not int or not 0 <= scale <= maximum:
                        raise ValueError(f"Invalid source precision: {asset}/{field}")
                    stat["max_source_scale"] = scale
        if refresh is not None:
            from refresh_v11 import request_url
            expected_source["requests"] = [request_url(asset, cutoff) for asset in display.ASSETS]
            check_refresh(refresh, cutoff, profile)
        if (regenerated != rows or manifest["coverage"] != profile or manifest["sources"] != [expected_source]
                or cutoff >= observed.date()):
            raise ValueError("Economics metadata or formula replay disagrees with source fields")
    checked = {"primary_key", "typed_full_readback", "utf8_and_nulls", "fixed_input_sha256"}
    checked |= ({"fact_taxonomy_and_dates", "official_url_shape", "revision_and_mainnet_boundaries"}
                if name == TECHNOLOGY else
                {"continuous_utc_grid", "exact_source_decimals_and_counts", "full_source_column_recalculation"})
    quality = read(folder / "quality_report.json")
    quality_keys = {"dataset_id", "version", "source_observed_at", "coverage", "checks"}
    if refresh is not None:
        quality_keys.add("refresh")
    if (set(quality) != quality_keys or quality.get("refresh") != refresh
            or quality["checks"] != dict.fromkeys(checked, "passed")
            or quality["dataset_id"] != name or quality["version"] != manifest["version"]
            or quality["source_observed_at"] != manifest["observed_at"] or quality["coverage"] != manifest["coverage"]):
        raise ValueError(f"Unexpected public quality metadata: {name}")
    replay = verify_replay(name, rows, cutoff)
    if any(digest(folder / filename) != expected for filename, expected in replay.items()):
        raise ValueError(f"Non-reproducible bundle files: {name}")
    return rows, manifest, quality


def emit_bundle(origin, dest, name, policy, documents):
    rows, manifest, quality = checked_bundle(origin, name)
    dest.mkdir()
    for filename in bundle_filenames(name):
        shutil.copyfile(origin / filename, dest / filename)
    src_license = manifest["license"]
    tech = name == TECHNOLOGY
    source = {"name": "各协议官方资料" if tech else src_license["attribution"],
              "url": "methodology.html" if tech else manifest["sources"][0]["license_url"],
              "license": src_license["id"], "license_url": src_license["url"]}
    cutoff = manifest["observed_through_utc"]
    details = {"行数": len(rows), "主键": " · ".join(manifest["primary_key"]),
               "校验结果": "主键唯一、全表类型与双格式内容一致、UTF-8 与空值、固定输入 SHA-256 均通过"}
    if tech:
        effective = sorted(str(row["effective_date"]) for row in rows if row["effective_date"])
        spans = {"已知生效日期": {"start": effective[0], "end": effective[-1]}} if effective else {}
        for asset, profile in quality["coverage"].items():
            details[f"{asset.upper()} 状态"] = "，".join(f"{STATUS[k]} {v}" for k, v in profile["by_status"].items())
            details[f"{asset.upper()} 生效日期空值"] = profile["missing_effective_date"]
        method = ["每行对应一个资产的一项技术事实及其修订。有效版本依据实际生效与结束日期选择。",
                  "主网、开发、测试、提案、退役和待核实状态各自记录。生效日期和高度、人工核验时间、协议版本与事实修订号分列。",
                  "原创摘要与汇编采用 CC BY 4.0，署名 SlowMoonShip Privacy Observatory。源文件各依其条款。",
                  "每条事实的来源及使用限制见数据表，完整出处也可在 Manifest 的 sources 查阅。"]
        limits = "人工核验的事实选集。钱包能力和具体协议范围见各条记录。"
    else:
        spans = {asset: {k: v[k] for k in ("start", "end", "rows")} for asset, v in manifest["coverage"].items()}
        for asset, profile in quality["coverage"].items():
            for field, stats in profile["fields"].items():
                details[f"{asset.upper()} · {field}"] = (
                    f"{stats['first']} 至 {stats['last']}，有效 {stats['valid']}，"
                    f"空值 {stats['missing']}（{stats['missing']/profile['rows']:.2%}）")
        method = ["全历史数据按资产与完整 UTC 自然日排列。网页十列从同一 Parquet 投影最近三年。",
                  "均线固定分母；供应增长精确关联 365 日前的同资产记录。原生币和美元手续费的零分母按空值处理。",
                  f"Coin Metrics Community Data · CC BY-NC 4.0。改动包括 {src_license['changes']}。", *LIMITS]
        limits = " ".join(LIMITS)
    html_document(dest / "methodology.html", policy["title"] + " · 统计口径", method, {},
                  {"规范方法": "methodology.md", "完整来源": "manifest.json", "许可证": source["license_url"]})
    notes = [f"底层数据观测或核验时间 {manifest['observed_at']}。"]
    if not tech:
        details["跨表校验"] = "同批 UTC 日的交易数、供应量与市值一致"
        details["派生计算"] = "从保留的源字段复算，覆盖移动均线和准确相隔 365 日的供应增长"
        if refresh := quality.get("refresh"):
            for asset, observation in refresh["assets"].items():
                change = refresh["revisions"][asset]
                details[f"{asset.upper()} 本次数据变化"] = (
                    f"{observation['pages']} 页，新增 {len(change['new_dates'])} 日，"
                    f"修订 {change['revised_rows']} 日，其中源值 {change['revised_source_rows']} 日")
                if change["fields"]:
                    details[f"{asset.upper()} 修订范围"] = (
                        f"{change['first']} 至 {change['last']} · " + "、".join(change["fields"]))
            if refresh["audit_impact"]["first"]:
                notes.append(f"固定专项范围内的输入或派生值后来发生修订，"
                             f"影响 {refresh['audit_impact']['first']} 至 {refresh['audit_impact']['last']} UTC，"
                             "旧专项结论适用于原版本。")
        notes.append("历史专项核验于 2026-11-26 UTC，输入为 V1.1 Phase 2 冻结至 2026-11-25 的全历史，"
                     "包含对旧表的重叠日对账、独立复算和 NU7 算力估算方法检查。重建只复查动态质量。")
    html_document(dest / "quality_report.html", policy["title"] + " · 动态质量报告",
                  notes, details, {"机器可读质量报告": "quality_report.json", "数据字典": "schema.json"})
    return rows, manifest, {
        "id": name, "title": policy["title"], "summary": policy["summary"], "grain": policy["grain"],
        "status": policy["status"], "limitations": limits, "source": source, "version": manifest["version"],
        "rows": manifest["rows"], "primary_key": manifest["primary_key"], "coverage": spans,
        "updated": cutoff, "update_kind": "manual" if tech else "daily",
        "downloads": {ext: f"{name}.{ext}" for ext in ("csv", "parquet")}, "documents": documents,
    }
