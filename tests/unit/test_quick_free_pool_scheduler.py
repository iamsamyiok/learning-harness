"""
test_free_pool_scheduler.py
===========================
针对 free_pool_scheduler.py 的 unittest 测试套件。

覆盖点：
  1. 硬约束过滤：强度不达标、额度不足
  2. 限速令牌桶：耗尽后拒绝，随时间补充后恢复
  3. 额度重置：到达重置时间后恢复满额
  4. 熔断与半开恢复：连续失败触发熔断 -> 冷却到期进入半开 -> 试探成功恢复关闭
  5. 成功率/延迟影响排序：历史表现更好的渠道评分更高从而被优先选中
  6. 冷启动探索：UCB 奖励项让尝试次数少的新渠道有机会战胜"分数更高"的老渠道
  7. 失败转移：排除已尝试过的渠道，依次尝试下一个
  8. 无可用渠道时返回结构化失败原因
  9. 并发安全：多线程下不超发额度、不超过并发上限
  10. 确定性：相同种子 + 相同调用序列 => 相同选择结果
"""

from __future__ import annotations

import threading
import unittest
from concurrent.futures import ThreadPoolExecutor

from learning_harness.harness.quick_free_pool_scheduler import (
    Channel,
    CircuitState,
    FailureReason,
    FreePoolScheduler,
    Request,
    ScoreWeights,
)


def make_clock(start: float = 0.0):
    state = {"t": start}

    def now_fn() -> float:
        return state["t"]

    return state, now_fn


class TestHardFilters(unittest.TestCase):
    def test_insufficient_strength_is_filtered(self) -> None:
        _, now_fn = make_clock()
        ch = Channel(
            id="c1", name="C1", strength=50.0, quota_total=100.0, rpm_limit=60.0, concurrency_limit=5
        )
        sched = FreePoolScheduler([ch], now_fn=now_fn, seed=1)
        req = Request(id="r1", estimated_cost=1.0, min_strength=80.0)

        res = sched.select_channel(req)

        self.assertFalse(res.ok)
        self.assertEqual(res.per_channel_reasons["c1"], FailureReason.INSUFFICIENT_STRENGTH)

    def test_insufficient_quota_is_filtered(self) -> None:
        _, now_fn = make_clock()
        ch = Channel(
            id="c1", name="C1", strength=90.0, quota_total=5.0, rpm_limit=60.0, concurrency_limit=5
        )
        sched = FreePoolScheduler([ch], now_fn=now_fn, seed=1)
        req = Request(id="r1", estimated_cost=10.0, min_strength=0.0)

        res = sched.select_channel(req)

        self.assertFalse(res.ok)
        self.assertEqual(res.per_channel_reasons["c1"], FailureReason.INSUFFICIENT_QUOTA)


class TestTokenBucketRateLimit(unittest.TestCase):
    def test_rate_limit_blocks_then_refills_over_time(self) -> None:
        clock, now_fn = make_clock(start=0.0)
        # rpm_limit=2 => 桶容量2，补充速率 2/60 tokens/秒
        ch = Channel(
            id="c1", name="C1", strength=90.0, quota_total=1000.0, rpm_limit=2.0, concurrency_limit=10
        )
        sched = FreePoolScheduler([ch], now_fn=now_fn, seed=1)
        req = Request(id="r1", estimated_cost=1.0)

        r1 = sched.select_channel(req, now=clock["t"])
        self.assertTrue(r1.ok)
        sched.complete("c1", req, True, 0.5, now=clock["t"])

        r2 = sched.select_channel(req, now=clock["t"])
        self.assertTrue(r2.ok)
        sched.complete("c1", req, True, 0.5, now=clock["t"])

        # 两个令牌都已耗尽，立即再次请求应被限速拒绝
        r3 = sched.select_channel(req, now=clock["t"])
        self.assertFalse(r3.ok)
        self.assertEqual(r3.per_channel_reasons["c1"], FailureReason.RATE_LIMITED)

        # 推进 30 秒 => 补充 2/60*30 = 1 个令牌，应可再次成功
        clock["t"] += 30.0
        r4 = sched.select_channel(req, now=clock["t"])
        self.assertTrue(r4.ok)


