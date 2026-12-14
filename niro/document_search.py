"""Read and search local document attachments without sending content off-device."""

from collections import Counter, OrderedDict
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from threading import RLock
import unicodedata
from zipfile import ZipFile

from lxml import etree

from .family import FamilyCase, FamilyConflictError
from .office import Entry, roster
from .state import _protect, namespace
from .workbook import WorkbookError, normalize

MAX_DOCUMENT = 25 * 1024 * 1024
MAX_TEXT = 256_000
MAX_PDF_PAGES = 60
MAX_SCAN_PAGES = 18
MAX_TIFF_FRAMES = 18
TESSDATA = Path(__file__).resolve().parent / "assets" / "tessdata"
WORD_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
IMAGES = frozenset({".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff", ".webp"})
TEXT = frozenset({".txt", ".csv", ".log"})
SUPPORTED = IMAGES | TEXT | {".pdf", ".docx"}

# PDFium instances may not run concurrently, even on different documents.
_PDF_LOCK = RLock()


def search_text(value):
    return "".join(char for char in normalize(value) if not unicodedata.combining(char))


@dataclass(frozen=True)
class Extracted:
    text: str
    status: str = "ready"


@dataclass(frozen=True)
class Document:
    kind: str
    owner: str
    ref: str
    title: str
    filename: str
    scope: str = ""
    entry: Entry | None = None
    case: FamilyCase | None = None
    receipt: str = ""
    stored_size: int | None = None


@dataclass(frozen=True)
class SearchHit:
    document: Document
    text: str
    status: str
    signature: str | None


@dataclass(frozen=True)
class SearchResults:
    hits: tuple[SearchHit, ...]
    status_counts: Counter
    scanned: int
    cancelled: bool = False


def _read_docx(data):
    texts = []
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    total_bytes = 0
    partial = False
    with ZipFile(BytesIO(data)) as book:
        for info in book.infolist():
            name = info.filename
            include = name == "word/document.xml" or (
                name.startswith(("word/header", "word/footer", "word/footnotes", "word/endnotes"))
                and name.endswith(".xml")
            )
            if not include:
                continue
            if info.file_size > 2_000_000 or total_bytes + info.file_size > 6_000_000:
                partial = True
                continue
            total_bytes += info.file_size
            root = etree.fromstring(book.read(info), parser=parser)
            for paragraph in root.iter(WORD_NS + "p"):
                texts.append("".join(element.text or "" for element in paragraph.iter(WORD_NS + "t")))
    return _limit("\n".join(texts), partial=partial)


def _read_text(data):
    chunk = data[:MAX_TEXT * 4]
    charset = "utf-16" if chunk.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    try:
        text = chunk.decode(charset)
    except UnicodeDecodeError:
        # Windows Persian exports sometimes use the Arabic legacy code page.
        text = chunk.decode("cp1256", errors="replace")
    if "\x00" in text:
        return Extracted("", "failed")
    return _limit(text, partial=len(data) > len(chunk))


def _limit(text, *, partial=False):
    if not text.strip():
        return Extracted("", "partial" if partial else "empty")
    return Extracted(text[:MAX_TEXT], "partial" if partial or len(text) > MAX_TEXT else "ready")


class _Ocr:
    def __init__(self):
        self.api = None

    def close(self):
        if self.api is not None:
            self.api.End()

    def recognize(self, image):
        from PIL import Image, ImageOps
        from tesserocr import OEM, PSM, PyTessBaseAPI

        if self.api is None:
            self.api = PyTessBaseAPI(path=TESSDATA.as_posix() + "/", lang="fas+eng",
                                     oem=OEM.LSTM_ONLY, psm=PSM.AUTO)
        image = ImageOps.exif_transpose(image)
        image.thumbnail((3800, 3800), Image.Resampling.LANCZOS)
        if image.mode in ("RGBA", "LA") or "transparency" in image.info:
            rgba = image.convert("RGBA")
            canvas = Image.new("RGB", rgba.size, "white")
            canvas.paste(rgba, mask=rgba.getchannel("A"))
            image = canvas
        self.api.SetImage(image.convert("RGB"))
        try:
            if not self.api.Recognize(timeout=8000):
                raise RuntimeError("OCR did not complete")
            return self.api.GetUTF8Text()
        finally:
            self.api.Clear()


def _read_image(data, ocr, should_stop):
    from PIL import Image

    sections = []
    with Image.open(BytesIO(data)) as image:
        count = image.n_frames if image.format == "TIFF" else 1
        partial = count > MAX_TIFF_FRAMES
        for index in range(min(count, MAX_TIFF_FRAMES)):
            if should_stop():
                return Extracted("", "cancelled")
            image.seek(index)
            if image.width * image.height > 32_000_000:
                partial = True
                continue
            try:
                sections.append(ocr.recognize(image))
            except RuntimeError:
                partial = True
        return _limit("\n".join(sections), partial=partial)


def _needs_pdf_ocr(page, text, width, height, image_type):
    if not text.strip():
        return True
    if len(text.strip()) >= 80 or min(width, height) <= 0:
        return False
    # A digital caption or page number can sit on top of a scanned body.
    for image in page.get_objects(filter=(image_type,)):
        left, bottom, right, top = image.get_bounds()
        if (right - left) * (top - bottom) >= width * height / 3:
            return True
    return False


