"""RawFrame engine - the MP4 box code: the track-header patch and the CoreMedia handler names.

Moved here from service.py; service.py imports the names back, so service.patch_tkhd and the rest
work as before. The walk over a file's top-level boxes is written once (_top_boxes), and so is
finding the moov box (_read_moov), by the same rules as mp4.js in the extension: the two are
given the same sound and broken files by tests/mp4_parity.mjs and must patch the same four bytes
or both refuse. A file that is cut off or broken is refused, never an exception.
"""
import logging
import os
import struct
from pathlib import Path

log = logging.getLogger("rawframe")
CHUNK = 1024 * 1024
MAX_MOOV = 512 * 1024 * 1024  # a larger moov is not read into memory (MAX_MOOV_BYTES in mp4.js)
MAX_TOP_BOXES = 100000  # top-level boxes looked at before giving up on finding moov (as in mp4.js)


class _BadBox(Exception):
    """A top-level box whose size is smaller than its own header: the walk cannot go on."""


def _top_boxes(f, total):
    """The top-level boxes of an open file of `total` bytes, in order, as (type, start, header
    size, size). After each one the file stands right behind the box's header. Raises _BadBox at a
    box that cannot be right, and at a header cut off by the end of the file."""
    pos = 0
    while pos + 8 <= total:
        f.seek(pos)
        first = f.read(8)
        if len(first) < 8:
            raise _BadBox
        size, kind = struct.unpack(">I4s", first)
        header = 8
        if size == 1:
            more = f.read(8)
            if len(more) < 8:
                raise _BadBox
            size, header = struct.unpack(">Q", more)[0], 16
        elif size == 0:
            size = total - pos
        if size < header:
            raise _BadBox
        yield kind, pos, header, size
        pos += size


def _read_moov(f, total):
    """(start, header size, body) of the file's moov box, or None when there is none to use.

    The rules are mp4.js's findMoov: every box up to moov must have a size that can be right and
    a type of four printable characters; moov must be among the first MAX_TOP_BOXES boxes, lie
    whole inside the file, and be no larger than MAX_MOOV. Only then is it read."""
    try:
        for index, (kind, pos, header, size) in enumerate(_top_boxes(f, total)):
            if index >= MAX_TOP_BOXES or not all(0x20 <= char <= 0x7E for char in kind):
                return None
            if kind == b"moov":
                if size > MAX_MOOV or pos + size > total:
                    return None
                body = f.read(size - header)
                return (pos, header, body) if len(body) == size - header else None
    except (_BadBox, struct.error):
        pass
    return None


def _boxes(buf, start, end):
    """Direct child boxes of buf[start:end] as (type, box_start, header_size, box_end)."""
    pos = start
    while pos + 8 <= end:
        size, kind = struct.unpack_from(">I4s", buf, pos)
        header = 8
        if size == 1:
            if pos + 16 > end:
                return
            size, header = struct.unpack_from(">Q", buf, pos + 8)[0], 16
        elif size == 0:
            size = end - pos
        if size < header or pos + size > end:
            return
        yield kind, pos, header, pos + size
        pos += size


def _child(buf, box, kind):
    return next((b for b in _boxes(buf, box[1] + box[2], box[3]) if b[0] == kind), None)


def tkhd_patch_offset(moov):
    """Offset inside a moov body of matrix element b in the first video track's tkhd, or None.

    The same walk as mp4.js in the extension: moov -> trak whose mdia/hdlr handler is "vide" ->
    tkhd (version 0 or 1). The matrix follows version/flags, the time fields (20 bytes in v0,
    32 in v1) and 16 bytes of reserved/layer/group/volume; element b is its second word.
    """
    for trak in _boxes(moov, 0, len(moov)):
        if trak[0] != b"trak":
            continue
        mdia = _child(moov, trak, b"mdia")
        hdlr = mdia and _child(moov, mdia, b"hdlr")
        # a hdlr too short to hold a handler type is no handler (the bytes behind it are another box's)
        if not hdlr or hdlr[1] + hdlr[2] + 12 > hdlr[3] or moov[hdlr[1] + hdlr[2] + 8:hdlr[1] + hdlr[2] + 12] != b"vide":
            continue
        tkhd = _child(moov, trak, b"tkhd")
        if not tkhd:
            return None
        body = tkhd[1] + tkhd[2]
        if body + 4 > tkhd[3]:  # no room even for version and flags
            return None
        version = moov[body]
        target = body + 4 + (32 if version == 1 else 20) + 16 + 4
        if version > 1 or target + 4 > tkhd[3]:
            return None
        return target
    return None


