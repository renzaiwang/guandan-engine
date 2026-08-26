# -*- coding: utf-8 -*-
"""
gd_engine.py —— 掼蛋牌型引擎 v0.2
=================================
纯逻辑模块，不依赖任何图像素材。实现两副牌（108 张）掼蛋的：
  - 牌定义与点数比较（含级牌机制：打几几最大）
  - 逢人配（红桃级牌万能牌）：红桃级牌可当任意一张牌使用（除王外）
  - 牌型判断：单张 / 对子 / 三同张 / 三带二 / 顺子 / 连对 / 钢板 / 炸弹 / 同花顺 / 天王炸
  - 牌型比较（beats）
  - 压牌枚举 find_beats、出牌枚举 find_plays

规则口径（默认，可在 RULES 里改）：
  - 大小：大王 > 小王 > 级牌 > A > K > ... > 3 > 2
  - 级牌/2 均可进顺子/连对/钢板/同花顺（腾讯大掼蛋口径，RULES 开关控制）
  - 顺子含 A-2-3-4-5 轮子（A 作低牌，最弱顺子）
  - 三带二的对子不能是王
  - 逢人配（红桃级牌）可替代任意非王牌参与牌型
  - 炸弹按张数分级：4张<5张<同花顺<6张<7张<...<天王炸(4王)
  - 同花顺属炸弹类，大于五张及以下炸弹，小于六张及以上炸弹
  （注：与腾讯大掼蛋的细节差异待明天实测素材核对，RULES["bomb_scale"] 可切换）

用法示例：
    from gd_engine import Hand, Combo, find_beats, find_plays, can_beat
    hand = Hand.from_str("红桃5 方块5 黑桃5 梅花3 梅花4")
    print(find_plays(hand.cards, level_rank='5'))
"""
from __future__ import annotations
import random
from collections import Counter
from typing import Dict, List, Optional, Tuple

# ----------------------------------------------------------------------------
# 常量
# ----------------------------------------------------------------------------
SUITS = ["♠", "♥", "♣", "♦"]
SUIT_CN = {"♠": "黑桃", "♥": "红桃", "♣": "梅花", "♦": "方块"}

# 点数顺序（从大到小，不含王，级牌动态插入）。
# 掼蛋规则：大王 > 小王 > 级牌 > A > K > ... > 3 > 2，**2 最小**；2 与 A 均可进顺子（含 A-2-3-4-5 轮子）。
RANK_ORDER = ["2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K", "A"]
RANK_IDX = {r: i for i, r in enumerate(RANK_ORDER)}  # 2->0 ... A->11

BIG_JOKER, SMALL_JOKER = "大王", "小王"

# 王点数值：大王15 小王14 级牌13 其余按 RANK_ORDER index(0..12)
def rank_value(rank: str, level_rank: str = "2") -> int:
    """返回点数用于比较的整数值（级牌机制已并入）。"""
    if rank == BIG_JOKER:
        return 15
    if rank == SMALL_JOKER:
        return 14
    if rank == level_rank:
        return 13
    return RANK_IDX[rank]


def seq_value(rank: str) -> int:
    """连续牌型（顺子/连对/钢板/同花顺）内比较用「原有点数价值」= RANK_IDX。

    腾讯大掼蛋口径：级牌/2/A 进顺子类时均作原有点数，顺子比大小只比最高牌的
    原有点数（2<3<...<K<A），不因某张是级牌而提升。
    2026-08-22 修复：此前顺子 main_value 误用 rank_value（级牌提升为 13），
    导致「含级牌的顺子」被当成超级顺子、压不过任何更高点数的普通顺子。
    """
    return RANK_IDX[rank]

# 牌型常量
T_SINGLE, T_PAIR, T_TRIPLE = "single", "pair", "triple"
T_TRIPLE_PAIR, T_STRAIGHT = "triple_pair", "straight"
T_PAIR_SEQ, T_PLATE = "pair_sequence", "plate"
T_BOMB, T_STRAIGHT_FLUSH, T_ROCKET = "bomb", "straight_flush", "rocket"

TYPE_CN = {
    T_SINGLE: "单张", T_PAIR: "对子", T_TRIPLE: "三同张",
    T_TRIPLE_PAIR: "三带二", T_STRAIGHT: "顺子",
    T_PAIR_SEQ: "连对", T_PLATE: "钢板",
    T_BOMB: "炸弹", T_STRAIGHT_FLUSH: "同花顺", T_ROCKET: "天王炸",
}

RULES = {
    # 腾讯大掼蛋牌型大小（官方）：天王炸 > 6张及以上炸弹 > 同花顺 > 五张及以下炸弹 > 其他牌型
    "bomb_scale": "tencent", # "tencent": 天王炸(100) > 6炸(60+)=同花顺? 见 _bomb_strength 具体实现
    "triple_pair_pair_no_joker": True,  # 三带二的对子不能是王
    "level_rank_not_in_sequence": False, # 级牌可进顺子/钢板（作原有点数）——腾讯官方明确
    "two_not_in_sequence": False,       # 2 可进顺子（腾讯大掼蛋：无此限制，不论是否级牌）
    "wild_card": True,                  # 逢人配：红桃级牌可当任意一张牌（除王外）
    "tribute": False,                   # 无进贡/还贡：每局随机发牌开局（用户实测确认）
    "pair_seq_len": 3,                  # 连对只允许三连对（腾讯大掼蛋实测：四连对/五连对不合规）
    "plate_len": 2,                     # 钢板一次最多 2 组（腾讯大掼蛋实测：钢板限 2 组）
    "straight_length": 5,               # 顺子仅限 5 连（腾讯大掼蛋官方）
}