class TestQuotaReset(unittest.TestCase):
    def test_quota_resets_after_interval(self) -> None:
        clock, now_fn = make_clock(start=0.0)
        ch = Channel(
            id="c1",
            name="C1",
            strength=90.0,
            quota_total=10.0,
            rpm_limit=1000.0,
            concurrency_limit=10,
            quota_reset_interval=100.0,
        )
        sched = FreePoolScheduler([ch], now_fn=now_fn, seed=1)
        req_big = Request(id="r1", estimated_cost=10.0)

        r1 = sched.select_channel(req_big, now=clock["t"])
        self.assertTrue(r1.ok)
        sched.complete("c1", req_big, True, 0.1, now=clock["t"])

        # 额度已耗尽
        r2 = sched.select_channel(req_big, now=clock["t"])
        self.assertFalse(r2.ok)
        self.assertEqual(r2.per_channel_reasons["c1"], FailureReason.INSUFFICIENT_QUOTA)
        self.assertIsNotNone(r2.earliest_retry_at)

        # 推进到重置时间之后
        clock["t"] = 101.0
        r3 = sched.select_channel(req_big, now=clock["t"])
        self.assertTrue(r3.ok)
        self.assertEqual(ch.quota_remaining, 0.0)  # 刚重置为10，又被这次选择扣掉10


class TestCircuitBreaker(unittest.TestCase):
    def test_opens_after_consecutive_failures_and_recovers_via_half_open(self) -> None:
        clock, now_fn = make_clock(start=0.0)
        ch = Channel(
            id="c1",
            name="C1",
            strength=90.0,
            quota_total=1000.0,
            rpm_limit=1000.0,
            concurrency_limit=10,
            circuit_fail_threshold=2,
            circuit_base_cooldown=10.0,
        )
        sched = FreePoolScheduler([ch], now_fn=now_fn, seed=1)
        req = Request(id="r1", estimated_cost=1.0)

        # 第一次失败
        r1 = sched.select_channel(req, now=clock["t"])
        self.assertTrue(r1.ok)
        sched.complete("c1", req, False, 1.0, now=clock["t"])
        self.assertEqual(ch.circuit_state, CircuitState.CLOSED)

        # 第二次失败 => 达到阈值，触发熔断
        r2 = sched.select_channel(req, now=clock["t"])
        self.assertTrue(r2.ok)
        sched.complete("c1", req, False, 1.0, now=clock["t"])
        self.assertEqual(ch.circuit_state, CircuitState.OPEN)

        # 熔断期间应被拒绝
        r3 = sched.select_channel(req, now=clock["t"])
        self.assertFalse(r3.ok)
        self.assertEqual(r3.per_channel_reasons["c1"], FailureReason.CIRCUIT_OPEN)

        # 推进到冷却结束之后 => 进入半开，允许试探
        clock["t"] = ch.open_until + 0.1
        r4 = sched.select_channel(req, now=clock["t"])
        self.assertTrue(r4.ok)
        self.assertEqual(ch.circuit_state, CircuitState.HALF_OPEN)

        # 试探成功 => 恢复关闭
        sched.complete("c1", req, True, 0.3, now=clock["t"])
        self.assertEqual(ch.circuit_state, CircuitState.CLOSED)
        self.assertEqual(ch.consecutive_failures, 0)

    def test_half_open_trial_failure_reopens_with_backoff(self) -> None:
        clock, now_fn = make_clock(start=0.0)
        ch = Channel(
            id="c1",
            name="C1",
            strength=90.0,
            quota_total=1000.0,
            rpm_limit=1000.0,
            concurrency_limit=10,
            circuit_fail_threshold=2,
            circuit_base_cooldown=10.0,
        )
        sched = FreePoolScheduler([ch], now_fn=now_fn, seed=1)
        req = Request(id="r1", estimated_cost=1.0)

        for _ in range(2):
            r = sched.select_channel(req, now=clock["t"])
            sched.complete("c1", req, False, 1.0, now=clock["t"])
        self.assertEqual(ch.circuit_state, CircuitState.OPEN)
        first_open_until = ch.open_until

        clock["t"] = first_open_until + 0.1
        r = sched.select_channel(req, now=clock["t"])
        self.assertTrue(r.ok)
        self.assertEqual(ch.circuit_state, CircuitState.HALF_OPEN)

        # 半开试探失败 => 重新打开，且冷却时间应变长（指数退避）
        sched.complete("c1", req, False, 1.0, now=clock["t"])
        self.assertEqual(ch.circuit_state, CircuitState.OPEN)
        second_cooldown = ch.open_until - clock["t"]
        self.assertGreater(second_cooldown, 10.0)


