# -*- coding: utf-8 -*-
"""
gd_strategy.py —— 掼蛋出牌策略 v0.1（启发式规则）
=================================================
基于 gd_engine 的推荐引擎。规则口径：
  - 跟牌（有上家牌型）：最小代价压牌；不轻易拆对子/三张/炸弹；队友最大时倾向过牌
  - 先手（无上家牌型）：优先多张牌型快速瘦身，保留炸弹
  - 级牌单张保护；剩牌少时冲刺
  - 附带记牌分析：剩余张数 / 潜在炸弹 / 关键大牌

用法：
    from gd_strategy import recommend, analyze_played
    advices = recommend(hand_cards, target_combo, level_rank='5')
"""
from __future__ import annotations
from collections import Counter
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from gd_engine import (Combo, T_SINGLE, T_PAIR, T_TRIPLE, T_TRIPLE_PAIR,
                       T_STRAIGHT, T_PAIR_SEQ, T_PLATE, T_BOMB,
                       T_STRAIGHT_FLUSH, T_ROCKET, BIG_JOKER, SMALL_JOKER,
                       TYPE_CN, enumerate_combos, can_beat, rank_value, logical_group_hand,
                       parse_combo, _bomb_strength)

# 两副牌中每个点数总张数（王各2张）
TOTAL_BY_RANK = {r: 8 for r in
                 ["3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K", "A", "2"]}
TOTAL_BY_RANK[BIG_JOKER] = 2
TOTAL_BY_RANK[SMALL_JOKER] = 2


@dataclass
class Advice:
    """一条出牌建议。combo=None 表示过牌(PASS)。"""
    combo: Optional[Combo]
    score: float
    reason: str
    kind: str = "beat"  # beat=压牌 / play=先手出牌 / pass=过牌


def _break_penalty(combo: Combo, groups: Dict[str, int]) -> float:
    """结构破坏惩罚：出组合若拆散手牌已有结构（炸弹/三张/对子），扣分。"""
    pen = 0.0
    used = Counter(c.rank for c in combo.cards)
    for r, u in used.items():
        total = groups.get(r, 0)
        remain = total - u
        if remain > 0:
            if total >= 4:
                pen += 8.0    # 拆炸弹
            elif total == 3:
                pen += 5.0    # 拆三张
            elif total == 2:
                pen += 3.0    # 拆对子
            else:
                pen += 1.0
    return pen


