import numpy as np

from livetrans.audio import Mixer


def samples(value, count):
    return np.full(count, value, dtype=np.float32)


def mixer(*active):
    m = Mixer(block_size=4, max_lag=8)
    m.set_active(active)
    return m


def test_single_source_passes_through_in_blocks():
    m = mixer("mic")
    m.put("mic", samples(0.5, 9))
    blocks = m.read(timeout=0)
    assert len(blocks) == 2
    assert all(np.all(b == 0.5) for b in blocks)


def test_two_sources_are_added_together():
    m = mixer("mic", "system")
    m.put("mic", samples(0.25, 4))
    assert m.read(timeout=0) == []
    m.put("system", samples(0.5, 4))
    assert np.all(m.read(timeout=0)[0] == 0.75)


def test_mix_is_clipped():
    m = mixer("mic", "system")
    m.put("mic", samples(0.9, 4))
    m.put("system", samples(0.9, 4))
    assert np.all(m.read(timeout=0)[0] == 1.0)


def test_silent_source_does_not_hold_up_the_other():
    m = mixer("mic", "system")
    m.put("mic", samples(0.5, 11))
    assert m.read(timeout=0) == []  # still within the allowed lag
    m.put("mic", samples(0.5, 1))
    blocks = m.read(timeout=0)
    assert len(blocks) == 1 and np.all(blocks[0] == 0.5)


def test_audio_from_an_inactive_source_is_dropped():
    m = mixer("mic")
    m.put("system", samples(0.5, 8))
    assert m.read(timeout=0) == []


def test_nothing_active_reads_nothing():
    m = mixer()
    assert m.read(timeout=0) == []


def test_finished_only_after_end_and_drained():
    m = mixer("file")
    m.put("file", samples(0.5, 4))
    m.end()
    assert not m.finished()
    m.read(timeout=0)
    assert m.finished()
