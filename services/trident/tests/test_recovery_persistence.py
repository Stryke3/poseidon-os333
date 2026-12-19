"""Synthetic archive-repair tests. No actual documents or connections."""
import base64
import hashlib
import json
import sys
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import document_recovery as recovery


ORG = '00000000-0000-0000-0000-000000000001'
RAW = b'%PDF-synthetic'
DIGEST = hashlib.sha256(RAW).hexdigest()
INPUT = dict(filename='sample.pdf', sha256=DIGEST, content_base64=base64.b64encode(RAW).decode(),
             provenance={'file_id': 'archive-id', 'url': 'ignored'})


def candidate(key='first', **metadata):
    return dict(source_key=key, source_revision='r1', case_id=key,
                item={'filename': 'sample.pdf', 'size': len(RAW), 'org_id': ORG, **metadata},
                case_record={'org_id': ORG, 'patient_name': 'Synthetic Example', 'dob': '2000-01-02'})


class ArchiveTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.files = [candidate()]
        self.writes = []
        self.current = True
        self.text = 'Synthetic Example DOB 01/02/2000 E06\00076 L0650\ud800'
        self.known = False

    @asynccontextmanager
    async def transaction(self):
        yield

    async def rows(self, conn, sql, params=()):
        if 'WITH files' in sql:
            self.assertEqual(params[-1], ORG)
            self.assertIn("status='MISSING_CONTENT'", sql)
            return self.files
        if 'FOR UPDATE' in sql:
            return [{'source_key': params[0]}] if self.current else []
        if 'AS present' in sql:
            self.assertEqual(params, (ORG, DIGEST))
            return [{'present': self.known}]
        self.assertIn('pg_advisory_xact_lock', sql)
        return []

    async def execute(self, conn, sql, params):
        self.writes.append((sql, params))
        return 1

    async def run_repair(self, **changes):
        async def exists(*args):
            return True

        async def parse(*args):
            return dict(status='EXTRACTED', text=self.text, page_count=1, extracted_pages=1, ocr_pages=0,
                        details={'x\0': ['safe\udfff']})
        with patch.multiple(recovery, rows=self.rows, execute=self.execute,
                            table_exists=exists, _extract_input=parse):
            return await recovery.recover_archive_copy(self, ORG, {**INPUT, **changes})

    async def test_derivatives_are_clean_and_source_is_unchanged(self):
        result = await self.run_repair()
        self.assertEqual(result['recovered'], 1)
        self.assertEqual(result['sha256'], DIGEST)
        self.assertEqual(self.writes[0][1][1:3], (DIGEST, RAW))
        self.assertEqual(json.loads(self.writes[0][1][-1]), {'file_id': 'archive-id'})
        row = self.writes[2][1]
        self.assertNotIn('\0', row[1])
        self.assertEqual(row[5], ['L0650'])
        self.assertEqual(json.loads(row[6])['x '], ['safe '])
        self.assertEqual(self.writes[-1][1][0], 'document_repair:' + ORG)

    async def test_reject_invalid_provenance_partial_pin_and_stale_receipt(self):
        for changes in ({'source_key': 'first'}, {'filename': 'sam\0ple.pdf'},
                        {'provenance': {'file_id': 'broken\ud800'}}):
            with self.assertRaises(ValueError):
                await self.run_repair(**changes)
        self.current = False
        self.assertEqual((await self.run_repair())['recovered'], 0)
        self.assertFalse(self.writes)

    async def test_duplicate_links_conflicting_hashes_and_scope_are_held(self):
        for files in ([candidate(), candidate()], [candidate(size='invalid')],
                      [candidate(sha256=DIGEST, metadata={'source_sha256': 'mismatch'})],
                      [candidate(org_id='different', sha256=DIGEST)]):
            self.files = files
            self.assertEqual((await self.run_repair())['recovered'], 0)
        self.assertFalse(self.writes)

    async def test_ambiguous_cases_and_pinned_revision(self):
        self.files = [candidate(), candidate('second')]
        self.assertEqual((await self.run_repair())['recovered'], 0)
        self.assertEqual((await self.run_repair(source_key='second', source_revision='old'))['recovered'], 0)
        self.assertFalse(self.writes)
        result = await self.run_repair(source_key='second', source_revision='r1')
        self.assertEqual(result['source_keys'], ['second'])

    async def test_service_date_or_ambiguous_dob_cannot_validate_identity(self):
        for suffix in ('service 01/02/2000', 'DOB 01/02/00', 'DOB 01/02/2000 DOB 02/02/2000'):
            self.text = 'Synthetic Example ' + suffix
            self.assertEqual((await self.run_repair())['recovered'], 0)
        self.assertFalse(self.writes)
        self.files = [candidate(sha256=DIGEST)]
        self.assertEqual((await self.run_repair())['recovered'], 1)
        self.assertEqual(self.writes[1][1][-1], 'EXACT_SOURCE_HASH')

    async def test_unlinked_staging_requires_prior_same_org_digest(self):
        self.files = [{**candidate('pending_stage'), 'case_record': None}]
        self.assertEqual((await self.run_repair())['recovered'], 0)
        self.known = True
        self.assertEqual((await self.run_repair())['recovered'], 1)
        self.assertEqual(self.writes[1][1][-1], 'SAME_CONTENT_SHA256_IN_ORGANIZATION_NO_CASE_ASSERTION')
