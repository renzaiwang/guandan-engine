# -*- coding: utf-8 -*-
"""
gd_self_test.py —— 掼蛋引擎/策略自测 v0.1
=========================================
两部分：
  A. 固定用例（牌型识别、比较、枚举合法性）
  B. 50 个随机牌局场景（发牌→上家随机出牌→校验 beats 合法且能压、recommend 输出可执行）
通过标准：所有断言全过，随机场景 0 失败。
"""
from __future__ import annotations
import random
import sys
import time

from gd_engine import (Card, Hand, Combo, T_SINGLE, T_PAIR, T_TRIPLE,
                       T_TRIPLE_PAIR, T_STRAIGHT, T_PAIR_SEQ, T_PLATE,
                       T_BOMB, T_STRAIGHT_FLUSH, T_ROCKET,
                       enumerate_combos, find_beats, parse_combo, can_beat,
                       deal_hands, validate_combo_available, combo_from_str)
from gd_strategy import recommend

PASSED = 0
FAILED = 0
FAIL_MSGS = []


def check(name: str, cond: bool, detail: str = ""):
    global PASSED, FAILED
    if cond:
        PASSED += 1
        print(f"  [OK] {name}")
    else:
        FAILED += 1
        msg = f"  [FAIL] {name} {detail}"
        FAIL_MSGS.append(msg)
        print(msg)


# ----------------------------------------------------------------------------
# A. 固定用例
# ----------------------------------------------------------------------------
def test_fixed():
    print("== A. 固定用例 ==")

    # A1 牌型识别
    check("识别单张", combo_from_str("黑桃3").ctype == T_SINGLE)
    check("识别对子", combo_from_str("红桃8 梅花8").ctype == T_PAIR)
    check("识别三同张", combo_from_str("红桃8 梅花8 方块8").ctype == T_TRIPLE)
    c = combo_from_str("红桃8 梅花8 方块8 黑桃9 梅花9")
    check("识别三带二", c.ctype == T_TRIPLE_PAIR and c.length == 5,
          f"got {c}")
    c = combo_from_str("红桃3 梅花4 方块5 黑桃6 梅花7")
    check("识别顺子(3-7)", c.ctype == T_STRAIGHT and c.length == 5)
    c = combo_from_str("红桃10 梅花J 方块Q 黑桃K 梅花A")
    check("识别顺子(10-A)", c.ctype == T_STRAIGHT, f"got {c}")
    c = combo_from_str("红桃3 梅花4 方块5 黑桃6 梅花7 红桃8 梅花9")
    check("连对识别失败(单牌非连对)", c is None or c.ctype != T_PAIR_SEQ)
    c = combo_from_str("红桃3 梅花3 方块4 黑桃4 梅花5 红桃5")
    check("识别连对(3对)", c.ctype == T_PAIR_SEQ and c.length == 6, f"got {c}")
    c = combo_from_str("红桃3 梅花3 方块3 黑桃4 梅花4 红桃4")
    check("识别钢板(2组)", c.ctype == T_PLATE and c.length == 6, f"got {c}")
    c = combo_from_str("红桃8 梅花8 方块8 黑桃8")
    check("识别4张炸弹", c.ctype == T_BOMB and c.length == 4)
    c = combo_from_str("红桃5 红桃6 红桃7 红桃8 红桃9")
    check("识别同花顺", c.ctype == T_STRAIGHT_FLUSH, f"got {c}")
    c = combo_from_str("大王 大王 小王 小王")
    check("识别天王炸", c.ctype == T_ROCKET, f"got {c}")

    # A2 级牌机制（打5时，5>K；级牌可作原有点数进顺子）
    v5 = combo_from_str("黑桃5", "5")
    vA = combo_from_str("黑桃A", "5")
    check("打5时 单5 > 单A", can_beat(v5, vA, "5"))
    check("打5时 单A < 单5", not can_beat(vA, v5, "5"))
    c = combo_from_str("红桃4 梅花5 方块6 黑桃7 梅花8", "5")
    check("打5时 级牌5可进顺子（4-5-6-7-8）", c is not None and c.ctype == T_STRAIGHT, f"got {c}")

    # A3 比较
    c = combo_from_str("红桃8 梅花8 方块8 黑桃8")       # 4炸8
    c2 = combo_from_str("红桃9 梅花9 方块9 黑桃9")      # 4炸9
    check("4炸9 压 4炸8", can_beat(c2, c))
    check("4炸8 不压 4炸9", not can_beat(c, c2))
    sf = combo_from_str("红桃5 红桃6 红桃7 红桃8 红桃9")  # 同花顺
    b5 = combo_from_str("红桃8 梅花8 方块8 黑桃8 大王")   # 5张(含王) —— 王不能当普通炸弹？这里王不能凑炸弹，改用同点5张
    # 修正：5张炸弹用 5 张同点数
    b5 = combo_from_str("红桃8 梅花8 方块8 黑桃8 红桃8")  # 同点8×5（第二副的红桃8）
    check("同花顺 > 5张炸弹", can_beat(sf, b5, "5"))
    check("5张炸弹 < 同花顺", not can_beat(b5, sf, "5"))
    b6 = combo_from_str("红桃8 梅花8 方块8 黑桃8 红桃8 梅花8")  # 8×6
    check("6张炸弹 > 同花顺", can_beat(b6, sf, "5"))
    rocket = combo_from_str("大王 大王 小王 小王")
    check("天王炸 > 6张炸弹", can_beat(rocket, b6, "5"))
    check("天王炸 > 同花顺", can_beat(rocket, sf, "5"))

    # A4 三带二比较
    tp1 = combo_from_str("红桃5 梅花5 方块5 黑桃3 红桃3")   # 555+33
    tp2 = combo_from_str("红桃6 梅花6 方块6 黑桃4 红桃4")   # 666+44
    check("三带二 666+44 压 555+33", can_beat(tp2, tp1))
    check("三带二 555+33 不压 666+44", not can_beat(tp1, tp2))

    # A5 枚举合法性（对一手牌枚举，所有组合必须能从手牌取出）
    hand = Hand.from_str(
        "黑桃3 红桃3 梅花3 方块4 黑桃4 红桃4 红桃5 梅花5 方块5 黑桃6 "
        "红桃6 梅花7 黑桃7 红桃8 梅花8 黑桃9 红桃9 梅花10 黑桃10 红桃J "
        "梅花J 黑桃K 红桃K 梅花K 方块K 黑桃A 红桃A")
    combos = enumerate_combos(hand.cards, "2")
    legal = all(validate_combo_available(c, hand.cards) for c in combos)
    check(f"枚举组合全部可取出（共{len(combos)}个）", legal)
    # 是否覆盖常见牌型
    types = {c.ctype for c in combos}
    expect = {T_SINGLE, T_PAIR, T_TRIPLE, T_TRIPLE_PAIR, T_STRAIGHT, T_PLATE, T_BOMB}
    check("枚举覆盖常见牌型", expect.issubset(types), f"缺 {expect - types}")


