#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Diablo IV (暗黑破坏神IV) 头衔前缀/后缀视频提取工具

功能：
1. 自动扫描录屏中「前缀」(左列) 和「后缀」(右列) 的滚动画面
2. 使用“行中值去背景”纯文字特征追踪纵向滚动偏移：
   - 完全消除卡片水平边框的周期性误匹配与累积漂移
   - 保留游戏内原生顺序与重复条目（例如连续两个“不屈的”）
   - 自动优先选用非悬停（无红框、无光标遮挡）的清晰帧
3. 自动检测卡片右下角角标（目前为白色叶子 -> 后缀追加 `_赛季`）
4. 使用 RapidOCR 离线识别简体中文，支持低置信度多帧投票与复核清单导出
5. 输出包含「前缀」「后缀」两个工作表的 Excel (.xlsx)

用法：
    python extract_d4_titles.py [视频路径] [-o 输出.xlsx] [--review-dir 复核目录]
"""

import argparse
import os
import re
import sys
from collections import Counter
from pathlib import Path

import cv2
import numpy as np
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from rapidocr_onnxruntime import RapidOCR

# 1920x1080 标准界面坐标（会按视频实际分辨率等比缩放）
REF_W, REF_H = 1920, 1080
COLS_REF = {
    "前缀": (1304, 1524),
    "后缀": (1590, 1811),
}
VP_Y1_REF, VP_Y2_REF = 400, 817  # 无渐变遮罩的 6 张完整卡片可视区
PITCH_REF = 72
CARD_H_REF = 57


def scale_rect(val: int, cur: int, ref: int) -> int:
    return int(round(val * cur / ref))


def is_hovered(card_bgr: np.ndarray) -> bool:
    """判断卡片是否处于鼠标悬停红框高亮状态。"""
    b, g, r = cv2.split(card_bgr.astype(np.float32))
    return float(np.mean(r - 0.5 * (g + b))) > 12.0


def text_only_feature(gray: np.ndarray) -> np.ndarray:
    """
    行中值去背景：消除暗色底色与等间距水平边框线，只保留纯文字与角标亮像素。
    """
    inner = gray[:, 20:-20] if gray.shape[1] > 40 else gray
    row_med = np.median(inner, axis=1, keepdims=True)
    return np.clip(inner.astype(np.float32) - row_med, 0, 255).astype(np.uint8)


def is_title_panel_open(frame_bgr: np.ndarray, ref_header: np.ndarray) -> bool:
    """判断「前缀 / 后缀」标题栏是否仍然打开（防止录屏末尾关闭界面后误识别角色装备页）。"""
    h, w = ref_header.shape[:2]
    # Header coords are scaled identically outside; here compare via simple MAE
    return float(np.mean(cv2.absdiff(frame_bgr, ref_header))) < 12.0


def measure_shift(prev_feat: np.ndarray, curr_feat: np.ndarray) -> tuple[int, float, float]:
    """
    计算两帧间的垂直滚动偏移 dy（正值 = 列表向下滚 / 画面向上移）。
    使用多个纵向子模板取最高分，避免鼠标悬停红框或光标停在中间时拉低相关度。
    返回: (dy, best_corr, corr_at_zero)
    """
    h = prev_feat.shape[0]
    mse0 = float(np.mean(cv2.absdiff(prev_feat, curr_feat)))
    if mse0 < 1.5:
        return 0, 1.0, 1.0

    best_score = -1.0
    best_dy = 0
    best_corr0 = 0.0
    # 多段模板：即使鼠标光标挡住中间，上下段依然完全干净
    for ty1, ty2 in [(230, 405), (15, 190), (120, 300), (270, 410)]:
        if ty2 > h or ty2 - ty1 < 80:
            continue
        tpl = prev_feat[ty1:ty2, :]
        if float(np.std(tpl)) < 2.0:
            continue
        res = cv2.matchTemplate(curr_feat, tpl, cv2.TM_CCOEFF_NORMED)
        _, mv, _, ml = cv2.minMaxLoc(res)
        corr0 = float(res[ty1, 0])
        dy = ty1 - ml[1]
        if mv > best_score:
            best_score = mv
            best_dy = dy
            best_corr0 = corr0

    # 如果 dy=0 已经足够接近最高分，则不产生虚假跳变
    if best_corr0 >= best_score - 0.05 and best_corr0 > 0.80:
        return 0, best_corr0, best_corr0
    return int(best_dy), float(best_score), float(best_corr0)


def detect_scroll_range(cap: cv2.VideoCapture, fps: float, vp_y1: int, vp_y2: int,
                        x1: int, x2: int, header_box: tuple[int, int, int, int],
                        step: int = 5) -> tuple[int, int]:
    """自动探测该列发生滚动的起止帧范围（且在标题面板关闭前停止）。"""
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    hx1, hy1, hx2, hy2 = header_box
    cap.set(cv2.CAP_PROP_POS_FRAMES, min(30, total - 1))
    ret0, f0 = cap.read()
    ref_header = cv2.cvtColor(f0[hy1:hy2, hx1:hx2], cv2.COLOR_BGR2GRAY) if ret0 else None

    cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
    prev = None
    active_frames = []
    panel_end = total - 1
    idx = 0
    while True:
        ret, frame = cap.read()
        if not ret:
            break
        if idx % step == 0:
            if ref_header is not None and idx > int(fps):
                cur_h = cv2.cvtColor(frame[hy1:hy2, hx1:hx2], cv2.COLOR_BGR2GRAY)
                if not is_title_panel_open(cur_h, ref_header):
                    panel_end = max(0, idx - step)
                    break
            g = cv2.cvtColor(frame[vp_y1:vp_y2, x1:x2], cv2.COLOR_BGR2GRAY)
            feat = text_only_feature(g)
            if prev is not None:
                if float(np.mean(cv2.absdiff(prev, feat))) > 2.0:
                    active_frames.append(idx)
            prev = feat
        idx += 1

    if not active_frames:
        return 0, panel_end
    buf = int(fps)
    f_start = max(0, active_frames[0] - buf)
    f_end = min(panel_end, active_frames[-1] + buf)
    return f_start, f_end


def stitch_column_cards(video_path: str, col_name: str, x1: int, x2: int,
                        vp_y1: int, vp_y2: int, pitch: int, card_h: int,
                        f_start: int | None = None, f_end: int | None = None):
    """逐帧追踪滚动偏移并截取每张唯一物理卡片的最佳清晰图（最多保留3张候选）。"""
    cap = cv2.VideoCapture(video_path)
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    if f_start is None:
        f_start = 0
    if f_end is None:
        f_end = total_frames - 1

    cap.set(cv2.CAP_PROP_POS_FRAMES, f_start)
    vp_h = vp_y2 - vp_y1

    prev_feat = None
    scroll_y = 0
    slots: dict[int, list[tuple[float, int, bool, np.ndarray]]] = {}
    warnings = []
    min_corr = 1.0

    f_idx = f_start
    while f_idx <= f_end:
        ret, frame = cap.read()
        if not ret:
            break
        crop_bgr = frame[vp_y1:vp_y2, x1:x2]
        crop_gray = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2GRAY)
        feat = text_only_feature(crop_gray)

        if prev_feat is None:
            dy, score = 0, 1.0
            prev_feat = feat
        else:
            dy, score, corr0 = measure_shift(prev_feat, feat)
            mse0 = float(np.mean(cv2.absdiff(prev_feat, feat)))
            if mse0 >= 1.5:
                if score < min_corr:
                    min_corr = score
                if score < 0.60:
                    warnings.append((round(f_idx / fps, 2), f_idx, dy, round(score, 3)))
                scroll_y += dy
                prev_feat = feat

        # 将当前可视区所有完整落入 [0, vp_h] 的卡片映射到全局槽位 k
        k_min = int(np.ceil(scroll_y / pitch))
        k_max = int(np.floor((scroll_y + vp_h - card_h) / pitch))
        for k in range(k_min, k_max + 1):
            sy = k * pitch - scroll_y
            if sy < 0 or sy + card_h > vp_h:
                continue
            card_bgr = crop_bgr[sy:sy + card_h, :]
            hov = is_hovered(card_bgr)
            center_dist = abs((sy + card_h / 2) - vp_h / 2)
            # 评分：非悬停 >> 静止 >> 居中（远离上下边缘渐变）
            q = (0.0 if hov else 1000.0) + (200.0 if dy == 0 else 0.0) - center_dist
            lst = slots.get(k)
            if lst is None:
                slots[k] = [(q, f_idx, hov, card_bgr.copy())]
            else:
                if q > lst[0][0]:
                    lst.insert(0, (q, f_idx, hov, card_bgr.copy()))
                    if len(lst) > 3:
                        lst.pop()
                elif len(lst) < 3 and abs(f_idx - lst[0][1]) >= 2:
                    lst.append((q, f_idx, hov, card_bgr.copy()))
                    lst.sort(key=lambda item: -item[0])

        f_idx += 1

    cap.release()
    keys = sorted(slots.keys())
    gaps = [keys[i + 1] - keys[i] for i in range(len(keys) - 1) if keys[i + 1] - keys[i] > 1]
    print(f"[{col_name}] 追踪完成: 帧 {f_start}..{f_end} | 共 {len(keys)} 张卡片 "
          f"(scroll_y={scroll_y}px, min_corr={min_corr:.3f}, gaps={gaps}, warnings={len(warnings)})")
    if warnings:
        for w in warnings[:10]:
            print(f"   ⚠ 低相关帧: t={w[0]}s (frame {w[1]}), dy={w[2]}, corr={w[3]}")
    return slots, keys, warnings


def detect_corner_icons(all_col_slots: dict[str, tuple[dict, list[int]]],
                        review_dir: Path | None = None):
    """
    检查所有卡片右下角是否存在角标（仅检查非悬停卡片，避免红框与光标误判）。
    已实测确认本版本唯一角标为白色叶子（_赛季）；若检测到其他高重复新角标会另存图提示。
    """
    hits = []  # (col_name, k, bright_px, corner_bgr, diff_gray)
    for col_name, (slots, keys) in all_col_slots.items():
        # 用非悬停卡片计算干净背景中值
        clean_corners = [slots[k][0][3][31:55, -27:-2] for k in keys if not slots[k][0][2]]
        if not clean_corners:
            clean_corners = [slots[k][0][3][31:55, -27:-2] for k in keys]
        bg = np.median(np.stack(clean_corners, axis=0), axis=0).astype(np.uint8)
        for k in keys:
            # 优先取非悬停候选帧检测角标
            cand = slots[k][0]
            for c in slots[k]:
                if not c[2]:
                    cand = c
                    break
            if cand[2]:
                continue
            crn = cand[3][31:55, -27:-2]
            d = cv2.cvtColor(cv2.absdiff(crn, bg), cv2.COLOR_BGR2GRAY)
            inner = d[0:-2, 0:-2]
            px = int(np.sum(inner > 40))
            if px > 25:
                hits.append((col_name, k, px, crn, d))

    clusters = []
    for col_name, k, px, crn, d in hits:
        placed = False
        for cl in clusters:
            rep = cl[0]
            pad = cv2.copyMakeBorder(d, 3, 3, 3, 3, cv2.BORDER_CONSTANT, value=0)
            sc = float(np.max(cv2.matchTemplate(pad, rep, cv2.TM_CCOEFF_NORMED)))
            if sc > 0.62:
                cl[1].append((col_name, k, px, crn))
                placed = True
                break
        if not placed:
            clusters.append([d, [(col_name, k, px, crn)]])

    # 按数量从多到少排序：最大的聚类（叶子）标为 _赛季
    clusters.sort(key=lambda c: -len(c[1]))
    print(f"[角标检测] 共命中 {len(hits)} 张带角标卡片，聚类出 {len(clusters)} 种角标")
    icon_map: dict[tuple[str, int], str] = {}
    for ci, cl in enumerate(clusters):
        if ci == 0:
            tag = "_赛季"
        elif len(cl[1]) < 3:
            # 极少数偶发噪声（如光标边缘）不打 DLC 标签
            tag = ""
        elif len(clusters) == 2:
            tag = "_DLC"
        else:
            tag = f"_DLC{ci}"
        print(f"   类别 {ci} ({tag or '忽略'}): {len(cl[1])} 张")
        if tag:
            for col_name, k, _, _ in cl[1]:
                icon_map[(col_name, k)] = tag

    if review_dir and len(clusters) > 1:
        review_dir.mkdir(parents=True, exist_ok=True)
        rows = []
        for ci, cl in enumerate(clusters):
            row = []
            for col_name, k, _, crn in cl[1][:10]:
                big = cv2.resize(crn, (crn.shape[1] * 3, crn.shape[0] * 3),
                                 interpolation=cv2.INTER_NEAREST)
                cv2.putText(big, f"C{ci}:{k}", (2, 12),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.35, (0, 255, 0), 1)
                row.append(big)
            while len(row) < 10:
                row.append(np.zeros_like(row[0]))
            rows.append(np.hstack(row))
        out_p = review_dir / "icon_clusters.png"
        cv2.imencode(".png", np.vstack(rows))[1].tofile(str(out_p))
        print(f"   已保存角标复核图: {out_p}")

    return icon_map, len(clusters)


def preprocess_for_ocr(card_bgr: np.ndarray) -> np.ndarray:
    """裁剪文字区域（避开右下角角标与边框），放大并反相为白底黑字以提升 OCR 准确率。"""
    h, w = card_bgr.shape[:2]
    # 文字严格位于卡片中央，避开左右边框与右下角叶子图标
    crop = card_bgr[int(h * 0.14):int(h * 0.88), int(w * 0.08):int(w * 0.88)]
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    # 放大 1.5 倍（1080p 游戏文字已足够清晰，识别速度更快）
    big = cv2.resize(gray, (0, 0), fx=1.5, fy=1.5, interpolation=cv2.INTER_CUBIC)
    # 轻度线性拉伸对比度 + 反相（白底黑字）
    p5, p95 = np.percentile(big, (5, 99.5))
    if p95 - p5 > 10:
        norm = np.clip((big.astype(np.float32) - p5) * 255.0 / (p95 - p5), 0, 255).astype(np.uint8)
    else:
        norm = big
    inv = 255 - norm
    # 加白边留白，避免文字贴边漏检
    padded = cv2.copyMakeBorder(inv, 16, 16, 20, 20, cv2.BORDER_CONSTANT, value=255)
    return cv2.cvtColor(padded, cv2.COLOR_GRAY2BGR)


def clean_ocr_text(text: str) -> str:
    text = text.strip()
    text = re.sub(r"\s+", "", text)
    return text


def ocr_card_candidates(ocr: RapidOCR, candidates: list[tuple[float, int, bool, np.ndarray]]) -> tuple[str, float]:
    """对候选帧运行 OCR；第一帧置信度不足 0.96 时补充后续候选帧进行投票。"""
    results = []
    for i, (_, _, _, card_bgr) in enumerate(candidates):
        if i >= 1 and results and results[0][1] >= 0.96 and results[0][0]:
            break
        img = preprocess_for_ocr(card_bgr)
        res, _ = ocr(img, use_cls=False)
        if res:
            # 按从左到右顺序拼接多段文本
            res_sorted = sorted(res, key=lambda r: r[0][0][0])
            txt = clean_ocr_text("".join(r[1] for r in res_sorted))
            sc = float(min(r[2] for r in res_sorted))
            if txt:
                results.append((txt, sc))
        if i == 0 and results and results[0][1] >= 0.96:
            break

    if not results:
        return "", 0.0
    if len(results) == 1:
        return results[0]

    # 多帧投票：优先出现次数最多的文本，再按最高置信度排序
    counts = Counter(t for t, _ in results)
    best_txt = max(
        counts.keys(),
        key=lambda t: (counts[t], max(s for tx, s in results if tx == t)),
    )
    best_sc = max(s for tx, s in results if tx == best_txt)
    return best_txt, best_sc


def export_excel(out_path: str, data: dict[str, list[tuple[int, str, float, bool]]]):
    """导出包含「前缀」「后缀」两个工作表的美观 Excel。"""
    wb = Workbook()
    # 删除默认空表
    wb.remove(wb.active)

    header_font = Font(name="Microsoft YaHei", bold=True, size=11, color="FFFFFF")
    header_fill = PatternFill(start_color="2F3542", end_color="2F3542", fill_type="solid")
    body_font = Font(name="Microsoft YaHei", size=11)
    warn_fill = PatternFill(start_color="FFF3CD", end_color="FFF3CD", fill_type="solid")
    center = Alignment(horizontal="center", vertical="center")
    left = Alignment(horizontal="left", vertical="center")

    for sheet_name in ["前缀", "后缀"]:
        ws = wb.create_sheet(title=sheet_name)
        ws.append(["序号", "头衔"])
        ws.row_dimensions[1].height = 24
        for col_idx in (1, 2):
            cell = ws.cell(row=1, column=col_idx)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = center

        rows = data[sheet_name]
        for row_idx, (seq, title, score, needs_review) in enumerate(rows, start=2):
            c1 = ws.cell(row=row_idx, column=1, value=seq)
            c2 = ws.cell(row=row_idx, column=2, value=title)
            c1.font = body_font
            c2.font = body_font
            c1.alignment = center
            c2.alignment = left
            if needs_review:
                c1.fill = warn_fill
                c2.fill = warn_fill

        ws.column_dimensions["A"].width = 8
        ws.column_dimensions["B"].width = 28
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = f"A1:B{len(rows) + 1}"

    wb.save(out_path)
    print(f"[完成] Excel 已保存至: {out_path}")


def main():
    parser = argparse.ArgumentParser(description="从暗黑破坏神IV头衔录屏中提取前缀与后缀并导出 Excel")
    parser.add_argument(
        "video",
        nargs="?",
        default=r"C:\Users\BreadDan\Desktop\githubPJ\D4\暗黑破坏神IV 2026-12-20 10-05-35.mp4",
        help="输入 MP4 视频路径",
    )
    parser.add_argument(
        "-o", "--output",
        default=r"C:\Users\BreadDan\Desktop\githubPJ\D4\D4头衔提取结果.xlsx",
        help="输出 Excel 路径",
    )
    parser.add_argument(
        "--review-dir",
        default=r"C:\Users\BreadDan\Desktop\githubPJ\D4\_review",
        help="低置信度条目复核截图输出目录",
    )
    args = parser.parse_args()

    video_path = args.video
    if not os.path.exists(video_path):
        print(f"错误: 找不到视频文件 {video_path}", file=sys.stderr)
        sys.exit(1)

    cap = cv2.VideoCapture(video_path)
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    print(f"视频信息: {w}x{h}, {fps:.2f} fps, {total} 帧 ({total / fps:.2f}s)")

    vp_y1 = scale_rect(VP_Y1_REF, h, REF_H)
    vp_y2 = scale_rect(VP_Y2_REF, h, REF_H)
    pitch = scale_rect(PITCH_REF, h, REF_H)
    card_h = scale_rect(CARD_H_REF, h, REF_H)

    # 1. 自动检测左右列滚动时间段（并在面板关闭前自动截断）
    header_box = (
        scale_rect(1300, w, REF_W),
        scale_rect(352, h, REF_H),
        scale_rect(1820, w, REF_W),
        scale_rect(388, h, REF_H),
    )
    ranges = {}
    for col_name, (rx1, rx2) in COLS_REF.items():
        x1 = scale_rect(rx1, w, REF_W)
        x2 = scale_rect(rx2, w, REF_W)
        fs, fe = detect_scroll_range(cap, fps, vp_y1, vp_y2, x1, x2, header_box)
        ranges[col_name] = (x1, x2, fs, fe)
        print(f"[{col_name}] 自动探测滚动区间: {fs / fps:.2f}s ~ {fe / fps:.2f}s (帧 {fs}..{fe})", flush=True)
    cap.release()

    # 2. 逐列无漂移拼接提取卡片
    col_results = {}
    for col_name, (x1, x2, fs, fe) in ranges.items():
        slots, keys, _ = stitch_column_cards(
            video_path, col_name, x1, x2, vp_y1, vp_y2, pitch, card_h, fs, fe
        )
        col_results[col_name] = (slots, keys)

    # 3. 检测并聚类右下角角标
    review_dir = Path(args.review_dir)
    icon_map, n_clusters = detect_corner_icons(col_results, review_dir)

    # 4. OCR 识别
    print("[OCR] 正在加载 RapidOCR 并识别全部头衔...", flush=True)
    ocr = RapidOCR()
    excel_data: dict[str, list[tuple[int, str, float, bool]]] = {}
    low_conf_items = []

    for col_name in ["前缀", "后缀"]:
        slots, keys = col_results[col_name]
        rows = []
        total_k = len(keys)
        for seq, k in enumerate(keys, start=1):
            text, score = ocr_card_candidates(ocr, slots[k])
            tag = icon_map.get((col_name, k), "")
            full_title = f"{text}{tag}" if text else f"[未识别]{tag}"
            needs_review = (not text) or (score < 0.90)
            rows.append((seq, full_title, score, needs_review))
            if needs_review:
                low_conf_items.append((col_name, seq, k, full_title, score, slots[k][0][3]))
            if seq % 50 == 0 or seq == total_k:
                print(f"   [{col_name}] 进度: {seq}/{total_k}", flush=True)

        excel_data[col_name] = rows
        season_cnt = sum(1 for _, t, _, _ in rows if "_赛季" in t)
        print(f"[{col_name}] 识别完成: 共 {len(rows)} 条（含 _赛季 {season_cnt} 条，"
              f"低置信度/异常 {sum(1 for _, _, _, r in rows if r)} 条）")

    # 5. 导出 Excel（优先写入，确保结果不丢失）
    export_excel(args.output, excel_data)

    # 保存低置信度复核图
    if low_conf_items:
        review_dir.mkdir(parents=True, exist_ok=True)
        max_w = max(item[5].shape[1] for item in low_conf_items)
        max_h = max(item[5].shape[0] for item in low_conf_items)
        tiles = []
        for col_name, seq, k, title, score, card_bgr in low_conf_items:
            c = card_bgr.copy()
            if c.shape[1] != max_w or c.shape[0] != max_h:
                c = cv2.copyMakeBorder(c, 0, max_h - c.shape[0], 0, max_w - c.shape[1],
                                       cv2.BORDER_CONSTANT, value=(0, 0, 0))
            cv2.putText(c, f"{seq}:{score:.2f}", (4, 14),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.42, (0, 0, 255), 1)
            tiles.append(c)
        # 每行最多 4 张
        cols_grid = 4
        while len(tiles) % cols_grid != 0:
            tiles.append(np.zeros((max_h, max_w, 3), dtype=np.uint8))
        grid_rows = [np.hstack(tiles[i:i + cols_grid]) for i in range(0, len(tiles), cols_grid)]
        sheet_path = review_dir / "low_confidence_cards.png"
        cv2.imencode(".png", np.vstack(grid_rows))[1].tofile(str(sheet_path))
        print(f"[复核] 共 {len(low_conf_items)} 条低置信度条目，已保存截图至: {sheet_path}", flush=True)
        for col_name, seq, k, title, score, _ in low_conf_items:
            print(f"   - {col_name} #{seq}: '{title}' (conf={score:.3f})", flush=True)


if __name__ == "__main__":
    main()