# ----------------------------------------------------------------------------
# 牌表示
# ----------------------------------------------------------------------------
class Card:
    """一张牌。rank: 点数字符串；suit: 花色或 None(王)。"""
    __slots__ = ("rank", "suit")
    def __init__(self, rank: str, suit: Optional[str] = None):
        self.rank = rank
        self.suit = suit  # 王为 None
    def __repr__(self):
        if self.suit:
            return f"{self.suit}{self.rank}"
        return self.rank
    def __eq__(self, other):
        return isinstance(other, Card) and other.rank == self.rank and other.suit == self.suit
    def __hash__(self):
        return hash((self.rank, self.suit))
    def value(self, level_rank: str = "2") -> int:
        return rank_value(self.rank, level_rank)

def make_full_deck() -> List[Card]:
    """两副牌 108 张。"""
    deck = []
    for _ in range(2):
        for rank in RANK_ORDER:
            for s in SUITS:
                deck.append(Card(rank, s))
        deck.append(Card(BIG_JOKER))
        deck.append(Card(SMALL_JOKER))
    return deck

class Hand:
    """一手牌，提供解析与分组。"""
    def __init__(self, cards: List[Card]):
        self.cards = list(cards)
    @staticmethod
    def from_str(s: str, level_rank: str = "2") -> "Hand":
        """从 '黑桃5 红桃5 ...' 解析。等级别用中文花色。"""
        cards = []
        for tok in s.replace("，", " ").split():
            tok = tok.strip()
            if not tok:
                continue
            if tok in (BIG_JOKER, SMALL_JOKER):
                cards.append(Card(tok))
                continue
            # 花色=中文字（黑桃/红桃/梅花/方块，2字）或符号（♠♥♣♦，1字），其余为点数
            if tok[0] in ("黑", "红", "梅", "方"):
                suit_zh = tok[:2]
                rank = tok[2:]
                suit = {"黑桃": "♠", "红桃": "♥", "梅花": "♣", "方块": "♦"}.get(suit_zh)
                if suit is None:
                    raise ValueError(f"无法识别花色: {tok}")
            else:
                suit = tok[0]
                rank = tok[1:]
                if suit not in ("♠", "♥", "♣", "♦"):
                    raise ValueError(f"无法识别花色: {tok}")
            cards.append(Card(rank, suit))
        return Hand(cards)
    def group_by_rank(self) -> Dict[str, List[Card]]:
        g: Dict[str, List[Card]] = {}
        for c in self.cards:
            g.setdefault(c.rank, []).append(c)
        return g
    def sort(self, level_rank: str = "2"):
        self.cards.sort(key=lambda c: (c.value(level_rank), c.suit or ""))
        return self

# ----------------------------------------------------------------------------
# 牌型
# ----------------------------------------------------------------------------
class Combo:
    """一个出牌组合。cards 为该组合实际使用的牌列表。"""
    def __init__(self, ctype: str, cards: List[Card], main_value: int,
                 length: int, suit: Optional[str] = None, desc: str = ""):
        self.ctype = ctype
        self.cards = list(cards)
        self.main_value = main_value   # 用于比较的主点数
        self.length = length           # 组合的张数（连对/钢板为总张数）
        self.suit = suit               # 仅同花顺用
        self.desc = desc or TYPE_CN.get(ctype, ctype)

    def __repr__(self):
        if self.ctype in (T_STRAIGHT_FLUSH,):
            return f"[{self.desc}] {self.suit} {sorted(c.rank for c in self.cards)}"
        return f"[{self.desc}] {sorted((c.rank for c in self.cards), key=lambda r: RANK_IDX.get(r, 99))}"

    def to_short_str(self, level_rank: str = "2") -> str:
        ranks = sorted((c.rank for c in self.cards),
                       key=lambda r: (r in (BIG_JOKER, SMALL_JOKER), rank_value(r, level_rank)), reverse=True)
        return self.desc + " " + "".join(ranks)

# 炸弹强度：用于跨牌型比较
def _bomb_strength(combo: Combo) -> float:
    if combo.ctype == T_ROCKET:
        return 100.0
    if combo.ctype == T_BOMB:
        # 4张=40, 5张=50, 6张=60, 7张=70 ...
        return 40.0 + (combo.length - 4) * 10.0
    if combo.ctype == T_STRAIGHT_FLUSH:
        if RULES["bomb_scale"] == "cf":
            return 1000.0 - 1.0   # 仅小于火箭
        return 55.0               # 2017：>5张炸弹(50) <6张炸弹(60)
    return -1.0

def can_beat(combo_a: Combo, combo_b: Combo, level_rank: str = "2") -> bool:
    """combo_a 能否压 combo_b？"""
    # 同类型
    if combo_a.ctype == combo_b.ctype:
        if combo_a.ctype in (T_STRAIGHT, T_PAIR_SEQ, T_PLATE, T_STRAIGHT_FLUSH):
            if combo_a.length != combo_b.length:
                return False
        if combo_a.ctype == T_BOMB:
            # 炸弹先比张数（4炸<5炸<6炸…），同张数才比点数（2026-08-23 修复：
            # 之前误用 main_value 点数比较，导致五炸3 压不过 四炸9）
            if combo_a.length != combo_b.length:
                return combo_a.length > combo_b.length
            return combo_a.main_value > combo_b.main_value
        if combo_a.ctype == T_TRIPLE_PAIR:
            # 同为主三张点数比较
            return combo_a.main_value > combo_b.main_value
        return combo_a.main_value > combo_b.main_value

    # 跨类型
    a_bomb = combo_a.ctype in (T_BOMB, T_STRAIGHT_FLUSH, T_ROCKET)
    b_bomb = combo_b.ctype in (T_BOMB, T_STRAIGHT_FLUSH, T_ROCKET)
    if not a_bomb:
        return False
    if not b_bomb:
        return True
    return _bomb_strength(combo_a) > _bomb_strength(combo_b)

# ----------------------------------------------------------------------------
# 牌型识别（把手牌枚举成所有可出的合法组合）
# ----------------------------------------------------------------------------
def _seq_ranks(level_rank: str) -> List[str]:
    """可进顺子类的点数（排除王；级牌、2 均可进——腾讯大掼蛋：2 可进顺子）."""
    return list(RANK_ORDER)

def _full_seq(level_rank: str) -> List[str]:
    """完整顺子点数槽位（排除王；级牌、2 均可进顺子）。"""
    return list(RANK_ORDER)

