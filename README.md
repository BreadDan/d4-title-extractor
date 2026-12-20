# D4 Title Extractor — 暗黑破坏神 IV 头衔视频提取工具

> **English Summary**: A lightweight, offline Python CLI tool (OpenCV + RapidOCR) that extracts all **Diablo IV** title prefixes and suffixes from a scrolling gameplay recording into a structured Excel workbook (`.xlsx`). It preserves exact in-game order and Blizzard's duplicate titles, detects seasonal leaf badges (`_赛季`), and avoids UI noise (mouse hover highlights, stationary cursor, panel close). For algorithm details and trade-off analysis, see [DESIGN.md](./DESIGN.md).
>
> **Localization Tip / 本地化提示**: This repository is written in **Simplified Chinese** with bilingual highlights (English / 中文). If you play Diablo IV in English, Japanese, Korean, or another language—or want to adapt the docs and suffix tags (e.g., `_赛季` → `_Season`)—you can simply pass `extract_d4_titles.py` and the Markdown files to an AI assistant (such as ChatGPT, Claude, or Gemini) to translate the UI labels, adjust the OCR language model, and localize the output headers in minutes.

---

## 背景与痛点 / Problem Statement

在《暗黑破坏神 IV》中，角色头衔由「前缀 + 后缀」自由组合，目前**合计超过 1,000 个条目**。但在引入本工具之前，想要在游戏里挑出并找到目标头衔非常困难：

- **没有内建搜索**：只能在左侧「前缀」、右侧「后缀」两个狭长的滚动框里一页页翻找。
- **中文看似“乱序”**：实测排序并非拼音序、笔画序，也不是英文 A–Z 序，而是接近 **Unicode 码点序**（基本汉字区 `U+4E00..U+9FFF`，例如 `不` → `专` → … → `高` → `魅` → `鱼` → `鲁` → `黑`），末尾还额外追加了新批次（例如后缀 `龙骑士` 之后又从 `专家` 重新起排）。对玩家而言几乎无法靠直觉定位。
- **重复条目无法直接去重**：游戏内本身存在连续同名头衔（如连续两个 `不屈的`、三个 `无畏的`），需要如实保留位置。

![暗黑破坏神 IV 头衔自定义界面](./docs/screenshot.jpg)

因此本项目通过录制一段简单的滚动视频（约 2 分半），用离线视觉追踪 + OCR 自动导出可筛选、可搜索且**严格保序**的 Excel 清单，彻底解决“组合头衔找不到”的痛点。

---

## 核心亮点 / Key Features

- **零文本去重、严格保序**：以连续滚动偏移 `scroll_y` 还原物理卡片槽位 `k`，天然保留暴雪自带的重复头衔（如连续两个 `不屈的`、三个 `无畏的`）。
- **抗干扰滚动追踪**：通过 **行中值去背景** 消除 `72 px` 周期性边框与暗色底色，结合 **多段纵向子模板匹配**，稳健应对鼠标悬停红框和静止光标遮挡。
- **自动避开无效画面**：实时比对顶部「前缀 / 后缀」标题栏状态，录屏末尾关闭界面切回装备页时自动截断。
- **角标自动聚类**：仅在非悬停卡片右下角做背景差分与形状聚类，实测确认当前版本仅存在 `1` 种角标（白色叶子 → `_赛季`）。
- **离线 OCR + 复核闭环**：基于 `RapidOCR (ONNX Runtime)` 纯本地识别，低置信度自动多帧投票，仍 `< 0.90` 的条目导出复核拼图并在 Excel 中标黄。

---

## 处理流程 / Pipeline

```mermaid
flowchart TD
    A["输入录屏 MP4<br/>(1920×1080 / 其他 16:9)"] --> B["自动探测滚动区间<br/>+ 标题栏关闭检测"]
    B --> C["行中值去背景<br/>提取纯文字特征"]
    C --> D["多段子模板纵向追踪<br/>计算连续偏移 scroll_y"]
    D --> E["映射物理槽位 k = round(world_y / 72)<br/>保留前 3 张最佳非悬停候选帧"]
    E --> F["右下角角标差分聚类<br/>识别白色叶子 -> 追加 _赛季"]
    E --> G["OCR 预处理<br/>(裁边 / 1.5×放大 / 反相白底黑字)"]
    G --> H["RapidOCR 离线识别<br/>低置信度触发多帧投票"]
    F --> I["汇总并导出 Excel (.xlsx)<br/>双工作表：前缀 / 后缀"]
    H --> I
    H --> J["导出低置信度复核拼图<br/>_review/low_confidence_cards.png"]
```

