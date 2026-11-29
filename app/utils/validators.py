"""Checks on an uploaded resume. No Flask imports: the caller passes the
file name and a seekable binary stream.

Nothing the browser says about the file is trusted. The extension only says
what the applicant claims; the first bytes (PDF) or the ZIP structure (DOCX)
must agree with it.
"""
import os
import zipfile
from pathlib import PurePosixPath

from werkzeug.utils import secure_filename

ALLOWED_EXTENSIONS = (".pdf", ".docx")

PDF_SIGNATURE = b"%PDF-"
OLE_SIGNATURE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"  # old .doc and password-protected Office files

# Zip bomb guards for DOCX, checked from the ZIP index before anything is read.
DOCX_MAX_ENTRIES = 2000
DOCX_MAX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024

MAX_ORIGINAL_NAME_STEM = 80  # characters kept from the uploaded name (extension excluded)

MSG_NO_FILE = "Choose a resume file to upload."
MSG_EMPTY = "This file is empty. Choose your resume and try again."
MSG_OLD_DOC = "Old .doc files are not supported. Save as .docx or PDF."
MSG_BAD_EXTENSION = "Upload a PDF or DOCX file."
MSG_NOT_PDF = "This file is not a real PDF, even though its name ends in .pdf."
MSG_NOT_DOCX = "This file is not a real Word (.docx) document, even though its name ends in .docx."
MSG_DOCX_PROTECTED = (
    "This Word file is password-protected or in an old format. "
    "Save an unprotected copy as .docx or PDF."
)
MSG_DOCX_TOO_BIG = "This Word file is too large once unpacked. Save a smaller copy as .docx or PDF."


class UploadError(Exception):
    """The upload is not acceptable. `message` is safe to show to the user.
    Deliberately not a ValueError: _check_docx catches ValueError from the
    zipfile module and must not swallow this."""

    def __init__(self, message):
        super().__init__(message)
        self.message = message


def format_megabytes(max_bytes):
    return f"{max_bytes / (1024 * 1024):g} MB"


def msg_too_large(max_bytes):
    return f"This file is larger than {format_megabytes(max_bytes)}. Choose a smaller file."


def file_extension(filename):
    """Lower-case extension of the last path part, e.g. '.pdf' ('' if none)."""
    name = (filename or "").replace("\\", "/")
    return PurePosixPath(name).suffix.lower()


def stream_size(stream):
    """Size in bytes, leaving the stream at the start."""
    stream.seek(0, os.SEEK_END)
    size = stream.tell()
    stream.seek(0)
    return size


def validate_resume_upload(filename, stream, max_bytes):
    """Check a resume upload and return its validated extension ('.pdf' or
    '.docx'). Raises UploadError with a user-facing message otherwise.
    The stream is left rewound so the caller can copy it to disk."""
    if not (filename or "").strip() or stream is None:
        raise UploadError(MSG_NO_FILE)

    extension = file_extension(filename)
    if extension == ".doc":
        raise UploadError(MSG_OLD_DOC)
    if extension not in ALLOWED_EXTENSIONS:
        raise UploadError(MSG_BAD_EXTENSION)

    size = stream_size(stream)
    if size == 0:
        raise UploadError(MSG_EMPTY)
    if size > max_bytes:  # exact limit; the request limit is 1 MB higher
        raise UploadError(msg_too_large(max_bytes))

    if extension == ".pdf":
        head = stream.read(len(PDF_SIGNATURE))
        stream.seek(0)
        if head != PDF_SIGNATURE:
            raise UploadError(MSG_NOT_PDF)
    else:
        _check_docx(stream)
    return extension


def _check_docx(stream):
    head = stream.read(len(OLE_SIGNATURE))
    stream.seek(0)
    if head == OLE_SIGNATURE:
        raise UploadError(MSG_DOCX_PROTECTED)
    try:
        # ZipFile does not close a stream it was given, so the caller keeps it.
        with zipfile.ZipFile(stream) as archive:
            entries = archive.infolist()
            if len(entries) > DOCX_MAX_ENTRIES:
                raise UploadError(MSG_DOCX_TOO_BIG)
            if sum(entry.file_size for entry in entries) > DOCX_MAX_UNCOMPRESSED_BYTES:
                raise UploadError(MSG_DOCX_TOO_BIG)
            if "word/document.xml" not in {entry.filename for entry in entries}:
                raise UploadError(MSG_NOT_DOCX)
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, ValueError, NotImplementedError):
        raise UploadError(MSG_NOT_DOCX) from None
    finally:
        stream.seek(0)


def sanitize_original_name(filename, extension):
    """A safe name for display and download. Always ends with the validated
    extension, and falls back to 'resume' when nothing usable is left."""
    name = (filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    if name.lower().endswith(extension):
        name = name[: -len(extension)]
    stem = secure_filename(name).strip("._")[:MAX_ORIGINAL_NAME_STEM].strip("._")
    return (stem or "resume") + extension