def _straight_top(ranks: List[str]) -> Optional[str]:
    """给定 5 个互异点数，判断是否构成顺子（含 A-2-3-4-5 轮子），返回用于比较的「最高点数字符串」。

    非顺子返回 None。轮子顺(A-2-3-4-5)返回 '5'（最弱顺子，低于 2-3-4-5-6）。
    腾讯大掼蛋：2 可进顺子、A 可作低牌（轮子）。
    """
    if len(ranks) != 5:
        return None
    idxs = []
    for r in ranks:
        try:
            idxs.append(RANK_ORDER.index(r))
        except ValueError:
            return None  # 含大小王，非顺子
    if len(set(idxs)) != 5:
        return None
    s = sorted(idxs)
    if s == [0, 1, 2, 3, 12]:   # 轮子：A(12) + 2,3,4,5(0,1,2,3)
        return "5"
    if s[-1] - s[0] == 4:        # 5 张连续
        return RANK_ORDER[s[-1]]
    return None

def _split_wilds(cards: List[Card], level_rank: str) -> List[Card]:
    """返回手牌中的逢人配（红桃级牌万能牌）。"""
    if not RULES["wild_card"]:
        return []
    return [c for c in cards if c.suit == "♥" and c.rank == level_rank]


def enumerate_combos(cards: List[Card], level_rank: str = "2") -> List[Combo]:
    """
    枚举手牌所有可作为"一手"打出的合法组合（不含重复牌）。

    支持逢人配：红桃级牌（万能牌）可替代任意一张非王牌参与组合。
    """
    hand = Hand(cards)
    g = hand.group_by_rank()
    out: List[Combo] = []
    v = lambda r: rank_value(r, level_rank)

    # ---- 分离万能牌（红桃级牌），从分组中移除
    wilds = _split_wilds(cards, level_rank)
    n_wild = len(wilds)
    if wilds:
        g[level_rank] = [c for c in g.get(level_rank, []) if c not in wilds]
        if not g[level_rank]:
            del g[level_rank]
    g2 = {r: list(cs) for r, cs in g.items()}  # 仅真实牌（非万能）

    def take(r: str, need: int, budget: int) -> Tuple[Optional[List[Card]], int]:
        """从 rank r 取 need 张（真实优先，万能补足）。
        返回 (cards, 已用万能数)；万能不足时返回 (None, budget)。"""
        real = g2.get(r, [])
        take_real = min(len(real), need)
        need_wild = need - take_real
        if need_wild <= budget:
            return real[:take_real] + wilds[:need_wild], need_wild
        return None, budget

    # ---- 单张（每种点数一个代表；万能牌本身也是级牌单张）
    for r, cs in g2.items():
        out.append(Combo(T_SINGLE, cs[:1], v(r), 1, desc=TYPE_CN[T_SINGLE]))
    if n_wild >= 1:
        out.append(Combo(T_SINGLE, wilds[:1], v(level_rank), 1,
                         desc=f"{TYPE_CN[T_SINGLE]}({level_rank})"))

    # ---- 对子（真实2张 或 真实1张+1万能；两红桃级牌=级牌对子）
    # 2026-08-22 修复：逢人配不能替代王，王不与逢人配组对子（01_11_16 暴露"大王6"非法对）
    for r, cs in g2.items():
        if len(cs) >= 2:
            out.append(Combo(T_PAIR, cs[:2], v(r), 2, desc=TYPE_CN[T_PAIR]))
        elif len(cs) >= 1 and n_wild >= 1:
            if r in (BIG_JOKER, SMALL_JOKER):
                continue  # 逢人配不能替代王
            out.append(Combo(T_PAIR, cs[:1] + wilds[:1], v(r), 2, desc=TYPE_CN[T_PAIR]))
    if n_wild >= 2:
        out.append(Combo(T_PAIR, wilds[:2], v(level_rank), 2, desc=TYPE_CN[T_PAIR]))

    # ---- 三同张（真实3张 / 2+1万能 / 1+2万能）
    for r, cs in g2.items():
        for k in range(3, min(len(cs) + n_wild, len(cs) + 2) + 1):
            if k < 3:
                continue
            if len(cs) + n_wild >= 3:
                cards_, _ = take(r, 3, n_wild)
                if cards_:
                    out.append(Combo(T_TRIPLE, cards_, v(r), 3, desc=TYPE_CN[T_TRIPLE]))
                break

    # ---- 三带二（三张 + 对子；对子不能是王、点数 != 三张点数；共用万能池）
    pair_ranks = [r for r, cs in g2.items() if len(cs) >= 1 and r not in (BIG_JOKER, SMALL_JOKER)]
    for r3, cs3 in g2.items():
        if len(cs3) + n_wild < 3:
            continue
        for r2 in pair_ranks:
            if r2 == r3:
                continue
            cards3, w3 = take(r3, 3, n_wild)
            if not cards3:
                continue
            cards2, w2 = take(r2, 2, n_wild - w3)
            if not cards2:
                continue
            out.append(Combo(T_TRIPLE_PAIR, cards3 + cards2, v(r3), 5,
                             desc=f"{TYPE_CN[T_TRIPLE_PAIR]}({r3}+{r2})"))

    # ---- 顺子 / 同花顺（5 张连续；缺 1-2 张可用万能补；不能跨级牌槽位）
    seq = _full_seq(level_rank)

    def emit_straight_window(win, mv):
        """窗口 5 个点数，尝试发出普通顺子 + 同花顺（万能补缺）。"""
        missing = [r for r in win if r not in g2]
        if len(missing) > n_wild:
            return
        # 普通顺子：真实牌 + 万能补缺
        cards_ = [g2[r][0] for r in win if r in g2] + wilds[:len(missing)]
        if len(cards_) == 5:
            out.append(Combo(T_STRAIGHT, cards_, mv, 5,
                             desc=f"{TYPE_CN[T_STRAIGHT]}({win[0]}-{win[-1]})"))
        # 同花顺：逐花色检测（万能牌继承该花色）
        for s in SUITS:
            suited = []
            w_used = 0
            ok_s = True
            for r in win:
                if r in g2:
                    card_of_suit = next((c for c in g2[r] if c.suit == s), None)
                    if card_of_suit is None:
                        if w_used < n_wild:
                            w_used += 1
                            suited.append(wilds[w_used - 1])
                        else:
                            ok_s = False
                            break
                    else:
                        suited.append(card_of_suit)
                else:
                    if w_used < n_wild:
                        w_used += 1
                        suited.append(wilds[w_used - 1])
                    else:
                        ok_s = False
                        break
            if ok_s and len(suited) == 5:
                out.append(Combo(T_STRAIGHT_FLUSH, suited, mv, 5, suit=s,
                                 desc=f"{TYPE_CN[T_STRAIGHT_FLUSH]}({s}{win[0]}-{win[-1]})"))

    for i in range(len(seq) - 4):
        win = seq[i:i + 5]
        # 级牌可进顺子（RULES["level_rank_not_in_sequence"]=False）→ 不跳过
        if RULES["level_rank_not_in_sequence"] and level_rank in win:
            continue
        emit_straight_window(win, seq_value(win[-1]))
    # 轮子顺（A-2-3-4-5）：A 作低牌，是最弱顺子
    if RULES.get("wheel_straight", True):
        emit_straight_window(["A", "2", "3", "4", "5"], seq_value("5"))

    # ---- 连对（腾讯大掼蛋：仅三连对=3对连续；每对缺 1 张可用万能补，总缺口 <= n_wild；不能跨级牌）
    # 2026-08-26：A 可当 1（AA2233 三连对，实测局真值 24s 左家首发被游戏接受）
    pair_seq_max = RULES.get("pair_seq_len", 3)
    seq_pair = (["A"] + seq) if seq and seq[0] != "A" else seq   # A 作低牌补头
    for L in range(3, min(len(seq_pair), pair_seq_max) + 1):
        for i in range(len(seq_pair) - L + 1):
            win = seq_pair[i:i + L]
            if RULES["level_rank_not_in_sequence"] and level_rank in win:
                continue
            if sum(max(0, 2 - len(g2.get(r, []))) for r in win) > n_wild:
                continue
            if any(len(g2.get(r, [])) == 0 for r in win):
                continue  # 每对至少 1 张真实牌
            cards_ = []
            w_used = 0
            ok_c = True
            for r in win:
                real = g2.get(r, [])
                cards_ += real[:2]
                if len(real) < 2:
                    need_w = 2 - len(real)
                    if w_used + need_w <= n_wild:
                        cards_ += wilds[w_used:w_used + need_w]
                        w_used += need_w
                    else:
                        ok_c = False
                        break
            if ok_c and len(cards_) == L * 2:
                out.append(Combo(T_PAIR_SEQ, cards_, seq_value(win[-1]), L * 2,
                                 desc=f"{TYPE_CN[T_PAIR_SEQ]}({win[0]}-{win[-1]})"))

    # ---- 钢板（2 组三张起，连续；腾讯大掼蛋一次最多 2 组；每组缺 1 张可用万能补，总缺口 <= n_wild；不能跨级牌）
    plate_max = RULES.get("plate_len", 2)
    for L in range(2, min(len(seq), plate_max) + 1):
        for i in range(len(seq) - L + 1):
            win = seq[i:i + L]
            if RULES["level_rank_not_in_sequence"] and level_rank in win:
                continue
            if sum(max(0, 3 - len(g2.get(r, []))) for r in win) > n_wild:
                continue
            if any(len(g2.get(r, [])) < 2 for r in win):
                continue  # 每组至少 2 张真实牌
            cards_ = []
            w_used = 0
            ok_c = True
            for r in win:
                real = g2.get(r, [])
                cards_ += real[:3]
                if len(real) < 3:
                    need_w = 3 - len(real)
                    if w_used + need_w <= n_wild:
                        cards_ += wilds[w_used:w_used + need_w]
                        w_used += need_w
                    else:
                        ok_c = False
                        break
            if ok_c and len(cards_) == L * 3:
                out.append(Combo(T_PLATE, cards_, seq_value(win[-1]), L * 3,
                                 desc=f"{TYPE_CN[T_PLATE]}({win[0]}-{win[-1]})"))

    # ---- 炸弹（4 张起；3真+1万能 / 2真+2万能）
    for r, cs in g2.items():
        n = len(cs)
        max_k = n + n_wild
        for k in range(4, max_k + 1):
            if k - n > n_wild or n < 2:
                continue  # 炸弹至少 2 张真实牌
            cards_, _ = take(r, k, n_wild)
            if cards_:
                out.append(Combo(T_BOMB, cards_, v(r), k,
                                 desc=f"{TYPE_CN[T_BOMB]}({r}×{k})"))

    # ---- 天王炸
    jokers = [c for c in cards if c.rank in (BIG_JOKER, SMALL_JOKER)]
    if len(jokers) == 4:
        out.append(Combo(T_ROCKET, jokers, 16, 4, desc=TYPE_CN[T_ROCKET]))

    return out

