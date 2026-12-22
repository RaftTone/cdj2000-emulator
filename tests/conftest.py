import pytest


@pytest.fixture(autouse=True)
def _no_parent_watch(request, monkeypatch):
    # Many launcher tests stub time.sleep; the parent-poll thread would then
    # spin and record its poll as a launcher sleep. The watchdog's own test
    # needs the real behaviour.
    if request.module.__name__.rsplit('.', 1)[-1] != 'test_orphan_watchdog':
        monkeypatch.setenv('CDJ_NO_PARENT_WATCH', '1')


@pytest.fixture
def replay_toolchain():
    """Skips a test that runs tools.cdj_dsp.replay where the GNU header or the compiler it builds with is missing."""
    from test_dsp_replay import _require_replay_toolchain
    _require_replay_toolchain()