def _group_penalty(combo: Combo, hand_groups, level_rank: str = "2") -> Tuple[float, float]:
    """按牌型分组判断「整组出 / 拆组」。

    关键：用 Card 对象 id 比对，而非 (rank,suit) 多重集——双副牌存在同
    (rank,suit) 重复牌（如两手 ♠4），Counter 比较会把「另一组里的同点牌」误判
    为本组被拆，导致整组顺子被错罚。id 比对精确到具体哪张物理牌被用掉，
    只在 hand_groups 与 combo.cards 共享同一批 Card 实例时成立
    （本工程统一由 gd_chain.dets_with_groups 保证，logical_group_hand 与
    enumerate_combos 都接收同一个 hand_cards 列表）。

    对每个分组：本组所有牌要么全被 combo 用掉、要么完全没用到 => 不拆组；
    本组 >1 张且被用到一部分（拆散成型顺子/同花顺/对子）=> 重罚。

    同型整组（2026-08-22 新增）：enumerate_combos 组顺子时按「每点数第一张」
    取牌（如 ♦J），而 logical_group_hand 可能把 ♦J 锁进炸弹、♠J 放进顺子，
    导致"组合与某组同牌型同点数、但具体花色不同"被误判拆组。故做结构匹配：
    combo 与某组 ctype/length/main_value 全等（如都是顺子7-J）**且 combo 用牌
    与该组重叠 ≥ len-1**（允许 1 张同点替身）→ 视为整组出，不逐组拆罚；
    单张不适用（单张组走下方 id 逻辑，轻微加分）。
    重叠要求防止"三带二(4+3) 恰好与组4 三带二(4+J) 同型同值、实际却拆了别的组"
    这类误判——只有牌确实主要来自该组才免罚。

    返回 (整组加分, 拆组惩罚)。
    """
    if not hand_groups:
        return 0.0, 0.0
    # 同型整组：combo 与某组「牌型一致且结构等价」且牌大部分来自该组 → 整组出
    if combo.ctype != T_SINGLE:
        for grp in hand_groups:
            if len(grp) < 2:
                continue
            gcombo = parse_combo(grp, level_rank)
            if gcombo is None or gcombo.ctype != combo.ctype:
                continue
            if gcombo.length != combo.length or gcombo.main_value != combo.main_value:
                continue
            combo_ids_grp = set(id(c) for c in combo.cards)
            use = sum(1 for c in grp if id(c) in combo_ids_grp)
            if use >= len(grp) - 1:
                return 5.0, 0.0
    combo_ids = set(id(c) for c in combo.cards)
    bonus, pen = 0.0, 0.0
    for grp in hand_groups:
        gcombo = parse_combo(grp, level_rank)
        g_bomb = (gcombo is not None
                  and gcombo.ctype in (T_BOMB, T_STRAIGHT_FLUSH, T_ROCKET))
        use = sum(1 for c in grp if id(c) in combo_ids)
        if use == 0:
            continue                     # 本组完全没动
        if g_bomb:
            # 压制型组（炸弹/同花顺）是一个整体：combo 用到它的任何牌，
            # 除非 combo 就是同型同值炸弹（整组出炸弹），否则必属拆组
            # （2026-08-22：逢人配身份可被组合改变，如组内♥6当5组炸弹，
            #   combo 却把它当 K 凑三带二 → 炸弹被拆，必须罚）
            same_bomb = (combo.ctype == gcombo.ctype
                         and combo.main_value == gcombo.main_value)
            if not same_bomb:
                pen += 25.0
                continue
        if use == len(grp):
            bonus += 5.0                 # 整组出
        elif len(grp) > 1:
            pen += 25.0                  # 拆组（拆散成型顺子/同花顺/对子，重罚）
        elif len(grp) == 1:
            bonus += 1.0                 # 孤立单张组整出（轻微加分，级牌另由 lv_pen 压）
    return bonus, pen


def _is_bomb(combo: Combo) -> bool:
    return combo.ctype in (T_BOMB, T_STRAIGHT_FLUSH, T_ROCKET)


def _triple_rank(combo):
    """三带二/三张里出现 3 次的点数（三带二取三张；钢板/连对等返回 None）。"""
    if combo is None:
        return None
    if combo.ctype == T_TRIPLE:
        return combo.cards[0].rank if combo.cards else None
    if combo.ctype == T_TRIPLE_PAIR:
        from collections import Counter as _C
        cnt = _C(c.rank for c in combo.cards if c.rank not in ("大王", "小王"))
        for r, n in cnt.items():
            if n >= 3:
                return r
    return None


def _bomb_pen_scaled(base_pen: float, combo: Combo) -> float:
    """炸弹惩罚按强度分级（2026-08-23，对齐掼蛋口诀『小炸趁早用，大炸沉住气』）：
      - 六炸及以上 / 天王炸 / 高点数五炸（强度≥60）：重罚（×1.5），只留关键压制
      - 普通四炸 / 低点五炸（强度≤45）：轻罚（×0.7），前期可用来清碎牌抢牌权
    注：强度来自 _bomb_strength：四炸40、五炸50、六炸60…；同花顺55、天王100。
    """
    if not _is_bomb(combo):
        return base_pen
    st = _bomb_strength(combo)
    if st >= 60.0:
        return base_pen * 1.5
    if st <= 45.0:
        return base_pen * 0.7
    return base_pen


def _seq_risk_pen(combo: Combo, opp_potential_bombs) -> float:
    """断张风险（2026-08-23，对齐口诀『记断张：你没有的点，对手大概率有炸』）：
    我方顺子/连对/钢板/同花顺窗口内若含对手潜在炸弹的点（对手手里同点≥4），
    出这类牌很可能正好撞上对手的炸 → 每个命中点扣分提示风险。
    """
    if not opp_potential_bombs:
        return 0.0
    if combo.ctype not in (T_STRAIGHT, T_PAIR_SEQ, T_PLATE, T_STRAIGHT_FLUSH):
        return 0.0
    ranks = set(c.rank for c in combo.cards)
    hit = ranks & set(opp_potential_bombs)
    return -8.0 * len(hit)


