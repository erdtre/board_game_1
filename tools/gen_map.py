"""生成不规则多边形地图（Voronoi 切分）。

为什么要这个脚本
----------------
引擎从一开始就支持任意多边形（每个格就是一个 `polygon` + 邻接表），
但手工画一张 12 格的图要反复调顶点，容易画歪、画重叠。
用 Voronoi 切分生成，每格都是"离某个种子点最近的那片区域"，
天然既是不规则多边形、又严丝合缝不重叠、而且相邻关系一目了然。

做法
----
1. 在矩形区域内撒一组带抖动的网格种子点；
2. 每个格 = 整个矩形被"到其它种子点的中垂线"反复裁剪后剩下的部分
   （Sutherland–Hodgman 多边形裁剪，只看半平面）；
3. 两个格如果共享两个以上顶点，就算相邻（Voronoi 的边是精确重合的）；
4. 太小的碎格丢掉。

输出 `data/maps/voronoi_map.json`，坐标保留 1 位小数。

用法
----
    python tools/gen_map.py            # 默认 4×3 = 12 格
    python tools/gen_map.py 5 4        # 20 格
"""

from __future__ import annotations

import json
import math
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "maps" / "voronoi_map.json"

WIDTH = 760.0
HEIGHT = 520.0
JITTER = 0.34          # 种子偏离网格中心的比例（0 = 规整网格，1 = 很乱）
MIN_AREA = 2200.0      # 小于这个面积的碎格丢掉

# 地形表**不在这里维护**：唯一真相是 `data/terrains.json`（编辑器、服务器都读它）。
# 这里只负责把它读成 (id, 显示名, 自带标签, 权重) 四元组。
# `weight: 0` 的地形（熔岩）只给手工绘制，生成器永远不会选中。


def load_terrains() -> list[tuple[str, str, list[str], int]]:
    path = ROOT / "data" / "terrains.json"
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    out: list[tuple[str, str, list[str], int]] = []
    for item in raw.get("terrains", []):
        out.append(
            (
                item["id"],
                item.get("label") or item["id"],
                list(item.get("tags") or []),
                int(item.get("weight", 1)),
            )
        )
    return out


def shoelace(poly: list[tuple[float, float]]) -> float:
    area = 0.0
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        area += x1 * y2 - x2 * y1
    return abs(area) / 2.0


def centroid(poly: list[tuple[float, float]]) -> tuple[float, float]:
    n = len(poly)
    return (sum(p[0] for p in poly) / n, sum(p[1] for p in poly) / n)


def clip_halfplane(
    poly: list[tuple[float, float]], a: float, b: float, c: float
) -> list[tuple[float, float]]:
    """保留满足 a*x + b*y <= c 的部分（Sutherland–Hodgman）。"""
    if not poly:
        return []
    out: list[tuple[float, float]] = []
    n = len(poly)
    for i in range(n):
        p = poly[i]
        q = poly[(i + 1) % n]
        dp = a * p[0] + b * p[1] - c
        dq = a * q[0] + b * q[1] - c
        pin = dp <= 1e-9
        qin = dq <= 1e-9
        if pin:
            out.append(p)
        if pin != qin and abs(dp - dq) > 1e-12:
            t = dp / (dp - dq)
            out.append((p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t))
    return out


def voronoi_cell(
    index: int, seeds: list[tuple[float, float]]
) -> list[tuple[float, float]]:
    sx, sy = seeds[index]
    poly = [(0.0, 0.0), (WIDTH, 0.0), (WIDTH, HEIGHT), (0.0, HEIGHT)]
    for j, (qx, qy) in enumerate(seeds):
        if j == index:
            continue
        # 到 s 比到 q 更近 <=> 2x(qx-sx) + 2y(qy-sy) <= |q|² - |s|²
        a = 2.0 * (qx - sx)
        b = 2.0 * (qy - sy)
        c = (qx * qx + qy * qy) - (sx * sx + sy * sy)
        poly = clip_halfplane(poly, a, b, c)
        if len(poly) < 3:
            return []
    return poly


def make_seeds(cols: int, rows: int, rng: random.Random) -> list[tuple[float, float]]:
    dx = WIDTH / cols
    dy = HEIGHT / rows
    seeds: list[tuple[float, float]] = []
    for r in range(rows):
        for c in range(cols):
            x = (c + 0.5) * dx + rng.uniform(-JITTER, JITTER) * dx * 0.5
            y = (r + 0.5) * dy + rng.uniform(-JITTER, JITTER) * dy * 0.5
            seeds.append((min(max(x, 20.0), WIDTH - 20.0), min(max(y, 20.0), HEIGHT - 20.0)))
    return seeds


def main() -> None:
    cols = int(sys.argv[1]) if len(sys.argv) > 1 else 4
    rows = int(sys.argv[2]) if len(sys.argv) > 2 else 3
    rng = random.Random(20261125)

    terrains = load_terrains()
    pool = [t for t in terrains for _ in range(t[3])]
    if not pool:
        raise SystemExit("terrains.json 里没有任何 weight > 0 的地形，生成不出图")

    seeds = make_seeds(cols, rows, rng)
    raw = [(i, voronoi_cell(i, seeds)) for i in range(len(seeds))]

    kept = [(i, poly) for i, poly in raw if len(poly) >= 3 and shoelace(poly) >= MIN_AREA]

    # 顶点用 1 位小数，方便人工查看/修改；邻接判断也用同一精度
    rounded: list[tuple[int, list[tuple[float, float]]]] = []
    for idx, poly in kept:
        pts = [(round(x, 1), round(y, 1)) for x, y in poly]
        # 去掉连续重复点
        dedup: list[tuple[float, float]] = []
        for p in pts:
            if not dedup or dedup[-1] != p:
                dedup.append(p)
        if len(dedup) >= 3 and dedup[0] == dedup[-1]:
            dedup.pop()
        rounded.append((idx, dedup))

    cells = []
    vertex_sets = [set(poly) for _, poly in rounded]
    for n, (idx, poly) in enumerate(rounded):
        cid = f"c{n + 1:02d}"
        neighbors = []
        for m, (_, _) in enumerate(rounded):
            if m == n:
                continue
            if len(vertex_sets[n] & vertex_sets[m]) >= 2:
                neighbors.append(f"c{m + 1:02d}")
        cx, cy = centroid(poly)
        type_id, type_label, type_tags, _ = pool[rng.randrange(len(pool))]
        cells.append(
            {
                "id": cid,
                "label": type_label,
                "terrain_type": type_id,
                "tags": list(type_tags),
                "polygon": [[x, y] for x, y in poly],
                "center": [round(cx, 1), round(cy, 1)],
                "neighbors": neighbors,
            }
        )

    data = {
        "id": "voronoi_map",
        "name": f"不规则图（{len(cells)} 格）",
        # 纯展示：底图路径 + 铺放范围。引擎不读它。
        "terrain": {"image": "images/terrain.svg", "bounds": [0, 0, WIDTH, HEIGHT]},
        "cells": cells,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"写入 {OUT}  共 {len(cells)} 格")
    for cell in cells:
        print(f"  {cell['id']} {cell['label']:<4} {cell['terrain_type']:<6} tags={cell['tags']} 邻居={cell['neighbors']}")


if __name__ == "__main__":
    main()
