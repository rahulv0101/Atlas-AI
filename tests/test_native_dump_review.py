from tools.review_native_dumps import classify


def test_secondary_exception_is_not_reported_as_the_timer_root_cause():
    report=classify('(private pdb symbols) python312!dump_frame+0x34 python312!faulthandler_exc_handler+0x169')
    assert report['state']=='fault_while_reporting_another_exception_original_cause_unresolved'
    assert classify('python312!dump_frame python312!faulthandler_thread')['state']=='unresolved'
    assert classify('(private pdb symbols) python312!dump_frame python312!faulthandler_thread')['state']=='confirmed_timer_traceback_fault'
