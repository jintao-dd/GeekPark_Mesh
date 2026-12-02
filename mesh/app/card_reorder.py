"""编辑态卡片拖拽排序：纯函数，便于单测。"""
from __future__ import annotations


def apply_card_order(arr: list, idxs: list[int]) -> tuple[list, list[int], list[int]]:
    """按客户端提交的下标排列重建数组。

    - ``idxs`` 可以是 ``0..n-1`` 的完整排列；
    - 也可以只含页面可见卡下标（例如 skip 未渲染）。未见下标按原相对顺序接到末尾。

    返回 ``(new_arr, out_order, visible_paths)``：
    - ``out_order``：每个新位置来自哪个旧下标（含末尾补上的不可见项）
    - ``visible_paths``：提交的那些卡在新数组里的下标，与 ``idxs`` 顺序一致，
      对「可见卡接在前面」的策略来说就是 ``0..len(idxs)-1``。
    """
    n = len(arr)
    if not idxs:
        raise ValueError("order 为空")
    if len(idxs) != len(set(idxs)):
        raise ValueError("order 下标不可重复")
    if any(i < 0 or i >= n for i in idxs):
        raise ValueError(f"order 下标越界（0..{n - 1}）")

    if sorted(idxs) == list(range(n)):
        out_order = list(idxs)
    else:
        moved = set(idxs)
        rest = [i for i in range(n) if i not in moved]
        out_order = list(idxs) + rest

    new_arr = [arr[i] for i in out_order]
    # 提交顺序中的卡被放到新数组前缀，路径应收成连续 0..k-1
    visible_paths = list(range(len(idxs)))
    return new_arr, out_order, visible_paths
