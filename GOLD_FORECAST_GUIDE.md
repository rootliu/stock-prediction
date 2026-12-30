# Gold Price Forecast Tool / 黄金价格预测工具

## 概述

基于机器学习的黄金价格每日预测工具，输出统一为 **人民币/克 (CNY/g)**，显示每日 16:00 收盘预测价。

采用 **Multi-Bar 架构**: 从 SHFE AU 60min K 线聚合出 6 个时点 (04:00/09:00/12:00/16:00/20:00/24:00)，每个时点独立训练 GBM 模型预测当日 16:00 收盘价，最终加权聚合输出。

### 核心特性

- **Multi-Bar 多时点预测**: 6 个 checkpoint 模型加权聚合，比单日线预测误差降低 ~77%
- **夜盘/日盘分时数据**: 自动获取 SHFE AU 60min K 线，包含完整夜盘 (21:00-02:30) 信息
- **跨市场信号**: 自动融合 DXY 美元指数、VIX 恐慌指数、US10Y 美国国债收益率、USDCNY 汇率、COMEX 隔夜收益率、内外盘价差
- **波动率 Regime 自适应**: 自动检测 low/normal/high/extreme 四档波动率，高波时压缩预测幅度
- **Checkpoint 可追溯**: 输出每个时点的独立预测值、权重、置信度
- **统一输出**: CNY/克，每天一行，附带波动区间

### 模型对比 (2026-03-27 实测)

| 指标 | 旧模型 (日线) | 新模型 (Multi-Bar) |
|------|-------------|-------------------|
| 预测值 | 1010.31 | 987.69 |
| 实际值 | 991.88 | 991.88 |
| 误差 | 18.43 (1.86%) | **4.19 (0.42%)** |
| 方向 | 错 (预测涨, 实际跌) | **对 (预测跌, 实际跌)** |
| 方向准确率 (训练) | ~50% | **68-83%** |

---

## 快速开始

```bash
cd stock-prediction

# 默认模式: 含回测 + 预测 (较慢)
python run_gold_analysis.py

# 快速预测: 跳过回测 (~30 秒)
python run_gold_analysis.py --skip-backtest

# 极速模式: 跳过回测和跨市场信号 (~15 秒)
python run_gold_analysis.py --skip-backtest --skip-cross-market

# 预测到指定日期
python run_gold_analysis.py --skip-backtest --target-end 2026-04-10

# 使用旧版日线模型 (对比用)
python run_gold_analysis_legacy.py --skip-backtest
```

**重要**: 需要从 `stock-prediction/` 目录运行，或确保 `.venv` 已激活。
虚拟环境路径: `stock-prediction/.venv/bin/python`

---

## 命令行参数

| 参数 | 默认值 | 说明 |
|------|--------|------|
| `--target-end` | `2026-04-03` | 预测截止日期 (YYYY-MM-DD) |
| `--lookback` | `240` | 模型训练窗口大小 (天数) |
| `--backtest-stride` | `10` | 回测步长 (越小越精确但越慢) |
| `--backtest-horizon` | `5` | 回测最大预测天数 |
| `--skip-backtest` | `false` | 跳过回测，仅输出预测 |
| `--skip-cross-market` | `false` | 跳过跨市场信号 |

---

## Agent / Cron 调用指南

### 作为 Python 函数调用

```python
from run_gold_analysis import main

# 默认调用 — 返回 List[Dict]
predictions = main()

# 自定义参数
predictions = main(
    target_end="2026-04-10",
    lookback=240,
    skip_backtest=True,
    skip_cross_market=False,
)

# predictions 是 List[Dict], 每个元素:
# {
#   "date": "2026-03-27",
#   "close": 987.69,           # 16:00 预测收盘价 (CNY/克)
#   "direction": "跌",          # 涨/跌/平
#   "confidence": 72.7,         # 信心度 (0-100)
#   "range_low": 962.0,         # 波动区间下限
#   "range_high": 988.0,        # 波动区间上限
#   "regime": "high",           # 波动率 regime
#   "n_checkpoints": 6,         # 参与预测的 checkpoint 数
#   "checkpoint_details": {     # 各时点独立预测
#     "04:00": {"pred_close": 964.31, "weight": 0.039, ...},
#     "09:00": {"pred_close": 965.29, "weight": 0.084, ...},
#     "12:00": {"pred_close": 978.58, "weight": 0.198, ...},
#     "16:00": {"pred_close": 984.13, "weight": 0.362, ...},
#     ...
#   }
# }
```

