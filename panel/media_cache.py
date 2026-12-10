"""Bounded container checks for private MP4/WebM files, without a codec runtime."""
from __future__ import annotations

import re
import struct
from pathlib import Path


MAX_VIDEO_BYTES = 100 * 1024 * 1024
MEDIA_CHUNK_BYTES = 64 * 1024
MEDIA_NAME = re.compile(r'koma_[0-9]{1,13}_[0-9a-f]{8}\.(png|mp4|webm)', re.ASCII)
VIDEO_NAME = re.compile(r'koma_[0-9]{1,13}_[0-9a-f]{8}\.(mp4|webm)', re.ASCII)
MIME_TYPES = {'.png': 'image/png', '.mp4': 'video/mp4', '.webm': 'video/webm'}


def media_mime(name):
    return MIME_TYPES.get(Path(name).suffix, 'application/octet-stream')


def _contains(source, start, size, marker):
    source.seek(start)
    tail = b''
    while size:
        chunk = source.read(min(size, MEDIA_CHUNK_BYTES))
        if not chunk:
            return False
        if marker in tail + chunk:
            return True
        tail = chunk[-(len(marker) - 1):]
        size -= len(chunk)
    return False


def _valid_mp4(source, total):
    offset, atoms = 0, set()
    while offset + 8 <= total:
        source.seek(offset)
        header = source.read(8)
        size, kind = struct.unpack('>I4s', header)
        header_size = 8
        if size == 1:
            extended = source.read(8)
            if len(extended) != 8:
                return False
            size = struct.unpack('>Q', extended)[0]
            header_size = 16
        elif size == 0:
            size = total - offset
        if size < header_size or offset + size > total:
            return False
        payload_size = size - header_size
        if kind == b'ftyp':
            if payload_size < 8 or payload_size > 4096:
                return False
            atoms.add('ftyp')
        elif kind == b'mdat' and payload_size:
            atoms.add('mdat')
        elif kind == b'moov' and _contains(source, offset + header_size, payload_size, b'vide'):
            atoms.add('video')
        offset += size
    return offset == total and atoms == {'ftyp', 'mdat', 'video'}


def _read_vint(source, *, identifier=False):
    first = source.read(1)
    if not first or first[0] == 0:
        raise ValueError('invalid EBML integer')
    width, mask = 1, 128
    while not first[0] & mask:
        width += 1
        mask >>= 1
    if width > (4 if identifier else 8):
        raise ValueError('invalid EBML integer')
    rest = source.read(width - 1)
    if len(rest) != width - 1:
        raise ValueError('truncated EBML integer')
    value = int.from_bytes(first + rest, 'big')
    if identifier:
        return value, False
    value &= (1 << (7 * width)) - 1
    return value, value == (1 << (7 * width)) - 1


def _valid_webm(source, total):
    try:
        ident, _ = _read_vint(source, identifier=True)
        header_size, unknown = _read_vint(source)
        if ident != 0x1A45DFA3 or unknown or header_size > 4096:
            return False
        header_start = source.tell()
        header = source.read(header_size)
        if len(header) != header_size or b'webm' not in header:
            return False
        source.seek(header_start + header_size)
        ident, _ = _read_vint(source, identifier=True)
        segment_size, unknown = _read_vint(source)
        if ident != 0x18538067:
            return False
        end = total if unknown else source.tell() + segment_size
        if end != total:
            return False
        tracks, cluster = False, False
        while source.tell() < end:
            ident, _ = _read_vint(source, identifier=True)
            size, unknown = _read_vint(source)
            start = source.tell()
            if unknown:
                return ident == 0x1F43B675 and tracks and start < end
            if start + size > end:
                return False
            if ident == 0x1654AE6B:
                tracks = any(_contains(source, start, size, codec)
                             for codec in (b'V_VP8', b'V_VP9', b'V_AV1'))
            elif ident == 0x1F43B675 and size:
                cluster = True
            source.seek(start + size)
        return tracks and cluster
    except (ValueError, OSError):
        return False


def valid_video_file(path, extension=None):
    """Check container structure with bounded reads; no decoding or shell commands."""
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        return False
    total = path.stat().st_size
    if not 32 <= total <= MAX_VIDEO_BYTES:
        return False
    suffix = extension or path.suffix
    with path.open('rb') as source:
        if suffix == '.mp4':
            return _valid_mp4(source, total)
        if suffix == '.webm':
            return _valid_webm(source, total)
    return False
