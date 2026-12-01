"""沿校园道路生成跑步路线(基于 OpenStreetMap 导出的路网,仅标准库)。"""
import bisect
import json
import math
import os
import random
import sys

from utils.auxiliary_util import haversine_distance, TRACK_POINT_DECIMAL_PLACES

_GRAPH_CACHE = {}
_REPEAT_PENALTY = 4.0


def _default_graph_path():
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        root = sys._MEIPASS
    else:
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(root, "assets", "campus_roads.json")


def load_campus_graph(path=None):
    """加载路网,返回 {'nodes': [(lat, lon)], 'adj': [[(nbr, len_m)]]};失败返回 None。"""
    path = os.path.abspath(path or _default_graph_path())
    if path in _GRAPH_CACHE:
        return _GRAPH_CACHE[path]
    graph = None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        nodes = [(float(p[0]), float(p[1])) for p in data["nodes"]]
        adj = [[] for _ in nodes]
        seen = set()
        for a, b in data["edges"]:
            a, b = int(a), int(b)
            if a == b or (min(a, b), max(a, b)) in seen:
                continue
            seen.add((min(a, b), max(a, b)))
            d = haversine_distance(nodes[a][0], nodes[a][1], nodes[b][0], nodes[b][1])
            adj[a].append((b, d))
            adj[b].append((a, d))
        if nodes and seen:
            graph = {"nodes": nodes, "adj": adj}
    except Exception:
        graph = None
    if graph is not None:
        _GRAPH_CACHE[path] = graph
    return graph


def _nearest_node(graph, lat, lon):
    best, best_d = 0, float("inf")
    for i, (la, lo) in enumerate(graph["nodes"]):
        d = haversine_distance(lat, lon, la, lo)
        if d < best_d:
            best, best_d = i, d
    return best


def generate_road_route(start_lat, start_lon, target_distance_m, rng=None, graph=None, start_edge=None):
    """返回沿路网随机游走、总长等于 target_distance_m 的折线 [(lat, lon), ...];无路网返回 None。

    start_edge=(a, b) 时起点位于该边上,首步随机走向 a 或 b,且不会立刻掉头穿过起点边。
    """
    if graph is None:
        graph = load_campus_graph()
    if graph is None:
        return None
    rng = rng or random
    nodes, adj = graph["nodes"], graph["adj"]

    poly = [(start_lat, start_lon)]
    total = 0.0
    prev = None
    if start_edge is not None:
        a0, b0 = start_edge
        cur, prev = (a0, b0) if rng.random() < 0.5 else (b0, a0)
    else:
        cur = _nearest_node(graph, start_lat, start_lon)
    first = nodes[cur]
    seg = haversine_distance(start_lat, start_lon, first[0], first[1])
    if seg > 0:
        if seg >= target_distance_m:
            f = target_distance_m / seg
            poly.append((start_lat + f * (first[0] - start_lat), start_lon + f * (first[1] - start_lon)))
            return poly
        poly.append(first)
        total = seg

    uses = {}
    while total < target_distance_m:
        options = adj[cur]
        if not options:
            break
        cands = [(n, d) for n, d in options if n != prev] or list(options)
        weights = [1.0 / (1.0 + _REPEAT_PENALTY * uses.get((min(cur, n), max(cur, n)), 0)) for n, _ in cands]
        nxt, d = rng.choices(cands, weights=weights, k=1)[0]
        key = (min(cur, nxt), max(cur, nxt))
        uses[key] = uses.get(key, 0) + 1
        a, b = nodes[cur], nodes[nxt]
        if total + d >= target_distance_m:
            f = (target_distance_m - total) / d
            poly.append((a[0] + f * (b[0] - a[0]), a[1] + f * (b[1] - a[1])))
            total = target_distance_m
            break
        poly.append(b)
        total += d
        prev, cur = cur, nxt
    return poly


def polyline_cumdist(polyline):
    cum = [0.0]
    for p, q in zip(polyline, polyline[1:]):
        cum.append(cum[-1] + haversine_distance(p[0], p[1], q[0], q[1]))
    return cum


def point_at_distance(polyline, cumdist, d):
    """沿折线 d 米处的 (lat, lon),段内线性插值,越界则取端点。"""
    if d <= 0 or len(polyline) == 1:
        return polyline[0]
    if d >= cumdist[-1]:
        return polyline[-1]
    i = bisect.bisect_right(cumdist, d) - 1
    seg = cumdist[i + 1] - cumdist[i]
    f = (d - cumdist[i]) / seg if seg > 0 else 0.0
    a, b = polyline[i], polyline[i + 1]
    return (a[0] + f * (b[0] - a[0]), a[1] + f * (b[1] - a[1]))


def _edge_table(graph):
    tab = graph.get("_edges")
    if tab is None:
        edges, cum, acc = [], [], 0.0
        for a, nb in enumerate(graph["adj"]):
            for b, d in nb:
                if a < b:
                    edges.append((a, b, d))
                    acc += d
                    cum.append(acc)
        tab = graph["_edges"] = (edges, cum)
    return tab


def random_start(graph, rng=None):
    """按边长加权随机选边,再在边上均匀取点,返回 (lat, lon, a, b)。"""
    rng = rng or random
    edges, cum = _edge_table(graph)
    k = min(bisect.bisect_right(cum, rng.random() * cum[-1]), len(edges) - 1)
    a, b, _ = edges[k]
    t = rng.random()
    (la, lo), (lb, ob) = graph["nodes"][a], graph["nodes"][b]
    return (la + t * (lb - la), lo + t * (ob - lo), a, b)


def _round_pt(p, places=TRACK_POINT_DECIMAL_PLACES):
    return (float(f"{p[0]:.{places}f}"), float(f"{p[1]:.{places}f}"))


def _hav(p, q):
    return haversine_distance(p[0], p[1], q[0], q[1])


def sample_by_chord(polyline, n_steps, total_distance, step_weights=None, bias_m=0.3):
    """沿折线取 n_steps+1 个(已四舍五入)点,使相邻点的直线(haversine)距离之和为 total_distance(+bias_m)。

    每步按剩余距离自校正,步长与 step_weights(默认等权,通常为各步时间)成比例。
    返回 (points, complete);折线走完仍不足时 complete=False,points 只含已取到的点。
    """
    weights = list(step_weights) if step_weights is not None else [1.0] * n_steps
    target = total_distance + bias_m
    cur = _round_pt(polyline[0])
    pts = [cur]
    counted = 0.0
    remaining_w = float(sum(weights))
    i, pos = 0, polyline[0]
    for w in weights:
        step = max(0.0, (target - counted) * w / remaining_w) if remaining_w > 0 else 0.0
        remaining_w -= w
        found = None
        if step > 0:
            a = pos
            for j in range(i + 1, len(polyline)):
                b = polyline[j]
                if _hav(cur, b) >= step:
                    lo, hi = 0.0, 1.0
                    for _ in range(40):
                        mid = (lo + hi) / 2
                        q = (a[0] + mid * (b[0] - a[0]), a[1] + mid * (b[1] - a[1]))
                        if _hav(cur, q) < step:
                            lo = mid
                        else:
                            hi = mid
                    found = (j - 1, (a[0] + hi * (b[0] - a[0]), a[1] + hi * (b[1] - a[1])))
                    break
                a = b
            if found is None:
                return pts, False
            i, pos = found
        nxt = _round_pt(pos)
        counted += _hav(cur, nxt)
        pts.append(nxt)
        cur = nxt
    return pts, True