### 作为 CLI 工具调用 (cron / 定时任务)

```bash
# macOS cron: 快速预测未来 7 个交易日
python run_gold_analysis.py --skip-backtest --target-end $(date -v+7d +%Y-%m-%d)

# Linux cron:
python run_gold_analysis.py --skip-backtest --target-end $(date -d "+7 days" +%Y-%m-%d)

# 每周末完整回测 + 预测
python run_gold_analysis.py --backtest-stride 5 --target-end $(date -v+14d +%Y-%m-%d)
```

### Agent 调用场景

| 用户指令 | 对应命令 |
|---------|---------|
| "看看明天金价" | `python run_gold_analysis.py --skip-backtest --target-end <明天日期>` |
| "预测下周金价" | `python run_gold_analysis.py --skip-backtest --target-end <下周五日期>` |
| "预测到月底" | `python run_gold_analysis.py --skip-backtest --target-end <月底日期>` |
| "跑个完整回测" | `python run_gold_analysis.py --backtest-stride 5` |
| "快速预测不要回测" | `python run_gold_analysis.py --skip-backtest --skip-cross-market` |
| "用旧模型对比" | `python run_gold_analysis_legacy.py --skip-backtest` |

---

## 输出格式

### 主预测表

```
日期          16:00预测(元/克)  方向      涨跌   信心度        波动区间  checkpoint
-------------------------------------------------------------------------------------
2026-03-27          987.69     跌     -8.29   72.7%       [962~988]       6
2026-03-30          984.09     跌     -3.60   90.0%       [977~984]       6
2026-03-31          982.86     跌     -1.23   78.0%       [979~984]       6
2026-04-01          983.51     涨     +0.65   80.3%       [981~986]       6
```

- **方向**: 涨/跌/平 (变动 < 0.5 元/克 视为平)
- **信心度**: 0-100%，综合模型投票一致性 (40%) + 分类器概率 (60%)
- **波动区间**: 各 checkpoint 预测值的 min/max ± 0.2%
- **checkpoint**: 参与预测的时点数量 (满分 6)

### Checkpoint 细节 (首日)

```
  Checkpoint Details:
    04:00  pred=  964.31  w=0.039  prob=51.7%  base=981.76
    09:00  pred=  965.29  w=0.084  prob=40.5%  base=981.76
    12:00  pred=  978.58  w=0.198  prob=17.6%  base=991.84
    16:00  pred=  984.13  w=0.362  prob=10.9%  base=992.90
    20:00  pred=  984.13  w=0.155  prob=10.9%  base=992.90
    24:00  pred=  985.61  w=0.161  prob=4.9%   base=999.06
```

- **pred**: 该时点模型的独立预测值
- **w**: 归一化权重 (16:00 权重最大 ~0.36)
- **prob**: 上涨概率 (< 50% 表示看跌)
- **base**: 该时点使用的基准价 (夜盘时点用夜盘收盘, 日盘时点用日盘价)

---

## 模型架构

```
SHFE AU 60min K线 ──→ 聚合为 6 个 checkpoint bar
SHFE AU 日线      ──→     ┌──────────────────────────┐
COMEX (GC=F)      ──→     │  Multi-Bar Feature Engine │
USDCNY            ──→     │  (分时+日线+跨市场特征)    │
DXY / VIX / US10Y ──→     └──────────┬───────────────┘
                                      │
                    ┌─────────────────┼─────────────────┐
                    │         │         │         │      │
               Model_04   Model_09  Model_12  Model_16  ...
               (w=0.05)   (w=0.10)  (w=0.20)  (w=0.35)
                    │         │         │         │      │
                    └─────────────────┼─────────────────┘
                                      │
                         时间衰减加权聚合
                                      │
                     波动率 Regime 自适应压缩
                     (low=0% / normal=15% / high=45% / extreme=70%)
                                      │
                            最终 16:00 预测 (CNY/克)
```

### 6 个 Checkpoint

