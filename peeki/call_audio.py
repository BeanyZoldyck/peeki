"""Narrow aiortc Opus guard until upstream handles empty/rejected packets.

An empty PyAV packet flushes a decoder; the next packet then raises EOF.
Install before connecting Relay so its audio worker uses the guarded method.
Never modify installed dependency files or swallow unrelated worker errors.
"""

import logging

import av
from aiortc.codecs.opus import OpusDecoder

log = logging.getLogger("peeki.calls.audio")


def install_opus_guard():
    if getattr(OpusDecoder.decode, "_peeki_guard", False):
        return
    original = OpusDecoder.decode

    def decode(self, encoded_frame):
        if not encoded_frame.data:
            # Silence/no payload is not the end of this live audio stream.
            return []
        try:
            return original(self, encoded_frame)
        except av.error.InvalidDataError:
            # One malformed network packet must not terminate the worker.
            log.warning("Discarded invalid incoming Opus packet")
            return []
        except av.error.EOFError:
            log.warning("Reset incoming Opus decoder after unexpected EOF")
            OpusDecoder.__init__(self)
            try:
                return original(self, encoded_frame)
            except (av.error.EOFError, av.error.InvalidDataError):
                log.warning("Discarded incoming Opus packet after decoder reset")
                return []

    decode._peeki_guard = True
    OpusDecoder.decode = decode
