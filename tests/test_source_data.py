import csv
from pathlib import Path
import unittest

DATA = Path(__file__).resolve().parents[1] / "data"

TABLES = {
    'calendars': ('calendar_id source grade first last exception_day exception_type issued_at version', 'calendar_id'),
    'trips': ('trip_id household source grade candidates channel departure destination state rooms entries recorded_at', 'trip_id'),
    'links': ('link_id earlier later relation recorded_at', 'link_id'),
    'coverage': ('channel source departure status', 'channel source departure'),
    'route_status': ('source destination departure pressure reason', 'source destination departure'),
    'claims': ('claim_id destination sources first last claim_type reported_count status issued_at', 'claim_id'),
}


class SourceDataTests(unittest.TestCase):
    def load(self, name):
        fields, _ = TABLES[name]
        with (DATA / (name + ".csv")).open(encoding="utf-8", newline="") as handle:
            contents = csv.DictReader(handle)
            self.assertEqual(contents.fieldnames, fields.split())
            records = list(contents)
        self.assertTrue(records)
        self.assertTrue(all(None not in row and None not in row.values() for row in records))
        return records

    def test_format_and_record_keys(self):
        for name, (_, key) in TABLES.items():
            with self.subTest(table=name):
                records = self.load(name)
                values = [tuple(row[field] for field in key.split()) for row in records]
                self.assertTrue(all(all(value) for value in values))
                self.assertEqual(len(values), len(set(values)))

    def test_related_source_records(self):
        rows = {name: self.load(name) for name in TABLES}
        self.assertGreaterEqual(len({r["departure"] for r in rows["trips"]}), 35)
        self.assertEqual({"equivalent", "possible"}, {r["relation"] for r in rows["links"]})
        ids = {r["trip_id"] for r in rows["trips"]}
        self.assertTrue(all(r["earlier"] in ids and r["later"] in ids for r in rows["links"]))
        self.assertTrue(any(r["pressure"] == "binding" for r in rows["route_status"]))
        self.assertTrue(any(r["status"] == "issued" for r in rows["claims"]))