| 时点 | 数据范围 | 权重 | 说明 |
|------|---------|------|------|
| 04:00 | 夜盘尾段 (00:00-02:30) | 5% | 最早隔夜信号 |
| 09:00 | 完整夜盘 (21:00-02:30) | 10% | 含完整隔夜信息 |
| 12:00 | 上午盘 (09:00-11:30) | 20% | 半日走势 |
| 16:00 | 全天 (09:00-15:00) | 35% | 最高权重 |
| 20:00 | 日盘完整 (次日预测) | 15% | 为次日预判 |
| 24:00 | 夜盘前半 (次日预测) | 15% | 夜盘动量 |

### 特征工程 (每个 checkpoint 32 维)

**分时特征 (9 维)**:
- session_return, session_range, session_volume_ratio
- gap_from_prev_close, high_low_position, vwap_deviation
- bar_count, momentum_3bar, last_bar_return

**日线特征 (14 维)**:
- lag_1~5, ret_1/3/5, ma_5/10/20, ma_gap_5/10/20, vol_5

**跨市场特征 (7 维)**:
- comex_overnight_return, comex_shfe_premium
- dxy_5d_change, vix_level, vix_regime
- us10y_5d_change, usdcny_direction

**元特征 (2 维)**:
- hours_to_target, day_of_week

### 波动率 Regime

| Regime | 年化波动率 | 预测压缩 | 方向阈值 |
|--------|----------|---------|---------|
| low | < 15% | 0% | 50% |
| normal | 15-30% | 15% | 55% |
| high | 30-50% | 45% | 60% |
| extreme | > 50% | 70% | 65% |

当前 (2026-03-27): **high** regime, 47.6% 年化波动率。

---

## 文件结构

```
stock-prediction/
├── run_gold_analysis.py          # Multi-Bar 版入口 (当前版本)
├── run_gold_analysis_legacy.py   # 旧版日线模型 (对比用)
├── ml-service/models/
│   ├── multi_bar_predictor.py    # 多时点预测核心
│   ├── multi_bar_features.py     # checkpoint 聚合 + 特征工程
│   ├── volatility_regime.py      # 波动率 regime 管理
│   ├── predictor.py              # 旧版预测器 (legacy 使用)
│   └── external_direction.py     # 外部方向特征
```

---

## 依赖

```
akshare>=1.12.0
yfinance>=0.2.0
scikit-learn>=1.4.0
pandas>=2.1.0
numpy>=1.26.0
```

---

## 单位换算参考

| 换算 | 公式 |
|------|------|
| COMEX (USD/oz) → CNY/克 | `USD价格 * USDCNY汇率 / 31.1035` |
| 1 金衡盎司 (troy oz) | 31.1035 克 |
| SHFE AU | 已经是 CNY/克，无需换算 |

---

## Changelog

### v2.0 (2026-03-27) — Multi-Bar 架构

- 从日线单点预测改为 60min 多时点预测
- 新增 6 个 checkpoint 独立模型
- 新增波动率 regime 自适应压缩
- 新增夜盘/日盘分时特征
- 新增跨市场直接特征 (COMEX 隔夜收益率等)
- 方向准确率从 ~50% 提升至 68-83%
- T+1 预测误差从 1.86% 降至 0.42% (实测)

### v1.0 — 日线模型 (Legacy)

- 三模型融合 (Linear / Boosting / Ensemble)
- 跨市场微调 (±0.3% cap)
- 极端行情 2σ 过滤 + 40% 压缩
- 保留在 `run_gold_analysis_legacy.py`

### Direct 实验对照（2026-12-03）

定时调用和正式字段不变。在成功报告的 JSON `predictions[]` 和 CSV 中，
`challenger_state` 区分三日跌势中的单日急跌、普通跌势、涨势或横盘；
`challenger_n` 是同类且已到期、不重叠的历史样本数；
`challenger_up/down/flat` 是收缩后的三分类频率（0–1，涨跌阈值 ±0.5 元/克），
`challenger_close` 是实验价格。不得用这些字段覆盖 `close`、`confidence`、
`direction_signal` 或情景表。少于 20 例、频率未达 60% 或价格与方向不一致时
`challenger_signal=watch`；非 watch 也不代表信号已验证。
在原 cron 命令前设置 `GOLD_SHADOW_REVERSAL=0` 可停用实验字段，无须切换模型或更改历史报告。
参见 [12 月 3 日回测与复现](report/gold_backtest_2026-12-03/review.md)。