def find_plays(cards: List[Card], level_rank: str = "2") -> List[Combo]:
    """先手时所有可出的组合。"""
    return enumerate_combos(cards, level_rank)

def find_beats(cards: List[Card], target: Combo, level_rank: str = "2") -> List[Combo]:
    """找出手牌中所有能压过 target 的组合。"""
    all_combos = enumerate_combos(cards, level_rank)
    return [c for c in all_combos if can_beat(c, target, level_rank)]

def parse_combo(cards: List[Card], level_rank: str = "2") -> Optional[Combo]:
    """给定一组牌，识别其牌型（用于识别"上家出了什么"）。返回 Combo 或 None。

    2026-08-22 补逢人配支持：红桃级牌（万能牌）参与组合识别——
      炸弹：同点真实≥2 + 逢人配补足（如 ♦5♦5♣5+♥6 = 炸弹5×4）
      对子/三同张：真实 1 张 + 逢人配补
      三带二：真实 3+1，逢人配补对子
      顺子/同花顺：真实互异点数 + 逢人配补缺（缺口≤逢人配数）
    此前 parse_combo 只认纯真实牌，导致"上家出逢人配炸弹/顺子"识别为 None
    （detect_target 失效），且 _group_penalty 无法把逢人配组判为炸弹。
    """
    n = len(cards)
    if n == 0:
        return None
    wilds = [c for c in cards if c.suit == '♥' and c.rank == level_rank]
    real = [c for c in cards if not (c.suit == '♥' and c.rank == level_rank)]
    n_wild = len(wilds)
    g = Hand(real).group_by_rank()
    v = lambda r: rank_value(r, level_rank)
    ranks = sorted(g.keys(), key=v)

    # 王（逢人配不能代王，4王纯火箭）
    jokers = [c for c in cards if c.rank in (BIG_JOKER, SMALL_JOKER)]
    if len(jokers) == n == 4:
        return Combo(T_ROCKET, cards, 16, 4, desc=TYPE_CN[T_ROCKET])

    # 单张
    if n == 1:
        return Combo(T_SINGLE, cards, v(cards[0].rank), 1, desc=TYPE_CN[T_SINGLE])
    # 对子 / 三同张 / 炸弹：真实同点 1~3 张 + 逢人配补足
    if len(g) == 1:
        r = ranks[0]
        total = len(g[r]) + n_wild
        if total == n and len(g[r]) >= 1:
            if n == 2:
                return Combo(T_PAIR, cards, v(r), 2, desc=TYPE_CN[T_PAIR])
            if n == 3:
                return Combo(T_TRIPLE, cards, v(r), 3, desc=TYPE_CN[T_TRIPLE])
            if n >= 4 and len(g[r]) >= 2:   # 炸弹至少 2 张真实牌
                return Combo(T_BOMB, cards, v(r), n, desc=f"{TYPE_CN[T_BOMB]}({r}×{n})")
    # 三带二（真实 3+1，逢人配补对子；或纯 3+2）
    if n == 5 and len(g) == 2:
        sizes = sorted(len(cs) for cs in g.values())
        if sizes == [2, 3]:
            r3 = next(r for r, cs in g.items() if len(cs) == 3)
            return Combo(T_TRIPLE_PAIR, cards, v(r3), 5, desc=TYPE_CN[T_TRIPLE_PAIR])
        if sizes == [1, 3] and n_wild >= 1:
            r3 = next(r for r, cs in g.items() if len(cs) == 3)
            return Combo(T_TRIPLE_PAIR, cards, v(r3), 5, desc=TYPE_CN[T_TRIPLE_PAIR])
    # 顺子 / 同花顺（含 A-2-3-4-5 轮子；真实互异点数，缺口≤逢人配数）
    if n == 5 and len(g) == len(ranks) and n_wild <= (5 - len(ranks)):
        if len(ranks) == 5:
            top = _straight_top(ranks)
        else:
            # 逢人配补缺：找能覆盖 真实点数 ∪ wild 缺口 的 5 连窗口
            top = None
            seq = _seq_ranks(level_rank)
            real_set = set(ranks)
            for i in range(len(seq) - 4):
                win = seq[i:i + 5]
                missing = [r for r in win if r not in real_set]
                if len(missing) == n_wild and len(missing) <= 5 - len(ranks):
                    top = _straight_top(win)
                    if top is not None:
                        break
        if top is not None:
            mv = seq_value(top)
            if all(c.suit == cards[0].suit for c in cards):
                return Combo(T_STRAIGHT_FLUSH, cards, mv, 5, suit=cards[0].suit,
                             desc=f"{TYPE_CN[T_STRAIGHT_FLUSH]}({cards[0].suit}{ranks[0]}-{ranks[-1]})")
            return Combo(T_STRAIGHT, cards, mv, 5,
                         desc=f"{TYPE_CN[T_STRAIGHT]}({ranks[0]}-{ranks[-1]})")
    # 连对（腾讯大掼蛋仅三连对：n==6 且 3 个连续对子；逢人配补缺口——单张点数补 1 张、
    # 缺失点数补整对 2 张，2026-08-23 统一为「窗口缺口补齐」）
    # 2026-08-26：A 可当 1（AA2233 三连对合法，实测局真值 24s 左家首发）
    if n == 6:
        seq = _seq_ranks(level_rank)
        seq_pair = (["A"] + seq) if seq and seq[0] != "A" else seq
        if all(len(cs) in (1, 2) for cs in g.values()) and len(g) <= 3:
            idxs = sorted(seq_pair.index(r) for r in g if r in seq_pair)
            if len(idxs) == len(g):
                found = False
                for start in range(max(0, idxs[0] - 2), idxs[0] + 1):
                    win = seq_pair[start:start + 3]
                    if len(win) != 3 or not all(r in win for r in g):
                        continue
                    need = sum(2 - len(g.get(r, ())) for r in win)
                    if need == n_wild:
                        found = True
                        break
                if found:
                    return Combo(T_PAIR_SEQ, cards, seq_value(win[-1]), n, desc=TYPE_CN[T_PAIR_SEQ])
    # 钢板（2组连续三张；逢人配补缺口，同连对逻辑）
    if n == 6:
        seq = _seq_ranks(level_rank)
        if all(len(cs) in (1, 2, 3) for cs in g.values()) and len(g) <= 2:
            idxs = sorted(seq.index(r) for r in g if r in seq)
            if len(idxs) == len(g):
                found = False
                for start in range(max(0, idxs[0] - 1), idxs[0] + 1):
                    win = seq[start:start + 2]
                    if len(win) != 2 or not all(r in win for r in g):
                        continue
                    need = sum(3 - len(g.get(r, ())) for r in win)
                    if need == n_wild:
                        found = True
                        break
                if found:
                    return Combo(T_PLATE, cards, seq_value(win[-1]), n, desc=TYPE_CN[T_PLATE])
    return None

