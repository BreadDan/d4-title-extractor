# 设计文档与算法复盘（DESIGN.md）

> **English Summary**: This document details the computer vision architecture, trade-offs, and debugging lessons behind `extract_d4_titles.py`. Specifically, it compares **pixel-first scroll stitching** against **OCR-first `(t, y, text)` sequence alignment**, explains how real-world UI artifacts were solved (periodic `72 px` card borders, hover highlights, stationary mouse cursor, panel close detection, and corner badge clustering), and outlines future improvements.
>
> **Localization Tip / 本地化提示**: Written in Simplified Chinese with bilingual section headers and summaries (English / 中文). To read or adapt this design doc for another language or Diablo IV client locale, feed `DESIGN.md` and `extract_d4_titles.py` to an AI assistant (e.g., ChatGPT, Claude, Gemini) to translate terminology, OCR prompts, and badge labels.

本文档记录 `extract_d4_titles.py` 的核心算法设计、真实录屏调试中遇到的坑，以及关于 <strong>「先像素拼接再 OCR」与「先 OCR 再做序列拼接」</strong> 两种工程路线的对比思考。

---

## 1. 问题定义与核心约束 / Problem & Constraints

从《暗黑破坏神 IV》头衔滚动录屏中提取列表，和普通 OCR 任务相比有 4 个特殊约束：

1. **必须保留真实重复**：暴雪游戏内本身存在连续同名头衔（例如前缀连续两个 `不屈的`、三个 `无畏的`），**不能** 简单用 `set()` 去重。
2. **必须严格保序**：输出结果用于玩家在游戏中按顺序快速定位目标头衔（实测游戏内中文头衔近似按 **Unicode 码点序 `U+4E00..U+9FFF`** 排列，并非拼音或英文 A–Z 序，且末尾有新批次追加）。
3. **需要区分角标**：卡片右下角有白色叶子图标（赛季来源），需追加 `_赛季` 后缀，同时排查是否存在其他 DLC 角标。
4. **存在 UI 噪声**：滚动过程中鼠标可能悬停在卡片上（产生亮红色高亮框 + 静止白色箭头），录屏末尾还会关闭面板切回装备页。

---

## 2. 方案对比 / Pixel-First vs. OCR-First Stitching

```mermaid
flowchart LR
    subgraph A["方案 A：先 OCR 再去重 / 序列拼接"]
        direction TB
        A1["固定间隔抽帧"] --> A2["每帧对全部卡片跑 OCR<br/>得到 (t, y, text)"]
        A2 --> A3["字符串重叠对齐<br/>+ 缺口回溯补抓"]
        A3 --> A4["最终列表"]
    end

    subgraph B["方案 B（本项目采用）：先像素拼接再 OCR"]
        direction TB
        B1["逐帧行中值去背景<br/>提取纯文字特征"] --> B2["多段模板匹配<br/>还原连续滚动 scroll_y"]
        B2 --> B3["按物理槽位 k 取最佳帧<br/>(非悬停 + 静止 + 居中)"]
        B3 --> B4["每张卡仅 OCR 1 次<br/>(低分补跑 2/3 帧投票)"]
    end
```

| 对比维度 | 简单 OCR + `set()` 去重 | 固定间隔 OCR + `(t, y, text)` 拼接 | 像素特征拼接 + 按槽位 OCR（本项目） |
| :--- | :--- | :--- | :--- |
| **保留真实重复**（`不屈的`×2） | ❌ 丢失 | ⚠️ 一般可保留；但若两帧恰好只重叠在同名卡上存在二义性 | ✅ 按物理槽位 `k` 区分，100% 保留 |
| **抗 OCR 错字干扰** | ❌ 产生假重复 | ⚠️ 需额外引入模糊匹配（如 `蹒跚的` vs `瞒珊的`） | ✅ 拼接阶段完全不依赖 OCR 结果 |
| **CPU 算力开销** | 高（大量静止 / 重叠帧重复 OCR） | 高（约 3~5× 冗余 OCR，仍需回溯） | **低**（OpenCV 追踪仅十余秒，每卡通常 1 次 OCR） |
| **低帧率 / 跳屏 / 离散截图** | 可用 | ✅ **更有优势** | ❌ 依赖连续帧重叠 |

> **工程结论**：对于连续录屏，<strong>「像素特征负责对齐与顺序 + 按槽位按需 OCR」</strong> 是速度与准确率兼得的最佳实践；而 <strong>「`(t, y, text)` 序列拼接 + 缺口回溯」</strong> 在手动翻页截图、极低帧率录屏或滚动条宏观校验场景下非常有价值，两者也可以组合作为兜底。

---

## 3. 核心算法与踩坑复盘 / Algorithms & Lessons Learned

