"""Translate Word, Excel, PowerPoint and PDF files in place, keeping their formatting.

Office files are ZIP packages of XML. Text lives in runs (``w:r`` / ``a:r`` / ``x:r``) that each
carry their own formatting, so consecutive runs with identical formatting are translated as one
segment and the translation is written back into the first run of that segment. Bold words,
colours, fonts, tables, images and layout stay exactly where they were.

PDF text is replaced block by block: the original block is redacted (images and drawings are
kept) and the translation is typeset into the same rectangle, shrinking the font when the
translation is longer.
"""
import html
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

LETTER = re.compile(r'[^\W\d_]')

W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
A = 'http://schemas.openxmlformats.org/drawingml/2006/main'
X = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
XML_SPACE = '{http://www.w3.org/XML/1998/namespace}space'

FORMATS = {
    '.docx': 'Word document',
    '.xlsx': 'Excel workbook',
    '.pptx': 'PowerPoint presentation',
    '.pdf': 'PDF document',
}
CONTENT_TYPES = {
    '.docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    '.xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    '.pptx': 'application/vnd.openxmlformats-officedocument.presentationml.presentation',
    '.pdf': 'application/pdf',
}
LEGACY_FORMATS = {'.doc': '.docx', '.xls': '.xlsx', '.ppt': '.pptx'}
MAX_PARTS_BYTES = 200 * 1024 * 1024


class DocumentError(ValueError):
    pass


@dataclass
class Flavor:
    para: str
    run: str
    text: str
    props: str


WORD = Flavor(f'{{{W}}}p', f'{{{W}}}r', f'{{{W}}}t', f'{{{W}}}rPr')
DRAWING = Flavor(f'{{{A}}}p', f'{{{A}}}r', f'{{{A}}}t', f'{{{A}}}rPr')
SHEET = Flavor(f'{{{X}}}si', f'{{{X}}}r', f'{{{X}}}t', f'{{{X}}}rPr')
SHEET_INLINE = Flavor(f'{{{X}}}is', f'{{{X}}}r', f'{{{X}}}t', f'{{{X}}}rPr')

PART_RULES = {
    '.docx': [
        (re.compile(r'^word/(document|header\d*|footer\d*|footnotes|endnotes|comments)\.xml$'), [WORD, DRAWING]),
        (re.compile(r'^word/(charts/chart\d+|diagrams/data\d+)\.xml$'), [DRAWING]),
    ],
    '.pptx': [
        (re.compile(r'^ppt/(slides/slide\d+|notesSlides/notesSlide\d+|diagrams/data\d+|charts/chart\d+)\.xml$'), [DRAWING]),
    ],
    '.xlsx': [
        (re.compile(r'^xl/sharedStrings\.xml$'), [SHEET]),
        (re.compile(r'^xl/worksheets/sheet\d+\.xml$'), [SHEET_INLINE]),
        (re.compile(r'^xl/(drawings/drawing\d+|charts/chart\d+)\.xml$'), [DRAWING]),
    ],
}

# Spell-check attributes would otherwise flag every translated word.
VOLATILE_ATTRS = ('lang', 'altLang', 'dirty', 'err', 'noProof', 'smtClean')


@dataclass
class Segment:
    texts: list
    source: str
    translated: str = ''


@dataclass
class PartWork:
    name: str
    root: object
    segments: list = field(default_factory=list)


def _props_key(run, flavor):
    from lxml import etree

    props = run.find(flavor.props)
    if props is None:
        return b''
    clone = etree.fromstring(etree.tostring(props))
    for element in clone.iter():
        for attr in list(element.attrib):
            if etree.QName(attr).localname in VOLATILE_ATTRS:
                del element.attrib[attr]
        if etree.QName(element).localname in ('lang', 'noProof', 'proofErr'):
            parent = element.getparent()
            if parent is not None:
                parent.remove(element)
    return etree.tostring(clone)


def _own_runs(paragraph, flavor):
    """Runs of this paragraph, skipping those of nested paragraphs (text boxes inside a run)."""
    runs = []
    for run in paragraph.iter(flavor.run):
        parent = run.getparent()
        while parent is not None and parent.tag != flavor.para:
            parent = parent.getparent()
        if parent is paragraph:
            runs.append(run)
    return runs


def _paragraph_segments(paragraph, flavor):
    runs = _own_runs(paragraph, flavor)
    if not runs:
        direct = [t for t in paragraph.findall(flavor.text)]
        groups = [direct] if direct else []
    else:
        groups, current, key = [], [], None
        for run in runs:
            texts = run.findall(flavor.text)
            run_key = _props_key(run, flavor)
            if current and run_key != key:
                groups.append(current)
                current = []
            key = run_key
            current.extend(texts)
        if current:
            groups.append(current)
    segments = []
    for texts in groups:
        source = ''.join(t.text or '' for t in texts)
        if LETTER.search(source):
            segments.append(Segment(texts, source))
    return segments


def _write_segment(segment):
    first, *rest = segment.texts
    first.text = segment.translated
    if segment.translated != segment.translated.strip():
        first.set(XML_SPACE, 'preserve')
    for element in rest:
        element.text = ''


def _office_parts(archive, ext):
    from lxml import etree

    parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True, remove_blank_text=False)
    total = sum(info.file_size for info in archive.infolist())
    if total > MAX_PARTS_BYTES:
        raise DocumentError('The document is too large once unpacked.')
    works = []
    for info in archive.infolist():
        for pattern, flavors in PART_RULES[ext]:
            if not pattern.match(info.filename):
                continue
            root = etree.fromstring(archive.read(info.filename), parser)
            work = PartWork(info.filename, root)
            for flavor in flavors:
                for paragraph in root.iter(flavor.para):
                    work.segments.extend(_paragraph_segments(paragraph, flavor))
            if work.segments:
                works.append(work)
            break
    return works


