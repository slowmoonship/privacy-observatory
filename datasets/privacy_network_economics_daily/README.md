# XMR / ZEC 网络经济日表

全历史 Coin Metrics Community Data 研究数据。每个资产每个完整 UTC 日一行，联合主键为 `(asset, date_utc)`，资产代码为 `xmr` 和 `zec`。

- [CSV](privacy_network_economics_daily.csv) · [Parquet](privacy_network_economics_daily.parquet)
- [字段与类型](schema.json) · [计算方法](methodology.md)
- [观测日期、版本、许可与文件散列](manifest.json) · [逐列有效覆盖与质量检查](quality_report.json)

数据源为 Coin Metrics Community Data。改动包括筛选字段、组织 UTC 日维度、重命名、计算六列及按表精度舍入。转发时保留署名、许可证链接和变更说明。数据供非商业使用。 [来源许可](https://github.com/coinmetrics/data#license) · [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/)
