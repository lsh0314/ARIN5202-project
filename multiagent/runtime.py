"""Consistent CLI output for Windows consoles, redirected logs and subprocesses."""
import sys


def configure_utf8_stdio():
    # Do not change stdin: interactive terminals and callers own input decoding.
    # Test streams such as StringIO need no encoding and have no reconfigure().
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, 'reconfigure', None)
        if reconfigure is not None and getattr(stream, 'encoding', None) != 'utf-8':
            reconfigure(encoding='utf-8')
