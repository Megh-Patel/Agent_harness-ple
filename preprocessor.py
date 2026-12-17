"""Inventory authorized local task files; preserve source coordinates. Python 3.10+."""
import argparse, csv, hashlib, json, os, tempfile, importlib.util, shutil, sys
from pathlib import Path


def save(path, data):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile('w', dir=path.parent, delete=False, encoding='utf-8') as f:
        tmp = Path(f.name)
        try:
            json.dump(data, f, ensure_ascii=False, indent=2, allow_nan=False, default=str)
        except Exception:
            tmp.unlink(missing_ok=True); raise
    os.replace(tmp, path)


def records(path):
    ext = path.suffix.lower()
    if ext == '.csv' or ext == '.tsv':
        with path.open(encoding='utf-8-sig', newline='') as f:
            sample = f.read(8192); f.seek(0)
            try: dialect = csv.Sniffer().sniff(sample, delimiters=',;\t|')
            except csv.Error: dialect = 'excel-tab' if ext == '.tsv' else 'excel'
            for i, row in enumerate(csv.reader(f, dialect), 1):
                yield {'location': {'record': i}, 'value': row}
    elif ext == '.json':
        def walk(v, pointer=''):
            if isinstance(v, dict) and v:
                for k, x in v.items(): yield from walk(x, pointer+'/'+k.replace('~','~0').replace('/','~1'))
            elif isinstance(v, list) and v:
                for i, x in enumerate(v): yield from walk(x, pointer+'/'+str(i))
            else: yield {'location': {'pointer': pointer}, 'value': v}
        yield from walk(json.loads(path.read_text(encoding='utf-8-sig')))
    elif ext in {'.txt','.md','.log','.xml','.html','.yaml','.yml'}:
        with path.open(encoding='utf-8-sig') as f:
            for i, line in enumerate(f, 1): yield {'location': {'line': i}, 'value': line.rstrip('\r\n')}
    elif ext == '.xlsx':
        import openpyxl
        wb = openpyxl.load_workbook(path, read_only=True, data_only=False)
        try:
            for sheet in wb:
                for row in sheet.iter_rows():
                    for cell in row:
                        if cell.value is not None:
                            yield {'location': {'sheet': sheet.title, 'cell': cell.coordinate}, 'value': cell.value}
        finally: wb.close()
    elif ext == '.pdf':
        import fitz
        with fitz.open(path) as doc:
            for i, page in enumerate(doc, 1):
                yield {'location': {'page': i}, 'value': page.get_text(), 'note': 'Text only; inspect layout, images and tables separately.'}
    elif ext == '.docx':
        from docx import Document
        doc = Document(path)
        for i,p in enumerate(doc.paragraphs,1): yield {'location': {'paragraph': i}, 'value': p.text}
        for i,t in enumerate(doc.tables,1):
            for j,row in enumerate(t.rows,1):
                yield {'location': {'table': i,'row': j}, 'value': [c.text for c in row.cells]}
    else: raise NotImplementedError(ext)


def file_hash(path):
    """Calculate SHA-256 without loading the entire file into memory."""

    digest = hashlib.sha256()

    with Path(path).open("rb") as f:
        for chunk in iter(
            lambda: f.read(1024 * 1024),
            b""
        ):
            digest.update(chunk)

    return digest.hexdigest()


