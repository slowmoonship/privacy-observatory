# SlowMoonShip Privacy Observatory

中文隐私资产研究站，聚焦 Monero 与 Zcash。正式网站与研究下载均用于非商业用途。

- [生产网站](https://slowmoonship.github.io/privacy-observatory/)
- [数据集目录](https://slowmoonship.github.io/privacy-observatory/#datasets)
- [V1.1 数据版本说明](docs/v1.1-release.md)
- [V1.0 版本说明](docs/v1.0-release.md)
- [V1.0 指标口径](docs/v1.0-methodology.md)
- [V0.2 版本与数据说明](docs/v0.2-release.md)
- [V0.1 历史版本](https://github.com/slowmoonship/privacy-observatory/releases/tag/v0.1.0)

## 本地构建

安装 Node.js 22、Python 3.12，然后在仓库根目录执行：

    npm ci
    python3 -m pip install -r scripts/requirements-datasets.txt
    npm run build -- --base=/privacy-observatory/

本地开发可用 npm run dev。公开静态文件由白名单生成并验证，构建只读仓库内审核过的公开输入。CI 手动与计划任务使用同一生产逻辑。

## 来源及口径

市值、网络活动和网络经济指标采用 Coin Metrics Community Data，经本站标准化、计算和类型转换。三张日表和网页对应指标使用统一的 Coin Metrics 八字段批次，五套数据集均提供 CSV、Parquet、字段定义及质量报告。技术事实由人工核验，原创摘要和汇编采用 CC BY 4.0。Coin Metrics 和历史对照所用 PriFi 的 CC BY-NC 4.0 限制继续适用。协议目录引用各项目官方部署事实，不包含 TVL。本站 Zcash 价值池和全链发行供应暂未接入。页面可按需加载经授权的 ZecZcash 第三方日度快照挂件。[Coin Metrics 许可](https://github.com/coinmetrics/data#license) · [PriFi 授权](https://prifi.info/data/) · [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/)
