import base64
import binascii
import re
from collections import Counter
from html.parser import HTMLParser
from io import BytesIO
from math import log
from pathlib import PurePosixPath
from posixpath import normpath
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from .library import words


MAX_FILE_BYTES = 12 * 1024 * 1024
MAX_UPLOAD_JSON = (MAX_FILE_BYTES + 2) // 3 * 4 + 4096
MAX_TEXT = 900_000
PASSAGE_SIZE = 1800
FORMATS = ('.pdf', '.docx', '.epub', '.txt', '.md')
WORD_XML = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
STOP_WORDS = {'a', 'an', 'and', 'be', 'can', 'for', 'how', 'in', 'is', 'it', 'of', 'on', 'or',
              'that', 'the', 'this', 'to', 'was', 'what', 'when', 'where', 'which', 'with'}
MARKDOWN_HEADING = re.compile(r'^ {0,3}#{1,6}[ \t]+(.+?)\s*#*\s*$')
MARKDOWN_FENCE = re.compile(r'^ {0,3}(`{3,}|~{3,})(.*)$')


class ChapterText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.ignored = 0

    def handle_starttag(self, tag, attrs):
        if tag in ('head', 'script', 'style'):
            self.ignored += 1

    def handle_endtag(self, tag):
        if tag in ('head', 'script', 'style'):
            self.ignored = max(0, self.ignored - 1)
        elif tag in ('p', 'li', 'div', 'h1', 'h2', 'h3', 'tr'):
            self.parts.append('\n')

    def handle_data(self, data):
        if not self.ignored:
            self.parts.append(data)


def archive_text(archive, name):
    entry = archive.getinfo(name)
    if entry.file_size > MAX_TEXT * 4:
        raise ValueError('A section of this document is too large. Upload a smaller extract.')
    return archive.read(entry)


def epub_sections(archive):
    container = ET.fromstring(archive_text(archive, 'META-INF/container.xml'))
    package_path = container.find('.//{*}rootfile').attrib['full-path']
    package = ET.fromstring(archive_text(archive, package_path))
    manifest = {item.attrib['id']: item.attrib['href'] for item in package.findall('./{*}manifest/{*}item')}
    base = PurePosixPath(package_path).parent
    for number, item in enumerate(package.findall('./{*}spine/{*}itemref'), 1):
        href = urlsplit(manifest[item.attrib['idref']])
        if href.scheme or href.netloc:
            continue
        name = normpath(str(base / unquote(href.path)))
        parser = ChapterText()
        parser.feed(archive_text(archive, name).decode('utf-8-sig'))
        yield f'Chapter {number}', ' '.join(parser.parts)


def pdf_sections(content):
    try:
        from pypdf import PdfReader
        from pypdf.errors import PyPdfError
    except ImportError:
        raise ValueError('PDF support requires pypdf. You can upload DOCX, EPUB, TXT, or Markdown instead.') from None
    try:
        reader = PdfReader(BytesIO(content))
        if reader.is_encrypted:
            raise ValueError('Upload an unlocked PDF.')
        if len(reader.pages) > 400:
            raise ValueError('Upload a PDF of up to 400 pages or split it into sections.')
        for number, page in enumerate(reader.pages, 1):
            streams = page.get_contents()
            if streams is not None and len(streams.get_data()) > 8 * 1024 * 1024:
                raise ValueError('A PDF page is too large to extract. Try a smaller document.')
            yield f'Page {number}', page.extract_text() or ''
    except (PyPdfError, OSError, RecursionError):
        raise ValueError('This PDF could not be read. Try a text-based export.') from None