def preprocess(
    root,
    output,
    max_bytes=32 * 1024**2,
    max_records=200000
):
    root, output = Path(root).resolve(), Path(output).resolve()

    if not root.is_dir() or root == output or root.is_relative_to(output):
        raise ValueError(
            'Use an authorized source directory and separate output directory'
        )

    output.mkdir(parents=True, exist_ok=True)

    # Discover available libraries and system commands
    capabilities = discover_capabilities()

    # Save environment capabilities for Pi
    save(output / 'capabilities.json', capabilities)

    inventory = []

    for folder, dirs, files in os.walk(root, followlinks=False):

        dirs[:] = sorted(
            d for d in dirs
            if not (Path(folder) / d).is_symlink()
            and not (Path(folder) / d).resolve().is_relative_to(output)
        )

        for name in sorted(files):
            p = Path(folder) / name

            if (
                p.is_symlink()
                or not p.is_file()
                or p.resolve().is_relative_to(output)
            ):
                continue

            rel = p.relative_to(root).as_posix()
            fid = hashlib.sha256(rel.encode()).hexdigest()[:24]

            entry = {
                'id': fid,
                'path': rel,
                'size': p.stat().st_size,
                'status': 'pending',
                'records': 0
            }

            inventory.append(entry)

            # Preserve source fingerprint before extraction.
            # This includes large and unsupported files.
            try:
                entry['sha256'] = file_hash(p)

            except OSError as e:
                entry.update(
                    status='deferred',
                    reason=f'Source hashing failed: {type(e).__name__}'
                )
                continue

            # Defer large files for adaptive inspection.
            # The source fingerprint is already available.
            if entry['size'] > max_bytes:
                entry.update(
                    status='deferred',
                    reason='size limit; query original with code'
                )
                continue

            dest = output / 'extracted_data' / f'{fid}.jsonl'
            dest.parent.mkdir(exist_ok=True)

            try:
                with dest.open('w', encoding='utf-8') as f:

                    for i, rec in enumerate(records(p)):

                        if i >= max_records:
                            entry.update(
                                status='partial',
                                reason='record limit'
                            )
                            break

                        f.write(
                            json.dumps(
                                rec,
                                ensure_ascii=False,
                                default=str,
                                allow_nan=False
                            ) + '\n'
                        )

                        entry['records'] += 1

                entry['extracted'] = dest.relative_to(output).as_posix()

                # Complex formats may require additional inspection
                if entry['status'] == 'pending':
                    entry['status'] = (
                        'partial'
                        if p.suffix.lower() in {
                            '.pdf', '.docx', '.xlsx'
                        }
                        else 'parsed'
                    )

                if entry['status'] == 'partial' and 'reason' not in entry:
                    entry['reason'] = (
                        'Complex format: layout, embedded objects or '
                        'formula results may require further inspection'
                    )

            except Exception as e:
                dest.unlink(missing_ok=True)

                # Remove references to unsuccessful extraction
                entry.pop('extracted', None)

                entry.update(
                    status='deferred',
                    reason=f'{type(e).__name__}: {e}',
                    records=0
                )

                # Keep the source fingerprint even when
                # extraction fails.

    # Save the complete file inventory
    save(
        output / 'file_inventory.json',
        {
            'root': str(root),
            'files': inventory
        }
    )

    return inventory

def discover_capabilities():
    libraries = {
        "pandas": "Tabular data processing",
        "numpy": "Numerical computations",
        "openpyxl": "Excel parsing",
        "fitz": "PDF text and image extraction",
        "pdfplumber": "PDF table extraction",
        "pypdf": "PDF text extraction",
        "docx": "Word document parsing",
        "pptx": "PowerPoint parsing",
        "PIL": "Image processing",
        "cv2": "Computer vision",
        "pytesseract": "OCR interface",
        "bs4": "HTML parsing",
        "lxml": "XML parsing",
        "scipy": "Scientific computations",
        "duckdb": "Data querying",
        "pyarrow": "Parquet processing",
        "sympy": "Symbolic mathematics"
    }

    commands = [
        "pdftotext",
        "pdftoppm",
        "tesseract",
        "libreoffice",
        "unzip",
        "ffmpeg"
    ]

    return {
        "python_version": sys.version,
        "python_executable": sys.executable,

        "available_libraries": {
            name: description
            for name, description in libraries.items()
            if importlib.util.find_spec(name) is not None
        },

        "unavailable_libraries": [
            name for name in libraries
            if importlib.util.find_spec(name) is None
        ],

        "available_commands": {
            cmd: shutil.which(cmd)
            for cmd in commands
            if shutil.which(cmd) is not None
        }
    }

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('root'); p.add_argument('output'); p.add_argument('--max-bytes',type=int,default=32*1024**2); p.add_argument('--max-records',type=int,default=200000)
    a=p.parse_args(); print(f'Inventoried {len(preprocess(a.root,a.output,a.max_bytes,a.max_records))} files')
