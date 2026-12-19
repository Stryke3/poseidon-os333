"""Synthetic worker regressions. No model, network, or live database required."""
import base64
import hashlib
import json
import sys
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import document_learning as worker
from psycopg import DataError, OperationalError


class Batch:
    def __init__(self, *inputs):
        self.queue = [dict(source_key=str(i), attempts=0, source_table='order_documents',
                           mime_type='text/plain') for i in range(len(inputs))]
        self.inputs = inputs
        self.depth = 0
        self.rollbacks = []
        self.writes = {}
        self.fail = {}

    @asynccontextmanager
    async def transaction(self):
        self.depth += 1
        before = self.writes.copy()
        try:
            yield
        except BaseException:
            self.rollbacks.append(self.depth)
            self.writes = before
            raise
        finally:
            self.depth -= 1

    async def rows(self, conn, sql, params=()):
        if 'advisory_xact_lock' in sql:
            return []
        return [r for r in self.queue if r['source_key'] not in self.writes]

    async def read(self, conn, record):
        return base64.b64encode(self.inputs[int(record['source_key'])]).decode()

    async def execute(self, conn, sql, fields):
        key = fields[-1]
        assert 'attempts=attempts+1' in sql and 'WHERE source_key=%s' in sql
        self.writes[key] = fields
        if self.fail.get(key):
            raise self.fail[key].pop(0)
        return 1

    async def process(self, extractor=None):
        with patch.multiple(worker, rows=self.rows, source_bytes=self.read, execute=self.execute):
            return await worker.process_documents(self, extractor=extractor)


class DocumentPersistence(unittest.IsolatedAsyncioTestCase):
    async def test_nul_does_not_join_codes_or_change_original_digest(self):
        raw = b'E06\x0076\x00L0650'
        batch = Batch(raw, b' \x00\x00\n', b'clean E0676')
        self.assertEqual(await batch.process(), {'processed': 3, 'extracted': 2, 'held': 1})
        first, empty, last = batch.writes.values()
        self.assertEqual(first[1], hashlib.sha256(raw).hexdigest())
        self.assertEqual(first[2], 'E06 76 L0650')
        self.assertEqual(first[6], ['L0650'])
        self.assertEqual((empty[0], empty[4], empty[7]), ('NEEDS_REVIEW', 0, 'NO_READABLE_CONTENT'))
        self.assertEqual(last[6], ['E0676'])
        self.assertEqual((await batch.process())['processed'], 0)

    async def test_surrogates_nested_json_and_literal_escape(self):
        async def extract(*args):
            return {'status': 'EXTRACTED', 'text': 'x\ud800y 🧾', 'error': 'a\0b\udfff',
                    'details': {'a\0': [{'b\ud800': ('c\udfff\0', r'\u0000', 3, None)}]}}
        batch = Batch(b'raw')
        await batch.process(extract)
        row = batch.writes['0']
        self.assertEqual(row[2], 'x y 🧾')
        self.assertEqual(row[7], 'a b ')
        self.assertEqual(json.loads(row[8]), {'a ': [{'b ': ['c  ', r'\u0000', 3, None]}]})

    async def test_unserializable_or_ambiguous_metadata_is_held_once(self):
        responses = iter([{'a\0': 1, 'a ': 2}, {'n': float('nan')}, {'ok': True}])

        async def extract(*args):
            return {'status': 'EXTRACTED', 'text': 'synthetic', 'details': next(responses)}
        batch = Batch(b'a', b'b', b'c')
        self.assertEqual(await batch.process(extract), {'processed': 3, 'extracted': 1, 'held': 2})
        for key in ('0', '1'):
            self.assertEqual(batch.writes[key][7], 'INVALID_EXTRACTION_DATA')
        self.assertEqual(batch.writes['2'][0], 'EXTRACTED')

    async def test_savepoint_rolls_back_only_rejected_document(self):
        batch = Batch(b'first', b'middle', b'last')
        batch.fail['1'] = [DataError('do not store this message')]
        self.assertEqual(await batch.process(), {'processed': 3, 'extracted': 2, 'held': 1})
        self.assertEqual(batch.rollbacks, [2])
        self.assertEqual([r[0] for r in batch.writes.values()], ['EXTRACTED', 'NEEDS_REVIEW', 'EXTRACTED'])
        held = batch.writes['1']
        self.assertEqual(held[1], hashlib.sha256(b'middle').hexdigest())
        self.assertEqual((held[2], held[6], held[7]), ('', [], 'INVALID_EXTRACTION_DATA'))
        self.assertNotIn('do not store', repr(held))
        self.assertEqual((await batch.process())['processed'], 0)

    async def test_disconnect_or_failed_hold_aborts_batch(self):
        for errors in ([OperationalError('offline')], [DataError('invalid'), DataError('hold failed')]):
            batch = Batch(b'first', b'second')
            batch.fail['1'] = errors
            with self.assertRaises(type(errors[-1])):
                await batch.process()
            self.assertEqual(batch.rollbacks, [2, 1])
            self.assertEqual(batch.writes, {})

    async def test_invalid_parser_result_still_uses_bounded_retry(self):
        async def extract(*args):
            return {}
        batch = Batch(b'raw')
        batch.queue[0]['attempts'] = 1
        await batch.process(extract)
        row = batch.writes['0']
        self.assertEqual((row[0], row[7]), ('NEEDS_REVIEW', 'REPEATED_EXTRACTION_FAILURE'))
        self.assertEqual(row[1], hashlib.sha256(b'raw').hexdigest())