class TestRankingBySuccessAndLatency(unittest.TestCase):
    def test_better_success_and_latency_is_preferred(self) -> None:
        _, now_fn = make_clock()
        ch_good = Channel(
            id="good", name="Good", strength=80.0, quota_total=100.0, rpm_limit=60.0, concurrency_limit=5
        )
        ch_bad = Channel(
            id="bad", name="Bad", strength=80.0, quota_total=100.0, rpm_limit=60.0, concurrency_limit=5
        )
        # 人为设置历史表现差异（白盒测试，直接操纵运行时状态）
        ch_good.success_ewma = 0.95
        ch_good.beta_alpha = 95.0
        ch_good.beta_beta = 5.0
        ch_good.latency_ewma = 0.2
        ch_good.total_attempts = 50

        ch_bad.success_ewma = 0.30
        ch_bad.beta_alpha = 3.0
        ch_bad.beta_beta = 7.0
        ch_bad.latency_ewma = 3.0
        ch_bad.total_attempts = 50

        weights = ScoreWeights(ucb_c=0.0, epsilon=0.0)  # 关闭探索，纯按分数排序
        sched = FreePoolScheduler([ch_good, ch_bad], weights=weights, now_fn=now_fn, seed=1)
        sched._global_attempts = 100

        req = Request(id="r1", estimated_cost=1.0)
        res = sched.select_channel(req)

        self.assertTrue(res.ok)
        self.assertEqual(res.channel_id, "good")


class TestColdStartExploration(unittest.TestCase):
    def test_ucb_bonus_lets_new_channel_win_over_established_channel(self) -> None:
        _, now_fn = make_clock()
        established = Channel(
            id="established",
            name="Established",
            strength=80.0,
            quota_total=1000.0,
            rpm_limit=60.0,
            concurrency_limit=10,
        )
        established.success_ewma = 0.75
        established.beta_alpha = 750.0
        established.beta_beta = 250.0
        established.latency_ewma = 1.0
        established.total_attempts = 1000

        new_channel = Channel(
            id="new", name="New", strength=80.0, quota_total=1000.0, rpm_limit=60.0, concurrency_limit=10
        )
        # 新渠道零历史：success_ewma/beta 为默认先验(0.5)，total_attempts=0

        # 关闭 epsilon 随机探索，只观察 UCB 奖励的确定性效果；调大 ucb_c 使冷启动奖励显著
        weights = ScoreWeights(ucb_c=5.0, epsilon=0.0)
        sched = FreePoolScheduler([established, new_channel], weights=weights, now_fn=now_fn, seed=1)
        sched._global_attempts = 1000

        req = Request(id="r1", estimated_cost=1.0)
        res = sched.select_channel(req)

        self.assertTrue(res.ok)
        self.assertEqual(res.channel_id, "new")

        # 对照：把 ucb_c 设为 0 时，established 应该凭借更高基础分获胜
        established2 = Channel(
            id="established", name="Established", strength=80.0, quota_total=1000.0, rpm_limit=60.0,
            concurrency_limit=10,
        )
        established2.success_ewma = 0.75
        established2.beta_alpha = 750.0
        established2.beta_beta = 250.0
        established2.latency_ewma = 1.0
        established2.total_attempts = 1000
        new_channel2 = Channel(
            id="new", name="New", strength=80.0, quota_total=1000.0, rpm_limit=60.0, concurrency_limit=10
        )
        weights_no_explore = ScoreWeights(ucb_c=0.0, epsilon=0.0)
        sched2 = FreePoolScheduler([established2, new_channel2], weights=weights_no_explore, now_fn=now_fn, seed=1)
        sched2._global_attempts = 1000
        res2 = sched2.select_channel(req)
        self.assertEqual(res2.channel_id, "established")


class TestFailoverExcludesTriedChannels(unittest.TestCase):
    def test_failover_moves_to_next_channel_after_failure(self) -> None:
        _, now_fn = make_clock()
        c1 = Channel(id="c1", name="C1", strength=95.0, quota_total=100.0, rpm_limit=60.0, concurrency_limit=5)
        c2 = Channel(id="c2", name="C2", strength=50.0, quota_total=100.0, rpm_limit=60.0, concurrency_limit=5)
        weights = ScoreWeights(epsilon=0.0)
        sched = FreePoolScheduler([c1, c2], weights=weights, now_fn=now_fn, seed=1)
        req = Request(id="r1", estimated_cost=1.0)

        attempted_channels = []

        def executor(ch, request, now):
            attempted_channels.append(ch.id)
            if ch.id == "c1":
                return False, 1.0  # c1 总是失败
            return True, 0.5  # c2 成功

        result = sched.run_with_failover(req, executor, now=0.0)

        self.assertTrue(result.ok)
        self.assertEqual(result.channel_id, "c2")
        self.assertEqual(attempted_channels, ["c1", "c2"])  # 未重复尝试 c1