### 坑 1：周期性边框导致模板匹配误跳 `±72 px`

- **现象**：早期直接使用灰度图（或高斯模糊差分）做 `cv2.matchTemplate` 时，静止帧或微抖帧偶尔会误判 `dy = +72` 或 `-18`，造成累积漂移与“幻影重复”（如原本只有 1 个 `主宰者` 却被拆成 2 张）。
- **根因**：每张卡片相隔精确 `72 px`，且水平边框线像素几乎完全一致，产生强烈的周期性相关峰。
- **解决（`text_only_feature`）**：对卡片内部区域 **按行减去中值**：

  ```python
  inner = gray[:, 20:-20]
  row_med = np.median(inner, axis=1, keepdims=True)
  feat = np.clip(inner.astype(np.float32) - row_med, 0, 255).astype(np.uint8)
  ```

  减完之后，暗色背景与整行水平边框全部归零，只剩下非周期的纯中文字形笔画。配合 `dy=0` 优先保护（`corr0 >= best - 0.05 and corr0 > 0.80` 时强制 `dy=0`），彻底消除了边框误匹配和静止帧漂移。

### 坑 2：鼠标悬停红框与静止光标拉低相关度

- **现象**：前缀滚动到 `t=60s~65s` 时，鼠标光标停在屏幕中央卡片上（如 `乐观的`、`创造者的`），文字滚动而白色箭头不动，导致单一中段模板相关度骤降至 `~0.50`。
- **解决（`measure_shift` + 候选帧打分）**：
  1. 位移追踪时同时测试 **下段、上段、中段、底段** 4 个纵向子模板，取最高相关分，只要有一段未被光标覆盖即可准确锁定 `dy`。
  2. 每个物理槽位 `k` 从多帧观测中打分筛选 Top-3 候选帧：

     ```python
     score = (0.0 if hovered else 1000.0) + (200.0 if dy == 0 else 0.0) - center_dist
     ```

     优先挑选 **非悬停、静止、远离上下渐变区** 的清晰画面。

### 坑 3：录屏末尾关闭头衔面板，混入角色装备界面

- **现象**：约 `152.8s` 时用户关闭了头衔界面切回装备页，自动探测如果不判断面板状态，会把装备图标和背景误追踪成卡片。
- **解决（`is_title_panel_open`）**：提取开头帧顶部固定的「前缀 / 后缀」标题栏区域作为参考，每 5 帧检查平均像素差；一旦差值 `>= 12.0`，立即终止该列时间范围。

### 坑 4：右下角角标聚类与误判排除

- **现象**：最初对全量卡片直接做角落差分时，红框悬停边缘、鼠标光标和关闭后的背景图被聚成了 `7` 类噪声。
- **解决（`detect_corner_icons`）**：
  1. **仅检测非悬停候选帧** 的右下角区域；
  2. 以所有干净卡片右下角的 **逐像素中值** 作为空背景模板，做绝对差分统计亮像素；
  3. 对命中的角标做带 `±3 px` 偏移容错的模板匹配聚类。

  最终在 `1,046` 张卡片中精准聚类出 **`1` 种角标**（白色叶子，共 96 张），确认当前版本无 DLC 角标。

### 坑 5：OCR 形近字与单字识别

- **预处理（`preprocess_for_ocr`）**：裁掉边框和右下角叶子图标 → `1.5×` 双三次放大 → 5%～99.5% 分位点线性拉伸 → **反相为白底黑字** + 留白边框 → 关闭 `use_cls`（游戏文字恒为水平）。
- **结果**：`1,046` 张中 `1,033` 张置信度 `>= 0.90`（`98.8%`）。仅 13 张进入 `_review/low_confidence_cards.png` 人工复核，成功拦截了 `蹒跚的`、`鬼祟的`、`傀儡`、`渣滓`、`邋遢人` 以及彩蛋单字 `哞`（口+牟）。

---

## 4. 已知局限与可扩展方向 / Limitations & Roadmap

1. **最末一张边缘卡片**：本次前缀列表最底部 `黑铁` 恰在可视区下沿渐变边界处未完全满足完整卡片判定，后续可额外抓取静止末帧的底部渐变区补齐。
2. **分辨率适配**：当前坐标基于 `1920×1080` 按 16:9 等比缩放；若要支持 21:9 带鱼屏或窗口化录屏，可通过模板匹配自动定位「编辑个人资料 / 头衔」面板边框。
3. **宏观校验**：可增加右侧 **滚动条滑块位置** 追踪，在低相关帧出现时自动校验是否发生跨屏跳帧，并触发局部补扫。
4. **OCR 并行化 / 缓存**：当前单线程 CPU 识别 `1,046` 张约需 `5~6` 分钟，可加入结果 JSON 缓存与多进程池进一步提速。
