"""卡片拖拽排序：下标映射。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.card_reorder import apply_card_order


def test_full_permutation():
    arr = ["a", "b", "c"]
    new_arr, out, vis = apply_card_order(arr, [2, 0, 1])
    assert new_arr == ["c", "a", "b"]
    assert out == [2, 0, 1]
    assert vis == [0, 1, 2]


def test_partial_visible_keeps_rest_tail():
    # 1 = skip，页面只拖 0/2/3
    arr = ["A", "SKIP", "B", "C"]
    new_arr, out, vis = apply_card_order(arr, [3, 0, 2])
    assert new_arr == ["C", "A", "B", "SKIP"]
    assert out == [3, 0, 2, 1]
    assert vis == [0, 1, 2]


def test_strength_sorted_first_lock_in():
    # 页面按强度展示，路径仍是原下标
    arr = ["a0", "a1", "a2", "a3"]
    new_arr, out, vis = apply_card_order(arr, [3, 1, 0, 2])
    assert new_arr == ["a3", "a1", "a0", "a2"]
    assert out == [3, 1, 0, 2]
    assert vis == [0, 1, 2, 3]


def test_rejects_dup_and_oob():
    try:
        apply_card_order(["a", "b"], [0, 0])
        assert False
    except ValueError:
        pass
    try:
        apply_card_order(["a", "b"], [0, 2])
        assert False
    except ValueError:
        pass