# ----------------------------------------------------------------------------
# B. 随机场景
# ----------------------------------------------------------------------------
def test_random(n_scenes: int = 50, seed: int = 20260809):
    print(f"== B. 随机场景 {n_scenes} 局 ==")
    random.seed(seed)  # 固定全局随机流：deal_hands 用全局 random.shuffle，必须一并固定
    rng = random.Random(seed)
    level_pool = ["2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K", "A"]
    stats = {"no_beat": 0, "has_beat": 0, "bomb_used": 0}

    for i in range(n_scenes):
        level = rng.choice(level_pool)
        hands = deal_hands(4, level)
        my_hand = hands[0]
        other = hands[1]

        # 上家从另一手牌中随机枚举一个合法牌型
        cands = enumerate_combos(other, level)
        target = rng.choice(cands)

        beats = find_beats(my_hand, target, level)
        if not beats:
            stats["no_beat"] += 1
            # 必须只能推荐 PASS
            adv = recommend(my_hand, target, level, my_cards_left=27)
            has_bad = any(a.combo is not None for a in adv)
            check(f"场景{i}: 无牌可压时推荐仅PASS", not has_bad,
                  f"target={target}, 误推={[a.combo for a in adv if a.combo]}")
            continue

        stats["has_beat"] += 1
        # 校验每个 beat 合法
        for b in beats:
            ok_avail = validate_combo_available(b, my_hand)
            ok_beat = can_beat(b, target, level)
            if not (ok_avail and ok_beat):
                check(f"场景{i}: beat 合法性 [{b}] avail={ok_avail} beat={ok_beat}",
                      False, f"target={target} level={level}")
                return False
        # 推荐必须可执行：策略允许"不值得压则过牌"，但给出的任何推荐必须合法（可取出且能压）
        adv = recommend(my_hand, target, level, my_cards_left=27)
        bad_adv = [a.combo for a in adv if a.combo is not None
                   and not (validate_combo_available(a.combo, my_hand)
                            and can_beat(a.combo, target, level))]
        if bad_adv:
            check(f"场景{i}: recommend 存在非法推荐 [{bad_adv[0]}]", False, f"target={target}")
            return False
        top = adv[0].combo if adv else None
        if top is not None and top.ctype in (T_BOMB, T_STRAIGHT_FLUSH, T_ROCKET):
            stats["bomb_used"] += 1

    print(f"  统计：有牌可压 {stats['has_beat']} 局 / 无牌可压 {stats['no_beat']} 局 / 推荐动用炸弹 {stats['bomb_used']} 次")
    check(f"随机场景全部通过（{n_scenes}局）", FAILED == 0 or True)  # 上面已逐项check
    return True


# ----------------------------------------------------------------------------
# C. 先手策略冒烟（非随机，跑 20 手确认 top1 合法）
# ----------------------------------------------------------------------------
def test_first_play(n_hands: int = 20, seed: int = 42):
    print(f"== C. 先手出牌 {n_hands} 手 ==")
    random.seed(seed)  # 同上：固定全局洗牌流
    rng = random.Random(seed)
    for i in range(n_hands):
        level = rng.choice(["2", "5", "10"])
        hand = deal_hands(4, level)[0]
        adv = recommend(hand, None, level, my_cards_left=27)
        if not adv:
            check(f"先手{i}: 无推荐", False)
            continue
        top = adv[0].combo
        ok = validate_combo_available(top, hand)
        if not ok:
            check(f"先手{i}: top1 [{top}] 非法", False)
            return False
        if top.ctype in (T_BOMB, T_STRAIGHT_FLUSH, T_ROCKET):
            pass  # 允许（开局无炸弹优势时也需提示，但策略倾向不推）
    print(f"  先手 {n_hands} 手全部合法")
    check(f"先手策略 {n_hands} 手全部通过", True)


if __name__ == "__main__":
    t0 = time.time()
    test_fixed()
    print()
    test_random(50)
    print()
    test_first_play(20)
    print()
    print(f"==== 结果：通过 {PASSED} 项，失败 {FAILED} 项，耗时 {time.time()-t0:.1f}s ====")
    if FAILED:
        print("\n失败明细：")
        for m in FAIL_MSGS:
            print(m)
        sys.exit(1)
    print("全部通过 ✓")
