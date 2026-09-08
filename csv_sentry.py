"""Validate delimited files against a small, strict JSON contract."""

import argparse
import csv
import json
import re
import sys
from dataclasses import asdict, dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path


@dataclass(frozen=True)
class Finding:
    line: int
    column: str
    code: str
    message: str


def object_no_duplicates(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate schema key: {key}")
        obj[key] = value
    return obj


def check_keys(obj, allowed, label):
    if not isinstance(obj, dict):
        raise ValueError(f"{label} must be an object")
    extra = set(obj) - set(allowed)
    if extra:
        raise ValueError(f"{label}: unknown options {sorted(extra)}")


def read_schema(path):
    schema = json.loads(Path(path).read_text(encoding="utf-8-sig"),
                        parse_float=Decimal, object_pairs_hook=object_no_duplicates)
    check_keys(schema, {"delimiter", "allow_extra", "columns"}, "schema")
    delim = schema.get("delimiter", ",")
    if not isinstance(delim, str) or len(delim) != 1 or delim in '"\r\n\0':
        raise ValueError("invalid delimiter")
    if not isinstance(schema.get("allow_extra", False), bool):
        raise ValueError("allow_extra must be boolean")
    cols = schema.get("columns")
    if not isinstance(cols, dict) or not cols:
        raise ValueError("expected a non-empty columns object")
    for name, rules in cols.items():
        if not name or name.strip() != name:
            raise ValueError("provide an unpadded column name")
        check_keys(rules, {"type", "required", "unique", "min", "max",
                           "pattern", "enum"}, name)
        kind = rules.get("type", "string")
        if kind not in ("string", "integer", "number", "date"):
            raise ValueError(f"{name}: unknown type")
        for flag in ("required", "unique"):
            if flag in rules and not isinstance(rules[flag], bool):
                raise ValueError(f"{name}: {flag} must be boolean")
        for key in ("min", "max"):
            if key in rules and (kind not in ("integer", "number") or
                                 type(rules[key]) not in (int, Decimal)):
                raise ValueError(f"{name}: {key} needs numeric bounds and type")
        if "min" in rules and "max" in rules and rules["min"] > rules["max"]:
            raise ValueError(f"{name}: invalid range")
        if "pattern" in rules:
            if not isinstance(rules["pattern"], str):
                raise ValueError(f"{name}: pattern must be a string")
            rules["pattern"] = re.compile(rules["pattern"])
        if "enum" in rules:
            options = rules["enum"]
            if (not isinstance(options, list) or not options or
                    not all(isinstance(s, str) and s and s.strip() == s for s in options)):
                raise ValueError(f"{name}: enum needs non-empty unpadded strings")
            rules["enum"] = set(options)
    return schema


def errors(text, rules):
    kind = rules.get("type", "string")
    if kind in ("integer", "number"):
        number = r"[+-]?[0-9]+" if kind == "integer" else r"[+-]?[0-9]+(?:\.[0-9]+)?"
        if not re.fullmatch(number, text):
            yield "type", f"expected {kind}"
            return
        value = Decimal(text)
        if "min" in rules and value < rules["min"]:
            yield "min", f"min is {rules['min']}"
        if "max" in rules and value > rules["max"]:
            yield "max", f"max is {rules['max']}"
    if kind == "date":
        try:
            if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
                raise ValueError
            date.fromisoformat(text)
        except ValueError:
            yield "type", "expected a valid YYYY-MM-DD date"
            return
    if "pattern" in rules and not rules["pattern"].fullmatch(text):
        yield "pattern", "does not match pattern"
    if "enum" in rules and text not in rules["enum"]:
        yield "enum", "not in allowed values"


def validate(stream, schema):
    """Yield diagnostics without retaining whole rows or exposing their contents."""
    reader = csv.reader(stream, delimiter=schema.get("delimiter", ","), strict=True)
    cols = schema["columns"]
    seen = {name: {} for name, rules in cols.items() if rules.get("unique")}
    try:
        names = [s.strip() for s in next(reader, [])]
        if not names or "" in names or len(names) != len(set(names)):
            yield Finding(1, "*", "header", "empty or duplicate column name")
            return
        missing = [name for name in cols if name not in names]
        for name in missing:
            yield Finding(1, name, "missing", "column absent")
        if not schema.get("allow_extra"):
            for name in names:
                if name not in cols:
                    yield Finding(1, name, "extra", "unexpected column")
        if missing:
            return
        while True:
            line = reader.line_num + 1
            row = next(reader, None)
            if row is None:
                break
            if not row:
                continue
            if len(row) != len(names):
                yield Finding(line, "*", "width", f"expected {len(names)} cells, got {len(row)}")
                continue
            for name, raw in zip(names, row):
                if name not in cols:
                    continue
                rules = cols[name]
                text = raw.strip()
                if not text:
                    if rules.get("required"):
                        yield Finding(line, name, "required", "empty value")
                    continue
                if name in seen:
                    first = seen[name].setdefault(text, line)
                    if first != line:
                        yield Finding(line, name, "unique", f"first seen on line {first}")
                for code, message in errors(text, rules):
                    yield Finding(line, name, code, message)
    except csv.Error as exc:
        yield Finding(reader.line_num or 1, "*", "parse", str(exc))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("schema", type=Path)
    parser.add_argument("file", type=Path)
    parser.add_argument("--jsonl", action="store_true", help="one JSON object per finding")
    args = parser.parse_args(argv)
    count = 0
    try:
        schema = read_schema(args.schema)
        with args.file.open(encoding="utf-8-sig", newline="") as stream:
            for finding in validate(stream, schema):
                count += 1
                if args.jsonl:
                    print(json.dumps(asdict(finding), ensure_ascii=False))
                else:
                    print(f"{finding.line}:{finding.column!r} [{finding.code}] {finding.message}")
    except (OSError, ValueError, re.error, InvalidOperation, OverflowError) as exc:
        print(f"csv-sentry: {exc}", file=sys.stderr)
        return 2
    print(f"{count} finding(s)", file=sys.stderr)
    return int(count > 0)


if __name__ == "__main__":
    raise SystemExit(main())
