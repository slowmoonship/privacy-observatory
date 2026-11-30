# 网络经济日表方法

通过 Coin Metrics Community API v4 按资产请求日频七字段，每页最多 500 行。采集目标从链历史起点至最近验收的完整 UTC 日，跟随同端点的分页链接并校验时间、资产、主键和末日。有效覆盖来自实取值。UTC 日维度识别缺行，每个源字段分别保留空值。价格较晚上线，较早日的链上记录仍可使用。 [API 说明](https://github.com/coinmetrics/product-docs/blob/master/docs/access-our-data/api/README.md)

| 源字段 | 定义与单位 |
| --- | --- |
| `TxCnt` | UTC 日链上交易笔数，排除 coinbase |
| `BlkCnt` | UTC 日主链区块数 |
| `FeeTotNtv` | 当日链上支付手续费，原生币，包含按协议移出流通的部分 |
| `IssTotNtv` | 当日总发行量，原生币，涵盖协议分配，矿工实得另有口径 |
| `SplyCur` | 来源当前供应，原生币，沿用既有网络表和市场表所用来源口径 |
| `PriceUSD` | 当日 UTC 结束时的日频参考价，USD/原生币 |
| `HashRate` | 来源日均估计，XMR H/s，ZEC 十亿 Equihash solutions/s |

[交易定义](https://docs.coinmetrics.io/network-data/network-data-overview/transactions/transactions) · [区块定义](https://docs.coinmetrics.io/network-data/network-data-overview/network-usage/blocks) · [费用定义](https://github.com/coinmetrics/product-docs/blob/master/docs/network-data/network-data-overview/fees-and-revenue/fees.md) · [发行定义](https://github.com/coinmetrics/product-docs/blob/master/docs/network-data/network-data-overview/supply/supply-issuance.md) · [市场参考价](https://docs.coinmetrics.io/market-data/market-data-overview/reference-rates) · [算力定义](https://github.com/coinmetrics/product-docs/blob/master/docs/network-data/network-data-overview/mining/hash-rate.md)

- 7 日和 30 日均线包含当日，按连续 UTC 自然日对 `TxCnt` 作固定分母算术均值。真实零值参与计算，缺任一日或交易数时为空。
- `fee_mean_native = FeeTotNtv / TxCnt`。交易数缺失或为零时为空，交易数为正且手续费为零时为零。分母包含零费交易。
- `fee_total_usd = FeeTotNtv × PriceUSD`，采用统一 UTC 日末参考价估值。`fee_mean_usd = (FeeTotNtv × PriceUSD) / TxCnt`，使用落盘前的总额。缺费用、缺价或价格非正时美元值为空。均费另外要求正交易数。
- `supply_growth_365d_pct = 100 × (SplyCur[d] / SplyCur[d−365] − 1)`。按同资产和准确相差 365 个自然日连接，缺任一供应端点或基期供应非正时为空，保留真实负数。

与 V1.0 网页复用 `network_economics.metrics` 的 24 位有效数字 Decimal 上下文。派生值最终落盘为 decimal128(38,18)，按 HALF_EVEN 舍入。两个计数字段为 int64。源 Decimal 保留精确数值，`hash_rate` 采用 decimal128(38,19)，因为实取历史有 19 位小数，其他 Decimal 源列采用 18 位小数。CSV 使用 UTF-8，空单元格和 Parquet null 均表示空值。避免用二进制浮点读取 CSV 做精确对账。

算力是估计值，供应按 Coin Metrics 定义，二者都有上游修订风险。Coin Metrics 文档的 XMR 单位标签与原始数值量级不符，ZEC 分链公式文档未覆盖 NU7。按核验过的原值量级与 V1.0 方法沿用 XMR H/s、ZEC GSol/s。2026-11-06 ZEC 同日跨越 75 秒与 25 秒目标，估计对方法敏感。保留原始值及断点，算力用于同链时序，不用于跨算法安全排名。 [NU7 共识规则](https://zips.z.cash/zip-0259)

既有市场表发布的是 Coin Metrics `CapMrktCurUSD`。按日用 `SplyCur × PriceUSD` 核验该口径，源端精度变化应单独核查。ZEC `SplyCur` 使用来源统计定义，独立于节点价值池会计。