def _translate_office(source_path, target_path, ext, translate, progress, should_stop):
    from lxml import etree

    try:
        archive = zipfile.ZipFile(source_path)
    except zipfile.BadZipFile as exc:
        raise DocumentError(f'This file is not a valid {FORMATS[ext]}.') from exc
    with archive:
        works = _office_parts(archive, ext)
        segments = [segment for work in works for segment in work.segments]
        if not segments:
            raise DocumentError('No text to translate was found in this document.')
        translations = translate([segment.source for segment in segments], progress, should_stop)
        for segment, translated in zip(segments, translations):
            segment.translated = translated
            _write_segment(segment)
        replaced = {
            work.name: etree.tostring(work.root, xml_declaration=True, encoding='UTF-8', standalone=True)
            for work in works
        }
        with zipfile.ZipFile(target_path, 'w', compression=zipfile.ZIP_DEFLATED) as output:
            for info in archive.infolist():
                data = replaced.get(info.filename)
                if data is None:
                    data = archive.read(info.filename)
                output.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)
    return len(segments)


def _hex_color(value):
    return f'#{int(value) & 0xFFFFFF:06x}'


def _pdf_blocks(page):
    blocks = []
    for block in page.get_text('dict')['blocks']:
        if block.get('type') != 0:
            continue
        lines = [line for line in block['lines'] if tuple(round(v) for v in line.get('dir', (1, 0))) == (1, 0)]
        if not lines:
            continue
        text = ''
        spans = []
        for line in lines:
            line_text = ''.join(span['text'] for span in line['spans']).strip()
            spans.extend(line['spans'])
            if not line_text:
                continue
            if text.endswith('-') and line_text[:1].islower():
                text = text[:-1] + line_text
            else:
                text = f'{text} {line_text}' if text else line_text
        if not LETTER.search(text):
            continue
        main = max(spans, key=lambda span: len(span['text'].strip()))
        font = (main.get('font') or '').lower()
        blocks.append({
            'rect': block['bbox'],
            'text': text,
            'size': main['size'],
            'color': _hex_color(main.get('color', 0)),
            'bold': bool(main.get('flags', 0) & 16) or 'bold' in font,
            'italic': bool(main.get('flags', 0) & 2) or 'italic' in font or 'oblique' in font,
            'serif': any(name in font for name in ('times', 'serif', 'georgia', 'garamond', 'cambria')) and 'sans' not in font,
        })
    return blocks


def _translate_pdf(source_path, target_path, translate, progress, should_stop):
    try:
        import pymupdf
    except ImportError as exc:
        raise DocumentError('PDF support (PyMuPDF) is not installed on the server.') from exc
    try:
        document = pymupdf.open(source_path)
    except Exception as exc:  # noqa: BLE001 - PyMuPDF raises several error types for bad files
        raise DocumentError('This file is not a valid PDF document.') from exc
    with document:
        if document.needs_pass:
            raise DocumentError('This PDF is password protected.')
        pages = [(page.number, _pdf_blocks(page)) for page in document]
        sources = [block['text'] for _, blocks in pages for block in blocks]
        if not sources:
            raise DocumentError('This PDF has no text layer (it is probably a scan), so there is nothing to translate.')
        translations = iter(translate(sources, progress, should_stop))
        for number, blocks in pages:
            if not blocks:
                continue
            page = document[number]
            for block in blocks:
                block['translated'] = next(translations)
                page.add_redact_annot(pymupdf.Rect(block['rect']), fill=False)
            page.apply_redactions(
                images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
            )
            for block in blocks:
                style = (
                    f'font-size:{block["size"]:.1f}px;color:{block["color"]};line-height:1.15;margin:0;'
                    f'font-family:{"serif" if block["serif"] else "sans-serif"};'
                    f'font-weight:{"bold" if block["bold"] else "normal"};'
                    f'font-style:{"italic" if block["italic"] else "normal"};'
                )
                rect = pymupdf.Rect(block['rect'])
                rect.x1 += 2
                rect.y1 += block['size'] * 0.3
                page.insert_htmlbox(rect, f'<p style="{style}">{html.escape(block["translated"])}</p>', scale_low=0)
        document.save(target_path, garbage=3, deflate=True)
    return len(sources)


def translate_document(source_path, target_path, translate, progress=None, should_stop=None):
    """Write a translated copy of ``source_path`` to ``target_path``; returns the segment count.

    ``translate(texts, progress, should_stop)`` returns the translations of ``texts`` in order.
    """
    ext = Path(source_path).suffix.lower()
    if ext == '.pdf':
        return _translate_pdf(source_path, target_path, translate, progress, should_stop)
    if ext in PART_RULES:
        return _translate_office(source_path, target_path, ext, translate, progress, should_stop)
    raise DocumentError('Unsupported file type.')


def count_characters(source_path):
    """Rough amount of text in a document, used to reject oversized jobs before translating."""
    ext = Path(source_path).suffix.lower()
    if ext == '.pdf':
        import pymupdf

        with pymupdf.open(source_path) as document:
            return sum(len(page.get_text()) for page in document)
    with zipfile.ZipFile(source_path) as archive:
        return sum(len(segment.source) for work in _office_parts(archive, ext) for segment in work.segments)