def text_sections(text, markdown):
    lines = text.splitlines()
    start, size, title, fence = 0, 0, '', ''

    def section(end):
        line_range = f'Line {end}' if start + 1 == end else f'Lines {start + 1}–{end}'
        return (f'{title} · {line_range}' if title else line_range, '\n'.join(lines[start:end]))

    for index, line in enumerate(lines):
        heading = MARKDOWN_HEADING.match(line) if markdown and not fence else None
        if index > start and (heading or size + len(line) > PASSAGE_SIZE):
            yield section(index)
            start, size = index, 0
        if heading:
            title = heading[1][:120].strip()
        if markdown and (match := MARKDOWN_FENCE.match(line)):
            marker, rest = match.groups()
            if not fence:
                fence = marker
            elif marker.startswith(fence) and not rest.strip():
                fence = ''
        size += len(line) + 1
    if start < len(lines):
        yield section(len(lines))


def sections(content, extension):
    if extension == '.pdf':
        yield from pdf_sections(content)
    elif extension in ('.docx', '.epub'):
        with ZipFile(BytesIO(content)) as archive:
            if extension == '.epub':
                yield from epub_sections(archive)
            else:
                xml = ET.fromstring(archive_text(archive, 'word/document.xml'))
                for number, paragraph in enumerate(xml.iter(f'{WORD_XML}p'), 1):
                    yield f'Paragraph {number}', ''.join(node.text or '' for node in paragraph.iter(f'{WORD_XML}t'))
    else:
        yield from text_sections(content.decode('utf-8-sig'), extension == '.md')


def label_passages(passages):
    counts = Counter(item['location'] for item in passages)
    parts = Counter()
    labeled = []
    for item in passages:
        location = item['location']
        if counts[location] > 1:
            parts[location] += 1
            item = {**item, 'location': f'{location} · part {parts[location]}'}
        labeled.append(item)
    return labeled


