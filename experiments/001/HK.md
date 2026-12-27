# 港股中国企业 · 独立模拟

这里按总部及业务所在地选取在香港上市的中国企业，观察通信、云服务和消费电子。两家公司的股价、交易成本与账户均以港元计算。它们不会进入沪深账户，也不涉及任何真实交易或港股通资格判断。

首期虚拟操盘从 2026 年 12 月 28 日至 2027 年 2 月 27 日。2 月 26 日为最后交易日，之前封存且日期匹配的预案仍可在当天执行并于收盘平仓。此后不再发布信号或补记交易，2 月 28 日结项。周涨跌按报告日所属自然周计算，本周尚未开市时留空。

| 企业 | 业务依据 | 港元柜台与模拟手数 |
|---|---|---|
| 腾讯控股 | [公司介绍](https://www.tencent.com/en-us/about.html)介绍了深圳总部及数字服务 | [00700，每手 100 股](https://www.citicwarrant.com/sc/underlying/code/0700) |
| 小米集团 | [公司资料](https://www.mi.com/global/about/)介绍了北京及武汉的智能制造业务 | [01810，每手 200 股](https://www.aastocks.com/pkages/web/bankcomm/chn/whatshot/quote.asp?symbol=1810) |

## 每个交易日如何处理

```mermaid
flowchart TD
    A[香港收市后核对日线] --> B{上一份预案日期匹配且量价有效吗}
    B -->|是| C[按一手模拟开盘买入与收盘卖出]
    B -->|否| D[不补单]
    C --> E[结算独立账户]
    D --> E
    E --> J{下一交易日在首期内吗}
    J -->|否| K[不发新预案]
    J -->|是| F[以两股最近三日日内收益预测下一交易日]
    F --> G{最高概率超过 50% 吗}
    G -->|是| H[记录下一交易日的候选股]
    G -->|否| I[下一交易日空仓]
```

- 在 [hk.py](hk.py) 中按[港交所交易时段](https://www.hkex.com.hk/Services/Trading-hours-and-Severe-Weather-Arrangements/Trading-Hours/Securities-Market?sc_lang=zh-cn)及 [2026 年](https://www.hkex.com.hk/-/media/HKEX-Market/Services/Circulars-and-Notices/Participant-and-Members-Circulars/SEHK/2025/cc_SEHK_CT_075_2025.pdf)、[2027 年](https://www.hkex.com.hk/-/media/HKEX-Market/Services/Circulars-and-Notices/Participant-and-Members-Circulars/SEHK/2026/cc_SEHK_CT_077_2026.pdf)证券市场假期表区分交易日。半日市仍算交易日。日历超出范围会停止更新。
- [腾讯](https://finance.yahoo.com/quote/0700.HK/history/)及[小米](https://finance.yahoo.com/quote/1810.HK/history/)采用雅虎历史日线。两股每个交易日的收盘价除以开盘价减一构成两列特征。拼接三个交易日，分别用带 L2 正则的逻辑回归预测下个交易日收盘价高于开盘价的概率。训练标签固定在 2021 至 2025 年，按行情快照重新拟合，首轮有 1,210 个配对样本。个别缺行情日被排除，两股都缺失的历史日期可能造成跨度误差。
- 只使用已有日期匹配的预案。首次、错过日期、量价缺失、成交量需补证或资金不足时不记成交。从总启动资金人民币 100,000 元中分配 35,000 元。按[中国外汇交易中心 2026 年 12 月 25 日公告](https://www.chinamoney.com.cn/chinese/ccprnoticecontent/index.html?searchDate=2026-12-25)的人民币汇率中间价，每港元折合人民币 0.85483 元，初始现金 40,943.81 港元。首期固定此汇率，不模拟汇兑损益。每笔只考虑一手，买价连同买入费用不得超过可用现金，当天收盘模拟平仓。按[港交所费用表](https://www.hkex.com.hk/services/rules-and-forms-and-fees/fees/securities-%28hong-kong%29/trading/transaction?sc_lang=zh-hk)在买卖两侧各计 0.1% 印花税并向上取整至港元，每侧另以 0.1% 作为手续费及滑点的统一假设。没有复现券商最低收费、交收、实际竞价深度或盘中停牌风险。
- 2026 年 12 月 24 日为半日市。雅虎日线成交量为零，当日的腾讯财经[腾讯](https://qt.gtimg.cn/q=hk00700)和[小米](https://qt.gtimg.cn/q=hk01810)报价时间为 11:59:59，早于收市竞价，两者的午间价格和雅虎日线收盘价有差异。仅用腾讯的成交量、开盘价、昨收与当日范围交叉核验，保留雅虎收盘估算，禁止据此补记当日交易。备用报价依赖当日留存，历史复算须保留原始缓存。模型尚未完成独立的样本外评估，概率没有扣除成本。

在本目录用 `python -B -m unittest test_hk` 验证假日、周涨跌、手数、费用、重复更新与缺数保护。上层任务调用 `hk.update(报告日期, 缓存目录, 上次返回的 state)`，首次传入 `None`。日涨跌以最近两个交易日收盘价计算，周涨跌从上周最后一个交易日收盘算起。
