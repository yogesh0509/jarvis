"""
Tests for tts.py's is_speaking()/interrupt() bookkeeping (the barge-in state machine).
Hermetic: no Piper voice or audio device; only the counting/id/threshold logic.
"""

import pytest

import tts


@pytest.fixture(autouse=True)
def _reset_tts_state():
    tts._speaking_count = 0
    tts._next_utterance_id = 0
    tts._interrupted_up_to_id = 0
    tts._pending_stale_ends = 0
    tts._output_stream = None
    yield
    tts._speaking_count = 0
    tts._next_utterance_id = 0
    tts._interrupted_up_to_id = 0
    tts._pending_stale_ends = 0
    tts._output_stream = None


def test_is_speaking_reflects_the_in_flight_count():
    assert tts.is_speaking() is False
    tts._begin_speaking()
    assert tts.is_speaking() is True
    tts._begin_speaking()
    assert tts.is_speaking() is True  # still true with two overlapping calls in flight
    tts._end_speaking()
    assert tts.is_speaking() is True
    tts._end_speaking()
    assert tts.is_speaking() is False


def test_begin_speaking_returns_increasing_ids():
    first = tts._begin_speaking()
    second = tts._begin_speaking()
    assert second > first


def test_end_speaking_never_goes_negative():
    tts._end_speaking()
    tts._end_speaking()
    assert tts.is_speaking() is False


def test_interrupt_clears_speaking_state():
    tts._begin_speaking()
    tts._begin_speaking()
    assert tts.is_speaking() is True

    tts.interrupt()

    assert tts.is_speaking() is False


def test_interrupt_raises_the_threshold_to_the_latest_issued_id():
    utterance_id = tts._begin_speaking()
    tts.interrupt()
    assert tts._interrupted_up_to_id == utterance_id


def test_a_new_utterance_issued_after_an_interrupt_is_not_itself_interrupted():
    first_id = tts._begin_speaking()
    tts.interrupt()
    assert first_id <= tts._interrupted_up_to_id

    second_id = tts._begin_speaking()
    assert second_id > tts._interrupted_up_to_id


def test_a_backlog_of_already_queued_ids_all_count_as_interrupted():
    # Recording only the latest interrupted id left older still-queued calls unmatched,
    # playing in full. A threshold has no gap: every id issued so far is <= it.
    id_a = tts._begin_speaking()
    id_b = tts._begin_speaking()
    id_c = tts._begin_speaking()

    tts.interrupt()

    assert id_a <= tts._interrupted_up_to_id
    assert id_b <= tts._interrupted_up_to_id
    assert id_c <= tts._interrupted_up_to_id


def test_interrupt_never_touches_the_output_stream_itself():
    # interrupt() must stay pure bookkeeping: abort()/start() from its caller's thread,
    # not the one mid-write() in _speak_now, once wedged the stream permanently.
    calls = []

    class TripwireStream:
        def abort(self):
            calls.append("abort")

        def start(self):
            calls.append("start")

    tts._output_stream = TripwireStream()
    tts._begin_speaking()

    tts.interrupt()

    assert calls == []
    assert tts.is_speaking() is False


def test_a_reply_issued_after_an_interrupt_keeps_its_own_speaking_count():
    """
    interrupt() must not zero _speaking_count: the cut-short calls' stale
    _end_speaking() decrements would land on a newer utterance and
    is_speaking() would read False mid-playback.
    """
    tts._begin_speaking()  # an earcon, in flight
    tts._begin_speaking()  # the spoken reply behind it, in flight
    assert tts.is_speaking() is True

    tts.interrupt()  # push-to-talk barge-in
    assert tts.is_speaking() is False

    # The reply for the command that barge-in was making room for.
    tts._begin_speaking()
    assert tts.is_speaking() is True

    # Only now do the two interrupted workers reach their own finally.
    tts._end_speaking()
    tts._end_speaking()
    assert tts.is_speaking() is True, "a stale finally must not un-mute the listener mid-reply"

    tts._end_speaking()  # the new reply genuinely finishes
    assert tts.is_speaking() is False


def test_stale_end_accounting_nets_out_whatever_order_the_finallys_run_in():
    # Nothing orders an interrupted worker's finally against a newer speak();
    # the accounting must hold either way round, so interleave the other way.
    tts._begin_speaking()
    tts._begin_speaking()
    tts.interrupt()

    tts._end_speaking()  # one stale finally lands first...
    tts._begin_speaking()  # ...then a new utterance starts
    assert tts.is_speaking() is True

    tts._end_speaking()  # the second stale finally
    assert tts.is_speaking() is True

    tts._end_speaking()  # the new utterance finishes
    assert tts.is_speaking() is False


def test_interrupt_is_a_harmless_noop_when_nothing_is_speaking():
    tts.interrupt()
    assert tts.is_speaking() is False