def _best_single_per_rank(hand_cards: List, hand_groups, level_rank: str) -> List[Combo]:
    """先手单张候选：每个点数只出一个代表，但优先选『孤张（不在多牌组里）』的那张牌。

    关键修复（实测校准 2026-08-22）：enumerate_combos 按点数只取首张作为单张代表，
    若首张正好被 logical_group_hand 锁进顺子/同花顺/对子，该单张就被误判『拆组』重罚，
    而真正可自由出的同点孤张（双副牌里另一张）反而没进候选池 → 最小自由单张漏判。
    这里改为：同点数多张时，挑所属组最小的（组大小=1 的孤张优先），保证先手能正确出最小自由单张。
    """
    grp_size = {}
    for grp in hand_groups:
        sz = len(grp)
        for c in grp:
            grp_size[id(c)] = sz
    by_rank = {}
    for c in hand_cards:
        if c.rank == level_rank and c.suit == '♥':
            continue  # 逢人配(红桃级牌)单张由 enumerate_combos 单独处理
        by_rank.setdefault(c.rank, []).append(c)
    out = []
    for r, cards in by_rank.items():
        best = min(cards, key=lambda c: grp_size.get(id(c), 1))
        out.append(Combo(T_SINGLE, [best], rank_value(r, level_rank), 1,
                         desc=TYPE_CN[T_SINGLE]))
    return out