def patch_tkhd(path):
    """Apply the RawFrame track-header patch to an mp4 in place; True when a track was patched.

    Matrix element b of the first video track's tkhd becomes 0x00000001, big-endian. Only the
    moov box is read into memory.
    """
    with open(path, "r+b") as f:
        moov = _read_moov(f, os.fstat(f.fileno()).st_size)
        target = tkhd_patch_offset(moov[2]) if moov else None
        if target is None:
            return False
        f.seek(moov[0] + moov[1] + target)
        f.write(struct.pack(">I", 1))
        return True


def tkhd_value(path):
    """What matrix element b of the first video track's tkhd holds now: 1 once the RawFrame patch is
    in, another number before it, None when the file has no such header. Reads only."""
    try:
        with open(path, "rb") as f:
            moov = _read_moov(f, os.fstat(f.fileno()).st_size)
        target = tkhd_patch_offset(moov[2]) if moov else None
        return None if target is None else struct.unpack_from(">I", moov[2], target)[0]
    except (OSError, struct.error):
        return None


def patch_position(path):
    """Where in the file the patch's four bytes are (matrix element b of the first video track's
    tkhd), or None when the file has no such header. Reads only."""
    try:
        with open(path, "rb") as f:
            moov = _read_moov(f, os.fstat(f.fileno()).st_size)
        target = tkhd_patch_offset(moov[2]) if moov else None
        return None if target is None else moov[0] + moov[1] + target
    except OSError:
        return None


def patch_fault(source, patched):
    """None when `patched` is `source` with the patch's four bytes set and nothing else changed;
    otherwise what is wrong, in words. Where the four bytes belong is read from the source, so
    damage in the copy cannot move it. The two files are read side by side, CHUNK bytes at a time."""
    at = patch_position(source)
    if at is None:
        return "the source has no video track header"
    try:
        sizes = os.path.getsize(source), os.path.getsize(patched)
        if sizes[0] != sizes[1]:
            return f"the size changed from {sizes[0]} to {sizes[1]} bytes"
        with open(source, "rb") as before, open(patched, "rb") as after:
            after.seek(at)
            if after.read(4) != struct.pack(">I", 1):
                return f"the four bytes at {at} are not the patch"
            after.seek(0)
            pos = 0
            while True:
                one, two = before.read(CHUNK), after.read(CHUNK)
                if len(one) != len(two):
                    return f"the size changed while reading, near byte {pos}"
                if not one:
                    return None
                if one != two:
                    # only the patch's own four bytes may differ: compare what lies before and after them
                    low, high = (max(0, min(len(one), edge - pos)) for edge in (at, at + 4))
                    if one[:low] != two[:low] or one[high:] != two[high:]:
                        first = next(i for i in range(len(one)) if one[i] != two[i] and not low <= i < high)
                        return f"byte {pos + first} differs from the source"
                pos += len(one)
    except OSError as e:
        return f"it could not be read ({type(e).__name__})"


# ---- CoreMedia handler names ---------------------------------------------------------------
# A file recorded on an Apple device names its track handlers "Core Media Video" / "Core Media
# Audio"; an ffmpeg mux names them "VideoHandler" / "SoundHandler". The rename is metadata only -
# no sample byte and no timestamp changes - and is believed to make TikTok compress a file less
# because it looks device-recorded. UNVERIFIED from here: only a real upload can measure that.
CORE_MEDIA = {b"vide": b"Core Media Video", b"soun": b"Core Media Audio"}
CORE_CONTAINERS = {b"trak", b"mdia"}  # the only boxes between moov and a handler


def _rebuild_coremedia(buf, start, end, count):
    """buf[start:end] with every video/audio handler name replaced; sizes are recomputed.

    The name is a NUL-terminated C string at body offset 24, the layout Apple itself writes
    (verified against a real iPhone .mov: hdlr size 49 for "Core Media Video\\0").
    """
    out = bytearray()
    for kind, pos, header, bend in _boxes(buf, start, end):
        body = bytes(buf[pos + header:bend])
        if kind == b"hdlr" and len(body) >= 24:
            want = CORE_MEDIA.get(body[8:12])
            if want and body[24:].rstrip(b"\x00") != want:  # untouched when already renamed
                body = body[:24] + want + b"\x00"
                count[0] += 1
        elif kind in CORE_CONTAINERS:
            body = bytes(_rebuild_coremedia(body, 0, len(body), count))
        if header == 16:
            out += struct.pack(">I4sQ", 1, kind, header + len(body))
        else:
            out += struct.pack(">I4s", header + len(body), kind)
        out += body
    return out


