"""Readable UTF-8 spans shared by Git blobs and prepared files."""
import codecs
import io
import re


_GAP = re.compile(r'[\x00-\x08\x0e-\x1f\x7f\udc80-\udcff]+')
_BOUNDARY = re.compile(r'\n|' + _GAP.pattern)


def scan_stream(stream, visit=None, *, binary=False, digest=None, length=None):
    """Visit (text, line number, intact line); return binary classification and the byte count."""
    decoder = io.IncrementalNewlineDecoder(codecs.getincrementaldecoder('utf-8')('surrogateescape'), True)
    at_start, intact, number, pending = True, True, 1, []
    size = 0
    while True:
        amount = 128 * 1024 if length is None else min(128 * 1024, length - size)
        block = stream.read(amount)
        size += len(block)
        if digest is not None:
            digest.update(block)
        if visit is not None or not binary:
            text = decoder.decode(block, final=not block)
            if at_start and text:
                text = text.removeprefix('\ufeff')
                at_start = False
            if visit is None:
                binary = bool(_GAP.search(text))
            else:
                start = 0
                for boundary in _BOUNDARY.finditer(text):
                    if boundary.start() > start:
                        pending.append(text[start:boundary.start()])
                    newline = text[boundary.start()] == '\n'
                    if pending:
                        visit(''.join(pending), number, intact and newline)
                        pending.clear()
                    if newline:
                        number += 1
                    else:
                        binary = True
                    intact = newline
                    start = boundary.end()
                if start < len(text):
                    pending.append(text[start:])
        if not block:
            break
    if pending:
        visit(''.join(pending), number, intact)
    return binary, size