def recommend(hand_cards: List,
              target: Optional[Combo] = None,
              level_rank: str = "2",
              mode: str = "slim",
              my_cards_left: Optional[int] = None,
              last_winner_is_partner: bool = False,
              hand_groups=None,
              top_n: int = 5,
              opp_min_left: Optional[int] = None,
              opp_potential_bombs: Optional[set] = None,
              partner_left: Optional[int] = None,
              next_left: Optional[int] = None) -> List[Advice]:
    """
    返回出牌建议（按推荐度排序）。

    参数：
      hand_cards           我的手牌
      target               上家牌型（None = 先手出牌）
      level_rank           当前级牌（如 "5"）
      mode                 'slim' 快速瘦身 / 'conservative' 保守控场
      my_cards_left        我当前剩余手牌数（用于冲刺判断）
      last_winner_is_partner 上轮最大牌是否队友出的（用于 pass 判断）
      hand_groups          屏幕列分组（list of list of Card，每列一组）：
                           整组出加分、拆组重罚，避免拆散成型顺子/同花顺
      top_n                返回条数
      opp_min_left         最接近走完的对手剩余张数（2026-08-23 全局状态感知）。
                           越小对手越接近胜利 → 跟牌压牌意愿增强、炸弹惩罚放宽
                           （口诀『炸五不炸四』：对手剩 5/7 张要果断压/炸）
      opp_potential_bombs  对手手里潜在炸弹的点数集合（断张记牌：同点≥4）。
                           我方顺子/连对/钢板窗口命中则降分提示风险
      partner_left         队友（对家）剩余张数（2026-08-24 队友配合）：
                           ≤4 张 = 队友冲刺 → 领出优先小牌送队友顺走（口诀『队友要啥给啥』）
      next_left            下家剩余张数（2026-08-24 吊住下家）：
                           ≤5 张 = 下家冲刺 → 领出避免小牌，防止喂牌给下家
    """
    groups = Counter(c.rank for c in hand_cards)
    my_left = my_cards_left if my_cards_left is not None else len(hand_cards)
    all_combos = enumerate_combos(hand_cards, level_rank)
    # 残局压力系数：对手越接近走完，我越要果断（压牌意愿 ↑、炸弹宽松 ↑）
    endgame = 1.0
    if opp_min_left is not None:
        if opp_min_left <= 4:
            endgame = 1.5
        elif opp_min_left <= 7:
            endgame = 1.25
    # 分组：优先"一键理"逻辑分组；未提供时自动按相同算法分组
    if hand_groups:
        hand_groups = [list(g) for g in hand_groups if g]
    else:
        hand_groups = logical_group_hand(hand_cards, level_rank)

    # ---------- 场景一：先手出牌 ----------
    if target is None:
        # 非单张组合照常；单张候选改为『每点数选孤张代表』，避免锁牌误判（见 _best_single_per_rank）
        non_single = [c for c in all_combos if c.ctype != T_SINGLE]
        single_cands = _best_single_per_rank(hand_cards, hand_groups, level_rank)
        # 逢人配(红桃级牌)单张仍保留，由 all_combos 提供（只取真正的红桃级牌，避免与其它同点单张重复）
        wild_single = [c for c in all_combos
                       if c.ctype == T_SINGLE and c.cards[0].rank == level_rank
                       and c.cards[0].suit == '♥']
        scored: List[Advice] = []
        for c in non_single + single_cands + wild_single:
            break_pen = _break_penalty(c, groups)
            grp_bonus, grp_pen = _group_penalty(c, hand_groups, level_rank)
            bomb_pen = _bomb_pen_scaled(20.0, c) if _is_bomb(c) else 0.0
            # 断张风险（对手潜在炸弹窗口内的顺子/连对/钢板降分）
            risk_pen = _seq_risk_pen(c, opp_potential_bombs)
            # 级牌单张保护（先手也不轻易先出级牌单张）
            lv_pen = 0.0
            if c.ctype == T_SINGLE and c.cards[0].rank == level_rank:
                lv_pen = 15.0
            # 快速瘦身：张数越多越好；同类里点数越小越好
            n = len(c.cards)
            # 实测校准 2026-08-22 指令#2：出牌建议优先对齐屏幕「一键理」分组，
            # 让建议=整组出（直接点列即可出牌），而非拆组现挑牌。
            # 核心：整组出强加分、拆组重罚，权重压倒主点数瘦身项。
            big_cnt = sum(1 for cc in c.cards
                          if cc.rank in (level_rank, "A", "K", BIG_JOKER, SMALL_JOKER))
            big_pen = big_cnt * 12.0
            # 压制型牌（炸弹/同花顺）不享受"整组出"加分——留着才是价值
            grp_bonus_eff = 0.0 if _is_bomb(c) else grp_bonus
            if mode == "slim":
                if c.ctype == T_SINGLE:
                    # 整组单张(孤立单张组)可出；拆组单张重罚，沉底
                    mv = c.main_value
                    # 基础：小单优先瘦身（斜率 -5）
                    score_base = -mv * 5.0
                    # 队友冲刺送牌（2026-08-24）：队友剩≤4张 → 单张整体优先出小牌让队友顺走
                    if partner_left is not None and partner_left <= 4:
                        score_base += 30.0 - mv * 1.0
                    # 下家冲刺防喂（吊住下家）：下家剩≤5张 → 小牌扣分、大牌相对优先
                    #（斜率从 -5 变 +1：单3=3 > 单9=-9 → 出大牌防下家顺走）
                    if next_left is not None and next_left <= 5:
                        score_base += mv * 6.0
                    score = (score_base - break_pen * 0.5 - lv_pen
                             + grp_bonus_eff * 10.0 - grp_pen * 8.0)
                else:
                    # 整组出优先；其次甩牌越多越好、主点数越小越好；大牌/炸弹保留
                    shed_bonus = n * 3.0
                    # 残局压力：对手快走完时快速瘦身意愿增强
                    shed_bonus *= endgame
                    # 队友冲刺送牌 / 下家冲刺防喂（对组合同样生效，幅度小些）
                    if partner_left is not None and partner_left <= 4:
                        shed_bonus -= c.main_value * 1.5
                    if next_left is not None and next_left <= 5:
                        shed_bonus += c.main_value * 2.0
                    score = (shed_bonus - c.main_value * 1.0 - big_pen
                             - bomb_pen * 2.0 - break_pen * 2.0 - lv_pen
                             + grp_bonus_eff * 10.0 - grp_pen * 8.0 + risk_pen)
            else:  # conservative：控场，同样优先整组出
                score = (-c.main_value - break_pen * 1.0 - bomb_pen - lv_pen
                         - big_pen * 0.3
                         + (2.0 if c.ctype in (T_SINGLE, T_PAIR) else 0.0)
                         + grp_bonus_eff * 10.0 - grp_pen * 8.0 + risk_pen)
            reason = _reason_play(c, n, break_pen, bomb_pen, mode, grp_pen, grp_bonus)
            scored.append(Advice(combo=c, score=score, reason=reason, kind="play"))
        scored.sort(key=lambda a: a.score, reverse=True)
        return scored[:top_n]

    # ---------- 场景二：跟牌（压上家） ----------
    # 单张候选与先手一致：每点数选『孤张代表』（_best_single_per_rank），避免
    # enumerate_combos 取"每点数第一张"（如 ♥10 锁在同花顺组）导致孤张 ♠10
    # 没进候选、拿不到整组出加分 → 出现"K 压过 10"的排序错误（IMG_6758 实测）。
    non_single = [c for c in all_combos if c.ctype != T_SINGLE]
    single_cands = _best_single_per_rank(hand_cards, hand_groups, level_rank)
    wild_single = [c for c in all_combos
                   if c.ctype == T_SINGLE and c.cards[0].rank == level_rank
                   and c.cards[0].suit == '♥']
    beats = [c for c in non_single + single_cands + wild_single
             if can_beat(c, target, level_rank)]
    target_is_bomb = _is_bomb(target)
    # 2026-08-26 14:15 强化（14:00 实测反馈"建议不准"）：非残局「炸弹级压
    # 普通牌型」= 绝对浪费（大炮打蚊子）。规则（按珍贵程度/目标可压性分级）：
    #   ① 同花顺（最珍贵）压【任何】非炸弹目标 → 排除（13:33 局实测反复建议
    #      同花顺♦9-K 压单张小王/顺子8-Q/三带二88822/顺子9-K）；
    #   ② 对子/连对/顺子：普通牌可压 → 排除普通炸弹（26s 3333 压连对、151s 4555
    #      压对子 44、13:33 局同花顺压顺子 8-Q/9-K 皆此类）；
    #   ③ 单张目标 <A（rank<11，如 9/5/Q）：普通牌可压 → 排除炸弹级（13:58 局
    #      模拟实测反复建议炸弹 9888 压单张 9/5/Q，实测反馈"建议不准"）；
    #   ④ 大单张（≥A：A/小王/大王）保留普通炸弹（IMG_6761 炸弹Q 压单张A）；
    #   ⑤ 三张 AAA / 三带二顶格（三张≥K）：保留普通炸弹（01_09_16 炸弹J 压三张AAA、
    #      IMG_6757 炸弹Q 压三带二99977）；三带二非顶格（三张<K，如 33322/JJJ99）
    #      → 排除炸弹（15:33 局实测反复建议炸弹AAAA 压小/中三带二，浪费）。
    # 残局冲刺（对手≤4 张，endgame≥1.5）不排除（rush 抢头游）。
    if target is not None and not target_is_bomb and endgame < 1.5:
        if target.ctype == T_SINGLE:
            # 单张是否"大单张"：A/王/红桃级牌（逢人配）——普通牌难压，炸弹可保留；
            # 其他点数（含黑桃/梅花/方块级牌）都是普通单张，炸弹压=浪费。
            # 2026-08-26 14:25 修正：不能用 rank_value(rank,level) 判断——任意
            # 点数为级牌的牌都会被当成"级牌单张"（13:58 局单张 9 被当大单张，
            # 建议炸弹 9888 压黑桃9，实际普通 9 用 10 就能压）。
            _c0 = target.cards[0]
            _big_single = (_c0.rank in ("A", BIG_JOKER, SMALL_JOKER)
                           or (_c0.rank == level_rank and _c0.suit == "♥"))
            if _big_single:
                beats = [c for c in beats if c.ctype != T_STRAIGHT_FLUSH]
            else:
                beats = [c for c in beats if not _is_bomb(c)]
        elif target.ctype == T_TRIPLE_PAIR:
            # 三带二：按三张大小分级——三张 ≥9 保留炸弹（99977 用炸弹Q、
            # KKK55 用炸弹A，真值确认：大三带二普通牌难压）；
            # 三张 <9（如 33322）普通三带二可压，炸弹排除
            # （15:33 局实测 33322 被建议炸弹 AAAA，浪费）。
            _t3 = _triple_rank(target)
            if _t3 is not None and rank_value(_t3, level_rank) >= 6:
                beats = [c for c in beats if c.ctype != T_STRAIGHT_FLUSH]
            else:
                beats = [c for c in beats if not _is_bomb(c)]
        elif target.ctype in (T_PAIR, T_PAIR_SEQ, T_STRAIGHT):
            beats = [c for c in beats if not _is_bomb(c)]
        else:
            beats = [c for c in beats if c.ctype != T_STRAIGHT_FLUSH]

    scored: List[Advice] = []
    for c in beats:
        break_pen = _break_penalty(c, groups)
        grp_bonus, grp_pen = _group_penalty(c, hand_groups, level_rank)
        # 炸弹惩罚：用炸弹压普通牌 = 浪费；压炸弹 = 必要。
        # 按强度分级（小炸趁早、大炸沉住）+ 残局压力放宽（对手快走完时果断用）
        bomb_pen = 0.0
        if _is_bomb(c) and not target_is_bomb:
            bomb_pen = _bomb_pen_scaled(25.0, c)
            bomb_pen *= (1.0 / endgame)   # 残局压力越大惩罚越小（更愿意果断炸）
        # 断张风险（顺子/连对/钢板窗口命中对手潜在炸弹点降分）
        risk_pen = _seq_risk_pen(c, opp_potential_bombs)
        # 级牌单张保护：级牌单张是重要资源（逢人配万能/高位控牌），
        # 非必要不轻易打出（实测校准 2026-08-21：级牌=6 时跟牌不该先用级牌单张）
        lv_pen = 30.0 if (c.ctype == T_SINGLE and c.cards[0].rank == level_rank) else 0.0
        # 顶格对子保护（2026-08-26 15:40）：大王/小王/级牌对子是最强对子，
        # 压普通对子（10/Q 等）= 浪费关键压制（15:33 局实测反复建议"对子大王大王"）。
        # 对手冲刺（endgame≥1.5）时例外——果断出顶格对子抢牌权。
        joker_pair_pen = 0.0
        if (c.ctype == T_PAIR and target is not None and target.ctype == T_PAIR
                and c.cards[0].rank in (BIG_JOKER, SMALL_JOKER, level_rank)
                and target.cards[0].rank not in (BIG_JOKER, SMALL_JOKER, level_rank)
                and endgame < 1.5):
            joker_pair_pen = 25.0
        # 冲刺奖励：这手出去后手牌剩余 <=2 就果断走（残局压力下更强）
        rush = (20.0 * endgame) if (my_left - len(c.cards)) <= 2 else 0.0
        # 孤立单张优先（跟牌压单张）：若本手是单张且手牌中存在「只有1张、非级牌、
        # 且能压过目标的孤立单张组」，则用该孤立单张出（不拆任何结构），
        # 且忽略同点数在对子/顺子里的"拆组"罚（因为我们可以取孤立那张）。
        # 跟单默认策略：刚够压过 + 省牌（实测校准 2026-08-21）；级牌单张除外（lv_pen）。
        lone_bonus = 0.0
        if (target is not None and target.ctype == T_SINGLE and c.ctype == T_SINGLE
                and hand_groups and c.cards[0].rank != level_rank):
            r = c.cards[0].rank
            isolated = [grp for grp in hand_groups
                        if len(grp) == 1 and grp[0].rank == r]
            if isolated:
                lone_bonus = 22.0
                grp_pen = 0.0  # 取孤立那张，不拆对子/顺子里的同点数
        # 最小代价压牌：点数差距越小越好（刚够压过）+ 结构保护
        gap = c.main_value - target.main_value
        # 炸弹级牌型（炸弹/同花顺/天王炸）不以点数论高低，不参与"刚够压过"奖励；
        # 其强度由 bomb_pen（压普通牌=浪费）主导，确保优先用同牌型（顺子压顺子）而非炸弹。
        gap_term = 0.0 if _is_bomb(c) else -gap * 3.0
        # 残局压力：对手快走完时压牌意愿增强（gap 惩罚放宽，更愿意压）
        gap_term *= endgame
        # 2026-08-22 修复：压制型牌（炸弹/同花顺）不享受"整组出"加分——留着才是价值，
        # 否则 grp_bonus(+40) 会抵消 bomb_pen(25)，把"炸弹压对2"抬成正分排第一
        grp_bonus_eff = 0.0 if _is_bomb(c) else grp_bonus
        score = (gap_term - c.main_value * 0.5 - break_pen * 2.0
                 - bomb_pen - lv_pen - joker_pair_pen + rush + lone_bonus
                 + grp_bonus_eff * 8.0 - grp_pen * 6.0 + risk_pen)
        lv_tag = "（级牌单张，优先保留）" if lv_pen else ""
        lone_tag = "（孤立单张）" if lone_bonus else ""
        reason = _reason_beat(c, target, break_pen, bomb_pen, rush, grp_pen, grp_bonus,
                              lv_tag + lone_tag)
        scored.append(Advice(combo=c, score=score, reason=reason, kind="beat"))

    # 过牌选项
    pass_reason = "上轮最大是队友，不压"
    if last_winner_is_partner:
        pass_advice = Advice(combo=None, score=999.0, reason=pass_reason, kind="pass")
        scored.insert(0, pass_advice)
    else:
        # 无队友优势：过牌只是兜底选项（分数极低）
        scored.append(Advice(combo=None, score=-100.0, reason="过牌（保留牌力）", kind="pass"))

    scored.sort(key=lambda a: a.score, reverse=True)
    return scored[:top_n]