def _read_pdf(data, ocr, should_stop):
    import pypdfium2

    sections = []
    scanned = 0
    with _PDF_LOCK:
        doc = pypdfium2.PdfDocument(data)
        try:
            partial = len(doc) > MAX_PDF_PAGES
            for index in range(min(len(doc), MAX_PDF_PAGES)):
                if should_stop():
                    return Extracted("", "cancelled")
                page = doc[index]
                text = ""
                try:
                    text_page = page.get_textpage()
                    try:
                        text = text_page.get_text_bounded()
                    finally:
                        text_page.close()
                    width, height = page.get_size()
                    if _needs_pdf_ocr(page, text, width, height, pypdfium2.raw.FPDF_PAGEOBJ_IMAGE):
                        if scanned >= MAX_SCAN_PAGES or min(width, height) <= 0:
                            partial = True
                            continue
                        scanned += 1
                        bitmap = page.render(scale=min(3.2, 3600 / max(width, height)))
                        try:
                            scanned_text = ocr.recognize(bitmap.to_pil())
                            text = "\n".join(filter(None, (text.strip(), scanned_text.strip())))
                        finally:
                            bitmap.close()
                except (RuntimeError, ValueError):
                    partial = True
                finally:
                    sections.append(text)
                    page.close()
        finally:
            doc.close()
    return _limit("\n".join(sections), partial=partial)


def extract_document(filename, data, *, ocr=None, should_stop=lambda: False):
    suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED:
        return Extracted("", "unsupported")
    if len(data) > MAX_DOCUMENT:
        return Extracted("", "oversize")
    if suffix in (IMAGES | {".pdf"}) and ocr is None:
        ocr = _Ocr()
        try:
            return extract_document(filename, data, ocr=ocr, should_stop=should_stop)
        finally:
            ocr.close()
    try:
        if suffix in TEXT:
            return _read_text(data)
        if suffix == ".docx":
            return _read_docx(data)
        if suffix == ".pdf":
            return _read_pdf(data, ocr, should_stop)
        return _read_image(data, ocr, should_stop)
    except Exception:
        # A corrupt attachment must not stop lookup of the other files.
        return Extracted("", "failed")


class DocumentSearch:
    """Search authorized attachment metadata and extract files locally on demand."""

    def __init__(self, store, office, families):
        self.store, self.office, self.families = store, office, families
        self.cache = OrderedDict()

    def documents(self, account, view):
        if not account.sees_sensitive:
            raise PermissionError
        items = []
        if view is not None:
            items.extend(self._office_documents(view))
        for case in self.families.cases(account):
            for payment in case.records.get("payments", ()):
                receipt = payment.get("receipt_id", "")
                filename = payment.get("receipt_name", "")
                if receipt and filename:
                    items.append(Document("family", case.fields["full_name"], case.key,
                                          payment.get("payslip", ""), filename, case=case, receipt=receipt))
        return sorted(items, key=lambda item: (search_text(item.owner), search_text(item.filename)))

    def _office_documents(self, view):
        people = roster(view)
        counts = Counter(token for person in people for token in person.tokens)
        owners = {token: person for person in people for token in person.tokens if counts[token] == 1}
        scope = namespace(view.snapshot)
        with self.store._connection() as db:
            rows = db.execute(
                """SELECT subject, entry_key, day, data, length(attachment) FROM office
                WHERE scope=? AND kind='profile' AND attachment IS NOT NULL""", (scope,)
            )
            for subject, key, day, blob, size in rows:
                person = owners.get(subject)
                if person is None:
                    continue
                metadata = json.loads(_protect(blob, decrypt=True))
                filename = metadata.get("file", "")
                if filename:
                    owner = person.name or (person.codes[0] if person.codes else str(person.row))
                    yield Document("office", owner, person.ref, metadata.get("title", ""), filename, scope,
                                   Entry("profile", subject, day, metadata, key), stored_size=size)

    def content(self, account, document, *, signature=None):
        if not (account.sees_sensitive and account.exports):
            raise PermissionError
        if document.kind == "family":
            data = self.families.receipt(account, document.case, document.receipt)
        else:
            data = self.office.attachment(document.scope, document.entry)
        if signature and sha256(data).hexdigest() != signature:
            raise WorkbookError("source_changed")
        return data

    def _extract(self, account, document, ocr, should_stop):
        if not account.exports:
            return Extracted("", "metadata"), None
        suffix = Path(document.filename).suffix.lower()
        if suffix not in SUPPORTED:
            return Extracted("", "unsupported"), None
        if document.stored_size and document.stored_size > MAX_DOCUMENT + 4096:
            return Extracted("", "oversize"), None
        try:
            data = self.content(account, document)
        except (FamilyConflictError, OSError, WorkbookError):
            return Extracted("", "stale"), None
        signature = sha256(data).hexdigest()
        key = signature, suffix
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key], signature
        result = extract_document(document.filename, data, ocr=ocr, should_stop=should_stop)
        if result.status not in {"cancelled", "failed"}:
            self.cache[key] = result
            if len(self.cache) > 160:
                self.cache.popitem(last=False)
        return result, signature

    def search(self, account, view, query, *, should_stop=lambda: False):
        terms = search_text(query).split()
        if not terms:
            return SearchResults((), Counter(), 0)
        hits, statuses = [], Counter()
        ocr = _Ocr()
        try:
            for document in self.documents(account, view):
                if should_stop():
                    return SearchResults(tuple(hits), statuses, sum(statuses.values()), cancelled=True)
                extracted, signature = self._extract(account, document, ocr, should_stop)
                if extracted.status == "cancelled":
                    return SearchResults(tuple(hits), statuses, sum(statuses.values()), cancelled=True)
                statuses[extracted.status] += 1
                searchable = search_text(" ".join((document.filename, document.owner, document.title, extracted.text)))
                if all(term in searchable for term in terms):
                    hits.append(SearchHit(document, extracted.text, extracted.status, signature))
        finally:
            ocr.close()
        return SearchResults(tuple(hits), statuses, sum(statuses.values()))