class TestNoChannelAvailable(unittest.TestCase):
    def test_returns_structured_reason_when_all_channels_fail_hard_filters(self) -> None:
        _, now_fn = make_clock()
        ch = Channel(
            id="c1",
            name="C1",
            strength=90.0,
            quota_total=5.0,
            rpm_limit=60.0,
            concurrency_limit=5,
            quota_reset_interval=50.0,
        )
        sched = FreePoolScheduler([ch], now_fn=now_fn, seed=1)
        req = Request(id="r1", estimated_cost=10.0)  # 超过额度

        res = sched.select_channel(req, now=0.0)

        self.assertFalse(res.ok)
        self.assertEqual(res.reason, FailureReason.INSUFFICIENT_QUOTA)
        self.assertEqual(res.per_channel_reasons["c1"], FailureReason.INSUFFICIENT_QUOTA)
        self.assertIsNotNone(res.earliest_retry_at)


class TestConcurrencySafety(unittest.TestCase):
    def test_concurrency_limit_not_exceeded_under_threads(self) -> None:
        _, now_fn = make_clock()
        ch = Channel(
            id="c1", name="C1", strength=90.0, quota_total=10000.0, rpm_limit=10000.0, concurrency_limit=3
        )
        sched = FreePoolScheduler([ch], now_fn=now_fn, seed=1)

        results = []
        lock = threading.Lock()

        def worker(i: int) -> None:
            req = Request(id=f"r{i}", estimated_cost=1.0)
            r = sched.select_channel(req)
            with lock:
                results.append(r.ok)

        with ThreadPoolExecutor(max_workers=20) as pool:
            list(pool.map(worker, range(20)))

        ok_count = sum(1 for ok in results if ok)
        self.assertEqual(ok_count, 3)  # 不超过并发上限
        self.assertEqual(ch.inflight, 3)

    def test_quota_not_overspent_under_threads(self) -> None:
        _, now_fn = make_clock()
        ch = Channel(
            id="c1", name="C1", strength=90.0, quota_total=5.0, rpm_limit=10000.0, concurrency_limit=1000
        )
        sched = FreePoolScheduler([ch], now_fn=now_fn, seed=1)

        results = []
        lock = threading.Lock()

        def worker(i: int) -> None:
            req = Request(id=f"r{i}", estimated_cost=1.0)
            r = sched.select_channel(req)
            with lock:
                results.append(r.ok)

        with ThreadPoolExecutor(max_workers=20) as pool:
            list(pool.map(worker, range(20)))

        ok_count = sum(1 for ok in results if ok)
        self.assertEqual(ok_count, 5)  # 总额度 5，不应超发
        self.assertGreaterEqual(ch.quota_remaining, 0.0)


class TestDeterminism(unittest.TestCase):
    def test_same_seed_produces_same_selection_sequence(self) -> None:
        def run_sequence(seed: int):
            _, now_fn = make_clock()
            channels = [
                Channel(id="a", name="A", strength=70.0, quota_total=100.0, rpm_limit=60.0, concurrency_limit=5),
                Channel(id="b", name="B", strength=72.0, quota_total=100.0, rpm_limit=60.0, concurrency_limit=5),
                Channel(id="c", name="C", strength=68.0, quota_total=100.0, rpm_limit=60.0, concurrency_limit=5),
            ]
            weights = ScoreWeights(epsilon=0.3, ucb_c=0.5)  # 有随机探索成分
            sched = FreePoolScheduler(channels, weights=weights, now_fn=now_fn, seed=seed)
            chosen_sequence = []
            for i in range(15):
                req = Request(id=f"r{i}", estimated_cost=1.0)
                res = sched.select_channel(req)
                if res.ok:
                    chosen_sequence.append(res.channel_id)
                    sched.complete(res.channel_id, req, True, 0.5)
                else:
                    chosen_sequence.append(None)
            return chosen_sequence

        seq1 = run_sequence(123)
        seq2 = run_sequence(123)
        seq3 = run_sequence(999)

        self.assertEqual(seq1, seq2)  # 同种子 => 同结果
        # 不同种子大概率产生不同序列（非强制相等，仅作合理性检查；若恰好相同也不算失败）
        self.assertIsInstance(seq3, list)


if __name__ == "__main__":
    unittest.main(verbosity=2)
