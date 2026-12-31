"""V5: inventory authorized files once; parse selected sources on demand.

Python 3.10+. Optional XLSX support requires openpyxl in the task environment.
No model calls, dependency installs, or scanning outside the supplied root.
"""
import argparse
import csv
import hashlib
import importlib.util
import json
import math
import os
import shutil
import sys
import tempfile
from pathlib import Path

DEFAULT_MAX_BYTES = 32 * 1024**2
DEFAULT_MAX_RECORDS = 200_000
SHOW_MAX_CHARS = 24_000
TEXT_EXTENSIONS = {'.txt', '.md', '.log', '.xml', '.html', '.yaml', '.yml'}
PARSERS = {
    '.csv': 'csv', '.tsv': 'csv', '.json': 'json',
    '.xlsx': 'xlsx', '.xlsm': 'xlsx',
    **{ext: 'text' for ext in TEXT_EXTENSIONS},
}


def save(path, data):
    """Atomic JSON write; retain the previous file if serialization fails."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(
            'w', dir=path.parent, delete=False, encoding='utf-8'
        ) as f:
            tmp = Path(f.name)
            json.dump(data, f, ensure_ascii=False, indent=2,
                      allow_nan=False, default=str)
        os.replace(tmp, path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def file_hash(path):
    """Stream SHA-256; do not load the entire source into memory."""
    digest = hashlib.sha256()
    with Path(path).open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def json_value(value):
    """Use the same JSON-compatible values during extraction and verification."""
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError('Non-finite numeric cell or JSON value')
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, list):
        return [json_value(v) for v in value]
    if isinstance(value, dict):
        return {k: json_value(v) for k, v in value.items()}
    # Dates, times, etc. from spreadsheet cells.
    return str(value)


def records(path):
    """Yield stable coordinates and source values, not model interpretations.

    CSV/TSV records are one-based logical rows (including the header).
    CSV column indexes inside the row value are zero-based.
    XLSX cell values are raw cell contents; formulas are NOT evaluated.
    JSON locations use RFC 6901 JSON pointers.
    """
    path = Path(path)
    ext = path.suffix.lower()

    if ext in {'.csv', '.tsv'}:
        with path.open(encoding='utf-8-sig', newline='') as f:
            if ext == '.tsv':
                dialect = 'excel-tab'
            else:
                sample = f.read(8192)
                f.seek(0)
                try:
                    dialect = csv.Sniffer().sniff(sample, delimiters=',;\t|')
                except csv.Error:
                    dialect = 'excel'
            reader = csv.reader(f, dialect)
            for i, row in enumerate(reader, 1):
                yield {'location': {'record': i}, 'value': row}

    elif ext == '.json':
        def walk(v, pointer=''):
            if isinstance(v, dict) and v:
                for k, x in v.items():
                    token = k.replace('~', '~0').replace('/', '~1')
                    yield from walk(x, pointer + '/' + token)
            elif isinstance(v, list) and v:
                for i, x in enumerate(v):
                    yield from walk(x, pointer + '/' + str(i))
            else:
                yield {'location': {'pointer': pointer}, 'value': json_value(v)}
        yield from walk(json.loads(path.read_text(encoding='utf-8-sig')))

    elif ext in TEXT_EXTENSIONS:
        with path.open(encoding='utf-8-sig') as f:
            for i, line in enumerate(f, 1):
                yield {'location': {'line': i}, 'value': line.rstrip('\r\n')}

    elif ext in {'.xlsx', '.xlsm'}:
        import openpyxl
        wb = openpyxl.load_workbook(path, read_only=True, data_only=False)
        try:
            for sheet in wb:
                for row in sheet.iter_rows():
                    for cell in row:
                        if cell.value is None:
                            continue
                        rec = {
                            'location': {'sheet': sheet.title, 'cell': cell.coordinate},
                            'value': json_value(cell.value),
                        }
                        if cell.data_type == 'f':
                            rec['note'] = 'Formula expression; result not evaluated by parser.'
                        yield rec
        finally:
            wb.close()

    else:
        raise NotImplementedError(f'Custom inspection required for {ext or "unknown format"}')


def discover_capabilities():
    libraries = {
        'pandas': 'Tabular data processing',
        'numpy': 'Numerical computations',
        'openpyxl': 'Excel parsing',
        'fitz': 'PDF text and image extraction',
        'pdfplumber': 'PDF table extraction',
        'pypdf': 'PDF text extraction',
        'docx': 'Word document parsing',
        'pptx': 'PowerPoint parsing',
        'PIL': 'Image processing',
        'cv2': 'Computer vision',
        'pytesseract': 'OCR interface',
        'bs4': 'HTML parsing',
        'lxml': 'XML parsing',
        'scipy': 'Scientific computations',
        'duckdb': 'Data querying',
        'pyarrow': 'Parquet processing',
        'sympy': 'Symbolic mathematics',
    }
    commands = [
        'pdftotext', 'pdftoppm', 'tesseract', 'libreoffice', 'unzip', 'ffmpeg',
    ]
    available = {}
    for name, description in libraries.items():
        try:
            if importlib.util.find_spec(name) is not None:
                available[name] = description
        except (ImportError, ValueError, AttributeError):
            pass

    return {
        'python_version': sys.version,
        'python_executable': sys.executable,
        'available_libraries': available,
        'unavailable_libraries': [name for name in libraries if name not in available],
        'available_commands': {
            cmd: found for cmd in commands if (found := shutil.which(cmd)) is not None
        },
    }


def _limits(max_bytes, max_records):
    if (type(max_bytes) is not int or max_bytes <= 0 or
            type(max_records) is not int or max_records <= 0):
        raise ValueError('Parsing limits must be positive integers')


def _id(rel):
    return hashlib.sha256(rel.encode('utf-8')).hexdigest()[:24]


def preprocess(root, output, max_bytes=DEFAULT_MAX_BYTES,
               max_records=DEFAULT_MAX_RECORDS):
    """Create a metadata-only inventory and capability report.

    This intentionally does not parse or hash every source. Only parse() or
    fingerprint() touches selected file contents. The controller owns this
    inventory; individual parse calls do not rewrite it.
    """
    _limits(max_bytes, max_records)
    root, output = Path(root).resolve(), Path(output).resolve()
    if not root.is_dir() or root == output or root.is_relative_to(output):
        raise ValueError('Use an authorized source directory and separate output directory')
    output.mkdir(parents=True, exist_ok=True)
    capabilities = discover_capabilities()
    save(output / 'capabilities.json', capabilities)

    inventory = []

    def walk_error(e):
        raise e

    for folder, dirs, files in os.walk(root, followlinks=False, onerror=walk_error):
        dirs[:] = sorted(
            d for d in dirs
            if not (Path(folder) / d).is_symlink()
            and not (Path(folder) / d).resolve().is_relative_to(output)
        )
        for name in sorted(files):
            p = Path(folder) / name
            if p.is_symlink() or not p.is_file() or p.resolve().is_relative_to(output):
                continue
            stat = p.stat()
            rel = p.relative_to(root).as_posix()
            ext = p.suffix.lower()
            parser = PARSERS.get(ext)
            entry = {
                'id': _id(rel), 'path': rel, 'size': stat.st_size,
                'extension': ext, 'parser': parser,
                'mtime_ns': stat.st_mtime_ns, 'ctime_ns': stat.st_ctime_ns,
                'status': 'unparsed', 'records': 0, 'sha256': None,
            }
            if parser is None:
                entry.update(status='deferred', reason='Complex or unsupported format; inspect with task-local code')
            elif parser == 'xlsx' and 'openpyxl' not in capabilities['available_libraries']:
                entry.update(status='deferred', reason='openpyxl unavailable; use available inspection tools')
            elif stat.st_size > max_bytes:
                entry.update(status='deferred', reason='Size limit; inspect selectively with code')
            inventory.append(entry)

    save(output / 'file_inventory.json', {
        'version': 2,
        'root': str(root),
        'limits': {'max_bytes': max_bytes, 'max_records': max_records},
        'files': inventory,
    })
    return inventory


def load_inventory(output):
    output = Path(output).resolve()
    inv = json.loads((output / 'file_inventory.json').read_text(encoding='utf-8'))
    if inv.get('version') != 2 or not isinstance(inv.get('files'), list):
        raise ValueError('Expected V5 file inventory; run inventory first')
    root = Path(inv['root'])
    if not root.is_absolute() or not root.is_dir():
        raise ValueError('Invalid source root')
    _limits(inv['limits']['max_bytes'], inv['limits']['max_records'])
    return inv


def resolve_source(output, file_id):
    """Resolve only an inventoried regular file; reject path traversal/links."""
    inv = load_inventory(output)
    found = [f for f in inv['files'] if f['id'] == file_id]
    if len(found) != 1:
        raise ValueError('Unknown or duplicate inventory file ID')
    entry = found[0]
    relative = Path(entry['path'])
    if relative.is_absolute() or '..' in relative.parts or _id(relative.as_posix()) != file_id:
        raise ValueError('Invalid inventory source path')
    root = Path(inv['root']).resolve()
    source = root / relative
    if source.resolve() != source or not source.is_file():
        raise ValueError('Source missing, not a regular file, or uses a symlink')
    if not source.is_relative_to(root) or source.is_relative_to(Path(output).resolve()):
        raise ValueError('Source is outside the authorized inventory')
    return source, entry


def fingerprint(output, file_id):
    """Record the source identity before custom inspection, including PDFs."""
    source, entry = resolve_source(output, file_id)
    before = source.stat()
    digest = file_hash(source)
    after = source.stat()
    if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
        after.st_size, after.st_mtime_ns, after.st_ctime_ns
    ):
        raise ValueError('Source changed while hashing')
    # Do not silently accept a source changed since initial discovery.
    if (entry['size'], entry['mtime_ns'], entry['ctime_ns']) != (
        after.st_size, after.st_mtime_ns, after.st_ctime_ns
    ):
        raise ValueError('Source changed since inventory; controller must review')
    return {
        'file_id': file_id, 'path': str(source), 'size': after.st_size,
        'sha256': digest,
    }


def _paths(output, file_id):
    if not isinstance(file_id, str) or len(file_id) != 24 or any(
        c not in '0123456789abcdef' for c in file_id
    ):
        raise ValueError('Invalid inventory file ID')
    output = Path(output).resolve()
    dest_dir = output / 'extracted_data'
    if dest_dir.is_symlink():
        raise ValueError('Extraction directory must not be a symlink')
    dest_dir.mkdir(exist_ok=True)
    return dest_dir / f'{file_id}.jsonl', dest_dir / f'{file_id}.meta.json'


def parse(output, file_id, max_bytes=None, max_records=None):
    """Extract one supported source; return a small summary, not its contents."""
    output = Path(output).resolve()
    inv = load_inventory(output)
    max_bytes = inv['limits']['max_bytes'] if max_bytes is None else max_bytes
    max_records = inv['limits']['max_records'] if max_records is None else max_records
    _limits(max_bytes, max_records)
    source, entry = resolve_source(output, file_id)
    identity = {
        'file_id': file_id, 'path': str(source), 'size': source.stat().st_size,
    }
    parser = PARSERS.get(source.suffix.lower())
    if parser is None:
        return {**identity, 'status': 'deferred', 'records': 0,
                'reason': 'Custom inspection required; fingerprint the original first'}
    if identity['size'] > max_bytes:
        return {**identity, 'status': 'deferred', 'records': 0,
                'reason': 'Size limit; inspect selectively with task-local code'}

    # Fingerprinting is lazy, but mandatory before automatic extraction.
    identity = fingerprint(output, file_id)
    dest, meta = _paths(output, file_id)
    if dest.is_file() and not dest.is_symlink() and meta.is_file() and not meta.is_symlink():
        try:
            cached = json.loads(meta.read_text(encoding='utf-8'))
            if (cached['file_id'] == file_id and cached['sha256'] == identity['sha256']
                    and cached['max_records'] == max_records
                    and cached['extracted_sha256'] == file_hash(dest)):
                return {**cached, 'cached': True}
        except (OSError, ValueError, KeyError, TypeError):
            pass

    status, count, tmp = 'parsed', 0, None
    try:
        with tempfile.NamedTemporaryFile(
            'w', dir=dest.parent, delete=False, encoding='utf-8'
        ) as f:
            tmp = Path(f.name)
            for rec in records(source):
                if count >= max_records:
                    status = 'partial'
                    break
                f.write(json.dumps(rec, ensure_ascii=False, allow_nan=False) + '\n')
                count += 1

        # Ensure extraction and recorded fingerprint refer to the same source.
        if fingerprint(output, file_id)['sha256'] != identity['sha256']:
            raise ValueError('Source changed during extraction')
        result = {
            **identity, 'parser': parser, 'status': status, 'records': count,
            'max_records': max_records,
            'extracted': dest.relative_to(output).as_posix(),
            'extracted_sha256': file_hash(tmp),
        }
        if status == 'partial':
            result['reason'] = 'Record limit; inspect more of original if necessary'
        if parser == 'xlsx':
            result['note'] = 'Cell contents only; formulas, cached results, layout and hidden rows need contextual review.'
        os.replace(tmp, dest)
        save(meta, result)
        return {**result, 'cached': False}
    except Exception as exc:
        # Preserve old successful snapshots; never return them as current data
        # after a failed parse. The consumer must check this status.
        return {**identity, 'status': 'deferred', 'records': 0,
                'reason': f'{type(exc).__name__}: {exc}'}
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def show(output, file_id, start=1, limit=30, sheet=None):
    """Read a bounded window of an existing extraction (one-based position).

    JSONL position is a display offset; each record's location is the source
    coordinate to persist in project state. The optional sheet filter applies
    before the position offset.
    """
    if type(start) is not int or start < 1 or type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError('Use start >= 1 and 1 <= limit <= 200')
    source, entry = resolve_source(output, file_id)
    stat = source.stat()
    if (entry['size'], entry['mtime_ns'], entry['ctime_ns']) != (
            stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns):
        raise ValueError('Source changed since inventory; controller must review')
    dest, meta = _paths(output, file_id)
    if dest.is_symlink() or meta.is_symlink():
        raise ValueError('Invalid extraction path')
    if not dest.is_file() or not meta.is_file():
        raise ValueError('File not parsed; run parse first')
    metadata = json.loads(meta.read_text(encoding='utf-8'))
    if metadata['file_id'] != file_id:
        raise ValueError('Invalid extraction metadata')
    # Verification always goes back to original sources. Show does not
    # re-hash large sources or extracted data on every small query.
    selected, position, truncated, chars = [], 0, False, 0
    with dest.open(encoding='utf-8') as f:
        for line in f:
            rec = json.loads(line)
            if sheet is not None and rec['location'].get('sheet') != sheet:
                continue
            position += 1
            if position < start:
                continue
            if len(selected) >= limit:
                truncated = True
                break
            encoded = json.dumps(rec, ensure_ascii=False, allow_nan=False)
            if chars + len(encoded) > SHOW_MAX_CHARS:
                if selected:
                    truncated = True
                    break
                # Oversized single record: show its coordinate and preview,
                # clearly distinguish this from an exact value.
                rec = {
                    'location': rec['location'],
                    'value_preview': encoded[:SHOW_MAX_CHARS // 2],
                    'value_truncated': True,
                    'note': 'Inspect the exact value with targeted code before recording a fact.',
                }
                encoded = json.dumps(rec, ensure_ascii=False)
            selected.append(rec)
            chars += len(encoded)
    return {
        'file_id': file_id, 'sha256': metadata['sha256'],
        'extraction_status': metadata['status'],
        'start': start, 'records': selected, 'has_more': truncated,
        'next_start': start + len(selected) if truncated else None,
    }


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    # Preserve the old ROOT OUTPUT invocation, now with inventory-only behavior.
    if argv and argv[0] not in {'inventory', 'parse', 'fingerprint', 'show', '-h', '--help'}:
        argv.insert(0, 'inventory')
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='command', required=True)

    inv = sub.add_parser('inventory', help='List files without extracting contents')
    inv.add_argument('root')
    inv.add_argument('output')
    inv.add_argument('--max-bytes', type=int, default=DEFAULT_MAX_BYTES)
    inv.add_argument('--max-records', type=int, default=DEFAULT_MAX_RECORDS)

    ext = sub.add_parser('parse', help='Extract one file by its inventory ID')
    ext.add_argument('output')
    ext.add_argument('file_id')
    ext.add_argument('--max-bytes', type=int)
    ext.add_argument('--max-records', type=int)

    fp = sub.add_parser('fingerprint', help='Hash one original before custom inspection')
    fp.add_argument('output')
    fp.add_argument('file_id')

    preview = sub.add_parser('show', help='Display a small extraction window')
    preview.add_argument('output')
    preview.add_argument('file_id')
    preview.add_argument('--start', type=int, default=1)
    preview.add_argument('--limit', type=int, default=30)
    preview.add_argument('--sheet')

    a = p.parse_args(argv)
    if a.command == 'inventory':
        files = preprocess(a.root, a.output, a.max_bytes, a.max_records)
        result = {'files': len(files), 'inventory': 'file_inventory.json',
                  'capabilities': 'capabilities.json'}
    elif a.command == 'parse':
        result = parse(a.output, a.file_id, a.max_bytes, a.max_records)
    elif a.command == 'fingerprint':
        result = fingerprint(a.output, a.file_id)
    else:
        result = show(a.output, a.file_id, a.start, a.limit, a.sheet)
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    return 1 if a.command == 'parse' and result['status'] == 'deferred' else 0


if __name__ == '__main__':
    raise SystemExit(main())
