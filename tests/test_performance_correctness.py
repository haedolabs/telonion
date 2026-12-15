"""Correctness invariants for streaming inspection and linear address masking."""
import unittest

from telonion import scan


class AddressMasking(unittest.TestCase):
    def test_transport_distinctions_and_long_fields(self):
        clean = scan.cleaner(None)
        text = 'https://example.invalid/a user@example.invalid:path ordinary@example.invalid'
        self.assertEqual(clean(text), '[address] [address] ordinary@example.invalid')
        long = 'x' * (64 * 1024)
        self.assertEqual(clean(long), long)
        self.assertEqual(clean(long + '\n' + text), long + r'\n[address] [address] ordinary@example.invalid')
        self.assertEqual(scan.cleaner(scan.Words(None, [], []))('safe'), 'safe')