def _reason_play(c: Combo, n: int, break_pen: float, bomb_pen: float,
                 mode: str, grp_pen: float = 0.0, grp_bonus: float = 0.0) -> str:
    parts = []
    if bomb_pen:
        if c.ctype == T_STRAIGHT_FLUSH:
            parts.append("先手不出同花顺（炸弹级，留作关键压制）")
        else:
            parts.append("先手不出炸弹（留作关键压制）")
    if grp_pen > 0:
        parts.append(f"⚠拆组(损失{grp_pen:.0f})")
    if grp_bonus > 0:
        parts.append("整组出")
    tail = f"（{'，'.join(parts)}）" if parts else ""
    if c.ctype == T_SINGLE:
        return f"先手出单张 {c.cards[0].rank}，试探/瘦身{tail}"
    if c.ctype == T_PAIR:
        return f"先手出对子 {c.cards[0].rank}{c.cards[0].rank}{tail}"
    if c.ctype in (T_TRIPLE_PAIR, T_STRAIGHT, T_PAIR_SEQ, T_PLATE):
        return f"先手出{c.desc}，一次走 {n} 张快速瘦身{tail}"
    return f"先手出{c.desc}{tail}"


def _reason_beat(c: Combo, target: Combo, break_pen: float, bomb_pen: float,
                 rush: float, grp_pen: float = 0.0, grp_bonus: float = 0.0,
                 lv_tag: str = "") -> str:
    parts = []
    if bomb_pen:
        if c.ctype == T_STRAIGHT_FLUSH:
            parts.append("⚠ 要动用同花顺(炸弹级)！非必要勿用")
        else:
            parts.append("⚠ 要动用炸弹！非必要勿用")
    if grp_pen >= 5:
        parts.append(f"⚠拆组(损失{grp_pen:.0f})")
    if grp_bonus > 0:
        parts.append("整组出")
    if rush:
        parts.append("出完即走！")
    base = f"最小代价压过{c.desc}" if not bomb_pen else f"用{c.desc}压场"
    return base + lv_tag + ("，" + "，".join(parts) if parts else "")


