import threading,time
from unittest.mock import Mock
from atlas_ai.analysis.startup_observation import ClockWarmup


def test_cold_boot_query_cannot_block_compact_status_or_claim_startup_proof():
    release=threading.Event();calls=[]
    def clock():calls.append(1);release.wait(2)
    warmup=ClockWarmup(clock);verify=Mock(return_value={'state':'pending_reboot','verified':False})
    start=time.monotonic();first=warmup.observe('storage',verify)
    assert time.monotonic()-start<.5
    assert first=={'state':'startup_clock_warming','verified':False}
    verify.assert_not_called()
    for i in range(4):assert warmup.observe('storage',verify)['verified'] is False
    release.set();assert warmup.ready.wait(2)
    assert warmup.observe('storage',verify)=={'state':'pending_reboot','verified':False}
    assert len(calls)==1 and verify.call_count==1
