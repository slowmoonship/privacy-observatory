# 技术事实维护方法

人工阅读协议规范、ZIP、官方文档、客户端发布和上游 PR，并用原创中文摘要表达。每个带资产前缀的 `fact_id` 唯一识别一个主题。首版每个 ID 一行，修订从 1 连续递增。同一 ID 的历史修订保留，上一版本的 `effective_to` 为不含该日的结束日期，且不得晚于下一版本生效日期。联合主键为 `(asset, fact_id, revision)`。不同状态若描述不同范围可分别建事实，如 FCMP++ 共识集成和压力测试。

`mainnet` 表示已有主网适用规则或主网范围的钱包能力，`development` 表示开发集成，`testing` 表示测试发布，`roadmap` 表示已公布提案，`deprecated` 表示退役，`unverified` 表示状态待核。提案、客户端包的版本和主网激活规则分别核验。无已核验生效日期时填空，已核验的高度可独立记录。`verified_at` 是人工资料复查的 UTC 时刻，`effective_date` 和 `effective_height` 描述主网规则。测试版记录测试版本号，主网生效字段留空。

V1.0 的 XMR 栏使用当前主网 CLSAG、隐匿地址、RingCT 和 16 候选，FCMP++、Carrot 仍有 beta 压力测试。ZEC 的 Sapling、Orchard、Ironwood 均有主网部署。Orchard 当前受 NU6.3 转移限制约束，Sprout 的剩余余额在 NU7 后无法花费。交易级披露取决于钱包与池，ZIP 311 仍为提案。 [Monero 主网规格](https://docs.getmonero.org/technical-specs/) · [压力测试版](https://github.com/seraphis-migration/monero/releases/tag/v0.19.0.0-beta.3.1) · [NU6.3](https://zips.z.cash/zip-0258) · [NU7](https://zips.z.cash/zip-0259) · [ZIP 311](https://zips.z.cash/zip-0311)

事实表的主网状态来自本次核验，协议条件会随升级变化。钱包实现、资金流边界和外部信息会影响实际保护有效性。