# ----------------------------------------------------------------------------
# 记牌分析
# ----------------------------------------------------------------------------
def analyze_played(played: Dict[str, int], level_rank: str = "2",
                   my_hand: Optional[List] = None,
                   unknown_pool: Optional[Counter] = None) -> Dict:
    """
    输入已出牌统计 {rank: 已出张数}（不含自己的手牌也可，调用方负责统计全桌已出）。
    输出：
      remaining:  每点数剩余张数（基于全局 108 约束：剩 = 总 - 已出 - 我方手牌）
      remaining_in_opp: 每点数在对手手中的剩余（unknown_pool 统计，比 remaining 更精确——
                        已扣掉我方手牌与所有已出，只算三家对手手里的具体牌）
      bombs:      潜在炸弹点数列（对手手里剩余同点 >= 4 张）
      big_cards:  关键大牌剩余（大王/小王/级牌/A），仅统计对手手里还有的
    """
    remaining = {}
    for r, total in TOTAL_BY_RANK.items():
        played_n = played.get(r, 0)
        rem = max(0, total - played_n)
        # 如果给出自己的手牌，自己的牌还没出，应该从剩余中扣除
        if my_hand is not None:
            mine = sum(1 for c in my_hand if c.rank == r)
            rem = max(0, rem - mine)
        remaining[r] = rem

    # 对手手里具体剩余：直接枚举 unknown_pool（(rank,suit) 多重集）
    remaining_in_opp: Dict[str, int] = {}
    if unknown_pool is not None:
        for (r, _su), n in unknown_pool.items():
            remaining_in_opp[r] = remaining_in_opp.get(r, 0) + n

    bombs = [r for r in ["3", "4", "5", "6", "7", "8", "9", "10",
                         "J", "Q", "K", "A", "2"]
             if remaining_in_opp.get(r, 0) >= 4]
    big_cards = {r: remaining_in_opp.get(r, 0) for r in
                 [BIG_JOKER, SMALL_JOKER, level_rank, "A"]
                 if remaining_in_opp.get(r, 0) > 0}
    return {"remaining": remaining, "remaining_in_opp": remaining_in_opp,
            "bombs": bombs, "big_cards": big_cards}


