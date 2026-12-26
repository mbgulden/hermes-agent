#!/usr/bin/env python3
"""P1a runtime wiring fixture tests (t_1c3aefab).

Proves:
1. spawn_decision rejects at cap
2. SingleInstance flock rejects second holder
3. stagnation_tripped trips at 25 no-progress turns
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from hermes_cli.p1a_worker_guard import spawn_decision, SingleInstance, stagnation_tripped

def test_spawn_decision():
    """spawn_decision returns False at cap, True below."""
    ok, why = spawn_decision(5, cap=6)
    assert ok, f"Expected spawn at 5 < 6, got: {why}"
    
    ok, why = spawn_decision(6, cap=6)
    assert not ok, f"Expected reject at 6 >= 6, got: {why}"
    
    ok, why = spawn_decision(10, cap=6)
    assert not ok, f"Expected reject at 10 >= 6, got: {why}"
    print("✓ spawn_decision: cap enforcement works")

def test_single_instance_flock():
    """SingleInstance flock rejects second holder."""
    with tempfile.TemporaryDirectory() as tmpdir:
        lock_path = Path(tmpdir) / "test.lock"
        
        # First holder succeeds
        lock1 = SingleInstance(lock_path)
        assert lock1.acquire(), "First holder should acquire"
        
        # Second holder is rejected
        lock2 = SingleInstance(lock_path)
        assert not lock2.acquire(), "Second holder should be rejected"
        
        # Release first, second can now acquire
        lock1.release()
        assert lock2.acquire(), "After release, second holder should acquire"
        
        lock2.release()
    print("✓ SingleInstance: second-holder rejection works")

def test_stagnation_tripped():
    """stagnation_tripped trips at 25 no-progress turns, hard cap 90."""
    # Progressing: turn 40, last progress at 35 (5 turns since progress)
    tripped, why = stagnation_tripped(40, 35, no_progress_limit=25)
    assert not tripped, f"Should not trip at 5 turns since progress, got: {why}"
    
    # Stagnant: turn 40, last progress at 10 (30 turns since progress)
    tripped, why = stagnation_tripped(40, 10, no_progress_limit=25)
    assert tripped, f"Should trip at 30 turns since progress, got: {why}"
    
    # Hard cap: turn 90
    tripped, why = stagnation_tripped(90, 80, no_progress_limit=25)
    assert tripped, f"Should trip at hard cap 90, got: {why}"
    
    # Edge: turn 35, last progress at 10 (exactly 25 turns)
    tripped, why = stagnation_tripped(35, 10, no_progress_limit=25)
    assert tripped, f"Should trip at exactly 25 turns, got: {why}"
    
    print("✓ stagnation_tripped: breaker works")

if __name__ == "__main__":
    test_spawn_decision()
    test_single_instance_flock()
    test_stagnation_tripped()
    print("\n✓ All P1a guard fixtures pass")