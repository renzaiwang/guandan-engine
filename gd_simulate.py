# -*- coding: utf-8 -*-
"""
gd_simulate.py —— 掼蛋对局蒙特卡洛模拟器（2026-08-24 新建）
==========================================================
用途：在不依赖真实牌局截图的前提下，用随机牌局验证 gd_strategy 出牌策略的
胜率水平，并对比策略变体（如残局增强开/关）的胜率差异。

规则口径（与 gd_engine 一致）：
  - 两副牌 108 张，4 人各 27 张（无进贡，随机开局）
  - 级牌进顺子作原有点数；逢人配（红桃级牌）万能补牌
  - 天王炸 > 6炸+ > 同花顺 > 5炸及以下 > 其他
  - 连对仅三连、钢板仅两组、顺子仅五连、三带二带对子、炸弹不带牌

流程：
  deal_hands → 随机首发 → 轮流出牌（PASS 或压牌）→ 三家 PASS 则领出
  → 先出完者头游 → 记名次 → 队伍得分（头游+二游=双上，头游+三游=单上）

用法：
    python gd_simulate.py [--games 100] [--level 2] [--ai simple|full] [--seed 42]
"""
import sys, os, time, random, argparse
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from gd_engine import (Card, Hand, deal_hands, enumerate_combos, can_beat,
                       parse_combo, rank_value, T_SINGLE, T_PAIR, T_BOMB,
                       T_ROCKET, T_STRAIGHT_FLUSH)
from gd_strategy import recommend

# 座位：bottom=我(队友 top)  vs  left+right（对手）
SEATS = ("bottom", "right", "top", "left")   # 顺时针：我→右→队友→左
PARTNER = {"bottom": "top", "top": "bottom", "left": "right", "right": "left"}
RIVAL = {"bottom": ("left", "right"), "top": ("left", "right"),
         "left": ("bottom", "top"), "right": ("bottom", "top")}


def _is_bomb(c):
    return c.ctype in ("bomb", "straight_flush", "rocket")


class Player:
    """模拟玩家：cards=当前手牌列表；strategy='full'(gd_strategy) 或 'simple'。"""

    def __init__(self, seat, cards, strategy="full", level_rank="2"):
        self.seat = seat
        self.cards = list(cards)          # List[Card]
        self.strategy = strategy
        self.level = level_rank
        self.my_hand_counter = Counter(c.rank for c in self.cards)

    def remove(self, combo):
        """打出 combo 对应的牌（按 (rank,suit) 计数扣减）。"""
        need = Counter((c.rank, c.suit) for c in combo.cards)
        kept = []
        for c in self.cards:
            k = (c.rank, c.suit)
            if need.get(k, 0) > 0:
                need[k] -= 1
            else:
                kept.append(c)
        self.cards = kept

    # ---------------- 出牌决策 ----------------
    def choose_play(self, target, state):
        """返回 (combo, seat_next) 或 (None, seat_next)。state 供全局感知。"""
        if not self.cards:
            return None, None
        if target is None:
            return self._lead(), None
        return self._follow(target, state), None

    def _lead(self):
        """领出（无上家牌型）。full：用 gd_strategy；simple：出最小单张/对子。"""
        if self.strategy == "full":
            advs = recommend(self.cards, None, self.level, mode="slim",
                             my_cards_left=len(self.cards))
            for a in advs:
                if a.combo:
                    return a.combo
            return None
        # simple：先出最小孤立单张，其次最小对子
        singles = [c for c in self.cards if self._count(c.rank) == 1
                   and not (c.rank == self.level and c.suit == "♥")]
        if singles:
            best = min(singles, key=lambda c: rank_value(c.rank, self.level))
            return self._mk_single(best)
        pairs = self._pairs()
        if pairs:
            r = min(pairs, key=lambda r: rank_value(r, self.level))
            return self._mk_pair(r)
        c = min(self.cards, key=lambda cc: rank_value(cc.rank, self.level))
        return self._mk_single(c)

    def _follow(self, target, state):
        """跟牌。full：gd_strategy（含残局/炸弹分级/断张/队友配合）；simple：刚够压过。"""
        if self.strategy == "full":
            advs = recommend(self.cards, target, self.level, mode="slim",
                             my_cards_left=len(self.cards),
                             opp_min_left=state.get("opp_min_left"),
                             opp_potential_bombs=state.get("opp_bombs"),
                             partner_left=state.get("partner_left"),
                             next_left=state.get("next_left"))
            for a in advs:
                if a.combo:
                    return a.combo
            return None
        # simple：候选里非炸弹最小（刚够压过）；无非炸弹再最小炸弹
        combos = enumerate_combos(self.cards, self.level)
        beats = [c for c in combos if can_beat(c, target, self.level)]
        non_bomb = [c for c in beats if not _is_bomb(c)]
        pool = non_bomb or beats
        if not pool:
            return None
        return min(pool, key=lambda c: (c.main_value, len(c.cards)))

    # ---------------- 工具 ----------------
    def _count(self, rank):
        return sum(1 for c in self.cards if c.rank == rank)

    def _pairs(self):
        cnt = Counter(c.rank for c in self.cards)
        return [r for r, n in cnt.items() if n >= 2 and r not in ("大王", "小王")]

    def _mk_single(self, card):
        c = parse_combo([card], self.level)
        return c

    def _mk_pair(self, r):
        two = [c for c in self.cards if c.rank == r][:2]
        return parse_combo(two, self.level)