# ----------------------------------------------------------------------------
# 发牌等工具
# ----------------------------------------------------------------------------
def deal_hands(num_players: int = 4, level_rank: str = "2") -> List[List[Card]]:
    """洗两副牌，每人等量发牌（108/4=27）。"""
    deck = make_full_deck()
    random.shuffle(deck)
    per = len(deck) // num_players
    return [deck[i * per:(i + 1) * per] for i in range(num_players)]

def combo_from_str(s: str, level_rank: str = "2") -> Combo:
    """从字符串构造一个牌型（供测试/演示）。"""
    hand = Hand.from_str(s, level_rank)
    return parse_combo(hand.cards, level_rank)

def validate_combo_available(combo: Combo, cards: List[Card]) -> bool:
    """校验 combo.cards 能否从 cards 中完整取出（多副本计数）。"""
    from collections import Counter
    need = Counter((c.rank, c.suit) for c in combo.cards)
    have = Counter((c.rank, c.suit) for c in cards)
    return all(have.get(k, 0) >= v_ for k, v_ in need.items())


# ----------------------------------------------------------------------------
# 「一键理」逻辑分组：把手牌打散成若干可出牌型组（贴近腾讯大掼蛋智能理牌）
# ----------------------------------------------------------------------------
def logical_group_hand(cards: List[Card], level_rank: str = "2") -> List[List[Card]]:
    """
    模拟腾讯大掼蛋「一键理」UI 排版分组。

    对齐腾讯真实一键理思维：顺子/连对/钢板等连续牌型优先铺满，
    炸弹只保留「实在连不起来的多余同点」——即全局搜索每堆>=4同点牌
    的「成炸/拆散」组合，对每种组合跑贪心分组，按
    score = 3*顺子 + 2*连对/钢板 + 1*炸弹 - 5*孤张 取最优。

    与出牌规则一致：级牌可进顺子/连对/钢板（level_rank_not_in_sequence=False）。
    返回：list of list of Card，每组是一个视觉块（与游戏界面列对齐）。
    """
    hand = Hand(cards)
    base_g = hand.group_by_rank()
    v = lambda r: rank_value(r, level_rank)
    seq_ranks = _seq_ranks(level_rank)

    # 分离逢人配（红桃级牌=万能牌），普通级牌（其他花色级牌）仍按原点数处理
    base_wilds = []
    for r in list(base_g.keys()):
        if r == level_rank:
            kept = []
            for c in base_g[r]:
                if c.suit == '♥':
                    base_wilds.append(c)
                else:
                    kept.append(c)
            if kept:
                base_g[r] = kept
            else:
                del base_g[r]

    # 炸弹候选：所有真实同点 >=4 的堆（王除外）
    # 2026-08-22 实测校准：腾讯一键理可组『4 张以上炸弹』（5/6 张同点成炸）。
    # 手机截图实测：5 张 3 组 33333 五炸 + KK 对（不拆三带二+对子，牌力优先）。
    # 故每堆可选成炸张数 = 0 / 4 / 5 / ... / n，由外层枚举 + _score 张数牌力分选优：
    #   - 张数打平时保大炸弹（五炸牌力 > 三带二+对子）
    #   - 拆炸换多顺子张数大增时仍拆（01_07_09 J×6 → 4炸+2顺）
    bomb_ranks = [r for r in base_g
                  if r not in (BIG_JOKER, SMALL_JOKER) and len(base_g[r]) >= 4]
    bomb_opts = {}
    for r in bomb_ranks:
        n = len(base_g[r])
        bomb_opts[r] = [0] + list(range(4, n + 1))

    # 候选三连对窗口（连续 3 点各 >=2，用原始计数；运行时再查 remaining 防冲突）
    # 2026-08-22 全局搜索：连对"组/不组"纳入外层枚举（张数最大化），
    # 解决 01_11_16/01_11_39 的"算法组 6-10 顺拆 7-8 对 vs 腾讯保 7-9 连对"。
    pairseq_wins = []
    for L in range(len(seq_ranks) - 2):
        win = seq_ranks[L:L + 3]
        if all(len(base_g.get(r, [])) >= 2 for r in win):
            pairseq_wins.append(win)
    M = len(pairseq_wins)

    def _assemble(g_init, wilds_init, preset_bombs, preset_ps=(), preset_wild3=()):
        """在给定初始牌池上跑贪心分组（普通炸弹完全由 preset 决定，不额外成炸）。

        preset_ps: 预设要组的三连对窗口（全局搜索传入）；连对在顺子之前组（锁定牌），
        顺子用剩余牌——从而支持"保连对弃顺子"（01_11_39）与"弃连对组多顺子"
        （18_01）两种腾讯式取舍，由外层 _score 选优。
        preset_wild3: 预设用逢人配补炸的点（全局搜索传入，2026-08-23 从"从低到高
        贪心"改为全局枚举——腾讯 01_11_16 补 5 不补 Q，因 Q 拆开成 Q对+9-K顺
        两结构价值高、5 拆开价值低；哪个点补炸最划算由 _score 裁决）。
        """
        g = {rk: list(x) for rk, x in g_init.items()}
        wilds = list(wilds_init)
        all_cards = []
        for x in g.values():
            all_cards += x
        for pb in preset_bombs:
            all_cards += pb
        # 关键：按『物理牌对象』消费，而非 (rank,suit) 计数。
        # 双副牌存在同 (rank,suit) 重复牌（如两手 ♠4），若用计数会反复
        # 返回 pool 中同一首张对象，导致同一张牌被放进两个组、另一张丢失。
        consumed = set()
        result = [list(pb) for pb in preset_bombs]

        def has_card(rk, s):
            """是否存在未消费的 rk+s 具体牌。"""
            return any(id(c) not in consumed and c.suit == s
                       for c in g.get(rk, []))

        def take(rk, n, suit=None):
            out = []
            for c in g.get(rk, []):
                if len(out) == n:
                    break
                if id(c) in consumed:
                    continue
                if suit is not None and c.suit != suit:
                    continue
                consumed.add(id(c))
                out.append(c)
            return out

        def remaining_of(rk):
            return sum(1 for c in g.get(rk, []) if id(c) not in consumed)

        def is_bombable(rk):
            return remaining_of(rk) >= 4

        # 天王炸（4王）
        jokers = [c for c in all_cards if c.rank in (BIG_JOKER, SMALL_JOKER)]
        if len(jokers) >= 4:
            kb = jokers[:4]
            for c in kb:
                consumed.add(id(c))   # 2026-08-24 修：标记消费（原误用未定义的 used 崩）
            result.append(kb)

        # 2026-08-26 守卫：逢人配补炸弹（原逻辑，2026-08-22 实测校准：腾讯
        # 01_11_16 用 ♥6 补第4张5 组炸弹5555——逢人配最大用途=补炸弹）。
        # 但补炸不得拆散「可成的纯同花顺」：实测局 60.5s 手牌黑桃6-10 同花顺
        # 曾被 7×4 补炸（H4+S7+C7+H7）抢走 S7 → 同花顺组不成、建议 666555/QQQ88
        # 拆同花顺（实测核实：同花顺的牌不能轻易拆）。此处加守卫：目标点剩余牌
        # 若是某个「差 1 张即成」同花顺窗口的关键花色牌 → 不补炸，留给同花顺。
        def _sf_key_card(r_bomb):
            for _L in range(len(seq_ranks) - 4):
                _win = seq_ranks[_L:_L + 5]
                if r_bomb not in _win:
                    continue
                for _s in SUITS:
                    _cnt = sum(1 for rk in _win if rk != r_bomb
                               and remaining_of(rk) > 0 and has_card(rk, _s))
                    if _cnt == 4 and has_card(r_bomb, _s):
                        return True
            return False
        for r_bomb in preset_wild3:
            if not wilds:
                break
            if remaining_of(r_bomb) != 3:
                continue
            if _sf_key_card(r_bomb):
                continue   # 2026-08-26：补炸会拆纯同花顺 → 让路（保同花顺）
            grp = take(r_bomb, 3) + [wilds.pop(0)]
            if len(grp) == 4:
                result.append(grp)

        # 同花顺（逢人配补缺；机会成本守卫，对齐腾讯 2026-08-22 规则定稿）
        # 腾讯一键理"常规牌型优先"：逢人配是否组同花顺按实际情况定——
        # 仅当用逢人配补缺会拆散『连对基础』（连续 3 点各 ≥2，如 01_11_16 的
        # ♣5-9 同花顺会拆 ♣7♠7 所在的 7-8-9 三连对）才不组；拆『孤对』
        # （如 01_03_52 的 ♠4♦4，4 无连对伙伴）仍组。
        # 注：enumerate_combos（出牌候选枚举）不受此限制——逢人配同花顺在规则上仍可打出。
        def breaks_pair_seq(win):
            """窗口内是否存在『连对基础』被拆：某点数 remaining==2，且它所在的
            连续 3 个点数都 remaining>=2（可成三连对）→ 拆它=拆连对。
            返回 True 表示该窗口不应为组同花顺/顺子而拆对。"""
            for rk in win:
                if remaining_of(rk) != 2:
                    continue
                i = seq_ranks.index(rk)
                for start in (i - 2, i - 1, i):
                    if start < 0 or start + 2 >= len(seq_ranks):
                        continue
                    if all(remaining_of(seq_ranks[start + j]) >= 2 for j in range(3)):
                        return True
            return False

        changed = True
        while changed:
            changed = False
            for L in range(len(seq_ranks) - 4):
                win = seq_ranks[L:L + 5]
                for s in SUITS:
                    real = sum(1 for rk in win
                                if remaining_of(rk) > 0 and has_card(rk, s))
                    gaps = 5 - real
                    if 0 <= gaps <= len(wilds):
                        # 机会成本守卫只对『用逢人配补缺』生效：
                        #   - 纯同花顺(gaps=0)：5 张真实同花牌本来就在，不拆任何牌，
                        #     直接组（IMG_6758 实测：♥6-10 纯同花顺 + 4-8 顺 + QQQQ
                        #     = 屏幕实际，若被拦会错组 6-8 连对 + 10 对）；
                        #   - 逢人配补缺(gaps>0)且窗口拆『连对基础』→ 不组
                        #     （01_11_16：♥6 补 ♣8 组 ♣5-9 拆 7-8-9 三连对）。
                        if gaps > 0 and breaks_pair_seq(win):
                            continue
                        grp = []
                        for rk in win:
                            if remaining_of(rk) > 0 and has_card(rk, s):
                                grp += take(rk, 1, s)
                            else:
                                grp.append(wilds.pop(0))
                        if len(grp) == 5:
                            result.append(grp)
                            changed = True
                            break
                if changed:
                    break

        # 三连对（预设窗口，全局搜索：先组锁定牌，顺子用剩余）
        # 2026-08-22 从"while 贪心全组"改为"只组 preset_ps"，由外层枚举取舍
        for win in preset_ps:
            if all(remaining_of(rk) >= 2 for rk in win):
                grp = []
                for rk in win:
                    grp += take(rk, 2)
                if len(grp) == 6:
                    result.append(grp)

        # 顺子（两阶段：先组需补缺口，再组不缺牌；尽量不拆对子）
        # 2026-08-22：普通顺子【不用逢人配补缺】——腾讯 01_11_16 实证：♥6 不组
        # 10-A 顺（逢人配补 A），宁留作单张/控牌；逢人配只允许参与同花顺
        # （01_03_52/01_05_35 已验收行为：逢人配补同花顺缺口仍保留）
        for phase in (1, 0):
            allow_break = (phase == 1)
            while True:
                best = None
                best_key = (99, 99)
                for L in range(len(seq_ranks) - 4):
                    win = seq_ranks[L:L + 5]
                    gaps = sum(1 for rk in win if remaining_of(rk) == 0)
                    total_wild = gaps
                    if total_wild > 0:
                        continue   # 顺子不用逢人配补缺
                    bp = sum(1 for rk in win if remaining_of(rk) == 2)
                    if bp > 0 and not allow_break:
                        continue
                    key = (bp, -1000 if L == 0 else -L)
                    if key < best_key:
                        best_key = key
                        best = (win, total_wild)
                if best is None:
                    if not allow_break:
                        allow_break = True
                        continue
                    break
                win, total_wild = best
                grp = []
                for rk in win:
                    grp += take(rk, 1)
                for _ in range(total_wild):
                    if wilds:
                        grp.append(wilds.pop(0))
                if len(grp) == 5:
                    result.append(grp)
                else:
                    break

        # 轮子顺（A-2-3-4-5）——2026-08-22：同样不用逢人配补缺（腾讯 01_11_16 实证）
        wheel = ["A", "2", "3", "4", "5"]
        if RULES.get("wheel_straight", True):
            need_wild = sum(1 for rk in wheel if remaining_of(rk) == 0)
            if need_wild == 0:
                grp = []
                ok = True
                for rk in wheel:
                    if remaining_of(rk) > 0:
                        grp += take(rk, 1)
                    else:
                        ok = False
                        break
                if ok and len(grp) == 5:
                    result.append(grp)

        # 钢板（2组连续三张）
        while True:
            found = False
            for L in range(len(seq_ranks) - 1):
                win = seq_ranks[L:L + 2]
                if all(remaining_of(rk) >= 3 for rk in win):
                    grp = []
                    for rk in win:
                        grp += take(rk, 3)
                    result.append(grp)
                    found = True
                    break
            if not found:
                break

        # 三带二 / 三张
        while True:
            found = False
            for r in sorted(g.keys(), key=v, reverse=True):
                if remaining_of(r) >= 3:
                    three = take(r, 3)
                    kicker = None
                    for r2 in g:
                        if r2 == r or r2 in (BIG_JOKER, SMALL_JOKER):
                            continue
                        if remaining_of(r2) >= 2 and not is_bombable(r2):
                            kicker = take(r2, 2)
                            break
                    if kicker:
                        result.append(three + list(kicker))
                    else:
                        result.append(three)
                    found = True
                    break
            if not found:
                break

        # 对子（跳过可成炸弹的点）
        for r in sorted(g.keys(), key=v, reverse=True):
            while remaining_of(r) >= 2 and not is_bombable(r):
                two = take(r, 2)
                if len(two) == 2:
                    result.append(two)
                else:
                    break

        # 单张 + 剩余逢人配
        singles = []
        for r in sorted(g.keys(), key=v):
            while remaining_of(r) > 0:
                one = take(r, 1)
                if one:
                    singles.append(one[0])
        for c in singles:
            result.append([c])
        for w in wilds:
            result.append([w])

        for grp in result:
            grp.sort(key=lambda c: -c.value(level_rank))
        return [grp for grp in result if grp]

    def _score(groups):
        sc = 0.0
        for grp in groups:
            if not grp:
                continue
            c = parse_combo([cc for cc in grp], level_rank)
            if c is None:
                sc -= 1
                continue
            if c.ctype in (T_STRAIGHT, T_STRAIGHT_FLUSH):
                sc += 3
            elif c.ctype in (T_PAIR_SEQ, T_PLATE):
                sc += 2
            elif c.ctype in (T_BOMB, T_ROCKET):
                # 多张炸弹牌力递增：4炸+1 / 5炸+3 / 6炸+5（对齐腾讯：
                # 张数打平时保大炸弹——手机截图 33333五炸+KK对 > 333KK三带二+33对；
                # 拆炸换多顺子（+3/个）张数大增时仍拆——01_07_09 J×6 → 4炸+2顺）
                sc += 1 + max(0, c.length - 4) * 2
            elif c.ctype == T_SINGLE:
                sc -= 5
            # 对子 / 三带二 中性
        return sc

    best = None
    best_score = -1e18
    # 逢人配补炸候选：真实同点【恰好3张】的非王牌堆（≥4 张由 bomb_ranks 管）
    wild3_ranks = [r for r in base_g
                   if len(base_g[r]) == 3 and r not in (BIG_JOKER, SMALL_JOKER)]
    W3 = len(wild3_ranks)
    # 炸弹张数选择枚举（每堆 0/4/5/.../n；替代原固定 4 张的 2^K 枚举）
    import itertools
    for bomb_choice in itertools.product(*[bomb_opts[r] for r in bomb_ranks]):
        g_init = {r: list(base_g[r]) for r in base_g}
        wilds_init = list(base_wilds)
        preset = []
        for r, k in zip(bomb_ranks, bomb_choice):
            if k > 0:
                preset.append(g_init[r][:k])
                g_init[r] = g_init[r][k:]
        # 连对取舍枚举（2^M；M 通常 0~5，张数最大化取最优）
        for pmask in range(1 << M):
            preset_ps = [pairseq_wins[i] for i in range(M) if (pmask >> i) & 1]
            # 逢人配补炸点选择枚举（2^W3；限补炸数≤逢人配张数）
            for w3mask in range(1 << W3):
                preset_w3 = [wild3_ranks[i] for i in range(W3) if (w3mask >> i) & 1]
                if len(preset_w3) > len(base_wilds):
                    continue
                groups = _assemble(g_init, wilds_init, preset, preset_ps, preset_w3)
                s = _score(groups)
                if s > best_score:
                    best_score = s
                    best = groups
    return best if best is not None else []


if __name__ == "__main__":
    # 简单冒烟测试
    c = combo_from_str("黑桃3 红桃4 梅花5 方块6 黑桃7")
    print("识别:", c, "| 值:", c.main_value)
    c2 = combo_from_str("红桃8 梅花8 黑桃8 方块8")
    print("识别:", c2)
    print("4炸压顺子?", can_beat(c2, c))
    c3 = combo_from_str("红桃5 红桃6 红桃7 红桃8 红桃9")
    print("识别:", c3, "| 同花顺压4炸?", can_beat(c3, c2))