def _shift_chunks(buf, start, end, delta):
    """Add delta to every chunk offset in the stco/co64 boxes of buf[start:end].

    Sample sizes and timestamps are not touched; only the pointers into the mdat move.
    """
    for kind, pos, header, bend in _boxes(buf, start, end):
        body = pos + header
        if kind in (b"stco", b"co64"):
            width = 4 if kind == b"stco" else 8
            if body + 8 > bend:  # version/flags, then the entry count
                continue
            entries = struct.unpack_from(">I", buf, body + 4)[0]
            last = min(body + 8 + entries * width, bend)
            code = ">I" if width == 4 else ">Q"
            for at in range(body + 8, last - width + 1, width):
                struct.pack_into(code, buf, at, struct.unpack_from(code, buf, at)[0] + delta)
        elif kind in (b"trak", b"mdia", b"minf", b"stbl"):
            _shift_chunks(buf, body, bend, delta)


def _copy_span(src, dst, start, length):
    src.seek(start)
    while length > 0:
        block = src.read(min(CHUNK, length))
        if not block:
            break
        dst.write(block)
        length -= len(block)


def patch_coremedia(path):
    """Rename the video/audio handlers to Apple's CoreMedia names; returns how many changed.

    Renaming makes the hdlr box 4 bytes longer, so the boxes around it are resized and, when the
    moov sits in front of the sample data (which faststart guarantees), every chunk offset is
    moved by the same amount. Only moov is held in memory; the rest of the file is copied.
    """
    path = Path(path)
    total, data_at = path.stat().st_size, None
    with open(path, "rb") as f:
        moov = _read_moov(f, total)
        if moov is None:
            return 0
        try:  # where the sample data starts; a broken box anywhere in the file leaves it unchanged
            for kind, pos, _header, _size in _top_boxes(f, total):
                if kind == b"mdat" and data_at is None:
                    data_at = pos
        except _BadBox:
            return 0
    mpos, mheader, body = moov
    count = [0]
    new_body = _rebuild_coremedia(body, 0, len(body), count)
    if not count[0]:
        return 0
    # Guard against a rebuild that dropped boxes it could not parse: the top level must survive.
    top_before = sum(1 for _ in _boxes(body, 0, len(body)))
    if sum(1 for _ in _boxes(new_body, 0, len(new_body))) != top_before:
        log.warning("CoreMedia rebuild lost boxes (%d -> %d); file left unchanged",
                    top_before, sum(1 for _ in _boxes(new_body, 0, len(new_body))))
        return 0
    delta = len(new_body) - len(body)
    if delta and data_at is not None and mpos < data_at:  # offsets point past the grown moov
        _shift_chunks(new_body, 0, len(new_body), delta)
    new_moov = (struct.pack(">I4s", mheader + len(new_body), b"moov") if mheader == 8
                else struct.pack(">I4sQ", 1, b"moov", mheader + len(new_body))) + bytes(new_body)
    tmp = path.with_name(path.name + ".cmtmp")
    try:
        with open(path, "rb") as src, open(tmp, "wb") as dst:
            _copy_span(src, dst, 0, mpos)
            dst.write(new_moov)
            _copy_span(src, dst, mpos + mheader + len(body), total - (mpos + mheader + len(body)))
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return count[0]


def coremedia_names(path):
    """The handler names of the video and audio tracks, in that order; reads only."""
    found = {}
    try:
        with open(path, "rb") as f:
            moov = _read_moov(f, os.fstat(f.fileno()).st_size)
        body = moov[2] if moov else b""
        for trak in _boxes(body, 0, len(body)):
            if trak[0] != b"trak":
                continue
            mdia = _child(body, trak, b"mdia")
            hdlr = mdia and _child(body, mdia, b"hdlr")
            if not hdlr or hdlr[1] + hdlr[2] + 12 > hdlr[3]:
                continue
            start = hdlr[1] + hdlr[2]
            handler = body[start + 8:start + 12]
            found[handler] = body[start + 24:hdlr[3]].rstrip(b"\x00").decode("latin1")
    except (OSError, struct.error):
        pass
    return found
