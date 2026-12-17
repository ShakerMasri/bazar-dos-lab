"""Unit tests for the round-robin balancer. No running services are needed."""
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "frontend"))
from load_balancer import RoundRobin


def test_replicas_take_turns():
    balancer = RoundRobin("http://a, http://b/")
    chosen = [balancer.order()[0] for _ in range(4)]
    assert chosen == ["http://a", "http://b", "http://a", "http://b"]


def test_other_replica_is_the_fallback():
    balancer = RoundRobin("http://a,http://b")
    assert balancer.order() == ["http://a", "http://b"]
    assert balancer.order() == ["http://b", "http://a"]


def test_works_with_a_single_replica():
    balancer = RoundRobin("http://a")
    assert [balancer.order() for _ in range(3)] == [["http://a"]] * 3


def test_empty_list_is_rejected():
    with pytest.raises(ValueError):
        RoundRobin("")


def test_even_split_with_concurrent_requests():
    balancer = RoundRobin("http://a,http://b")
    with ThreadPoolExecutor(max_workers=16) as pool:
        chosen = list(pool.map(lambda _: balancer.order()[0], range(1000)))
    assert Counter(chosen) == {"http://a": 500, "http://b": 500}
