"""Byte offsets for bounded reads of append-only simulation snapshots."""
from array import array
from collections import OrderedDict
import json
from threading import Lock


def last_frame(path):
    """Read the latest intact frame without indexing gigabytes on workbench startup."""
    if not path.is_file():
        return {}
    with path.open('rb') as stream:
        position = stream.seek(0, 2)
        remainder = b''
        while position:
            size = min(position, max(65536, len(remainder)))
            position -= size
            stream.seek(position)
            lines = (stream.read(size) + remainder).split(b'\n')
            if position:
                remainder = lines.pop(0)
            for line in reversed(lines):
                if not line.strip():
                    continue
                try:
                    frame = json.loads(line)
                except (ValueError, UnicodeError):
                    continue
                if isinstance(frame, dict) and frame:
                    return frame
    return {}


class FrameIndex:
    def __init__(self):
        self.lock = Lock()
        self.entries = OrderedDict()

    def page(self, path, start, count):
        if not path.exists():
            return [], 0
        with self.lock, path.open('rb') as stream:
            stat = path.stat()
            stamp = stat.st_ino, stat.st_size, stat.st_mtime_ns
            previous, offsets, tail = self.entries.pop(path, (None,array('Q'),0))
            if previous != stamp:
                if previous and (previous[0]!=stamp[0] or previous[1]>=stamp[1]):
                    offsets,tail = array('Q'),0
                stream.seek(tail)
                for line in stream:
                    if not line.endswith(b'\n'):
                        break
                    if line.strip():
                        offsets.append(tail)
                    tail += len(line)
            self.entries[path] = stamp, offsets, tail
            if len(self.entries)>12:
                self.entries.popitem(last=False)
            # A crash can leave an unterminated final line. Include it only if complete.
            stream.seek(tail)
            last = stream.readline()
            try:
                final = json.loads(last) if last.strip() else None
            except (ValueError, UnicodeError):
                final = None
            total = len(offsets)+int(isinstance(final,dict))
            if start is None:
                start = max(0,total-count)
            rows = []
            for index in range(start,min(start+count,total)):
                if index==len(offsets):
                    rows.append(final)
                    continue
                stream.seek(offsets[index])
                try:
                    row = json.loads(stream.readline())
                except (ValueError, UnicodeError):
                    row = None
                rows.append(row if isinstance(row,dict) else {})
            return rows,total