def format_table_analysis(played: Dict[str, int], level_rank: str = "2",
                          my_hand: Optional[List] = None,
                          unknown_pool: Optional[Counter] = None) -> str:
    """生成给玩家看的记牌摘要文本。

    优先用 unknown_pool（状态机维护的对手持牌池）给出「对手手里还剩什么」，
    比单纯已出统计更精确——能直接说「对手手里还有 X 张级牌/炸弹」。
    """
    a = analyze_played(played, level_rank, my_hand, unknown_pool)
    lines = []
    bc = a["big_cards"]
    if bc:
        lines.append("对手手里大牌剩余：" + "  ".join(
            f"{r}×{n}" for r, n in sorted(bc.items(), key=lambda kv: -rank_value(kv[0], level_rank))))
    if a["bombs"]:
        lines.append("对手手里潜在炸弹（同点≥4张）：" + " ".join(a["bombs"]))
    else:
        lines.append("对手手里暂无明显炸弹（各点数剩<4张）")
    # 我方视角的总剩余（含对手+我方未出），作补充参考
    rem_mine = a["remaining"]
    scarce = [r for r in ["2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K", "A"]
              if rem_mine.get(r, 0) == 0]
    if scarce:
        lines.append("已绝张点数（全桌出完）：" + " ".join(scarce))
    return "\n".join(lines)


if __name__ == "__main__":
    # 冒烟演示：模拟一手牌 + 上家单张
    from gd_engine import Hand, combo_from_str
    hand = Hand.from_str(
        "黑桃3 红桃3 梅花5 方块5 黑桃8 红桃8 梅花9 黑桃9 红桃J 梅花J "
        "黑桃K 红桃K 黑桃A 梅花A 黑桃2 红桃2 黑桃5 红桃5 方块9 红桃6 "
        "梅花6 黑桃7 红桃10 梅花10 黑桃4 红桃4 小王 大王").cards
    target = combo_from_str("黑桃3")
    print("手牌 27 张，上家出单张 3")
    adv = recommend(hand, target, level_rank="2", my_cards_left=27)
    for a in adv:
        s = a.combo.to_short_str() if a.combo else "PASS"
        print(f"  [{a.kind:4}] {s:<18} 得分{a.score:7.1f}  {a.reason}")
    print()
    print("记牌示例：")
    print(format_table_analysis({"3": 4, "5": 6, "大王": 1}, level_rank="5",
                                my_hand=hand))