def split_passages(sections):
    passages, total = [], 0
    for location, text in sections:
        remaining = ' '.join(text.split())
        total += len(remaining)
        if total > MAX_TEXT:
            raise ValueError('This document contains too much text. Upload it in smaller sections.')
        while remaining:
            length = len(remaining)
            cutoff = remaining.rfind(' ', PASSAGE_SIZE // 2, PASSAGE_SIZE + 1) if length > PASSAGE_SIZE else length
            if cutoff < 0:
                cutoff = PASSAGE_SIZE
            passages.append({'id': f'passage-{len(passages) + 1}', 'location': location, 'text': remaining[:cutoff]})
            remaining = remaining[cutoff:].strip()
    # Join short DOCX paragraphs into useful context windows while retaining their range.
    merged = []
    parts = Counter(item['location'] for item in passages)
    for item in passages:
        if (merged and merged[-1]['location'].startswith('Paragraph ') and item['location'].startswith('Paragraph ')
                and parts[merged[-1]['location']] <= 1 and parts[item['location']] == 1
                and len(merged[-1]['text']) + len(item['text']) + 2 <= PASSAGE_SIZE):
            previous = merged[-1]
            finish = item['location'].removeprefix('Paragraph ')
            start = previous['location'].split(' ')[1].split('–')[0]
            previous.update(location=f'Paragraph {start}–{finish}', text=previous['text'] + '\n\n' + item['text'])
        else:
            merged.append(item)
    return label_passages(merged), total


def read_material(data):
    raw_name, encoded = data.get('name'), data.get('content')
    if not isinstance(raw_name, str) or not isinstance(encoded, str) or len(encoded) > MAX_UPLOAD_JSON:
        raise ValueError('Choose a file up to 12 MB.')
    name = PurePosixPath(raw_name.replace('\\', '/')).name.strip()
    extension = PurePosixPath(name).suffix.lower()
    if extension not in FORMATS or len(name) > 180 or not name.isprintable():
        raise ValueError('Choose a PDF, DOCX, EPUB, TXT, or Markdown file with a valid file name.')
    try:
        content = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError('The file did not upload correctly. Try again.') from None
    if not content or len(content) > MAX_FILE_BYTES:
        raise ValueError('Choose a nonempty document up to 12 MB.')
    try:
        passages, total = split_passages(sections(content, extension))
    except (BadZipFile, ET.ParseError, KeyError, UnicodeError, AttributeError, RuntimeError):
        raise ValueError('This document could not be read. Try an unlocked file or a UTF-8 text export.') from None
    if total < 40 or not any(char.isalpha() for item in passages for char in item['text']):
        raise ValueError('No readable study text was found. For scanned PDFs, upload an OCR or text export.')
    return {'name': name, 'format': extension[1:].upper(), 'characters': total, 'passages': passages}


def spread(passages, limit):
    if len(passages) <= limit:
        return passages
    if limit == 1:
        return [passages[len(passages) // 2]]
    return [passages[round(index * (len(passages) - 1) / (limit - 1))] for index in range(limit)]


def passage_scores(passages, query_terms):
    frequencies = [Counter(words(item['text'])) for item in passages]
    weights = {term: log(1 + len(passages) / (1 + sum(term in row for row in frequencies))) for term in query_terms}
    scores = [sum(weight * min(row[term], 4) for term, weight in weights.items()) for row in frequencies]
    return frequencies, scores


def rank_passages(scores, semantic, eligible):
    if semantic is not None:
        scale = max((scores[i] for i in eligible), default=0) or 1
        scores = [.55 * (score / scale) + .45 * max(0, cosine) for score, cosine in zip(scores, semantic, strict=True)]
    return sorted(eligible, key=lambda i: -scores[i])


def select_passages(passages, query, limit=10, semantic=None):
    _, scores = passage_scores(passages, set(words(query)) - STOP_WORDS)
    eligible = [i for i, score in enumerate(scores) if score > 0 or (semantic is not None and semantic[i] > 0)]
    ranked = rank_passages(scores, semantic, eligible)[:limit]
    if not ranked:
        return spread(passages, limit)
    return [passages[i] for i in sorted(ranked)]


# Coach-only lexical evidence. Keep the original prompt intact for MiniLM and generation.
COACH_STOP_WORDS = STOP_WORDS | set(
    'i my me do does did not any all have has had already please you your they their we our should could '
    'would will are must about why if after before tell explain describe give show help understand were '
    'been being using happen happens'.split())
# MiniLM calibration on golden passages: strong paraphrases ~.40+, incidental matches up to .29.
MIN_COACH_COSINE = .38


def ranked_coach_passages(passages, query, semantic=None):
    terms = set(words(query)) - COACH_STOP_WORDS
    terms = {t for t in terms if not t.isdecimal() or len(t) >= 3 or terms & {'python', 'oauth', 'iso', 'http'}}
    rows, scores = passage_scores(passages, terms)
    matches = [len(terms.intersection(row)) for row in rows]
    coverage = [n / max(1, len(terms)) for n in matches]
    # Permit an exact short technical term (including C++ and C#) or a distinctive single word.
    term = next(iter(terms)) if len(terms) == 1 else ''
    short = (len(term) >= 3 or '#' in term) and sum(matches) <= max(1, len(rows) // 2)
    identifiers = set()
    if len(terms) <= 4:
        identifiers = {t.casefold() for t in re.findall(r'\b[A-Z]{2,}\b', query)} & terms
        identifiers.update(t for t in terms if '#' in t or '+' in t or (not t.isdecimal() and any(c.isdigit() for c in t)))
    eligible = [i for i, n in enumerate(matches)
                if (n >= 2 and coverage[i] >= 1 / 3)
                or (short and n == 1)
                or identifiers.intersection(rows[i])
                or (semantic is not None and semantic[i] >= MIN_COACH_COSINE)]
    ranked = rank_passages(scores, semantic, eligible)[:10]
    info = {'method': 'hybrid' if semantic is not None else 'keywords',
            'candidates': len(passages), 'eligible': len(eligible), 'selected': len(ranked),
            'maxLexicalCoverage': max(coverage, default=0),
            'maxCosine': max(semantic, default=None) if semantic is not None else None,
            'fallback': 'semantic_unavailable' if semantic is None else None}
    return ranked, info