---

## 实测效果 / Benchmark Results

测试样本：`1920×1080`，`28.77 fps`，时长 `02:35.42`（4,470 帧）

| 指标 | 前缀 (Prefix) | 后缀 (Suffix) | 合计 / 备注 |
| :--- | :---: | :---: | :--- |
| 自动提取卡片数 | `517`（补末项 `黑铁` 后 **`518`**） | **`529`** | **`1,047`** 条 |
| 滚动追踪空洞 (`gaps`) | `0` | `0` | 连续完整 |
| 追踪最低帧相关度 | `0.581`（仅 1 处警告） | **`0.931`**（0 警告） | 稳定可靠 |
| `_赛季` 角标命中 | `47` | `49` | `96` 条（唯一聚类） |
| 保留的连续重复组 | `16` 组 | `8` 组 | 如 `不屈的`×2、`无畏的`×3 |
| OCR 高置信度 (`>= 0.90`) | `513 / 517` | `520 / 529` | **`98.8%`**（仅 13 条待复核） |

13 条低置信度复核项中，经看图核对实际正确 6 条，修正 7 条形近字 / 生僻字（`瞒珊的 → 蹒跚的`、`鬼崇的 → 鬼祟的`、`愧儡 → 傀儡`、`渣澤 → 渣滓`、`过人 → 邋遢人`、`哗 / [未识别] → 哞`）。

---

## 环境与快速开始 / Quick Start

### 游戏与录制环境

- **游戏分辨率**：`1920×1080`（其他 16:9 分辨率按比例自动缩放）
- **录屏工具**：Windows 自带 **Xbox Game Bar（`Win + G`）**
- **录制建议**：先从顶部到底部滚完「前缀」，再从顶部到底部滚完「后缀」；尽量避免鼠标光标长时间停在按钮正中

### Python 环境依赖

- Python 3.10+
- `opencv-python`
- `rapidocr_onnxruntime`（含 `onnxruntime`）
- `numpy`
- `openpyxl`

```bash
pip install rapidocr_onnxruntime openpyxl
```

### 运行命令

```bash
# 基本用法
python extract_d4_titles.py "path/to/recording.mp4" -o "D4头衔提取结果.xlsx"

# 可选：自定义复核截图输出目录
python extract_d4_titles.py "path/to/recording.mp4" -o "output.xlsx" --review-dir "_review"
```

### 输出说明

- **Excel 文件**：包含两个工作表 `前缀` 和 `后缀`，列为 `序号`、`头衔`（带叶子角标的条目自动追加 `_赛季`），默认冻结表头并开启筛选，低置信度行以浅黄底色标记。
- **复核目录**：
  - `low_confidence_cards.png`：所有置信度 `< 0.90` 的原始卡片拼图，便于人工快速校对。
  - `icon_clusters.png`：当检测到超过 1 种右下角角标时自动生成，用于确认是否为新 DLC / 活动标识。

---

## 目录结构 / Repository Structure

```text
.
├── extract_d4_titles.py     # 可复用主程序（CLI 工具）
├── README.md                # 项目说明、背景痛点与快速开始
├── DESIGN.md                # 算法原理、踩坑记录与方案权衡
├── docs/
│   └── screenshot.jpg       # 录屏截图示例（说明痛点）
├── .gitignore               # 忽略录屏视频、临时缓存与敏感文件
├── D4头衔提取结果.xlsx       # 导出的 Excel 结果
└── _review/                 # 复核截图目录（运行时生成，已忽略）
```

---

## 延伸阅读 / Further Reading

- [DESIGN.md](./DESIGN.md)：详细拆解 **先像素拼接再 OCR** 与 **先 OCR 再按 `(t, y, text)` 数学拼接** 的工程权衡、实测遇到的 5 个关键 Bug 及修复方案，以及后续可扩展方向。