### Direct 定时运行与归档（2026-12-19）

- cron 仍使用 `scripts/run_gold_direct_report.sh /tmp/gold-direct-agent`。早间和休市日按最近已收盘沪金交易日 16:00（上海）验证行情，优先使用符合该时点的缓存，不写回较旧数据。它不是纳入后续美盘的盘中预测。
- 推送仍以本次 `manifest.json` 为准。首日 `watch` 时汇报版会注明观望原因和校准样本量；点预测方向未必是概率最高的方向。不要只抽取点价和百分数。
- 此输出目录的已完成运行按运行 ID 另存到本机 `.cache/gold-issued/`，成功时保存预测和输入指纹，失败时仅记状态与原因，不代表飞书送达。归档只用于核对，不作为推送或训练来源，不进入 Git。归档失败会提示，但不影响已生成的报告。设置 `GOLD_DIRECT_ARCHIVE_DIR` 可指定独立目录（也适用于其他输出目录），设为 `0` 关闭。清理缓存前请保留此目录。
- 正式模型不使用实验组合。`scripts/evaluate_gold_reversal.py --pool` 仅在离线配对评分时启用，可用 `--history` 指定更早的 direct CSV 预热。省略两项即为原对照流程。见 [12 月 19 日回测、走势图与复现](report/gold_backtest_2026-12-19/review.md)。

### Direct 方向对照（2026-12-21）

原定时命令不变。成功的 direct 报告默认在 Markdown 中增加“方向对照（实验，全部观望）”，
在 JSON 的 `predictions[]` 和 CSV 中附加 `compass_*` 字段。只用于观察，推送时不得覆盖
正式点价、方向、`confidence`、`direction_signal` 或情景预测，不要把方向相反解释为交易信号。

- `compass_state` 为半年趋势、异常波动后暂时反转或历史不足。`compass_rule` 是校准前方向（涨 1、跌 -1、未定 0）。
- `compass_up/down/flat` 和 `compass_rule_probability` 取值 0 至 1，后者是初判方向的概率，无初判时为空。`compass_conflict` 表示相反方向的概率更高。
- `compass_direction` 是校准后概率最高的类别，`compass_confidence` 是对应百分数（0 至 100），最高并列时为 `undecided` 和空值。与正式点价方向的信心不是同一口径。
- `compass_exposure` 为历史折算权重，不是独立样本数。`compass_close` 为实验点价，`compass_signal` 固定为 `watch`。

在原命令前加 `GOLD_SHADOW_COMPASS=0` 可单独关闭，与 `GOLD_SHADOW_REVERSAL` 互不影响。
见 [配对回测、校准反向分析及复现](report/gold_direction_2026-12-21/review.md)。

### 方向与信心分离（2026-12-30）

沿用原定时入口和正式字段。V2 与原版并列，仅供归档观察，不能覆盖 Direct，也不能据此提高推送信心。

- `compass_v2_direction` 是校准前初判（`up/down/undecided`），不是概率最大类别。`compass_v2_confidence` 是初判一侧的概率百分数，无初判时为空；`compass_v2_up/down/flat` 为 0 至 1。
- 当 `compass_conflict=true` 时，保留原有平盘概率，剩余概率由涨跌平分。无论因冲突还是原本就相等，只要 `compass_v2_neutral=true`，就应描述为“没有方向优势”，`compass_v2_close` 等于基准价。非中性时沿用原实验点价。所有 `compass_v2_signal` 均为 `watch`。
- 在原命令前加 `GOLD_SHADOW_COMPASS_V2=0` 只关闭新版，`GOLD_SHADOW_COMPASS=0` 关闭两版。调用方应允许实验字段缺失。不要读取失败运行或上次成功运行的文件作为本次预测。
- 离线评估加 `--guard` 才会比较 V2 并生成方向置信度分档。`expiry` 仅用于回测，不在定时预测中启用。见 [分档、历史压力测试和复现命令](report/gold_direction_2026-12-30/review.md)。
