"""Scheduling contracts only; these do not emulate or assert an ATS DOM."""
from types import SimpleNamespace
from unittest.mock import Mock

from app.external.local_engine.form_engine.write_recovery import WriteRecoveryMixin


def runner(results):
    return SimpleNamespace(
        _check_cancelled=Mock(), page=SimpleNamespace(wait_for_timeout=Mock()),
        _scope=SimpleNamespace(evaluate=Mock()),
        _live_field_matches=Mock(side_effect=results),
    )


def test_committed_write_has_no_extra_wait():
    engine = runner([True])
    assert WriteRecoveryMixin._wait_for_field_commit(engine, SimpleNamespace(kind="tel", key="phone"), "value")
    engine.page.wait_for_timeout.assert_not_called()
    assert engine._live_field_matches.call_count == 1


def test_delayed_commit_is_observed_without_a_second_write():
    engine = runner([False, False, True])
    assert WriteRecoveryMixin._wait_for_field_commit(engine, SimpleNamespace(kind="text", key="city"), "value")
    assert [call.args[0] for call in engine.page.wait_for_timeout.call_args_list] == [100, 200]
    assert engine._scope.evaluate.call_count == 2


def test_uncommitted_write_exhausts_bounded_observations():
    engine = runner([False] * 4)
    assert not WriteRecoveryMixin._wait_for_field_commit(engine, SimpleNamespace(kind="tel", key="phone"), "value")
    assert sum(call.args[0] for call in engine.page.wait_for_timeout.call_args_list) == 650
    assert engine._check_cancelled.call_count == 4
