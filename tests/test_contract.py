import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import csv_sentry as app


class ContractTests(unittest.TestCase):
    def setUp(self):
        self.rules = app.read_schema("examples/orders.json")

    def check(self, text):
        return [(d.line, d.code) for d in app.validate(io.StringIO(text), self.rules)]

    def test_streaming_multiline(self):
        self.rules["allow_extra"] = True
        text = ('order;placed;amount;state;note\nA-123;2020-02-29;20;paid;"a\nb"\n'
                '\n A-123 ;2021-02-29;-2;x;\n')
        self.assertEqual(self.check(text), [(5, "unique"), (5, "type"), (5, "min"), (5, "enum")])

    def test_duplicate_header(self):
        self.assertEqual(self.check("a; a \n"), [(1, "header")])

    def test_header_mismatch(self):
        self.assertEqual(self.check("order;placed;amount;note\n"), [(1, "missing"), (1, "extra")])

    def test_parse_and_row_length(self):
        self.assertEqual(self.check('order;placed;amount;state\n1;2\n"abc\n'),
                         [(2, "width"), (3, "parse")])

    def test_decimal_range(self):
        self.assertEqual(self.check("order;placed;amount;state\nA-122;2024-01-02;50000.00000000001;open\n"),
                         [(2, "max")])

    def test_non_finite_and_exponent(self):
        for text in ("NaN", "inf", "1e5", "0x40"):
            self.assertTrue(list(app.errors(text, {"type": "number"})))

    def test_optional_empty_and_integer(self):
        schema = {"columns": {"x": {"unique": True, "type": "integer"}}}
        self.assertEqual([x.line for x in app.validate(io.StringIO('x\n""\n""\n1.1\n-3\n'), schema)], [4])

    def test_bad_contracts(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp, "schema.json")
            for spec in ('{"typo":false}', '{"type":"date","min":2}', '{"pattern":true}',
                         '{"enum":[]}', '{"type":"date","type":"string"}', '[]'):
                file.write_text('{"columns":{"a":' + spec + '}}')
                with self.assertRaises(ValueError):
                    app.read_schema(file)

    def test_exit_and_jsonl(self):
        with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(app.main(["examples/orders.json", "examples/orders.csv"]), 0)
            self.assertEqual(app.main(["examples/orders.json", "examples/rejected.csv", "--jsonl"]), 1)
            self.assertEqual(app.main(["examples/orders.json", "examples/absent.csv"]), 2)
        findings = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual([x["code"] for x in findings], ["unique", "type", "min", "required", "enum"])
        self.assertNotIn("A-179", out.getvalue())

    def test_unicode_diagnostic_and_bom(self):
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp, 'items.csv')
            spec_path = Path(tmp, 'items.json')
            csv_path.write_text('Артикул,Имя\nxx,вещь\n', encoding='utf-8-sig')
            spec_path.write_text('{"columns":{"Имя":{},"Артикул":{"pattern":"[0-9]+"}}}', encoding='utf-8')
            with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()) as out:
                self.assertEqual(app.main([spec_path.as_posix(), csv_path.as_posix()]), 1)
            self.assertIn("'Артикул' [pattern]", out.getvalue())