def play_game(level_rank="2", ai_seats=("bottom",), ai_strategy="full",
              seed=None, log=False):
    """打一局。返回名次列表 [(seat, rank)]，rank=1 头游..4 末游。

    ai_seats: 使用 ai_strategy 策略的座位；其余座位用 simple 基线。
    seed: 固定随机种子（同一 seed = 同一发牌，用于 A/B 对比）。
    """
    if seed is not None:
        random.seed(seed)
    hands = deal_hands(4, level_rank)
    players = {}
    for i, seat in enumerate(SEATS):
        strat = ai_strategy if seat in ai_seats else "simple"
        players[seat] = Player(seat, hands[i], strategy=strat, level_rank=level_rank)

    order = list(SEATS)
    current = random.choice(order)          # 随机首发
    target = None                            # 当前要压的牌型
    last_player = None                       # 最后出牌者（获得牌权）
    passes = 0
    ranks = {}                               # seat -> rank
    next_rank = 1
    turn_log = []
    guard = 0

    while len(ranks) < 4 and guard < 1000:
        guard += 1
        seat = current
        p = players[seat]
        if seat in ranks:
            current = order[(order.index(seat) + 1) % 4]
            continue
        # 全局状态（供 full 策略感知）
        state = _build_state(players)
        combo = p.choose_play(target, state)[0]
        if combo is None:
            passes += 1
            turn_log.append((seat, "PASS"))
            if passes >= 3:
                # 三家过 → 最后出牌者领出
                current = last_player
                target = None
                passes = 0
            else:
                current = order[(order.index(seat) + 1) % 4]
            continue
        # 出牌
        p.remove(combo)
        passes = 0
        last_player = seat
        target = combo
        turn_log.append((seat, combo.to_short_str(level_rank)))
        if not p.cards:
            ranks[seat] = next_rank
            next_rank += 1
            # 出完牌：若都 PASS 则队友接风（简化：直接下家）
            if len(ranks) == 1:
                # 接风：队友优先
                current = PARTNER[seat]
                target = None
                passes = 0
            else:
                current = order[(order.index(seat) + 1) % 4]
            continue
        current = order[(order.index(seat) + 1) % 4]

    if log:
        print("\n".join(f"  {s} {c}" for s, c in turn_log[:40]))
    return ranks


def _build_state(players):
    """从牌局状态推算全局感知参数：对手剩余/潜炸 + 队友剩余/下家剩余。"""
    state = {}
    lefts = []
    for seat in ("left", "right"):
        lefts.append(len(players[seat].cards))
    if lefts:
        state["opp_min_left"] = max(1, min(lefts))
    # 对手手里同点 ≥4 = 潜在炸弹
    opp_cards = []
    for seat in ("left", "right"):
        opp_cards += players[seat].cards
    cnt = Counter(c.rank for c in opp_cards)
    state["opp_bombs"] = {r for r, n in cnt.items() if n >= 4 and r not in ("大王", "小王")}
    # 队友配合（2026-08-24）：队友剩余（送牌）/ 下家剩余（防喂）
    state["partner_left"] = len(players["top"].cards)
    state["next_left"] = len(players["right"].cards)
    return state


def run_sim(n_games=50, level_rank="2", ai_seats=("bottom",), seed=42, verbose=False):
    """跑 n 局，统计我方（bottom）队伍胜率与名次分布。"""
    rng = random.Random(seed)
    stats = Counter()       # (bottom_rank, top_rank) 组合
    team_win = 0            # bottom 队伍得分局数
    total = 0
    t0 = time.time()
    for i in range(n_games):
        ranks = play_game(level_rank, ai_seats=ai_seats, seed=rng.randrange(10**9))
        b = ranks.get("bottom", 4)
        t = ranks.get("top", 4)
        stats[(b, t)] += 1
        total += 1
        # 队伍得分：头游+二游=双上(胜)，头游+三游=单上(小胜)
        if b == 1 or t == 1:
            team_win += 1
    dt = time.time() - t0
    b1 = sum(v for (b, _t), v in stats.items() if b == 1)
    b2 = sum(v for (b, _t), v in stats.items() if b == 2)
    double = stats.get((1, 2), 0) + stats.get((2, 1), 0)
    print(f"\n=== 模拟 {n_games} 局（级牌={level_rank}，我方策略={ai_seats}）耗时 {dt:.1f}s ===")
    print(f"我方队伍胜局（头游在手）: {team_win}/{total} = {team_win/total*100:.1f}%")
    print(f"我方头游: {b1} 局 ({b1/total*100:.1f}%)  二游: {b2} 局 ({b2/total*100:.1f}%)")
    print(f"双上(头游+二游): {double} 局 ({double/total*100:.1f}%)")
    print("名次组合分布:", dict(sorted(stats.items())))
    return stats


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--games", type=int, default=50)
    ap.add_argument("--level", default="2")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--ai", choices=["full", "simple"], default="full",
                    help="我方策略：full=gd_strategy 完整 / simple=刚够压过基线")
    ap.add_argument("--all-ai", action="store_true", help="四家都用 gd_strategy")
    args = ap.parse_args()
    ai = ("bottom", "top", "left", "right") if args.all_ai else ("bottom",)
    if args.ai == "simple":
        # 我方用 simple 基线：临时改 Player 策略
        _orig = Player.__init__
        def _init(self, seat, cards, strategy="simple", level_rank="2"):
            _orig(self, seat, cards, "simple", level_rank)
        Player.__init__ = _init
    run_sim(args.games, args.level, ai_seats=ai, seed=args.seed)
